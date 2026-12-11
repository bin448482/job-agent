# cli/AGENTS.md 历史原文

来源：`cli/AGENTS.md`。以下为正文精简时被删除或替换区间的逐字原文（含原空行及旧合同），按原行号顺序保存；章节整体重整时包含旧索引/模板。现行规则以来源正文为准，旧记录不构成执行授权或当前验收结论。

## 来源行 2–7：# cli 模块索引


2026-12-11 已移除运行监控命令、提示与事件跟随；dispatch_logged（及旧名 _dispatch_logged）继续预生成 operation_id、持有设备锁、输出业务 JSON 并保留退出码，设备忙仍返回 blocked/device_busy。

2026-12-11 `unread-reply` 结果增加 `recover_stage/recovery_reason/recovery_attempts`：分别为待处理恢复的原业务节点、稳定触发原因、当前目标累计恢复次数；无请求时阶段/原因为 null，无尝试为 0，启动失败和 not_found 也输出默认值。已打开目标聊天经核验并采集成功后继续并行审核，清除旧检查点的失效恢复控制。审核 hold 仍暂停，真实错误保留受限恢复；未实机验证。

2026-12-10 T7：`main.py` 已接入 `inbox verify ITEM|--all --serial SERIAL` 与 `inbox reply ITEM --text-file PATH --serial SERIAL`；`commands/inbox.py` 装配 T3/T6，读取 UTF-8 原文且保留换行，核对结果经 records 保存展示依据，终态走既有生命周期入口。`commands/workflow.py.dispatch_logged` 按 operation 持有 serial 级 OS 锁，覆盖全部六类 CLI 设备入口，跨工作树/库/进程共享，忙时 device_busy 立即返回 1；不承诺跨主机。设备命令始终单行脱敏 JSON，带 operation_id；正文只由 show 输出。verify 的 verified/missing/ambiguous/superseded 返回 0，unverified/blocked/unknown 返回 1；参数配置错误 2。`--max-seconds` 默认 90。仅离线已实施，未实机；临时合成检查见忽略的 `data/t7-check/`。

## 来源行 12–13：## 目录职责


2026-12-11 `inbox dismiss` 新增 `--followup-id N`，按待办主键精确关闭同会话中较早的一条；`item` 与 `--followup-id` 二选一，缺省或同给返回 `inbox_dismiss_target_invalid`（2）。解析走 `database.queries.pending_followup_target`（只读，要求 `hr_followup`/`message`/`pending`），关闭仍经 `resolve_hr_followup` 审计与 operation 终态，不批量、不跨会话。已离线验证，未实机。

## 来源行 73–73：### inbox（本地消息收件箱）

python -m cli inbox dismiss ITEM --note TEXT [--reason TEXT]

## 来源行 78–78：### inbox（本地消息收件箱）

show 是唯一允许向 stdout 输出聊天正文的命令，包含原问题、库内上下文、原因、草稿及当前画像披露配置；`contains_chat_body=true` 标记该例外，画像缺失/非法时仍显示详情及稳定原因码。dismiss 只调用 T2 接口关闭所选具体 followup，不影响同组或同会话其他待办，原因保留在本地审计、不回显；单行 JSON 包含 item、followup_id、计数、operation_id。退出码 0 完成，2 参数/配置错误，1 查无目标、数据库/查询/记录或状态冲突。list/show 不写记录；T7 已接入 verify/reply 设备命令。2026-12-10 使用本机忽略目录的独立合成 SQLite 库/临时脚本完成 37 个装配与脱敏场景，既有 CLI 主入口 34 个测试方法通过；不提交临时脚本，未操作真实设备/模型/正式库/画像，不代表实机通过。

## 来源行 92–92：### workflow（工作流执行）

每次工作流分派由 `dispatch_logged` 按工作流预生成并注入 `operation_id`，在 serial 设备锁内直接调用命令并保留业务退出码。stdout 为业务单行 JSON。

## 来源行 100–100：### workflow（工作流执行）

`unread-reply` 是正式未读图的显式目标模式：`--conversation` 必填（保存的 `conversation_key` 或 Inbox `item_id`）。同一预检与数据库检查后解析会话键，传给 `run_unread_graph(target_conversation=...)`；不调用 `apply_filter`/`scan_list`，从已保存 `ConversationRef` 直接打开，已读会话可处理且不补读历史。非拒绝按 resume→wechat→phone→reply 执行；拒绝跳过顶部动作并走 `rejected_delete`。各动作默认开启，分别可由 `--no-authorize-resume/wechat/phone/replies/delete-rejected` 关闭。输出 `status`（`sent|no_reply|not_found|blocked|unknown`）、reason、会话/消息键、`locate_scans=0`、阶段计时及四动作 `actions` 摘要。披露未知按未披露处理并追加画像披露。仅当非明确拒绝、语义决定原为 `human_review` 且原因码全部属于附件/联系方式（`attachment_action_requires_todo`、`contact_exchange_requires_todo`），并且本次 resume/wechat/phone 至少一项真实 `performed` 时，程序将决定改为 `interested`/`draft` 并使用固定句“简历已经发您了，方便的话我们可以进一步沟通。”；清空人工原因与事实键，仍应用披露追加及长度/数字校验。未执行动作不生成该句；薪资等混合或其他受保护原因仍保持人工审核。未实机验证。

## 来源行 104–104：### workflow（工作流执行）

`cleanup` 是消息清理入口，有 `--dry-run` 与 `--delete` 两种互斥模式，二者必须显式给出：都不给返回 `mode_required`，同时给返回 `dry_run_delete_conflict`，都在加载 `Settings`、创建设备或调用动作前完成校验。`--dry-run`：从 `.env` 读取 `MESSAGE_CLEANUP_DAYS`，导航空消息列表并按 B3 读取/滚动做跨屏去重和候选分类，输出单行脱敏计数；不删除、不写库、不保存证据、不切换筛选。`--delete`：打开既有业务库（`create=False`、`quick_check`+七表校验，否则 `database_unavailable`）、登记 `operation_records`、构建设备运行 `run_message_cleanup_delete`（已读筛选、直接以应用筛选后的视口为起点逐屏向下、删除后重读当前视口继续、先审计后删除、unknown 停止、恢复筛选、证据写忽略目录；不再上滑到顶，顶部只在起始页带显式标记时才算证明，否则 `scan_reason=top_not_verified`），结束后写终态；失败返回 `audit_failed`/`workflow_setup_failed`/`workflow_failed`。单条删除预计约 10–20 秒，600 秒预算通常可删除约 20–40 条。`--delete` 只属于 `cleanup`，其他工作流传入返回 `delete_unsupported`。`serial` 必须非空，`--max-seconds` 必须为正整数；`--db`、`--manual`、`--action`、其他工作流授权参数和 `--evidence-dir` 明确拒绝（`*_unsupported`）。`--dry-run` 用于其他工作流返回 `dry_run_unsupported`。结果为单行脱敏 JSON，不含联系人、公司、职位、预览、证据或本机绝对路径；`--delete` 只给相对 `evidence_ref`。真实删除未实机验收。

## 来源行 115–115：## 依赖

- `workflows.boss.unread_reply` 模块（单会话回复入口编排）
