# workflows/boss 目录指南

未读简历动作已授权时，若点击后出现附件简历确认框，审核同次会话和弹窗帧后自动确认一次，随后审核简历入口的请求中或对勾。

## 目录职责

实现 BOSS 专属且由调用方直接驱动的工作流，包括新职位批次与独立 HR 语义建议适配；不承载通用 YAML 引擎。

## 文件索引

筛选面板缺少未读选项时，重新确认全部列表、会话行未读角标并做截图审核，再扫描未读 HR。

- `unread_capture.py` 保存当前可读视口中双方消息、附件请求和平台提示，将读取范围和可用证据入库。截图审核通过后，语义模型结合我方已答内容判断是否还需回复。相同入站后若出现新上下文，重新采集并判断。从列表恢复待办时，先查当前视口，再向上和向下查找原会话；受剩余时间及重复视口约束，命中后用最新列表复核再点击。若工作流曾从无筛选切换到未读，恢复待办前先还原并审核截图，以便找到已消耗未读角标的原会话；原有用户筛选保持。
- `unread_messages.py` 是未读正式入口的薄包装：`run_unread_message_batch(...)` 只做参数校验后进入 `unread_graph.run_unread_graph(...)`，旧业务循环已删除；仍导出列表读取、决策视图、发送预留等可复用 helper 供图节点使用。支持正整数 `max_conversations` 单次上限；所有路径都要求 Profile 与语义适配器，不设跳过模型判断的仅采集分支。
- `unread_recovery.py`：编排恢复取证、确定性弹窗确认、受限 `ui_recovery` 模型计划、程序候选/意图/页面/语义绑定和单步执行。模型只接收弹窗内有界候选和截图，只能选择程序绑定为关闭/知悉语义的候选或 stop；删除、提交、通用“确定”等未绑定语义零点击暂停。原始 XML/截图/前台/候选写入忽略目录，摘要不含标签或正文。
- `chat_shortcut.py`：当前聊天顶部入口的单次点击或显式取消预览；保存点击前后页面/XML/截图到忽略目录，输出不含标签/联系人/正文的单行摘要，未知结果不重放，未并入未读自动批次。
- `checkpoint.py`：把未读阶段、目标、observation/capture/pending 键、恢复尝试/已执行动作/inflight、页面/前台、原始筛选/当前筛选/筛选用途、副作用状态和证据引用写入 `workflow_decisions` 的 `unread_checkpoint`；跨进程只读取最新开放断点，暂停保留，正常结束关闭，旧库无需迁移。
- `graph_runtime.py`：装配同步 LangGraph 运行时；按业务库派生独立 SQLite 检查点文件（`<业务库>.lg-checkpoints.sqlite3`），提供 `checkpoint_session` 与 `graph_config`，不持有设备、模型或业务顺序。
- `unread_graph.py`：未读 HR 正式业务图。`run_unread_graph(connection, *, ctx, actions, settings, profile, business_db_path, authorize_replies=False, authorize_resume=False, authorize_wechat=False, authorize_phone=False, keyboard_package, transport=None, prompt_dir=None, decision_adapter=None, holding_adapter=None, max_conversations=None, recovery_dir=None, recovery_budget=2, max_seconds=600, recursion_limit=None)` 用同步 `StateGraph` + `SqliteSaver` 把业务准入、首次前台读取、切换后重读、识页、导航消息页、原筛选记录与截图审核、列表循环挑选、打开并采集上下文档、上下文视觉只读审核、HR 意图只读推理、汇合校验、串行持久化、发简历/换微信/换电话（入口与确认分步）、最终文本回复（输入与发送分步）、单步异常恢复、返回列表、筛选恢复和收尾串成一张图；未显式给 `recursion_limit` 时随 `max_seconds` 派生，避免早于时间预算终止。旧入口的直接控制循环已删除，`run_unread_message_batch` 只委托本模块。阶段 A 新增 `review_context_frame`（只读审核已保存采集帧，返回 `capture_review_result`，不写审核记录）、`infer_hr_intent`（只用内存 capture 或已存快照做 HR 判断，返回 `hr_decision_result`，不写库、不更新计数）、`merge_conversation_results`（校验两结果，任一失败只暂停）、`persist_conversation_results`（依次 `save_visual_review`→`commit_hr_capture`→`save_hr_decision`/`save_hr_followup`→计数→断点）。阶段 B 改为 `open_capture` 在同一 superstep 并行扇出到 `review_context_frame` 与 `infer_hr_intent`，用列表汇合边 `add_edge(["review_context_frame", "infer_hr_intent"], "merge_conversation_results")` 等待两分支后再汇合；两分支只返回各自私有键（`capture_review_result`/`hr_decision_result`），不写顶层 `stage`/`status`/`pause_reason`/`counts`/`target_message_key`，分支内异常收敛为 `status=error|invalid|pause` 私有结果。业务库连接为默认 `check_same_thread=True`，两个分支可能运行在工作线程，故 `hr_reply_state`/`previous_hr_decision` 只在 `open_capture` 串行预取、`infer_hr_intent` 只用预取值与内存 capture，不读数据库；本进程结果存储与审核暂存用 `_UnreadRuntime.scratch_lock` 保护。句柄缺失（进程重启、旧检查点）时 `infer_hr_intent` 返回 `status=recompute`，汇合路由到 `infer_hr_intent_serial` 在主线程按 `capture_key` 回读快照补算，不重放任何设备动作。含聊天正文的采集结果、回复草稿和等待话术只存 `_UnreadRuntime` 本进程结果存储（不可逆随机句柄），图状态与检查点只含枚举、原因码、相对证据引用与短句柄；`capture_review_result`/`hr_decision_result` 为可选新增字段，旧检查点仍按 `stage`/`pending_decision_id`/`resume_state`/`wechat_state`/`phone_state` 续跑，已持久化决定不重写。`decide`/`resume_pending` 的旧路径保留用于 pending 续接与回复重采集后的续判。`VisualEvidenceStore` 序号只在串行节点（`open_capture` 采集、`persist_conversation_results` 写审核记录）分配，纯审核/意图函数不调用 `save`/`next_sequence`。
- `unread_visual.py`：把同一采集的截图、XML 与前台事实送入 `llm.visual_review`，按真实动作阶段构建受限请求并收敛为 execute/skip/hold；`VisualEvidenceStore` 按 operation+递增序号保存帧，重启从既有最大序号续接，并可按引用回读此前截图/前台事实用于发送中断恢复。只负责取证、拼帧、审核调用与证据引用，不点击手机、不写业务库、不授权发送。顶部入口、确认框和返回后状态分别审核。

