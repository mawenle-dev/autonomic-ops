# AutonomicOps 架构说明

当前发布线 `1.0.x`（代号 `aegis`）。本文描述**真实实现**——`src/autonomic/` 下 53 个模块，
不是设计草案；文中每个数字都可以在代码里数出来。

---

## 1. 设计目标与约束

| 目标 | 架构上的落点 |
|---|---|
| 无人值守 | `Daemon` 拉起后自行采样 → 检测 → 规则 → 策略 → 执行，全程无需人 |
| 不抢占终端 | 主进程默认双 fork，stdout/stderr 重定向到 `logs/console.log`；交互只走 `cli.py` |
| 任务不互相踩 | 调度器 + 有界队列 + Worker 池 + 每任务 timeout/CPU/内存上限 + 进程组 kill |
| 对话不粗暴打断 | 新意图进入 `Scheduler.submit()`，由优先级、aging、抢占阈值统一裁决；抢占是"安全取消 + 重新入队" |
| 变更可回滚 | 变更类 handler 先建快照（或把文件移入隔离仓），审计记 `rollback_point` |
| 能力不足不撒谎 | 启动即探测 root / nft / iptables / netns / systemd，降级写进响应字段与日志 notes |
| 可扩展不重启 | `PluginManager` 周期扫描插件目录，import → `setup(ctx)` → 注册 detector/action/rule |
| 核心不可自改 | `CoreIntegrity` 哈希清单 + `policy.core_self_modify=false` + `codegen`/`system.config.modify` 双处守卫 |
| 只支持 Linux | 非 Linux 上沙箱、`/proc` 采集、systemd 管控全部不可用，故显式拒绝而不是假装降级 |

非目标：多机共识、容器编排、跨机执行、图形化控制台、替代专业 SIEM。
它是**单机自治运维进程**；远程部署只是把同一套东西装到另一台机器，跨机仍然是只读聚合。

---

## 2. 进程与线程模型

```text
                       ┌──────────────────────────── Daemon (PID 1 个) ───────────────────────────┐
                       │                                                                          │
  systemd / supervisor │  MainThread: 启动装配 → 信号处理 → 维护 tick → 有序停机                  │
                       │                                                                          │
                       │  ipc-server        IPCServer: Unix socket accept + 每连接一个处理线程     │
                       │  sub-bus-*         Bus: 每个订阅一个线程（有界队列，慢订阅者不拖垮发布者）│
                       │  metrics-sampler   MetricsSampler: 定时 sample() → bus.publish("metrics.sample") │
                       │  scheduler         Scheduler: 每 0.5s 派发 / 抢占                             │
                       │  worker-1..N       Worker: 取任务 → runner（executor/codegen/plugin）→ on_done │
                       │  plugin-watcher    PluginManager: 每 5s 扫描目录，热加载/卸载                 │
                       │  watchdog          Watchdog: 心跳、RSS/fd 上限、核心 hash 校验                │
                       └──────────────────────────────────────────────────────────────────────────┘
```

- 跨线程状态用 `threading.RLock` / `Lock` 保护；队列有界（`scheduler.queue_max`，Bus 订阅队列 1000）。
- 日志用 `TimedRotatingFileHandler`，每通道独立文件，互不阻塞（见 §14）。
- 停机顺序：停 IPC → 停 watchdog/plugins/sampler → `scheduler.stop()`（给 Worker 宽限）→
  `bus.stop()` → `backup.prune()` → 删 pidfile → 关日志 → 写 `daemon.stop` 审计。

---

## 3. 模块划分

### 3.1 基础层

| 模块 | 职责 |
|---|---|
| `version.py` | 版本常量与 `version_string()` |
| `errors.py` | 统一错误码 `AutonomicError(code=...)` 及子类；`PlatformError` |
| `platform_guard.py` | `require_linux()`：非 Linux 直接拒绝核心能力 |
| `util.py` | 零依赖工具：`atomic_write`、`redact`、`valid_ipv4`、`safe_join`、`sha256_file`、`tail_lines`、`parse_int`、`parse_bool` |
| `yamlmini.py` | 无 PyYAML 时的 YAML 子集解析；不支持的结构显式抛 `YamlSubsetError` |
| `config.py` | `DEFAULTS` + 加载 + 校验 + 热重载；`public_dict()` 对密钥类字段打码 |
| `logs.py` | 日志通道、轮转、脱敏 |
| `bus.py` | 进程内发布/订阅，每订阅独立线程 + 有界队列 |
| `models.py` | `Task` / `Finding` / `ActionRequest` / `PolicyDecision` / `Decision` / `ExecResult` |
| `audit.py` | 哈希链审计：`record/tail/query/verify`，轮转后继承链尾 |
| `backup.py` | 快照、隔离仓（quarantine）、回滚、清理 |
| `ipc.py` | Unix socket RPC：256-bit token、`SO_PEERCRED` UID 校验、常量时间比较 |

