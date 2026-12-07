# workflows 目录索引

本目录保留通用决定管线，并提供 BOSS 新职位批次、未读 HR 多会话工作流、SQLite 记录、固定招呼适配及 HR LLM 语义协议。

- `decision.py`：工作流决定与结果数据类型、同步/异步执行管线，以及审计数据库 Protocol。
- `handlers.py`：CLI 与 Orca worker 可调用的未读 HR、新职位工作流入口。
- `context.py`：批次共享 SQLite 连接、唯一 operation ID 和单调时钟预算。
- `records.py`：使用现有 SQLite 九表读写职位、别名、发现、会话、消息、决定和操作终态；未读 observation 与每次独立聊天快照均以 `workflow_decisions` 的 `capture` 主体保存，快照按 observation 派生键幂等追加/更新，不覆盖其他采集。
- `llm.py`：保留现有配置校验和兼容入口，返回用户指定固定智能体招呼，不发起LLM请求。
- `boss/hr_decision.py`：BOSS HR v2 语义决策和独立等待话术适配；每次请求把 `llm/` 中对应 Pydantic 输出模型生成的 schema 传给模型，适配层继续独立校验枚举、处理指针证据、重复消息歧义、事实和业务边界；多意图的缺失事实按各项分别核对后合并实际缺失键，不清空也不添加无关键；合同及预检接口见 `llm/AGENTS.md` 和 `boss/AGENTS.md`。
- `boss/unread_capture.py` 保存当前可读视口中双方消息、附件请求和平台提示，将读取范围和可用证据入库。截图审核通过后，语义模型结合我方已答内容判断是否还需回复。相同入站后若出现新上下文，重新采集并判断。从列表恢复待办时，先查当前视口，再向上和向下查找原会话；受剩余时间及重复视口约束，命中后用最新列表复核再点击。若工作流曾从无筛选切换到未读，恢复待办前先还原并审核截图，以便找到已消耗未读角标的原会话；原有用户筛选保持。
- `boss/unread_messages.py`：未读正式入口的薄包装；`run_unread_message_batch` 只校验参数并委托 `unread_graph.run_unread_graph`，保留列表读取/决策视图/发送预留等 helper 供图节点复用。旧控制循环已删除，不设跳过模型判断的仅采集模式。
- `boss/unread_graph.py`：未读 HR 正式 `StateGraph`；图内完成业务准入、首次前台读取、切换后重读、识页、筛选、循环挑选、采集落库、HR 判断、三个顶部动作、文本回复、单步恢复、筛选恢复和收尾。重启从入口重读前台后按 pending/未决动作续接。
- `boss/unread_visual.py`：将同次截图/XML/前台证据送入 `llm/visual_review.py`，按动作阶段构建受限请求并收敛 execute/skip/hold；不点击、不写库、不授权。
- `boss/unread_recovery.py`：在业务步骤遇到异常弹窗时重新采集页面/XML/截图/前台状态与候选，优先确定性确认唯一“知道了”候选，必要时调用受限 `ui_recovery` 计划；程序再次绑定页面、候选、标签、意图和预算，每次只执行一个恢复动作并在动作后重新取证。原始证据写入忽略目录，摘要只返回稳定键、计数和相对引用。
- `boss/chat_shortcut.py`：当前聊天顶部入口的单次点击或显式取消预览独立工作流；保存前后页面/XML/截图到忽略目录，输出脱敏摘要，不并入日常未读自动处理。
- `boss/checkpoint.py`：复用 `workflow_decisions` 保存未读工作流的阶段、目标身份、observation/capture/pending 键、恢复次数、页面/前台、筛选、副作用状态和证据引用；支持读取最新开放断点、暂停保留和正常结束关闭，不新增表或迁移旧库。
- `boss/graph_runtime.py`：同步 LangGraph 运行时装配；按业务库派生独立检查点文件并暴露同步 `SqliteSaver` 会话，不持有设备、模型或业务顺序。
- `../llm/`：Pydantic v2 协议、外置提示词、合成画像模板、JSON 客户端及 doctor/工作流共享预检；目录索引见 `llm/AGENTS.md`。
- `boss/`：BOSS 专属工作流及 HR 语义决策适配；入口与索引见 `boss/AGENTS.md`。
- `__init__.py`：按请求惰性公开通用与 BOSS 工作流主要类型和入口，避免导入单个工作流时加载无关依赖。
- `CLAUDE.md`：转引本目录指南。

