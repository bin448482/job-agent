# cli 模块索引

2026-12-11 `unread-reply` 结果增加 `recover_stage/recovery_reason/recovery_attempts`：分别为待处理恢复的原业务节点、稳定触发原因、当前目标累计恢复次数；无请求时阶段/原因为 null，无尝试为 0，启动失败和 not_found 也输出默认值。已打开目标聊天经核验并采集成功后继续并行审核，清除旧检查点的失效恢复控制；新请求在 journal 写 `recover.request(stage, reason)`。审核 hold 仍暂停，真实错误保留受限恢复；未实机验证。

2026-12-10 T7：`main.py` 已接入 `inbox verify ITEM|--all --serial SERIAL` 与 `inbox reply ITEM --text-file PATH --serial SERIAL`；`commands/inbox.py` 装配 T3/T6，读取 UTF-8 原文且保留换行，核对结果经 records 保存展示依据，终态走既有生命周期入口。`commands/workflow.py.dispatch_logged` 在同一 operation journal 内持有 serial 级 OS 锁，覆盖全部六类 CLI 设备入口，跨工作树/库/进程共享，忙时 device_busy 立即返回 1；不承诺跨主机。设备命令始终单行脱敏 JSON，带 operation_id；正文只由 show 输出。verify 的 verified/missing/ambiguous/superseded 返回 0，unverified/blocked/unknown 返回 1；参数配置错误 2。`--max-seconds` 默认 90，支持 `--monitor/--quiet`。仅离线已实施，未实机；临时合成检查见忽略的 `data/t7-check/`。

chat-shortcut 的 --action confirm-resume 在当前附件简历确认框内点击一次。

## 目录职责

2026-12-11 `inbox dismiss` 新增 `--followup-id N`，按待办主键精确关闭同会话中较早的一条；`item` 与 `--followup-id` 二选一，缺省或同给返回 `inbox_dismiss_target_invalid`（2）。解析走 `database.queries.pending_followup_target`（只读，要求 `hr_followup`/`message`/`pending`），关闭仍经 `resolve_hr_followup` 审计与 operation 终态，不批量、不跨会话。已离线验证，未实机。

`cli/` 是 job-agent 的命令行接口模块，提供本地开发和测试的 CLI 工具。

## 文件结构

- `__init__.py`: 导出主函数 `main()`
- `__main__.py`: 支持 `python -m cli` 的入口点
- `main.py`: 命令路由和参数解析（argparse）
- `_output.py`: 共享的单行 JSON 输出 helper，统一 doctor/query 之外工作流命令的序列化与退出码
- `commands/`: 子命令实现模块
  - `__init__.py`: 导出 doctor、query 和通用 workflow 处理器
  - `doctor.py`: 诊断工具（ADB、数据库、工作流）与 `doctor monitor` 只读运行观察器转发
  - `query.py`: 数据查询工具
  - `inbox.py`: 纯本地消息 Inbox 清单、正文详情、待办关闭、补充问题导出与已确认答案回写；补充复用 `llm.resume_data`，不创建设备、不调用模型
  - `profile.py`: 纯本地画像 `init/import/apply/render/pending`；复用模板、`apply_resume_data`、`render_resume_html` 与 inbox 问题生成，不复制第二份回写逻辑
  - `workflow.py`: 保留通用工作流入口，并路由新职位批次、未读 HR、聊天顶部入口和消息清理命令；各工作流分派经 `workflows.monitor.dispatch_run` 统一发出 `run.start/run.end`（工作流名、退出码、耗时），且 journal 使用与该次结果 JSON 相同的 `operation_id`；`dispatch_logged` 开始时向 stderr 提示 `doctor monitor --latest --follow`、结束后按结果 `operation_id` 提示精确 `--operation <id> --follow`（`--quiet` 关闭），`--monitor` 时于 stderr 实时逐行打印 `[ts] event node/branch stage status duration` 脱敏事件
  - `new_jobs.py`: BOSS 新职位批次专用 CLI，读取本机画像招呼覆盖（缺失时用默认句），不校验 LLM 配置；把 `Settings` 与 `--evidence-dir` 透传给工作流，用于“沟通入口缺失”时的截图审核（仅判定职位已关闭才跳过）
  - `unread_messages.py`: 未读工作流共享预检/profile 加载、既有数据库校验、设备资源构造与单行 JSON 输出
  - `unread_reply.py`: 单会话目标入口，校验参数/预检与既有数据库后构建设备，调用 `workflows.boss.unread_graph.run_unread_graph(target_conversation=...)`；`ctx` 按关键字传递，图启动异常只输出异常类名；不筛选/扫描列表/补读历史，默认执行 resume/wechat/phone/reply 与拒绝删除；对应 `--no-authorize-*` 关闭，输出脱敏 `actions` 摘要及 `sent|no_reply|not_found|blocked|unknown`
  - `chat_shortcut.py`: 当前聊天顶部入口单次点击/取消预览，校验参数后构建设备，输出单行脱敏 JSON
  - `cleanup.py`: 消息清理入口，`--dry-run` 构建设备执行只读扫描，`--delete` 打开既有业务库执行正式删除批次；二者互斥、缺省 `mode_required`
  - `AGENTS.md`: 子命令目录索引与公共约束
  - `CLAUDE.md`: 仅通过 `@AGENTS.md` 转引子命令指南

