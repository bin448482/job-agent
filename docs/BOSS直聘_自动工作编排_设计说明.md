# BOSS直聘自动工作编排设计说明

## 定位与状态

本文定义“手机连上后自动工作”的 supervisor 循环设计：按未读 > 新职位 > 清理的优先级，在设备可用窗口内选择并执行下一类任务，unknown 或可能副作用隔离并切换只读。只读策略 `workflows/auto_scheduler.py`、`python -m cli auto plan`、supervisor 循环 `workflows/auto_supervisor.py` 和真实 CLI 执行器 `python -m cli auto run` 均已实现；`auto run` 已有本机运行尝试，但整体仍未完成完整实机验收。本文同时记录 2026-12-15 对 `auto run` 实际步骤、未读未清空原因和 unknown 并行确认设计的梳理；涉及并行确认与自动收敛的内容标注为“建议，未实施”。

## 目标与非目标

目标：

- 设备在线时 work-conserving：有合法任务就执行，不主动空等。
- 严格优先级：未读积压先处理；未读为空再处理新职位；额度/冷却不可用时用清理填空。
- 掉线安全：任何时刻断开都不重放 unknown，保留现场和检查点。
- 可解释：每次决策和执行结果写入本机忽略日志，能回答“为什么做这个、为什么停”。
- 未知动作只做只读收敛：核对 XML/截图/既有证据，绝不通过重放动作来“确认成功”。

非目标：

- 不做同一手机上的跨工作流设备并行；单台手机页面状态共享，点击、导航、滚动、读屏仍严格串行。
- 不自动重试 `unknown`、`effect_may_have_occurred` 或 `device_busy` 对应的外部副作用。
- 不新增业务表、不新增第二套持久化，不改变三个工作流现有合同。
- 不把模型输出当作动作授权；视觉/语义模型只返回受限观察或决策枚举，不输出坐标、命令、正文或发送授权。

## 已实现部分

- `workflows/auto_scheduler.py`：纯策略 `plan_next(state)`，输入设备可用性、未读积压、职位额度/冷却、清理到期和停机原因，输出 `unread_messages | new_jobs | cleanup | idle`；`state_from_records` 只读七表计算当日额度、冷却剩余和清理到期。
- `workflows/auto_supervisor.py`：循环 `run_supervisor(...)`，注入状态提供器和执行器；unknown/可能副作用隔离动作并切换只读，设备断开停止，支持 idle 等待、动作去重和未读刷新计时；模块本身不访问设备或数据库。
- `cli/commands/auto.py` 的 `auto plan`：只读读取现有七表额度、最近清理时间和可选只读 `adb devices`，输出单行 JSON；不执行任务、不登记 operation、不取设备锁。
- `cli/commands/auto.py` 的 `auto run`：手动启动一次 supervisor，串行调用现有 `unread-messages`、`new-jobs`、`cleanup` CLI，解析单行 JSON；显式传未读五类授权，夜间只停新职位打招呼（未读回复与清理继续），unknown 后只继续 cleanup dry-run。副作用由各工作流 CLI 自己登记并持有 serial 设备锁，supervisor 本身不持有整轮设备锁。
- 调度状态中的 `unread_pending` 由调用方/内存提供；`auto plan` 不做设备扫描，因此不会自行发现未读，`auto run` 也不实时统计手机未读条数。

## `auto run` 执行步骤（现行实现）

### 1. 启动前校验与初始化

1. 校验参数：`max_actions > 0`、`max_idle_waits >= 0`、`workflow_timeout_s > 0`、`unread_refresh_s >= 0`，否则返回 `run_parameters_invalid`。
2. 解析夜间窗口 `--night-start`/`--night-end`（默认 `22:00` / `08:00`，支持跨午夜），非法返回 `night_window_invalid`。
3. 校验 `--serial` 非空；`load_settings()` 只读 `.env`，失败返回 `config_error`。
4. 检查 `settings.db_path` 存在，否则返回 `db_unavailable`。
5. 构造 `_CliExecutor(serial, db_path, timeout_s)`。默认参数：`--max-actions 20`、`--max-idle-waits 4`、`--workflow-timeout-s 600`、`--unread-refresh-s 900`。
6. 初始化 `SupervisorMemory`：
   - 正常模式：`unread_pending=1`、`read_only=False`，保证启动后先调用一次未读工作流；
   - `--dry-run`：`unread_pending=0`、`read_only=True`，只允许 `cleanup --dry-run`。

