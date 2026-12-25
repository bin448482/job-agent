# tests/ 目录指南

2026-12-25 根测试发现盲区与重复收集修复（测试基础设施，离线）：新增 `test_database/__init__.py` 与 `test_workflows/__init__.py`，使根 `python -m unittest discover -s tests -v` 递归发现两个目录；`test_cli/test_profile.py` 的 `TestInboxSupplement` 改为方法内导入，消除同一 5 个测试按 `tests.test_cli.test_workflow` 与 `test_cli.test_workflow` 两个模块名重复收集；新增 `test_test_discovery.py` 守卫要求含 `test_*.py` 的子目录具备 `__init__.py` 并断言根发现可到达 database/workflows。根 discovery 由 774 收集（含 5 个重复）变为 1089 收集（database 29、workflows 289、守卫 2），无重复；未改生产代码、测试断言或验收口径。

2026-12-25 会话行系统标记误判回归（离线合成）：`test_boss_messages.py` 新增 2 方法，用合成 XML 覆盖真机字段布局（`tv_name`/`tv_position`/`tv_time`/`tv_time_v2`/`badge_view` 计数 1）下 `filter_source=unread` 的红点 HR 行预览含 `System design` 仍判 HR、unread True、可追溯显式公司/职位证据；预览含 `新职位`/`系统通知`/`new job`/`system` 均保持 HR，显式 `kind=system` 仍优先 SYSTEM，无 HR 结构且仅含 `Ecosystem` 不因英文子串误判；`test_workflows.py` 的 `UnreadFilterCoverageTests` 新增 1 方法，验证未读筛选“系统卡片+红点 HR 行”经解析后扫描只计 1 次 `system_skipped`、HR 成为候选并路由 `open_capture`，恢复“全部”后该未处理行仍报 `partial/list_coverage_unproven`。仅合成 XML/替身，未实机。

2026-12-25 默认披露与招呼加入项目实现链接（离线合成）：默认披露句与默认新职位招呼统一加入“项目实现：https://github.com/bin448482/job-agent”，`ProfileIdentity.disclosure` 上限同步由 80 调到 100 以容纳新默认句并保留等待话术 ≤120 字余量；模型草稿 grounding 与固定确认句禁数字校验改为忽略画像披露句内链接数字，避免误拒官方默认披露；holding 禁敏感词中英文星期缩写改为英文词边界匹配，避免 `github` 中 `thu` 误命中；回复拼接仍去除已有完整披露后只追加一次。`tests/test_workflows/test_workflows.py` 扩展 `IdentityDisclosureWordingTests` 并新增长度/单次拼接回归，`tests/test_cli/test_profile.py` 更新默认披露断言；仅合成画像/替身/临时文件，未读取或改写本机真实画像，未操作设备或模型。

2026-12-25 未读筛选漏处理/错误 completed 回归（离线合成）：`test_boss_messages.py` 新增 4 方法覆盖筛选确认后旧“全部”视口补读刷新、持续旧列表附 `filter_content_unconfirmed`、面板容器外同名选项不误点、列表视口外 `tv_foot` 不证明到底、小角标容器红点/纯数字计数识别；`test_workflows.py` 新增 `UnreadFilterCoverageTests` 5 方法覆盖未读筛选下红点 unknown HR 行候选、明确已读/裁切/旧列表标记报 `list_coverage_unproven`、首屏外红点会话经滚动覆盖、动作层标记传递到扫描、恢复“全部”后发现未处理未读行报覆盖未证明且已处理行幂等；`test_unread_graph_replay.py` 更新激活筛选合成列表只含未读行并保留筛选/恢复回归。仅合成 XML/PNG/替身与临时库，未操作设备/模型/正式库。

2026-12-25 Inbox `unknown_send` 只读收敛回归（离线合成）：`tests/test_workflows/test_workflows.py` 新增 `UnknownSendReconcileRecordTests` 3 方法与 `InboxVerifyTailProofTests` 2 方法，`tests/test_cli/test_workflow.py` 新增 `TestInboxVerifyUnknownSend` 6 方法，覆盖目标入站后未记录文本出站证据、0 匹配收敛 `not_performed`/dismissed 并解除 admission、唯一匹配收敛已发送并保存唯一出站、多匹配/文案不一致/目标不可见/尾部未证明保持 pending 与准确原因、身份不符零写入、重复 verify 幂等，以及不可分割证据拒绝。仅临时/内存 SQLite、合成视口与替身动作，未操作设备/模型/真实库。