### 3.2 观测与判断层

| 模块 | 职责 |
|---|---|
| `metrics.py` | CPU/负载/内存/磁盘/端口/进程/unit/连接/SSH 采集 |
| `collectors.py` | 独立采集器（load、memory、disks、proc 计数等） |
| `decoders.py` | 60+ 条真实日志解码器，每条自带样本作为契约 |
| `observe.py` | 采样编排 + 26 类探针定义 |
| `probes.py` | HTTP/TLS/Redis/MySQL/PostgreSQL/SMTP/SSH/MQTT/AMQP/WebSocket 等真实探测 |
| `detect.py` | 9 个内置检测器 + `_Sustained` 连续样本门槛 |
| `fvc.py` | 事实（Fact）/判据（Verdict）/契约（Covenant）三件套 |
| `rules.py` | YAML 规则、运行时规则、冷却与最大尝试 |
| `ledger.py` | 正账/负账事件模型与原因码 |
| `dispatch.py` | 事件去重成"事件"，合并窗口 10 分钟 |
| `sentinel.py` | 30 条合规控制（C01-C30） |
| `converge.py` | 收敛编排：步骤模板、深度上限、检查点 |
| `counsel.py` | 只读建议：结论 + 依据 + 卡点 + 下一步 |
| `advanced.py` | 进阶能力：私有器库/离线同步、指标文本、密钥轮换、签名校验 |
| `prove.py` | 反向测试（故意打坏必须被拦住） |
| `selfcheck.py` | doctor：分级 ok/warning/info/error |
| `reliquary.py` | 器库：manifest + Ed25519 签名 + 安装/卸载 |
| `signing.py` | Ed25519 签发与校验 |
| `two_keys.py` | 双钥、恢复码、3-of-3 恢复流程 |
| `snapshot_update.py` | 签名快照差分更新 |

### 3.3 执行与编排层

| 模块 | 职责 |
|---|---|
| `policy.py` | `PolicyEngine.decide/check_shell/check_restart_command`、`RateLimiter`、`CoreIntegrity`、`PendingStore` |
| `runtime.py` | 契约运行时：预算、双钥、快照登记、回执（receipt）链路 |
| `sandbox.py` | `Sandbox.run()`：rlimit + timeout + 可选 netns + 进程组 kill（仅 Linux） |
| `executor.py` | 21 个内置 handler + `ActionExecutor` + `ActionCoordinator` |
| `codegen.py` | 生成 → 静态扫描 → 语法 → 沙箱预跑 → 策略 → 快照 → 原子写 → 校验 → 审计 |
| `workers.py` | Worker 与池：单槽邮箱、deadline 轮询、超时 kill |
| `scheduler.py` | 队列、优先级、aging、抢占、去重、恢复 |
| `choreo.py` | 多步编排执行与断点续跑 |
| `security.py` | 防火墙后端探测、封禁策略、配置审计 |
| `plugins.py` | 插件加载、热重载、权限门、错误熔断 |
| `bootstrap.py` | 远程部署七步 + `--simulate` 假根演练 |
| `watchdog.py` | 心跳、RSS/fd、核心 hash、`emergency_exit(99)` |
| `github_publish.py` | GitHub Release 发布（只新建、绝不覆盖；默认 dry-run） |
| `ledger_daemon.py` | 只追加、不回读的账本写入进程 |

### 3.4 接口层