## 命令接口

`python -m cli inbox supplement [--item ITEM] [--format text|json] [--profile PATH] [--answers-file PATH] [--resume-json PATH]` 只读打开既有库并设为 `query_only`，按 pending followup 导出 `supplement_questions` 问题；给定 item 精确定位单条会话，省略时遍历 Inbox 既有顺序。`--answers-file` 接受 `{"answers":[{"fact_id":"...","text":"...","confirmed":true}]}`，可选 `topic/section/order/kind`；只有本次导出允许的事实键可回写。回写复用 `apply_resume_data`，备份画像至 git 忽略的同目录文件并原子替换，随后生成 canonical ResumeData JSON；JSON 写入失败会恢复画像。结果不含答案文本，confirmed=false 保持 `needs_human`。补充不发送消息、不改变 pending 状态，仍须显式 `inbox reply` 或 `dismiss`。该命令不创建设备、取设备锁、登记 operation 或调用 LLM。

### profile（本地画像维护）

```text
python -m cli profile init [--profile PATH] [--disclosure TEXT] [--greeting TEXT] [--keeps-contact|--no-keeps-contact] [--salary-floor-k N]
python -m cli profile import --from FILE [--format auto|markdown|resume-json] [--profile PATH] [--out PATH]
python -m cli profile apply --candidates FILE [--confirm-ids IDS|--confirm-all] [--profile PATH] [--resume-json PATH]
python -m cli profile render [--profile PATH] [--template default|timeline|modern] [--out DIR]
python -m cli profile pending [--db PATH] [--item ITEM] [--profile PATH] [--out FILE]
```

纯本地、不调用设备；`init` 与 `doctor fix` 同源模板且不覆盖已有文件，`apply` 只经显式确认转 `answerable`，`render` 只生成派生 HTML/JSON，`pending` 复用 inbox 问题生成并写模板（答案经既有 `inbox supplement --answers-file` 回写）。P2 `profile extract [--db PATH] [--profile PATH] [--limit N]` 为独立命令：仅从人工已核验答复调用受限 LLM 抽取待确认候选（数字溯源、台账只抽一次），输出完整候选快照，仍须经 `apply` 显式确认。详见 `docs/job-agent_画像初始化与增量补充_设计说明.md`。

