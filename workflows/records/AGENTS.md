# workflows/records/ 目录指南

2026-12-30 未读采集本地锚点后缀同步记录支持（离线实施，未实机）：`capture.py::load_hr_decision_material` 继续读取快照回填 `messages`/`history_messages`（现 `history_messages` 为已同步更早新增后缀），既有存量消息/快照去重与披露来源映射不变；`discovery.py::commit_hr_capture` 对带 `history_suffix` 标记的更早新增后缀条目按同键幂等追加，不参与仅针对最新视口出站的跨键已核验出站对齐吞并，旧行不重写；条目顺序保持更早后缀在前、最新视口新增消息在后，`evidence_saved_count` 仍只计新增入站。仅合成临时 SQLite 验证，未操作真实手机/正式库/模型。

2026-12-28 新职位职位身份招聘者缺失补齐（离线实施，未实机）：`jobs.py::_resolve_job_id` 在同 title/company 的已存唯一 alias/job 候选（含 `stable_id` 命中与无 `stable_id` 的 same title/company fallback）历史 `jobs.recruiter` 为空、当前卡片可解析招聘者时，允许匹配该唯一候选并补齐 `jobs.recruiter`，不再误报 `job_identity_ambiguous`；多个兼容候选或空招聘者与其它招聘者冲突仍 `job_identity_ambiguous`，唯一精确招聘者候选仍优先，全部非空但均与当前不一致时保持原分离新职位行为；已存非空招聘者与当前不一致统一按 `job_recruiter_mismatch` 拒绝（含 `stable_id` 命中）且不覆盖；更新 SQL 仅在 `jobs.recruiter IS NULL OR TRIM(recruiter) = ''` 时显式补空，不覆盖已有非空招聘者。无 schema/迁移变化，仅合成内存 SQLite 验证。

2026-12-28 未读决策材料回退会话岗位上下文（离线实施，未实机）：`capture.py::load_hr_decision_material` 查询会话时同时读取 `hr_conversations.position`/`company`，`job_context` 标题/公司优先取关联 `jobs` 行，无关联 `jobs` 行或字段缺失时回退会话已存岗位/公司（职责仍取 `jobs.detail_text` 截断 2000 字符）；使未读后续纯卡片消息继续获得会话岗位上下文，无 schema/表列/迁移变化，决策材料结构不变。仅合成临时 SQLite 回归。

2026-12-27 holding 恢复发送租约隔离、假确认清理与误结案待办重开（离线实施，未实机）：`holds.py` 的 `GraphActionLease` 新增可选 `scope`，`reserve_graph_action` 按 workflow+主体键+动作类型+scope 原子预留（只匹配同 scope，新建时仅在非空 scope 时写入 payload），`latest_root_graph_action` 默认仅匹配未设 scope 的既有业务键，可指定同 scope 或 `any_scope=True` 读取最新同动作类型记录；旧 holding 的已 performed 输入/发送租约不会匹配新的作用域租约。`followups.py` 新增 `holding_recovery_reply_scope(reply_decision_id)`、`_attachment_holding_recovery_state` 与 `prepare_attachment_holding_recovery(ctx,message_key)`：只读恢复判定覆盖（a）旧 holding 已发送且同入站仍有纯附件/联系方式 pending 待办；（b）待办仅被旧 holding 出站对账 `already_answered_reconciled` 误结案为 answered 且无真实确认回复；（c）旧 holding 恢复写入的确认 `hr_reply` 为 `performed/sent` 但缺少该回复自己的 scoped `unread_reply_send` performed 图动作（假记录，linked 决定的 `holding_recovery=true` 且关联源 holding 回复）；同一入站存在其它已核验回复、未决 pending/unknown 回复或图动作、未决 `hr_followup_reply`、非纯原因待办、真实确认回复有自身 scoped 发送动作时返回 None，不放宽正常防重复边界。准备函数在 `BEGIN IMMEDIATE` 单事务内幂等失效假确认：仅对精确匹配的假 `hr_reply` 从 sent 收敛为 `not_performed`/`unverified_send_invalidated`（保留 reply_text、invalidated_outbound 键/哈希审计并移除 active outbound_message_key），仅当其 `new_outbound_verified` 文本出站内容/会话/键完全匹配且未被其它 performed 回复引用时删除该假消息行，并把被假确认或误结案关闭的纯原因待办从 answered 重开为 pending 记录 transition；后续正常发送成功仍关闭待办。仅合成/临时 SQLite（含并发两连接准备）验证。`hr_replies.py` 的 `reserve_hr_reply(allow_holding_recovery=True)` 仍只允许在唯一源 holding 之后追加一次；假确认未修复仍被拒绝，修复后可追加，真实确认成功后 detector 返回 None 再次预留仍 `hr_reply_snippet_unresolved`。

