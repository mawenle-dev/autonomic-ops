# 快速开始（QUICKSTART）

从安装到"看见一次提案、执行、再退回去"，七步走完。所有命令可直接复制。
安装与 systemd 细节见 [DEPLOYMENT.md](DEPLOYMENT.md)，字段说明见 [USAGE.md](USAGE.md)。

> 前置：一台 Linux 主机（systemd + Python 3.9+），有 sudo。演示请在一次性测试机上做。
>
> 注意：systemd 单元开启了 `PrivateTmp=true`，守护进程看到的是**自己的** `/tmp` 与
> `/var/tmp`。安装模板的 `policy.cleanup_paths` 因此只含 `/var/log` 与 `/var/cache`。
> 演示目录放在 `/var/cache/ao-demo`：它既在策略范围内，又对守护进程真实可见。

## 1. 安装（不常驻，先看效果）

```bash
git clone https://github.com/mawenle-dev/autonomic-ops.git && cd autonomic-ops
sudo bash scripts/install.sh --prefix /opt/autonomic-ops --no-service --non-interactive
```

安装器默认不启动守护进程。仅想验证安装布局时，加 `--simulate` 在假根里演练。

## 2. 启动守护进程 + 看面板

```bash
sudo /opt/autonomic-ops/bin/autonomic-ops service start
sudo /opt/autonomic-ops/bin/autonomic-ops status
sudo /opt/autonomic-ops/bin/autonomic-ops serve --bind 127.0.0.1:8081
```

浏览器打开 `http://127.0.0.1:8081/`。面板只读：写操作一律走本地 socket。
（`--port 8081`、`--bind :8081` 是等价写法；默认只监听本机，绑非回环地址必须给 `--token`。）

## 3. 造一个"旧文件"，让清理有对象

```bash
sudo mkdir -p /var/cache/ao-demo && printf 'OLD-DATA\n' | sudo tee /var/cache/ao-demo/old.log
sudo touch -d '3 days ago' /var/cache/ao-demo/old.log
```

清理只处理满足三个条件的文件：位于 `policy.cleanup_paths` 之内、mtime 早于
`policy.cleanup_min_age_hours`（默认 48 小时）、大小大于 0。

## 4. 提一个清理动作

```bash
sudo /opt/autonomic-ops/bin/autonomic-ops chat "清理 /var/cache/ao-demo"
sudo /opt/autonomic-ops/bin/autonomic-ops tasks --all
```

安装模板是 `auto_remediate: true`、`max_auto_risk: medium`，而 `disk.cleanup`
被列入白名单且风险为 medium，所以这条意图会**直接进 Worker 执行**，不进审批队列。
若想先看提案再动手，把 `policy.auto_remediate` 改为 `false`（或把 `dry_run` 改为
`true`）后 `config reload`，动作就会停在 `pending` 等人工确认。

目标目录若不在 `policy.cleanup_paths` 内，任务会**明确失败**，detail 写明
`rejected=[...outside policy.cleanup_paths]` 与当前允许的根目录，不会报"清理成功"。

## 5. 执行并确认字节去向

```bash
sudo /opt/autonomic-ops/bin/autonomic-ops approve <pending-id>   # 仅在待审批模式下需要
sudo /opt/autonomic-ops/bin/autonomic-ops tasks --all
```

干跑态（`dry_run: true`）只记录"将删除什么"，文件留在原地。真实执行时文件被
**移入隔离仓**而不是抹掉：`<backup.dir>/quarantine/<日期>/<快照id>/`（默认
`/var/lib/autonomic-ops/backups/quarantine/...`），manifest 记录原路径与字节数。

## 6. 看审计链

```bash
sudo /opt/autonomic-ops/bin/autonomic-ops audit tail -n 25
sudo /opt/autonomic-ops/bin/autonomic-ops audit verify
```

每条记录都有前一条的哈希（`prev_hash`），`audit verify` 会重算整条链；轮转后新文件
继承旧文件链尾，不会误报断链。

## 7. 撤销（把隔离仓里的字节原样放回）

从第 5 步的 task 输出（`quarantine=<快照id>`）或 `snapshots` 找到快照 id，然后：

```bash
sudo /opt/autonomic-ops/bin/autonomic-ops snapshots --limit 10
sudo /opt/autonomic-ops/bin/autonomic-ops rollback <snapshot-id>
cat /var/cache/ao-demo/old.log     # 应精确恢复为 OLD-DATA
```

撤销是"反向 rename / 反向 copy"，字节级还原。退出码：
`0` 全部成功 / `2` 部分成功 / `1` 全部失败 / `3` 参数或前置条件错误。

## 自证与自查

```bash
autonomic-ops prove                        # 反向测试：故意打坏必须被拦住
autonomic-ops capabilities --kind probes   # 内置探针类型清单
autonomic-ops capabilities --kind controls # 合规控制清单（C01-C30）
bash tests/selftest.sh                     # 端到端自测（仅 Linux）
```

## 版本与发布

- 当前仓库的发布记录只看 [Releases](https://github.com/mawenle-dev/autonomic-ops/releases) 页面；
  每个 Release 附一份 `<版本>-docs.zip`（该版本的产品文档快照）。
- 文档只描述**已发布**版本的行为；未发布内容不会写进公开文档。
