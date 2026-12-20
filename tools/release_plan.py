"""Read-only release readiness check for a version.

    python tools/release_plan.py --version <version>

Prints a checklist and the exact next commands. It never writes, tags or
publishes. Exit code 0 = READY, 1 = BLOCKED.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))


def _git_exe():
    """Resolve git for hosts where the launcher PATH has no git on it."""
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        from release_version import git_exe
        return git_exe()
    except Exception:  # noqa: BLE001
        return "git"


def sh(*args):
    argv = list(args)
    if argv and argv[0] == "git":
        argv[0] = _git_exe()
    p = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for c in iter(lambda: fh.read(65536), b""):
            h.update(c)
    return h.hexdigest()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", required=True)
    ap.add_argument("--allow", action="append", default=[],
                    help="path allowed to be dirty (the files this run will commit)")
    args = ap.parse_args(argv)
    v = args.version
    checks, blockers = [], []

    def add(name, ok, detail):
        checks.append((name, ok, detail))
        if not ok:
            blockers.append(name)

    # 1) release doc
    doc = os.path.join(ROOT, "release", "docs", f"{v}.md")
    doc_ok = os.path.isfile(doc)
    doc_sha = sha256_file(doc) if doc_ok else ""
    add("release/docs 存在", doc_ok, f"release/docs/{v}.md" + (f"  sha256={doc_sha[:16]}…" if doc_ok else " 缺失"))

    # 2) docs bundle and its embedded doc hash
    bundle = os.path.join(ROOT, "release", "dist", f"AutonomicOps-{v}-docs.zip")
    b_ok = os.path.isfile(bundle)
    b_doc = ""
    if b_ok:
        try:
            with zipfile.ZipFile(bundle) as zf:
                m = f"release/docs/{v}.md"
                if m in zf.namelist():
                    b_doc = hashlib.sha256(zf.read(m)).hexdigest()
        except Exception:  # noqa: BLE001
            b_ok = False
    add("docs bundle 存在", b_ok, os.path.basename(bundle) if b_ok else "缺失（先 build_docs_bundle）")
    add("bundle 内文档 = 当前文档", bool(doc_sha and b_doc == doc_sha),
        "一致" if doc_sha and b_doc == doc_sha else "不一致或缺失（重建 bundle）")

    # 3) the release doc must be tracked (otherwise it is not in the tag)
    rc, out = sh("git", "ls-files", "--error-unmatch", f"release/docs/{v}.md")
    tracked = (rc == 0 and out.strip().endswith(f"release/docs/{v}.md"))
    add("版本文档已被 git 跟踪", tracked,
        f"release/docs/{v}.md 已跟踪" if tracked
        else f"未跟踪（.gitignore 排除了它）：加 '!release/docs/{v}.md' 后 git add")

    # 4) working tree clean
    rc, out = sh("git", "status", "--porcelain")
    dirty = []
    for line in out.splitlines():
        if not line.strip():
            continue
        path = line[3:].strip().strip('"')
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        if path not in args.allow:
            dirty.append(path)
    clean = (rc == 0 and not dirty)
    add("工作区干净", clean, "clean" if clean else (dirty[0][:80] + " …"))

    # 5) tag must not exist (tags are immutable)
    rc, out = sh("git", "tag", "-l", f"v{v}")
    tag_exists = bool(out.strip())
    add("tag 尚不存在（不可移动）", not tag_exists, f"v{v} 已存在" if tag_exists else f"v{v} 可用")

    # 6) remote release must not exist
    try:
        from autonomic import github_publish as gp
        tok = gp.load_token(ROOT)
        owner, repo = "", ""
        rc, out = sh("git", "remote", "get-url", "origin")
        import re
        m = re.search(r"github\.com[:/]([^/]+)/([^/.]+)", out)
        if m:
            owner, repo = m.group(1), m.group(2)
        if owner and tok:
            plan = gp.GitHubPublisher(owner, repo, tok).plan(v)
            add("远端无同名 Release", plan.get("ok", False),
                plan.get("reason", "可创建"))
        else:
            add("远端无同名 Release", True, "跳过（无 token/remote）")
    except Exception as exc:  # noqa: BLE001
        add("远端无同名 Release", False, f"无法检查远端: {exc}")

    print(f"版本 {v} 发布就绪检查\n" + "=" * 46)
    for name, ok, detail in checks:
        print(f"[{'OK ' if ok else 'BLOCK'}] {name}: {detail}")
    print("=" * 46)
    if blockers:
        print("结论: BLOCKED -> " + ", ".join(blockers))
        print("\n下一步：")
        if not doc_ok:
            print(f"  1) 先写 release/docs/{v}.md（或 python tools/gen_version_docs.py）")
        if not b_ok or (doc_sha and b_doc != doc_sha):
            print(f"  2) python tools/build_docs_bundle.py --version {v}")
        if not clean:
            print("  3) 提交当前改动（只提交产品/文档，勿带内部文件）")
        if tag_exists:
            print(f"  4) v{v} 已存在：标签不可移动，换版本号或走撤回流程")
        return 1
    print("结论: READY")
    print(f"""
下一步（按顺序）：
  1) git add release/docs/{v}.md release/release.yaml && git commit -m "release: {v}"
  2) git tag -a v{v} -m "AutonomicOps {v}"        # 标签一旦推送不可移动
  3) git push origin main --follow-tags
  4) python tools/publish_release.py --version {v} \\
       --asset release/dist/AutonomicOps-{v}-docs.zip --confirm PUBLISH
  5) python tools/verify_remote.py --version {v}
  6) 预览：AO_STUDIO_DIR=<studio 目录> python -m studio.app
     打开 http://127.0.0.1:8765/release/{v}
""")
    return 0


if __name__ == "__main__":
    sys.exit(main())