2026-12-27 已发送 holding 的匹配附件分支恢复辅助与确认预留（离线实施，未实机）：`followups.py` 新增只读 `pending_attachment_holding_recovery(conn, message_key)` 与内部 `_matched_attachment_contact_parameters`/`_ATTACHMENT_CONTACT_REASONS`（兼容入口原样导出）：仅当该入站最新 `hr_reply` 为 `performed/sent` 且 linked `hr_decision` 参数为 `role_fit=matched`、`intent=needs_human`、`response_mode in {human_review, none}`、非空且全部属于附件/联系方式原因、同入站存在纯附件/联系方式 pending `hr_followup`（排除 unknown_action）、同会话无 pending/unknown `hr_followup_reply` 时，返回旧参数与决定/回复/待办主键。`hr_replies.reserve_hr_reply` 新增可选 `allow_holding_recovery=False`：仅当前新 `hr_decision` 参数带 `holding_recovery=true` 且恢复辅助确认唯一旧 holding 回复时，允许为该入站追加一次固定确认句 `hr_reply` 预留；普通已发送回复、缺少旧 holding、重复恢复或缺少标记仍按原 `hr_reply_snippet_unresolved`/`hr_reply_record_state_conflict` 拒绝；新确认出站与原 holding 出站完整保留并沿用既有发送核销/待办对账合同。仅合成临时 SQLite 验证。

2026-12-27 新职位岗位方向跳过审计（离线实施，未实机）：`jobs.py` 新增 `JOB_ROLE_FILTER_DECISION="job_role_filter"`、`ROLE_MISMATCH_SKIP_REASON`/`ROLE_UNCERTAIN_SKIP_REASON`/`ROLE_FIT_SKIP_REASONS` 与 `record_role_fit_skip(ctx, job_id, reason=..., evidence=...)`，幂等写入 `job_role_filter/not_performed/action_taken=0` 决定（同职位已有跳过决定返回既有主键且零写库，非法原因/证据/job 抛 RecordError），不改写既有 `conversation_start`/`send_text`/`job_completed`/unknown；`job_decision_state` 识别该决定并返回 `skipped_role_mismatch` 或 `skipped_role_uncertain`，供后续批次跳过；`workflows.records` 兼容入口同步导出。仅合成临时 SQLite 验证。

2026-12-27 新职位重复会话识别与跳过审计（离线实施，未实机）：`jobs.py` 新增 `DUPLICATE_GREETING_VERIFIED_REASON`、`DUPLICATE_JOB_CONVERSATION_REASON`、`DUPLICATE_JOB_SKIP_REASONS`、`DUPLICATE_JOB_DECISION="job_duplicate"`；`duplicate_job_skip_reason` 只读汇总当前职位的显式身份、已存职位身份、历史决定载荷 `conversation_key` 与 `hr_conversations.job_id` 映射，按与 `save_conversation_start` 相同的公司+联系人/联系人+职位/预览键规则比对其它职位已核验问候（`job_completed` performed、jobs `conversation_and_greeting_verified`、同会话 `send_text` performed）或仍处理中（同会话 `send_text` pending/unknown 与活跃会话映射），返回稳定原因与仅含会话键/匹配职位主键的脱敏证据，不写库不访问设备；`record_duplicate_job_skip` 幂等写入独立 `job_duplicate/not_performed/action_taken=0` 决定，不改写原 `conversation_start`/`send_text`/`job_completed` 或 `jobs.communication_note`；`conversation_key_for_ref` 抽出与 `save_conversation_start` 同一键派生供开聊后发送前检查。`job_decision_state` 对已写跳过决定或存在 `send_text` 决定且命中重复的职位返回 `skipped_duplicate`（先于 completed 之外的 completed/needs_reconciliation 判断；completed 仍优先于待核对，只有 `conversation_start=unknown` 且无 `send_text` 的既有待核对职位仍 `needs_reconciliation`），其它状态和既有 unknown 不重放合同不变。仅合成 XML/临时 SQLite/替身验证。

