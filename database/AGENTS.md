# database/ 目录指南

2026-12-30 自动只读收敛的 unknown 人工回复目标查询（离线实施，未实机）：`database.queries.unknown_hr_followup_reply_targets(conn)` 只读返回仍为 `action_result=unknown` 的 `hr_followup_reply` 预占（`decision_id`/`message_key`/`conversation_key` 及会话 `contact_name`/`company`/`position`），供 `inbox reconcile-reply --all --auto-verify-sent` 与 `auto run` 预检发现目标；仅 JOIN 现有七表，不写库、不改 schema，查询失败转 `inbox_query_failed`。

2026-12-30 Inbox 本地历史只读查询（离线实施，未实机）：`database.queries.recorded_history_messages(conn, conversation_key)` 按 `ORDER BY observed_at, id` 只读返回同会话全部 `hr_messages` 的 `message_key`/`direction`/`message_type`/`content`/`classification`，供 `reconcile-reply --confirmed-sent` 从聊天底部向上比对本地保存历史并仅在新增后缀核对；空会话键返回 `inbox_conversation_key_invalid`，查询失败转 `inbox_query_failed`；不写库、不改 schema。

2026-12-24 Inbox 顶部动作上下文查询（离线实施，未实机）：`database.queries.recorded_top_action_context(conn, conversation_key)` 只读返回同会话各顶部 `graph_action` 类型最新状态（坏 JSON/缺动作类型/未知状态保守跳过）、同 operation 已 `performed` 的 `hr_reply`/`hr_followup_reply` 出站消息键与最近入站时间，供 Inbox 核对识别本流程顶部动作内部产物；不返回聊天正文/证据，不写库、不改 schema；空会话键返回 `inbox_conversation_key_invalid`，查询失败转 `inbox_query_failed`。新增合成数据库回归。

2026-12-24 未读审核项 Inbox 投影（离线实施，未实机）：`list_inbox_items` 在既有会话投影之外合并 `workflow_decisions` 中 `decision_type=unread_review`、`action_result=pending` 的记录（无需 `hr_messages`）；投影为 `item_id=review:<decision_id>`、`status=needs_review`、`review_kind`/`review_category`/`review_decision_id`，并将 `contact_name`/`company`/`position`/`conversation_key`/`message_key` 置空、`context=[]`，避免暴露身份明文/正文/绝对路径。`get_inbox_item("review:<id>")` 仅命中 pending 审核项并返回 `contains_chat_body=false`；非数字/非 pending/已关闭返回稳定错误或 None。`--needs-review`/`--status needs_review`/`--since`/`--run` 均支持审核项；不新增表、列或迁移，schema 不变。新增合成数据库回归。

2026-12-23 Inbox 已知出站查询（离线实施，未实机）：`database.queries.recorded_outbound_messages(conn, conversation_key)` 只读返回同会话全部 `hr_messages` 出站行的 `message_key`/`message_type`/`content`/`classification`，供 Inbox verify/reply 基于完整会话历史区分库内发送与未记录人工出站；不读入站或他会话，空键返回 `inbox_conversation_key_invalid`，查询失败转 `inbox_query_failed`。未改 schema 或既有公开投影；新增合成数据库回归。

2026-12-22 Inbox 会话级回复语义（离线实施，未实机）：查询层投影保持一个会话一个 item，同一轮多条连续 HR 入站的多个 pending followup 仍归入同一会话 item，目标取最新 pending 入站；旧待办在最新入站后仍保持可见，成功人工回复由记录层统一收尾。未改 schema 或公共查询接口，新增合成投影回归。

2026-12-12 无公司会话职位层身份：`boss_conversation_key` 新增可选 `job` 参数，身份层级为有公司 `boss:contact:`（公司+联系人）、无公司有职位 `boss:jobcontact:`（联系人+职位）、再缺职位 `boss:message:`（联系人+预览哈希）；`has_pending_followup_for_ref` 精确匹配同步传职位。`ux_hr_conversations_identity` 部分唯一索引仍只约束有公司行，职位层靠确定性键派生与登记时存在性检查防重。离线合成回归通过，未迁移正式库、未实机。

2026-12-12 数据库结构第二批：断点主体键改存会话/观察键，无业务主体时使用 `operation`；视觉审核主体键使用帧证据引用；新增 `authorization_source`；`jobs` 删除三个死列，职位复用改依赖列表别名/可见身份。迁移重建两表并保留别名/发现外键，只在临时库验证，未访问真实库。

