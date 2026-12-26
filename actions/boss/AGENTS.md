# actions/boss/ 目录指南

2026-12-26 新职位开聊后聊天页不被误判为不匹配建议层（离线实施，未实机）：实机 `start_conversation` 点击立即沟通成功进入 `CHAT` 后，聊天页里的消息卡片/关闭控件等含 `tv_desc`/`tv_reason`/`btn_go`/`iv_close` 通用字段，旧 `job_match_suggestion_dialog` 在无不匹配标题时仍返回 `unrecognized`，`start_conversation` 的 after-effect 检测据此抛 `job_match_suggestion_unrecognized` 并记 unknown。现 `job_match_suggestion_dialog` 仅在存在建议层独占容器 `cl_match_sheet` 或带“建议完善简历/沟通其他职位”标记的 `tv_desc` 且标题不符时返回 `unrecognized`；只有 `tv_desc`/`tv_reason`/`btn_go`/`iv_close` 等通用字段的普通聊天、普通职位详情与普通弹窗返回 `absent`。`start_conversation` 的开始前/点击后（含继续沟通异步复查）建议层检测仅适用于 BOSS `JOB_DETAIL`/`DIALOG` 页面；成功进入 `CHAT` 等其它页面时跳过建议层识别并继续既有成功路径（身份/联系人/返回 `ConversationStartResult`），不登记跳过也不误点。真实“与职位要求不匹配”弹层仍按唯一标题、说明和唯一可点击 `iv_close` 只关闭并返回 skipped/`job_match_suggestion`，绝不点 `btn_go`；标题不符但保留 overlay 独占字段仍保守 `unrecognized`，结构歧义仍 `ambiguous`。

2026-12-26 新职位“与职位要求不匹配”建议弹层识别与安全关闭（离线实施，未实机）：`navigation.job_match_suggestion_dialog` 按唯一 `tv_title=与职位要求不匹配`、唯一含“建议完善简历/沟通其他职位”的 `tv_desc` 与唯一可见可点有效 bounds 的 `iv_close` 识别建议层（`ready`/`ambiguous`/`unrecognized`/`absent`），`_classify_ui` 仅对已识别 `JOB_DETAIL`/`DIALOG` 附加结构标记供紧邻读页观察变化；普通 dialog、登录页、任意弹窗或其它标题保持原合同不被当作该建议层。`jobs._dismiss_job_match_suggestion` 只点击唯一 `iv_close`（绝不点 `btn_go` 或其它按钮），关闭后核验回到职位详情且建议层消失，否则 `job_match_suggestion_close_unverified` 保守未知；`messages.start_conversation` 在开始前/点击后发现该层仅关闭并返回 `ConversationStartResult(status="skipped", reason="job_match_suggestion", evidence=...)`，不登记会话、不进入发送；结构歧义/标题不符/关闭失败按既有错误合同失败且点击后 `effect_may_have_occurred=True`。`BossActions.recover_job_match_suggestion` 只读核对遗留 unknown 现场：仅 BOSS 职位详情（详情 Activity 弹层仅含弹层节点时允许关闭后复核身份）、职位身份与记录一致、结构完整时点击唯一关闭一次并复核；弹层缺失/页面或身份不符/歧义/关闭未证实抛稳定错误且不写库。现有登录、普通 dialog 确认、job_closed、unsupported 与 unknown 不重放合同不变；仅合成 XML/替身验证。

2026-12-26 聊天滚动可选小跨度慢速参数（离线实施，未实机）：实机 `inbox reconcile-reply --confirmed-sent` 向上历史扫描沿用聊天默认 300ms 快速手势和 25%–75% 跨度，一次滚动可能因惯性跳过多条消息导致相邻完整消息无重叠而 `history_viewport_gap`。现 `BossActions.scroll_conversation` 与 `messages.chat.scroll_conversation` 增加可选 `swipe_fraction`（0.1–0.5）与 `swipe_duration_ms`（100–2000 毫秒整数），`messages.runtime._swipe` 支持可选手势时长；非法值在设备读取/手势前 `ValueError`（拒绝 bool/小数/字符串/越界），未传时保持既有聊天 25%–75% 跨度与 300ms（列表默认 800ms）行为完全不变，`scroll_conversations`/导航/清理/普通 verify/tail proof 调用不变；trace start 仅记录数值型 `swipe_fraction`/`swipe_duration_ms`，不记录 XML/正文。`workflows.boss.inbox_verify` 仅 confirmed-sent 历史扫描传 `0.2`/`900` 小步慢滚，仍逐屏校验完整消息稳定键重叠与无缺口，重叠缺失仍 `history_viewport_gap` 零写库。仅合成 XML/替身验证，未实机复验。

2026-12-25 启动瞬态 unknown 页有界重读（离线实施，未实机）：实机 `auto run` 启动后 BOSS 已在前台职位页但首帧识页为 `unknown`，`open_messages` 复用该 unknown 快照并在约 0.2 秒内抛 `unsupported_page`，导致未读流程进入 C 类待审核停机。现 `enter_app`/`open_messages` 对 BOSS 包内 `UNKNOWN` 在动作共享剩余预算内以小间隔重读最新前台与 XML（不复用旧 unknown 快照），识别为 `home`/`jobs`/`messages`/`chat`/`job_detail` 后按既有导航合同继续；登录页、真实弹窗、持续到预算耗尽仍 unknown、持续非 BOSS 前台仍按既有 `unsupported_page`/`launch_not_confirmed`/超时及 `effect_may_have_occurred` 合同失败，不点击、不扩权。`open_messages(before=...)` 仅复用已识别类别、XML 非空且前台包/Activity 与本地重分类一致的快照；unknown/登录/弹窗/失效快照一律重新读取。`read_page_snapshot` 等返回 `(PageState, XML)` 的动作 trace `result_summary.page_kind` 现记录实际识页类别而非 null。仅合成 XML/PNG/替身与临时日志验证，未操作真实手机/正式库。