| 模块 | 职责 |
|---|---|
| `daemon.py` | 总装与 IPC 命令路由（30 个命令） |
| `chat.py` | 对话意图解析（确定性规则，不生成 shell） |
| `cli.py` | 运维 CLI；`logs -f` 直接 tail 文件 |
| `dashboard.py` | 只读 HTTP 面板 + Prometheus `/metrics` |
| `main.py` | 入口：`--foreground` / `--check-config` / `--doctor` / 双 fork |

---

## 4. 消息总线

`Bus` 是进程内事件总线，不持久化：

- `publish(topic, payload)`：按前缀匹配订阅，投递到每个订阅的有界队列；满时丢弃最旧事件并计数。
- `subscribe(pattern, handler)`：每个订阅一个 daemon 线程，串行消费；异常写 `error.log`，不终止订阅。
- 主要 topic：`metrics.sample`、`detect.finding`、`action.request`、`action.submitted`、
  `action.pending`、`task.queued/started/preempt/requeued/finished`、`task.needs_review`、
  `security.alert`、`plugin.changed`。

为什么不用中间件：单机产品，零外部依赖是硬要求；崩溃后状态由 `tasks.jsonl`、`audit.log`、
`bans.json`、隔离仓清单恢复。

---

## 5. 调度逻辑

### 5.1 数据结构

- `waiting`：等待列表（派发时按有效优先级取最大）
- `running`：`task_id -> Task`
- `data/tasks.jsonl`：每次状态变化追加一行，用于恢复与追溯
- `decisions`：最近 100 条，`status` 里能看到"为什么排队/为什么抢占"

### 5.2 有效优先级（防饿死）

```text
effective = priority + min(aging_rate * waited_seconds, aging_cap)
```

默认 `aging_rate=0.25`、`aging_cap=25`。档位：
`BACKGROUND 10 / ROUTINE 30 / SECURITY 55 / REMOTE 60 / USER 70 / CRITICAL 90 / EMERGENCY 99`。
对话默认 70；消息含"紧急/立刻/马上/urgent"升到 90。

### 5.3 派发（每 tick 0.5s）

1. 取有效优先级最高的等待任务；没有空闲 Worker 就返回。
2. 有 → `assign()`，任务写 `running`，发 `task.started`。
3. 提交时若无空闲 Worker，按顺序尝试：
   - 队列满 → 若新任务优先级高于队尾，则逐出队尾；否则拒绝新任务；
   - 可抢占且 `新优先级 - 受害者优先级 >= preempt_threshold(15)` 且受害者 `preemptible`：
     置 `cancel_event`，发 `task.preempt`；受害者按 `preempt_requeue_limit` 决定重排或失败；
   - 否则排队，返回 `queue_position`。
4. 去重：以 `payload.command` / `payload.argv` / 标题的事实指纹（`fact_fingerprint`）在
   `dedupe_window(30s)` 内只保留一个，避免检测器抖动导致任务风暴。

### 5.4 重启恢复

`Scheduler.recover()` 读 `tasks.jsonl` 尾部：只重排 `source in (user, remote)` 且非 action 的任务；
被中断的自动动作不重放，改为发 `task.needs_review` 并入审计，避免重启后重复处置。

### 5.5 Worker

- 每 Worker 一个线程 + `queue.Queue(maxsize=1)`；`assign()` 立即占位，防止重复派发。
- `_run_with_deadline()`：0.2s 轮询取消/超时；超时置 `cancel_event` 并等待 1s，子进程由 sandbox 杀进程组。
- 任务结束统一写 `task.log` 与审计，`on_done` 回调让调度器继续派发。

---

## 6. 权限模型（Policy Engine）

`PolicyEngine.decide(request)` 顺序（短路）：

1. `dry_run` → 拒绝（只记录不执行）。
2. 目标命中 `policy.forbidden_paths`（realpath 前缀比较）→ 拒绝；清理目标还须在 `cleanup_paths` 内。
3. 动作不在 `policy.whitelist` → 待审批（调用方带 `approved_by` 可放行）。
4. 动作在 `approval_required`，或风险 ≥ `critical_always_approval` 门槛 → 待审批。
5. `risk > max_auto_risk` → 待审批；`policy.auto_remediate=false` 时自动来源一律待审批。
6. `RateLimiter`（`max_actions_per_minute`）→ 超限拒绝。
7. 通过 → 允许；审计 `policy.decide` 后交给 `ActionCoordinator`。

