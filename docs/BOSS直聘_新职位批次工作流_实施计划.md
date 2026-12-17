# BOSS直聘新职位批次工作流

2026-12-14 已关闭职位结构跳过（实机观察 + 用户确认）：新职位批次实机打开一个详情页明确显示「停止招聘」「该职位已关闭」且无沟通入口，动作层按合同报 `communication_action_unavailable`、零点击；原实现只接受截图审核明确 `job_closed`，本轮视觉审核未给出结论，批次暂停。经用户确认，现允许在页面 XML 明确含「该职位已关闭」或「停止招聘」时按结构证据跳过该职位（`conversation_start=not_performed`、计 `skipped_closed`、回列表继续），视觉审核作为回退；无关闭文案仍按原审核/暂停合同。新增 `NewJobClosedPageTests` 3 方法覆盖结构命中、零模型短路和非关闭页回退；`tests.test_workflows.test_workflows.NewJobClosedPageTests` 通过。实机批次在修复前已暂停，修复后未重跑。

## 定位与状态

在 BOSS 新职位列表中读取、去重并打开职位详情，保存职位信息后按配置发送固定招呼。代码与离线检查已完成，但整体批次未通过实机验收；已知真机批次遇到导航或身份异常时按实际副作用保留现场并停止。

## 现行合同

- CLI：`python -m cli workflow new-jobs --serial SERIAL [--manual] [--evidence-dir DIR]`，stdout 为单行 JSON。`--manual` 仅跳过冷却，不覆盖每日上限；`--evidence-dir` 将 B1 `open_job` 点击前后证据写入忽略的本机目录。
- 默认 `BATCH_SIZE=5`、`DAILY_JOB_LIMIT=10`、`JOB_COOLDOWN_MINUTES=30`。固定招呼使用通用默认句，可由本机画像 `new_job_greeting` 覆盖；不调用 LLM，也不要求 `LLM_*` 配置。
- 点击前从最新列表证据唯一重定位职位；保存详情后按详情页身份与字段合同处理。展示字段一致性比较已移除，不依据职位列表和详情展示文本差异直接拒绝。
- 已完成或需对账职位跳过并继续，计数分开；重复发现不产生重复发送。发送全文核验后只点击一次，结果未知不重放并停止。
- 开始沟通时登记/更新 `hr_conversations`，不把当时可见消息写入 `hr_messages`；已核验招呼仍完成发送决定、职位完成审计及职位完成字段更新，但不写招呼消息行。`contacts_started`、`greetings_sent`、`completed` 计数合同不变。此调整仅适用于新职位批次，未读采集仍按审核后的正式快照写入 `hr_messages`。
- 缺少沟通入口且无点击副作用时：页面 XML 明确含「该职位已关闭」或「停止招聘」按结构证据跳过已关闭职位（2026-12-14 用户确认）；否则仅在视觉审核明确 `job_closed` 才跳过；其他情况暂停。
- 选定待沟通 candidate 后、`open_job` 点击前执行预算余量保护：`NEW_JOB_CHAIN_RESERVE_SECONDS=60`，剩余预算不高于该值时按既有 `time_budget_reached` 收尾（status 为已发招呼则 `completed` 否则 `paused`、operation_status=`closed`），不派发打开/沟通/输入/发送副作用，不产生新的 conversation_start/send_text 未决决定，已保存的 discovery 与已完成职位计数保留。阈值尚未实机校准、不新增配置项。

## 2026-12-17 失败输入草稿关联与安全替换

