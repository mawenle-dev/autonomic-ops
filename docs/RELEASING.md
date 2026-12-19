# 发布流程（维护者）

本文只讲**怎么把已经完成的版本发出去**。发布由维护者本人执行；自动化工具只做预检，不代替人。

## 0. 版本更新的正确顺序

版本更新不是"改个版本号再发"，而是：**写文档 → 打资产 → 只读检查 → 提交/打 tag → 发布 → 回拉核对**。

最省事的一条命令（默认只打印计划，不发任何写请求）：

```bash
python tools/release_version.py                 # 目标 = versions.yaml 里的下一版
python tools/release_version.py --version <版本>
python tools/release_version.py --confirm RELEASE   # 真正执行
```

它会依次：确保文档存在 → 让文档进入 git → 构建 docs 资产 → 就绪检查 → 提交 → 打 tag → 推送 main+tag → 走 studio 发布 → 更新 released.json。任一步失败就停，不会带着旧文档发布。

想手动分步执行时：

```bash
python tools/gen_version_docs.py                  # 该版文档还不存在时先生成
# 编辑 release/docs/<版本>.md（这是发布的正文来源，模拟页也直接读它）
python tools/build_docs_bundle.py --version <版本>
python tools/release_plan.py --version <版本>     # 只读检查；READY 才继续
```

`release_plan.py` 检查六件事：文档存在、资产内文档哈希 = 当前文档、文档已被 git 跟踪、工作区干净、tag 尚不存在、远端无同名 Release。任一不满足就 `BLOCKED` 并打印下一步。

READY 之后：

```bash
git add release/docs/<版本>.md release/release.yaml
git commit -m "release: <版本>"
git tag -a v<版本> -m "AutonomicOps <版本>"      # 标签一旦推送不可移动
git push origin main --follow-tags
python tools/publish_release.py --version <版本> \
  --asset release/dist/AutonomicOps-<版本>-docs.zip --confirm PUBLISH
python tools/verify_remote.py --version <版本>
```

预览发布后的页面：

```bash
AO_STUDIO_DIR=<studio 目录> python -m studio.app
# http://127.0.0.1:8765/release/<版本>
```

两条硬规则：

1. **正文只有一个来源**：模拟页和发布资产都读 `release/docs/<版本>.md`。文档改了页面就变；资产里的文档哈希与当前文档不一致时，页面红字提示，发布器直接拒绝（`docs_stale_bundle`）。
2. **发布只走 studio**：`tools/publish_release.py` 从环境变量 `AO_STUDIO_DIR`（包含 `studio/` 包的目录）加载 `studio.core.ReleaseStudio`；未设置或找不到就报错退出，不会偷偷改走直连 API。

## 1. 发布前门禁

发布前以下三项必须全部为绿，缺一不发：

```bash
make check                                  # 语法/配置/导入
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py"
bash tests/selftest.sh                      # Linux 端到端，需一次性 VM
```

同时确认：

- [ ] `release/docs/<版本>.md` 已写好，只描述**本版已交付**的行为，不写"下个版本将……"
- [ ] `README.md` / `README.en.md` / `docs/` 没有失效链接，没有把内部草稿路径写进公开文档
- [ ] `git status` 干净，没有 `*.pyc`、日志、`.secrets/`、本地配置
- [ ] CI（Python 3.9 与 3.12）两个任务都是 success

## 2. 允许发布的资产

| 允许 | 不允许 |
|---|---|
| `AutonomicOps-<版本>-docs.zip`（该版本文档快照） | 任何 EXE、便携包、启动器、安装器包装 |
| GitHub 自动生成的源码归档 | 令牌、账号文件、内部路线图、未来版本文档 |

工具层有白名单：`tools/publish_release.py` 只接受 `AutonomicOps-<版本>-docs.zip`，其它文件名一律拒绝。

## 3. 打标签（发布后不可移动）

```bash
git tag -a v<版本> -m "AutonomicOps <版本>"
git push origin v<版本>
```

标签一旦推送就是**不可变**的。发错了不要 `git push --force` 改标签，走撤回流程：

1. 在 Release 页面把该版本标记为撤回并说明原因；
2. 代码修复后发**下一个**版本；
3. 审计日志保留撤回记录，回执里写明 `previous` 版本。

## 4. 创建 Release

1. GitHub → `Releases` → `Draft a new release`，选择刚推的 tag。
2. 标题写版本号；正文只写本版事实（修了什么、验证结果、升级/回滚方式），不写版本预告。
3. 上传唯一资产：`release/dist/AutonomicOps-<版本>-docs.zip`。
4. 发布后核对：资产只有一个、大小正确、下载解压后文档齐全、页面没有出现发布器/未来版本号字样。

## 5. 发布后核对清单

```bash
# 只读核验：Release 集合、资产内容、tag/main 树里的内部文件
python tools/verify_remote.py            # Windows 或 WSL 均可；需要能访问 api.github.com
```

它必须输出 `VERIFY: PASS`。它会实际下载资产、解压并检查：

- tag 集合与已发布版本一致，且每个 Release 恰好一个 `AutonomicOps-<版本>-docs.zip`；
- zip 里没有 EXE/便携包/构建产物、没有未来版本文档、没有 `docs/human` 等内部稿；
- Release 正文没有"下一版/roadmap/发布器"字样；
- tag 与 main 的源码树里没有 `config/account.json`、`release/receipts/`、
  `audit-report.json`、`release/versions.yaml`、`docs/human|memory|handover` 等内部文件。

可抽样验证"资产就是 tag 快照"：把 zip 解压后逐文件与
`https://raw.githubusercontent.com/<owner>/<repo>/v<版本>/<路径>` 比对 sha256。

**同步 main 只能走 `tools/github_sync.py`，且它只允许 main。**
它直接拒绝任何移动已发布 tag 的请求：标签一旦推送即不可变。


- [ ] Release 资产数量 = 1（docs.zip），另有 GitHub 自动源码归档
- [ ] Release 正文无"下一版本/路线图/发布器"
- [ ] README 与文档中没有出现未发布版本号
- [ ] CI 在 tag 对应提交上为绿

## 6. 长期维护节奏

1. 每个改动走分支 + PR，填 `.github/pull_request_template.md` 的清单。
2. 行为变更同步更新 `config/config.example.yaml`、`docs/`、`CHANGELOG.md`（未发布改动先写 `Unreleased`）。
3. 版本号遵循语义化版本：修 bug → 补丁，新能力 → 次版本，破坏性变更 → 主版本。
4. 发版时把 `Unreleased` 改成版本号 + 日期，打 tag，写 Release Notes。
5. 涉及策略 / 权限 / 沙箱 / 审计的改动，重新读一遍 `SECURITY.md` 的红线。
6. 定期在 Linux 复跑 `tests/selftest.sh`，别只信 CI 的绿灯。

## 7. 绝对不要提交的东西

`config/config.yaml`（生效配置）、`*.token`、`.secrets/`、`.env`、任何 `*.log` / `*.pid`、
`__pycache__/` 与 `*.pyc`、备份快照、含真实 IP 的审计日志、任何 API Key 或私钥。
`.gitignore` 已覆盖大部分，但**提交前人工看一眼**永远不亏。