2026-12-25 聊天视口边界裁切证据（离线实施，未实机）：实机长会话聊天底部滚到最新时，首/尾被视口边界裁切的局部消息节点会解析为空正文/UNKNOWN 或内部越界，旧历史扫描将其判 `history_view_incomplete`。现 `messages/chat.py` 的 `_parse_chat_bounds` 局部容忍负坐标解析节点/视口边界，`_viewport_bounds` 取根与 RecyclerView（或唯一可用者）交集，`_visible_bounds` 汇总可见后代包络并跳过 `visible-to-user=false`；`_view_from_xml` 仅在当前消息序列首/尾且几何与视口相交并越界时标记 `Message.boundary_clipped=True`（默认 False），视口内部越界节点仍记 `missing_or_truncated=message_geometry_clipped`，缺边界证据不标记；普通读取、身份核验、发送与记录合同不变。仅合成 XML/临时库验证，未操作真实手机或正式库。

2026-12-25 会话行 HR/SYSTEM 分类修复（离线实施，未实机）：实机未读筛选下 HR 行预览含 `System design` 被 `_summary_from_row` 旧 `_SYSTEM_MARKERS` 全文子串匹配误判为 SYSTEM 并计入 `system_skipped`，导致真实红点 HR 会话未成为候选。现系统标记只从非聊天预览、非容器汇总的叶节点标题字段收集（`tv_msg`/`tv_content_text` 等预览正文不参与），英文标记按词边界匹配；显式 `system`/`notification` 行类型始终优先 SYSTEM，有明确 HR 结构字段（联系人/公司/职位或 hr/recruiter 行类型）时优先 HR，不再因预览或标题出现 `system`/`新职位`/`系统通知`/`new job` 降级；真正无 HR 结构的系统卡片仍按标题标记归 SYSTEM 跳过。`_row_candidates` 对无 `tv_name` 的系统行使用同一严格字段范围。仅合成 XML 验证。

2026-12-25 未读筛选生效与红点识别修复（离线实施，未实机）：`messages.set_conversation_filter` 只从 `ll_filter_container` 内定位可见选项，点“确定”后最多补读两次（有界轮询）等待筛选真正应用；若仍返回含未处理已读 HR 行或复用前已读行的旧“全部”列表，保留 `filter_content_unconfirmed` 状态证据供工作流保守报覆盖未证明，而非当作已完成。列表边界证据只承认与 RecyclerView 视口有交集的页脚/边界节点，离屏 `tv_foot` 不再证明到底；小角标容器（非包住头像的大空容器）可直接按配对截图红点确认未读，`badge_view` 容器上的纯数字计数也作为可见未读计数。仅合成 XML/PNG/替身验证。

2026-12-24 Inbox 用户确认清空草稿入口（离线实施，未实机）：`messages.send_text` 新增可选 `required_replace_draft_sha256`（小写 64 位 SHA-256）并经 `actions.py` facade 透传；提供该值时发送前两次读屏（准备输入法前与输入前刷新）都要求输入框非空草稿精确匹配该哈希，草稿在期间改变、消失或变成其它草稿一律 `draft_present` 拒绝且零输入零点击、不误清空；普通 `replace_verified_draft_sha256` 行为保持不变。`chat_input_draft_sha256` 仍只读提取哈希不返回正文。仅合成 XML/替身验证。

2026-12-24 卡片容器消息分类（离线实施，未实机）：`messages._message_type` 先按卡片资源/语义标记判定 `CARD`，再识别 `tv_content_text` 文本气泡；带 `tv_content_text` 的卡片容器（顶部动作请求/附件卡等）不再被误归类为人工文本，普通文本气泡仍为 `TEXT`。不改变方向、顺序、正文提取或其他消息类型判定。

## 目录职责

承载 BOSS 直聘 B0 导航、B1 职位、B2 沟通发送、B3 会话读取及 B4 单会话删除。复用绑定 device 公共接口，不实现任意 ADB、工作流引擎、模型决策或业务库持久化，导入路径 actions.boss。

## 当前结构