2026-12-24 回放严格 dialog 候选自包含合成回归（离线合成）：`tests/replay/sequence_fixtures.py` 新增 `synthetic_dialog_xml`/`synthetic_dialog_catalog` 生成临时纯合成严格 `page_type=dialog` 帧、最小 PNG 与可校验 catalog；`tests/replay/test_candidates_replay.py` 将 `test_dialog_candidates_when_reviewed_frames_exist` 迁入 `DialogCandidateReplayTests` 并新增 1 个边界方法（模块共 6 方法），断言 `candidate_id` 非空、四元整数 bounds、`ambiguous` 布尔以及缺失/歧义/无候选/弹窗范围边界；无本机 `data/` 时 4 个既有 corpus 用例仍 skip，dialog 合成用例不 skip、不再报 `zero_strict_fixture`。未读取真实语料、未操作设备或模型。

2026-12-24 Inbox 显式确认清空现有草稿回归（离线合成）：扩展 `test_inbox_reply_flow.py` 覆盖默认关闭/verify 未观察到草稿哈希时未知草稿仍 `draft_present` 零触碰、确认替换不同文先清空再输入并单次发送且 payload 仅存 `confirmed_replace_draft_sha256` 不存草稿正文、同文沿用续发只点一次、发送前草稿改变/消失/不同哈希拒绝零输入零点击、输入后 freshness 哈希不符不点击发送、无草稿时 flag 不改正常发送；扩展 `test_boss_messages.py` 验证 `required_replace_draft_sha256` 在发送前两次读屏都精确匹配否则 `draft_present`；扩展 `test_workflows.py` 验证预留 payload 哈希审计校验与不自动加入 known drafts；扩展 `test_cli/test_main.py` 与 `test_cli/test_workflow.py` 验证 `--confirmed-replace-draft` 默认关闭/帮助/透传及 verify 拒绝该参数。仅临时 SQLite/合成 XML/替身，未操作设备、模型或正式库。

2026-12-24 Inbox 激活筛选清除与条件恢复回归（离线合成）：扩展 `test_workflows.py` 新增 `InboxVerifyFilterRestoreTests` 5 方法覆盖 verify 模式未知清除并记录 `not_restored_original_mode_unknown`、已知 unread/read 模式显式恢复确认、恢复失败/未确认 blocked、控件缺失/面板遮挡/清除确认失败真实原因及清除后失败保留核心原因；`test_inbox_reply_flow.py` 新增 4 方法用假动作覆盖激活筛选下 reply 核对/发送成功、模式未知保持未筛选、已知模式发送后恢复及恢复失败保留 sent 警告、清除失败发送前 blocked；`test_cli/test_inbox_reconcile.py` 新增 `ReconcileFilterTests` 4 方法覆盖 reconcile 清除/恢复/负向原因；`test_cli/test_workflow.py` 新增 1 方法验证 CLI reply 透传 restore 警告；`test_boss_messages.py` 新增 1 方法验证激活筛选仅“取消筛选”时 `set_conversation_filter` 不误当“筛选”入口点击，既有恢复动作用例继续覆盖取消控件确认与遮挡/缺失契约。仅临时 SQLite/MagicMock 动作，未操作设备/模型/真实库。

## 目录职责

承载 BOSS 业务动作、CLI、配置、doctor、数据库及 LLM 合同的标准库 unittest。actions/device 独立测试已按项目决定移除，设备集成行为由 BOSS/CLI/doctor 覆盖。

## 当前结构

