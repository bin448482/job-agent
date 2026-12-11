2026-12-11 未读时延 A/B/C/D/E/G：工作流专项新增 4 方法、14 参数场景并更新既有行为期待，见 test_workflows/AGENTS.md。`test_boss_messages.py` 新增 1 方法验证零参钩子救回 XML 歧义、预留回调先于唯一发送点击且出站增量为 1；更新 2 个既有方法：正常精确输入不调视觉，歧义审核拒绝仍零发送。未删除方法或新增 skip，未修改 skip_top_actions 相关测试方法及断言。全量 624 方法（576 执行通过、48 既有缺语料 skip），工作流专项 173 方法通过；skip 不计覆盖通过，未实机。

# tests/ 目录指南

2026-12-11 数据库时间/待办回归：`test_database.py` 新增 4 方法，验证模型与 schema 默认时间均为 `+08:00`、旧库默认值下 `insert_model` 仍显式写 `+08:00`、迁移时间函数把空格/UTC 格式统一为 `+08:00`、以及 pending 待办在出现更新入站后仍进入 `needs_review`。工作流侧另新增旧 observed 键复用与开聊消息键前缀回归。仅合成验证，未操作真实库或设备。

2026-12-11 完整批量与模型 UA 回归：`test_llm_recovery.py` 新增请求头 User-Agent 测试，`test_boss_navigation.py` 新增简历系统提示完成判定测试，`test_workflows.py` 新增结构读取跳过重复简历点击、点击后系统提示计为 performed 测试。真实批量结果见实施计划；仓库全量含既有回放语料测试时有一项与本轮无关的 `test_catalog_reports_no_strict_frames` 失败。

2026-12-11 顶部入口与事实校验回归：`test_workflows.py` 新增 `ExchangeEntryTests` 3 方法（点击生效只记一次 performed、点击丢失补点一次、两次仍可操作记 unknown 一次）和 `FactGroundingTests` 2 方法（允许复述会话内项目名、事实与会话外的实体及事实外数字仍拒绝），`UnreadReplyEntryTests` 新增 3 方法覆盖目标模式非列表页导航，`VisualParallelWiringTests` 新增 2 方法覆盖最终联合确认的结构优先与未记录简历回退视觉；`test_boss_navigation.py` 新增顶部标签视觉顺序分类与交换确认框识别各 1 方法（含「查看微信」「查看电话」done），`test_boss_messages.py` 既有分类用例改用真实“电话、微信、简历”顺序。未实机验证。

2026-12-11 目标模式恢复回归新增 4 个测试方法、8 个场景：工作流覆盖采集成功后清除旧恢复状态并继续三路审核、审核 hold 暂停、无副作用设备恢复与 unknown/身份/busy 拒绝，CLI 覆盖恢复字段投影脱敏。既有方法扩展真实检查点续跑及 sent/not_found/异常的字段默认值；复用现有测试类和内存/临时库，无新增文件或删除断言。未实机验证。

2026-12-10 更新纯合成 `hr_reply_golden.json` 的 disclosure unknown 案例：预期草稿并要求末尾披露句，不得含数字。

视觉注册表回归覆盖简历确认阶段和请求中观察。

## 目录职责

承载 BOSS 业务动作、CLI、配置、doctor 与 LLM 合同的标准库 unittest。actions/device 的独立设备原语测试已按项目决定移除；设备相关动作仍由 BOSS、CLI 与 doctor 测试覆盖其业务集成行为。

## 当前结构