- `__init__.py`：公共 facade、恢复证据/候选/关闭语义、职位/会话、列表与错误导出。
- `types.py`：PageState/PageKind、结构化错误、来源/目标、恢复/确认结果、DeleteConversationResult、MessageLocation、ConversationLocation、共享泛型 ListPage[T]。ListPage 原始 ui_xml 与配对 screenshot 为可选且 compare=False/repr=False，不进入相等性或日志。
- `actions.py`：薄 BossActions facade，统一 BOSS operation ID/总预算/trace，公开 B0–B4、筛选恢复、`recover_job_match_suggestion` 遗留现场核对及取证/弹窗确认；屏幕尺寸仅实例内缓存，读取失败不缓存。
- `navigation.py`：保守识页、最新 XML 入口、通知来源/导航/共享截止和父子 trace；dialog_roots 排除消息流内嵌卡后识别真实弹窗及严格交换确认框。
- `jobs.py`：当前视口职位列表/详情、唯一重定位、有限滚动和同次点击取证；详情仅 partial，不声称完整 JD。
- `messages/`：兼容包（旧单体消息模块已删除，`__init__.py` 重新导出旧公开契约与测试 patch 符号并同步子模块属性）；子模块 `models.py`/`png.py`/`identity.py`/`list_parser.py`/`runtime.py`/`filters.py`/`listing.py`/`chat.py`/`send.py`/`locate.py`，详见 `messages/AGENTS.md`。覆盖 B2 沟通/身份/输入/发送增量核验（含用户确认草稿哈希的严格发送前匹配与 `draft_present` 零触碰）；B3 筛选应用/恢复、列表配对证据/三态未读、聊天视口（卡片容器优先归类 `CARD`，含 `tv_content_text` 也不改判人工文本）、只读定位与有界滚动。
- `shortcuts.py`：顶部简历/微信/电话入口与真实确认/取消；精确标签、独立按钮边界定位、入口状态和简历已发送系统行分类（含「您的附件简历…已发送给Boss」，「请求已发送」不算）。
- `cleanup.py`：按最新列表唯一身份长按目标、菜单归属、同联系人确认及删除后目标/邻居核验；不判天数、未读/拒绝资格，不写业务审计。
- `recovery.py`：配对取证、确定性 UiCandidateId、真实弹窗唯一关闭/知悉确认，排除内嵌卡。
- `messages/AGENTS.md`：`messages` 兼容包的职责、子模块索引、兼容导出与验证入口。
- `AGENTS.md`：本目录职责、索引、现行合同与维护要求。
- `CLAUDE.md`：仅通过 @AGENTS.md 转引本指南。

## 公共入口、身份与证据

- BossActions(device, *, boss_package=...) 使用已绑定设备，默认包 com.hpbr.bosszhipin。B0：inspect_page/read_page_snapshot/enter_app/open_messages/open_jobs/return_to/return_to_snapshot；B1：read_job_list/scroll_jobs/open_job/read_job_detail；B2：start_conversation/send_text/recover_job_match_suggestion；B3：set/restore_conversation_filter、read_conversation_list/scroll_conversations、open_conversation、read/scroll_conversation、locate_message/locate_conversation；B4：delete_conversation；顶部：tap/confirm/cancel_chat_shortcut；恢复：capture_recovery_evidence/acknowledge_dialog。每次动作共享调用方总预算，helper 首参 actions，关键字 deadline/operation_id，设备 trace 挂业务 operation。ConversationView.ui_xml、SendTextResult.ui_xml 为同次读取的瞬态原始 XML（compare=False/repr=False，不参与序列化或 trace），只供紧邻动作复用。
- conversation_identity/matches_conversation_ref 为列表定位、打开、歧义、跨屏重叠和 B4/邻居核验的共用来源：公司+联系人；无公司依次为联系人+职位、联系人+tv_msg 预览原文 UTF-8 SHA-256（ref.message_id，缺预览为 None）。有公司时职位/旧行号/坐标/淘汰 stable_id 不参与；同公司联系人即同身份。matches 对字段完整度不同的新旧引用保留联系人+预览精确回退，公司/职位冲突不回退。聊天核对可见联系人及公司（简称/全称互含容忍），不核对职位，不把预览哈希冒充平台消息 ID；旧快照只忽略淘汰字段，不新增平台 ID 回退。
- ListPage 仅当截图成功解码且尺寸与 XML 根配对时携带 PNG，否则保留 XML 与 screenshot_issue。parse_conversation_list(page, xml, *, screenshot=None, screenshot_issue=None, filter_source=None) 仅解析已有证据，不访问设备、不保证新鲜；page 必须 PageState，xml 必须非空 str，否则 ValueError。
- read_conversation_list(..., include_screenshot=True, before=(PageState, XML)|None) 默认配对；False 跳过截图，截图字段 None，未读证据 screenshot_skipped、unread=None，行身份/筛选解析继续。before 仅接受 BOSS 消息列表页、非空 XML，经一次前台读取核对包名/同 Activity 并重新分类仍为 MESSAGES 后复用 XML；截图仍重新读取并与 XML 配对，缺失、类型/前台/页面/XML 变化、截图失败或配对失败一律回退完整读取，不复用陈旧截图。PNG 先校验头/解压/长度（仅接受 8 位 RGB/RGBA、非交错），像素由 Pillow 按需解码并缓存为逐行字节；损坏、截断、不支持格式、非法行过滤器或像素格式不符均收敛 screenshot_invalid，不向外泄漏解析异常；无唯一 badge overlay 不解码像素。
- read_page_snapshot 复用一次原前台/XML 读取，返回 (PageState, XML|None)。open_messages(before=快照)、set_conversation_filter(before=ListPage)、restore_conversation_filter(before=ListPage) 仅在证据可用且一次前台核对 BOSS 包/同 Activity 后复用；缺失/失效/设备错误回退完整读取。open_conversation(listing=...) 同样守卫，失败回退原读列表。B4 before 的前台不符则零删除 not_performed/unsupported_page，缺失/不可用才回退完整读取。return_to(before=(PageState, XML)) 与 return_to_snapshot 核对前台包/Activity/页面分类后复用初读并返回最终页面与 XML；缺失/失效回退完整读取，最终 XML 只供紧邻列表读取核对复用。tap_chat_shortcut/confirm_chat_shortcut 的 before=RecoveryEvidence 分别核对前台包/Activity、聊天或弹窗分类、截图尺寸、唯一顶部标签或确认语义与动作绑定；任一不满足回退完整读取，点击/确认仍只发生一次，旧帧不作为当前授权。
- 屏幕尺寸缓存只在一个实例内使用；同次运行不支持旋转，旧尺寸越界时 target_out_of_bounds 零点击，不放宽检查。页面变化后重读，不盲目重放。trace 不保存 XML/图片/聊天正文/原始参数，错误透传 device_operation_id 与 trace_available/trace_error；trace 不可用只标记 device_trace，不改变原业务结果。

