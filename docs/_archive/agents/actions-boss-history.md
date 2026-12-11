# actions/boss/AGENTS.md 历史原文

来源：`actions/boss/AGENTS.md`。以下为正文精简时被删除或替换区间的逐字原文（含原空行及旧合同），按原行号顺序保存；章节整体重整时包含旧索引/模板。现行规则以来源正文为准，旧记录不构成执行授权或当前验收结论。

## 来源行 1–2：（文件开头）

2026-12-11 输入框按需视觉救援（离线，未实机）：`messages.send_text` 在 XML 全文明确时跳过 `before_send()`；读回不一致、占位或输入字段无法唯一确认时才调用该零参钩子，True 可救回继续，False 返回 input_review_rejected 且零发送点击，无钩子仍 input_text_unconfirmed。新增可选 `on_input_verified()` 在 XML 或救援通过后、发送点击前供上层记预留，False 同样阻止点击；facade `actions.py` 透传。没有增加重试；身份核验、一次发送点击、发送后输入消费和唯一新增出站确认、输入法恢复保持。正常/拒绝/救回均用假设备回归，未操作手机或真实模型。


## 来源行 4–13：# actions/boss/ 目录指南


2026-12-11 列表入口读取复用（离线完成，未实机）：`BossActions.read_page_snapshot(*, timeout_s)` 复用 `navigation._read_page`，返回 `(PageState, XML | None)`，只做原有前台/XML 读取；`inspect_page` 签名与行为不变。`open_messages(..., before=None)` 仅在快照包为 BOSS、XML 非空且一次 `get_foreground_app` 核对当前为 BOSS 同 Activity 时省略初始读页；证据缺失、前台不符或核对设备错误时回退原读取、启动及导航。`set_conversation_filter(..., before: ListPage | None = None)` 接收消息页且 XML 非空的列表，同样核对前台包和 Activity 后直接用 XML 定位筛选入口，否则回退原初读。面板轮询、选中/确定、应用后配对列表核验、页面/身份/错误原因及点击次数不变。新增动作层 4 个方法、20 个参数场景，覆盖只读快照、正文不进 trace、复用/回退及未确认筛选；全量 `python -m unittest discover -s tests -q` 571 方法（525 执行通过、46 项缺本机回放语料 skip），工作流专项 156 方法通过，`git diff --check` 无错。skip 不计覆盖通过，未新增 skip；未操作手机/ADB、真实模型、正式库或画像。

2026-12-11 聊天返回列表提速（离线，未实机）：`return_to("messages")` 在当前 CHAT 的同一次已读 XML 中定位唯一可见、启用、可点击且 bounds 有效的 `iv_back`，排除消息流/内嵌卡片子树及隐藏祖先；命中后只点中心一次，按原 `_read_after_effect(..., wait_s=2.0)` 新读页面，MESSAGES 立即返回。控件缺失/歧义/不可用或点击后仍为 CHAT 时回退 BACK，不二次头点击；其它页面沿用原列表导航/错误规则，读取失败保留可能副作用与设备操作 ID。`_back_until_changed` 可接收 `current_page/ui_xml`，`return_to` 传入当前快照，BACK 后仍按两秒窗口读取核验，未变时直接复用该新页继续，不再按键前重复读取；最多四次 BACK、预算、`navigation_not_confirmed`、`navigation_wrong_page` 与 unknown 不重放不变。`open_messages/open_jobs` 的正常单次 BACK 路径保留首次前台核对及三次读页。合成回归在既有导航测试文件新增 7 方法/34 场景，扩展 2 个既有方法；验证命令为 `python -m unittest discover -s tests -q` 与 `python -m unittest discover -s tests/test_workflows -q`。预计每次返回节省约 8–11 秒，待真机测量。

本轮返回导航验证：导航专项 55 方法（50 执行通过、5 项因缺本机回放语料 skip）；全量 567 方法（521 执行通过、46 项因缺本机回放语料 skip）；工作流专项 153 方法全部通过，`git diff --check` 无错误。skip 不算覆盖通过，未增加 skip。

2026-12-11 筛选恢复读取复用（离线完成，未实机）：`messages.restore_conversation_filter(..., before: ListPage[ConversationSummary] | None = None)` 在 before 为消息列表且 XML 非空时，用一次 `get_foreground_app` 核对 BOSS 包与同 Activity 后复用；证据缺失或前台不符回退完整列表读取。直接从 listing.ui_xml 定位唯一取消控件，仅 XML 缺失/损坏/控件不可用时回退读页与原 BACK 恢复。取消仍只点一次，点击后用 `include_screenshot=False` 新读列表确认 `filter_active is False`，保留 XML；原筛选保留、零点击已恢复和所有错误合同不变。`BossActions.restore_conversation_filter` 透传 `before=None`，`BossActions.read_conversation_list` 透传 `include_screenshot=True`，默认列表行为不变。动作回归新增 4 方法、14 参数场景，既有截图开关测试改经 facade 验证，两个遮挡恢复 fixture 同步读取时序；全量 559 方法通过（29 项本机语料缺失 skip）。验证命令 `python -m unittest discover -s tests -q`；收益待实机校准。

附件简历预览按专有标题、独立按钮栏和外层容器识别，确认前核对动作种类及唯一按钮。

## 来源行 17–17：## 目录职责

承载 BOSS 直聘业务动作；复用绑定的 `device` 公共接口，不实现任意 ADB、工作流引擎、模型决策或持久化业务库。导入路径为 `actions.boss`。

## 来源行 21–32：## 当前结构

- `__init__.py`：导出 B0/B1/B2/B3/B4 facade 类型、恢复证据类型、弹窗内候选/关闭语义函数、职位/会话数据、共享列表页和结构化错误。
- `types.py`：定义页面状态、动作错误、来源/目标枚举、恢复证据/候选/确认结果、B4 删除结果 `DeleteConversationResult`、B3 只读“定位消息”结果 `MessageLocation`、B3 只读“定位会话”结果 `ConversationLocation` 及B1/B3共享的泛型 `ListPage[T]`；列表页记录筛选生效状态与来源，并可携带原始 `ui_xml` 与成功配对的 `screenshot`（两者 `compare=False`/`repr=False`，不改变相等性、日志与既有字段语义）。`MessageLocation` 含 `status`、`page`、`message`（`Message | None`）、`matched_count`、脱敏短哈希 `target_key`，不含正文以外的隐私字段。`ConversationLocation` 含 `status`（`found|ambiguous|not_found|unsupported_page`）、`page`、`summary`（`ConversationSummary | None`，仅当前视口唯一命中时）、`matched_count`、`scans`（实际滚动次数）、`budget_exhausted`，不含聊天正文。
- `actions.py`：薄 `BossActions` facade；统一分配 BOSS operation ID、总预算和 trace，公开 B0/B1/B2/B3/B4 动作、会话筛选恢复及恢复取证/弹窗确认。
- `navigation.py`：保守页面识别、按当前 XML 定位列表入口、探测/打开新职位通知、共享截止时间与 trace 父子关联。`dialog_roots` 排除聊天消息流内嵌卡片子树后再识别真实弹窗；真实弹窗仍按 dialog 资源识别，另以 `is_exchange_confirmation`（唯一交换标题、唯一 `mExchangeText`、唯一可点击取消/确认）识别无 dialog 资源的交换微信/电话确认框并纳入弹窗根；内嵌卡里的同名 dialog 按钮不会把聊天页升级为 DIALOG。
- `shortcuts.py`：聊天顶部动作定位与单次点击。按精确可见标签和同边界可点击祖先，或 mTempExchangeLayout 中只含该标签的独立可点击按钮的整块边界定位并点击中心，适用于发简历/换微信/换电话，排除消息流同名卡片；`classify_top_entry_labels` 只按唯一精确 XML 标签返回 executable/requested/done，按真实工具栏视觉顺序“电话、微信、简历”配对，并把「查看微信」「查看电话」识别为 done；`resume_already_sent` 按聊天内明确的「对方已同意，您的附件简历已发送给对方」「附件简历已发送」「对方已查看了您的附件简历」系统行判断简历已完成（「附件简历请求已发送」不算）；缺失、重复、未知或 XML 错误时三项统一 unknown；确认/取消仍只接受真实弹窗内程序绑定控件。
- `cleanup.py`：B4 单会话删除。按 `ConversationRef` 在最新消息列表唯一重定位目标，长按行（约 850ms）弹出行内浮层，点击唯一锚定该行的“删除消息”项，在“温馨提示”确认框核对联系人后只点击一次“删除”，再重读列表核验对话框消失、目标行消失且删除前邻近锚点仍在；任一步不确定返回 unknown，绝不自动重试删除或二次点击（仅“打开菜单”的长按在页面仍是原列表、菜单完全未出现即无副作用时可同点重按一次，最多两次）。确认阶段标准 `PageKind.DIALOG` 按原流程；BOSS 专有删除确认框（`cl_container`+`tv_title=温馨提示`+`tv_content` 正文+`ll_buttons` 取消/删除，无 dialog 资源/class，通用判 `UNKNOWN`）由 B4 局部兼容解析 `_proprietary_confirmation_verdict` 严格识别：唯一容器/标题/正文、正文 `fullmatch` 精确点名目标联系人、全页唯一按钮栏内唯一取消/删除、标题/正文在 `cl_container` 内且按钮栏在容器内或紧邻其下方（实机布局按钮在独立 `btn_container_view/ll_buttons`，两者并集为有限尺寸外框）、前后 package/activity 完全一致，才点击唯一删除；不把全局 `UNKNOWN` 改成 `DIALOG`。候选资格（天数、未读/拒绝例外）不在此判定。
- `jobs.py`：B1职位列表/详情的当前视口读取、身份重定位和有限详情滚动；不声称完整JD。
- `messages.py`：B2 身份核验、沟通入口、文本发送与新增消息核验；B3筛选面板、结果应用/取消核验、列表截图与XML配对、未读角标判定、当前聊天视口读取及只读“定位消息” `locate_message`；提供筛选来源和滚动进展，不混淆HR意图。`locate_message(actions, *, ref=None, message_key=None, content=None, deadline, operation_id)` 只读当前聊天视口：必须是 `PageKind.CHAT`，`ref` 走既有 `_verify_chat_identity`，按 `message_key`（消息显式 ID）优先于 `content`（裁剪后完全相等，非子串）查找，唯一命中 `found`、多条 `ambiguous` 带 `matched_count`、缺失 `not_found`、空条件 `found` 且 `message=None`；不点击、不滚动、不猜坐标、不重读。列表级 `locate_conversation(actions, *, ref, deadline, operation_id)` 只读消息列表按 `matches_conversation_ref` 在当前视口及翻页中定位唯一会话行：当前页唯一命中 `found`、同页多行 `ambiguous` 带 `matched_count`、非消息页 `unsupported_page` 且不翻页、未命中 `not_found`；全程零点击/长按/输入，先 `up`（较新）后 `down`（较旧），到边界/无进展（`viewport_id` 重复或 `changed` 为假）/预算耗尽即止，预算不足返回 `not_found` 且 `budget_exhausted=True`；`scroll_conversations` 传入刚读到的 `before` 以免重复读取。列表读取在 `ListPage.ui_xml` 保留原始 XML，只有截图成功且尺寸配对时才在 `ListPage.screenshot` 携带字节；`parse_conversation_list(page, xml, *, screenshot=None, screenshot_issue=None, filter_source=None)` 复用同一解析器从已取得证据重建视口，不访问设备也不声称页面新鲜。 2026-12-10 读取优化（离线，未实机）：`read_conversation_list` 与内部 `_read_list_snapshot` 新增可选 `include_screenshot`（默认 `True`；`False` 跳过截图，未读视觉证据降级为 `screenshot_skipped`）；`open_conversation` 新增可选 `listing`（一次前台新鲜度核对后复用行身份/bounds，不再整页读取/截图）与点击后最多两次有界读页核验。列表跨屏查找和点击前重定位共用 matches_conversation_ref 核对身份字段。列表慢滑后记录相邻视口重叠条数及边界，`scroll_conversations` 可用 1–4 次有界批量手势只读最终视口快速归位；tv_foot 的近 30 天联系人提示是列表末端（当前可见约 30 天历史）证据，不证明更早历史已扫描。聊天读取保留文字气泡、内嵌附件请求卡及独立平台提示的可见顺序。
  消息列表在独立公司字段缺失时，支持从 `tv_position` 的“公司 | 职位”双字段格式读取两项；打开前仍在当前列表重定位唯一匹配行，打开后核验聊天身份。会话行时间文本（`timestamp_text`）保留平台原文，可识别 `HH:mm`、`刚刚`、`今天/昨天/前天`、`星期X/周X`、`M月D日` 与 `YYYY-MM-DD` 等显示形状；含义转换由 `workflows/boss/message_cleanup.py` 的保守纯函数完成，动作层不把显示文本伪造成已确认 `datetime`。