风险默认表：`noop/notify/diagnostic=low`；`process.restart/service.restart/disk.cleanup/
cache.cleanup/log.rotate/log.archive=medium`；`firewall.ban_ip/firewall.unban_ip/file.delete/
file.delete.hard/system.config.modify/plugin.install/plugin.action/code.patch/service.enable/
service.disable/notify.webhook=high`；`shell.exec=critical`。

核心完整性：`CoreIntegrity` 在数据目录生成 `core-manifest.json`（`src/autonomic/*.py` 的 sha256）。
`is_core_path()` 命中即拒绝写入（`code.patch` 与 `system.config.modify` 两处都守卫）；
`verify()` 由 watchdog 周期执行，漂移写 `error.log` 并计入 doctor。

待批准存储：`data/pending/<request_id>.json`；`approve` 后带 `approved_by` 重走策略再执行，
`reject` 只记录。重复同动作/同目标的提案会被合并，不重复排队。

配置里的重启配方（`remediation.processes.<name>.command`）是管理员自己写的命令，不适用只读
shell 白名单；执行前过 `check_restart_command()`：拒绝危险模式、控制字符、超长命令。

---

## 7. 沙箱隔离方案

`sandbox.run(argv, timeout, cpu_seconds, memory_mb, cancel_event, allow_network)`：

| 层 | 手段 | 失败时 |
|---|---|---|
| 平台 | `require_linux()`，非 Linux 抛 `UnsupportedPlatform` | 直接拒绝，不降级执行 |
| 进程隔离 | `start_new_session=True`，独立进程组 | 始终可用 |
| 资源限制 | `sh -c 'ulimit -t/-v/-f; ulimit -c 0; exec "$@"'` | `ulimit` 不可用时记录 note，仍靠 timeout |
| 时间限制 | 主线程 deadline 轮询 + `killpg(SIGTERM→SIGKILL)` | 始终可用 |
| 网络隔离 | `unshare -n`（需内核允许） | 不可用 → `degraded_isolation=True`，notes 明确"网络未隔离" |
| 文件隔离 | 每次运行独立 `run-<rand>/`，`HOME`/`TMPDIR` 指向其中；结束后删除 | 始终可用 |
| 环境变量 | 只传 `PATH/LANG/LC_ALL/HOME/TMPDIR` 白名单；`*KEY*/*TOKEN*/*SECRET*/*PASSWORD*` 不传 | 始终可用 |

这不是容器级隔离。目标不是防定向逃逸；不可信代码请放到一次性 VM。
`doctor` 与 `ExecResult.notes` 会明确写 `degraded isolation: rlimits+timeout only`。

---

## 8. 检测与规则

### 8.1 采集

`MetricsSampler` 每 `metrics.interval`（默认 10s）产出一份样本：

- `cpu.percent`（`/proc/stat` 差分）、`load.load1/5/15`
- `memory.total/available/percent`、`swap`
- `disks[]`：`path/total/used/free/percent`
- `ports[]`：按配置探测并记录 `latency_ms/open/error`
- `processes`：`/proc/*` 计数
- `units[]`：`systemctl is-active`（无 systemd 时 `offline`）
- `connections`：`/proc/net/tcp*` 状态统计与按 IP 聚合
- `ssh`：从 `security.ssh_log_paths` 尾部窗口解析失败/成功登录
- `traffic`：`/proc/net/dev` 差分

### 8.2 内置检测器（9 个）

`load`、`memory`、`disk`、`port`、`process`、`unit`、`ssh`、`conn`、`traffic`。

- 负载 / 内存 / 磁盘 / 端口连续 `sustained_samples(3)` 个样本越线才报，抑制瞬时抖动。
- SSH 暴破：窗口内失败次数超 `ssh_fail_threshold` 即报，target=源 IP，severity=high。
- 连接洪泛：单 IP 连接数 / 半开连接超阈值。
- 流量突增：按接口差分超阈值报 `traffic.spike`。

### 8.3 规则

`config/rules/*.yaml`：

```yaml
- id: sec.ssh-bruteforce-ban
  when: {kind: ssh.bruteforce, min_severity: high}
  then: {action: firewall.ban_ip, risk: high, params: {duration: 3600}}
  cooldown: 600
  max_attempts: 2
```