2026-12-12 数据库结构第一批：下线 `vw_pending_conversations` 和对应查询/CLI；`operation_records.error_detail` 改名为 `run_detail`；新 schema 移除 `hr_conversations` 内联 `UNIQUE(platform, contact_name, job_id)`，保留部分唯一索引 `ux_hr_conversations_identity`。`migrate_database.py --apply` 对既有库执行列改名、会话表重建、索引/视图恢复与校验；仅在临时库验证，未访问真实库。

2026-12-12 会话身份唯一索引：`ux_hr_conversations_identity` 仅约束有公司行，按平台、折叠空白后的联系人和公司比较并保留大小写；索引表达式覆盖首尾空格、连续空格与制表符，迁移使用与 `boss_conversation_key` 相同的 Python 空白折叠规则规范旧 BOSS 身份。旧 `UNIQUE(platform, contact_name, job_id)` 已从 schema 删除，迁移在事务内重建会话表移除此约束并于重复会话合并后恢复索引。旧库必须先迁移。

2026-12-11 冗余表列清理：业务库由九表精简为七表，移除从未写入的 `trace_records`/`page_snapshots`，以及 `hr_conversations` 的 `last_intent`/`last_inbound_text`/`last_outgoing_text`/`last_outgoing_at`/`pending_outgoing_text`/`pending_outgoing_at`/`last_read_at`、`hr_messages.message_index`、`operation_records.worker_id`；`vw_pending_conversations` 改为按入站消息计数并保留 `pending_outgoing_text`/`last_read_at` 空列，`vw_operation_summary` 的 `trace_entries` 固定为 0，查询输出键不变。新增 `scripts/cleanup_schema.py`（默认预演、`--apply` 备份、`--vacuum`）；本机库已执行并保留备份。`TraceRecord`/`PageSnapshot` 模型与 `insert_trace`/`insert_snapshot` 导出同时移除。未操作设备或模型。

2026-12-11 时间统一 +08:00：`models.py` 新增 `LOCAL_TZ`、`now_local()`、`now_local_iso()`，模型默认时间与 `RunContext.now_local()` 均固定 +08:00；`insert_model` 对 `created_at`/`updated_at` 显式补值，兼容仍保留旧 `CURRENT_TIMESTAMP` 默认值的既有表；`schema.sql` 的全部 `CURRENT_TIMESTAMP` 默认值改为 `strftime('%Y-%m-%dT%H:%M:%S+08:00','now','+8 hours')`；新增 `(decision_type,subject_key)`、`(decision_type,action_result)`、`(conversation_key,observed_at)` 索引。本机业务库已用 `scripts/migrate_database.py --apply` 完成规范化与合并；其它既有副本仍需单独执行。离线实施，未操作设备或模型。

2026-12-12 Inbox 外部答复顺序：`_inbox_projection` 以 `(observed_at, id)` 比较目标入站与出站；pending followup 同时间戳时，较大出站 id 判为 `answered_external`，较小 id 不算答复。目标消息 id 缺失时沿用严格时间比较。公开投影字段与状态枚举不变。

2026-12-11 Inbox 投影：pending 待办不再因“目标入站之后出现更新入站”被直接投影为 `superseded`；显式 superseded 仍优先，pending 继续按未决发送、verify 状态和等待话术判定，保证 `--needs-review` 能看到未结待办。离线验证，未实机。

Inbox 的 `resolution` 为脱敏公开投影字段：终态优先读取结构化 payload.resolution，旧记录回退 action_result；answered_external 与普通 answered/dismissed 可在 list/show 区分，终态不因后续入站回退，不解析审计 note。

2026-12-10 T7：`queries.py` 提供统一 `boss_conversation_key(company, contact, preview_hash=None)`（合并空白、保留大小写），供 records 和精确 pending 查询共用；`cleanup_pending_followup_for_ref(conn, ref)` 返回清理保护原因，精确未命中时保留同联系人保护，覆盖旧 boss:observed: 键、缺预览和同名多会话，查询异常保守跳过。`has_unresolved_inbox_send(conn, conversation_key)` 统一识别人工/自动消息回复 pending/unknown 及会话级 graph_action reserved/pending/unknown，供投影、预留与 reply 使用；不新增表列或迁移。离线已实施，未实机。

