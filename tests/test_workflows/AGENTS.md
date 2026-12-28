# tests/test_workflows/ 目录指南

本目录通过 Python 标准库 unittest 验证 workflows 模块的入口、身份、筛选、决定校验、授权、审计、恢复与持久化边界；已通过 `__init__.py` 纳入根 `python -m unittest discover -s tests -v`，无需另跑专项。全部使用临时/内存 SQLite、合成帧与替身，不操作真实设备、模型、正式库或真实画像。

## 文件索引（共 393 个测试方法）

- `__init__.py`：开启根发现对本包的递归发现。
- `workflow_test_helpers.py`：拆分后多个测试文件共享的常量、合成夹具与回复节点执行器（非测试模块）。
- `test_stateful_scenarios.py`（11 方法 / 16 个参数子场景）：跨 operation/跨 job 持久化脏状态场景回归，使用 `tests/support/state.py` 临时 SQLite 夹具、真实 `run_new_job_batch`/`records`/`unread_capture`/`decide_hr_intent` 入口与 `ClockTestCase`——旧 `operation_records.created_at` CURRENT_TIMESTAMP 默认值库多轮 `record_run_review` 写本地 ISO/幂等/旧行保留/`validate_schema_report` 通过；遗留 unknown `conversation_start` 可恢复收敛与聊天页/身份失败/记录冲突保持 unknown 零写库不重放且后续职位继续；多 job 映射同会话在打开前/开聊前/发送前跳过并写 `job_duplicate` 审计/计数/重复运行幂等、既有 `send_text=unknown` 与审核项原样保留；同会话已有 `new_outbound_verified`/`unread_capture_outbound_v1`/顶部动作卡片出站时未读采集同键复用原分类/时间不重复写入、内容/类型/会话身份/分类冲突拒绝零写库；历史披露/项目链接/仅主页招呼/自定义披露状态判定与草稿单次追加、已披露移除/去重、多轮状态转换。不读本机语料/画像/`.env`、不连设备或模型、无真实 sleep。
- `test_workflow_core.py`（2）：`CheckpointPruneTests` 检查点终态回收/开放保留与幂等；旧通用工作流入口测试已随旧管线移除。临时业务库使用共享 `initialized_db` 快速当前 schema 初始化。
- `test_new_jobs.py`（25）：新职位关闭页结构/视觉审核跳过、动作前预算余量保护、岗位方向过滤（合成画像仅在列表卡片/详情 matched 技术岗发首页版招呼，明确 mismatch/uncertain 记 `job_role_filter` 跳过并返回列表、不开始沟通/不发送/不产生 unknown、后续批次不再重试；详情职责降级时返回列表跳过）、不匹配建议层 `not_performed` 跳过与继续下一职位、弹层错误保守暂停、遗留 unknown `conversation_start` 现场恢复/幂等/冲突与证据不足零写库/继续批次、恢复失败（页面不符/歧义/关闭未证实/冲突）保持 unknown 并自动跳过该职位后继续下一职位发送首页版招呼、模拟 job190/job191 遗留 decision 1544/1545 在聊天页恢复失败时保持 unknown 零写库并跳过两职位后继续下一 eligible 职位（真实 `start_conversation`+`send_text` 面对含通用字段聊天页成功并写 `send_text`/`job_completed`）、多个 unknown 逐个尽力且不阻塞、设备非 READY/状态读取失败按原 device 合同跳过、pending operation 阻塞、简历点击后视觉确认与不确认边界、默认/画像招呼发送不含 GitHub 链接或披露句且保持个人主页版；重复会话防重回归——同会话多个不同 job_id 首个发送后其余记 `job_duplicate`/`duplicate_greeting_already_verified` 跳过（不 open/开聊/发送）并继续下一不同会话、后续批次不再重试；既有 `send_text=unknown` 重复 job199 类扫描识别 `skipped_duplicate`、原 unknown/旧 operation/审核项原样保留且不阻塞其它职位发送；开聊后取得会话键才发现重复时 `conversation_start` performed 但不创建 `send_text`/unknown 并返回列表跳过；同会话其它职位 `send_text` pending/unknown 时保守记 `duplicate_job_conversation` 跳过且不触碰原记录。
- `test_conversation_identity.py`（21）：会话键派生与复用、无公司职位层身份、最新视口双方消息写入合同（含 confirmed-sent `new_outbound_verified` 出站同键采集复用保留原审计、内容/方向/类型/会话/平台/分类冲突仍拒）、身份披露措辞（默认披露保留 GitHub 项目链接、默认新职位招呼与画像模板使用个人主页 www.miidea.top、长度/单次追加、同会话采集与已记录出站历史判定、已披露草稿去重/未知追加一次）与职位列表别名身份。
- `test_semantic_decision.py`（39）：画像简历字段、薪资底线婉拒/薪资边界、事实 grounding 与固定确认句豁免；通用职业方向匹配护栏覆盖教学/培训、销售/退税/底薪提成、客服/售后/社群运营、低薪、校长、泛产品/户储/治理、运维/外包、联合创始人、AI+TV 硬件等 mismatch/uncertain 婉拒/转人工与 `skip_top_actions`、AI Agent/大模型/算法/后端/全栈/数据/架构/FDE/技术负责人/CTO/AI 技术产品 matched 保留、matched 附件/联系方式纯人工分支保留顶部动作并进入确认路由（混合/面试/薪资/uncertain/mismatch 仍跳过）、非目标岗位后续仅交换微信/附件请求卡与无岗位上下文纯请求卡的 mismatch/uncertain 与 `skip_top_actions`（匹配技术岗含高性能计算同类卡片保持正常）、其他 needs_human 匹配/不匹配均跳过动作、低薪无技术内容与期望薪资兜底、`_model_result`/路由透传 `skip_top_actions`/`role_fit` 及模型错误结果保守。
- `test_top_actions.py`（59）：顶部入口交互（简历/微信/电话）与真实确认框、`skip_top_actions` 与 `role_fit=matched`（interested 或纯附件/联系方式确认分支）门控（含 `role_mismatch` 原因码兼容且不冒充低于底线计数、其他 needs_human/uncertain/rejected 零点击动作节点二次门控、纯附件落库保留动作且固定确认句按披露状态追加/去重）、resume 内嵌附件请求唯一同意单次点击/缺失回退顶部/歧义零点 unknown/已有 unknown 不重放/未授权与门控零读屏、已发 holding matched 纯附件联系方式待办恢复辅助/显式目标恢复决定/保持顶部门控且不重复待办/固定确认句只追加一次/旧 holding 与新确认两段出站审计及重复预留拒绝、旧 holding performed 发送租约下新确认使用独立作用域租约真实输入发送与新出站、假确认记录识别/原子失效/精确删除假出站/重开待办与幂等/并发准备、旧 holding 对账误结案 answered 恢复与真实回复/人工结案拒绝、新作用域发送 unknown 只读恢复不重放、显式目标边界、跨作用域图动作预留隔离与并发 hold、已全部完成短路、动作锁与 hold 释放。
- `test_unread_capture_reply.py`（31）：目标模式采集入口/续接/恢复、未读采集 needs_review 与审核 hold 的持久 `unread_review` 接线、回复节点执行/授权/单次发送、固定确认语与未读决策按同会话已记录出站披露状态去重（仅首页招呼仍追加、已发披露后不重复）、无 `job_id` 会话后续仅收到交换微信内嵌卡时从 `hr_conversations.position` 取岗位上下文判 mismatch 并跳过顶部动作。文件临时业务库使用共享 `initialized_db` 快速当前 schema 初始化。
- `test_unread_filter.py`（6）：未读筛选下红点/角标 unknown HR 行候选、已读/裁切/旧列表标记报 `partial/list_coverage_unproven`、首屏外滚动覆盖与恢复“全部”后残留未读行覆盖未证明/幂等。
- `test_unread_recovery.py`（27）：异常恢复计划、拒绝删除（身份/筛选/审计/unknown 不重放）、断点放弃、设备恢复白名单与暂停终态审计。
- `test_visual_review.py`（47）：视觉审核 fallback/always 模式、并行扇出/汇合、顶部联合审核与配置校验、启动瞬态 unknown 由动作层重读后未读入口成功进入消息页不暂停。
- `test_inbox_reply_flow.py`（46）：`run_inbox_reply` 会话级回复发送边界——输入/freshness、确认未发出收敛与残留草稿哈希、确认已发送收敛（从最新尾部向上多屏历史扫描与重叠去重/唯一哈希匹配出站/原子写库/待办收尾/重复幂等/扫描上限，向上滚动断言小跨度慢速参数并覆盖大卡片/系统行/空裁切边界逐屏重叠到旧目标与无法重叠/跳过中间消息仍 gap 零写库，视口边界裁切局部条目及真机式无标记空卡片边界残片由相邻完整重叠视口补全，合法未知方向非文本卡片上下文参与稳定键与重叠去重且不当作入站/未记录文本出站；内部裁切/空卡片残片/空 TEXT/方向未知+类型 UNKNOWN/空未知正文/重复 ID/重叠同键冲突/尾条裁切或空残片仍拒绝，以及目标缺失重复或身份歧义/滚动无进展/视口断档/裁切不完整/预算耗尽/尾部未证/回复后新入站/零匹配/多匹配/哈希不符/额外未记录出站/身份异常/非 unknown 或决定不属该 item 拒绝零写库；confirmed-sent 已核实出站与后续未读采集同键复用/无重复/披露来源 verified_outbound/拒绝决策后授权删除一次集成回归）、发送后最终视口输入框必须为空且拒绝残留草稿 `5`、`--confirmed-replace-draft` 显式替换、外部人工出站保护、激活筛选清除/条件恢复、unknown 不重放。测试类继承共享 `ClockTestCase` 消除真实 sleep 等待，文件临时库使用 `initialized_db` 快速当前 schema 初始化。
- `test_inbox_verify_and_records.py`（37）：`InboxVerifyTailProofTests`、`InboxVerifyFilterRestoreTests`、`InboxReplyRecordTests`、`KnownAutoDraftTests`、`UnknownSendReconcileRecordTests`、`UnknownActionReconcileAndOperationFinalizeTests`、`UnreadReviewRecordTests`——尾部证明、筛选恢复、回复记录/收敛幂等、未知动作与 operation 终态、持久审核项与本地 ISO 时间戳。
- `test_capture_history.py`（12）：有限历史向上补读、滚动预算/次数/回顶确认与已存帧复用。
- `test_contract_filter.py`（7）：未读/已读筛选现状合同——筛选解析、内容矛盾、路由、动作与应用/恢复边界。
- `test_contract_identity.py`（4）：会话身份现状合同——键派生、身份层级、注册复用与匹配边界。
- `test_contract_inbox_reply.py`（7）：Inbox 回复/草稿/unknown 现状合同——校验、分支结果、记录与确认收敛边界（含确认已发送记录层哈希/证据错误码与跨 operation 幂等）。
- `test_records_package_compat.py`（3）：`workflows.records` 拆包兼容——旧单文件已删除、包 facade、仓库引用符号可调用、每个子模块符号只定义一次且由兼容入口导出同一对象。
- `test_cleanup_helpers_split.py`（9）：`message_cleanup_helpers` 与 `nodes_actions_helpers` 纯 helper 迁移——只在内部模块定义一次、旧模块重导出同一对象、既有引用/patch 锚点方法仍可用。