### doctor（诊断工具）
```
python -m cli doctor [status|adb|database|workflow|check|fix|monitor] [--format text|json] [--workflow unread-messages] [--profile PATH] [--probe-llm | --no-probe-llm]
python -m cli doctor monitor [--operation ID | --latest] [--follow] [--summary] [--stop-request] [--steps N]
```
调用 `doctor` 模块的诊断函数，输出诊断报告。`check` 默认包含未读 HR 共享预检和 Node/promptfoo 可选状态；`--workflow unread-messages` 显示目标工作流；`fix --workflow unread-messages` 只初始化缺失的工作流模板和目录。check/fix 以当前工作目录为项目根读取 `.env`，不会依赖主仓库配置。ADB 命令、绝对路径或项目根相对路径读取 `.env` 的 `ADB_PATH`；默认 IME 按 `ADB_KEYBOARD_PACKAGE` 检查唯一注册组件，不要求改变设备默认输入法。`doctor check --workflow unread-messages` 默认发送一次固定合成连通性探针，可用 `--no-probe-llm` 关闭；未指定 workflow 的检查默认不探测，`--probe-llm` 可显式开启。`doctor fix` 不允许开启探针。参数 None/False/True 分别表示按 workflow 默认、显式关闭、显式开启。

`doctor monitor` 为只读运行观察器：读取 `workflows.monitor.Journal` 写入的 `data/logs/monitor/*.jsonl`，按 `--operation` 或 `--latest`（不区分 workflow）选择一次运行，显示当前阶段、活跃节点/分支、在途 LLM 调用、最近步骤、耗时分布（含 p50/p95）与错误；`--summary` 展示各阶段与并行分支耗时分布，`--follow` 边运行边刷新、进程结束自动退出，`--stop-request` 只写停止哨兵（停止在运行中的节点边界生效）。该命令不需要 `.env`/Settings，先于配置加载返回；不写业务库、不操作设备、不调用模型，输出不含聊天正文、提示词原文、模型输出、姓名、路径或凭据。

### query（数据查询）
```
python -m cli query jobs [--limit N] [--platform PLATFORM] [--format text|json]
python -m cli query conversations [--platform PLATFORM] [--format text|json]
```
调用 `database.queries` 中的查询函数，格式化输出表格或 JSON。`--db` 省略时使用 `.env` 的 `DB_PATH`。

### inbox（本地消息收件箱）

```
python -m cli inbox list [--status STATUS] [--needs-review] [--since ISO] [--limit N] [--run OPERATION_ID] [--format text|json]
python -m cli inbox show ITEM [--format text|json]
python -m cli inbox dismiss ITEM --note TEXT [--reason TEXT]
```

仅使用 `.env` 的既有数据库配置，不读取系统环境，不创建或迁移库，不创建设备、不调用模型或 LLM 预检。list 默认显示全部有消息记录的会话，按最后观察时间倒序；表格和单行 JSON 都显示 `data_asof` 和“数据来自上次同步，非手机实时未读”。list 只含身份、时间、状态、原因码等清单投影，不含正文。展示按公司+联系人归组（无公司按联系人），JSON 用 `display_groups.item_ids` 引用独立 `items`；展示组不能用于关闭。

show 是唯一允许向 stdout 输出聊天正文的命令，包含原问题、库内上下文、原因、草稿及当前画像披露配置；`contains_chat_body=true` 标记该例外，画像缺失/非法时仍显示详情及稳定原因码。dismiss 只调用 T2 接口关闭所选具体 followup，不影响同组或同会话其他待办，原因保留在本地审计、不回显；单行 JSON 包含 item、followup_id、计数、operation_id。退出码 0 完成，2 参数/配置错误，1 查无目标、数据库/查询/记录或状态冲突。list/show 不写记录；T7 已接入 verify/reply 的 journal、监控和设备命令。2026-12-10 使用本机忽略目录的独立合成 SQLite 库/临时脚本完成 37 个装配与脱敏场景，既有 CLI 主入口 34 个测试方法通过；不提交临时脚本，未操作真实设备/模型/正式库/画像，不代表实机通过。

