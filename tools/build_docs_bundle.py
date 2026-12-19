"""Build the user-facing documentation bundle attached to a GitHub release.

Only documentation is included: no source, no release studio, no secrets, no
internal work logs (`docs/human|handover|memory|precut` are never included).
GitHub already generates source archives from the tag.
"""
from __future__ import annotations

import argparse
import glob
import os
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

TOP_FILES = [
    "README.md", "README.en.md", "DISCLAIMER.md",
    "SECURITY.md", "CONTRIBUTING.md", "LICENSE",
]

# Flat docs only (no internal subdirectories) + screenshots.
FLAT_DOC_GLOB = "docs/*.md"
SCREENSHOT_GLOB = "docs/screenshots/*.png"


def collect(version: str) -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    # README is required by inspect_docs_zip for every version, including 1.0.0.
    skip = set()
    required = [*TOP_FILES, f"release/docs/{version}.md"]
    for name in required:
        p = os.path.join(ROOT, name)
        if name in skip:
            continue
        if not os.path.exists(p):
            raise SystemExit(f"required public file missing: {name}")
        items.append((p, name))
    for pattern in (FLAT_DOC_GLOB, SCREENSHOT_GLOB):
        for p in sorted(glob.glob(os.path.join(ROOT, pattern.replace("/", os.sep)))):
            rel = os.path.relpath(p, ROOT).replace(os.sep, "/")
            items.append((p, rel))
    return items


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", required=True)
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    out = args.out or os.path.join(ROOT, "release", "dist",
                                   f"AutonomicOps-{args.version}-docs.zip")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    items = collect(args.version)
    names = [rel for _src, rel in items]
    internal = [n for n in names if n.startswith(("docs/human/", "docs/handover/",
                                                   "docs/memory/", "docs/precut/"))]
    if internal:
        raise SystemExit(f"internal docs would be bundled: {internal}")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for src, rel in sorted(items, key=lambda x: x[1]):
            zf.write(src, rel)
    import hashlib
    digest = hashlib.sha256(open(out, "rb").read()).hexdigest()
    print({"ok": True, "version": args.version, "files": len(items),
           "zip": out, "bytes": os.path.getsize(out), "sha256": digest})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
