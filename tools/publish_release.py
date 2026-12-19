"""One-command release helper. Publishing MUST go through the release studio.

    python tools/publish_release.py --version 1.0.1 --asset release/dist/AutonomicOps-1.0.1-docs.zip
    python tools/publish_release.py --version 1.0.1 --asset ... --confirm PUBLISH

The studio (`studio.core.ReleaseStudio.publish_github`) is the only verified
release path. It is maintained outside this repository as an internal tool,
not a product artifact; locate it with ``AO_STUDIO_DIR`` (the directory that
CONTAINS the ``studio`` package). If the variable is unset or the studio
cannot be found this script FAILS LOUDLY - it never silently falls back to a
second, unverified publishing path.

Safety (enforced by the studio / github_publish layer):
  * asset allowlist: only ``AutonomicOps-<version>-docs.zip``;
  * asset content is unpacked and checked (docs only, no EXE/portable/internal);
  * the git tag must exist and its tree must contain no internal files;
  * an existing release for the tag is refused (no overwrite, no delete);
  * without --confirm PUBLISH no mutating request is sent;
  * after a real publish the asset is downloaded back and compared per file.
"""
import argparse
import hashlib
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _validate_asset(version: str, asset: str) -> str:
    if not asset:
        return "no asset: a product docs bundle is required"
    base = os.path.basename(asset)
    if base != f"AutonomicOps-{version}-docs.zip":
        return (f"asset rejected: {base!r} is not the product docs bundle "
                f"(expected AutonomicOps-{version}-docs.zip). Publisher/EXE/portable "
                f"artifacts are never release assets.")
    if not os.path.isfile(asset):
        return f"asset missing: {asset}"
    return ""


def _studio_dir() -> str:
    """The one studio location: the directory named by AO_STUDIO_DIR.

    There is no fallback: choosing a different directory than the one named
    would run a different copy of the publisher.
    """
    env = os.environ.get("AO_STUDIO_DIR", "").strip()
    if not env:
        raise SystemExit("AO_STUDIO_DIR is not set: publish requires the "
                         "directory that contains the studio package")
    return os.path.abspath(env)


def _load_studio():
    """Import ReleaseStudio from the studio directory; fail loudly if absent."""
    base = _studio_dir()
    pkg = os.path.join(base, "studio", "core.py")
    if not os.path.isfile(pkg):
        raise SystemExit(
            "release studio not found. Publishing must go through studio.core.ReleaseStudio.\n"
            f"Looked for: {pkg}\n"
            "Set AO_STUDIO_DIR to the directory that contains the 'studio' package.")
    if base not in sys.path:
        sys.path.insert(0, base)
    try:
        from studio.core import ReleaseStudio  # noqa: WPS433
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(f"release studio found at {base} but failed to import: {exc}")
    return ReleaseStudio, base


def _notes(version: str, body_file: str) -> str:
    if body_file:
        with open(body_file, encoding="utf-8") as fh:
            return fh.read()
    p = os.path.join(ROOT, "release", "docs", f"{version}.md")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as fh:
            return fh.read()
    raise SystemExit(f"no release notes: write release/docs/{version}.md or pass --body-file")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", required=True)
    ap.add_argument("--asset", action="append", default=[])
    ap.add_argument("--body-file", default="")
    ap.add_argument("--confirm", default="", help="must be exactly PUBLISH to really publish")
    args = ap.parse_args(argv)

    if not args.asset:
        print("[refused] no asset: only the product docs bundle may be attached.")
        return 1

    # Early, explicit asset checks (the studio repeats them as the real gate).
    from autonomic import github_publish as gp  # noqa: E402
    for asset in args.asset:
        problem = _validate_asset(args.version, asset)
        if problem:
            print(f"[refused] {problem}")
            return 1
        content = gp.inspect_docs_zip(asset, args.version)
        if not content["ok"]:
            print("[refused] 资产内容不合规：")
            for p in content["problems"]:
                print("  - " + p)
            return 1
        print(f"[asset] {os.path.basename(asset)}  {content['count']} files  "
              f"sha256={_sha256(asset)[:16]}…")

    ReleaseStudio, studio_dir = _load_studio()
    print(f"[studio] {studio_dir}")
    studio = ReleaseStudio(ROOT)
    body = _notes(args.version, args.body_file)
    dry = args.confirm != "PUBLISH"
    plan = studio.publish_github(args.version, args.asset, body=body, dry_run=dry)
    print(json.dumps(plan, indent=2, ensure_ascii=False))

    if dry:
        print("\n[dry-run] 未发布。确认无误后加 --confirm PUBLISH。")
        return 0 if plan.get("ok") else 1
    if not plan.get("ok"):
        if plan.get("published"):
            print("\n[published-but-unverified] Release 已创建，但拉回核对失败："
                  f"{plan.get('verify', {}).get('problems')}")
        return 1
    print("\n[verified] 已拉取远端资产并与本地逐文件比对，内容一致。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