2026-12-26 未读采集复用已核实出站同键记录（离线实施，未实机）：`capture.py::_save_hr_message` 在既有 `hr_messages` 行与新采集条目具有相同 `message_key`、会话、平台、方向、类型和正文时，接受已记录出站分类 `new_outbound_verified`（仅限 `text`）与 `unread_capture_outbound_v1` 的等价幂等复用，不因 classification/reason_code/observed_at 差异报 `hr_evidence_message_key_conflict`，保留原行分类/原因/观察时间等审计且不重复写行，返回既有 id；inbound 同分类及同身份字段仍幂等复用（保留原 reason/observed_at）。上述身份字段或分类不兼容（含不明/手工分类、`new_outbound_verified` 非文本）仍报 `hr_evidence_message_key_conflict`，inbound/未知/手工冲突不因采集放宽。`commit_hr_capture` 的跨键对齐与 `unread_capture_outbound_v1` 分类不变；后续决策材料仍按既有分类映射 `verified_outbound` 并参与披露去重。仅合成 XML/临时 SQLite 验证，未实机。

2026-12-26 新职位“与职位要求不匹配”跳过与遗留 unknown conversation_start 收敛（离线实施，未实机）：新增 `JOB_MATCH_SKIP_REASON="job_match_suggestion"`；`finish_decision` 新增可选 `reason`/`evidence`，仅调用方提供时并入版本化 `decision_value`（保留原 `device_operation_id`/`device_trace` 与旧字段语义）；`job_decision_state` 对 `conversation_start not_performed` 且 `decision_value.reason=job_match_suggestion` 返回 `skipped_mismatch`，其余 completed/needs_reconciliation/not_contacted 语义不变。新增 `unknown_conversation_start_decisions`、`conversation_start_recovery_status`、`_conversation_start_recovery_state`、`converge_unknown_conversation_start`：只读校验决定/operation/job 身份与无 performed/pending conversation_start、任何 send_text、job_completed、jobs 完成字段、关联 hr_conversation 冲突；仅接受严格脱敏关闭证据（dialog/identity_matched/closed/returned_to_detail/close_clicks==1），在 `BEGIN IMMEDIATE` 单事务将 unknown `conversation_start` 收敛为 `not_performed`/`action_taken=0`，保留原 payload/device_operation_id 并追加 reason/resolution/recovered_from_unknown/recovered_at/recovery_operation_id/recovery_evidence/transitions，不修改 operation 终态或其它决定；重复已收敛返回 `already_skipped` 零写库，证据不足/身份不符/已 performed 或 greeting 拒绝且零写库。工作流入口恢复尽力而为：记录校验/现场证据失败保持 unknown 零写库不重放，列表扫描按 `needs_reconciliation` 跳过该职位并继续其它职位。仅合成/内存 SQLite 验证。

2026-12-25 Inbox 人工回复 `unknown` 显式已发送收敛（离线实施，未实机）：`followups.py` 新增 `_validate_sent_verification` 与 `confirm_hr_followup_reply_sent`（经 `_store_followup_reply_outbound` 复用既有 `record_hr_followup_reply_result` 的唯一 `new_outbound_verified` 出站落库、会话更新与 `_close_followups_after_reply` 待办收尾）。仅允许显式 `confirmed_sent=True`、目标会话/入站证据一致、`reply_sha256` 合法且与 `evidence.content` 的 UTF-8 SHA-256 精确一致时，跨 operation 在 `BEGIN IMMEDIATE` 单事务内把 `action_result/state == unknown` 的 `hr_followup_reply` 收敛为 `performed`/`sent`，保存 `resolution=confirmed_sent`、`sent_verification`、`outbound_message_key` 与原 transitions 并以 `reason=user_confirmed_sent` 追加 transition；同证据已收敛重复调用幂等返回 False，非 unknown（含普通 performed/reserved/not_performed）一律拒绝且不自动降级。不新增表/列/迁移，不保存核对正文到 verification/错误消息。

`workflows.records` 是共享持久化层的兼容包：原单体共享持久化模块已按职责拆入本目录（旧单体文件已删除，`workflows.records` 现为包），`__init__.py` 重新导出全部原模块可见符号，仓库内既有 `from workflows.records import ...` 与 `records.<name>` 引用保持不变。`tests/test_workflows/test_records_package_compat.py` 断言每个符号只在唯一子模块定义且兼容入口导出同一对象。

## 目录职责

使用现有 SQLite 七表读写新职位与未读 HR 的职位、别名、发现、会话、消息、决定、operation、`graph_action`、`hr_reply`、`hr_followup`、采集快照、视觉审核、未读检查点和消息清理派发预留；负责事务、幂等、预留/核销和审计边界。不新增业务表或列、不实现设备动作、不编排工作流顺序。

## 文件索引