- `recovery.py`：为未读工作流恢复设计采集配对页面/XML/截图/候选证据，按唯一可复现且符合 `UiCandidateId` 的候选ID执行弹窗内单步“知道了”确认，并拒绝同身份同边界重叠候选。弹窗子树统一由 `navigation.dialog_roots` 提供，排除聊天消息内嵌卡片。
- `AGENTS.md`：本目录职责与文件索引。
- `CLAUDE.md`：仅通过 `@AGENTS.md` 引用本指南。

## 来源行 34–34：## 公共合同

## 公共合同

## 来源行 36–36：## 公共合同

2026-12-10 会话定位/打开的设备读取优化（离线合成回归，未实机验证）：针对 `unread-reply` 实机 `locate` 约 20–24 秒、`open` 约 15 秒的重复读取（整页读取+截图、打开重复读列表、点击后反复 `dump` 轮询），只优化动作层读取次数，不改身份、页面与唯一性合同。`read_conversation_list(..., include_screenshot: bool = True)` 与内部 `_read_list_snapshot(..., include_screenshot=True)` 增加可选开关：默认保持成对读取；`include_screenshot=False` 时跳过 `screenshot` 读取，`ListPage.screenshot` 为 `None`，未读视觉证据按既有“截图不可用”路径降级为 `screenshot_issue="screenshot_skipped"`（行 `unread_evidence="screenshot_skipped"`、`unread=None`），列表解析、行身份与筛选来源仍完整且不抛错。`open_conversation(actions, ref, *, deadline, operation_id, listing=None)` 新增可选 `listing`：传入时只做一次前台新鲜度核对（`foreground.package == boss_package`、`foreground.activity == listing.page.activity`、`listing.page.kind == MESSAGES` 同时成立），只读一次前台、不 `dump`、不截图；通过则复用其行身份与 `bounds` 直接定位并点击，不再整页读取/截图；不通过或未传时回退原 `_read_list_snapshot` 完整读取。点击后由新增 `_read_after_open_effect` 做有界核对：先等约 1.0 秒读一次，页面已变化（`PageState` 不同）立即返回；仍为原页面再等约 1.5 秒读一次，最多 2 次读取；两次仍未变化则交由既有 `navigation_not_confirmed` 错误路径并保留 `effect_may_have_occurred=True`，读取/超时错误码不变。点击次数仍只有一次，身份重定位、页面类型校验、唯一性判定与 unknown 不重放均不变。合成回归：`tests/test_boss_messages.py` 新增 4 个测试方法（含 3 个 subTest 场景），用假设备断言调用次数（`include_screenshot=False` 零 `screenshot` 且列表仍解析、未读降级；新鲜 `listing` 点击前无第二次整页读取、只点一次、不重复截图；`Activity` 变化回退完整读取；点击后首读即 CHAT 只读一次、MESSAGES→CHAT 读两次、两次仍 MESSAGES 走 `navigation_not_confirmed` 仅两次读）；`tests/test_boss_messages.py` 85 项、全量 488 项与 `tests/test_workflows` 102 项通过，`git diff --check` 无错。本轮未操作手机/ADB/真实模型/真实库，未实机验证。

## 来源行 38–38：## 公共合同

2026-12-10 输入框占位“和Ta聊一聊~”按空处理（离线，未实机验证）：`_input_value` 在 `editText_with_scrollbar` 的精确相等占位集合新增“和Ta聊一聊~”及全角变体“和Ta聊一聊～”（平台聊天输入框的真实占位原文），仍先 `strip` 后整段相等识别为空；包含该字样但另有内容的真实草稿返回原文并由 `draft_present` 拒绝，不放宽为子串匹配，也不清空真实草稿。离线扩展现有占位用例覆盖两种占位发送成功与“和Ta聊一聊~ 我在补充一句”等真实草稿零点击零输入；本轮未操作手机、未连接真实库。

## 来源行 40–40：## 公共合同

2026-12-10 删除列表与详情展示字段比对（用户决定，未实机复验）：BOSS 客户端内部以职位 ID 打开详情，但该 ID 不出现在 UIAutomator XML 中（`JobRef.stable_id` 从未被列表/详情解析器填充），两页展示字段的归一化并不等价——实机批次曾因招聘者角色后缀未剥离而在标题/公司一致时误判 `identity_mismatch` 整批暂停。现删除 B1 `_read_detail` 的 `expected_ref` 逐项比对（参数仅保留来源标记）与 B2 复用同一比对的 `_restore_detail_identity`，后者改为 `_restore_detail_fields`：仅向详情顶部滚动直至身份字段可见或视口不变，以详情实读字段为准返回，不再与列表字段比较。保留不变：点击前按最新 XML 唯一重定位并要求点击区域完整可见、详情页类型确认、详情滚动前后字段冲突 `identity_conflict`。复测又在聊天阶段出现同类误判（详情公司与聊天副标题公司互不包含，沟通已点击后报 `identity_mismatch` 并留 unknown 决定），故同日一并删除 `start_conversation` 的聊天展示字段比对（`_verify_chat_identity` 调用与职位/公司标签包含检查；仅保留职位/公司可由详情或列表解析、联系人可由聊天头或详情解析的可用性要求），新职位工作流发送改传 `verify_identity=False`；`send_text` 默认 `verify_identity=True` 的直接调用合同不变。合成回归更新 `tests.test_boss_jobs` 的打开详情字段差异用例与 `tests.test_boss_messages` 的沟通前详情字段、聊天联系人差异用例为“以详情/聊天实读为准”，全量通过；本轮改动未操作手机、未实机复验、未宣称新职位批次通过。

## 来源行 42–42：## 公共合同

2026-12-10 删除重复读取与屏幕尺寸缓存：`types.ListPage` 新增 `ui_xml`/`screenshot` 两个可选证据字段（`field(default=None, compare=False, repr=False)`），`_list_page` 在返回时携带原始 XML，且只有截图成功解码并与 XML 根尺寸配对（`frame is not None`，无 `screenshot_invalid`/`screenshot_xml_size_mismatch`）时才携带截图字节；`read_conversation_list`、`scroll_conversations` 因此自动带证据，签名不变。新增公开 `messages.parse_conversation_list(page, xml, *, screenshot=None, screenshot_issue=None, filter_source=None)`：只解析已取得证据，`page` 必须是 `PageState`、`xml` 必须是非空 `str`（否则 `ValueError`），不访问设备、不声称页面新鲜。B4 `actions.cleanup.delete_conversation` 与 facade `BossActions.delete_conversation` 新增可选关键字 `before: ListPage[ConversationSummary] | None`：当 `before.page` 是 `MESSAGES` 且 `ui_xml` 非空时，只用一次 `get_foreground_app` 确认 `package == boss_package` 且 `activity == before.page.activity`（不符按 `not_performed/unsupported_page` 零点返回），随后复用其 XML/截图作为 `before` 证据，跳过阶段 1 的 `_read_page` 与 `_capture`；`before` 缺失或不可用保持原有完整读取，不抛错。阶段 2–5、成功判定、证据结构、点击次数与 unknown 合同不变。`BossActions` 新增实例级 `_screen_size` 缓存与内部 `_cached_screen_size(...)`，`messages._tap_node` 与 `cleanup._long_press` 改用缓存：首次读取后复用，读取失败不缓存并照旧抛出。缓存只在单个实例生命周期内有效，同一次运行不处理屏幕旋转；旋转后旧尺寸与新坐标不符时只会因越界报 `target_out_of_bounds` 零点失败，不放宽判定。本轮离线回归：`tests.test_boss_cleanup` 36 方法、`tests.test_boss_messages` 70 方法、`tests.test_cli.test_workflow` 58 方法、全量 436 项通过；未操作手机、未连接真实库、未实机验收。

