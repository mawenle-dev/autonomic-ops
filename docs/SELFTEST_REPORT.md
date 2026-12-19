# AutonomicOps 自测报告

> 本文件说明端到端自测的覆盖范围与复现方式。具体的断言数量随版本演进会变化，
> 以 `tests/selftest.sh` 当前内容与 CI 结果为准，本文不记录固定数字。

## 1. 自测环境

端到端脚本在一台一次性 **x86_64 Ubuntu 24.04 + systemd + nftables** 虚拟机上执行，
以 root 运行，使用 `config/config.selftest.yaml`，所有运行路径位于
`/tmp/autonomic-selftest`。同一套单元测试在 Linux、macOS 与 Windows 上都可运行
（涉及 Linux 专属能力的用例会自动跳过）。

## 2. 覆盖范围

`tests/selftest.sh` 拉起真实 daemon，只通过公开 CLI 驱动，覆盖：

1. 后台启动、pidfile 与控制 socket；
2. 日志通道隔离；
3. 任务提交、队列等待、抢占、取消与重新入队；
4. SSH 暴力破解检测与封禁（记录型防火墙后端）；
5. 磁盘清理与快照、字节级回滚；
6. codegen 预览/应用与禁止路径拒绝；
7. 插件热加载（不重启进程）；
8. 审计哈希链校验；
9. IPC 令牌鉴权；
10. 远程初始化模拟；
11. 安装器布局契约；
12. 干净停机。

## 3. 复现方式

```bash
git clone https://github.com/mawenle-dev/autonomic-ops.git
cd autonomic-ops
make check          # 编译与静态检查
make test           # 单元测试（PyYAML 路径）
make test-no-yaml   # 单元测试（零依赖 yamlmini 路径）
sudo bash tests/selftest.sh
```

单元测试也可以用：

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```

## 4. 说明

端到端自测会创建临时目录、启动后台进程并修改本机防火墙规则，只应在一次性虚拟机
或可丢弃的测试主机上执行。真实生产部署前，请先在目标发行版与内核上复跑。