- `test_llm_visual_review.py` 覆盖逐帧视觉审核、输入任务和业务数据、控件绑定、观察校验与动作路由。
- `test_llm_resume_html.py`：纯合成画像的单文件 HTML 简历合同，覆盖固定板块顺序、order 稳定排序/None 兜底、未指定板块归 other、受限和指针事实排除、空板块省略、topic/text 转义、无外部引用、确定性/输入不变及虚构画像模板加载。目标命令：`python -m unittest tests.test_llm_resume_html -v`；不读取本机真实画像，不替代浏览器打印或 ATS 实测。
- `test_llm_resume_import.py`：标题合同 Markdown 解析为全待确认候选的合成合同（板块映射优先级、稳定 ID、续行、联系方式拒绝、500 条上限）。目标命令：`python -m unittest tests.test_llm_resume_import -v`。
- `test_llm_profile_extract.py`：人工答复候选抽取适配器合同（数字溯源过滤、文本去重、错误透传、无效输出稳定码）。目标命令：`python -m unittest tests.test_llm_profile_extract -v`。
- `testdata/resume_profile_golden.json`：简历渲染的纯合成黄金画像与最小板块预期，覆盖七板块、显式/隐式 other、order 和 None 排序、三种 handling、指针、transfer、HTML 特殊字符及空奖项板块；其中人物、机构、项目、奖项、数字与时间均为虚构。
- `test_llm_resume_html.py` 另检查 `skills/resume-interview/SKILL.md` 的 YAML 前言必需字段、三入口及唯一画像/确认后可答规则；仅使用标准库文本断言，不调用模型。