## 来源行 44–44：## 公共合同

2026-12-09 trace 不可用字段：`BossActionError` 新增向后兼容的 `trace_available`（默认 true）/`trace_error`（默认 None）。`BossActions._run_action` 在 DeviceError→BossActionError 映射处填入设备错误的同名字段，并在既有 `BossActionError` 出口按当前 trace 刷新，使工作流可判断本次动作失败时设备 JSONL trace 是否可用；字段不改变动作成功/失败/unknown 判定、重试或停止条件，也不包含路径或异常正文。

## 来源行 46–46：## 公共合同

消息列表的 `status_evidence` 中，`filter_control_absent` 表示已识别列表、没有可见筛选按钮且未显示筛选面板。点击筛选入口一次后，动作会在剩余总预算内按短间隔轮询，直到目标选项 `tv_option_name` 出现（`ll_filter_container` 已出现但目标选项未渲染时仍继续），轮询间隔建议 0.25 秒、本地窗口上限 `10` 秒或剩余预算较小值；每轮读取都受总预算约束，窗口耗尽后先于读取退出；超时仍按 `filter_panel_unconfirmed`/`filter_option_unavailable` 如实失败，且未确认目标选项前不点击任何选项坐标。

## 来源行 48–48：## 公共合同

2026-12-09 筛选面板等待修正：`set_conversation_filter` 打开面板后，原先固定 3 次、每次 0.25 秒（约 0.75 秒）的读取低于实机约 1.5 秒的面板动画，常把列表页当作面板而报 `filter_option_unavailable`。改为受共享总预算约束的有界轮询：读取到 `ll_filter_container` 即继续，否则每轮最多睡 `min(0.25, 距本地轮询上限)`，本地轮询上限为 `min(总截止时刻, 当前 + 3 秒)`；预算极小时不会睡眠越界，超时后仍以原错误码如实失败且零选项点击。离线合成回归新增 3 方法（4 次读列表后才出现面板仍成功、始终不出现面板报稳定错误且仅一次入口点击、0.1 秒预算不越界睡眠）；本轮未操作手机、未连接真实库。

## 来源行 50–50：## 公共合同

2026-12-09 筛选面板等待窗口放大与判据修正：实机 `cleanup --delete` 仍偶发 `filter_option_unavailable`，trace 显示 `set_conversation_filter` 约 7.3 秒失败，而每轮 `_read_page` 约 3 秒，旧上限 3 秒在首次读取后即耗尽，来不及第二次读取选项。现将上限改为 `_FILTER_PANEL_WAIT_SECONDS = 10.0`（仍取 `min(总截止, 当前 + 上限)`），并把“面板出现”判据从 `ll_filter_container` 改为目标 `_option_node(root, target)` 出现：容器出现但选项未渲染时继续每轮 `min(0.25, 距窗口上限)` 轮询。每轮读取仍用总预算，窗口耗尽后先于读取退出，避免用总预算做一次注定超时的读取。离线新增/改写回归：容器展开但目标选项缺失、第三次读取出现目标选项→成功；面板展开但目标选项始终缺失→`filter_option_unavailable` 且零选项点击；每次读取约 3 秒仍能完成第二次读取；0.1 秒预算不越界睡眠。本轮未操作手机、未连接真实库。

## 来源行 52–52：## 公共合同

2026-12-09 清理扫描提速（截图惰性解码与滚动复用当前屏）：`_decode_png` 只做头校验、IDAT 收集、zlib 解压与长度校验，`_PngFrame` 立即暴露 width/height/channels；逐行 unfilter（`_unfilter_png`）延迟到首次访问像素（`_PngFrame.rows`）并缓存，无唯一 badge overlay 行时永不触发。解压/长度失败仍在 `_list_page` 收敛为 `screenshot_invalid`；像素访问阶段才发现的非法行过滤器在 `_visual_badge` 收敛为 `screenshot_invalid`，不冒出列表解析。`scroll_conversations` 新增可选 `before: ListPage | None`：传入时跳过滚动前重读，直接用其计算 changed/overlap/filter_source（`before` 的 filter_source/filter_active 由调用方保证），未传时行为与现行完全一致。离线 `tests/test_boss_messages.py` 66 方法、全量 392 项通过；未操作手机、未连接真实库。

## 来源行 54–54：## 公共合同

2026-12-09 消息列表有界快速滚动：`scroll_conversations(direction, *, timeout_s, before=None, swipe_count=1)` 新增可选 `swipe_count`（默认 1 保持既有行为），只接受 1 到 4 的整数（布尔/小数/字符串均在任何手势前以 `ValueError` 拒绝）：连续执行该次数的同向手势后只读取一个最终视口，changed/overlap 仍按 `before` 与最终视口计算，`before` 跳过滚动前重读的语义不变。供清理批次每批 4 次 `down` 手势（BOSS 会话列表 `down` 向较旧、`up` 向较新）快速归位最旧端、批次间只读一次；不得用多次无界手势逐屏读取。离线新增批量手势只读一次与非法次数零手势回归，`tests.test_boss_messages` 68 方法、全量 412 项通过；未操作手机、未连接真实库。

## 来源行 56–56：## 公共合同

2026-12-09 滚动筛选来源透传修正：`scroll_conversations` 读取滚动前快照时传入 `filter_source=getattr(actions, "_conversation_filter_source", None)`，使滚动后 `ListPage.filter_source` 与 `filter_active` 保持一致。此前该方法未传筛选来源，`_list_page` 在筛选生效时会把来源回退为 `existing_filter`，工作流 `_read_filter_active` 要求 `read` 因而首次滚动即报 `filter_lost`。未设置该属性时行为不变（`unfiltered`/`existing_filter` 逻辑保留）。只改动作层透传，不放宽工作流“必须确认已读筛选”的安全合同。离线合成回归新增 2 方法覆盖已读来源透传与未注入时的 `existing_filter` 保持；`tests/test_boss_messages.py` 51 方法、全量 365 tests 通过；本轮未操作手机、未连接真实库。

## 来源行 58–58：## 公共合同

2026-12-09 回复占位符识别与兜底发送核验：`_input_value` 在 `editText_with_scrollbar` 的精确占位集合中加入“回复消息”（未读会话输入框的真实占位原文），只按整段相等识别为空，包含该字样但另有内容的真实草稿仍返回原文并由 `draft_present` 拒绝；既有“介绍自己回复率更高哦~”等集合与歧义返回 None 的规则不变。`send_text` 在 `len(additions) == 1` 分支保留全部严格条件，并新增按用户口径的兜底 `performed`：`exact_tail_outbound` 要求该唯一新增文本出站 `(message.content or "") == text` 全文完全一致、`index == len(after_view.messages) - 1`、`input_consumed`（输入框为空或占位）、`delivery_state == "clear"`、`after_view.latest_tail_visible is not False`、且该消息 ID 未在发送前出现过；满足时不要求 `fresh_id`、`sequence_evidence`、`baseline_tail` 或 `added_indexes == {index}` 全部成立（同屏多出一行非出站回执/系统提示仍可确认），置 `send_status="performed"`、`new_outbound_count=1`。失败、发送中、多条歧义与超时未确认分支不变，`send_dispatched` 后仍绝不重试点击。离线合成回归 `tests/test_boss_messages.py` 49 方法、全量 326 tests 通过；新增占位符用例与兜底核验用例（含输入框未清空负例）在移除对应修正后各自失败，证明断言有效。本轮未操作手机、未连接真实库，真实发送仍由协调端执行。

## 来源行 60–60：## 公共合同

2026-12-09 发送前身份核对口径修正：`send_text` 新增关键字参数 `verify_identity: bool = True`。默认 True 保持既有行为不变（`new_jobs` 固定招呼继续走联系人/公司严格核对与职位文本核对）。未读回复调用 `verify_identity=False`：职位只是列表/展示元数据，不参与聊天身份核对；联系人、公司、职位与列表行不同不拦截发送，同一会话由工作流以发送前上下文一致（目标消息键相同且有序消息序列未变化，见 `workflows/boss/unread_messages.py` 的 `_fresh_target`）保证。两种口径均保留全部机械安全条件：当前页必须仍是 CHAT、输入框唯一、占位/已有草稿保护、输入全文核验、发送单击一次、新增出站消息核验与输入法恢复报告。离线合成回归 `tests/test_boss_messages.py` 47 方法通过（含新增 1 方法：身份全不同 + `verify_identity=False` 仍 performed 且新增 1 条出站；默认口径联系人不同仍 `identity_mismatch` 零点）；实机复验以未读工作流实施计划为准，真实发送尚未由本 Task 执行。

## 来源行 62–62：## 公共合同

2026-12-07 B2 会话联系人缺失修正：`start_conversation` 以 `_restore_detail_identity` 返回的已核验详情字段补齐身份：联系人为 `detail_fields["recruiter"] or ref.recruiter`，职位为 `detail_fields["title"] or ref.title`，公司为 `detail_fields["company"] or ref.company`。聊天页显示联系人时必须与已核验详情招聘者一致，不同报 `identity_mismatch`（effect=true）；聊天页与详情都没有联系人时，在返回前报 `identity_unavailable`（effect=true），不得返回无联系人成功对象。`records.save_conversation_start` 的 `conversation_contact_unavailable` 保留为持久化安全网；工作流既有 unknown 决定处理和“沟通不重放”合同不变，历史 unknown 决定不清除。