## 现行合同

- 身份为公司+联系人；无公司依次联系人+职位、联系人+预览 SHA-256；有公司时职位不参与。新职位发送用 `verify_identity=False`，直接 `send_text` 默认核对；清单/详情/聊天展示字段不再比对。
- 授权来源记录 `user_explicit`/`policy_default`/`none`；五类未读动作开关相互独立；固定确认句按任一顶部授权生成，不要求动作 performed，仍保留披露/数字/长度/混合受保护原因边界。
- 审核 hold 保留 pending discovery 与部分快照、不写正式消息/不发送；`needs_review`（如无 HR 文本入站）记 `unread_review` 待审核项后继续扫描；unknown 不重放；发送/删除单次点击、预留/核销/幂等与审计脱敏边界保留。
- 图状态/检查点仅稳定键、枚举、计数、原因码、相对证据与短句柄，不含聊天正文、草稿、截图字节或设备对象；进程缓存句柄失效/重启安全回退。
- 新职位遇到真实不匹配建议层只点唯一 `iv_close`、记 `conversation_start=not_performed`/`reason=job_match_suggestion` 并跳过继续下一职位（无 send_text/问候语）；成功进入含通用字段的聊天页不误判建议层并继续 `send_text`/`job_completed`。多个不同 `job_id` 映射同一 `conversation_key` 且该会话已有其它职位核验招呼（`job_completed` performed/jobs 完成字段/同会话 `send_text` performed）或仍处理中时，重复职位记 `job_duplicate`（`not_performed`、原因 `duplicate_greeting_already_verified`/`duplicate_job_conversation`、脱敏证据）并在打开/开聊/发送前跳过，记 `skipped_duplicate` 并计入 `duplicates_skipped`；开聊后发送前才发现重复也停止发送不建 `send_text`/不产生 unknown；既有 `send_text=unknown` 重复职位扫描时按 `skipped_duplicate` 跳过且保留原 unknown/operation/审核项不重放、不阻塞其它职位，真正多条新增出站仍 unknown。遗留 unknown 仅在决定/operation/job 身份、无已开聊/招呼冲突、现场身份与建议层严格证据通过时原子收敛为跳过并保留旧 operation 终态，否则（如手机停在聊天页，job191/decision 1545）保持 unknown 零写库不重放且不全局阻塞，扫描按 needs_reconciliation 跳过该职位并继续其它职位（设备非 READY/读状态失败仍按原 device 合同）。
- 正式 `response_mode` 仅 `draft`/`none`/`human_review`/`intent_and_todo_only`；`decision_pending` 只作黄金集策略注记。
- 纯合成/内存库结果不代表实机验收；新增或修改断言不得弱化 unknown 不重放、单次发送/删除、身份或隐私边界。

## 验证

根入口 `python -m unittest discover -s tests -v`；定向 `python -m unittest discover -s tests/test_workflows -v`；单模块 `python -m unittest tests.test_workflows.test_contract_filter -v`。当前本工作树根基线为 1243 收集、1196 通过、47 个缺本机回放语料 skip、0 失败；历史方法计数仅留本机忽略归档。新增、删除或改名测试文件时同步本索引与 `tests/AGENTS.md`。