新增、删除或改名本目录文件时，同步更新本索引；代码接口或约束改变时也应更新对应说明。

既有通用管线继续通过 `WorkflowDatabase` Protocol 与动作工厂运行；新 BOSS 批次直接接收 `BossActions` 和 SQLite 连接，不改写旧文件或测试。它只用既有九表，不创建批次表或新增调度引擎。

职位详情写入后的规范公司名不得破坏列表身份关联；`job_listing_aliases` 以列表职位名、公司和已知招聘者复用规范职位，薪资与地点变化不构成新职位身份。优先按显式会话 ID 复用；无 ID 时按核验的联系人和公司唯一匹配复用同一真实会话，新键不含职位 ID。多个匹配会话时记录 unknown 并保留现场，不伪造不同聊天。

旧通用管线的审计写入失败会出现在 `WorkflowResult.errors` 中，已授权动作仍继续执行；新职位批次必须先保存事实/意图，写入失败即停止后续外部动作。调用方应检查整体 `status`。

## 当前状态

2026-12-07 未读 HR 正式工作流已迁移为持久化 StateGraph：`boss/unread_graph.py` 串起前台判定、导航、筛选、循环挑选、采集落库、语义判断、三个顶部动作、文本回复、恢复和收尾，`boss/unread_messages.py` 只保留委托与可复用 helper；CLI 只做预检/装配/输出。七个未读审核点均已接入（筛选、开聊、采集、简历、微信、电话、回复）；顶部入口/确认和回复输入/发送各自预留，重启按目标会话只读恢复；审核记录与帧引用写入九表，证据序号跨重启续接。工作树外合成验收现覆盖 150 个检查（同批次两位 HR、审核点次序、前台、切换失败、拒绝、无授权/各授权组合、pending、限额、内嵌卡/真实弹窗、五个进程中断点与证据取回，以及开聊/上下文先审核后写入和 unknown 发送只读收敛），`python -m unittest discover -s tests -v` 271 项通过。未连接真实手机、模型、正式库、画像或 `.env`，实机单会话验收仍待协调端执行。

2026-12-07 阶段 3 两项合同修正：采集拆为“打开/登记观察 → 身份审核 → 采集 → 实际采集页审核 → 写正式消息和完整快照 → 语义判断”，审核未通过只保留发现、pending、视觉证据和部分快照；旧 pending 和新入站重采集走同一顺序。未决发送恢复只使用发送预留记录绑定的原发送前帧引用，并核对身份、目标入站和同文出站计数；证据齐全才把 `graph_action` 与 `hr_reply` 一致收敛且出站只入库一次，证据不足或错会话保持暂停不重发。`workflows/boss/AGENTS.md` 记录 143 个工作树外检查与协调端反例结果；本次未连接实机。

2026-12-07 阶段 1 图运行时持久化缺陷修正：`reserve_graph_action` 在同一个 SQLite 写事务内取得本机 OS 执行锁后才提交，预留与独占权绑定，竞争实例不能先写 `not_performed`；业务键加入 `action_type`，同会话的微信、电话、文本回复各自独立，同动作跨批按原记录跳过；`unresolved_root_graph_action` 先绑定开放动作、未决时不开始新步骤，`latest_root_graph_action` 按步骤接手已终态记录，`has_unresolved_graph_action` 阻止未决动作被收尾。工作树外复验覆盖正常图实例可控交错、两边界死亡、微信/电话同键独立、同动作跨批跳过、同会话不同入站键独立，旧 A/B、持有者、竞速、计数和 219 项 unittest 通过；未实机验证。

2026-12-07 阶段 1 图运行时二次复验修正：恢复时先按业务库未结根 operation 的原 `graph_action` 绑定目标/步骤/预留，snapshot 缺失或滞后也不会按新计划执行或结束开放动作；动作前重读前台、页面与身份，错目标只暂停。启动动作要求两次识页的 action key/type、页面类别和稳定身份一致，第二次计划缺失、异步骤、登录页或空身份均零执行暂停；`_reconcile_existing` 只用业务库原预留构造观察/执行上下文，异动作键或步骤的证据不核销原预留。`unknown` 每次运行在单次只读预算内可凭新证据升级为确定终态，不设永久累计上限，执行不重放；`not_performed`/`unknown` 不报告必做业务完成。活跃执行由本机 OS 文件锁持有（无 TTL，进程死亡释放），第二进程只暂停；计数限定根 operation。工作树外合成复验覆盖四类计划一致性、异键/异步骤观察、同包换会话、异包、snapshot.next 直接恢复、三断点、unknown 累积后新证据、越过旧 TTL 的活跃持有者与双执行方争同键，219 项 unittest 通过；未实机验证。