`target_regex` 可选；`params` 支持 `{{target}} {{value}} {{severity}} {{host}} {{evidence.xxx}}`。
冷却窗口内超过 `max_attempts` 即抑制并写 `decision.log`。插件可注册运行时规则，`rules reload`
不丢运行时规则。

---

## 9. 执行器与回滚链路

`ActionExecutor` 注册 21 个 handler：

`noop / notify / notify.webhook / diagnostic / process.restart / service.restart /
service.enable / service.disable / disk.cleanup / cache.cleanup / log.rotate / log.archive /
firewall.ban_ip / firewall.unban_ip / file.delete / file.delete.hard / shell.exec /
plugin.install / plugin.action / code.patch / system.config.modify`。

`ActionCoordinator.handle(request)`：

1. 走 `PolicyEngine`（带 `approved_by` 时可放行）。
2. 允许 → 以 `ACTION` 任务提交调度器（`preemptible=false`，不留下半截变更）。
3. 需审批 → 入 `PendingStore`，发 `action.pending`；重复提案合并。
4. 硬拒绝 → 发审计并计数。

`ActionExecutor.execute()` 在执行前再过一次策略，并按顺序检查：预算/契约/双钥（`ConstitutionRuntime.precheck`）
→ handler → 回执（`finalize`）→ 审计。失败也写回执（`ok=false`）。

备份与撤销：

```text
data/backups/<snapshot_id>/
├── manifest.json      # 文件列表、sha256、大小、原始路径、创建时间、restorable
└── files/<path...>    # 原样副本（按原路径落盘，不是内容寻址）

data/backups/quarantine/<日期>/<快照id>/
└── ...                # 清理/轮转的文件"搬进来"，字节完整，可反向 rename
```

`restore()` 先为"当前状态"再拍一个 `pre-rollback` 快照，再按 manifest 还原；
支持 `max_snapshots` / `retention` / `max_file_bytes` / `max_total` 限制。

磁盘清理（`_h_disk_cleanup`）：

- 只在 `policy.cleanup_paths` 范围内；
- 只处理普通文件（非符号链接）、`size > 0`、`mtime` 早于 `cleanup_min_age_hours`；
- 同一物理目录经多个挂载点到达只扫一次（realpath + st_dev + st_ino 去重）；
- 默认不跨文件系统下降；
- 删除 = 移入隔离仓（rename，EXDEV 时 copy+unlink），统计口径统一为
  matched/moved/failed/skipped_duplicate，且只有真正可还原的快照才写 `rollback_point`。

---

## 10. 安全防护

### 10.1 防火墙后端探测

`Firewall.__init__`：

1. `security.firewall_backend` 显式指定且可用（root + 二进制）→ 用它；
2. 否则优先 `nft`（root 且 `nft` 存在）→ `iptables`（root 且存在）→ `recorder`。
3. 非 root 或 `policy.dry_run` → `recorder`。

`recorder` 语义：**只记录意图，不改主机防火墙**。返回 `simulated: true`，命令写成
`SIMULATED: ...`，落 `data/security/firewall-intents.jsonl`。API / CLI / 审计三处都带
`simulated`，不会出现"以为封了其实没封"。

nft 路径会先确保 `inet filter` 表和 `input` 链存在（已存在则忽略错误），解封按 handle 删除，
不是按表达式删除。

### 10.2 封禁策略

- `guard_ip()`：拒绝非法 IP、非全局地址（loopback/RFC1918/CGNAT/link-local/multicast/保留段），
  拒绝本机地址，防误封自己。
- `BanPolicy`：`security.auto_ban` 与 `ban_requires_approval` 双开关；`max_bans_per_hour` 限速。
- 封禁记录 `data/security/bans.json`：`ip/reason/created_at/expires_at/duration/backend/
  command/simulated/verified`。
- `sweep()` 周期清理到期封禁；`unban` 生成反向命令并写意图流水。
- `ConfigAuditor`：检查 agent 配置权限、SSH 关键项（root 登录/密码登录/空密码/X11）、
  敏感端口监听。

### 10.3 入侵与流量

- SSH 暴破（见上）；成功登录来自新 IP 作为 `ssh.new_source` 观察项。
- 连接洪泛：`conn.flood`，按源 IP 聚合。
- 流量突增：`traffic.spike`，按接口差分。
- 所有 finding 进同一规则引擎，处置仍受白名单约束。

