# BOSS直聘自动工作编排设计说明

## 定位与状态

本文定义“手机连上后自动工作”的 supervisor 循环设计：按未读 > 新职位 > 清理的优先级，在设备可用窗口内持续选择并执行下一类任务，unknown 或可能副作用立即隔离并切换只读。只读策略 `workflows/auto_scheduler.py`、`python -m cli auto plan`、supervisor 离线循环骨架 `workflows/auto_supervisor.py` 和真实 CLI 执行器 `auto run` 均已实现代码；**`auto run` 尚未执行任何实机副作用，不构成实机验收**。

## 目标与非目标

目标：

- 设备在线时 work-conserving：有合法任务就执行，不主动空等。
- 严格优先级：未读积压先处理；未读为空再播种新职位；额度/冷却不可用时用清理填空。
- 掉线安全：任何时刻断开都不重放 unknown，保留现场和检查点。
- 可解释：每次决策和执行结果写入本机忽略日志，能回答“为什么做这个、为什么停”。

非目标：

- 不做跨工作流设备并行；页面状态共享，设备动作仍严格串行。
- 不自动重试 `unknown`、`effect_may_have_occurred` 或 `device_busy`。
- 不新增业务表、不新增第二套持久化，不改变三个工作流现有合同。

## 已实现的只读部分

- `workflows/auto_scheduler.py`：纯策略 `plan_next(state)`，输入设备可用性、未读积压、职位额度/冷却、清理到期和停机原因，输出 `unread_messages | new_jobs | cleanup | idle`。
- `workflows/auto_supervisor.py`：离线循环骨架 `run_supervisor(...)`，注入执行器和状态提供器；unknown 隔离动作并切换只读，设备断开停止，冷却/idle 等待；不访问设备或数据库。
- `cli/commands/auto.py` 的 `auto run`：手动启动一次，串行调用现有 `unread-messages` / `new-jobs` / `cleanup` CLI，解析单行 JSON；显式传未读授权，夜间只停新职位打招呼（未读回复与清理继续），unknown 后只继续 cleanup dry-run。代码已实现，未实机。
- `cli/commands/auto.py`：`python -m cli auto plan` 只读读取现有七表额度和最近清理时间，可选只读 `adb devices`，输出单行 JSON。不执行任务、不登记 operation、不取设备锁。
- 调度状态中的 `unread_pending` 由调用方提供；`auto plan` 不做设备扫描，因此不会自行发现未读。

## Supervisor 循环（设计）

```text
acquire serial device lease
loop:
  state = collect_state()                 # 设备可用性 + 最近扫描 + 七表额度/冷却/清理
  decision = plan_next(state)
  if decision.action == idle:
      if state.device_available == false: release lease; wait for reconnect
      else: sleep(decision.next_wait_s); continue
  result = executor.run(decision.action)  # 串行调用现有 CLI/工作流
  if result.unknown or result.effect_may_have_occurred:
      quarantine action; read_only = true; write journal; continue  # 只继续 cleanup dry-run
  if result.status in {blocked, device_busy}:
      sleep(backoff); continue
  if result.status == device_disconnected:
      write journal; release lease; wait for reconnect
  refresh scan/backlog if needed
```

关键约束：

- **一次只执行一个工作流**；supervisor 不并行设备动作。
- 执行前确认设备仍可用；执行中掉线由工作流自身报错/unknown，supervisor 不尝试“补发”。
- `idle` 不等于停机：设备在线但暂无任务时，按 `next_wait_s` 等待；未读可能在下一次扫描到达。
- `unknown` 或任何 `effect_may_have_occurred=true`：隔离该动作、切换只读，失败动作不再被选择，只继续 cleanup dry-run。用户已接受离开 unknown 现场去做只读扫描的风险；工作流仍负责保存证据/检查点，supervisor 不重试、不自动补发。

## 执行器合同

执行器只调用现有入口，不复制业务逻辑：