## 来源行 64–64：## 公共合同

2026-12-07 招聘者角色与客户公司读取修正：列表 `tv_employer` 的“姓名 · 人才经纪人”与详情 `tv_boss_name` 的姓名共用 `_normalize_recruiter`，角色词表包含“人才经纪人”。列表 `tv_company_name` 与详情 `tv_com_name` 共用 `_normalize_company`，只剥离明确的 `客户公司：`/`客户公司:` 标签；详情缺少 `tv_com_name` 时，`tv_boss_title` 前段仅在角色不是代理机构/人才经纪人/猎头时作为公司回退，中介方不冒充客户公司；滚动后保留已核验品牌的既有分支要求初始公司非空。B2 `start_conversation` 继续复用 `jobs._restore_detail_identity`、`_detail_values` 和 `_identity_match`，聊天副标题解析也排除代理机构/人才经纪人。真不同公司或联系人仍返回 `identity_mismatch`。

## 来源行 66–66：## 公共合同

2026-12-07 B1 `open_job` 点击前按最新 XML 重新定位，并在存在独立公司控件时只要求该点击区域完整位于列表视口内；整卡被视口边缘截断但公司区域仍完整可见时直接点击，不再触发多余滚动。没有独立点击区域时仍按整卡可见性定位。目标身份仍要求唯一匹配，详情标题/公司/招聘者仍按既有规则核验；`identity_mismatch`/`identity_unavailable` 与可能副作用保留。新增可选 `evidence_dir`：按本次操作 ID 和点击次数写入点击前列表截图/XML、卡片/点击区域矩形、实际点击点、点击后详情截图/XML 及标注 HTML，仅用于本机诊断；未传时不产生额外设备读取或文件。

## 来源行 68–319：## 公共合同

2026-12-06 未读筛选实现：`set_conversation_filter("unread")` 唯一定位 `tv_filter=筛选` 打开面板，按当前 XML 核对「未读」选中（仅表示选择），点击「确定」后必须以列表 `tv_filter=取消筛选` 确认已应用。`read_conversation_list` 与 `scroll_conversations` 将同期列表 XML/截图配对，行只从唯一 RecyclerView 内的结构化会话容器发现；角标以资源明确的 XML 证据或绑定 `badge_view` 子节点边界的截图红色像素证据判断，空容器、任意数字、未标注小点、裁切/错位行和截图失败均保持 unknown。`ConversationSummary.filter_source` / `ListPage.filter_source` 记录 `unread`、`unfiltered` 或已有筛选来源。`restore_conversation_filter(original_active=...)` 保留启动时已有筛选；启动时未筛选时，仅在唯一 `tv_filter=取消筛选` 存在时点击一次，并复核同控件变为「筛选」。本机人工素材离线回放校准通过，尚未实机验收。

2026-12-05 20:58移除mServedView硬等待，B2最新XML输入框点击后等800ms广播、全文核验，空占位最多再等400ms输入一次，发送只一次。实机job3续接sent1，后续job4/job5各sent1并返回列表成功，本轮固定招呼新增outbound共3，IME均restored、LLM0；job6打开详情timeout/导航unknown立即停止，未沟通发送。续跑visible/opened/saved=4/2/3、contacts/greetings=2/2、skipped_completed/reconciliation=3/0，正式库合计3/5/3/4→6/9/5/9、verified固定招呼总5、unknown消息0、今日completed5、integrity ok。最终新职位列表GeekInteractAllActivity，证据data/acceptance/20261205-205855-resume-job3-87aed6与20261205-210003-manual-batch-bb68bf；183既有及6临时方法通过，整体批次未通过，保留现场不重试。

2026-12-05 20:50聊天角色副标题最小修正：公司·角色剥离明确角色，纯角色不作公司，用职位卡tv_company_name补证；真实不同公司仍拒绝。当前job3联系人/公司/职位实机核验通过，续发首次固定招呼在输入连接就绪轮询阶段timeout，返回not_performed，尚未广播输入、发送控件点击0、新固定招呼outbound0，IME restored，立即停止未处理job4及后续。正式库jobs/discoveries/conversations/messages=3/5/2/3→3/5/3/4（新增消息为已发生的平台默认招呼观察），job3沟通已审计记performed、未job_completed、仍needs_reconciliation；最终ChatRoomActivity，证据data/acceptance/20261205-205050-resume-job3-0e184a。183既有测试及2临时方法通过，完整批次仍未通过。

2026-12-05 20:35返回导航修正复验：open_messages从旧聊天返回成功，trace共3次BACK；进入新职位列表后job1 completed跳过，job2不在已读视口、未操作。job3打开保存后start_conversation返回unknown/identity_mismatch并立即停止，未输入、未点发送、固定招呼新增outbound0、LLM0；最终ChatRoomActivity截图可见新发起沟通及平台默认招呼已送达，存在沟通副作用，不能以程序contacts_started=0冒称未沟通。visible/opened/saved=3/1/1、confirmed contacts/greetings=0/0、skipped_completed/reconciliation=1/0，正式库2/3/2/3→3/5/2/3，job3保留needs_reconciliation；证据data/acceptance/20261205-203518-manual-batch-28ba24。183既有及18临时方法通过；发送后return_to分支本轮未测，完整批次未通过。

基于BACK的列表导航在所有返回阶段共用最多4次按键预算：每次按前重读前台/XML，按后短等最多2秒核验PageState变化，未变才重试；到达目标立即停止。聊天经详情返回列表逐页核验，若目标jobs却落到messages、切到其他APP或同类错误页面则navigation_wrong_page/unknown，不继续乱按或转推荐页；耗尽4次报navigation_not_confirmed/unknown。不加入猜坐标或头部箭头降级，未改沟通/发送零重试。

通知入口点击最多3次：首击后重读，仍messages时短等2秒再读；仅最新页面仍是BOSS消息页且唯一“发布了新职位”通知可定位时重试，每次重新计算标题bounds，绝不复用旧坐标。离开消息页立即转交原5轮/12秒落地核验，不再点通知；始终未离页报notification_stale/unknown。此重试仅适用已授权只读通知导航，沟通与发送unknown仍不得重试。

20:26本轮实机入口首击成功（通知tap1+新职位tab1），未触发通知重试分支；新职位固定文案发送一次核验sent1、IME restored，后续return_to单次BACK未离chat而timeout/unknown，未重试返回或发送，见实施计划。不宣称完整批次通过。

2026-12-05 19:41单条固定智能体招呼已实机sent：新增outbound1、正文全匹配、输入消耗且界面显示送达，正式库完成写入，输入法恢复，未处理第二职位；本次有限验证不代表整体工作流通过。19:37首次输入已全文核验但send_control_unavailable，发送点击0，随后按截图校准chat_functions内输入框同排、表情控件右侧唯一无ID纸飞机；空/占位不作为纸飞机发送条件。`send_text(..., resume_verified_draft=True)`仅供调用方明确续接自己已核验且尚未发送的同文草稿，默认False；全文不同仍拒绝、无重新输入/清空，发送前重读核验及发送后全部断言保留，普通批次不会自动启用。证据见实施计划。

B2根据最新XML单一编辑框bounds点中心；B2首轮等待800ms后D3直接广播，不要求mServedView为EditText，B2读取全文。若读回仍明确空/完整占位，按最新bounds聚焦、等400ms，仅清空并重试输入一次；陌生非空草稿不覆盖。重试后仍须全文一致，失败unknown不点发送，发送点击仍最多一次。输入与消息重发分开；此前unknown发送决定不会被自动重试。

B2输入提示按显式hint或已实测的BOSS完整占位提示识别为空（包括“介绍自己回复率更高哦~”）；仅含提示特征但不等于已知完整提示时unknown，真实草稿拒绝覆盖。真实mRecycleView文字消息仅取tv_content_text所在气泡，头像位于正文右侧/左侧分别作为outbound/inbound证据，送达状态不混入正文，失败/发送中仍单独核验。19:18当前会话固定招呼输入后未出现全文，unknown/input_text_unconfirmed，发送点击0，未重试；最终截图已查看，输入仍显示占位提示，输入法恢复成功。

沟通前若当前详情视口身份缺失或不匹配，B2在最新 `rv_list` 边界内向顶部滚动并重读，最多5次或视口不变即止；仍须完整匹配原引用的职位/公司/招聘者字段，沿用B1公司简称全称兼容。顶部直接可核验则不滚动，不因固定沟通条可见而省略身份断言。B1仍保留采集后的JD视口，恢复由B2在沟通前负责，避免无沟通需求的采集多余滚动。

18:12本次实测回顶部身份核验通过并进入首职位会话，随后发送前返回draft_present；已产生新沟通副作用但未输入或点发送。视觉发现EditText灰色提示被XML作为非空text导出，暂无独立hint属性，未据此硬编码清空或绕过草稿保护。平台进入会话后的可见我方招呼与本轮LLM文本未发送分开记录，最终聊天现场保留；见实施计划，发送及整体工作流未通过。

2026-12-05 18:03实机通知入口轮询已成功，首职位打开/正式库保存成功，配置LLM生成成功；B1滚动后B2在当前视口重核身份返回identity_mismatch（未点沟通），现场保留详情下部，发送0次。标题/招聘者字段在当前视口缺失的复核缺口尚待修正；不得放松身份断言，整体工作流未通过，详见实施计划。

通知点击后的落地核验最多轮询5轮、约12秒且受调用预算约束，容忍前台Activity与UI切换不同步；依据通知路径、唯一可点击新职位tab（最多点一次）及可见职位卡确认来源，不以Activity字符串或瞬时推荐来源拒绝。纯推荐、标签歧义、通知仍消息页、卡片未加载仍失败；保留原独立“新职位”列表标签兼容合同。

