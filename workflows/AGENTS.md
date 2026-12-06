# workflows 目录索引

本目录保留通用决定管线，并提供 BOSS 新职位批次工作流、SQLite 记录、固定招呼适配及离线可调用的 HR LLM 语义协议。

- `decision.py`：工作流决定与结果数据类型、同步/异步执行管线，以及审计数据库 Protocol。
- `handlers.py`：CLI 与 Orca worker 可调用的未读 HR、新职位工作流入口。
- `context.py`：批次共享 SQLite 连接、唯一 operation ID 和单调时钟预算。
- `records.py`：使用现有 SQLite 九表读写职位、别名、发现、会话、消息、决定和操作终态。
- `llm.py`：保留现有配置校验和兼容入口，返回用户指定固定智能体招呼，不发起LLM请求。
- `boss/hr_decision.py`：BOSS HR v2 语义决策和独立等待话术适配；每次请求把 `llm/` 中对应 Pydantic 输出模型生成的 schema 传给模型，适配层继续独立校验枚举、处理指针证据、重复消息歧义、事实和业务边界；多意图的缺失事实按各项分别核对后合并实际缺失键，不清空也不添加无关键；合同及预检接口见 `llm/AGENTS.md` 和 `boss/AGENTS.md`。
- `../llm/`：Pydantic v2 协议、外置提示词、合成画像模板、JSON 客户端及 doctor/工作流共享预检；目录索引见 `llm/AGENTS.md`。
- `boss/`：BOSS 专属工作流及 HR 语义决策适配；入口与索引见 `boss/AGENTS.md`。
- `__init__.py`：按请求惰性公开通用与 BOSS 工作流主要类型和入口，避免导入单个工作流时加载无关依赖。
- `CLAUDE.md`：转引本目录指南。

新增、删除或改名本目录文件时，同步更新本索引；代码接口或约束改变时也应更新对应说明。

既有通用管线继续通过 `WorkflowDatabase` Protocol 与动作工厂运行；新 BOSS 批次直接接收 `BossActions` 和 SQLite 连接，不改写旧文件或测试。它只用既有九表，不创建批次表或新增调度引擎。

职位详情写入后的规范公司名不得破坏列表身份关联；`job_listing_aliases` 以列表职位名、公司和已知招聘者复用规范职位，薪资与地点变化不构成新职位身份。优先按显式会话 ID 复用；无 ID 时按核验的联系人和公司唯一匹配复用同一真实会话，新键不含职位 ID。多个匹配会话时记录 unknown 并保留现场，不伪造不同聊天。

旧通用管线的审计写入失败会出现在 `WorkflowResult.errors` 中，已授权动作仍继续执行；新职位批次必须先保存事实/意图，写入失败即停止后续外部动作。调用方应检查整体 `status`。

## 当前状态

未读 HR 采集的 `register_boss_hr` 按平台身份或唯一联系人和公司复用会话。`commit_hr_capture` 在单个事务内写入入站锚点和发现终态，供 `boss/unread_capture.py` 采集与中断恢复使用。

批次新增`manual_authorized=False`：人工明确授权时可设True跳过批次冷却，自动/默认模式不变；自然日额度、既有职位跳过和未知结果暂停规则始终生效。CLI通过`workflow new-jobs --manual`传入该参数，不修改配置冷却或历史操作时间。

2026-12-05正式库校准：`save_conversation_start`只保存方向可核验为inbound/outbound的观察，unknown/system仍可作为聊天视图候选，但不进入正式hr_messages。`cleanup_unconfirmed_observations(ctx, job_id, conversation_key, backup_path=...)`在同一事务删除指定会话未确认unknown候选及同职位多余发现，保留最早发现和已核验消息；追加包含备份路径、删除ID/数量/类型及原因的workflow_decisions审计，审计失败整笔回滚。调用前由维护脚本完成SQLite一致性备份；接口不修改operation_records、冷却或职位沟通状态。正式库由1/2/1/20收敛为jobs/discoveries/conversations/messages=1/1/1/1，详见实施计划。临时回归命令`python -m unittest data.tmp_checks.test_message_cleanup -v`覆盖候选过滤、事务审计与回滚；本次无手机或LLM操作。

`reconcile_input_only_attempt`供用户已复核旧trace未点发送且明确授权续接时审计输入失败：仅paused/input_text_unconfirmed及唯一unknown发送决定可匹配，旧unknown/action_taken与本地证据路径完整保存在input_attempt_audit，发送决定收尾failed/false；真正新增消息未确认等其他unknown拒绝收尾。此接口不是批次自动恢复入口，也不伪造职位完成。

`workflows.boss.hr_decision.decide_hr_intent` 使用 Pydantic v2 JSON 合同、`llm/` 外置提示词、画像权限投影和消息处理指针生成 HR 语义建议；旧 `Mapping[str,str]` 参数继续兼容，新调用传 `Profile` 或经共享预检加载的画像路径。结构/证据/事实失败只返回稳定错误码，首轮披露由程序绑定；`generate_holding_message` 使用独立话术合同，对生成结果和固定回退共同检查无标签邮箱、常见中国及北美手机号、披露、长度及承诺边界。待办仅作为返回对象交给上层，适配层不写数据库、不执行设备或发送。未读工作流的 doctor/CLI、待办持久化、真实画像导入及实机验证尚未集成。

批次对职位级completed/needs_reconciliation均跳过并继续后续未沟通职位；两个独立跳过计数按唯一job_id记录，不对旧目标进行详情打开、沟通、发送。全局pending operation仍需核对，unknown原决定不被跳过规则修改；本次追加仅离线验证，不操作手机。

招呼固定为“您好，我是求职智能体，代为与您沟通，更多信息见 www.miidea.top”；不再按职位请求模型。`reconcile_unsent_conversation`只收尾明确failed且action_taken=false的未发决定，保留已执行沟通事实，审计标记unknown方向视图候选和重复发现ID，不删除原始行、不伪造job_completed。19:18实机续接输入未核验，发送unknown且未点击发送，本轮决定保留未解决；详见实施计划。

`workflows.boss.new_jobs.run_new_job_batch` 实现唯一的 BOSS 新职位批次；状态、临时验证和实机限制见 `docs/BOSS直聘_新职位批次工作流_实施计划.md`。通用决定管线保留原状，本次不实现跨平台通用流程。

包初始化文件按需导出接口：导入 `new_jobs` 不会预先加载未读 HR 的 Pydantic 依赖，这使 doctor 依赖检查和新职位命令在未安装该可选工作流依赖时仍能启动；HR 接口在实际请求时仍按原合同加载。

## 开发与验收

- 工作流开发期的单元测试作为临时本地文件，不保存到项目中，也不作为项目测试文件提交。
- 临时测试只用于开发期定位问题；工作流是否通过只以实机验证结果判断，离线或 mock 检查全绿不算通过。
- 每个工作流先完成实机验证，再报告实际结果、失败项和未测项；未实机验证前不得标记为完成。