- `new_jobs.py`：执行通知导航、职位发现与保存、固定招呼取得、沟通/发送核验、额度/冷却和批次收尾。
- `hr_decision.py`：使用 `llm/` 的 Pydantic v2 合同和外置提示词分析 `ConversationView` 与画像事实；客户端将输出模型的 JSON Schema 放入系统消息，适配层绑定入站处理指针并校验枚举、消息原文证据、事实投影和业务边界。文本证据必须含处理指针入站锚点；重复的入站正文统一转为身份歧义、引用全部重复锚点并建立待办；纯媒体无文本证据时统一为 uncertain/none。运行模式为 `draft`、`none`、`human_review`、`intent_and_todo_only`，评估注记不是运行模式；缺失候选人个人事实产生资料待办且不生成个人事实草稿，岗位信息问题不因空画像伪报缺失或待办，多意图中的受保护子意图须保留对应人工原因码，所需个人事实逐项核对后仅汇总实际缺失键。仅当面试之外另有到岗或独立档期问题时才额外分类 availability。独立等待话术会拒绝无标签邮箱及常见中国手机号形式，模型结果和固定回退共用披露、联系方式、长度与承诺校验，身份披露末尾标点保留且不重复添加句号；不执行设备操作、数据库写入或发送。
- `__init__.py`：按需导出工作流入口、operation ID 生成器、结果类型与 HR 语义适配接口，避免新职位批次导入未读语义依赖。
- `AGENTS.md`：本目录索引和职责约束。
- `CLAUDE.md`：仅通过 `@AGENTS.md` 转引本指南。

## 接口与约束