### workflow（工作流执行）
```
python -m cli workflow WORKFLOW_ID [--format text|json] [--monitor | --quiet]
python -m cli workflow new-jobs --serial SERIAL [--max-seconds N] [--manual] [--evidence-dir DIR] [--profile PATH] [--monitor | --quiet]
python -m cli workflow unread-messages --serial SERIAL [--max-seconds N] [--no-authorize-replies] [--no-authorize-resume] [--no-authorize-wechat] [--no-authorize-phone] [--no-authorize-delete-rejected] [--db PATH] [--profile PATH] [--max-conversations N] [--monitor | --quiet]
python -m cli workflow unread-reply --serial SERIAL --conversation KEY_OR_ITEM [--no-authorize-replies] [--max-seconds N] [--db PATH] [--profile PATH] [--monitor | --quiet]
python -m cli workflow chat-shortcut --serial SERIAL --action resume|confirm-resume|wechat|phone|cancel [--expect-conversation KEY] [--max-seconds N] [--monitor | --quiet]
python -m cli workflow cleanup --serial SERIAL --dry-run [--max-seconds N] [--monitor | --quiet]
python -m cli workflow cleanup --serial SERIAL --delete [--max-seconds N] [--monitor | --quiet]
```
通用工作流调用 `workflows.handlers`；`new-jobs` 从 `.env` 读配置并运行 BOSS 新职位批次，始终输出单行 JSON，不需要额外格式开关，也不输出招呼正文或密钥。新职位批次不要求 LLM 配置，不会因缺少 `LLM_*` 提前结束。`--help` 不读取 `.env`。

每次工作流分派（new-jobs、unread-messages、unread-reply、chat-shortcut、cleanup）由 `dispatch_logged` 按工作流预生成 `operation_id` 并注入参数，各命令据此生成结果 JSON，因此该次 journal 文件名与结果里的 `operation_id` 一致。开始向 stderr 提示两行中文（“监控：请另开一个 CLI 终端运行：”与下一行 `  python -m cli doctor monitor --latest --follow`，始终指向最近一次运行；由 `_monitor_hint` 生成，无旧 `monitor: ` 前缀）；分派结束后再按结果 JSON 的 `operation_id` 输出两行中文精确提示 `  python -m cli doctor monitor --operation <id> --follow`，详见 README.md 的“运行监控”小节。stdout 仍为业务单行 JSON，提示不进入 stdout。`--quiet`（与 `--monitor` 互斥，同时给出在参数解析阶段报错）关闭开始与结束提示。`--monitor` 在 stderr 实时逐行打印 `[ts] event node/branch stage status duration` 结构化简文本，只含事件枚举、节点/分支/阶段、状态与耗时，后台线程按 0.75s 轮询该工作流自己的 journal（`operation_id` 由预生成提供，故分派开始即可跟随）、不阻塞或拖慢工作流；运行结束做一次收尾读取，监控读失败只静默降级，绝不改变工作流结果或退出码。二者都不含正文、提示词原文、模型输出、姓名、路径或凭据。

`unread-messages` 与 `unread-reply` 先调用 `llm.preflight.check_llm_preflight(..., probe=True)` 校验配置、画像、提示词和隐私状态，全部通过后发送一次固定合成模型探针。探针默认至多 15 秒且不超过配置超时，请求正文不含画像事实、聊天正文、联系人或凭据；失败返回 `preflight_failed` 单行 JSON 与稳定错误码，不打开数据库、不创建设备、不消耗未读、不使用备用模型兜底。打开未读会话本身已消耗未读状态，缺省执行五类动作：先持久化完整采集、再基于该上下文决策并持久化待办，随后执行策略允许的批量文本回复（`--authorize-replies`）、发简历（`--authorize-resume`）、换微信（`--authorize-wechat`）、换电话（`--authorize-phone`）与拒绝后删除（`--authorize-delete-rejected`），均不逐条询问。每个开关都支持对应 `--no-*` 关闭；关闭后该动作只保留决策/审计，不产生设备副作用，仍可用 `--authorize-*` 显式开启。`--no-authorize-delete-rejected` 关闭后不删除；开启时允许在 `intent=rejected` 后调用一次 B4 `delete_conversation` 删除手机端会话；本地 `hr_conversations`/`hr_messages` 记录保留，每次尝试写一条 `rejected_delete` 审计决定，`unknown` 或可能已生效结果立即停止不重试，只有“确定无副作用”的失败允许一次有界恢复后再试一次。默认执行与全部 `--no-*` 关闭均未实机验证。命令装配后只调用 `workflows.boss.unread_graph.run_unread_graph` 并编码单行 JSON/退出码；业务顺序、前台读取、筛选、循环、采集、决策、三项动作、回复、恢复和收尾都在持久化状态图内。`--max-conversations N` 接受正整数并限制本次实际打开/采集会话数；省略保持原有不限量行为。未知导航、未读状态、身份或采集结果不会扩展目标范围；达到上限立即停止扫描并走既有筛选恢复路径。异常弹窗会在正式命令内自动取证并执行有界单步恢复，结果摘要包含 `runtime_recovery.ui_recovery` 和 `checkpoint`，原始证据只写本机忽略目录。输出不包含聊天正文、提示词、模型原始响应、控件标签或证据绝对路径。