`BossActions(device)` 接受已绑定的 `AndroidAdbDevice`；可选关键字 `boss_package` 指定识别的 BOSS 包名，默认 `com.hpbr.bosszhipin`。B0公开 `inspect_page/enter_app/open_messages(*, timeout_s)`、`open_jobs(source, *, timeout_s)`、`return_to(target, *, timeout_s)`；B1公开 `read_job_list/scroll_jobs/open_job/read_job_detail`；B2公开 `start_conversation(ref, *, timeout_s)` 和 `send_text(ref, text, *, keyboard_package, timeout_s)`；B3公开会话筛选、列表和当前聊天读取动作以及只读 `locate_message(*, timeout_s, ref=None, message_key=None, content=None)` 和 `locate_conversation(ref, *, timeout_s)`；B4公开 `delete_conversation(ref, *, timeout_s, before=None)`（删除动作合同见下）。顶部动作公开 `tap_chat_shortcut(action, *, timeout_s)`、`confirm_chat_shortcut(action, *, timeout_s)` 和 `cancel_chat_shortcut(*, timeout_s, expected_conversation=None)`，只按精确标签/唯一确定语义点击一次，未知副作用不重放。调用方提供每次动作共享的总预算。所有模块helper首参为 `actions`，使用关键字 `deadline` 和 `operation_id`；职位与会话列表共享 `types.ListPage[T]`。滚动方向按内容解释，`down` 表示浏览后续内容并执行手势上滑。`open_jobs(new_notice)` 只根据真实通知/已在列表状态导航并核验来源；无通知时返回带 `no_notification` 标记的消息页，推荐列表不会被冒称新职位，`new_tab` 尚不支持。

聊天消息流内嵌卡片的 `llm_card_view/ll_more_button_view/ll_two_button_view` 子树在页面识别和弹窗候选中被排除：卡片内 `dialog` 资源按钮保持 CHAT，不产生弹窗候选；真实最外层提醒仍识别为 DIALOG 且只有其内部关闭目标可点。顶部动作只认 `mTextView` 后缀的精确标签和同边界 clickable 祖先，消息流同名标签不参与。以上为 2026-12-07 离线合成验证，未实机。

`ConversationSummary.unread` 保持 `True/False/None` 三态，`unread_evidence` 标明行属性、可见角标计数/标记、矛盾或无可见标记；缺少可见信号（包括隐藏角标）或信号相互矛盾时为 `None`，不以空角标判已读。`kind_evidence` 与 `row_evidence` 为分类和行定位提供可追溯依据，未读状态不推导 HR 业务意图。`scroll_conversations` 复用 `ListPage` 的 `viewport_id/changed/overlap_refs/overlap_complete/top_reached/bottom_reached/status_evidence`；进展签名忽略纯坐标位移，边界只认当前 XML 的明确行外标记。局部列表或无进展不会被报告为全量完成。

2026-12-08 我方已读证据观察（离线回放，未实机复验）：真机会话行为 `conversation_row > badge_view`（空 FrameLayout，恰好覆盖头像）+ 并列 `iv_avatar`，无 `badge_overlay`/`unread_badge` 小角标子控件，也无行级 `unread` 属性；`[已读]`/`[送达]`/`[新招呼]` 是 `iv_msg_status` 中“我方发出消息被对方送达/读取”的回执，不能证明我方已读。无小角标子控件时 `_visual_badge` 返回 `badge_subcontrol_unavailable` 并保持 `unread=None`（与“已检查但为空”的 `no_visible_unread_marker` 区分）；头像红色像素不参与判读。该材料只能证明缺少角标、不能证明我方已读，逐行清理候选保持 `unread_unknown`；正式“已读”筛选属筛选/工作流层合同，需另行实现与验收。

恢复取证合同（2026-12-07 离线实现，未实机验证）：`capture_recovery_evidence(*, timeout_s)` 在一次动作内返回 `RecoveryEvidence(page, ui_xml, screenshot, candidates)`；`page` 是新鲜识别的 `PageState`，`screenshot` 是 PNG 字节，`candidates` 仅由当前 XML 中可见、启用、`clickable=true` 且边界有效的节点生成，候选 ID 由当前 XML 身份（资源 ID，缺失时类名）与边界确定性派生，因此同一节点重读可复现、同一次采集中唯一。XML 与图片字节只随结果返回，不写入 trace，也不缓存复用旧证据。`dialog_candidates(ui_xml)` 只返回最外层真实弹窗子树内的候选；聊天页 `ll_card_view`/`ll_more_button_view`/`ll_two_button_view` 消息流内嵌卡片整棵子树先被排除，因此卡片里的 `tv_dialog_btn_left/right` 不会把页面识别成弹窗，也不会成为弹窗候选。卡片与真实最外层提醒并存时仍识别 `PageKind.DIALOG`，动作仍只限定在真实弹窗内。候选按“XML 身份 + bounds”分组；同组出现多个可点击节点时只返回一个 `ambiguous=True` 候选且不猜标签，确认动作对该候选点击 0 次并返回 `candidate_ambiguous`。`acknowledge_dialog(candidate_id, *, timeout_s, expected_label=None)` 只接受符合已合并 `UiCandidateId` 合同（1–32 字符、`^[a-z][a-z0-9_]*$`）的单个 ID，并在写 trace 前拒绝其它外部文本：先重读当前 UI，要求 `PageKind.DIALOG`，只在最外层真实弹窗子树内重算候选，排除聊天消息内嵌卡片和底层同名按钮，要求该 ID 恰好命中一个非歧义候选。程序只把“知道了/我知道了/关闭/关闭弹窗”绑定为关闭或知悉语义；`expected_label` 非空时还要求最新 XML 中同 ID 候选的标签完全一致，否则返回 `candidate_semantics_changed`。弹窗内所有程序绑定的关闭/知悉目标按新鲜原始节点计数总数必须恰为 1（不得先过滤 `ambiguous` 候选再判断唯一性）；“确定/确认删除/提交”等未绑定语义即使唯一也返回 `candidate_unsupported`。陈旧、歧义、多目标、语义变化或非弹窗都在点击前失败，不猜测坐标、不重放。满足后只点击一次并重读页面；点击后页面无法重读时返回 `effect_may_have_occurred=True` 的 unknown，保留现场不重试。

2026-12-07 聊天内嵌卡片误判修正（离线实现，待实机复验）：真实 CLI 已自行进入原未读 HR 会话后，`ChatRoomActivity` 的 `mRecycleView > LinearLayout... > ll_card_view > ll_more_button_view > ll_two_button_view > LinearLayout > tv_dialog_btn_left/right` 被当成弹窗，页面误判 `DIALOG` 并触发恢复停止。现在页面识别和恢复候选共用同一份 `dialog_roots`：先排除上述消息卡片整棵子树，再按资源 ID/类名中的 `dialog` 找最外层真实弹窗。仅内嵌卡片（同页有 `editText_with_scrollbar`）保持 `CHAT` 且弹窗候选为空；卡片与真实外层提醒并存时仍为 `DIALOG`，确认动作只在外层弹窗内挑选唯一关闭/知悉目标，卡片按钮和输入框零点击。该项尚无实机结论，协调端随后用同一验收库复验。

聊天顶部入口合同（2026-12-07 离线实现，未实机验证）：`tap_chat_shortcut(action, *, timeout_s)` 只接受 `resume|wechat|phone`，对应精确标签 `发简历|换微信|换电话`；先要求当前页为 `ChatRoomActivity` 的 `CHAT`，再在同一份最新 XML 中只找资源 ID 后缀 `mTextView` 且可见、标签完全相等的节点。位于 `mRecycleView`/`recyclerview`/`ll_card_view` 等消息流子树内的同名标签不参与顶部入口定位。标签本身可不 clickable；必须找到与标签同 bounds 的最近可点击祖先，父节点不可点击、上一级同 bounds 可点击才执行一次点击。点击前采集页面/XML/截图，点击后重新读取页面并采集证据：真实弹窗出现记 `preview_opened`，仍在聊天页记 `click_unconfirmed`（可能已直接发起请求但界面无弹窗，不重放），离开聊天页记 `page_changed`。`cancel_chat_shortcut(*, timeout_s, expected_conversation=None)` 在当前 `DIALOG` 内只选择“取消/关闭/暂不/以后再说/不了”的明确取消候选；多个取消记 `cancel_ambiguous`，没有取消记 `cancel_unavailable`，已回到聊天记 `already_closed`，都不猜测或点确认。点击后要求回到 `CHAT`，并按可选的不可逆 `conversation_key` 或前后聊天明确字段核对原会话；字段缺失或不等记 `closed_unverified`，不宣称已回到原会话。返回对象只带页面类型、点击次数、身份状态、会话键和配对证据，不把标签、联系人、公司或聊天正文写入 CLI 摘要。

`start_conversation` 先核对职位详情，再进入新沟通或已有会话；若平台提示已沟通过，必须定位唯一明确确认项，然后核验聊天联系人、公司和职位。按钮定位按每个目标文本选最小明确可点击控件；“温馨提示/是否就新职位继续沟通/沟通新职位”确认记为 `new_job_contact`，单纯打开“继续沟通”聊天仍为 `existing_conversation`。`send_text` 保留已有草稿、核对目标和完整输入文本、在输入后记录消息序列基线、单击一次发送，并检查发送失败/发送中标记；核验输入已消耗、无失败/发送中状态，且基线尾部之后恰好新增一条我方同文消息；稳定消息 ID 是辅助证据，无 ID/新时间时可用完整有序基线、同文出现次数及最新尾部或其他消息锚点综合核验。纯同文序列缺少尾部证据时仍为 unknown。历史同文、序列位置不明、发送状态失败或仍在发送均不算本轮成功。发送操作在总截止时间内预留 5 秒恢复输入法；无剩余恢复预算时不派发恢复命令，并独立报告发送与恢复状态。结果未知不自动重发。可选零参 `before_send` 钩子仅在 XML 全文核验歧义时调用，明确通过时跳过；`on_input_verified` 在核验成功后、点击前记录调用方预留；返回 False 时不记录发送基线、不点击发送，并以 `input_review_rejected` 返回 not_performed，供上层把输入审核与发送审核分开（2026-12-07 仓库单测与工作树外合成验证，未实机）。