## 目录职责

2026-12-11 新增只读 `pending_followup_target(conn, followup_id)`：按待办主键返回 `message_key`/`conversation_key`/`item_id`，仅命中 `hr_followup` + `subject_type=message` + `action_result=pending`，非法主键返回 `inbox_followup_id_invalid`，查询失败转 `inbox_query_failed`。供 `inbox dismiss --followup-id` 精确关闭同会话较早待办；不新增表列或迁移。离线验证，未实机。

提供 job-agent 的 SQLite 数据模型、表结构、事务和查询接口，供动作与工作流模块复用。

## 当前结构

- `models.py`：7 个核心实体的 dataclass 与序列化方法；职位模型不含死列，工作流决定包含 `authorization_source`；`LOCAL_TZ`/`now_local()`/`now_local_iso()` 提供全库统一的 +08:00 时钟。
- `queries.py`：连接、事务、模型 CRUD、职位与 `vw_operation_summary` 查询；不再提供历史 pending 会话视图查询。另含只读 Inbox 查询 `list_inbox_items`、`get_inbox_item`、`pending_followups_for_conversation`、`recorded_outbound_messages`、`recorded_history_messages`、`recorded_top_action_context`、`unknown_hr_followup_reply_targets`、`has_pending_followup_for_ref`，以七表现有记录推导状态并分离列表/详情正文投影，同时把 pending `unread_review` 审核项合并为脱敏 `review:<id>` item（无需 `hr_messages`，不含身份明文/正文/路径）；`open_db(create=False)` 通过 SQLite `mode=rw` 只打开已存在文件。
- `schema.sql`：7 张表和 1 个视图的 SQLite DDL；时间列默认 `+08:00` ISO-8601；`operation_records.run_detail` 保存运行明细；`workflow_decisions` 支持 conversation/job/message/capture/operation 主体和授权来源枚举。
- `__init__.py`：公共模型与函数导出。
- `AGENTS.md`：本目录索引。
- `CLAUDE.md`：转引本文件。

## 验证方式

在仓库根目录运行 `python -m unittest discover -s tests -v`（已覆盖 `tests/test_database/`；定向 `python -m unittest discover -s tests/test_database -v`），并使用 `sqlite3 :memory: < database/schema.sql` 验证 DDL（若系统安装 sqlite3 CLI）。

## 已知限制

`workflow_decisions.subject_key` 按设计是动态关联，数据库不会对其执行跨表外键校验；JSON 字段也由调用方负责验证。旧主体键、授权来源和职位死列需通过 `scripts/migrate_database.py --apply` 迁移；第二批只在临时库验证，未访问真实业务库。

时间默认值改成 +08:00 后，旧库中由 `CURRENT_TIMESTAMP` 写入的空格格式记录不会自动改变；执行 `scripts/migrate_database.py --apply` 前，同一列可能混存格式并导致字符串排序错误。历史 `authorization_source` 只能按 `authorized`/`action_taken` 启发式回填，不能证明真实命令行来源；新 CLI 会记录显式开启、策略默认或关闭来源。判断动作是否执行应看 `action_taken`/`action_result`。

## 同步维护要求

修改表字段、视图或公共查询接口时，同步更新本文件和对应测试。Inbox 查询仅操作现有表；列表不返回正文，详情按精确 item/conversation 键定位，清理身份查询要求公司+联系人或联系人+预览哈希完整匹配。`open_db` 默认仍允许显式建库/初始化；处理已有业务库的入口可用 `initialize=False, create=False` 阻止隐式建库。

## 2026-12-10 Inbox 查询实现

`queries.py` 实现 T1 的四个 Inbox 只读查询和 `InboxQueryError.reason` 稳定错误码，不增加 schema 或公共包导出。独立合成 SQLite 检查通过 24 项断言，覆盖投影脱敏、pending 列表与详情正文、`needs_review/holding_sent/reconcile/missing/superseded/closed/auto_replied/no_reply` 状态、时间/状态/needs-review/limit/operation 筛选、最近观察时间、无公司同名会话不合并、精确清理身份与不完整身份拒绝；初次检查发现已记录的等待话术出站被误判为外部回复，现按 `outbound_message_key` 排除并复验通过。临时检查脚本留在忽略的 `data/tmp_checks/`，未提交；未连接实机、正式库或真实素材。