当未读工作流动作结果为 `unknown` 时，系统幂等创建 Inbox 待办，原因码为 `unknown_send`、`unknown_action` 或 `unknown_delete`；待办保存动作类型和相对证据引用，`inbox list --needs-review` 与 `inbox show` 可查看。`inbox verify <item> --serial SERIAL` 仅只读核对，证据不足保持 pending；成功或人工 `dismiss --note` 关闭之前，同会话同动作不重放，拒绝删除节点会跳过已有 unknown 删除待办。此行为离线实现，未实机验证。

`unread-messages --db PATH` 仅覆盖本次进程内的 `Settings.db_path`，不读取额外配置文件；未指定时仍使用 `.env` 的 `DB_PATH`。指定路径必须是已存在且通过 `quick_check`、包含完整九表的 SQLite 库，校验失败以单行 JSON 返回且不创建设备。`new-jobs` 不支持 `--db`，传入时明确返回拒绝结果。

`unread-reply` 是正式未读图的显式目标模式：`--conversation` 必填（保存的 `conversation_key` 或 Inbox `item_id`）。同一预检与数据库检查后解析会话键，传给 `run_unread_graph(target_conversation=...)`；不调用 `apply_filter`/`scan_list`，从已保存 `ConversationRef` 直接打开，已读会话可处理且不补读历史。非拒绝按 resume→wechat→phone→reply 执行；拒绝跳过顶部动作并走 `rejected_delete`。各动作默认开启，分别可由 `--no-authorize-resume/wechat/phone/replies/delete-rejected` 关闭。输出 `status`（`sent|no_reply|not_found|blocked|unknown`）、reason、会话/消息键、`locate_scans=0`、阶段计时及四动作 `actions` 摘要。披露未知按未披露处理并追加画像披露。仅当非明确拒绝、语义决定原为 `human_review` 且原因码全部属于附件/联系方式（`attachment_action_requires_todo`、`contact_exchange_requires_todo`），并且本次 resume/wechat/phone 至少一项真实 `performed` 时，程序将决定改为 `interested`/`draft` 并使用固定句“简历已经发您了，方便的话我们可以进一步沟通。”；清空人工原因与事实键，仍应用披露追加及长度/数字校验。未执行动作不生成该句；薪资等混合或其他受保护原因仍保持人工审核。未实机验证。

`chat-shortcut` 是当前聊天顶部入口的独立单次工作流，不读数据库、不调用 LLM、不并入未读自动批次。`--action resume|wechat|phone` 只按顶部 `mTextView` 精确标签点击对应入口一次；`--action confirm-resume` 在当前附件简历确认框内点击一次；`--action cancel` 只按明确取消关闭当前预览，`--expect-conversation KEY` 用于关闭后核对原会话键。点击前后页面/XML/截图写入本机忽略目录，stdout 始终为单行 JSON，不输出聊天正文、控件标签、联系人或凭据。作用不明、仍在聊天页或读取失败保留一次点击事实，不自动重放。