- `test_boss_navigation.py`：B0 页面识别、推荐/主页/详情/聊天/外部启动的真实通知路线、合成 UI 正文不回传、BOSS action trace 与父子设备操作关联；恢复取证/单次弹窗确认覆盖已知确认标签、关闭语义、通用确定/删除文案拒绝、同 ID/bounds 语义变化、弹窗底层同名按钮排除、歧义/陈旧/多控件零点、点击后读取失败 unknown；内嵌卡子树保持 CHAT、卡片按钮非弹窗候选、真实外层弹窗仍 DIALOG，以及聊天顶部精确标签/同边界祖先和独立交换栏按钮整块边界定位与歧义拒绝。
- `test_boss_cleanup.py`：B4 会话删除动作离线回归——唯一目标成功（长按一次、删除消息一次、确认删除一次、目标消失且邻近锚点仍在）、目标缺失/重复身份/身份字段不足零点、浮层缺删除项/多项、确认框标题/正文/联系人/取消按钮/重复删除按钮不符均零点、删除后目标仍在/页面跳变/重读失败/邻居锚点缺失返回 `effect_may_have_occurred=True` 的 unknown；断言零点击与 `confirm_clicks≤1`、不重试。2026-12-09 新增浮层独占 UI 回归：合成“长按后列表行节点消失、只剩浮层选项”的 XML 仍靠长按前行矩形绑定目标并成功进入确认框；浮层几何不符（横向不含长按点 x）`menu_identity_mismatch` 零点；浮层缺项/多项/读取失败无副作用时按一次 `BACK` 关闭并重读列表确认目标仍在，返回对应 `not_performed`；关闭后目标行已不在则 `menu_close_unconfirmed`；确认框联系人不符仍拒绝。2026-12-09 修正并扩充实机层级几何回归：真实 XML 是 `<hierarchy>` 无 bounds、首个 `FrameLayout` 带外框、内嵌重复 `FrameLayout`/`ll_list`/`cl_item` 与内缩 `tv_text`；目标行 `[0,615][1080,825]`、press_x=540、外框 `[540,825][955,1101]`、`cl_item` 左边界 557，验证按“两菜单项共同祖先里离 hierarchy 最近且带 bounds 的节点”定位外框（读根 bounds 恒 None、旧并集做法 17px 假阴性）仍走到确认框并成功删除、点击中心来自 `cl_item`；`menu_identity_mismatch` 参数化负例扩为横向偏离/纵向过远/外框本身全屏/全屏 `FrameLayout` 祖先/选项越出外框/共同祖先全部缺 bounds 六种，均零点并一次 `BACK`，不执行确认。2026-12-09 新增 overlay-only UNKNOWN 回归：只含弹出层节点、无列表行/筛选的实机形状 hierarchy 经通用 classifier 判 `UNKNOWN`，在同 `package` 同 `Activity` 且唯一 pin/delete 与 surface 几何通过时仍进入同联系人确认框并成功删除（`result.menu.page.kind == UNKNOWN`）；长按前后 Activity 不一致时 `menu_identity_mismatch` 零点并一次 `BACK`，前台包不同时收敛为 `not_performed/menu_close_unconfirmed` 且不按 `BACK`；UNKNOWN 下几何横向偏离/纵向过远/缺删除项/多项删除分别 `menu_identity_mismatch`/`menu_unavailable`/`menu_ambiguous` 零点并一次 `BACK`。2026-12-09 新增 BOSS 专有删除确认框回归（24→31 方法）：fixture 改为 hierarchy 包装 → FrameLayout/LinearLayout/`cl_container` → `tv_title`/RecyclerView 包裹的 `tv_content`/`btn_container_view` › `ll_buttons` › 取消/删除按钮，并断言通用 `_classify_ui` 判 `UNKNOWN`；正例在浮层独占 UNKNOWN 后开确认框、同包同 Activity、精确联系人“张三”且唯一按钮时只点唯一删除、后续目标消失+邻居保留 `deleted` 且 `result.confirmation.page.kind == UNKNOWN`、不 BACK；负例覆盖正文点名李四/张三丰/两条拼接、重复 title/content/取消/删除、删除按钮在按钮栏外、`cl_container` 铺满整屏、Activity 改变、包改变、无 `cl_container`/`ll_buttons` 的通用 UNKNOWN 页均 0 次确认点击且不删除；既有标准 `PageKind.DIALOG` 路径仍断言 `confirmation.page.kind == DIALOG` 并成功删除。全部使用合成坐标，不含真实截图/XML/身份。
- `test_boss_jobs.py`：B1职位视口字段、来源、方向滚动、身份重定位、partial详情、点击区域贴边、刷新候选变化、详情与列表展示字段差异不再拦截打开（以详情实读为准，2026-12-10 起）、人才经纪人角色与“客户公司：”标签归一、代理机构标题不冒充客户公司、可选同次点击取证及总预算。
- `test_boss_messages.py`：B2真实新职位确认、既有会话口径、发送前基线/旧消息状态/发送失败与发送中/恢复预算、发送前审核 hold 时零点发送；B3筛选面板/应用/单次恢复、配对截图/XML、角标红像素证据及失败unknown、RecyclerView行范围、系统通知、身份歧义、滚动进展/边界、消息视口和共享facade trace。聊天页缺少列表稳定 ID 时，覆盖联系人/公司/职位完整匹配才接受、职位不匹配仍拒绝的回退合同。2026-12-09 新增发送前身份核对口径回归：`send_text(verify_identity=False)` 的未读回复在联系人/公司/职位与列表全部不同时仍 `performed` 且新增 1 条出站；默认口径联系人不同仍 `identity_mismatch` 且零点击零输入。2026-12-09 另新增两个 B2 发送用例：真机占位“回复消息”不再误报 `draft_present`（含同字样的真实草稿仍拒绝、零点击零输入），以及无稳定 ID 且同屏多出非出站行时按“全文完全一致 + 输入框已清空 + 尾部可见”兜底判 `performed`，输入框未清空保持 `unknown` 不计数；两用例在移除对应修正后各自失败。另含新职位会话回归——详情与列表、聊天与详情展示字段不同均不再拦截沟通/发送（2026-12-10 起），以及会话列表时间文本（含 `星期X`）写入 `timestamp_text` 的读取回归。2026-12-08 新增真机行结构回归：空 `badge_view` 无小角标子控件时完整行保持 `unread=unknown`（`badge_subcontrol_unavailable`），外发预览回执 `[已读]`/`[送达]` 不证明我方已读、红色头像与越出视口/缺图行均不判读，逐行清理候选保持 `unread_unknown`。2026-12-09 新增滚动筛选来源回归：注入 `_conversation_filter_source="read"` 后 `scroll_conversations` 返回页 `filter_source=="read"` 且 `filter_active is True`；未注入时沿用 `existing_filter` 不再伪造已读来源。2026-12-09 新增筛选面板等待回归：合成时钟推进下，容器展开但目标选项未渲染时继续轮询、第三次读取出现目标选项后成功（覆盖旧判据会在容器出现时误判的缺陷）；面板展开但目标选项始终缺失时报 `filter_option_unavailable`、仅点击筛选入口一次且零选项点击；每次读取推进约 3 秒时仍能在窗口内完成第二次读取；0.1 秒预算下轮询睡眠不超过剩余预算。2026-12-09 新增筛选面板偶发未打开的补点回归：第一次点击窗口内无面板、重读仍为“筛选”时补点一次并在第二次出现目标选项后成功；两次点击都无面板/目标选项时失败且断言 `parameters` 脱敏摘要（`panel_container`/`node_count`/`has_target_option`/`attempts`）与 trace 的 `filter_diagnostics` 事件、选项零点击；首次窗口耗尽总预算时不再补点、睡眠不越界。2026-12-09 新增筛选失败收尾与恢复退避回归：点“确定”前失败（目标选项缺失）时按一次 `BACK` 关闭面板并回到未筛选列表、已点“确定”后失败不按 `BACK`；恢复时取消控件被面板遮挡先 `BACK` 再重读并成功取消、两次重读仍缺失稳定报 `filter_cancel_control_unavailable`。2026-12-09 新增清理扫描提速回归：`scroll_conversations(before=...)` 复用当前屏时滚动前零截图读取（未传 before 仍读取 2 次），且 changed/overlap/filter_source 与重新读取一致；无唯一 badge overlay 行不解码像素仍产出 `badge_subcontrol_unavailable`；损坏 PNG 仍在列表解析阶段收敛为 `screenshot_invalid`；逐行 unfilter 才发现的非法行过滤器在 `_visual_badge` 收敛为 `screenshot_invalid` 而不抛出。2026-12-09 新增有界快速滚动回归：`swipe_count=3` 连续 3 次手势只读一个最终视口（截图读取 1 次、结果为最后视口），且 `0/5/True/1.5/"2"/None` 等非法次数在零手势时以 `ValueError` 拒绝，facade 默认值透传断言同步更新。
- `test_config.py`：.env 解析、默认值、覆盖值、非法键/值报错、可选 grader 键兼容，以及同名系统环境变量被忽略的约定；含 `MESSAGE_CLEANUP_DAYS` 默认值、覆盖值及 `0`/负数/小数/布尔/空值/带单位拒绝。
- `test_llm_recovery.py`：UI 异常恢复合同的严格字段/枚举/候选绑定、有界请求、纯文本请求兼容、PNG `image_url` 多模态组成，以及非法/超限图像在传输前被拒绝。 另含 new-jobs CLI 同次点击取证检查。
- `test_monitor.py`：通用监控层与 `doctor monitor` 的合成回归——事件写入/解析与敏感字段丢弃、并发写不丢行、日志写入失败不影响业务、并行分支耗时分布与重叠识别（含 p50/p95）、停止哨兵触发/不触发与收尾节点豁免、`request_json` 的 `observer` 成功/超时/抛错路径，以及 `doctor monitor` 文本/JSON 脱敏输出、跨两个工作流（new_jobs/message_cleanup）的 `--latest` 选择与 `--stop-request`。另含工作流分派可观测性回归（`DispatchObservationTests`）：开始提示 `--latest`、结束按结果 JSON 的 `operation_id` 精确提示且 journal 文件名与之相同、stdout 捕获后仍为单行 JSON 并保留 `operation_id`、`--quiet` 抑制开始与结束提示、`--monitor` 打印脱敏事件并保持退出码、`--quiet` 与 `--monitor` 同给时静默提示但仍流式、journal 读取失败不改变结果、monitor 输出无正文/姓名/路径；并断言开始提示为两行中文（“监控：请另开一个 CLI 终端运行：”与缩进命令）且引导句只出现一次、无旧 `monitor: ` 前缀；`_monitor_hint` 返回引导句加缩进命令两行。另含 `MonitorDisplayDetailTests`：清理类事件序列下无 node 事件时 `current_stage` 回退为 `scan.screen count=N`、recent steps 带 `reason`/`count`、`reason_distribution` 按 `(event,status,reason)` 计数正确、`elapsed_ms`/`last_event_age_ms` 存在，节点类运行 stage 仍取节点名；JSON 报告的 `elapsed_ms`（已结束用 `run.end.duration_ms`）、`reason_distribution` 与每步 `reason`/`count` 字段稳定。`SummaryContractTests`、`UnifiedDiagnosisTests` 与 `WorkflowBusinessSummaryTests` 覆盖 summary 白名单/归一、四工作流归约及五段文本顺序；2026-12-10 `python -m unittest tests.test_monitor -v` 实跑 50 tests 通过。
- `test_cli/`：CLI 参数解析、命令路由与集成（`test_main.py`、`test_workflow.py` 等）；含消息清理合同——时间/截止/身份/候选纯函数、CLI 脱敏输出、参数与其他工作流选项隔离、`--dry-run`/`--delete` 互斥与缺省 `mode_required`、`--delete` 用于其他工作流返回 `delete_unsupported`，以及正式删除批次的合成回归（内存 SQLite + 假动作）：清除既有筛选（无筛选零点击、已有筛选一次点击并核验、未知/取消失败零预留删除、READ 筛选恒不应用、结束保持未筛选）、批量归位最旧端（显式底部标记后单遍向新删除、未证底部/无进展/预算耗尽零删除）、从最旧端逐屏定位主循环（视口内删除后位移继续、跨屏继续、无候选滚屏、显式顶部才 complete、无顶部标记报 `top_not_verified`、断档即停）、先审计后删除、`not_performed` 停止、`unknown` 停止且不删第二条、筛选被重新激活/状态未知停止、超期 unread HR 删除而近期/未知时间/系统/身份不完整或歧义保留、预算耗尽保留已删计数、证据相对引用、脱敏与退出码。监控接入回归把 `workflows.monitor.default_monitor_root` 隔离到临时目录并断言：候选级事件 `candidate`→`reserve`→`delete.start`→`delete.result` 顺序、`unknown` 停止仍写 `delete.result`、停止哨兵在两条删除之间命中后第二条不派发且发 `guard.stop`、事件写入抛错不改变删除结果，以及事件不含姓名/公司/职位/预览/本机路径。直接运行 dry-run 分页去重检查作为本机临时 unittest 维护。