未读正式图合同：`run_unread_graph` 使用同步 `StateGraph` + `SqliteSaver`，把业务库中未结根 `operation_id` 作为 `thread_id` 复用以避免重启换线程；不同业务库各自对应独立检查点文件。根 operation 的 `workflow_id` 为 `unread_hr`，沿用既有 HR 九表记录。重启或中断恢复统一从入口重跑：先读前台，再按数据库中的 pending 发现与未决动作回到原业务断点；业务动作按稳定键去重。`records.ensure_root_operation` 以 `BEGIN IMMEDIATE` 原子复用/创建根 operation；`records.latest_root_graph_action` 在恢复时先按业务库根 operation 读取原预留，即使 snapshot 缺失/滞后也不按新计划另建目标。业务键为 `workflow + subject_type/subject_key + action_type`：同一会话的简历、微信、电话各自独立，同动作跨批按原记录跳过，不会被另一动作冒名核销。`records.reserve_graph_action` 在同一个 `BEGIN IMMEDIATE` 写事务内按业务键原子预留并在提交前取得本机 OS 执行锁，使可观察预留与独占权绑定；`records.acquire_graph_action_hold` 的锁不设 TTL，进程死亡时由操作系统释放；其他活跃进程持有期间只暂停、不得抢写 `not_performed`/`unknown`。`unresolved_root_graph_action` 先绑定根 operation 的未决动作，存在开放动作时不开始新步骤；`latest_root_graph_action(action_type=...)` 按实际步骤接手已终态记录，`has_unresolved_graph_action` 阻止仍有未决动作时收尾。`records.record_graph_action_result` 幂等写入结果，并允许 `unknown` 在每次运行的单次只读观察预算内凭新证据升级为 `performed`/`not_performed`；不设永久累计上限阻断后续新证据，`unknown`/`not_performed` 不得报告必做业务已完成，执行本身永不重放。`records.graph_action_counts` 只统计本次根 operation，不跨历史批次累计。`unread_graph` 的顶部动作节点先只读识页并调用视觉审核，入口可操作才预留并点击；入口已显示对勾/请求中直接记录完成、不点击。`inflight` 标记在真正点击前写入，重启读到 inflight/unknown 时只做只读视觉核对，新证据可升级为 `performed`，否则暂停且不重放。真实确认框只允许 `PageKind.DIALOG` 且弹窗内唯一确定语义；聊天内嵌卡子树在 `navigation.dialog_roots` 中排除。任何设备动作前重读前台、页面与身份，错目标只暂停；暂停终态不结束根 operation，完成/部分/失败终态才收尾，仍有未决动作时不得结束。检查点只保存稳定键与状态，不存聊天正文、图片字节、设备句柄或凭据。

2026-12-07 B2 会话联系人缺口修正后，`start_conversation` 在沟通点击后仍可能以 `identity_unavailable`/`identity_mismatch` 报告未知；工作流继续按既有规则把 conversation_start 决定记为 unknown、暂停且不重放，不改写或清除历史 unknown 决定。B2 已用已核验详情招聘者补齐列表缺失的联系人，避免返回无联系人成功对象。

2026-12-07 新职位卡在点击前消失时，批次重读新职位列表并重新选取候选。`job_not_visible` 且 `effect_may_have_occurred=false` 的职位 ID 仅在本批次跳过，避免反复选择同一张消失的卡并继续后续未沟通职位；可能已点击的错误、身份冲突、导航未知和其他动作错误仍立即暂停。批次入口新增可选 `evidence_dir`，仅透传给 B1 `open_job` 保存同次点击本机取证，不改变批次判定或停止合同。

按用户追加决定，已完成和needs_reconciliation（沟通/发送pending、unknown或performed未完成）的职位均在列表阶段跳过，不open_job、不沟通、不发送，继续后续not_contacted职位；不再因职位级待核对整批暂停。全局无终态operation、非沟通发送类型未解决决定、设备错误、来源丢失仍保留原暂停行为。结果skipped_completed/skipped_reconciliation按本次运行唯一job_id各计一次，duplicates_skipped为两者总和；本轮成功后再次遇到该职位也计completed跳过一次。待核对原记录保持原状，不视为核对或完成；实机跳过后续职位尚未验证。