- `__init__.py`：兼容入口，重新导出拆分后的全部原模块可见符号（含原模块级常量、异常、数据类和私有 helper）。
- `common.py`：工作流记录层错误、常量、身份字段去重、JSON 编解码、键校验与 `BEGIN IMMEDIATE` 事务辅助。
- `operations.py`：新职位与未读 HR 的 operation 生命周期（创建、复用根 operation、待处理 operation、结案），并读取 HR operation 平台、会话与证据辅助。
- `holds.py`：`graph_action` 与设备串行 OS 文件锁的预留、持有、核验及状态查询；含 `acquire_device_hold`（同机 serial 哈希锁）、`GraphActionHold`、可选 `scope` 租约隔离、`latest_root_graph_action(scope/any_scope)`、终态核销与计数。
- `cleanup.py`：消息清理派发预留/结果持久化、明确拒绝后的手机端删除审计决定。
- `capture.py`：未读 HR 消息证据、独立聊天快照、视觉审核与历史回复状态读写；`_save_hr_message` 同键复用已核实出站/采集出站并保留原审计、`load_hr_decision_material`（读取 `hr_messages` 与快照 `history_messages` 已同步后缀，`job_context` 优先关联 jobs，缺失回退会话 `position`/`company`）、`known_auto_draft_hashes`。
- `followups.py`：HR 待办、unknown 动作待办、追问回复预留/核销/收敛（`reserve_hr_followup_reply`、`record_hr_followup_reply_result`、`confirm_hr_followup_reply_not_sent`、`confirm_hr_followup_reply_sent`、`resolve_hr_followup`、`reconcile_pending_followups_after_outbound`），以及只读 `pending_attachment_holding_recovery`（旧 holding matched 纯附件/联系方式 pending/误结案/假确认恢复依据）、`holding_recovery_reply_scope` 与原子修复 `prepare_attachment_holding_recovery`。
- `hr_replies.py`：未读 HR 回复决定、预留、结果核销与 unknown 收敛（`save_hr_decision`、`reserve_hr_reply`、`record_hr_reply_result`、`reconcile_hr_reply_unknown`）。
- `checkpoint.py`：未读扫描检查点读写、结案与 BOSS HR 会话身份登记（`register_boss_hr`）。
- `discovery.py`：未读发现观察、采集提交、发现结案与回复发送文本解析（`save_unread_observation`、`finish_unread_discovery`、`commit_hr_capture`；`commit_hr_capture` 对最新视口出站做既有跨键已核验出站对齐，带 `history_suffix` 的更早新增后缀只按同键幂等追加）。
- `unread_reconcile.py`：凭只读证据收敛未读顶部入口动作与回复发送的 unknown 图动作和发现记录（`reconcile_unknown_unread_action`、`reconcile_unknown_unread_resume`、`reconcile_unknown_unread_reply_send`）。
- `jobs.py`：新职位批次的职位发现/详情、职位身份解析（`_resolve_job_id` 唯一候选空 recruiter 补齐、多候选/招聘者冲突拒绝、更新 SQL 不覆盖非空 recruiter）、决定创建与收尾、建议跳过原因与 `skipped_mismatch` 状态、岗位方向跳过（`record_role_fit_skip`、`job_role_filter`、`skipped_role_mismatch`/`skipped_role_uncertain` 与脱敏证据）、重复会话识别（`duplicate_job_skip_reason`、`record_duplicate_job_skip`、`skipped_duplicate`、`job_duplicate` 审计与脱敏证据）、`conversation_key_for_ref`、会话启动、招呼发送核销、冷却/日限计算、未完成决定查询及遗留 unknown `conversation_start` 身份核对/原子收敛。
- `AGENTS.md`：本目录职责、文件索引与维护要求。
- `CLAUDE.md`：仅通过 `@AGENTS.md` 转引本指南。

## 约束与合同

- 所有子模块共用现有七表与 `database.models`/`database.queries`；不新增表、列或迁移，不把聊天正文或凭据写入错误消息或日志。
- 每个函数/类/常量只在一个子模块定义，`__init__.py` 只重导出、不新增实现；新增或移动符号时同步更新 `__init__.py` 和兼容测试。
- 写入函数继续遵守事务、幂等、预留/核销、unknown 不重放与 `decision_value.state` 镜像合同；调用方仍通过 `workflows.records` 兼容入口引用。
- 不修改生产逻辑时，本目录文件索引或接口合同变化仍需同步 `workflows/AGENTS.md`。

## 验证

在仓库根运行 `python -m unittest discover -s tests -v`（已覆盖本包）；定向兼容检查为 `python -m unittest tests.test_workflows.test_records_package_compat -v`。