B4 会话删除合同（2026-12-08 离线实现，未实机删除验证）：`delete_conversation(ref: ConversationRef, *, timeout_s)` 只删除调用方明确指定的一个会话，返回 `types.DeleteConversationResult`。身份字段不足（缺联系人，或公司与列表预览哈希均缺失）时零点返回 `not_performed/identity_incomplete`。动作按以下顺序执行，每步后只重读一次、不等待轮询、不自动重试：

1. 读取当前页面，要求 `PageKind.MESSAGES`，否则 `not_performed/unsupported_page`；保存动作前证据（截图 + XML + 前台）。截图失败直接抛错，不采集残缺证据。
2. 用 B3 同一 `conversation_identity` 与 `matches_conversation_ref` 在最新 XML 唯一重定位目标；无匹配 `target_unavailable`、多匹配或 `identity_ambiguous` `target_ambiguous`，均零点击。
3. 对目标行矩形中心调用设备原语 `long_press(…, 850)`（`LONG_PRESS_MS`）；长按前按最新 XML 唯一重定位并记录该行 `bounds`。2026-12-09 实机校准：本机 MIUI 偶发丢弃注入的长按，长按后页面仍是原消息列表、菜单完全不出现（无置顶也无删除）。此时仅在“页面仍为 `MESSAGES` 且当前 XML 无任何置顶/删除项”（证明无副作用）时，在同一行矩形上重按一次，最多尝试两次（`MENU_OPEN_ATTEMPTS`）；菜单已出现但缺项/几何不符/歧义或页面已变化时不重按，仍按原保守合同放弃。删除点击与确认点击次数不变（各至多一次），重试只针对非破坏性的“打开菜单”。长按弹出浮层时 BOSS 的 UI 只暴露浮层节点、列表行消失，因此不再要求目标行仍可见。浮层归属改由：先在最新浮层 XML 内要求恰好一个可点击“置顶消息”和一个可点击“删除消息”，并在两菜单项的共同祖先里取离 hierarchy 最近且带有效 `bounds` 的节点作为弹出层外框（真实根节点 `<hierarchy rotation=...>` 本身无 `bounds`，外框落在首个 `FrameLayout` 子节点，实机例 `[540,825][955,1101]`，其内还有同 bounds 的重复 `FrameLayout`/`ll_list`/`cl_item` 和内缩 `tv_text`）——不读根 `bounds`、不用两内缩选项的并集，要求该外框完整包含两菜单项 `bounds`、宽度严格小于目标行宽（排除全屏容器）、长按点 x 落在外框内，且外框与长按前行矩形在同一水平带、纵向相交或相邻距离不超过一行高。几何验证通过后再做最终页类型 gate：`MESSAGES` 直接放行；真实浮层独占时 hierarchy 只剩弹出层节点、通用 `_classify_ui` 返回 `UNKNOWN`，此时仅当同一非空 `package` 且同一非空 `activity` 都与长按前完全一致才放行，其他 kind 或 package/activity 不同仍 `menu_identity_mismatch`——只为 B4 overlay-only 菜单局部放行，不修改通用页面 classifier。2026-12-09 实机重测：长按命中正确目标行（`[0,615][1080,825]`，press_x=540），但读根 `bounds` 恒为 `None` 导致仍返回 `menu_identity_mismatch`，0 删除；本轮只把外框定位改成共同祖先里最近的带 bounds 节点，唯一菜单项/唯一目标/邻接等核验不变。缺失 `menu_unavailable`、多项 `menu_ambiguous`、共同祖先均无 bounds、最浅共同祖先是全屏容器、选项越出外框、几何不符 `menu_identity_mismatch`（不猜、不改用更深候选）。点“删除消息”前的任何放弃分支（含浮层读取失败但无副作用）都按一次 `BACK` 关闭浮层并重读列表，确认仍在 `MESSAGES` 且目标行仍存在后返回 `not_performed`；若无法确认关闭或目标行已不在则 `not_performed/menu_close_unconfirmed`，均零点、不留下未关浮层。
4. 点击“删除消息”一次；重读后要求标准 `PageKind.DIALOG`，或通用分类为 `UNKNOWN` 但同包同 Activity 且严格命中 BOSS 专有删除确认结构，否则 `confirmation_unavailable`。标准确认框必须是唯一真实弹窗（排除聊天内嵌卡片），标题含“温馨提示”，正文匹配 `确认删除与…的聊天吗？` 且点名联系人包含本次目标联系人，且恰好一个可点击“取消”、一个可点击“删除”；任一不符按 `title_missing/body_missing/contact_mismatch/buttons_mismatch/confirmation_ambiguous` 零点放弃。2026-12-09 专有确认框兼容：正式实机 `message-cleanup-a69ce52c0d9d4bc18f4680317b6bd005` 打开过“温馨提示”确认框但该框无 `dialog` 资源/class、通用判 `UNKNOWN`，旧逻辑只收 `DIALOG` 故 `confirmation_unavailable`、0 点击。现在 `_dialog_verdict` 先走标准 `navigation.dialog_roots`，无标准弹窗时回退 B4 局部解析 `_proprietary_confirmation_verdict`：唯一可见 `cl_container`、其内唯一 `tv_title=温馨提示`、唯一 `tv_content` 正文 `fullmatch` `确认删除与 <联系人> 的聊天吗？` 且归一后精确等于目标联系人（非子串）、全页唯一 `ll_buttons` 内恰好一个可点击“取消”和一个可点击“删除”且无按钮栏外候选、标题/正文在 `cl_container` 内且按钮栏在容器内或紧邻其下方（2026-12-09 实机布局按钮在独立 `btn_container_view/ll_buttons`，检查水平投影相交、纵向间距 0–300px，并以外框并集判断非全屏）；`delete_conversation` 仅当 `UNKNOWN` 且前后 package 与 activity 完全一致且该解析 `ok` 时才点击唯一删除，否则零点 `not_performed`。通用 `_classify_ui` 仍把此类页面判 `UNKNOWN`，不修改。联系人不匹配/结构歧义/前后台变化/非专有 UNKNOWN 均零次确认点击、不删除、不点“取消”保留现场。
5. 只点击“删除”一次；重读后要求回到 `PageKind.MESSAGES`、目标身份不再出现、且删除前目标相邻锚点至少一个仍在（`anchor_missing` 视为无法证明）。锚点取目标两侧最近的身份完整会话：从目标行向两侧逐行向外扫描，各取最近一个 `conversation_identity` 非 None 的会话，因此目标位于视口首/末行或紧邻行缺字段时仍可命中更远一行；某一侧视口内没有身份完整行则不产生该侧锚点，两侧都没有时仍返回 `unknown/anchor_missing`，空锚点不得当成功。全部满足记 `deleted`；否则 `unknown`，`confirm_clicks=1` 且 `effect_may_have_occurred=True`。

2026-12-10 `before` 复用：调用方可传入刚用于选择目标的 `ListPage`。当其 `page` 为 `MESSAGES` 且 `ui_xml` 非空时，步骤 1 的整页读取与截图由一次 `get_foreground_app` 守卫替代：要求前台仍为 `actions.boss_package` 且 `activity` 与 `before.page.activity` 完全相同，否则 `not_performed/unsupported_page` 零点返回；通过后以 `before` 的 XML/截图作为 `before` 证据，阶段 2–5 的解析、重定位、长按、确认、核验与 unknown 判定不变。`before` 缺失、页面类型不符或 XML 为空时回退到原完整读取，不报错。同一实例的屏幕尺寸读取被缓存，仅用于长按/点击前的越界检查，不改变任何点击次数或判定。

2026-12-10 删除锚点扫描修正：2026-12-10 实机验收发现目标位于消息列表视口第一行、唯一相邻行缺公司或职位（`conversation_identity` 为 None）时，旧 `_neighbor_keys` 只看紧邻行收集不到锚点，删除确认后对空集合判断恒为 False，把已真实删除的会话记成 `unknown/anchor_missing` 并停止批次。现在 `_neighbor_keys` 从目标行向两侧逐行向外扫描，各取最近一个身份完整会话，最多返回上/下各一个键；扫描只限当前视口、不跨屏不访问设备，某侧找不到完整身份行就不产生该侧锚点，两侧都没有时仍返回空元组并继续按 `unknown/anchor_missing` 处理。阶段 5 判定顺序（先判目标是否仍存在再判锚点）、页面类型 gate、点击次数、unknown 停止与先审计后删除均未改变。离线回归新增视口首/末行跨过不完整邻行仍 `deleted`、全部其它行身份不完整仍 `anchor_missing`、更远锚点删除后消失仍 `unknown` 三个方法；未实机重跑，实机复验由协调端执行。

`effect_may_have_occurred` 仅在已点击“删除”仍未证明成功时为真；所有 `not_performed` 分支都必须零点。结果对象只含不可逆 `target_key`、页面、`before/menu/confirmation/after` 证据、`confirm_clicks(0/1)` 和副作用标记，不含联系人/公司/聊天正文。B4 `delete_conversation` 是动作层内部删除 API；候选资格（清理天数、未读/拒绝例外）和业务库审计/状态由上层 `workflows.boss.message_cleanup` 负责，不在动作内判定。正式删除入口是 `python -m cli workflow cleanup --serial SERIAL --delete`；删除批次先清除运行前已有筛选，之后不应用筛选并保持未筛选结束，不恢复原筛选；`not_performed`/`unknown` 均记录后停止整批，unknown 不重试。真实删除仍未实机验收。