### 2. 每轮状态读取（state_provider）

每轮循环都重新调用只读状态提供器，不写业务库：

1. 只读查询 `adb devices`，仅绑定 serial 且状态为 `READY` 时 `device_available=True`；查询异常按不可用处理。
2. 以只读 URI 打开业务库，`state_from_records` 汇总：
   - `unread_pending`：来自内存；
   - 新职位当日剩余额度：`daily_limit - records.completed_at_local_day(...)`；
   - 新职位冷却剩余秒数：`records.cooldown_remaining_seconds(...)`；
   - `cleanup_due`：无历史 `message_cleanup` 结束记录，或距最近一次 `message_cleanup` 的 `ended_at` 已满 24 小时。
3. 读取当前本地时间并套夜间窗口：夜间只把 `new_jobs_quota_remaining` 置 0，**未读回复和清理状态不变**。
4. 返回值中的 `halted_reason` 在 `auto run` 正常流程中为空；状态查询失败由外层转 `db_query_failed`。

### 3. 调度优先级（plan_next）

决策顺序：

1. 存在 `halted_reason` → `idle/halted`；
2. 设备不可用 → `idle/device_unavailable`（等待 30 秒）；
3. 只读模式：清理到期且未完成 → `cleanup`（`dry_run=True`）；否则 `idle/read_only_idle`（等待 60 秒）；
4. 正常模式：
   - `unread_pending > 0` → `unread_messages`；
   - 新职位额度 > 0 且冷却 ≤0 → `new_jobs`；
   - 清理到期 → `cleanup`；
   - 新职位有额度但仍在冷却 → `idle/new_jobs_cooldown`，等待 `min(剩余冷却, 300)` 秒且至少 1 秒；
   - 其他 → `idle/no_eligible_work`（等待 60 秒）。

`skip` 集合包含已隔离和已完成的动作，因此被隔离的动作本轮不会再次选择；`cleanup` 成功一次后加入 `done_actions`，本轮不重复。

### 4. 空闲刷新与等待

- 非只读、`unread_pending == 0` 且当前时间达到 `next_unread_check_at` 时，内存把 `unread_pending` 重新置 1，下一轮再次选择 `unread_messages`。
- 决策为 `idle` 且原因不是 `halted`/`device_unavailable` 时按 `next_wait_s` 睡眠并累计 `idle_waits`；正常动作执行后清零，隔离/未知动作继续时不清零。
- 连续空闲达到 `max_idle_waits` 返回停止原因 `idle_limit`；`halted` 或 `device_unavailable` 立即返回对应原因。

### 5. 子进程执行与授权

执行器从仓库根目录启动现有 CLI，子进程自身负责预检、设备锁、数据库和业务逻辑：

| 动作 | 命令（示意） |
|---|---|
| `unread_messages` | `python -m cli workflow unread-messages --serial S --max-seconds T --authorize-replies --authorize-resume --authorize-wechat --authorize-phone --authorize-delete-rejected` |
| `new_jobs` | `python -m cli workflow new-jobs --serial S --max-seconds T` |
| `cleanup` | `python -m cli workflow cleanup --serial S --delete|--dry-run --max-seconds T`（只读模式强制 `--dry-run`） |

补充：

- 子进程 `subprocess.run` 的硬超时为 `workflow_timeout_s + 60` 秒；超时按 `unknown/timeout/effect_may_have_occurred=True` 处理。
- 子进程 stdout 最后一条可解析 JSON 是唯一业务结果；无法解析按 `unknown/unparsable_output` 处理。
- `auto run` 调用 `new-jobs` 不带 `--manual`，因此自动模式遵守配置冷却，所有模式保留自然日日限；`--manual` 仅用于人工显式跳过冷却。
- 工作流 CLI 通过 `dispatch_logged` 持有 serial 级 OS 设备锁；锁忙时返回 `blocked/device_busy`，supervisor 不抢占。

### 6. 结果分类与循环动作

`_classify_result` 按动作类型归并：