- 入口为 `run_new_job_batch(ctx, actions, *, compose_greeting, keyboard_package, batch_size, daily_job_limit, cooldown_minutes, manual_authorized=False)`。人工已确认时仅跳过批次冷却；默认/自动模式仍遵守配置冷却，所有模式均保留自然日日限和unknown立即停止。
- 依赖 `actions.boss` 公共接口、`workflows.records` 及现有 SQLite 九表；不能自行调用 ADB 或新增批次表。
- 同 HR 无会话 ID 时可用联系人+公司唯一匹配复用跨职位聊天；多个已知会话不能消歧时将沟通决定记为 unknown 并保留现场。
- 外部动作前先保存决定意图；结果未知时暂停并保留现场，重跑检查必须阻止自动重试。
- 正式入口由调用方提供用户指定固定招呼，不调用LLM；保留配置校验，此工作流不逐职位评价适配度。
- `contacts_started` 只统计真实新沟通（`new_contact` / `new_job_contact`）；打开已有聊天不计入，`greetings_sent` 单独按核验新增我方消息计数。
- 发送和输入法恢复分别报告；批次/日额度达到后，成功发送且没有未知结果时仍先返回并核验新职位列表。
- 工作流离线检查放在忽略的本机临时目录；不得新增项目工作流测试文件。离线检查不代表实机通过。
- HR 语义适配只向模型投影 `answerable` 且非指针型事实；聊天内容是不可信业务数据。提示词、版本和哈希由程序绑定，事实投影、当前入站证据锚点、首轮身份披露和模型输出分开校验。候选人拒绝必须保留入站处理锚点及可见的拒绝出站锚点；重复入站正文产生身份歧义待办。个人事实缺失时保留 7.2 意图并产生资料待办，岗位信息问题不冒充画像缺失，且不得编造消息中没有的岗位信息。可疑资料请求、薪资/面试/档期、附件/联系方式、未知披露或不完整上下文均不产生事实回复草稿；多意图中每个可确认的受保护子意图都要保留对应 reason code。HR 拒绝仅在画像 `keeps_contact=true` 时保留回复草稿。未知字段、重复 JSON 键、非法枚举、伪造证据、未投影事实键、缺失事实草稿及超限内容均以稳定错误码返回，不暴露解析异常、消息、画像或模型原文。
- 新调用传入 `Profile`；签名 `decide_hr_intent(view, confirmed_facts, settings, *, disclosure_status="unknown", transport=None, target_message_key=None, prompt_dir=None, profile_path=None)` 保留旧 `Mapping[str, str]` 参数兼容层。传 `profile_path` 时先共用 `llm.check_llm_preflight`；确认后的 `not_disclosed` 草稿由程序按“先答、后披露”追加画像声明，披露未知时转为无草稿人工处理。`HumanTaskDraft` 仅返回上层，不写数据库。
- `generate_holding_message(profile, message_key, human_reason_codes, settings, ...)` 使用独立严格 `{text}` 合同，最多 120 字，校验身份披露和敏感/承诺边界；传输、结构或边界失败使用固定安全模板回退。`dedupe_key` 稳定绑定同一入站消息；本函数不发送、不保证上层发送幂等。
- 等待话术同时检查无标签邮箱、可选 `+86`/`0086` 前缀及常见分隔符的中国手机号，以及标准 10/11 位北美号码；固定回退必须再次满足相同完整校验，否则返回稳定 `holding_identity_invalid`，披露结尾标点保留且避免重复句号。
- 未读 CLI 共享预检成功后才打开 SQLite 或创建设备，所有运行都加载模型与 Profile。`authorize_replies=False` 只阻止发送，不阻止扫描与持久化。正式响应模式为 `draft`、`none`、`human_review`、`intent_and_todo_only`；`decision_pending` 不允许发送。HR 决定与人工待办先落库，再执行可授权回复；待办不阻断扫描。
- 未读 CLI 的 `--max-conversations N` 必须为正整数，计入恢复/新采集会话；缺省不限制。每次会话先持久化完整采集，再以同一采集上下文执行模型判断与既有授权、新鲜度、unknown 合同；到达范围上限时不再读取下一候选，直接结束扫描并恢复筛选；unknown导航、未读/身份/采集状态不提升为可处理对象。
- 异常恢复默认预算为 2 个已执行动作，并按目标跨进程累计；恢复尝试次数单独记录。每次恢复先重新采样页面/XML/截图/前台，已知提醒页若弹窗内只有唯一“知道了/我知道了”则确定性处理，其余才向 `ui_recovery` 模型提交弹窗内有界候选；计划必须归类为 `blocking_dialog`，且只能选择程序绑定为关闭/知悉语义的 `dialog_dismiss` 候选，模型也可在无安全候选时返回 `candidate_id=null` 与 `stop`。删除、提交、通用“确定”等未绑定语义即使唯一也拒绝；点击前动作层再用最新 XML 复核候选 ID、expected label、弹窗范围和唯一关闭/知悉目标。每次点击前写入 inflight，点击后重新采集截图/XML/前台并从新证据复核；仍异常则预算内重新取证，超出预算、候选多个、计划不存在/未绑定/停止、语义变化、动作 unknown 或恢复后身份无法证明时暂停并保留 checkpoint，不采集、不决策、不发送。`open_messages` 对 DIALOG 的 `unsupported_page` 进入同一恢复；有 pending 的重启先看当前页，已在目标聊天则直接续接，不重开消息列表。
- checkpoint 分开保存原始筛选、当前筛选和是否已应用筛选；重启沿用原始筛选基准，已应用时只在页面对应状态可确认后继续。正常结束或 checkpoint 写失败分别报告，写失败不得仍返回 completed/partial。恢复动作、决定和消息键均按稳定键跨进程去重，已耗预算的重启只取证查看新页而不重复点击。
- 回复前重读同一会话，比对已审核的双方上下文。发生变化时重新采集和判断；已预留或结果未知的发送仍按原动作记录核对。
- `records.reserve_hr_reply` 按入站 `message_key` 阻止同一消息重复预留；相同正文但不同入站键可独立处理。只有 B2 返回唯一 `performed` 新增 outbound 后，`record_hr_reply_result` 才写正式 outbound；记录失败保留 pending 预留。unknown/inflight 不自动重试。
- `transport(url, headers, body, timeout_s)` 保留供合成离线模拟的注入接口；默认请求使用标准库 urllib 到 `LLM_BASE_URL/chat/completions`，不自行读取 `.env`。缺 `message_id` 时以 `order:<order>` 兼容旧视口，但持久化工作流应传稳定消息键。结构和引用校验不能证明自然语言绝无幻觉；未读 CLI、待办持久化与设备编排已完成离线集成，本阶段未调用真实模型、操作真实设备或执行实机验收。
- 本次临时离线回归放在项目外临时目录，覆盖 14 例合成黄金集表达性、v2 请求/响应、画像投影/预检、证据与事实边界、披露、待办和等待回退；运行结果随本次交付报告，不把临时脚本加入仓库。没有真实网络、设备、数据库写入、消息发送或真实画像读取。