B3 只读“定位消息”合同（2026-12-10 离线实现，未实机验证）：`BossActions.locate_message(*, timeout_s, ref=None, message_key=None, content=None) -> MessageLocation` 只读当前聊天视口，不点击、不滚动、不发送、不写库、不猜坐标。先读取当前页面，非 `PageKind.CHAT` 或 XML 缺失返回 `status="unsupported_page"` 且零点击；`ref` 非空时按既有 `_verify_chat_identity` 核对会话身份，不符返回 `identity_mismatch`/`identity_unavailable`。查找优先级 `message_key` > `content`：`message_key` 按消息显式 ID 裁剪后精确匹配，`content` 按消息正文裁剪后完全相等匹配（不是子串）；唯一命中 `status="found"` 且 `message` 为该条视口消息、`matched_count=1`、`target_key` 为查找目标短哈希；多条命中 `status="ambiguous"`、给出 `matched_count` 且不挑一条；未命中 `status="not_found"`；两者都为空时只按页面/（可选）身份返回 `found` 且 `message=None`。结果只含状态、页面类型、消息与脱敏短哈希，正文仅随 `message.content` 返回；trace 只记录是否携带 `ref`/`message_key`/`content` 与结论，不写正文或原始条件文本。

B3 只读“列表定位会话”合同（2026-12-10 离线实现，未实机验证）：`BossActions.locate_conversation(ref, *, timeout_s) -> ConversationLocation` 只读消息列表，不点击、不打开、不发送、不写库、不猜坐标。先读一次当前列表，非 `PageKind.MESSAGES` 返回 `status="unsupported_page"` 且不开始翻页；当前视口唯一命中 `found`（`summary` 为该行 `ConversationSummary`、`matched_count=1`），同页多行命中 `ambiguous` 并给 `matched_count`，不挑一条；否则先 `scroll_conversations("up", before=当前视口)` 向较新逐页查找，命中/`top_reached`/无进展（`viewport_id` 重复或 `changed` 为假）/预算耗尽即止，再向较旧（`down`，`bottom_reached`）做同样查找；全程只读、未命中 `not_found`。预算不足返回 `not_found` 且 `budget_exhausted=True`，不越界派发动作；`scans` 记录实际滚动次数。结果只含状态、页面、命中行摘要与计数，不含聊天正文；trace 只记 `status`/`matched_count`/`scans`，不写联系人/公司。

B3 会话行点击区域推导（2026-12-10 离线实现，未实机验证）：`parse_conversation_list` 的 `_row_bounds(row, viewport_bounds)` 统一推导“代表整行的可点击区域”，并同时用于 `ConversationSummary.bounds`、`complete_row` 高度/可见性判断和 `open_conversation` 点击点。优先采用行容器自身 `bounds`；当容器缺少 `bounds`，或自身 `bounds` 只覆盖行内窄控件（例如姓名文本 `[228,955][371,1014]`）时，以子树纵向范围（最小 `y` 到最大 `y`）构造整行区域，横向在已知 `RecyclerView` 视口时取视口左右边界、否则取子树最宽左右边界。`_row_candidates` 允许符合行结构（恰好一个 `tv_name`/系统行且带行资源或 `clickable`）但缺 `bounds` 的容器成为行，由该推导补齐几何；原先缺 `bounds` 的容器会被跳过并下沉到窄子控件。点击仍按最新 XML 重定位、唯一身份与页面校验不变，此时 `open_conversation` 点击推导后 bounds 中心。2026-12-10 实机 `unread-reply` 打开失败证据显示：行文本节点 `[228,955][371,1014]` 中心 `(299,984)` 点不开会话，同 y 水平中心 `(540,995)` 可进入，说明旧逻辑点进了窄文本区域。本轮仅离线合成回归，未操作手机、未实机复验。

## 真机校准（2026-12-05）

- `open_messages` 从外部前台仅启动一次 BOSS、重读实际页面，再按当前 XML 中唯一的「消息」入口导航；主页入口歧义、登录、弹窗或 BOSS 内未知页均保留现场并停止，不猜坐标、不重复启动。离线覆盖外部启动、主页 tab、登录和歧义控件；真实桌面启动链仍待本轮实机复验。

- 实机定位遵循根指南第五节：先只读 doctor 和截图/XML/前台证据，再由视觉与结构交叉定位；unknown 保留现场，不重放沟通/发送。
- `GeekInteractAllActivity` 的“综合推荐”标题不代表推荐来源；`tv_tab_name` 未暴露选中状态时，独立识别仍为未知。仅从唯一新职位通知进入后，明确点一次唯一可点击“新职位”标签，并在最多5读/约12秒内核验可见卡片，才记录NEW_NOTICE；缺标签/歧义或无卡片保持失败，不将纯推荐入口冒称新职位。综合列表没有底部消息入口，返回消息先BACK并核验；详情起点可先回该列表再回消息。
- 该页 `recycler_view` 的 clickable 行内嵌非 clickable `cl_card_container/boss_job_card_view`；按后代结构识别，打开时点击最新 XML 内已核对的公司矩形，保留整行可见性和职位身份检查，避免触及移除按钮。参考 `enroll.open_item_step` 的 company_bounds，不硬编码动态职位标题、索引或旧坐标。
- 2026-12-05 底部卡片点不到修复：`open_job` 点前以 `recycler_view` 可滚动视口为可见范围，卡片触及/越过视口上沿或下沿（含 4px 余量）即先向上/下滚动最多 3 次露出并重读核验，完整落入视口后才点击；仍不可见报 `target_not_fully_visible` 不点击。点击后 3 秒内未进入详情（点击可能被 MIUI 输入注入偶发丢弃）则重读列表按身份重定位再点一次，仍不进入报 `detail_not_confirmed`。真机证据见实施计划；回归 `test_open_job_scrolls_clipped_bottom_card_into_view_before_tap`。

- 消息列表按 `recyclerView + tv_name + tv_time_v2/tv_msg` 行结构识别；筛选面板未展开时看不到“未读/已读”。
- 聊天页按 `ChatRoomActivity` 识别；真机没有“发送”文字按钮，发送控件可能无文字。
- `set_conversation_filter` 接受枚举（all/unread/read）或当前版本实际标签；真机标签为“全部/新招呼/仅沟通/有交换”，且节点不暴露 selected/checked，选中状态只能靠列表变化或标注 `filter_selection_unverified`。
- 打开筛选面板最多点击两次「筛选」：第一次点击后在约 10 秒窗口内轮询目标选项；窗口内既无面板也无目标选项时重读列表，仅当仍是「筛选」（未筛选且无面板）才补点一次，面板已出现或已变「取消筛选」则不再点击、按当前状态继续判断。每次读取和点击都使用剩余总预算，预算耗尽即停止，不越界。打开失败时错误对象附带脱敏 `parameters` 摘要（`panel_container`/`node_count`/`has_target_option`/`attempts`），并写入动作 trace 的 `filter_diagnostics` 事件；不写正文、姓名或坐标。面板打开后在点“确定”前失败（选项缺失/超时/面板未确认）时，先按一次 BACK 关闭面板并重读列表；已点“确定”后失败不得再按 BACK，原错误保留并标记可能副作用。恢复筛选读取时若找不到 `tv_filter` 且存在面板容器（可能被面板遮挡），先按一次 BACK 后重读一次再定位取消控件，仍缺失才报 `filter_cancel_control_unavailable`。
- 聊天身份核对优先使用显式会话 ID；无 ID 时用联系人（可选公司，简称/全称互含容忍），不把聊天中其他职位卡当作身份冲突。若列表引用带稳定 ID 而聊天页 XML 未暴露该 ID，仅当联系人和公司字段均由当前 XML 明确给出且匹配、可见职位字段也匹配时才接受为同一会话；任一明确字段缺失或不匹配仍返回 `identity_unavailable`/`identity_mismatch`。
- 职位卡片标题会带 `&@` 徽标、招聘者带“· 角色”，已规范化；列表公司简称与详情全称互含时不算身份冲突。
- 招聘者标题中的雇主品牌与详情工商公司字段可能不互含；只有滚动前后非空JD完全相同且明确为这两个不同来源字段时，保留已核验雇主品牌，不据此建立品牌/法人别名。JD不同或显式公司字段冲突仍保留identity_conflict。
- 新职位系统通知标题可能带前缀/后缀；发现和标题点击定位均按包含“发布了新职位”识别，并保留唯一候选核验。
- 底部导航点击偶发被页面过渡吞掉：等待 3 秒未变化时重新读取层级并只补一次同样点击，仍失败则 `navigation_not_confirmed`。

## 验证方式与限制

用户再次授权后的独立复验（2026-12-05 16:45）：最新XML公司区域只点击一次，实际argv/绑定匹配，退出0空输出；此次系统输入日志没有新增注入失败，但截图与职位XML仍同列表，未确认详情导航。与历史新增注入失败的实验分别记录，不以缺少错误日志推断触摸成功；详情保存/返回仍未测，保留现场未重复试点。证据见实施计划“用户再试试后的独立单次复验”节。

后续只读关联实验证实系统输入注入失败：实际子进程argv与绑定serial匹配、shell=False、退出0且空输出，单次公司区域触摸后系统恰好新增一条注入失败日志，页面未变化；当前无法把失败归因于BOSS卡片定位，也不能断言是哪项权限。未修改系统设置，等待协调端推进系统侧检查，详情见实施计划“系统输入注入失败的关联证据”节。

当前结构实机：人工新职位列表读取 4 张可见卡、独立库保存 1 条发现；初次目标矩形未生效，实际点了整行中心，现已修正后代识别。修正后公司中心单击、临时同点60ms短按分别未打开详情；每次均留证，最终仍列表。B1 详情保存/返回、B0 程序通知入口仍未验证通过，B2 未执行；证据和复跑命令见实施计划“公司区域与实际派发坐标校准”节。只读导航结果未知可在新现场证据基础上修正复验，不把沟通/发送/删除 unknown 不重放规则扩大为禁止所有导航复验。