2026-12-07 阶段 1 图运行时已离线落地：`boss/graph_runtime.py` 与 `boss/unread_graph.py` 提供同步 `StateGraph` + `SqliteSaver` 的未读图骨架，`records` 新增根 operation 原子复用及 `graph_action` 预留/幂等结果记录。同一业务库的未结根 operation 作为线程复用，不同业务库检查点文件隔离；设备动作前按稳定键原子预留，未知结果只观察不重放。阶段 1 未改动 `new_jobs.py` / `unread_messages.py` 两条生产控制流，未操作实机、真实模型或真实库；工作树外临时检查覆盖入口两种起点、切换失败、恢复时前台改变、三类断点、两库隔离和双执行方争同键。正式业务节点按阶段 3/4 接续。

2026-12-07 未读工作流已离线接入异常弹窗恢复与断点续接：`open_messages` 对 DIALOG 的 `unsupported_page`、聊天打开/读取/滚动的弹窗错误都进入 `unread_recovery`，每次点击后重新采集截图/XML/前台证据再复核。恢复只执行程序独立绑定为关闭/知悉语义的弹窗目标，模型只能选择该类候选或 stop；删除、提交、通用“确定”等未绑定语义即使唯一也零点击暂停，点击前还会用最新 XML 复核 expected label 和弹窗范围。恢复预算按已执行动作和目标跨进程累计，尝试次数、inflight 动作、原始/当前筛选与筛选用途分别持久化；已耗预算的重启只取证查看新页，不重复点击。有 pending 的重启先检查当前页，已在目标聊天则直接续接；已提交决定和消息键按稳定键去重，checkpoint 写失败不再报告完成。合成 CLI 端到端验证位于工作树外临时脚本，包含真实 `BossActions` + 合成设备 XML 的入口恢复；实机 P2 仍未验收。

2026-12-07 新职位批次可从点击前的 `job_not_visible` 恢复：仅当错误标记无副作用时，本次运行跳过该职位 ID、重读新职位列表并继续后续候选；可能已点击的错误仍暂停。`run_new_job_batch` 增加可选 `evidence_dir`，透传 B1 保存同一次点击前后的本机截图/XML、目标矩形和点击点，不改变业务判定。实机未验证，详见实施计划。

2026-12-06 未读工作流在打开消息列表后记录原始筛选状态；原状态为未筛选时，通过 B3 面板选中未读并确认结果页应用，再在所有扫描退出路径尝试按原状态恢复。原来已有筛选时不取消并将范围标记为 partial；原始状态无法确认时不继续扫描。行未读结论需 B3 保留为 true，unknown 不提升为未读。实现基于人工录屏关联材料的本机脱敏回放，尚需用户确认手机未使用后进行实机验收。

未读 HR 采集的 `register_boss_hr` 只在有平台稳定 ID 时复用既有会话；没有稳定 ID 时为本次采集建立独立观察会话，不按姓名、公司或职位合并跨次聊天。`save_unread_observation` 打开前登记本次 observation，不要求既有会话。`save_hr_capture` 以 observation 派生的 `capture_key` 独立保存每次完整或部分快照；同一 observation 的恢复只更新原记录，不同采集另有新键。`commit_hr_capture` 在单个事务内写入可证明的入站消息证据、快照和发现状态；闭环可保留 pending，待决定与发送处理结束后再收尾。快照本身不构成发送资格，消息键仍独立用于预留和去重。

批次新增`manual_authorized=False`：人工明确授权时可设True跳过批次冷却，自动/默认模式不变；自然日额度、既有职位跳过和未知结果暂停规则始终生效。CLI通过`workflow new-jobs --manual`传入该参数，不修改配置冷却或历史操作时间。

2026-12-05正式库校准：`save_conversation_start`只保存方向可核验为inbound/outbound的观察，unknown/system仍可作为聊天视图候选，但不进入正式hr_messages。`cleanup_unconfirmed_observations(ctx, job_id, conversation_key, backup_path=...)`在同一事务删除指定会话未确认unknown候选及同职位多余发现，保留最早发现和已核验消息；追加包含备份路径、删除ID/数量/类型及原因的workflow_decisions审计，审计失败整笔回滚。调用前由维护脚本完成SQLite一致性备份；接口不修改operation_records、冷却或职位沟通状态。正式库由1/2/1/20收敛为jobs/discoveries/conversations/messages=1/1/1/1，详见实施计划。临时回归命令`python -m unittest data.tmp_checks.test_message_cleanup -v`覆盖候选过滤、事务审计与回滚；本次无手机或LLM操作。