## 同步维护

2026-12-07 阶段 1 图运行时持久化缺陷修正：`reserve_graph_action` 现在在同一数据库写事务内取得本机 OS 执行锁后再提交，消除"预留已提交但 `_execute` 尚未上锁"的竞争窗口；竞争实例只能 resume 到 `reservation_active`，不能先写 `not_performed`。业务键加入 `action_type`，同会话的微信、电话、文本回复各自独立，同动作跨批按原记录跳过；`unresolved_root_graph_action` 先绑定根 operation 的开放动作，未决时不开始新步骤，`latest_root_graph_action` 按步骤接手已终态记录，`has_unresolved_graph_action` 阻止有未决动作时收尾。工作树外复验新增正常图实例可控交错（原执行者暂停后子图同批运行，子图 `reservation_active`、原执行者 performed 且出站 1）、微信/电话同键独立、同动作跨批跳过、同会话不同入站文本键独立，三断点/旧 A/B/持有者/竞速/计数/219 项 unittest 均通过；未实机验证。

2026-12-07 阶段 1 图运行时二次复验修正：新增两次识页一致性（第二次计划缺失、同键异步骤、登录页、空身份均零执行暂停）、业务库原预留观察上下文（新 UI 计划或空快照不得冒充原对象，异动作键/步骤证据不核销原预留）和本机 OS 执行锁（取代 PID/300s TTL，长时执行不因时间失权，进程死亡自动释放）。恢复仍先按业务库未结根 operation 的最新 `graph_action` 绑定原目标/步骤/预留，动作前重读前台、页面与身份，错目标只暂停；`unknown` 每次运行在单次只读预算内可凭新证据升级为 `performed`/`not_performed`，不设永久累计上限阻断后续新证据，执行次数不增加；`not_performed`/`unknown` 不再报告必做业务完成；批次计数只统计根 operation。工作树外合成复验覆盖上述四类计划一致性、异键/异步骤观察、同包换会话、异包、snapshot.next 直接恢复、三断点、unknown 累积后新证据、越过旧 TTL 的活跃持有者及双执行方争同键，`python -m unittest discover -s tests -v` 219 项通过；未实机、真实模型或真实库验证。

2026-12-07 阶段 1 图运行时已离线落地：新增 `graph_runtime.py` 与 `unread_graph.py`，`records` 增加根 operation 原子复用和 `graph_action` 预留/幂等结果接口。本机 Python 3.13.5 验证 `StateGraph` 同步编译执行、`SqliteSaver` 持久化与同线程恢复；工作树外临时检查覆盖 BOSS 直接识页、其他应用切换后重读、切换失败暂停、恢复时前台改变、三种业务/点击/检查点断点、两库隔离、双执行方争同键和 CLI 合同。未改动两条生产控制流，未操作实机、真实模型、真实库、`.env` 或画像；正式业务节点仍按阶段 3/4 接续。

2026-12-06 P2 独立快照：`capture_unread` 先保存 `unread_discovery` observation，再打开聊天；`save_hr_capture` 以 `decision_type=hr_capture`、`subject_type=capture` 独立保存每次按时间排序的双方快照。采集不再要求先匹配 conversation，也不再在首个我方出站处停止；设备失败/预算耗尽会落已读范围，恢复同一 observation 复用同一 `capture_key`。`unread_messages` 从快照尾部和最后出站判断是否已答，并用最新 HR 入站的消息键作为目标；快照键不等于消息键或发送授权。离线覆盖同文不同锚点、无稳定跨次身份、跨出站、部分读取和恢复幂等；未实机验证，且 `history_start_visible` 由设备 XML 标记决定，尚未校准。