- `test_boss_navigation.py`：B0 识页/通知/返回、trace 父子关联、顶部标签分类、简历发送成功后系统行（含「您的附件简历…已发送给Boss」，请求行不算）、海外 HR 跨境简历同意框（「确定与对方交换简历吗？」识别与唯一确认）、交换确认框、真实弹窗与内嵌卡区分、恢复候选的语义/唯一性/陈旧/歧义/unknown 边界；含 return_to/tap_chat_shortcut/confirm_chat_shortcut 的 `before` 复用守卫、失效回退与单次点击断言。
- `test_boss_jobs.py`：B1 视口、来源、方向/预算、点击区可见性、最新 XML 唯一重定位、partial 详情、字段差异以详情为准、角色/客户公司归一、代理公司排除及同次取证。
- `test_boss_messages.py`：B2 沟通/发送、草稿保护（含仅按调用方核实旧自动草稿哈希清空重输/同文续发，未知草稿仍拒绝）、输入全文及歧义救援/拒绝、点击前预留回调、单次发送/输入消费/唯一新增出站/失败/发送中/输入法恢复；B3 筛选面板/应用/恢复（含激活筛选只有“取消筛选”时不得被 set_conversation_filter 误当“筛选”入口点击）、配对证据/角标三态、行结构/完整性、预览哈希身份、代理/猎头副标题下职位卡客户公司不参与会话身份、滚动来源/进展/边界/预算与 facade 透传；含 read_conversation_list 的 `before` XML 复用、新鲜截图配对与失效回退。
- `test_boss_cleanup.py`：B4 唯一目标、身份不足/歧义零删除、菜单外框/邻接/同包同 Activity、专有 UNKNOWN 确认框的精确联系人及唯一按钮、拒绝分支关闭菜单、删除后目标消失与非空邻居锚点、confirm_clicks≤1 和 unknown 不重放；素材为合成坐标/XML，不能用真实身份取代。
- `test_config.py`：仅 .env 配置、系统环境忽略、默认/覆盖、未知键与非法值、清理天数正整数合同。
- `test_llm_recovery.py`：恢复请求/响应严格合同、候选绑定、PNG 多模态与传输前拒绝、请求 User-Agent；另含新职位 CLI 同次取证。
- `test_llm_visual_review.py`：逐帧视觉审核、输入任务/业务数据分离、控件绑定、观察校验、简历确认/请求中及路由。
- `test_llm_resume_html.py`：七板块/排序/兜底、隐私事实排除、转义/无外部引用、确定性及输入不变、虚构模板；`apply_resume_data` 的默认未确认降级与 `preserved_ids` 原样保留既有事实/冲突拒绝；另检查 resume-interview skill 三入口与确认后可答合同。不读取真实画像，不替代打印/ATS 实测。
- `test_llm_resume_import.py`：Markdown 候选板块映射、稳定 ID/续行、联系方式拒绝和条数边界，候选全部待确认。
- `test_llm_profile_extract.py`：人工已核验答复的候选抽取、数字溯源、去重、错误透传和无效输出稳定码。
- `test_replay_gate.py`：暂存文件相关性、unittest 摘要、钩子内容/卸载保护的纯逻辑，不跑子进程或碰真实 hooks。
- `test_test_discovery.py`：只读守卫；扫描 `tests/` 下含 `test_*.py` 的子目录，缺少 `__init__.py` 时失败，并断言根 `unittest` discovery 入口可递归到达 `test_database` 与 `test_workflows`。
- `test_cli/`：参数/路由/输出/退出码/脱敏/设备锁及 Inbox/profile/workflow 集成；Inbox verify 覆盖顶部入口 unknown_action 只读收敛/未证明保持 pending/真实回复预占护栏，reconcile 覆盖顶部入口标签分类、三项记录原子收敛与批量串行取证/并行 XML 判定；Inbox supplement 覆盖旧 answerable/needs_human/internal_only/指针事实原样保留、新答案 mixed confirmed/unconfirmed、空既有 answerable、非法答案/权限与写失败回滚；profile 覆盖 CLI 新建/导入/确认画像后，只有已确认事实进入 HR LLM 请求。query help 明确确认历史 `conversations` 命令已下线。清理覆盖模式互斥、清除筛选、显式最旧端、相邻页重叠、先审计后删除、not_performed/unknown 停止、已删计数保全、显式顶部才完整。auto plan 覆盖设备不可用、未读优先、新职位、额度耗尽 cleanup、unknown 停机与参数错误；supervisor 离线循环覆盖 unknown 隔离/只读、设备断开、冷却等待、未读预算耗尽同轮续跑，未读 A/B/C/unknown/device 分类边界（含配置/前置失败为 C、设备底层错误码为 A、未列原因默认 C）、A 重试耗尽转 needs_user、B/C 不重试 `review_required` 非静默停机、`review_pending` 优先级压制、device_busy 退避，以及兼容 `unread_incomplete` halted；auto run 覆盖结果归类、夜间窗口、CLI 命令构造、只读 reconcile preflight 触发、halted/journal 审计、`needs_user`/`review_required`/`pending_reviews` 输出与运行级审核项幂等持久化；Inbox list/show/dismiss 覆盖 `review:<id>` 审核项投影、脱敏、`contains_chat_body=false` 与幂等关闭；inbox reconcile 覆盖顶部 resume 状态分类、三项记录原子收敛与批量串行取证/并行 XML 判定。详细索引见其 AGENTS.md。
- `test_doctor/`：doctor 数据类、只读 ADB 合同、Windows 子进程和运行期故障分类；见其 AGENTS.md。
- `test_database/`：数据库回归入口 test_database.py，已通过 `__init__.py` 纳入根 discovery；覆盖 +08:00 时间/旧库写入/迁移、Inbox pending 投影与 `unread_review` 审核项投影/脱敏/show/关闭隐藏、operation 计数回填，以及 pending 视图下线、run_detail 改名、会话唯一约束重建与迁移幂等；不对真实库运行。
- `test_workflows/`：工作流合成检查，已通过 `__init__.py` 纳入根 discovery，无需另行运行专项；覆盖检查点终态回收/开放保留、预演/幂等、恢复/并行/薪资/发送等合同，以及 Inbox verify/reply 会话级手动回复（旧目标不可见/连续入站/连续多次人工回复/unknown 不重放）、完整会话已记录自动出站识别与真正未记录外部人工出站保护、顶部结构 XML 复用与 unknown 回退、打开/采集同帧复用、回复/返回/列表读取证据复用和隐私不进状态/检查点的合成回归。；另覆盖顶部入口 unknown 原子收敛与未读暂停/失败 operation 终态审计，以及未读采集 needs_review 持久写入 pending `unread_review` 与审核项幂等创建/脱敏/单次关闭回归。
- `support/`：共享假设备、XML 与工厂（__init__.py/fakes.py/xml.py/factories.py），只组织合成输入。
- `replay/`：catalog/构建器/默认只读 ReplayDevice/预筛与四域回放；`sequence.py` 提供独立版本的帧序列加载与分类写签名转移，`sequence_fixtures.py` 默认提供九帧（可按图预演扩充）及严格 dialog 合成帧/临时 catalog helper。显式启用虚拟模式才推进内存帧，`test_catalog.py`、`test_device_replay.py` 与 `test_unread_graph_replay.py` 含不依赖 data 的序列机制和未读图 target/批量合成预演；后者覆盖顶部三动作顺序与授权、五种顶部动作记录全 performed 时零帧零模型直达回复、unknown 续跑不重放、拒绝删除 B4 三态与身份歧义，以及既有批量筛选/扫描/回复。`test_candidates_replay.py` 的 `DialogCandidateReplayTests` 2 方法（模块共 6 方法）用自包含严格 dialog 合成帧（本地严格 dialog 帧可用时同时断言）校验候选 `candidate_id`/四元 bounds/`ambiguous` 与缺失、歧义、无候选、弹窗范围边界，不因缺本机语料 skip；无本机语料时其他 corpus 回放用例仍按设计 skip。代码长期提交，真实语料/catalog 留本机忽略目录。严格帧标签须保留，缺语料或 catalog 不可用时 corpus 用例 skip、不计覆盖通过，合成 dialog 用例不 skip；详见其 AGENTS.md。
- `testdata/`：长期纯合成黄金数据及 AGENTS.md/CLAUDE.md；hr_reply_golden.json 覆盖意图/待办/披露/证据，resume_profile_golden.json 覆盖简历板块/排序/handling/transfer/转义，market_golden.json 覆盖 20 个 JD 抽取、6 份画像映射与生产聚合管线评测，可选字段仅依据 JD 明示事实，role_family 不参与评分。人物、机构、项目、奖项、数值和时间均须虚构。
- `test_market/`：Job Supervisor 市场分析及评测测试，覆盖只读语料、taxonomy、fake transport 受限 LLM 抽取、确定性聚合/报告与 `market analyze` 合成端到端；含抽取及画像映射缓存命中/刷新/失效、映射失败保全、映射重试、来源标记、报告事实主题及黄金集评分（显式可选字段、允许值、标签诊断与门槛）。使用纯合成数据和临时路径，不访问真实 `data/` 或真实模型；目录索引见 `test_market/AGENTS.md`。
- `AGENTS.md`：本目录职责、文件索引、约束与验证入口。
- `CLAUDE.md`：仅通过 @AGENTS.md 转引本指南。