---

## 11. 代码生成与校验

`CodeGenerator`：

- **后端**：内置确定性模板；生成后强制走校验链，没有"直接写盘"的入口。
- **模板**：`systemd_unit / shell_healthcheck / nginx_site / python_probe / logrotate_conf /
  config_fragment`。
- **校验链**（任一失败即 `rejected`）：
  1. `encoding`：UTF-8、无 NUL、空内容、大小/行数上限
  2. `static-risk-scan`：19 条危险模式（`rm -rf /`、`mkfs`、`dd of=/dev/`、`chmod 777 /`、
     反弹 shell、`curl|sh`、硬编码凭据等）
  3. 语法：Python `compile()`；shell `bash -n`；systemd 必需 `[Service]`；nginx 花括号配对；
     YAML/JSON 可解析
  4. `sandbox-prerun`：可执行脚本在沙箱里跑（默认 10s / 10s CPU / 256MB）；shell 产物必须
     尊重 `AUTONOMIC_DRY_RUN`，否则拒绝执行
  5. `policy`：目标路径禁止清单、核心路径保护、`code.patch` 审批要求
- **应用**：先快照目标，`atomic_write`（临时文件 + fsync + rename），再比对 sha256，最后审计
  `code.patch` + `rollback_point`。

---

## 12. 插件体系

- 目录：`plugins.dirs` + `<data_dir>/plugins`；仓库内清单见 `docs/PLUGIN_DEV.md`。
- 扫描：`scan_interval=5s`，签名是 `(mtime, size)`；被拒插件缓存签名，避免每轮刷错误日志；
  启动时立即扫描一次，避免漏掉刚放进去的插件。
- 校验：大小 ≤ `max_plugin_bytes`；禁止 `os.system`、`eval`、`exec`、`__import__`、`ctypes`、
  直接 `socket`、直接 `subprocess`；`PLUGIN` 字典必须含 `name/version`。
- 生命周期：`import → setup(ctx) → 注册 → 运行 → unload（调用 teardown 与清理）`。
- 权限：`exec` 才可 `ctx.run_command()`；`network` 才可联网；`ctx.read_text()` 只允许
  `/proc /sys /var/log /etc /tmp` 前缀。
- 错误熔断：同一插件累计 `error_disable_threshold(5)` 次异常自动停用并写 `plugin.log`、审计
  `plugin.auto_disable`。

---

## 13. IPC 与 CLI

- Unix domain socket：`run_dir/agent.sock`，权限 `0600`；256-bit token 存 `run_dir/agent.token`，
  权限 `0600`，每次启动重新生成。
- `SO_PEERCRED` 校验：只允许服务 UID 或 root 连接，即使 token 泄漏给同机其他账号也进不来。
- 协议：一行一个 JSON 请求 `{"id","token","cmd","args"}`，一行一个 JSON 响应；单行上限 1 MiB；
  错误只回稳定错误码，不回 traceback。
- 30 个命令：`ping/status/metrics/tasks/task.get/task.cancel/task.submit/chat/chat.history/
  logs/pending/approve/reject/rollback/snapshots/plugins/rules/bans/unban/audit/workers/
  config/codegen/doctor/deploy/version/stop`。
- CLI 是**纯客户端**：不 import daemon，不共享内存；`logs -f` 直接 tail 文件，不经过 socket。
- 本地一次性命令：`doctor`、`deploy`、`service`、`serve`、`prove`、`capabilities`、`constitution`。

---

## 14. 日志与审计

| 通道 | 文件 | 内容 |
|---|---|---|
| runtime | `runtime.log` | 生命周期、调度、Worker、配置 |
| error | `error.log` | 异常与失败（含 traceback 摘要） |
| task | `task.log` | 任务开始/结束/超时/取消/重排 |
| decision | `decision.log` | 规则命中、策略判定、排队/抢占原因 |
| security | `security.log` | 封禁、解封、配置审计、登录异常 |
| plugin | `plugin.log` | 加载/卸载/拒绝/熔断 |
| metrics | `metrics.log` | 采样摘要 |
| codegen | `codegen.log` | 生成、校验、应用 |
| chat | `chat.log` | 对话原文与回复（已脱敏） |
| backup | `backup.log` | 快照、回滚、清理 |

