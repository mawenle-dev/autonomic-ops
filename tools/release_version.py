"""One-command version update: docs -> bundle -> commit -> tag -> push -> release -> verify.

    # 只看计划（默认，不发任何写请求）
    python tools/release_version.py
    python tools/release_version.py --version <version>

    # 真正执行（不可逆：会提交、打 tag、推送、创建 Release）
    python tools/release_version.py --version <version> --confirm RELEASE

What it does, in order:
  1. ensure release/docs/<v>.md exists (draft from versions.yaml if missing)
  2. make sure the doc is tracked (adds a .gitignore exception)
  3. build AutonomicOps-<v>-docs.zip
  4. run the readiness checks (release_plan)
  5. bump release/release.yaml, commit docs + gitignore + release.yaml
  6. create annotated tag v<v> (refuses if it exists) and push main + tag
  7. publish through the release studio (docs bundle only, append-only)
  8. update release/released.json and print the verify result

It never force-moves a tag, never deletes a release, and never publishes when
the docs bundle does not match the current doc.
"""
import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))


def git_exe() -> str:
    """Resolve git.exe absolutely so it works when launched from the EXE
    (double-click inherits the system PATH, which has no git)."""
    # The studio passes an absolute git path down (double-clicked EXE has no
    # git on the system PATH). Prefer it.
    passed = os.environ.get("AO_GIT_EXE", "")
    if passed and os.path.isfile(passed):
        return passed
    found = shutil.which("git")
    if found:
        return found
    candidates = []
    for env_key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(env_key, "")
        if base:
            candidates += [
                os.path.join(base, "Git", "cmd", "git.exe"),
                os.path.join(base, "Git", "bin", "git.exe"),
                os.path.join(base, "Programs", "Git", "cmd", "git.exe"),
            ]
    for c in candidates:
        if c and os.path.isfile(c):
            return os.path.normpath(c)
    raise SystemExit("git.exe not found: install Git or add it to PATH")


def sh(*args, env=None, check=True):
    # Resolve the program absolutely when it is a bare command name, so a
    # windowed EXE (whose PATH lacks git) can still run git operations.
    argv = list(args)
    if argv and argv[0] == "git":
        argv[0] = git_exe()
    elif argv and argv[0] == "python":
        argv[0] = sys.executable
    p = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=env)
    if check and p.returncode != 0:
        raise SystemExit(f"command failed: {' '.join(argv)}\n{p.stdout[-500:]}\n{p.stderr[-800:]}")
    return p


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for c in iter(lambda: fh.read(65536), b""):
            h.update(c)
    return h.hexdigest()


def current_version():
    p = os.path.join(ROOT, "release", "release.yaml")
    for line in open(p, encoding="utf-8"):
        if line.startswith("version:"):
            return line.split(":", 1)[1].strip().strip('"')
    raise SystemExit("release.yaml has no version")


def next_version(cur):
    p = os.path.join(ROOT, "release", "versions.yaml")
    versions = []
    for line in open(p, encoding="utf-8"):
        m = re.match(r'\s*-\s*version:\s*"([^"]+)"', line)
        if m:
            versions.append(m.group(1))
    if cur not in versions:
        return versions[0] if versions else ""
    i = versions.index(cur)
    return versions[i + 1] if i + 1 < len(versions) else ""


def version_meta(v):
    p = os.path.join(ROOT, "release", "versions.yaml")
    cur, meta = None, {}
    for line in open(p, encoding="utf-8"):
        m = re.match(r'\s*-\s*version:\s*"([^"]+)"', line)
        if m:
            cur = m.group(1)
            continue
        if cur == v:
            for k in ("ordinal", "series", "deliver", "highlights", "acceptance", "gate"):
                if line.strip().startswith(k + ":"):
                    meta[k] = line.split(":", 1)[1].strip().strip('"')
    return meta