- `test_doctor/`：doctor 数据类、独立 ADB 诊断复用只读合同及运行期故障分类；目录索引见 tests/test_doctor/AGENTS.md。
- `replay/`：回放语料测试目录，阶段 0 已实施（catalog 模型与 loader、三类 producer 的离线构建器、合成回归）；语料与 catalog 只留本机忽略目录，缺语料显式 skip，回放全绿不等于实机验收。目录索引见 tests/replay/AGENTS.md。
- `test_replay_gate.py`：回放门禁的纯逻辑测试——暂存文件相关性判定、unittest 输出摘要解析、钩子内容与卸载保护；不跑子进程、不碰真实 hooks。
- `testdata/hr_reply_golden.json`：长期维护的纯合成 HR 意图黄金数据；不含真实聊天、个人资料、凭据或 `data/` 内容。四例曾写入的 `decision_pending` 从 `expected.response_mode` 移除，保留为案例策略注记，不属于生产模式枚举；候选人拒绝需同时锚定目标入站和拒绝出站消息，未配置档期事实不得作为可答画像输入；2026-12-06 组合面试/薪资案例按各自事实边界核对并列出两个缺失事实键，此数据是工作流临时检查规则的精确例外，不是通过结论。
- `AGENTS.md`：本目录索引。
- `CLAUDE.md`：仅转引本文件。
- `testdata/AGENTS.md`：长期纯合成测试数据目录索引与隐私约束。