2026-12-06 工作流入口先读取当前消息列表 `filter_active`。未筛选时先运行 `set_conversation_filter("unread")` 并要求结果页 `filter_active=True`、`filter_mode="unread"`；已有筛选保持不变并将范围标记为 partial，筛选状态不明则暂停。扫描和聊天返回列表均保留 `filter_source`，退出扫描后原来未筛选的列表只点击一次 `tv_filter=取消筛选` 并核验恢复；失败保留现场，不报告完整完成。动作 unittest 由根目录 `python -m unittest discover -s tests -v` 覆盖；人工素材脱敏回放可在本机运行 `python -m data.tmp_checks.manual_unread_replay`，该脚本位于忽略目录，不提交。实机筛选、滚动/返回截图配对和恢复仍待验证。

2026-12-05 20:10使用manual_authorized=True、正式库及5/10/30配置已运行真实批次；入口通知单次点击后timeout，导航unknown，保留messages现场，无职位打开/沟通/发送，库仍1/1/1/1。人工/默认冷却和日限3方法、既有去重2方法及183既有方法通过；本次未实测后续职位循环，详见实施计划。

18:12首职位复验：B2必要时回顶部并完整匹配身份成功，新沟通1；发送调用在输入前draft_present停止，LLM成功但发送0。未将平台自动招呼记本轮文本，未登记完成；正式库1职位、2次operation发现、1会话、19条开始时可见消息观察，禁止自动重跑已performed但未完成的沟通决定。详情与证据见实施计划。

18:03获准恢复后单职位真实尝试：通知入口成功、visible/opened/saved=4/1/1，真实LLM成功；沟通前详情滚动视口身份复核失败identity_mismatch，发送blocked且未派发，正式库jobs/discoveries/conversations/messages=1/1/0/0，停在详情保留现场。见实施计划本次记录，未记完成，发送及整体工作流未通过。

2026-12-05 配置随后补齐，真实单职位尝试在通知入口以source_mismatch暂停并保留现场；发送blocked且未派发，LLM/沟通/发送均0，正式settings.db_path首次建库且jobs/discoveries/conversations/messages均0。最终特殊职位列表，程序来源未核验，证据与导航unknown和发送未执行的区别见实施计划；本次未重试入口。

2026-12-05 用户授权仅1职位真实招呼验证；本次止于配置预检，`blocked / llm_config_missing`。worker及Git主工作区均无 `.env`，默认库均不存在；未操作设备、沟通、发送或调用真实LLM，未创建正式库。详情及可复跑证据见实施计划“单职位真实发送授权后的配置预检”节，整体工作流尚未实机通过。

2026-12-07 聊天顶部入口独立工作流（离线实现，未并入未读批次）：`run_chat_shortcut(actions, *, action, operation_id, evidence_root, timeout_s, expected_conversation=None)` 只在当前 `ChatRoomActivity` 聊天页按最新 XML 的顶部 `mTextView` 精确标签点击 `resume|wechat|phone` 一次，或按明确取消关闭当前预览；点击前后页面/XML/截图写入 `data/` 忽略目录，CLI 只输出页面类型、点击次数、身份状态、不可逆会话键和证据相对引用。消息流内嵌卡片中的同名标签被排除；作用不明、点击后仍在聊天页或读取失败都保留一次点击事实不重放；取消只接受明确取消候选，不点确认/交换/发送，关闭后按可选会话键或前后明确字段核对原会话。实机已观察脱敏流程：发简历第一次点击后仍在聊天页；用户再次明确指示单击后顶部简历图标出现勾选、内嵌附件请求的同意/拒绝按钮变灰，没有二次确认，仍未验证对方收件；换电话出现交换电话确认框并经用户单独确认一次后同一会话顶部显示请求中；换微信独立确认框后经用户再次单独确认，返回同一聊天页且电话/微信两个顶部入口显示请求中，等待对方，不等同于交换完成。顶部三图标按原始 1080x2400 截图裁剪验收为电话灰色时钟+请求中、微信灰色时钟+请求中、发简历青绿色圆底白色对勾；XML 仅补证，通用 `mStatusView` 存在不能判定三项均打勾。上述人工确认是一次操作，不构成未来默认授权；正式 CLI 三入口串行复验仍待执行。

## 阶段 3 迁移状态（2026-12-07）