- `status=blocked` 或 `reason=device_busy` → `blocked`（不按业务 unknown 隔离）；
- `reason` 以 `device_` 开头或为 `device_disconnected`/`device_offline`/`device_unauthorized` → `device_disconnected`；
- `unread_messages`：`status` 为 `unknown`，或 `counts` 中存在正数 `*_unknown` 计数，或 `status` 为 `paused/failed` → `unknown` 且 `effect_may_have_occurred=True`；
- `new_jobs`：`status` 为 `unknown/paused/failed` → `unknown` 且 `effect_may_have_occurred=True`；
- `cleanup`：`status` 为 `unknown/failed/stopped`，或顶层 `unknown > 0`，或 `audit_failed` 为真 → `unknown` 且 `effect_may_have_occurred=True`；
- 退出码不在 0/1 且状态不在 `completed/partial/skipped` → `unknown/exit_<code>`；
- 其余保留原 `status/reason`。

循环处理：

1. `status == "unknown"` 或 `effect_may_have_occurred=True`：记录 `halted_reason="<action>_unknown"`，把动作加入 `quarantined`，`read_only=True`，`continue` 而不是立刻退出；后续只可能执行 `cleanup --dry-run`，直到只读空闲上限。
2. `device_disconnected`：记录步骤并立即返回停止原因 `device_disconnected`。
3. 普通结果（`completed/partial/blocked` 等）：记录步骤；`cleanup` 加入 `done_actions`；`unread_messages` 把 `unread_pending=0` 并设置 `next_unread_check_at = now + unread_refresh_s`；`idle_waits=0`。
4. 执行动作数达到 `max_actions` 返回停止原因 `max_actions`。

### 7. 最终输出与日志

- 单行 JSON：`workflow=auto_run`、`status`（有隔离动作时为 `halted`，否则 `completed`）、`stopped_reason`、`steps`（仅动作名、决策原因、状态、`dry_run`、`halted_reason`）、`quarantined`、`done_actions`、`read_only`、`dry_run`、`night`、`journal_written`。
- 退出码：有隔离项 1，正常结束 0，参数/配置/库错误 2。
- 每次运行把步骤摘要写入本机忽略目录的 `auto-supervisor-<uuid>.jsonl`；写入失败只令 `journal_written=false`，不影响业务结果。日志不含聊天正文、联系人、公司、证据或绝对路径。

## 未读一轮清不干净的原因（现行行为）

1. **跨批 unknown 准入阻塞**：工作流存在未收敛的 `unread_discovery=unknown` 时，`admission` 直接暂停为 `unresolved_discovery_requires_reconciliation`，不会扫描列表。`auto run` 不调用 `inbox reconcile`/`inbox verify`，因此必须先人工只读收敛旧 unknown，后续未读才能恢复。
2. **单次未读触发与刷新间隔**：正常 `auto run` 只在启动时由 `unread_pending=1` 触发一次未读；未读完成后置 0，只有空闲经过 `--unread-refresh-s`（默认 900 秒）才再次触发。`blocked/device_busy` 不属于 unknown，也会把未读置 0 并等到刷新，不会立即重试。
3. **单工作流时间预算**：默认 600 秒总预算由未读工作流内部共享，模型调用、设备读取、动作与恢复都消耗预算。本机 2026-12-15 09:11 的 completed 未读批次处理 5 个会话耗时约 8 分 38 秒（518 秒）；更多会话或慢响应会使列表尚未扫描完就返回 `partial`。supervisor 在 `partial` 且无 `_unknown` 计数时不会隔离未读，也不会立刻再起一轮未读。
4. **采集本身不可判断**：`no_inbound_evidence`（聊天中只有卡片/系统行/我方出站）等采集结果为 `needs_review`。旧逻辑在 `target_captured` 后直接 `finalize`，会提前结束整批并把残留 pending 观察记为 `superseded`；2026-12-15 修复为持久化部分快照、把发现记 `needs_review` 后返回列表继续扫描（用户已确认）。
5. **按合同暂停的页面/设备边界**：未读筛选无法应用或确认、筛选恢复失败、弹窗恢复预算耗尽、列表覆盖无法证明（`list_coverage_unproven`）、滚动无进展、设备断开、前台不可识别、身份歧义等都会暂停或部分返回，不会硬继续。BOSS 筛选 UI 偶发不生效时需人工重启 BOSS 后重试。
6. **未读状态与消息处理是两件事**：打开会话会消耗手机上未读角标，但没有 HR 文本入站、明确人工原因（附件/面试、可疑索取等）、拒绝删除未授权/失败、低于薪资底线跳过顶部动作等场景按合同不自动回复，会保留 `needs_review` 发现或 pending Inbox 待办；这些不会在本地自动“消失”。运行期间新到达的消息也需下一轮扫描处理。