## 验证方式

在仓库根目录运行 `python -m unittest discover -s tests -v`；测试使用合成 ADB 输出，不代替实际手机验证。

## 已知限制

2026-12-11 回放语料库阶段 0 合并后，根 discovery 523 项通过；阶段 1 四域（识页、职位列表/详情、会话列表/聊天、筛选/清理候选）合并后 537 项通过、5 项 `zero_strict_fixture` skip；阶段 2 只读 `ReplayDevice` 合并后 548 项通过、6 项 skip；M4 把 17 个既有 BOSS 测试方法迁到真实帧后 555 项通过、5 项 skip；预筛续批与去重能力补齐后 567 项通过、5 项 skip；标签保留修复与补录帧严格断言合并后 588 项通过、1 项 skip；第二批补录（详情/聊天）与 `page_kind` 映射修正后 593 项通过、1 项 skip；全量预筛重跑与 package_only 支持合并后 606 项通过、1 项 skip。本机 catalog 实测 668 份 XML = 499 帧 + 169 未匹配（非三类 producer 模板的临时调试命名），解析失败 30，`page_type` 仅 messages 215 / other 284。视觉预筛已覆盖全部候选：214 帧曾升为 `llm_screened`（经 10 帧与 19 帧两轮抽检、均 0 错）并标记审计通过；随后一次 catalog 重建把这些标签冲回 inferred（模型判定未单独存档、不可恢复），已修构建器按 `frame_id` 保留标签白名单字段。P1 真机补录 18 帧经维护者分两批逐帧确认后为 `confirmed`（消息列表 10、聊天 3、职位详情 1、覆盖层/返回 4），五个读动作（inspect_page/read_job_list/read_conversation_list/read_conversation/capture_recovery_evidence）在严格帧上全部跑通，阶段 2 完成判据达成；同时修正 `page_kind` 的 `job_detail→detail` 映射。视觉预筛全量重跑后，233 帧三方一致并经 24 帧抽检（0 错）升为审计通过，严格帧合计 251（messages 220、detail 23、chat 3、other 5，其中 22 帧为 `package_only` 来源）。根 discovery 606 项通过、1 项 skip（缺通用 `page_type=dialog` 严格帧）。详见 `tests/replay/AGENTS.md`。