## B0/B1 导航与职位合同

- 从外部前台仅启动一次 BOSS 后重读，再按最新 XML 唯一消息入口导航；启动/进入后 BOSS 包内暂态 `UNKNOWN` 在动作共享预算内小间隔重读新前台/XML 直到识别支持页面或预算耗尽，登录、弹窗、持续未知/非 BOSS 或入口歧义保留现场停止，不猜坐标/重复启动。`open_messages` 的 `before` 仅在已识别页面、非空 XML 且前台包/Activity/重分类一致时复用，unknown/登录/弹窗/失效时重新读取。只读导航可依据新现场修正复验，不能把沟通/发送/删除 unknown 不重放扩大为禁止所有导航复验。
- open_jobs(new_notice) 只认真实通知或已确认列表来源；无通知返回 no_notification，推荐不能冒称新职位，new_tab 尚不支持。通知标题包含“发布了新职位”且唯一才点；最多三次通知点击，每次重读并重新定位 bounds，仅仍 BOSS 消息页且通知唯一时补点；离开消息页立即进入最多五读/约十二秒落地核验，不再点通知，仍未离页 notification_stale/unknown。
- GeekInteractAllActivity 的“综合推荐”不证明推荐来源；无选中态时独立来源未知。由唯一通知进入并点一次唯一可点击新职位 tab、预算内出现职位卡才认 NEW_NOTICE；纯推荐、标签缺失/歧义、卡片未加载仍失败。底部 tab 三秒未变仅重读后补一次，仍失败 navigation_not_confirmed。
- return_to(messages) 在 CHAT 同次已读 XML 定位唯一可见/启用/clickable/有效 bounds 的 iv_back，排除消息流及隐藏祖先；命中点中心一次，新读最多两秒，MESSAGES 即返回。缺失/歧义/不可用或仍 CHAT 才回退 BACK，不二次点头部。BACK 共用最多四次预算，以当前已读快照为 before，每次按后两秒读页核验，未变复用新页；目标 jobs 却落 messages、异 APP/错误页报 navigation_wrong_page/unknown，耗尽 navigation_not_confirmed/unknown，不继续乱按或跳推荐。
- B1 从 recycler_view 行后代识别卡片，点击前按最新 XML 唯一身份重定位；有独立公司点击矩形时要求该区完整可见，整卡截断但公司区可见可点；无独立点击区才按整卡。越过视口边缘（含 4px 余量）最多三次有界滚动并重读，仍不可见 target_not_fully_visible/零点击；首次点击三秒未进入详情，仅仍列表时重读重定位后补一次，仍失败 detail_not_confirmed。目标丢失/不唯一明确失败并保留可能副作用。
- 不再比对列表/详情及详情/聊天展示字段；B1 只保留详情页类型确认与详情滚动 identity_conflict。B2 _restore_detail_fields 向上最多五次或视口不变恢复详情字段，不与列表比较；新职位发送 verify_identity=False，直接 send_text 默认 True 仍保留。职位/公司可由详情或列表补齐、联系人可由聊天头或详情补齐；仍缺失则 identity_unavailable，不返回无联系人成功对象，持久化另保留 conversation_contact_unavailable。
- 标题徽标与招聘者角色后缀归一（包含人才经纪人）；客户公司只剥离明确“客户公司：/客户公司:”标签。详情缺公司时仅非代理机构/人才经纪人/猎头的标题前段可作回退；聊天副标题纯角色不作公司，直接雇主角色可用职位卡 `tv_company_name` 补齐，猎头/人才经纪人/代理机构等代理角色的职位卡公司属于客户、不参与会话身份，仅按联系人核对。滚动前公司非空、滚动前后至少共享一段完全相同的非空 JD 文本锚点且明确不同来源时可保留雇主品牌，不建立品牌/法人别名；无共享 JD 文本锚点或显式公司冲突仍 identity_conflict。
- open_job(evidence_dir=...) 按操作 ID/点击次数写点击前列表 PNG/XML、卡/公司矩形、点击点、点击后详情 PNG/XML 与标注 HTML，仅本机诊断；未传不增加设备读取/文件。

## B2 沟通与发送合同