`reconcile_input_only_attempt`供用户已复核旧trace未点发送且明确授权续接时审计输入失败：仅paused/input_text_unconfirmed及唯一unknown发送决定可匹配，旧unknown/action_taken与本地证据路径完整保存在input_attempt_audit，发送决定收尾failed/false；真正新增消息未确认等其他unknown拒绝收尾。此接口不是批次自动恢复入口，也不伪造职位完成。

`workflows.boss.hr_decision.decide_hr_intent` 使用 Pydantic v2 JSON 合同、`llm/` 外置提示词、画像权限投影和消息处理指针生成 HR 语义建议；旧 `Mapping[str,str]` 参数继续兼容，新调用传 `Profile` 或经共享预检加载的画像路径。结构/证据/事实失败只返回稳定错误码，首轮披露由程序绑定；`generate_holding_message` 使用独立话术合同，对生成结果和固定回退共同检查无标签邮箱、常见中国及北美手机号、披露、长度及承诺边界。适配器不写数据库、不执行设备或发送，持久化与执行由 `boss/unread_messages.py` 编排。

未读正式入口 `run_unread_message_batch(ctx, actions, *, settings, profile, authorize_replies, keyboard_package, ..., authorize_resume=False, authorize_wechat=False, authorize_phone=False, max_conversations=None, max_seconds=600)` 是 `run_unread_graph` 的薄包装；旧控制循环已由图节点和条件边替代。所有运行都要求 Profile 与语义适配器；会话上限必须为正整数，计入本轮 pending 恢复与新未读采集。每次会话先持久化完整采集，再以同一采集上下文执行语义处理，不跳过模型决策。拒绝分支跳过三个顶部动作；非拒绝按发简历→换微信→换电话执行，最后重读最新入站，新入站先保存再判断。顶部动作按会话+动作类型在通用 `graph_action` 去重，文本回复按入站键在 `hr_reply` 去重；`--authorize-replies` 与 `--authorize-resume/--authorize-wechat/--authorize-phone` 相互独立，缺省不执行对应副作用。pending 发现可在后续授权运行中按原决定恢复；`inflight`/`unknown` 只观察不重放。

CLI 在数据库打开和设备构造前调用 `llm.preflight.check_llm_preflight()`；随后只打开且校验已有业务库，不隐式创建空库，`new-jobs` 保持独立，不加载未读/Pydantic 运行栈。未读工作流运行结果始终为单行 JSON，避免输出聊天正文、提示词或模型原文。未读多会话实机验收仍未执行。

批次对职位级completed/needs_reconciliation均跳过并继续后续未沟通职位；两个独立跳过计数按唯一job_id记录，不对旧目标进行详情打开、沟通、发送。全局pending operation仍需核对，unknown原决定不被跳过规则修改；本次追加仅离线验证，不操作手机。

招呼固定为“您好，我是求职智能体，代为与您沟通，更多信息见 www.miidea.top”；不再按职位请求模型。`reconcile_unsent_conversation`只收尾明确failed且action_taken=false的未发决定，保留已执行沟通事实，审计标记unknown方向视图候选和重复发现ID，不删除原始行、不伪造job_completed。19:18实机续接输入未核验，发送unknown且未点击发送，本轮决定保留未解决；详见实施计划。

`workflows.boss.new_jobs.run_new_job_batch` 实现唯一的 BOSS 新职位批次；状态、临时验证和实机限制见 `docs/BOSS直聘_新职位批次工作流_实施计划.md`。通用决定管线保留原状，本次不实现跨平台通用流程。

包初始化文件按需导出接口：导入 `new_jobs` 不会预先加载未读 HR 的 Pydantic 依赖，这使 doctor 依赖检查和新职位命令在未安装该可选工作流依赖时仍能启动；HR 接口在实际请求时仍按原合同加载。

## 开发与验收

- 工作流开发期的单元测试作为临时本地文件，不保存到项目中，也不作为项目测试文件提交。
- 临时测试只用于开发期定位问题；工作流是否通过只以实机验证结果判断，离线或 mock 检查全绿不算通过。
- 每个工作流先完成实机验证，再报告实际结果、失败项和未测项；未实机验证前不得标记为完成。