`cleanup` 是消息清理入口，有 `--dry-run` 与 `--delete` 两种互斥模式，二者必须显式给出：都不给返回 `mode_required`，同时给返回 `dry_run_delete_conflict`，都在加载 `Settings`、创建设备或调用动作前完成校验。`--dry-run`：从 `.env` 读取 `MESSAGE_CLEANUP_DAYS`，导航空消息列表并按 B3 读取/滚动做跨屏去重和候选分类，输出单行脱敏计数；不删除、不写库、不保存证据、不切换筛选。`--delete`：打开既有业务库（`create=False`、`quick_check`+九表校验，否则 `database_unavailable`）、登记 `operation_records`、构建设备运行 `run_message_cleanup_delete`（已读筛选、直接以应用筛选后的视口为起点逐屏向下、删除后重读当前视口继续、先审计后删除、unknown 停止、恢复筛选、证据写忽略目录；不再上滑到顶，顶部只在起始页带显式标记时才算证明，否则 `scan_reason=top_not_verified`），结束后写终态；失败返回 `audit_failed`/`workflow_setup_failed`/`workflow_failed`。单条删除预计约 10–20 秒，600 秒预算通常可删除约 20–40 条。`--delete` 只属于 `cleanup`，其他工作流传入返回 `delete_unsupported`。`serial` 必须非空，`--max-seconds` 必须为正整数；`--db`、`--manual`、`--action`、其他工作流授权参数和 `--evidence-dir` 明确拒绝（`*_unsupported`）。`--dry-run` 用于其他工作流返回 `dry_run_unsupported`。结果为单行脱敏 JSON，不含联系人、公司、职位、预览、证据或本机绝对路径；`--delete` 只给相对 `evidence_ref`。真实删除未实机验收。清理批次（dry-run 与 `--delete`）已接入 `workflows.monitor`：事件写入 `data/logs/monitor/<operation_id>.jsonl`，含 `open_messages`/`filter_apply`/`scan.screen`/`candidate`（仅身份短哈希与是否超期）/`reserve`/`delete.start`/`delete.result`/`restore_filter`/`summary`；用户可用 `python -m cli doctor monitor --follow` 观察进程，并用 `doctor monitor --stop-request` 写入停止哨兵，批次在两条删除之间命中后返回 `status=stopped`、`reason=stop_requested`，已发生删除保留且不重试。事件写入失败不影响清理结果。

`--manual`表示用户已确认本次批次，只跳过冷却；省略时自动模式仍执行冷却，日限始终执行。固定文案不请求 LLM，也不校验 LLM 配置；画像 `new_job_greeting` 可覆盖默认句。`--evidence-dir` 可选，按 open_job 操作 ID 与点击次数保存点击前列表截图/XML、目标矩形与点击点、点击后详情截图/XML 和标注 HTML；目录建议放在忽略的 `data/acceptance` 下，传入后会增加本机诊断设备读取，默认不启用。

## 依赖

- `doctor` 模块（医生诊断）
- `database` 模块（数据库查询）
- `workflows.handlers` 模块（保留的通用工作流执行）
- `workflows.boss.new_jobs` 模块（BOSS 新职位批次）
- `workflows.boss.unread_messages` 模块（BOSS 未读 HR 多会话工作流）
- `workflows.boss.unread_reply` 模块（单会话回复入口编排）
- `workflows.boss.message_cleanup` 模块（BOSS 消息清理只读 dry-run 与正式删除批次）

当依赖模块不可用时，CLI 会优雅地返回错误信息。

## 测试

```bash
python -m unittest discover -s tests/test_cli -v
```

覆盖范围：
- 命令行参数解析（test_main.py）
- 医生命令功能（test_doctor.py）
- 查询命令功能（test_query.py）
- 工作流命令功能（test_workflow.py）
- 完整 CLI 集成（test_integration.py）

## 已知限制

- 新职位 CLI 有意只接受 JSON 格式；设备及输入法结果以状态码报告
- 表格格式输出有列宽限制（query 默认 100 字符，inbox 清单 200 字符），超长内容会被截断；完整 item 可从 JSON 读取
- 工作流执行结果格式取决于 workflows.handlers 模块返回的类型