根目录运行 `python -m unittest discover -s tests -v`。现有 B0/B1/B2/B3 离线用例均使用合成 XML 或 mock；新职位完整批次检查位于 ignored 本机临时目录，未操作手机。B1详情仍标为partial；B2页面标记、身份字段、输入法和新增消息识别均待实机核验。BOSS 页面动作在变化后重读，不盲目重放点击或发送；新职位工作流与临时检查状态见 `docs/BOSS直聘_新职位批次工作流_实施计划.md`。

本次 P1 未读证据与会话列表进展改动仅离线验证，未进行红色像素校准或实机复验；当前设备资源 ID、角标 XML 语义和显式列表边界仍待截图/XML交叉核验。

## 扩展规范

新增或修改 BOSS 业务动作时，严格按以下流程执行，不跳过任何步骤。

### 扩展决策（4步流程）

#### 1. 确认扩展点属性

明确写下：
- **新增功能**：例如"B2 发送消息"、"B4 清理应用记录"、"B5 添加到收藏夹"
- **阶段分类**：判断属于 B0（导航）、B1（职位）、B2（沟通发送）、B3（会话读取）还是 B4（清理）
- **操作范围**：只支持什么操作，不支持什么
- **业务限制**：例如"文本长度 1–500 字符"、"不支持 emoji/附件/图片"

#### 2. 检查依赖链（关键步骤）

**停下来问自己：**

- **这个功能依赖下层（device 阶段）的哪些能力？**
  - 例如 B2 发送消息依赖 D1（识别输入框）、D2（点击、ENTER）、D3（文本输入）
  - 检查这些下层能力是否已实现且已实机验证
  - 若某个下层尚未实现或有已知限制 → **停止**，列出需要的支撑，提交给协调

- **下层是否有已知限制影响本功能？**
  - 例如 D3 中文输入在某输入法不保证原文 → 在 B2 文档里标注同样限制
  - 若有限制但不理解清楚 → **停止**，向下层负责人确认

- **这个功能是否需要数据库、工作流、模型决策的参与？**
  - 本目录**不实现**工作流引擎、模型决策或持久化
  - 若需要 → 明确划分职责，业务逻辑留给 `workflows/` 或上层
  - 本目录只负责：页面交互、数据读取、动作执行、结构化错误

#### 3. 更新设计文档

在 `docs/BOSS直聘_第二层业务动作_设计说明.md` 中新增或修改对应业务动作（B0/B1/B2/B3/B4）的章节：

```markdown
## B<N> 新动作名称

**目标**：解决什么业务问题

**功能**：具体能做什么操作

**允许**：
- 输入范围（例如"纯文本消息、长度 1–500 字符"）
- 支持的场景

**禁止**：
- 不支持的输入（例如"emoji、附件、图片"）
- 不支持的场景（例如"不支持离线状态、不支持一对多消息"）
- 原因说明（例如"BOSS APP 限制"或"依赖某下层能力尚未实现"）

**已知限制**：
- 硬约束（例如"大于 500 字符会分段发送"）
- 依赖下层的限制（例如"中文输入限制参考 D3"）
- 其他已测试的缺陷或不足（例如"页面过渡偶发吞掉点击"）

**验证方式**：
- 单元/集成测试（例如"mock fixture 验证分段逻辑、超长文本处理"）
- 实机验证（例如"真实会话、真实消息、截图对比"）

**facade 签名**：
```python
def new_action(self, param1, param2, *, timeout_s=default_timeout):
    """说明：输入、输出、业务含义、可能抛出的异常。"""
```

**数据返回结构**（如适用）：
```python
@dataclass
class ResultType:
    """返回数据结构说明。"""
    field1: str
    field2: int
```
```

同时更新本文件（actions/boss/AGENTS.md）：
- 更新「当前结构」：新增或修改的文件
- 更新「公共合同」：新增 facade 方法签名和参数说明
- 更新「已知限制」：新增功能的限制、已测试的缺陷、待实机核验的部分

#### 4. 实施与验证（顺序严格）

**步骤 1：设计文档更新** ✓ 已完成上一步

**步骤 2：在对应模块实施代码**
- B0 → 修改或扩展 `navigation.py`
- B1 → 修改或扩展 `jobs.py`
- B2 → 修改或扩展 `messages.py` 或新建模块
- B3 → 修改或扩展 `messages.py`
- B4 → 新建 `cleanup.py` 或修改对应模块

**代码规范：**
- 文件顶部注释说明用途
- 每个新方法必须有 docstring：说明功能、参数、返回值、可能异常
- 信任边界上加输入校验（例如参数类型、枚举有效值）
- 结构化异常明确说明错误原因，使用项目已定义的异常类
- 不调用 ADB、工作流引擎、模型或持久化库
- 页面交互中避免盲目重放操作；若页面变化则重新读取后再继续
- 副作用命令（如点击、滑动）要在 trace 中标记，异常时保留 `effect_may_have_occurred`

**步骤 3：写测试**
- 新增独立功能 → 新建测试文件 `tests/test_boss_b<n>.py` 或扩展已有测试文件
- 修改已有功能 → 复用/更新现有测试用例
- 所有测试用 mock fixture（合成 XML）或 mock 数据，不操作真实设备
- 测试数据见 `tests/testdata/boss/`；合成数据见对应测试文件

**步骤 4：自动检查**
```powershell
python -m unittest discover -s tests -v
```
- 所有测试必须通过
- 若失败，修复代码或测试，再次运行直到全绿

**步骤 5：实机验证**
- **必须**真的操作真实设备或模拟器
- 操作真实 BOSS APP（需要真实账号/会话）
- 通知用户并得到明确确认后再操作（见项目根 AGENTS.md 第五节"本项目阶段验收约定"）
- 验证项：
  - 新功能是否工作（例如消息是否真的发出、接收方是否看到）
  - 页面识别是否准确（例如列表识别、按钮定位）
  - 是否有已知限制文档未提及的缺陷（例如某场景下页面标识变化）
  - 错误处理是否按预期（例如网络超时、权限不足）
  - 副作用是否符合预期（例如点击后页面是否跳转）
  - 操作是否有实机特殊场景（例如页面过渡、浮层遮挡）
- 实机失败 → **不宣称完成**，保留现场、截图、日志，报告具体失败项和环境

**步骤 6：合并与记录**
- 实机验证通过 → 更新 AGENTS.md 中该功能的「已知限制」和「真机校准」
- 合并到 base branch（通常是 main）
- 若合并后需复验 → 再跑一遍 `python -m unittest` 确保合并后仍绿

### 禁止事项（违反即回滚）

| ❌ 不要做 | ✓ 改为这样做 |
|---------|----------|
| 实施时才发现依赖的下层未实现或有限制 | 实施前检查完整依赖链，停下来提问 |
| 单测通过就宣称完成 | 实机验证通过才算完成；验证失败保留现场报告 |
| 在代码里埋 `TODO` / `FIXME` | 在设计文档里明确标注「已知限制」或「待后续」 |
| 自行补全范围、扩大功能到工作流/模型 | 权衡不清时停下来提问；本目录职责不含决策/工作流/持久化 |
| 假设某个限制「以后可能消失」 | 明确写在文档和代码注释里，不预留额外逻辑 |
| 盲目重放页面操作 | 页面变化后重新读取，确认状态后再继续 |
| 实机失败但宣称成功 | 保留现场、截图、日志，报告具体失败项和环境 |

2026-12-07 内嵌卡与顶部动作（离线合成，未实机）：新增 `shortcuts.py` 与 `tap/confirm/cancel_chat_shortcut`；`navigation.dialog_roots` 排除消息流内嵌卡片后再识别弹窗，`recovery.dialog_candidates` 复用同一子树。单元测试覆盖内嵌卡片保持 CHAT、真实外层弹窗仍为 DIALOG、卡片按钮非弹窗候选、顶部精确标签/同边界祖先定位与歧义拒绝。未连接真实手机或真实 BOSS 页面。

## 同步维护要求

新增、删除、改名或修改本目录业务动作时，必须同时更新本文件（actions/boss/AGENTS.md）和 `docs/BOSS直聘_第二层业务动作_设计说明.md`，保持索引、接口签名、已知限制和真机校准的一致性。

2026-12-11 `open_conversation` 丢失点击的一次有界重试（离线合成验证，未实机）：第一次点击后的两次读页都必须仍为原 `PageKind.MESSAGES` 且 Activity 相同；随后重读最新列表并按同一身份唯一定位，只有最新列表仍为同 Activity 消息列表才补点一次。总点击不超过两次；弹窗、CHAT、其他页面、最新行缺失/歧义、unknown 均不重放。补点后沿用两次读页核对，未进入 CHAT 返回 `navigation_not_confirmed` 并保留 `effect_may_have_occurred=True`。合成假设备覆盖补点后成功及身份核验、两次点击均无效、弹窗不补点、重定位歧义/缺失不补点；未操作手机或真实业务库，未实机验证。
# P2 会话采集接口补充

`read_conversation` 与 `scroll_conversation` 可传 `expected_ref`，按该身份核对读取的聊天页。滚动还核对滚动前页面。`ConversationView.history_start_visible` 记录聊天 XML 中明确的起点标志。设备是否提供该标志仍待校准。

2026-12-10 会话身份统一（代码已改，未实机）：删除 `ConversationRef.stable_id` 及其 XML 属性读取/优先匹配分支。列表只从 `tv_msg` 读取预览，`ref.message_id = sha256(预览原文 UTF-8).hexdigest()`（缺预览为 None）；有公司时 `conversation_identity` 为公司+联系人，缺公司时为联系人+预览哈希，职位/旧行号/坐标不参与身份。B3 定位、打开前重定位、重复行判定、跨屏重叠与 B4 删除/邻居核验共用该函数；同公司同联系人即使职位或预览不同也按同一身份处理。聊天页继续核对可见联系人/公司，发送不再核对职位文本；列表预览哈希不冒充聊天消息的平台 ID。旧快照读取仅忽略淘汰字段，不新增平台 ID 回退。相关既有测试定义已同步，未运行测试、未操作手机。