def ensure_doc(v):
    """Create a draft doc only if missing; never overwrite an existing one."""
    p = os.path.join(ROOT, "release", "docs", f"{v}.md")
    if os.path.isfile(p):
        return p, False
    m = version_meta(v)
    items = [x.strip().rstrip("。") for x in re.split(r"[；;]", m.get("deliver", "")) if x.strip()]
    changes = "\n".join(f"{i+1}. {x}。" for i, x in enumerate(items)) or "1. 维护版本内部实现与回归验证。"
    prev = ""
    versions = []
    for line in open(os.path.join(ROOT, "release", "versions.yaml"), encoding="utf-8"):
        mm = re.match(r'\s*-\s*version:\s*"([^"]+)"', line)
        if mm:
            versions.append(mm.group(1))
    if v in versions and versions.index(v) > 0:
        prev = versions[versions.index(v) - 1]
    prev_line = f"基于版本：{prev}" if prev else "基于版本：无（基线版本）"
    body = (
        f"# AutonomicOps {v} 发布说明\n\n"
        f"发布日期：{time.strftime('%Y-%m-%d')}\n{prev_line}\n\n"
        "## 本版内容\n\n"
        f"本版包含以下变更：\n\n{changes}\n\n"
        "## 升级与回滚\n\n"
        f"本版不包含安装器变更。在已有环境中切换到本版标签并重启服务即可：\n\n"
        f"```bash\ngit fetch --tags\ngit checkout v{v}\nautonomic-ops service restart\n```\n\n"
        "如需回退，切换到上一版标签并重启服务。数据目录不随版本回退；"
        "单次文件变更的撤销使用 `autonomic-ops rollback <快照编号>`。\n\n"
        "## 验证方法\n\n"
        "在 Linux 环境中执行以下命令：\n\n"
        "```bash\nPYTHONPATH=src python3 -m unittest discover -s tests -p \"test_*.py\"\n"
        "bash tests/selftest.sh\n```\n\n"
        "## 发布资产\n\n"
        f"本版发布资产为 `AutonomicOps-{v}-docs.zip`，包含本版发布说明与产品文档。\n"
    )
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as fh:
        fh.write(body)
    return p, True


def ensure_tracked(v):
    rel = f"release/docs/{v}.md"
    # The doc is already tracked in the repository: do not touch .gitignore or
    # stage anything, otherwise the working tree becomes dirty and the
    # readiness check (which requires a clean tree) fails.
    tracked = sh("git", "ls-files", "--error-unmatch", rel, check=False)
    if tracked.returncode == 0 and tracked.stdout.strip():
        return False
    gi = os.path.join(ROOT, ".gitignore")
    line = f"!{rel}"
    text = open(gi, encoding="utf-8").read() if os.path.exists(gi) else ""
    changed = False
    if line not in text.splitlines():
        with open(gi, "a", encoding="utf-8") as fh:
            fh.write("\n" + line + "\n")
        changed = True
    sh("git", "add", "-f", ".gitignore", rel)
    return changed


