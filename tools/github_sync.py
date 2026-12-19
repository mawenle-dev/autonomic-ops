"""Sync the local HEAD to the remote repository via the GitHub Git Data API.

Rebuilds the remote *main* tree from local HEAD, including deletions, through
the Git Data API.

Rules:
  * main only. Tags are immutable: this tool refuses any `--tag` request, because
    force-moving a published tag silently rewrites a released version.
  * internal paths are never published. A tracked-but-internal file
    (`config/account.json`, `audit-report.json`, `release/receipts/`, ...) is
    excluded and reported, so "what gets uploaded" is an explicit list, not
    "the whole folder".

Usage:
    python tools/github_sync.py

Token: read from .secrets/github_token (never committed). Requires reachable
api.github.com.
"""
import argparse
import base64
import json
import os
import subprocess
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = "mawenle-dev/autonomic-ops"
API = "https://api.github.com"

# Never publish these, even if they are tracked: local account binding, local
# audit output, per-release receipts (they contain absolute local paths), and
# the portable-builder output tree.
PUBLIC_DENY = (
    "config/account.json",
    "audit-report.json",
    "release/receipts/",
    "release/portable/",
    "release/dist/",
    "release/snapshots/",
    "release/versions.yaml",
    "release/release.yaml",
    "docs/precut/",
    "docs/human/",
    "docs/memory/",
    "docs/handover/",
    ".secrets/",
    "_lab/",
    "backup/",
)


def _is_internal(path: str) -> bool:
    for prefix in PUBLIC_DENY:
        if prefix.endswith("/"):
            if path.startswith(prefix):
                return True
        elif path == prefix:
            return True
    return False


def token():
    with open(os.path.join(ROOT, ".secrets", "github_token"), encoding="utf-8") as fh:
        return fh.read().strip()


def call(method, path, body=None, api=API):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(api + path, data=data, method=method, headers={
        "Authorization": "Bearer " + token(),
        "Accept": "application/vnd.github+json",
        "Content-Type": "application/json",
        "User-Agent": "autonomic-ops-sync",
    })
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        body = e.read()
        try:
            return e.code, json.loads(body.decode() or "{}")
        except Exception:
            return e.code, {"raw": body[:200]}


def _wsl_path(path: str) -> str:
    """Translate an absolute Windows path to its WSL /mnt/<drive> form."""
    path = os.path.abspath(path)
    drive, rest = os.path.splitdrive(path)
    if not drive:
        return path.replace("\\", "/")
    return "/mnt/" + drive[0].lower() + rest.replace("\\", "/")


def git(*args):
    """git from PATH, or git inside WSL when this host has no Windows git."""
    base = ["git", "-c", "core.quotepath=false", *args]
    try:
        return subprocess.run(base, cwd=ROOT, capture_output=True, text=True,
                              check=True).stdout.strip()
    except FileNotFoundError:
        wsl_root = _wsl_path(ROOT)
        out = subprocess.run(["wsl", "git", "-c", "core.quotepath=false", "-C", wsl_root, *args],
                             capture_output=True, text=True, check=True).stdout
        return out.strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", action="append", default=[],
                    help="ignored; present only to reject old invocations")
    args = ap.parse_args()
    if args.tag:
        raise SystemExit(
            "refused: published tags are immutable; this tool never moves a tag "
            f"({', '.join(args.tag)}). Publish a new version instead of rewriting an old one.")

    c, ref = call("GET", f"/repos/{REPO}/git/ref/heads/main")
    if c != 200:
        raise SystemExit(f"main ref: {c} {ref}")
    base_sha = ref["object"]["sha"]
    c, commit = call("GET", f"/repos/{REPO}/git/commits/{base_sha}")
    base_tree = commit["tree"]["sha"]
    c, rtree = call("GET", f"/repos/{REPO}/git/trees/{base_tree}?recursive=1")
    remote = {e["path"]: e["sha"] for e in rtree.get("tree", []) if e.get("type") == "blob"}
    local = {p: git("rev-parse", f"HEAD:{p}")
             for p in git("ls-tree", "-r", "--name-only", "HEAD").splitlines() if p}
    skipped = sorted(p for p in local if _is_internal(p))
    local = {p: h for p, h in local.items() if not _is_internal(p)}
    print(f"excluded_internal={len(skipped)}")
    for p in skipped:
        print(f"  skip {p}")

    entries = [{"path": p, "mode": "100644", "type": "blob", "sha": None}
               for p in sorted(set(remote) - set(local))]
    ups = 0
    for p, h in local.items():
        if remote.get(p) == h:
            continue
        with open(os.path.join(ROOT, p), "rb") as fh:
            content = base64.b64encode(fh.read()).decode()
        c, blob = call("POST", f"/repos/{REPO}/git/blobs",
                       {"content": content, "encoding": "base64"})
        if c not in (200, 201):
            raise SystemExit(f"blob {p}: {c} {blob}")
        entries.append({"path": p,
                        "mode": "100755" if os.access(os.path.join(ROOT, p), os.X_OK) else "100644",
                        "type": "blob", "sha": blob["sha"]})
        ups += 1
    print(f"delete={len(entries)-ups} upsert={ups}")

    c, tree = call("POST", f"/repos/{REPO}/git/trees", {"base_tree": base_tree, "tree": entries})
    if c not in (200, 201):
        raise SystemExit(f"tree: {c} {tree}")
    msg = git("log", "-1", "--format=%s", "HEAD")
    c, new = call("POST", f"/repos/{REPO}/git/commits", {
        "message": msg, "tree": tree["sha"], "parents": [base_sha],
        "author": {"name": "AutonomicOps Maintainer", "email": "maintainer@autonomic-ops.invalid"},
        "committer": {"name": "AutonomicOps Maintainer", "email": "maintainer@autonomic-ops.invalid"}})
    if c not in (200, 201):
        raise SystemExit(f"commit: {c} {new}")
    c, r = call("PATCH", f"/repos/{REPO}/git/refs/heads/main", {"sha": new["sha"], "force": True})
    if c not in (200, 201):
        raise SystemExit(f"ref main: {c} {r}")
    print("main", new["sha"])
    if args.tag:
        # Unreachable: rejected at parse time. Kept as a hard stop if refactored.
        raise SystemExit("refused: tags are immutable; no tag was moved")


if __name__ == "__main__":
    main()