- 背景（脱敏）：此前某新职位批次的固定招呼在 `input_text` 写入后、发送前核验超时，未点击发送并以 `send_text=unknown` 暂停；后经人工 trace 审计收敛为 `failed/action_taken=0`。该草稿仍留在聊天输入框，后续未读流程打开同一会话时会被 `draft_present` 拒绝。新职位 session/沟通事实是已发生的真实状态（`conversation_start=performed` 表示已点击沟通），不因招呼未发而删除；需要让后续流程识别并安全复用这份本系统旧自动草稿。
- 修复：`workflows/boss/new_jobs.py` 的 `send_text` 决定值在原有 `sha256`/`characters` 外保存 `conversation_key`；`send_text` 调用传入 `records.known_auto_draft_hashes(ctx.connection, conversation_key)`，只允许替换本系统已明确失败/未发送（`action_result='failed' AND action_taken=0`）的固定招呼哈希，旧记录兼容按 `hr_conversations.job_id` 关联。`workflows/boss/unread`、兼容未读入口与 Inbox 回复也传入对应已知草稿哈希；`actions/boss/messages.py::send_text` 只在输入框草稿哈希匹配时清空重输（先经 `ADB_CLEAR_TEXT`），其它用户草稿仍 `draft_present` 且不触碰。
- 验证：新增合成回归覆盖哈希匹配替换、未知哈希拒绝、失败决定关联与 unknown/已成功回复排除、未读节点透传；全量和工作流专项通过（见提交说明）。仅离线验证，未实机复验。

## 本次离线优化记录（2026-12-17）

- 背景（脱敏）：2026-12-16 一次真机新职位批次，operation 总耗时约 595.5s，接近 600s 预算；前 9 个职位完成，第 10 个职位在约 556s 才开始，`open_job`/`start_conversation` 各约 12.5s，开始 `send_text` 时仅剩约 11s，`input_text` 已派发但发送前 `dump_ui` 超时，批次以 `timeout` 暂停、`send_text=unknown`，后经人工 trace 核对为输入后未点发送、无新增出站，收敛为 `failed/action_taken=0` 并留作 `needs_reconciliation` 跳过，未重发。根因：旧逻辑只在 `remaining_seconds() <= 0` 时停止，剩余预算不足以完成一次完整链路时仍会开始新的职位/外部副作用动作。
- 修复：在 `workflows/boss/new_jobs.py` 选定 candidate 后、`open_job` 前增加 `NEW_JOB_CHAIN_RESERVE_SECONDS`（60）余量检查。依据为真机单职位完整链路（open_job + start_conversation + send_text 含输入/发送核验 + return_to）约 55–60s；阈值取 60 以便在约 44s 余量时跳过下一职位。检查只新增一条早退分支，沿用既有 `time_budget_reached` 的 status/reason/operation 收尾与计数语义；不改变授权、日限、冷却、批次大小、`--manual`、completed/needs_reconciliation 跳过、去重、身份/发送核验、unknown 不重放与输入法恢复合同。
- 权衡：采用「打开前单一余量」而非在发送前逐动作检查，避免在已开始沟通后中断而把职位留成 `needs_reconciliation`；代价是若实际单链路耗时显著超过 60s，仍可能在链尾超时（阈值待实机耗时数据校准）。`--max-seconds` 低于 60 时不联系任何职位，属调用方显式选择。
- 验证：新增合成测试覆盖「预算低于/等于余量时在 open_job 前干净收尾且无副作用/无未决决定」「预算充足时完整链路不变」「完成一个职位后预算跌入余量时停在下一职位前且保留已完成计数」。离线检查通过，未实机，阈值与真实单链路耗时未校准。

## 限制与未完成事项

- 整体工作流尚未实机验收通过。以往批次中有详情打开 unknown、身份冲突和沟通副作用状态不确定；离线修正不等于实机复验。
- 列表可见额度、导航、返回列表和实际发送需在有界实机批次中端到端验收。
- 不以程序计数为依据掩盖已经发生但未核验的手机端副作用。

## 决策记录

- 固定招呼替代业务 LLM 请求，画像可覆盖默认句。
- 详情展示字段一致性判定已删除；点击前唯一定位与动作副作用审计保留。
- 任何可能已发生的副作用若结果为 `unknown`，保留现场并停止，不重放。

## 历史记录

逐字历史快照：[新职位批次工作流历史记录](_archive/BOSS直聘_新职位批次工作流_实施计划-history.md)。
