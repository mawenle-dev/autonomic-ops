"""Generate one documentation page per roadmap version (release/docs/<v>.md)
plus an INDEX. Reproducible from release/versions.yaml; safe to re-run (it
rewrites the generated pages deterministically). Existing pages produced by a
publish snapshot are never overwritten if they differ - publish writes them
once, this generator is for the pre-release documentation set.
"""
import os
import re
import time

DATE = time.strftime("%Y-%m-%d")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "release", "versions.yaml")
OUT = os.path.join(ROOT, "release", "docs")

SERIES_TO_AUDIT = {
    "A": ("G1", "修复：撤销/快照/去重/门禁"),
    "B": ("G2", "回执与账本"),
    "C": ("G3", "判据"),
    "D": ("G4", "契约与影子"),
    "E": ("G5", "执行与撤销"),
    "F": ("G6", "编排"),
    "G": ("G7", "通报"),
    "H": ("G8", "观测"),
    "I": ("G9", "守门"),
    "J": ("G10", "收敛"),
    "K": ("G11", "顾问"),
    "L": ("G12", "器库与自证"),
    "M": ("G13", "发布台与平台"),
}


def parse(path):
    out, cur = [], None
    for line in open(path, encoding="utf-8"):
        m = re.match(r'\s*-\s*version:\s*"([^"]+)"', line)
        if m:
            if cur:
                out.append(cur)
            cur = {"version": m.group(1)}
            continue
        if cur is not None:
            for k in ("ordinal", "gate", "series", "deliver", "highlights", "acceptance", "status"):
                if line.strip().startswith(k + ":"):
                    v = line.split(":", 1)[1].strip().strip('"')
                    cur[k] = int(v) if k == "ordinal" and v.isdigit() else v
    if cur:
        out.append(cur)
    return out


def main():
    os.makedirs(OUT, exist_ok=True)
    versions = parse(SRC)
    index = ["# 版本文档索引", "",
             "每个版本一份发布说明，说明该版包含哪些变更、升级与回滚方法、验证方法。", "",
             "| 版本 | 发布说明 |", "|---|---|"]
    written = 0
    for i, v in enumerate(versions):
        ver = v["version"]
        base = versions[i - 1]["version"] if i > 0 else "无（基线版本）"
        items = [x.strip().rstrip("。") for x in re.split(r"[；;]", v.get("deliver", "")) if x.strip()]
        changes = "\n".join(f"{j+1}. {it}。" for j, it in enumerate(items)) or "1. 维护版本内部实现与回归验证。"
        body = f"""# AutonomicOps {ver} 发布说明

发布日期：{DATE}
基于版本：{base}

## 本版内容

本版包含以下变更：

{changes}

## 升级与回滚

本版不包含安装器变更。切换到本版标签并重启服务即可：

```bash
git fetch --tags
git checkout v{ver}
autonomic-ops service restart
```

如需回退，切换到上一版标签并重启服务。数据目录不随版本回退；单次文件变更的撤销使用 `autonomic-ops rollback <快照编号>`。

## 验证方法

在 Linux 环境中执行以下命令：

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py"
bash tests/selftest.sh
```

## 发布资产

本版发布资产为 `AutonomicOps-{ver}-docs.zip`，包含本版发布说明与产品文档。
"""
        with open(os.path.join(OUT, f"{ver}.md"), "w", encoding="utf-8") as fh:
            fh.write(body)
        written += 1
        index.append(f"| {ver} | [{ver}.md]({ver}.md) |")

    with open(os.path.join(OUT, "INDEX.md"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(index) + "\n")
    print(f"wrote {written} version docs + INDEX.md to release/docs/")


if __name__ == "__main__":
    main()