- start_conversation 先读详情字段再进入新沟通/已有聊天；“是否就新职位继续沟通/沟通新职位”唯一明确项记 new_job_contact，纯继续沟通 existing_conversation。该提示真实结构没有 dialog 资源，由 `cl_container`+`tv_title`+`tv_content`+`ll_buttons` 且唯一取消/沟通按钮识别为 DIALOG；点击继续沟通后客户端可能先显示旧会话再异步弹框，收尾前有界复查一次并唯一确认。开始前/点击后仅在 BOSS `JOB_DETAIL`/`DIALOG` 页面按唯一标题、`tv_desc`、唯一可点击 `iv_close` 非缺席的 `navigation.job_match_suggestion_dialog` 识别建议层，只点 `iv_close` 并核验回详情后返回 `ConversationStartResult(status="skipped", reason="job_match_suggestion")`，不点 `btn_go`、不登记会话、不发送；成功进入 `CHAT` 或其它非详情/非弹层页面时跳过建议层识别并继续既有成功路径，普通页面里的 `tv_desc`/`tv_reason`/`btn_go`/`iv_close` 等通用字段不当作建议层。结构歧义/标题不符（且保留 `cl_match_sheet` 或建议说明标记）/关闭未证实按错误合同保守失败（点击后可能副作用为真）。不再比对聊天展示字段，但必需字段可用性保留；已点击后身份错误属于可能副作用，工作流记 unknown 暂停，历史 unknown 不清除。`recover_job_match_suggestion` 仅用于遗留 unknown 的只读现场核对与唯一 `iv_close` 关闭：需 BOSS 职位详情页/Activity、职位记录身份字段一致、建议层 ready；关闭后再次核验回详情且身份仍一致，否则抛 `job_match_suggestion_*` 稳定错误不猜点击。
- send_text 默认 verify_identity=True，显式 False 只跳过展示身份核对；两种口径都要求 CHAT、唯一输入框、保留陌生草稿、输入全文正确、发送只点一次、输入消费和唯一新增我方同文消息核验。发送结束的最终聊天 XML 以 SendTextResult.ui_xml 瞬态字段返回（compare=False/repr=False，不写 trace/日志/业务库），仅供调用方紧邻 return_to 核对复用；异常或未完成发送不提供可复用 XML。发送控件可为 chat_functions 内输入同排、表情右侧唯一无 ID 纸飞机，空/占位不能作为发送条件。resume_verified_draft=True 仅供明确续接自己已核验未发送的同文草稿，默认 False；全文不同仍拒绝，不重新输入/清空，不省略发送前后核验。replace_verified_draft_sha256 仅接受小写 64 位 SHA-256 集合，供调用方凭业务库证据指明本系统此前自动输入且未发送的旧草稿；仅当输入框非空草稿哈希匹配时允许清空重输（正文与本次 text 完全相同则按已核验草稿直接发送），其它草稿仍 draft_present 且零触碰；`required_replace_draft_sha256` 供用户显式确认清空当前观察草稿时约束发送前输入法准备前后两次读屏都必须仍存在且哈希精确匹配，草稿改变/消失/变成其它哈希均 `draft_present` 零输入零点击、不误清空；不改变全文核验、单次发送与 unknown 不重放。`chat_input_draft_sha256(xml)` 只读提取唯一输入框非空草稿哈希（不返回正文，空/占位/损坏/不唯一返回 None），供确认未发出时保存残留草稿证据。
- 按最新 XML 编辑框中心聚焦，等 800ms 后广播，不查询 mServedView/不以 DecorView 认失败。若读回明确为空/完整占位，按最新 bounds 重聚焦、等 400ms，仅清空本轮待重试输入再输入一次；最多两次输入，陌生非空草稿不覆盖。占位仅按 hint 或完整已知提示精确相等判空（介绍自己回复率更高哦~、回复消息、和Ta聊一聊~ 及全角～），含这些字样的真实草稿不能子串判空；歧义保持 unknown。
- XML 全文明确时跳过零参 before_send；不一致/占位/输入字段不唯一才调用，True 可救援，False 为 input_review_rejected 且零发送，无钩子则 input_text_unconfirmed。on_input_verified() 在全文或救援通过后、点击前无条件供上层预留或只读复核，False 同样阻止发送；拒绝不记录发送基线/不点击。发送结果按完整消息正文匹配单条新增出站，支持多行及空行，不把拆行匹配成多条；发送前同文旧消息仍不算新增。无新增重试，旧零参 before_send 签名兼容。
- 输入后记录有序消息基线，发送只点击一次；文字只取 tv_content_text 气泡，头像左右绑定方向，送达状态不混入正文。成功须输入消耗、无失败/发送中、基线之后唯一新增我方同文；稳定 ID 仅辅助，无新 ID/时间可用有序序列、同文次数及尾部/其它锚点，纯同文无尾部证据 unknown。兜底 exact_tail_outbound 仍要求唯一新增文本全文相等、为末条、输入消耗、delivery_state=clear、latest_tail_visible 非 False、其 ID 未在基线出现；只在这些条件全满足时可省 fresh_id/sequence_evidence/baseline_tail/added_indexes 全一致要求。同文旧消息、多条歧义、失败/发送中/超时不算成功，send_dispatched 后不重试。
- 总预算预留五秒恢复输入法；无剩余预算不派发恢复，发送状态与恢复状态独立报告。输入 unknown 不点发送，发送 unknown 保留现场不自动重发。

## B3 列表、筛选与只读定位