未读 HR 已从旧 `run_unread_message_batch` 控制循环迁移为一张持久化 `StateGraph`：CLI 只做静态预检、装配、单行 JSON/退出码和释放资源。图内先保存双方上下文和入站指针，再让 LLM 基于该上下文判断并写库；明确拒绝跳过三个顶部动作，非拒绝按发简历→换微信→换电话执行，最后重读最新入站，出现新入站先保存再重新判断。顶部动作按目标会话+动作类型在通用 `graph_action` 去重，入口/确认与输入/发送各自预留；文本回复按入站键在 `hr_reply` 去重。点击前写 `inflight`，重启只观察不重放；未决发送凭重启后的当前截图和已存帧核对。正式 CLI 新增 `--authorize-resume/--authorize-wechat/--authorize-phone`，与 `--authorize-replies` 分开；缺省不执行对应动作，既有只读/仅文本行为保留。

七个未读审核点均已接入：`unread_filter/apply_check+entry`、`unread_chat_open/open_check`、`unread_capture/capture_check`、`unread_resume/existing_check+after_click`、`unread_wechat` 与 `unread_phone` 的 `entry_check+confirm_check+after_return`、`unread_reply/input_check+send_check`。`actions.boss.messages.send_text` 新增 `before_send` 钩子，在全文输入核验后、发送点击前调用；审核 hold 时抛 `input_review_rejected` 并零点发送。每次审核以 `visual_review` 记录写入 `workflow_decisions`，包含审核点、阶段、路由、观察页、身份和实际帧引用；帧证据按 operation+递增序号保存，重启从既有最大序号续接，不覆盖前次截图/XML。

内嵌卡与真实弹窗区分来自 `actions/boss/navigation.dialog_roots`（排除消息流卡片子树）；顶部入口/确认使用 `actions/boss/shortcuts.py`，只按精确标签和同边界可点击祖先点击一次，确认只接受弹窗内唯一确定语义。视觉审核实际复用 `llm/visual_review.py` 的前后帧合同。

工作树外合成验收使用正式 CLI 入口、假设备 facade、真实 `send_text`（假设备边界）、假视觉/决策 transport 和临时 SQLite，覆盖 BOSS/非 BOSS 起点、切换失败零业务点击、拒绝、已有对勾/请求中、无授权与各授权组合、pending 恢复、限额、同批次两位 HR 各自动作与九表记录、七个审核点的具体阶段次序、错误身份、未知不重放、新入站重判、真实弹窗与内嵌卡，以及五个进程真实中断点（预留未点、入口已点未确认、确认已点未记、输入后未发送、发送已点未记结果）的恢复与证据取回；脚本位于工作树外，未提交。`python -m unittest discover -s tests -v` 为 271 项通过。未连接真实手机、真实模型、正式业务库、画像或 `.env`；真实单会话验收仍由协调端后续通过正式 CLI 执行，本状态不表示实机通过。

2026-12-07 阶段 3 合同修正（先核验再写入、unknown 发送只读收敛）：`unread_capture` 拆出 `begin_*`/`collect_capture`，`_collect` 在写正式消息和完整快照之前调用 `confirm` 回调；图节点先审核 `unread_chat_open/open_check`，采集完成后再用本次实际采集页面的新帧审核 `unread_capture/capture_check`，通过后才 `commit_hr_capture`。打开或上下文审核失败、错目标或方向无法核验时只保留 discovery、pending、视觉审核、部分快照和诊断，不写 `hr_messages`、不写 complete 快照、不做意图判断或发送；首次进入、旧 pending 恢复和新入站重采集共用该顺序，新入站先落确证的新上下文再重新语义判断。未决发送恢复改为只使用发送预留记录在同一行绑定的发送前帧引用（`mark_graph_action_inflight` 支持在点击前写入 `frame_ref`），不再取任意 `latest_reference`；恢复必须核对当前身份、目标入站仍在可见上下文、同文出站计数只比原快照多一，并用原发送前帧与恢复后新帧审核。证据齐全且证明新增出站时，`graph_action` 与 `hr_reply` 在同一观察中一致收敛，出站消息只入库一次；证据不足、错会话或原出站仍未知时保持可重试暂停，不输入也不点击发送。工作树外 `verify.py` 扩为 150 个检查，新增 identity/capture 审核顺序、两机构建 zero 消息/zero complete、unknown 两表收敛、两次连续恢复、旧同文出站负例和已记结果未推进中断；协调端 `coordinator_order_recovery.py` 未修改，实测 identity 分支零新增 `hr_messages` 且零 complete，send 分支首次恢复实际调用 `send_check` 审核、零发送且正确收敛，之后幂等。`python -m unittest discover -s tests -v` 271 项通过；未连接实机、真实模型、正式业务库、画像或 `.env`。