## 现行验证合同

- 删除/发送回归必须验证业务结果、动作次数与持久化审计；unknown 或可能生效不得重放，失败不删后续条，确认只点一次，不得为全绿削弱这些断言。
- 会话身份为公司+联系人、缺公司依次为联系人+职位、联系人+预览 SHA-256（有公司时职位不参与）；淘汰会话 ID 不参与。send_text 默认身份校验与显式 verify_identity=False 都保留机械发送核验；新职位以详情/聊天实读字段为准，测试不得恢复已经淘汰的展示字段比对。
- XML 全文明确时零输入视觉调用；歧义救援通过才允许点击前预留及单次发送，拒绝零发送。已答断点 superseded、身份不可判定 not_performed；图状态/检查点不得包含聊天正文、草稿、截图字节或设备对象。
- 薪资/附件/联系方式固定回复仍保留披露、数字、长度及混合受保护原因边界；固定确认句按顶部授权生成，无需动作 performed，不得保留旧“必须 performed”的期待。disclosure unknown 按未披露追加声明；默认披露与固定招呼明确“求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能）”并含项目实现链接 `https://github.com/bin448482/job-agent`，用户自定义披露原样保留，legacy Mapping 兜底使用新默认句；披露句内链接数字不计入确认语正文的禁数字边界。
- 正式 response_mode 仅 draft/none/human_review/intent_and_todo_only；decision_pending 只能作黄金集策略注记。候选人拒绝同时锚定目标入站及拒绝出站；未配置档期事实不可作为可答输入。