审计单独成链：`audit.log`（JSONL）。

审计字段：`seq / ts / epoch / actor / trigger / action / target / params / files_changed /
result / rollback_point / extra / prev_hash / hash`。

`hash = sha256(prev_hash + canonical_json(record_without_hash))`，创世 `prev_hash = "0"*64`。
`audit verify` 逐行重算；轮转后新文件继承旧文件链尾，重启/轮转都不会误报断链。

---

## 15. 远程部署（bootstrap）

`Deployer.deploy(host, token, apply)` 七步：

1. `authorize`：校验 `bootstrap.authorization_token` 非空且匹配；host 合法、非私网
   （`allow_private` 可放开）
2. `preflight`：`ssh` 检查 `uname`、`python3`、`tar`、是否已有安装
3. `package`：把项目树打 tar.gz（排除 `data/logs/.git/.secrets/.tools/portable` 等）
4. `upload`：`scp` 到远端 `/tmp`
5. `install`：`tar xzf --strip-components=1` 后跑 `scripts/install.sh --non-interactive`
6. `verify`：远端 CLI `status` 或 socket 存在
7. `report`：返回每步状态、耗时、远端路径

`--simulate` 在 `bootstrap.simulate_root` 下建假根、复制文件、跑真实 `install.sh --simulate`，
验证安装契约，不触网、不改系统。

---

## 16. 看门狗与故障自愈

`Watchdog` 每 `interval=10s`：

- 写 `run_dir/heartbeat.json`（`ts/pid/rss_mb/fds/scheduler_counters/bus_dropped/workers`）。
- RSS > `max_rss_mb` → 审计 + 发 `security.alert` + `emergency_exit(99)`（systemd
  `Restart=on-failure` 拉起）；fd 超限先告警。
- 整机兜底：unit 另设 `LimitNOFILE` / `LimitNPROC` / `MemoryMax` / `TasksMax`，与每任务 rlimit 互补。
- 每 `core_integrity_interval=60s` 校验核心 hash，漂移只告警并审计，不自杀（避免被误判为攻击面）。
- 外部 `scripts/watchdog.sh` 可选：heartbeat 90s 未更新 → `systemctl restart`（应对主线程死锁）。

---

## 17. 能力探测与降级矩阵

| 能力 | 探测方式 | 不可用时行为 | 对外字段 |
|---|---|---|---|
| Linux | `sys.platform` | 沙箱/采集/执行直接拒绝（`UnsupportedPlatform`） | `doctor.platform` |
| root | `os.geteuid()==0` | 不能改系统文件 / 防火墙；doctor 记 warning | `doctor.root` |
| nft | `nft` 存在 + root | 回落 iptables | `security.firewall.backend` |
| iptables | `iptables` 存在 + root | 回落 recorder，只记意图 | `simulated: true` |
| netns | `unshare -n true` | 沙箱标降级，仅 rlimit+timeout | `ExecResult.degraded_isolation`, `notes` |
| systemd | `/run/systemd/system` | pidfile 模式，`service` 子命令走 pidfile | `doctor.systemd` |
| PyYAML | `import yaml` | `yamlmini` 子集解析 | `doctor.yaml` |

原则：**任何降级都写进返回值、日志和 doctor，绝不静默**；平台不支持则直接拒绝，不"假装能跑"。

---

## 18. 已知边界

- 单机单实例（pidfile + socket 双重互斥）；不做集群选主、不做跨机执行。
- 审计链防篡改但不防"有 root 的攻击者整链重写"；需要外部留存请转发 `audit.log`。
- `recorder` 后端不提供真实封禁能力，只提供意图与可执行命令。
- 沙箱不是安全容器；不可信代码请放到一次性 VM。
- SSH 统计基于日志尾部窗口，日志轮转/采集中断会影响计数，`evidence.note` 已标注。
- `codegen` 的所有输出都必须过校验链，校验失败即拒绝，不"尽力修复后硬写"。
- 非 Linux 主机只能运行 CLI 的本地只读命令（`doctor`/`prove`/`capabilities` 中不依赖 `/proc` 的部分）
  与发布工作台；守护进程、沙箱、采集器拒绝启动。