B0为14个方法、25个场景；B1为10个方法、17个场景；B3为16个方法、29个场景；B4 删除为 31 个方法、52 个场景（2026-12-09 BOSS 专有删除确认框兼容后）；设备原语为36个方法、79个场景；另有 CLI、doctor 与配置检查，其中消息清理删除批次 CLI/工作流为合成回归。该计数是历史基线；2026-12-05 本次修正后的全量结果见新职位批次实施计划第 14 节。2026-12-09 逐屏定位删除改造后全量 324 项通过；同日回复占位符与兜底发送核验修正后全量 326 项通过；同日清理批次接入监控事件与停止哨兵后全量 347 项通过（含新增 4 个监控/哨兵用例）；同日滚动筛选来源透传修正后全量 365 项通过（`test_boss_messages.py` 51 方法，含新增 2 个滚动筛选来源用例）；同日筛选面板等待修正后全量 368 项通过（`test_boss_messages.py` 54 方法，含新增 3 个面板轮询用例）；同日删除批次取消上滑到顶（平台上滑会清除“已读”筛选）后全量 372 项通过（含新增 4 个删除模式用例）。同日筛选面板等待窗口放大与判据修正后全量 376 项通过（`test_boss_messages.py` 55 方法，含 4 个面板轮询用例）。2026-12-09 筛选面板偶发未打开时补点一次后全量 379 项通过（`test_boss_messages.py` 58 方法，含首次无面板补点成功、两次无面板失败摘要与脱敏 trace、预算耗尽不越界 3 个新用例）。2026-12-09 筛选失败关面板/恢复退避与监控单前缀修正后全量 384 项通过（`test_boss_messages.py` 62 方法、`test_monitor.py` 24 方法）。2026-12-09 无窗口 adb 子进程修正后全量 388 项通过（`test_doctor/test_adb_check.py` 增至 15 方法，含设备传输与 doctor `_execute` 的 Windows `CREATE_NO_WINDOW` 及非 Windows 不带该参数 4 个新用例）。2026-12-05 已用真实手机完整跑通只读冒烟：导航、消息列表、筛选（全部/新招呼）、会话读取与滚动、职位列表滚动、JD 打开与详情读取；未验证真实发送与删除。2026-12-06 筛选流程按录屏材料离线重写，筛选面板选中态、结果应用、取消恢复及红像素角标回放由动作测试验证，未读工作流仍待实机阶段验收。消息清理删除批次仅经离线合成回归，真实删除未实机验收。2026-12-09 清理扫描提速（截图惰性解码与滚动复用当前屏）后全量 392 项通过（`test_boss_messages.py` 66 方法，含新增 4 个回归：before 复用零重读、无 overlay 不解码、损坏 PNG 与非法过滤器收敛）。2026-12-09 B4 新增 BOSS 专有删除确认框兼容后 `tests.test_boss_cleanup` 31 方法、全量 407 项通过；本轮未操作手机、未连接真实库、未调用 LLM。2026-12-09 消息清理改为清除筛选、快速归位最旧端、单遍删除后 `tests.test_boss_messages` 68 方法、删除工作流合成回归 26 方法、全量 412 项通过；未操作手机、未连接真实库、未执行真实删除。