## 验证方式与限制

在仓库根运行 `python -m unittest discover -s tests -q` 一个入口即可覆盖全部测试（含 `tests/test_workflows/` 与 `tests/test_database/`，本地与 CI 同一入口），无需另跑工作流专项。独立模块可用 `python -m unittest tests.test_llm_resume_html -v` 等定向入口。历史方法数、参数场景数、实机观察和回放帧规模仅留本机忽略归档，均不是当前测试计数或整体验收结论。

2026-12-24 auto review 时间格式回归（离线合成）：`tests/test_cli/test_auto.py` 新增 `test_auto_run_review_timestamps_stay_local_iso_across_rounds`，`tests/test_workflows/test_workflows.py` 新增 `test_record_run_review_writes_local_iso_operation_timestamps`，均在 `operation_records.created_at` 为旧 `CURRENT_TIMESTAMP` 默认值的临时库上保留既有 ISO 行并多轮写入审核操作/决定（含幂等重复），验证 `operation_records.started_at`/`ended_at`/`created_at`、审核决定 `created_at`/`updated_at` 与内嵌 `created_at` 均为本地 +08:00 ISO，`validate_schema_report` 通过且 `operation_records` 无 legacy 空格格式。仅临时 SQLite 与合成结果，未操作设备/模型/正式库。

2026-12-24 Inbox 顶部动作产物识别回归（离线合成）：`tests/test_workflows/test_inbox_reply_flow.py` 扩展覆盖已记录自动 holding + 已审计 resume/wechat/phone 顶部动作产物时手动回复正常发送、外部人工文本仍 `answered_external`/superseded（锚点后与锚点前超额）、仅顶部动作无 holding 的同钟点/同文/卡片产物与异钟点外部拒绝、同文产物不干扰发送后新出站证据，以及旧待办已 superseded 无 pending 时仍会话级发送；`tests/test_workflows/test_workflows.py` 扩展 `InboxVerifyTailProofTests` 覆盖顶部产物归属、外部文本保护、旧动作与钟点冲突；`tests/test_database/test_database.py` 新增 `recorded_top_action_context` 查询回归；`tests/test_boss_messages.py` 新增卡片容器含 `tv_content_text` 仍为 `CARD` 的解析回归。仅临时 SQLite/合成 XML/替身，未实机。