2026-12-08 性能并行优化阶段 A（只读审核/决定与串行持久化拆分，未实机）：`unread_capture` 新增 `prepare_capture(opened)` 与 `commit_capture(...)`；`prepare_capture` 只构造含聊天正文的 `capture`/`entries` 并先落部分快照，`_collect(..., commit=False)` 复用同一构造且不提交正式消息与完整快照。`unread_graph` 的 `open_capture` 改为只做设备动作、采集上下文帧、`prepare_capture` 与保存本进程句柄，不提交；新增 `review_context_frame`（按 `capture_frame_ref` 回读已保存帧，调 `review_stage` 得 `capture_review_result`，不写 `save_visual_review`）、`infer_hr_intent`（只用内存 `capture` 或已存快照做 HR 判断，得 `hr_decision_result`，不写库、不更新计数）、`merge_conversation_results`（校验两结果，任一失败只暂停）、`persist_conversation_results`（校验后依次 `save_visual_review`、`commit_hr_capture`、`save_hr_decision`/`save_hr_followup`、计数、断点）。含聊天正文的 `capture`、模型参数、回复草稿和等待话术只存 `_UnreadRuntime.scratch`（`secrets.token_hex` 不可逆句柄），图状态只返回 `status`/`route`/`reason`/`response_mode`/`target_message_key`/短句柄；`save_visual_review` 的脱敏结果按证据引用暂存 `_UnreadRuntime.reviews` 由串行节点落库。`_review` 拆分出只读 `_review_readonly` 与写库 `_save_review`，其余审核点行为不变。工作树外 `data/tmp_checks/verify_phase_a.py` 用假 actions/transport + 临时 SQLite 跑 37 项检查：`open_capture` 后仅部分快照、`hr_decision`/`hr_messages` 为 0；`review_context_frame`/`infer_hr_intent` 独立调用且不写库、不增计数；汇合后 `persist_conversation_results` 才写正式消息、complete 快照、决定与审核记录；图 `values()`、持久化返回与断点摘要均不含聊天正文/草稿/PNG 基址；旧检查点路由与新节点注册/串行边成立；`python -m unittest discover -s tests -v` 260 项通过。本轮未连接实机、真实模型、正式业务库、画像或 `.env`，图仍按普通边串行，不宣称并行收益或实机通过。

2026-12-08 性能并行优化阶段 B（两分支同一 superstep 并行、汇合后串行持久化，未实机）：确认 langgraph 0.2.76 同步 runner 对单任务走主线程、多任务走线程池，故并行分支可能在工作线程。`unread_graph` 的 `_route_after_capture` 改为返回 `["review_context_frame", "infer_hr_intent"]`，`build_unread_graph` 用列表汇合边 `add_edge(["review_context_frame", "infer_hr_intent"], "merge_conversation_results")` 等待两分支，移除旧的两条串行边；新增 `infer_hr_intent_serial` 与 `_route_after_serial_intent`，`merge_conversation_results` 在 `status=recompute` 时返回 `stage=merge_recompute`，`_route_after_merge` 据此转串行补算再回汇合。业务库连接默认 `check_same_thread=True`，分支禁止访问：新增 `_decision_prefetch` 在 `open_capture` 串行取 `hr_reply_state`/`previous_hr_decision` 存入 `prepared["decision_prefetch"]`，`infer_hr_intent` 只用预取值与内存 `capture`，句柄缺失返回 `status=recompute` 而不在工作线程回读数据库。`_UnreadRuntime` 增加 `scratch_lock` 保护 `scratch`/`reviews`，并新增 `put_review`/`pop_review`；`review_context_frame` 的模型审核与 payload 构造异常收敛为私有暂停结果。工作树外 `data/tmp_checks/verify_phase_b.py`（假 actions/transport + 临时 SQLite + 正式 `build_unread_graph`）27 项：两分支真实时间重叠（合成延迟 0.3s，overlap≈0.31s）、均在非主线程、各只返回私有键、分支窗口内零 `save_visual_review`/`save_hr_decision`/`commit_hr_capture` 与零设备动作、汇合后单次提交且晚于两分支结束、最终态不含聊天正文/草稿/PNG 基址；视觉分支读帧失败时汇合暂停且零新增决定/消息/写入/设备动作。`verify_phase_b_recovery.py` 18 项：句柄缺失→`recompute`→串行按 complete 快照补算 `ok` 且零设备动作、零新增消息；`hr_reply_state=performed` 经串行预取短路为 `already_answered` 且零模型调用；旧检查点路由、`capture` 扇出与 `merge` 补算路由成立。`verify_phase_b_edges.py` 校验正式图具备扇出/汇合/补算边且无旧串行边。`python -m unittest discover -s tests -v` 260 项通过，`git diff --check` 无错误。本轮未连接实机、真实模型、正式业务库、画像或 `.env`；并行收益与实机通过均未宣称。