## `unknown` 收敛现状

### 1. 三态与不重放

外部动作只记录 `performed / not_performed / unknown` 三态。`unknown` 表示动作可能已经发生、也可能未发生；由于平台没有幂等接口，系统不重放点击、发送或删除，只允许后续只读核对把 unknown 收敛为明确结论。证据不足时保持 unknown/pending。

### 2. 运行时减少 unknown：按需使用受限视觉审核

XML/结构证据明确时完全零模型调用；只有 XML 结构不明确时才使用受限视觉审核（例如简历点击后文字仍为「发简历」但截图入口出现绿色对勾，使用一次 `unread_resume/after_click` 视觉审核确认对勾或请求中）。该审核只返回枚举观察，不提供坐标、命令、正文或动作授权；它用于在产生 unknown 前确认，失败仍保留 unknown。

### 3. 事后收敛：当前为纯规则、无 LLM

- `inbox reconcile`：只处理 `reconcile` 且 `unknown_action_type=unread_resume` 的待办。只读打开会话，读取顶部 `发简历/请求中/已发送/已查看` 标签和简历系统行，`resume_state_from_xml` 纯结构判定：`done/requested` 或已发送系统行 → `performed`；`executable` → `not_performed`；完整列表扫描后不存在 → `superseded`；其他/歧义保持 `unknown/blocked`。不调用 LLM、不截图、不发送、不删除。
- `inbox verify`：对其他 pending/unknown 待办做确定性只读核对（消息键、目标入站、同文新增出站、顶部标签、完整列表扫描等），不调用 LLM。`unknown_action` 仅在 XML 标签为 `requested/done` 时关闭；`unknown_send` 要求唯一同文出站；`unknown_delete` 要求完整扫描确认会话不存在；证据不足保持 pending/unverified。
- 当前限制：如果 unknown 只由截图可见（例如文字仍为「发简历」、只有图标绿色对勾），`inbox reconcile` 的 XML 规则可能判为 `executable → not_performed` 或保持 unknown，无法识别视觉证据；运行时的 `after_click` 视觉审核不会自动用于历史 unknown 收敛。因此纯视觉型 unknown 可能需要视觉核对能力或保持人工待核对。

## `unknown` 并行确认设计（建议，未实施）

### 1. 拆分为取证、判定、写回三阶段

XML 和截图可保存，因此不能把“同一个手机上的页面交互”和“基于证据的确认判定”混为一谈：

```text
阶段 A 取证（单手机串行，持 serial 锁）
  定位 → 打开会话 → 读取 XML/截图 → 保存证据帧 → 返回列表
  可批量处理多个目标，也可在证据已足够时跳过设备重读

阶段 B 判定（无设备并行，只读证据）
  XML 结构规则判定 + 必要的受限视觉审核（有界并发）
  证据帧不可变；模型只返回枚举，不输出坐标/命令/正文/授权

阶段 C 写回（串行事务）
  按条把 performed/not_performed/superseded 写回
  graph_action、pending followup、unread_discovery；不明保持 unknown
```

- **取证必须串行**：同一台手机任意时刻只有一个前台页面；不能并行打开两个会话、读屏或滚动，否则会互相切页、读到错身份的证据。不同 serial 的多台设备可各自独立运行。
- **判定可以并行**：已保存的 XML/PNG 不依赖设备前台。纯 XML 解析很快；若加入视觉审核，可对多份证据帧做有界并发调用，并按“采集一份、提交审核一份、继续采集下一份”的流水线隐藏部分模型延迟。
- **写回必须串行**：按条事务更新，避免同一记录并发冲突；任何一步证据不足/审核失败都保持原 unknown，不降级为成功。
- **已有证据优先**：动作点击前后证据已保存时，部分 unknown 可离线判定，不重新打开手机；只有证据不足或界面状态已变化时必须重新取证。

### 2. 与 `auto run` 集成的建议

