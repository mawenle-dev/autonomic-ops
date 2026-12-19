"""GitHub release publisher - append-only, never overwrites, dry-run by default.

Verified against GitHub's documented behaviour (REST releases + release assets):
  * Creating a release for a NEW tag adds a new release; it does not modify
    existing releases.
  * Uploading an asset whose filename already exists on that release returns
    422; the API requires deleting the old asset first. This module NEVER
    deletes or replaces - it refuses and reports, so a previous release can
    never be silently overwritten.

Nothing here publishes automatically: ``publish(dry_run=True)`` is the default
and performs no mutating request. A real publish requires an explicit call with
``dry_run=False`` plus a token (env GITHUB_TOKEN/GH_TOKEN or
``<root>/.secrets/github_token``).
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from typing import Optional


class GitHubError(RuntimeError):
    pass


INTERNAL_PREFIXES = (
    "config/account.json", "audit-report.json", "release/receipts/",
    "release/portable/", "release/dist/", "release/snapshots/",
    "release/versions.yaml", "release/release.yaml",
    "docs/human/", "docs/memory/", "docs/handover/", "docs/precut/",
    ".secrets/", "_lab/", "backup/", "studio/",
)
FORBIDDEN_ASSET_MARKERS = (".exe", ".bat", ".vbs", ".ps1", "portable", "setup-",
                           ".whl", ".tar.gz", ".pyz")

# Allowlist for a release asset. A docs bundle may contain ONLY these shapes.
DOCS_TOP_FILES = {"README.md", "README.en.md", "DISCLAIMER.md",
                  "SECURITY.md", "CONTRIBUTING.md", "LICENSE"}


def _allowed_docs_member(name: str, version: str) -> bool:
    if name in DOCS_TOP_FILES:
        return True
    if name.startswith("docs/") and name.count("/") == 1 and name.endswith(".md"):
        return True
    if (name.startswith("docs/screenshots/") and name.count("/") == 2
            and name.endswith(".png")):
        return True
    return name == f"release/docs/{version}.md"


def is_internal_path(path: str) -> bool:
    return path.startswith(INTERNAL_PREFIXES)


def inspect_docs_zip(path: str, version: str) -> dict:
    """Content gate for a release asset: docs bundle only, no build output.

    Returns {"ok", "problems", "members": {name: sha256}, "count"}.
    Checks are about *content*, so a repacked-but-identical zip still passes.
    """
    problems: list[str] = []
    members: dict[str, str] = {}
    if not os.path.isfile(path):
        return {"ok": False, "problems": [f"asset missing: {path}"], "members": {}, "count": 0}
    try:
        with zipfile.ZipFile(path) as z:
            bad = z.testzip()
            if bad:
                problems.append(f"corrupt member: {bad}")
            for info in z.infolist():
                name = info.filename
                if name.endswith("/"):
                    continue
                if name.startswith("/") or ".." in name.split("/"):
                    problems.append(f"unsafe path: {name}")
                low = name.lower()
                for marker in FORBIDDEN_ASSET_MARKERS:
                    if marker in low:
                        problems.append(f"build artifact in docs bundle: {name}")
                if is_internal_path(name):
                    problems.append(f"internal file in docs bundle: {name}")
                # Allowlist: anything that is not a doc/top-level file is refused,
                # even if it is not on the denylist (so internal tooling such as
                # studio/ can never be bundled into a release asset).
                if not _allowed_docs_member(name, version):
                    problems.append(f"not allowed in docs bundle: {name}")
                members[name] = hashlib.sha256(z.read(name)).hexdigest()
    except (zipfile.BadZipFile, OSError) as exc:
        return {"ok": False, "problems": [f"not a valid zip: {exc}"], "members": {}, "count": 0}
    if "README.md" not in members:
        problems.append("README.md missing from docs bundle")
    if not any(n.startswith("docs/") and n.endswith(".md") for n in members):
        problems.append("no docs/*.md in bundle")
    if f"release/docs/{version}.md" not in members:
        problems.append(f"release/docs/{version}.md missing (wrong version bundle?)")
    return {"ok": not problems, "problems": sorted(set(problems)),
            "members": members, "count": len(members)}


def compare_member_hashes(local: dict, remote: dict) -> list[str]:
    diffs = []
    for name in sorted(set(local) | set(remote)):
        if name not in remote:
            diffs.append(f"missing on GitHub: {name}")
        elif name not in local:
            diffs.append(f"extra on GitHub: {name}")
        elif local[name] != remote[name]:
            diffs.append(f"content differs: {name}")
    return diffs


class Transport:
    """Minimal HTTP transport (urllib). Tests inject a fake with the same API."""

    def request(self, method: str, url: str, headers: dict, data: Optional[bytes] = None):
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()


def load_token(root: str) -> str:
    """Token from env, else <root>/.secrets/github_token. Never hard-coded."""
    for key in ("GITHUB_TOKEN", "GH_TOKEN"):
        v = os.environ.get(key)
        if v:
            return v.strip()
    p = os.path.join(root, ".secrets", "github_token")
    if os.path.exists(p):
        with open(p, "r", encoding="utf-8") as fh:
            return fh.read().strip()
    return ""


class GitHubPublisher:
    def __init__(self, owner: str, repo: str, token: str = "",
                 api: str = "https://api.github.com",
                 uploads: str = "https://uploads.github.com",
                 transport: Optional[Transport] = None):
        self.owner = owner
        self.repo = repo
        self.token = token
        self.api = api.rstrip("/")
        self.uploads = uploads.rstrip("/")
        self.t = transport or Transport()

    # ------------------------------------------------------------ helpers
    def _headers(self, content_type: str = "application/json") -> dict:
        h = {"Accept": "application/vnd.github+json",
             "X-GitHub-Api-Version": "2022-11-28",
             "Content-Type": content_type,
             "User-Agent": "autonomic-ops-publisher"}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        return h

    def _json(self, status: int, raw: bytes) -> dict:
        try:
            return json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            return {"raw": raw.decode("utf-8", "replace")[:500], "status": status}

    def get_release_by_tag(self, tag: str) -> Optional[dict]:
        url = f"{self.api}/repos/{self.owner}/{self.repo}/releases/tags/{tag}"
        status, raw = self.t.request("GET", url, self._headers())
        if status == 404:
            return None
        if status >= 400:
            raise GitHubError(f"get_release_by_tag {status}: {self._json(status, raw)}")
        return self._json(status, raw)

    def get_ref(self, tag: str) -> Optional[dict]:
        """Tag ref (annotated tag object or lightweight commit), None if absent."""
        url = f"{self.api}/repos/{self.owner}/{self.repo}/git/ref/tags/{tag}"
        status, raw = self.t.request("GET", url, self._headers())
        if status == 404:
            return None
        if status >= 400:
            raise GitHubError(f"get_ref {status}: {self._json(status, raw)}")
        return self._json(status, raw)

    def resolve_tag_commit(self, tag: str) -> Optional[str]:
        ref = self.get_ref(tag)
        if not ref:
            return None
        obj = ref.get("object", {})
        sha, typ = obj.get("sha"), obj.get("type")
        if typ == "commit":
            return sha
        if typ == "tag" and sha:
            st, raw = self.t.request(
                "GET", f"{self.api}/repos/{self.owner}/{self.repo}/git/tags/{sha}",
                self._headers())
            if st >= 400:
                raise GitHubError(f"get_tag_object {st}: {self._json(st, raw)}")
            return self._json(st, raw).get("object", {}).get("sha")
        return None

    def tree_paths(self, commit_sha: str) -> tuple[list[str], bool]:
        """All blob paths of a commit tree, plus the API 'truncated' flag."""
        st, raw = self.t.request(
            "GET", f"{self.api}/repos/{self.owner}/{self.repo}/git/trees/{commit_sha}?recursive=1",
            self._headers())
        if st >= 400:
            raise GitHubError(f"tree {st}: {self._json(st, raw)}")
        data = self._json(st, raw)
        return ([i["path"] for i in data.get("tree", []) if i.get("type") == "blob"],
                bool(data.get("truncated")))

    def download_asset(self, asset: dict) -> bytes:
        url = asset.get("url") or asset.get("browser_download_url", "")
        if not url:
            raise GitHubError("asset has no url")
        h = self._headers("application/octet-stream")
        h["Accept"] = "application/octet-stream"
        st, raw = self.t.request("GET", url, h)
        if st >= 400:
            raise GitHubError(f"download_asset {st}: {raw[:200]}")
        return raw

    def plan(self, version: str) -> dict:
        tag = f"v{version}"
        existing = self.get_release_by_tag(tag)
        if existing:
            return {"ok": False, "reason": "release_exists_no_overwrite", "tag": tag,
                    "html_url": existing.get("html_url", ""),
                    "note": "该 tag 的 release 已存在；按不可覆盖原则拒绝，不会删除或替换旧版。"}
        return {"ok": True, "tag": tag, "action": "create_new_release"}

    # ------------------------------------------------------------ mutations
    def create_release(self, tag: str, name: str, body: str,
                       draft: bool = False, prerelease: bool = False,
                       target_commitish: str = "") -> dict:
        url = f"{self.api}/repos/{self.owner}/{self.repo}/releases"
        payload = {"tag_name": tag, "name": name, "body": body,
                   "draft": draft, "prerelease": prerelease,
                   "make_latest": "true"}
        if target_commitish:
            payload["target_commitish"] = target_commitish
        raw = json.dumps(payload).encode()
        status, resp = self.t.request("POST", url, self._headers(), raw)
        if status == 422:
            return {"ok": False, "reason": "release_exists_no_overwrite",
                    "detail": self._json(status, resp)}
        if status >= 400:
            raise GitHubError(f"create_release {status}: {self._json(status, resp)}")
        return {"ok": True, "release": self._json(status, resp)}

    def upload_asset(self, release: dict, path: str) -> dict:
        upload_url = release.get("upload_url", "")
        release_id = release.get("id")
        base = upload_url.split("{", 1)[0] if upload_url else \
            f"{self.uploads}/repos/{self.owner}/{self.repo}/releases/{release_id}/assets"
        name = os.path.basename(path)
        url = f"{base}?name={urllib.parse.quote(name)}"
        with open(path, "rb") as fh:
            data = fh.read()
        status, raw = self.t.request("POST", url,
                                     self._headers("application/octet-stream"), data)
        if status == 422:
            # same filename already exists -> refuse, never delete/replace
            return {"ok": False, "reason": "asset_exists_no_overwrite", "name": name,
                    "detail": self._json(status, raw)}
        if status >= 400:
            return {"ok": False, "reason": f"upload_failed:{status}",
                    "name": name, "detail": self._json(status, raw)}
        return {"ok": True, "asset": self._json(status, raw), "name": name}

    def verify_published(self, version: str, local_asset: str) -> dict:
        """Pull the published asset back and compare it to the local bundle.

        Compares per-file sha256, not the zip container bytes: GitHub may repack
        a zip on upload, and container size differing is not a content change.
        """
        tag = f"v{version}"
        rel = self.get_release_by_tag(tag)
        if not rel:
            return {"ok": False, "problems": [f"no release for {tag}"]}
        assets = rel.get("assets") or []
        if len(assets) != 1:
            return {"ok": False, "problems": [f"expected exactly 1 asset, got {len(assets)}"]}
        asset = assets[0]
        if asset.get("name") != os.path.basename(local_asset):
            return {"ok": False, "problems": [f"asset name {asset.get('name')!r} "
                                              f"!= {os.path.basename(local_asset)!r}"]}
        remote_bytes = self.download_asset(asset)
        try:
            with zipfile.ZipFile(io.BytesIO(remote_bytes)) as z:
                remote_members = {i.filename: hashlib.sha256(z.read(i.filename)).hexdigest()
                                  for i in z.infolist() if not i.filename.endswith("/")}
        except zipfile.BadZipFile as exc:
            return {"ok": False, "problems": [f"published asset is not a zip: {exc}"]}
        local = inspect_docs_zip(local_asset, version)
        problems = list(local["problems"]) + compare_member_hashes(local["members"], remote_members)
        return {"ok": not problems, "problems": problems, "files": len(remote_members),
                "state": asset.get("state"), "size": asset.get("size")}

    def publish(self, version: str, body: str, assets: list[str],
                dry_run: bool = True, draft: bool = False,
                expected_docs_sha256: str = "") -> dict:
        """Create a NEW release and upload assets. Never overwrites."""
        plan = self.plan(version)
        if not plan["ok"]:
            return {"ok": False, "dry_run": dry_run, **plan}

        pre = []
        inspected = []
        for a in assets:
            r = inspect_docs_zip(a, version)
            pre.extend(r["problems"])
            inspected.append(r)
        if pre:
            return {"ok": False, "dry_run": dry_run, "reason": "asset_content_rejected",
                    "problems": pre}

        # The bundle must carry the CURRENT release doc. This is what prevents
        # "docs were updated but the published asset still has the old notes".
        if expected_docs_sha256:
            member = f"release/docs/{version}.md"
            for a, r in zip(assets, inspected):
                got = (r.get("members") or {}).get(member)
                if not got:
                    return {"ok": False, "dry_run": dry_run,
                            "reason": "docs_missing_in_bundle",
                            "note": f"{os.path.basename(a)} 不含 {member}，拒绝发布。"}
                if got != expected_docs_sha256:
                    return {"ok": False, "dry_run": dry_run,
                            "reason": "docs_stale_bundle",
                            "expected": expected_docs_sha256,
                            "bundle": got,
                            "note": ("资产里的发布文档与当前 release/docs 不一致："
                                     "先重建 docs bundle（tools/build_docs_bundle.py）再发布。")}

        tag_commit = self.resolve_tag_commit(plan["tag"])
        if not tag_commit:
            return {"ok": False, "dry_run": dry_run, "reason": "tag_missing",
                    "note": (f"{plan['tag']} 不存在。先打标签并推送（标签发布后不可移动）："
                             f"git tag -a {plan['tag']} -m 'AutonomicOps {version}' && "
                             f"git push origin {plan['tag']}")}
        paths, truncated = self.tree_paths(tag_commit)
        internal = sorted(p for p in paths if is_internal_path(p))
        if truncated:
            return {"ok": False, "dry_run": dry_run, "reason": "tag_tree_truncated",
                    "note": "GitHub 树列表被截断，无法证明该 tag 不含内部文件；拒绝发布。"}
        if internal:
            return {"ok": False, "dry_run": dry_run, "reason": "tag_tree_has_internal_files",
                    "internal_paths": internal,
                    "note": "该 tag 的源码树含内部文件，先重建干净的 tag 再发布。"}

        if dry_run:
            return {"ok": True, "dry_run": True, "tag": plan["tag"], "would_create": True,
                    "tag_commit": tag_commit,
                    "assets": [os.path.basename(a) for a in assets],
                    "docs_sha256": expected_docs_sha256,
                    "note": "dry-run：未发出任何写请求"}
        if not self.token:
            return {"ok": False, "reason": "missing_token",
                    "note": "在 .secrets/github_token 或环境变量 GITHUB_TOKEN 提供 token"}
        created = self.create_release(plan["tag"], f"{version}", body, draft=draft,
                                      target_commitish=tag_commit)
        if not created["ok"]:
            return {"ok": False, "dry_run": False, **created}
        rel = created["release"]
        uploaded, failed = [], []
        for a in assets:
            r = self.upload_asset(rel, a)
            (uploaded if r["ok"] else failed).append(r)
        verdict = self.verify_published(version, assets[0]) if not failed else \
            {"ok": False, "problems": ["upload failed, nothing to verify"]}
        return {"ok": not failed and verdict["ok"], "dry_run": False,
                "published": True, "tag": plan["tag"],
                "tag_commit": tag_commit,
                "html_url": rel.get("html_url", ""),
                "uploaded": [u.get("name") for u in uploaded],
                "failed": failed,
                "verify": verdict,
                "docs_sha256": expected_docs_sha256,
                "note": ("" if verdict["ok"] else
                         "Release 已创建，但拉回核对未通过；不要把这次发布当作成功。")}

    # ------------------------------------------------------------ docs sync
    def commit_and_push_docs(self, root: str, files: list[str], message: str,
                             allow_push: bool = False) -> dict:
        """Commit and (only if allow_push) push documentation. Default: no push."""
        if not allow_push:
            return {"ok": True, "pushed": False,
                    "note": "dry-run：仅计划，不 commit/push"}
        cmds = [["git", "add", *files],
                ["git", "commit", "-m", message]]
        for cmd in cmds:
            p = subprocess.run(cmd, cwd=root, capture_output=True, text=True)
            if p.returncode != 0:
                return {"ok": False, "pushed": False, "cmd": cmd,
                        "stderr": p.stderr[-500:]}
        p = subprocess.run(["git", "push", "origin", "HEAD"], cwd=root,
                           capture_output=True, text=True)
        return {"ok": p.returncode == 0, "pushed": p.returncode == 0,
                "stderr": p.stderr[-500:]}