## 工作流测试约定

- 工作流开发期的单元测试作为临时本地文件，不加入本目录，也不提交到仓库。
- 纯合成且不含真实聊天、个人资料、凭据或 `data/` 内容的长期 HR 回复黄金数据，允许保存在 `testdata/` 并提交；可执行的工作流检查仍须作为临时本地文件，不得提交。
- `tests/replay/`（回放语料测试，按 `docs/job-agent_回放语料库_实施计划.md` 在阶段 0 建立）属于长期提交的测试代码，不适用上面“临时本地文件”约定，并有独立的 `AGENTS.md`。回放语料与 catalog 只留本机忽略目录、不得提交；语料缺失时按 skip 报告，skip 不算覆盖通过；回放全绿也不构成任何工作流实机验收结论。
- 工作流是否通过以实机验证为准；临时测试和离线检查不能替代实机结论。

## 同步维护要求

新增、删除或移动测试文件时同步更新本索引及根目录 `AGENTS.md`。

2026-12-10 会话身份合同同步：更新 `test_boss_messages.py` 的预览哈希、XML 会话 ID 忽略、公司/联系人冲突和职位不参与身份的既有场景；更新 `test_boss_cleanup.py` 既有 fixture，使删除按公司+联系人定位、身份不足邻行缺预览。清理工作流 fixture 以不同联系人区分会话，删除调用与审计键断言按统一身份更新；记录层既有方法改为验证缺公司时同预览复用、预览/联系人变化区分，不再期待随机会话键。无新增测试方法或测试文件，尚未运行测试；CLI 目录索引补充见 `test_cli/AGENTS.md`。

2026-12-11 `unread-reply` 回归更新：CLI 覆盖图调用使用关键字 `ctx` 及启动异常仅暴露异常类名；工作流合成用例覆盖目标图启动、附件/联系方式确认仅在动作 `performed` 后覆盖单一人工原因、薪资混合原因保持人工，以及固定句数字/长度/披露兜底。仅离线验证，未实机。