1. `auto run` 进入未读前增加一轮有界只读收敛：先读取 pending unknown 待办，按“批量串行取证 → 并行判定 → 串行写回”处理 `unread_resume` 等可核对项；只读核对不重放任何动作。
2. 仍无法收敛的 unknown 有两条策略待选：
   - **保守（推荐先做）**：保留全局 admission 阻塞，不继续未读，明确报告仍 unknown 的会话，等人工处理；
   - **隔离继续**：只跳过对应会话/动作，其他未读继续扫描，同时保留 pending 待办和显眼计数，避免单条 unknown 拖死整批未读。
   两者都是合同变化，需用户明确确认；无论哪种都不得自动重试未知副作用。
3. 未读预算优化可作为独立项：当未读因 `--max-seconds` 返回 `partial` 且列表尚未耗尽时，允许 supervisor 在同一轮内续跑未读，或允许单独配置未读工作流预算；保留子进程硬超时和隔离边界。默认预算耗尽后当前不立即续跑，仍需下一次 `auto run` 或刷新间隔。

### 3. 并行确认的边界

- 不并行同一手机的设备取证；不把模型调用放进持有设备锁的关键路径。
- 并发模型调用必须有界，并共享时间预算；失败保持 unknown，不使用模型猜测成功。
- 证据帧和状态写回保留 operation、序号、相对证据引用与隐私约束；聊天正文、截图、凭据不进入 supervisor 日志。
- 并行判定只基于本次保存的不可变证据；若需要重新打开会话，必须回到串行取证阶段。

## 授权矩阵（用户已确认）

用户确认自动模式可以执行全部三类动作，包括清理删除：

| 动作 | 自动模式 |
|---|---|
| 未读文本回复 | 允许 |
| 发简历/换微信/换电话 | 允许 |
| 拒绝会话删除 | 允许 |
| 新职位固定招呼 | 允许 |
| 清理 `--delete` | 允许 |
| 清理 `--dry-run` | 允许（只读模式强制） |

现有 CLI 的 `--authorize-*` 默认开启；supervisor 显式传入五个未读授权开关，避免依赖隐含默认值。`unknown` 后切换到只读模式，只保留 cleanup dry-run。

## 日志与指标

本机忽略日志（`data/logs/`）记录每次决策与脱敏步骤：

- `action`、`reason`、`status`、`dry_run`、`halted_reason`、`stopped_reason`；
- 隔离动作、完成动作、只读/夜间状态和 `journal_written`；
- 不记录聊天正文、姓名、公司、截图、凭据或绝对证据路径。

指标关注：未读响应延迟、有效回复数、招呼数/额度、unknown 率、设备在线占用、清理积压、单轮未读完成会话数与预算耗尽次数。

## 阶段与验收

- **阶段 0**：只读 `auto plan`（已实现）。
- **阶段 1**：supervisor 循环骨架 + 假执行器离线测试（已实现）；不碰设备。
- **阶段 2**：清理只读与状态探测（执行器已接入）。
- **阶段 3**：未读工作流执行器（已接入并有本机运行记录；仍受 unknown 准入、预算和页面边界影响，未完成完整实机验收）。
- **阶段 4**：新职位固定招呼执行器（已接入；遵守日限/冷却）。
- **阶段 5**：清理 `--delete` 执行器（已接入；真实删除未完成实机验收）。
- **建议阶段**：unknown 批量只读收敛与并行判定、未读预算续跑；尚未实施，需先确认合同变化。

每个阶段只以对应实机验收为通过标准；离线、mock、只读规划、回放全绿都不算。supervisor 自身也需要一次端到端实机验收。

## 已确认决策

1. 自动模式允许全部动作，包括清理删除；真实执行仍需单独实机验收。
2. `unknown` 或可能副作用：隔离该动作，切换只读，只继续 cleanup dry-run；失败动作不重试。用户已接受离开 unknown 现场的风险，工作流仍保存证据/检查点。
3. 夜间只停新职位打招呼；未读回复与清理照常执行。
4. supervisor 手动启动一次，跑完、掉线或达到上限即退出；不常驻等待重连。
5. 未读积压按空闲每 15 分钟刷新；启动时强制初始未读触发，每次未读完成后只在达到刷新间隔后再次触发。
6. 2026-12-15 用户确认：采集结果本身不可判断（如无 HR 文本入站的 `no_inbound_evidence`）时，保留观察与部分快照，把发现记为 `needs_review` 后返回列表继续扫描后续未读，不再整批收尾。
7. 未读清空问题与 unknown 并行收敛的改进方案（自动只读收敛、放宽全局 admission、预算续跑）目前仅为设计建议，尚未实施；需要用户明确选择后再改实现与测试。