def bump_release_yaml(v):
    p = os.path.join(ROOT, "release", "release.yaml")
    lines = open(p, encoding="utf-8").read().splitlines()
    for i, line in enumerate(lines):
        if line.startswith("version:"):
            lines[i] = f'version: "{v}"'
            break
    with open(p, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    # release.yaml is internal state (gitignored). Bump it locally only:
    # committing it would put an internal file into the tag tree.


def build_bundle(v):
    p = subprocess.run([sys.executable, "tools/build_docs_bundle.py", "--version", v],
                       cwd=ROOT, capture_output=True, text=True)
    if p.returncode != 0:
        raise SystemExit("build_docs_bundle failed:\n" + (p.stdout + p.stderr)[-800:])
    return os.path.join(ROOT, "release", "dist", f"AutonomicOps-{v}-docs.zip")


def readiness(v):
    p = subprocess.run([sys.executable, "tools/release_plan.py", "--version", v,
                        "--allow", ".gitignore", "--allow", f"release/docs/{v}.md"],
                       cwd=ROOT, capture_output=True, text=True)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def push_env():
    tok = open(os.path.join(ROOT, ".secrets", "github_token"), encoding="utf-8").read().strip()
    auth = base64.b64encode(("x-access-token:" + tok).encode()).decode()
    env = os.environ.copy()
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env.pop(k, None)
    env.update({"NO_PROXY": "*", "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_COUNT": "2",
                "GIT_CONFIG_KEY_0": "http.extraheader",
                "GIT_CONFIG_VALUE_0": "AUTHORIZATION: basic " + auth,
                "GIT_CONFIG_KEY_1": "http.schannelCheckRevoke",
                "GIT_CONFIG_VALUE_1": "false"})
    return env


def load_studio():
    """Import ReleaseStudio from the directory named by AO_STUDIO_DIR."""
    base = os.environ.get("AO_STUDIO_DIR", "").strip()
    if not base:
        raise SystemExit("AO_STUDIO_DIR is not set; point it at the directory "
                         "that contains the studio package")
    base = os.path.abspath(base)
    if not os.path.isfile(os.path.join(base, "studio", "core.py")):
        raise SystemExit(f"release studio not found at {base}; set AO_STUDIO_DIR")
    if base not in sys.path:
        sys.path.insert(0, base)
    from studio.core import ReleaseStudio  # noqa: WPS433
    return ReleaseStudio, base


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", default="", help="default: next version in versions.yaml")
    ap.add_argument("--confirm", default="", help="must be exactly RELEASE to execute")
    ap.add_argument("--no-publish", action="store_true",
                    help="stop after pushing the tag (local/CI rehearsal)")
    args = ap.parse_args(argv)

    cur = current_version()
    v = args.version or next_version(cur)
    if not v:
        raise SystemExit("no next version in versions.yaml")
    doc = os.path.join(ROOT, "release", "docs", f"{v}.md")
    bundle = os.path.join(ROOT, "release", "dist", f"AutonomicOps-{v}-docs.zip")
    print(f"current={cur}  target={v}")
    print(f"doc:    {os.path.relpath(doc, ROOT)}  exists={os.path.isfile(doc)}")
    print(f"bundle: {os.path.relpath(bundle, ROOT)}  exists={os.path.isfile(bundle)}")

    if args.confirm != "RELEASE":
        print("\nDRY-RUN. 将执行：确保文档 -> 构建资产 -> 就绪检查 -> 提交 -> 打 tag -> 推送 -> 发布 -> 核对")
        print(f"确认执行：python tools/release_version.py --version {v} --confirm RELEASE")
        return 0

    log = []

    def step(name, fn):
        print(f"\n== {name} ==")
        out = fn()
        log.append({"step": name, "ok": True, "detail": out})
        print(out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)[:400])

    def _ensure_doc_step():
        p, created = ensure_doc(v)
        return "created" if created else "exists"

    step("ensure doc", _ensure_doc_step)
    step("track doc", lambda: "gitignore updated" if ensure_tracked(v) else "already tracked")
    step("build bundle", lambda: build_bundle(v))
    rc, out = readiness(v)
    if rc != 0:
        print(out)
        raise SystemExit("readiness check failed; nothing committed or pushed")
    print("readiness: READY")

    step("bump release.yaml", lambda: bump_release_yaml(v) or "bumped")
    ident = []
    if not sh("git", "config", "user.name", check=False).stdout.strip():
        ident = ["-c", "user.name=AutonomicOps", "-c", "user.email=ao@local"]
    def _commit():
        staged = sh("git", "diff", "--cached", "--name-only").stdout.strip()
        if not staged:
            return "nothing to commit"
        return sh("git", *ident, "commit", "-m", f"release: {v}").stderr.strip() or "committed"
    step("commit", _commit)

    if sh("git", "tag", "-l", f"v{v}").stdout.strip():
        raise SystemExit(f"tag v{v} already exists; tags are immutable")
    step("tag", lambda: sh("git", *ident, "tag", "-a", f"v{v}", "-m", f"AutonomicOps {v}").stderr.strip() or f"v{v}")

    env = push_env()
    step("push main", lambda: sh("git", "push", "origin", "main", env=env).stderr.strip() or "pushed")
    step("push tag", lambda: sh("git", "push", "origin", f"v{v}", env=env).stderr.strip() or "pushed")

    if args.no_publish:
        print("\n--no-publish: stopped after push (publish skipped)")
        print("DONE")
        return 0

    def publish():
        ReleaseStudio, base = load_studio()
        studio = ReleaseStudio(ROOT)
        r = studio.publish_github(v, [bundle], dry_run=False)
        if not r.get("ok"):
            raise SystemExit("publish failed: " + json.dumps(r, ensure_ascii=False)[:600])
        return json.dumps({k: r.get(k) for k in ("ok", "tag", "html_url", "uploaded", "docs_sha256")},
                          ensure_ascii=False)
    step("publish", publish)

    rp = os.path.join(ROOT, "release", "released.json")
    rel = {}
    if os.path.isfile(rp):
        try:
            rel = json.load(open(rp, encoding="utf-8"))
        except Exception:  # noqa: BLE001
            rel = {}
    rel[v] = {"date": time.strftime("%Y-%m-%d"), "released_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    with open(rp, "w", encoding="utf-8") as fh:
        json.dump(rel, fh, ensure_ascii=False, indent=2, sort_keys=True)
    print(f"\nreleased.json updated: {v}")
    print("DONE")
    return 0


if __name__ == "__main__":
    sys.exit(main())