| 决策 | 命令 | 结果读取 |
|---|---|---|
| `unread_messages` | `python -m cli workflow unread-messages --serial SERIAL ...` | 单行 JSON 的 `status`、`counts`、`phase_timings`；unknown 立即隔离 |
| `new_jobs` | `python -m cli workflow new-jobs --serial SERIAL ...` | `status`、`counts`；日限/冷却由工作流再次校验 |
| `cleanup` | `python -m cli workflow cleanup --serial SERIAL --dry-run|--delete` | `status`、删除/候选计数；只读模式强制 `--dry-run` |

执行器必须：

- 复用 CLI 的 serial 设备锁；忙时返回 `blocked/device_busy`，不抢占。
- 把 stdout 单行 JSON 当作唯一业务结果；stderr 只用于诊断。
- 不修改工作流授权、身份、发送、删除和 unknown 合同。
- 不把聊天正文、截图、凭据写入 supervisor 日志。

## 掉线与人工占用

- 每轮执行前只读探测设备状态；断开则释放并等待，不计为失败。
- 运行中掉线：让工作流自然失败并记录 unknown；supervisor 隔离该动作并切换只读，不重放。
- 用户正在使用手机（锁屏、前台非 BOSS、频繁操作）时，supervisor 应让路：检测到非预期前台或设备忙碌时暂停，不抢设备。
- 重连后只续“动作已完成且可证明”的检查点；unknown 现场由人工处理。

## 未读积压的维护

`auto plan` 需要 `unread_pending`，但数据库没有未读列。设计上：

1. 启动或空闲时调用未读工作流的列表扫描（只读/低副作用）刷新积压；扫描本身会打开页面，属于设备动作，须在授权范围内。
2. 一次 `unread-messages` 完成后把 `unread_pending` 置 0（工作流默认扫描并处理当前未读）；若结果是 `partial`，保留“需人工”标记并隔离未读、切换只读，不假装已清空。
3. 未读工作流结果只有计数、没有剩余未读数；不根据单次计数推断“还有多少”，避免虚假精确。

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

现有 CLI 的 `--authorize-*` 默认开启；supervisor 仍应显式传入授权开关，避免依赖隐含默认值。`unknown` 后切换到只读模式，只保留 cleanup dry-run。

## 日志与指标

本机忽略日志（`data/logs/` 或 `data/analysis/`）记录每次决策：

- 时间、`action`、`reason`、`device_state`、`next_wait_s`；
- 执行结果 `status`、计数、耗时、`unknown/effect` 标记；
- 隔离/停机原因、掉线/重连时间、人工处理标记。

不记录聊天正文、姓名、公司、截图、凭据或绝对证据路径。建议指标：未读响应延迟、有效回复数、招呼数/额度、unknown 率、设备在线占用、清理积压。

## 阶段与验收

- **阶段 0**：只读 `auto plan`（已实现）。
- **阶段 1**：supervisor 循环骨架 + 假执行器离线测试（已实现，24 项 `test_auto` 通过）；不碰设备。
- **阶段 2**：接 `cleanup --dry-run` 和只读探测（执行器代码已接入）；循环、掉线、隔离待实机验证。
- **阶段 3**：接 `unread-messages`（执行器代码已接入），先关闭所有副作用验证编排，再逐项开启回复/顶部动作；未实机。
- **阶段 4**：接 `new-jobs` 固定招呼（执行器代码已接入）；遵守日限/冷却；未实机。
- **阶段 5**：接 `cleanup --delete`（执行器代码已接入）；未实机。

每个阶段只以对应实机验收为通过标准；离线、mock、只读规划、回放全绿都不算。supervisor 自身也需要一次端到端实机验收。

## 已确认决策

1. 自动模式允许全部动作，包括清理删除；真实执行仍需单独实机验收。
2. `unknown` 或可能副作用：隔离该动作，切换只读，只继续 cleanup dry-run；失败动作不重试。用户已接受离开 unknown 现场的风险，工作流仍保存证据/检查点。
3. 夜间只停新职位打招呼；未读回复与清理照常执行。
4. supervisor 手动启动一次，跑完、掉线或达到上限即退出；不常驻等待重连。
5. 未读积压按空闲每 15 分钟刷新；启动和每次 unread 完成后也刷新。刷新会占用设备时间。