- 行只从唯一 RecyclerView 的结构化会话容器发现；独立公司缺失可从 tv_position 的“公司 | 职位”拆分。行 bounds 优先容器，缺失/仅窄文本时用子树纵向范围及 RecyclerView 宽度（未知则最宽子树）推导完整行，complete_row/点击点共用；点击前仍唯一重定位。timestamp_text 保留 HH:mm/刚刚/今天/昨天/前天/周X/M月D日/YYYY-MM-DD 等平台原文，动作层不伪造 datetime。行分类：显式 `system`/`notification` 行类型优先 SYSTEM；有明确 HR 结构字段（联系人/公司/职位或 `hr`/`recruiter` 行类型）时优先 HR，不因预览正文或标题出现 `system`/`新职位`/`系统通知`/`new job` 降级；无 HR 结构字段的卡片才按非预览叶节点标题字段判 `visible_system_marker`，`tv_msg`/`tv_content_text` 等聊天预览不参与系统标记，英文标记按词边界匹配。
- unread 为 True/False/None；仅明确 XML 角标（含 badge_view 容器纯数字计数）或唯一小角标区域（独立 overlay 或非头像大空容器的小 badge_view）内配对截图红像素作证。隐藏/空容器、任意非角标数字/未标注小点、裁切/错位/缺图、矛盾信号均 unknown；无可用小角标区域 badge_subcontrol_unavailable，头像红像素不参与。[已读]/[送达]/[新招呼] 是我方出站回执，不证明我方已读。kind_evidence/row_evidence/unread_evidence 可追溯，不由 unread 推断 HR 意图。
- set_conversation_filter 接受 all/unread/read 枚举或当前实际标签；仅从 `tv_filter=筛选` 入口打开面板，激活筛选（`tv_filter=取消筛选`）的清除不经过该入口，须用 `restore_conversation_filter(original_active=False)` 单击唯一取消控件并确认 `filter_active=False`，不得把“取消筛选”误按“筛选”定位。面板目标选项最多等十秒（受总预算），容器出现但选项未渲染继续每次≤0.25 秒轮询；窗口耗尽先退出不再读。首轮无面板/目标且重读仍“筛选”时仅补一次，已面板或“取消筛选”不补。预算不足不越界；失败附 panel_container/node_count/has_target_option/attempts 脱敏 filter_diagnostics，不含正文/姓名/坐标。
- 选项定位只在已展开的 ll_filter_container 内查找可见 `ll_options`/精确 `tv_option_name`，容器外同名节点不参与；选项选中只表示选择，点确定后必须见 tv_filter=取消筛选 才认应用，返回 filter_source=unread/read/unfiltered/existing_filter 等真实来源；无 selected/checked 的平台标签只能核对列表变化或 filter_selection_unverified。点确定后列表可能仍停留旧“全部”视口：最多补读两次确认筛选内容，若仍含未处理已读 HR 行或复用前已读行则附带 `filter_content_unconfirmed`，由工作流报覆盖未证明；取消控件始终不显示时仍按 `filter_application_unconfirmed` 失败。点确定前失败先一次 BACK 关面板重读；已点确定后失败不得 BACK，保留可能副作用。
- restore_conversation_filter 保留启动已有筛选；原来未筛选时唯一取消控件仅点一次，新读 include_screenshot=False 列表确认 filter_active=False 并保留 XML。恢复时控件被面板遮挡可先 BACK 再重读一次，仍缺 filter_cancel_control_unavailable；XML 损坏/取消控件不可用回退原读页与 BACK 路径，零点击已恢复与原错误语义保留。该动作只清除到未筛选或保留已激活状态，不负责凭未知模式重新套用 unread/read；需要显式恢复原模式时由调用方在已知模式后调用 set_conversation_filter。
- scroll_conversations(direction, *, before=None, swipe_count=1, swipe_fraction=None) 的 down 浏览较旧、up 较新；before 复用当前视口避免前读，其 filter_source/filter_active 由调用方保证。swipe_count 只接整数 1–4（拒绝 bool/小数/字符串，零手势 ValueError），连续手势后只读最终视口。swipe_fraction 可选 0.1–0.5 的数值（bool/非数值/越界在零手势前 ValueError），按屏幕中心对称缩短手势跨度；未传保持既有 25%–75%，清理连续性遍历传 0.25 小步以保留相邻视口重叠。changed/viewport_id 忽略纯坐标变化，overlap_refs/overlap_complete 与边界只认明确行外标记；带 bounds 的边界节点须与 RecyclerView 视口有交集，离屏 tv_foot 不证明到底，视口内 tv_foot 近 30 天页脚仅证明当前可加载最旧端、不证明更早已扫描。无进展/局部列表不能报全量完成，滚动透传实际筛选来源。
- open_conversation 首次点击后约 1 秒新读，页面变化立即返回，否则再约 1.5 秒读，最多两读。两读均仍同 Activity 原 MESSAGES 时，仅重读最新列表并唯一重定位同身份后补点一次；总点击≤2，补点后同样两读，未 CHAT navigation_not_confirmed 且可能副作用。CHAT/弹窗/其它页面/行丢失/歧义/unknown 不补点。聊天头容器标记含 chat_header/conversation_header/conversation_title/cl_title；真实聊天页头部在 cl_title，消息流职位卡的同名 tv_title/tv_sub_title/tv_company_name 不参与头部身份。require_all 下联系人缺失仍 identity_unavailable；只显示联系人、公司缺失时按已核验联系人生效，不因公司不可见拒绝。
- read_conversation/scroll_conversation(expected_ref=...) 核对聊天身份，滚动也核对之前页面；`scroll_conversation` 另支持可选 `swipe_fraction`（0.1–0.5，居中对称跨度）与 `swipe_duration_ms`（100–2000 整数毫秒，慢速拖动降低惯性），未传保持 25%–75% 与聊天默认 300ms；非法值在读取/手势前 ValueError，trace 只记脱敏数值。history_start_visible 只记录 XML 明确起点，设备是否提供待校准。聊天保持文字、内嵌附件请求和独立平台提示的可见顺序。
- locate_message(*, ref=None, message_key=None, content=None) 只读当前 CHAT，非聊天/XML 缺失 unsupported_page；ref 可选身份核验。message_key（显式 ID）优先于 content，均 strip 后精确相等、非子串；唯一 found、多条 ambiguous 带 matched_count、缺失 not_found、空条件 found 且 message=None。结果含 page/message/短哈希 target_key，正文仅在 message.content；trace 只记条件是否存在及状态，不记原文。
- locate_conversation(ref) 只读列表，非 MESSAGES unsupported_page 且不翻页；唯一 found、多条 ambiguous，不挑一行。未命中先 up 到明确顶部/重复 viewport_id/changed=False/预算，再 down 到相同停止条件；未找到 not_found，预算不足另 budget_exhausted=True，scans 为实际滚动数。滚动传 before，零点击/打开/输入/发送/写库，结果/trace 不含聊天正文或原始联系人/公司。