2026-12-24 auto 未读未完成优先级回归（离线合成）：`tests/test_cli/test_auto.py` 扩展 5 方法，覆盖未读 `partial/list_coverage_unproven` 保持 `unread_pending` 优先续跑、持续 partial 达到重试上限后 `unread_incomplete` halted 停机且不执行 cleanup delete/new_jobs、各 partial/blocked 非完成结果均有界保持优先、结果归类与 `auto run` halted/journal 脱敏审计；`tests/test_workflows/test_workflows.py` 扩展 operation 终态回归，覆盖 partial/list_coverage_unproven 与复用 paused operation 的 `ended_at`/`final_status`/`final_reason` 及脱敏 `coverage_unproven`/`observed_viewports` 字段。仅假执行器/内存 SQLite，未实机。

2026-12-23 Inbox 发送前只读核对与显式未发出收敛（离线实施，未实机）：`test_inbox_reply_flow.py` 扩展/新增覆盖发送前 `freshness_only=True` 单次读当前聊天且零滚动/导航、显式确认未发出收敛 unknown 后重试发送成功、确认时记录手机残留草稿哈希后同文续发仅点击一次/不同原文清空替换/草稿哈希不符保持 `draft_present` 零触碰、发现出站/核对未通过/缺证据/未确认/非 unknown 拒绝且保持阻断；`test_workflows.py` 的 `InboxReplyRecordTests`/`KnownAutoDraftTests` 新增跨 operation 收敛、幂等、拒绝证据缺口与非 unknown 记录、重试预留及确认未发出草稿哈希仅在显式收敛后列出且后续 performed 排除；`test_boss_messages.py` 新增草稿哈希读取与发送观察预算耗尽仍只点击一次返回 unknown；`test_cli/test_workflow.py` 新增 `inbox reconcile-reply` 缺确认拒绝与正式 CLI 收敛后重试接线。仅临时库/合成 XML/替身，未操作真实手机或正式库。

合成 ADB/XML/mock 和回放全绿不能替代手机实机验收。新职位/未读/清理整体实机验收仍未完成；真实删除和底部 30 天以外历史未证明。只读回放、缺失语料 skip 和业务实机范围须分别报告，不把历史失败/通过数当当前结论。

序列机制定向命令：`python -m unittest tests.replay.test_catalog.SequenceLoaderTests tests.replay.test_device_replay.VirtualReplayDeviceTests -v`；未读图预演命令：`python -m unittest tests.replay.test_unread_graph_replay -v`；回放子集门禁：`python scripts/replay_gate.py`。新增检查不因缺语料 skip；写操作只推进替身的内存帧，业务记录与 checkpoint 位于测试临时目录，不调用 ADB、网络或正式数据库。阶段 4 覆盖 target/批量与顶部三动作、拒绝删除：动作状态与计数、unknown 续跑、授权关闭、唯一/歧义身份定位及本地记录保留均有断言。真实语料、真实模型、实机以及真实发送/删除仍未覆盖，纯合成回放不构成验收。

## 工作流测试约定与同步维护

- 工作流开发期可执行单元检查只用临时本地文件，不加入仓库；既有检查目录在索引中如实列出，不授权新增长期工作流检查。
- 纯合成且不含真实聊天、个人资料、凭据或 data/ 内容的长期 HR 黄金数据可在 testdata/ 提交，这是临时检查规则的精确例外；可执行工作流检查仍不得提交。
- replay/ 属于长期测试代码例外，有独立指南；语料/catalog 不得提交，缺失显式 skip，回放通过不构成实机验收。
- 新增、删除、改名、移动测试或调整覆盖合同，必须同步本索引及根 AGENTS.md，维护对应子目录索引；变更报告区分方法数/参数场景数，说明新增/修改/删除原因和实际结果。
