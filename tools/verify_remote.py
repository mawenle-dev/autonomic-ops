"""Verify what is actually public: releases, assets, and the tree at refs.

Read-only. Downloads every release asset, opens the zip, and checks:
  * only the published tags exist; each has exactly one asset named
    `AutonomicOps-<version>-docs.zip`;
  * the zip contains product docs only - no EXE/portable/build output, no
    future-version docs, no internal notes;
  * release notes do not advertise unpublished versions or a portable publisher;
  * the tree at each tag / main does not contain internal files
    (account binding, audit-report, receipts, future version ledgers, docs/human,
    docs/memory, docs/handover, snapshots, portable).

Usage:
    python tools/verify_remote.py [--out report.json]

Exit code 0 = all checks pass, 1 = at least one problem.
"""
import argparse
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
API = "https://api.github.com"
REPO = "mawenle-dev/autonomic-ops"
PUBLISHED = ("v1.0.0", "v1.0.1", "v1.0.2", "v1.0.3", "v1.0.4")
INTERNAL_PREFIXES = (
    "config/account.json", "audit-report.json", "release/receipts/",
    "release/portable/", "release/dist/", "release/snapshots/",
    "release/versions.yaml", "docs/human/", "docs/memory/", "docs/handover/",
    "docs/precut/", ".secrets/", "_lab/", "backup/", "KNOWN_GAPS.md",
)
FUTURE_DOC = re.compile(r"release/docs/(\d+)\.(\d+)\.(\d+)\.md$")
ASSET_RE = re.compile(r"AutonomicOps-(\d+\.\d+\.\d+)-docs\.zip$")


def token() -> str:
    p = os.path.join(ROOT, ".secrets", "github_token")
    with open(p, encoding="utf-8") as fh:
        return fh.read().strip()


TOKEN = token()
HEADERS = {"Authorization": "Bearer " + TOKEN, "User-Agent": "ao-verify",
           "Accept": "application/vnd.github+json"}


def get(path: str, raw: bool = False):
    req = urllib.request.Request(API + path, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=60) as r:
        body = r.read()
        return body if raw else json.loads(body.decode() or "{}")


def walk_tree(ref: str, path: str = "") -> list:
    """Recursive contents listing at a ref (trees API 404s on this repo's tags)."""
    url = "/repos/%s/contents%s?ref=%s" % (REPO, "/" + path if path else "", ref)
    items = get(url)
    out = []
    for it in items:
        if it["type"] == "dir":
            out.extend(walk_tree(ref, it["path"]))
        else:
            out.append({"path": it["path"], "size": it["size"], "sha": it["sha"]})
    return out


def internal_hits(paths):
    hits = []
    for p in paths:
        if any(p == pre or (pre.endswith("/") and p.startswith(pre)) for pre in INTERNAL_PREFIXES):
            hits.append(p)
    return hits


def zip_problems(blob: bytes, version: str):
    problems = []
    if not zipfile.is_zipfile(io.BytesIO(blob)):
        return ["asset is not a zip"]
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        names = [n for n in z.namelist() if not n.endswith("/")]
        if not names:
            problems.append("zip is empty")
        for n in names:
            low = n.lower()
            if low.endswith((".exe", ".msi", ".bat", ".vbs", ".cmd", ".spec")):
                problems.append("executable in docs asset: " + n)
            if "portable" in low or "publisher" in low:
                problems.append("portable/publisher artifact: " + n)
            m = FUTURE_DOC.search(n)
            if m:
                v = tuple(int(x) for x in m.groups())
                if v > tuple(int(x) for x in version.split(".")):
                    problems.append("future-version doc in asset: " + n)
            if n.startswith(("release/receipts/", "docs/human/", "docs/memory/", "docs/handover/")):
                problems.append("internal doc in asset: " + n)
        if not any(n.endswith("README.md") for n in names):
            problems.append("README.md missing from docs asset")
    return problems


def check_release(rel):
    tag = rel["tag_name"]
    problems = []
    if rel.get("draft") or rel.get("prerelease"):
        problems.append("release is draft/prerelease")
    assets = rel.get("assets", [])
    if len(assets) != 1:
        problems.append("expected exactly 1 asset, found %d: %s"
                        % (len(assets), [a["name"] for a in assets]))
    for a in assets:
        m = ASSET_RE.match(a["name"])
        if not m:
            problems.append("unexpected asset name: " + a["name"])
            continue
        ver = m.group(1)
        if "v" + ver != tag:
            problems.append("asset %s does not match tag %s" % (a["name"], tag))
        req = urllib.request.Request(a["browser_download_url"],
                                     headers={"Authorization": "Bearer " + TOKEN,
                                              "User-Agent": "ao-verify"})
        with urllib.request.urlopen(req, timeout=120) as r:
            blob = r.read()
        problems.extend(zip_problems(blob, ver))
    body = rel.get("body") or ""
    cur = tuple(int(x) for x in tag.lstrip("v").split("."))
    future = [m.group(1) for m in re.finditer(r"(?<![\d.])(\d+\.\d+\.\d+)(?![\d.])", body)
              if tuple(int(x) for x in m.group(1).split(".")) > cur]
    if future or re.search(r"下一版|roadmap", body, re.I):
        problems.append("release notes mention unpublished versions"
                        + (": " + ", ".join(future[:3]) if future else ""))
    if re.search(r"发布器|publisher|portable|EXE", body, re.I):
        problems.append("release notes advertise a portable publisher/EXE")
    return problems


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "verify-report.json"))
    args = ap.parse_args()
    report = {"releases": {}, "tags": {}, "main": {}, "ok": True}

    rels = get("/repos/%s/releases" % REPO)
    tags = sorted(r["tag_name"] for r in rels)
    report["release_tags"] = tags
    if tags != sorted(PUBLISHED):
        report["ok"] = False
        report.setdefault("global_problems", []).append(
            "unexpected release set: %s (expected %s)" % (tags, sorted(PUBLISHED)))

    for rel in rels:
        problems = check_release(rel)
        report["releases"][rel["tag_name"]] = {
            "assets": [{"name": a["name"], "size": a["size"]} for a in rel.get("assets", [])],
            "problems": problems,
        }
        if problems:
            report["ok"] = False

    for tag in PUBLISHED:
        paths = [p["path"] for p in walk_tree(tag)]
        hits = internal_hits(paths)
        report["tags"][tag] = {"files": len(paths), "internal_paths": hits}
        if hits:
            report["ok"] = False
        if any(p.startswith("release/docs/") and FUTURE_DOC.search(p) and
               tuple(int(x) for x in FUTURE_DOC.search(p).groups()) >
               tuple(int(x) for x in tag.lstrip("v").split(".")) for p in paths):
            report["tags"][tag]["future_docs"] = True
            report["ok"] = False

    main_paths = [p["path"] for p in walk_tree("main")]
    hits = internal_hits(main_paths)
    report["main"] = {"files": len(main_paths), "internal_paths": hits}
    if hits:
        report["ok"] = False

    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print("\nVERIFY:", "PASS" if report["ok"] else "FAIL", "->", args.out)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