## 顶部入口、真实弹窗与恢复

- 消息流 ll_card_view/llm_card_view/ll_more_button_view/ll_two_button_view 等整棵子树排除于 dialog_roots/候选；其中 dialog 按钮仍 CHAT。真实外层提醒仍 DIALOG，仅其内部可点。交换确认框须唯一交换标题、唯一 mExchangeText、唯一可点击取消/确认才纳入真实弹窗；继续沟通确认框须唯一 tv_title=温馨提示、tv_content 含“继续沟通”、ll_buttons 内唯一取消与“沟通新职位/继续沟通”，且不在内嵌卡片子树；附件预览按专有标题/独立按钮栏/外容器识别（接受「确定发送附件简历吗」和海外 HR 的「确定与对方交换简历吗？」跨境同意框），确认前核对动作种类与唯一按钮。
- tap_chat_shortcut 只接受 resume/wechat/phone，要求 ChatRoomActivity CHAT；只认消息流外可见 mTextView 精确“发简历/换微信/换电话”，同 bounds 最近 clickable 祖先或 mTempExchangeLayout 内仅该标签独立 clickable 按钮；点击优先用入口图标中心，图标不可用才用精确标签 bounds 中心，再退回按钮整块中心，一次点击。可选 before=RecoveryEvidence 只在核对前台 BOSS 包/同 Activity、页面分类 CHAT、PNG 尺寸等于当前屏幕尺寸、唯一顶部标签与会话键后复用其页面/XML/PNG，任一不满足回退完整读取；点击前后配对页面/XML/截图；DIALOG 为 preview_opened，仍 CHAT 为 click_unconfirmed（可能已请求）、离页 page_changed，不重放。确认仅允许真实弹窗内程序绑定唯一确定语义；confirm_chat_shortcut 的 before=RecoveryEvidence 另须通过前台包/Activity、弹窗分类、截屏尺寸与唯一确定语义/动作绑定复核，语义不符或失效回退完整读取，不把旧帧当当前授权。
- classify_top_entry_labels 只据唯一精确 XML，按电话/微信/简历视觉顺序返回 executable/requested/done；查看微信/查看电话为 done，缺失/重复/未知/XML 错误三项都 unknown。resume_already_sent 只认明确附件已发送/对方已同意已发送/已查看系统行，“附件简历请求已发送”不算。
- cancel_chat_shortcut 仅真实 DIALOG 内“取消/关闭/暂不/以后再说/不了”；多项 cancel_ambiguous、缺失 cancel_unavailable、CHAT already_closed，不点确认。点后需 CHAT，再以 expected_conversation 不可逆键或前后明确字段核对；缺失/不同 closed_unverified，不冒称回原会话。摘要仅页面类型/点击次数/身份状态/会话键/相对证据，不泄露标签/身份/正文。
- capture_recovery_evidence 返回新鲜 page/ui_xml/PNG/candidates，证据只随结果返回、不写 trace、不缓存旧证据。候选仅可见/启用/clickable/有效 bounds，ID 确定性来自 XML 身份（缺 ID 用 class）+bounds，可重读复现。同身份同边界合并为 ambiguous=True，不猜标签；dialog_candidates 仅最外层真实弹窗。
- acknowledge_dialog(candidate_id, expected_label=None) 先校验 UiCandidateId：1–32 字符、^[a-z][a-z0-9_]*$，拒绝其它外部文本进入 trace；重读 DIALOG 重算候选，只认恰好一个非歧义 ID。程序仅绑定“知道了/我知道了/关闭/关闭弹窗”为关闭/知悉；expected_label 若给定须完全相等，变化 candidate_semantics_changed。按原始新鲜节点计数全弹窗关闭/知悉目标恰为一，不可先去掉歧义再算；确定/删除/提交等未绑定语义即使唯一仍 candidate_unsupported。陈旧/多项/歧义/非弹窗点击前失败；成功只点一次再读，读失败为可能副作用 unknown 保留现场不重试。

## B4 单会话删除合同

delete_conversation(ref, *, timeout_s, before=None) 仅删除调用方指定单个目标。缺联系人或同时缺公司/预览哈希，零删除 not_performed/identity_incomplete。按以下顺序执行，每步后只重读一次、不等待轮询；下述菜单无副作用补长按是唯一例外。

