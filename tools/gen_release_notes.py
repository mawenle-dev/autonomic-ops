# -*- coding: utf-8 -*-
"""Generate human-readable release notes for every version.

Output layout (the same shape a real project uses for a release note):
    # AutonomicOps X.Y.Z 发布说明
    发布日期 / 基于版本
    ## 本版内容
    ## 升级与回滚
    ## 验证方法
    ## 发布资产

The report uses a plain, human-readable structure: title, release date, base
version, changes, upgrade/rollback, verification and release assets. Roadmap
metadata is rendered as a simple numbered list of changes.
"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
YAML = os.path.join(ROOT, "release", "versions.yaml")
DOCS = os.path.join(ROOT, "release", "docs")
DATE = "2026-11-22"


def parse():
    out = []
    cur = None
    for line in open(YAML, encoding="utf-8"):
        m = re.match(r'\s*-\s*version:\s*"([^"]+)"', line)
        if m:
            if cur:
                out.append(cur)
            cur = {"v": m.group(1), "deliver": "", "highlights": "", "ordinal": ""}
            continue
        if cur:
            for k in ("deliver", "highlights", "ordinal"):
                if line.strip().startswith(k + ":"):
                    cur[k] = line.split(":", 1)[1].strip().strip('"')
    if cur:
        out.append(cur)
    return out


def clean(s):
    """Strip markdown noise and normalize a roadmap phrase into a sentence."""
    s = s.replace("`", "").replace("**", "")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def prev_version(v, versions):
    order = [x["v"] for x in versions]
    if v in order:
        i = order.index(v)
        return order[i - 1] if i > 0 else "1.0.0"
    return "1.0.0"


def body(v, info, versions):
    deliver = info.get("deliver", "")
    items = [clean(p) for p in re.split(r"[；;]", deliver) if p.strip()]
    changes = "\n".join(f"{i+1}. {p}。" for i, p in enumerate(items)) or "1. 维护版本内部实现与回归验证。"
    base = prev_version(v["v"], versions)
    return f"""# AutonomicOps {v['v']} 发布说明

发布日期：{DATE}
基于版本：{base}

## 本版内容

本版包含以下变更：

{changes}

## 升级与回滚

本版不包含安装器变更。在已有 {base} 环境中，切换到本版标签并重启服务即可：

```bash
git fetch --tags
git checkout v{v['v']}
autonomic-ops service restart
```

如需回退，切换到上一版标签并重启服务。数据目录（审计日志、任务记录、隔离仓）不随版本回退；单次文件变更的撤销使用 `autonomic-ops rollback <快照编号>`，不要通过版本回退替代。

## 验证方法

在 Linux 环境中执行以下命令：

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py"
bash tests/selftest.sh
```

两项均无失败项；发布前应确认关键行为与上一版一致，且没有引入新的失败项。

## 发布资产

`AutonomicOps-{v['v']}-docs.zip` 包含本版及项目产品文档。源码归档由 GitHub 根据 `v{v['v']}` 标签自动生成。本版不提供可执行安装包或便携包，安装步骤见 `docs/QUICKSTART.md`。
"""


def main():
    versions = parse()
    written = 0
    for v in versions:
        ver = v["v"]
        p = os.path.join(DOCS, f"{ver}.md")
        # Regenerates every page so the whole set follows the current template.
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(body(v, v, versions))
        written += 1
    # baseline doc
    p = os.path.join(DOCS, "1.0.0.md")
    with open(p, "w", encoding="utf-8") as fh:
        fh.write(f"""# AutonomicOps 1.0.0 发布说明

发布日期：{DATE}
基于版本：无（首个基线版本）

## 本版内容

本版是 AutonomicOps 的首个基线版本，提供单机运维代理的最小可用能力：

1. 在 Linux 主机上常驻运行，采集系统指标，按规则检测异常，并在策略允许范围内执行有界处置。
2. 提供快照备份、字节级回滚和哈希链审计日志，任何自动变更都可以追溯和撤销。
3. 提供只读 Web 面板和 Prometheus 指标接口，便于查看状态而不暴露执行入口。
4. 内置白名单、风险分级、人工审批、禁止路径和沙箱约束，超出策略的动作只生成提案。
5. 提供 systemd 部署单元和离线运行模型，不依赖外部云服务或模型接口。

## 升级与回滚

首版基线，不涉及从旧版升级。部署前请阅读 `DISCLAIMER.md` 与 `SECURITY.md` 中的已知边界。

## 验证方法

在 Linux 环境中执行以下命令：

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py"
bash tests/selftest.sh
```

重点检查：安装与启动、服务探测、告警与处置、清理与回滚、审计链校验，以及在非 Linux 平台上明确拒绝运行。

## 发布资产

`AutonomicOps-1.0.0-docs.zip` 包含本版及项目产品文档。源码归档由 GitHub 根据 `v1.0.0` 标签自动生成。本版不提供可执行安装包或便携包，安装步骤见 `docs/QUICKSTART.md`。
""")
    print(f"regenerated {written} version notes (+ 1.0.0)")


if __name__ == "__main__":
    main()