1. 当前必须 MESSAGES，保存前台/XML/截图；不符 not_performed/unsupported_page，截图读取失败直接抛错，不造残缺证据。可用 before 在一次 BOSS 包/同 Activity 核对后复用，前台不符零删除，缺失/不可用完整读。
2. 最新 XML 共用 matches_conversation_ref 唯一重定位；缺失 target_unavailable、多项/身份歧义 target_ambiguous，零删除。
3. 目标最新行中心 long_press 850ms，记录 bounds。只有仍原 MESSAGES 且 XML 完全无置顶/删除项时可同点补长按一次，总≤2；菜单缺项/几何不符/歧义或页面已变不补。浮层可能独占而列表行消失，以长按前行作锚：最新 XML 恰好一个可点置顶与一个可点删除消息，取其共同祖先里离 hierarchy 最近且 bounds 有效者作外框（不是根 bounds、不是两个内缩选项并集，不换更深候选）。外框含两选项、宽小于行宽、包含长按点 x，并与行同水平带且纵向相交或相邻≤一行高。MESSAGES 可继续；overlay-only UNKNOWN 仅非空 package/activity 与之前完全一致且几何通过才局部放行，不改通用 classifier，其余 menu_identity_mismatch。缺项 menu_unavailable、多项 menu_ambiguous、无 bounds/全屏祖先/选项越界/几何不符零删除。点删除消息前放弃（含可证明无副作用的读失败）需一次 BACK 关闭浮层并重读确认 MESSAGES 和目标仍在；否则 menu_close_unconfirmed，不留未关浮层，前台包改变不盲目 BACK。
4. 删除消息只点一次，重读后必须唯一标准真实 DIALOG，或同 package/activity UNKNOWN 严格专有确认框。标准框标题含温馨提示、正文完整匹配“确认删除与…的聊天吗？”且归一后联系人与目标精确相等（只忽略空白和标点，不接受子串），唯一可点击取消/删除。专有框要求唯一可见 cl_container、其内唯一 tv_title=温馨提示 与 tv_content 全文 fullmatch 并归一后精确等于目标（非子串）；全页唯一 ll_buttons 内唯一取消/删除、无栏外按钮，标题/正文在容器内，按钮栏在其内或紧邻下方（水平投影交、纵向间距0–300px），外框并集非全屏。任一缺失/歧义/联系人不同/前后台变化/非专有 UNKNOWN 不确认、不删除、不点取消，保留现场；通用 classifier 不改 UNKNOWN。
5. 确认删除最多点一次，新读必须 MESSAGES、目标身份消失、删除前相邻锚点至少一个仍在。锚点从目标向上下各逐行找当前视口最近身份完整会话，可跨不完整邻行，不跨屏/不访问设备；无一有效锚点或删后都消失 unknown/anchor_missing，不把空集合当成功。先判目标还在再判锚点；全部满足 deleted，否则 unknown 且 confirm_clicks=1、effect_may_have_occurred=True。

effect_may_have_occurred 只在已点击确认删除仍未证明成功时为真；not_performed 必须零次确认删除。结果仅不可逆 target_key/page/before-menu-confirmation-after 证据/confirm_clicks(0/1)/副作用标记，不含联系人/公司/正文。资格及先审计后删除由上层 message_cleanup 负责；正式 CLI cleanup --delete 清除已有筛选、保持未筛选、不恢复原筛选，not_performed/unknown 审计后整批停止，unknown 不重试。真机已实际执行删除超期会话（本机数据库记录保留），但整批仍可能返回 `partial / top_not_verified`（列表顶部覆盖未证明），列表底部约 30 天边界与完整扫描覆盖尚未全量验收。

## 扩展、验证与同步维护

1. 写清新增动作、B0–B4 分类、支持/禁止范围及业务限制；检查 D1–D3 依赖是否实现且实机通过。缺支撑或限制不清先停止向协调确认，不能实施后补查，限制同步到上层动作设计；不在本目录实现数据库/工作流/模型逻辑。
2. 先更新 docs/BOSS直聘_第二层业务动作_设计说明.md 对应章节，写目标、功能、允许/禁止与原因、硬/依赖/已知限制、单元/集成/实机验证、facade 签名及返回结构；同步本指南索引/合同/限制。然后按 B0 navigation、B1 jobs、B2/B3 messages、B4 cleanup 实施；用途注释、方法 docstring、输入边界与既有异常类齐全，副作用 trace 标记与异常 effect_may_have_occurred 保留，不自行调用 ADB。
3. 独立功能新建/扩展合成 XML/mock 回归，已有功能复用/更新用例，不操作真机；素材可在 tests/testdata/boss/ 或测试文件。在根运行 python -m unittest discover -s tests -v，失败修正后重跑，不能把全绿当实机完成。
4. 按根第五节先通知并获用户确认，再在真实 BOSS 账号/会话/设备或模拟器验证功能、送达、识页/控件、漏记限制、网络/权限/超时、副作用和过渡/浮层特殊场景；先 doctor 与截图/XML/前台，视觉交叉核对。失败保留现场/截图/日志并报告环境与未测项，不报成功；通过后更新限制/校准再合并 base branch，需要时合并后复验。

不得埋 TODO/FIXME（应在设计明确待后续）、假设限制会消失而预留逻辑、自行扩大功能或盲目重放；权衡不清先问。新增、删除、改名、移动文件或修改动作时必须同步本指南与第二层设计，使职责、索引、接口、约束、验证命令、已知限制及校准一致。

历史日期流水、旧合同、原始验证结果和扩展示例仅留本机忽略归档；旧口径不覆盖本正文。B1 详情仍 partial，核心流程已有真机实测成果，但离线/单项/有限结果不代表剩余边界与异常情形已整体验收，红像素/设备起点标记等校准范围以实施计划为准。
