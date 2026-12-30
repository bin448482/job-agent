# actions/boss/messages/ 目录指南

2026-12-30（第三次）历史元数据节点与解析几何裁切兼容（离线实施，未实机）：实机底部初始视口向上慢滚一帧即 `history_view_incomplete`。现 `chat.py` 新增共享 `_is_system_metadata_text`（纯日期/时间/送达/已读等元数据文本）；无 `tv_content_text` 气泡且内容仅为元数据的 TEXT 行（含方向属性不明的日期/状态节点）归类 `SYSTEM`，扫描层对无平台 ID 的同类元数据消息按 `SYSTEM` 上下文处理，不冒充人工入站/出站；`models.Message` 新增默认 `False` 的 `geometry_clipped`，解析器对所有明确越界节点标记，`_message_clipped_by_viewport` 优先用行自身 bounds（无行 bounds 才回退可见后代包络）避免大卡片子节点越界误标整个视口；消息容器检测/卡片锚点/滚动换点重试合同不变。仅合成 XML/临时库验证，未操作真实手机。


2026-12-30 聊天消息容器卡片锚点与滚动被卡片拦截换点重试（离线实施，未实机）：实机长会话夹有职位详情/联系人名片/竞争者 PK 等大卡片，历史扫描仍 `history_viewport_gap`。现 `chat._message_recycler` 优先 `mRecycleView`，否则取唯一可滚动 RecyclerView（`_message_nodes`/`_viewport_bounds` 共用）；RecyclerView 行除 `tv_content_text`/`ll_card_view` 外，带卡片/职位/名片/PK/详情/图片/语音语义标记或方向明确的标签容器也解析为消息/上下文节点（顺序保留），连续无文本卡片行按上下文空节点保留；`_message_type` 识别这些卡片容器为 `CARD`（不误当人工文本）。`scroll_conversation` 在显式 `swipe_fraction`/`swipe_duration_ms` 小步慢滚遇到视口完全未移动（被大卡片等区域吞掉手势）时，最多用 3 个落点（居中、左边缘偏下、右边缘偏上）有界重试，全部无进展返回最后视口供调用方按无进展拒绝；默认滚动单次手势与既有行为不变，trace 仍只记脱敏数值。仅合成 XML/替身/临时库验证，未操作真实手机。



2026-12-28 短列表顶部搜索框边界证据修复（离线实施，未实机）：实机 BOSS 消息列表顶部没有“顶部”文字标签，旧 `_boundary_evidence` 仅识别“顶部”/top 标签和底部页脚，滚回顶部后仍 `top_evidence=None`/`top_reached=None`，短列表 `scroll_list` 无进展仍报 `partial/list_scroll_no_progress`。现 `list_parser._boundary_evidence` 在页面为 `MESSAGES`、唯一可见 `et_input`（EditText）搜索框仍显示占位符 `搜索联系人、公司、聊天记录`、位于行子树外且 bounds 在屏幕内并处于 RecyclerView 视口上方/页面上部时输出 `top_evidence="top_visible"`；隐藏节点/祖先、行内搜索框、离屏、已输入其它文本的搜索态和非消息列表页面均不作顶部证据，搜索框随列表滚离顶部消失时 `top_reached` 不再为 True；原“顶部”/top 标签与 `tv_foot`/底部文字识别保持不变。仅合成 XML/替身验证，未操作真实手机或正式库。

2026-12-28 短列表隐藏筛选入口判定修复（离线实施，未实机）：实机清理旧会话后短列表只剩当天少量会话，XML 含 RecyclerView 与全部/新招呼等 tab 但完全没有 `tv_filter`/`ll_filter_container`，旧解析因 `active is None` 输出 `filter_state_unknown`，阻断 `inbox reply`、收尾筛选恢复与拒绝删除。现 `list_parser._list_page` 在页面为消息列表、存在 RecyclerView 且 XML 明确无可见 `tv_filter` 与 `ll_filter_container`（`filter_absent`）时判未筛选：`filter_active=False`、`filter_source="unfiltered"`、`filter_mode="all"`，并保留 `filter_control_absent` status_evidence 与角标/截图未读识别；页面出现筛选控件但标签非“筛选/取消筛选”（或仅存在面板容器/非消息列表/无 RecyclerView）仍保守判 `filter_state_unknown` 阻断。有激活筛选时原有取消/恢复语义不变；仅合成 XML/PNG/替身验证。

2026-12-27 发送后键盘残留草稿修复（离线实施，未实机）：实机 `inbox reply` 成功后输入法恢复默认 IME 时键盘仍弹出，后续聊天核对滚动的全屏滑动落到数字键盘而插入未发送草稿字符 `5`。现 `restore_input_method` 在明确输入法可见时安全 BACK 收起键盘（隐藏/未知不按键）；`scroll_conversation` 将手势限制在当前聊天的消息视口 `gesture_bounds` 内避免键盘区域（无边界 XML 保持原全屏算法，默认手势测试不变）；`chat_input_is_empty(xml)` 严格判断唯一输入框为空/占位（损坏、歧义、非空返回 False），供 Inbox 发送后核对拒绝残留草稿；`send_text` 输入全文/草稿替换/续发、单次点击、unknown 不重放语义不变，不自动发送或清除未知草稿。

2026-12-26 开聊后聊天页不误判不匹配建议层（离线实施，未实机）：实机 `start_conversation` 点击立即沟通成功进入 `CHAT` 后，聊天页含 `tv_desc`/`tv_reason`/`btn_go`/`iv_close` 通用字段且无不匹配标题，旧逻辑在 after-effect 误判 `job_match_suggestion_unrecognized` 并记 unknown。现 `start_conversation` 的开始前/点击后（含继续沟通异步复查）建议层检测仅在 BOSS `JOB_DETAIL`/`DIALOG` 页面执行；`CHAT` 或其它非详情/非弹层页面直接跳过并继续既有成功路径（身份/联系人/返回 `ConversationStartResult`）。配合 `navigation.job_match_suggestion_dialog` 仅把 `cl_match_sheet` 独占容器或带建议标记的 `tv_desc` 作为标题不符的 `unrecognized` 证据，普通聊天/详情/弹窗的通用字段返回 `absent`；真实不匹配弹层仍只点唯一 `iv_close` 关闭并返回 skipped/`job_match_suggestion`，绝不点 `btn_go`，歧义/标题不符/关闭未证实仍保守失败。

2026-12-26 不匹配建议层跳过（离线实施，未实机）：`send.start_conversation` 开始前/点击后（含继续沟通异步复查）遇到 `navigation.job_match_suggestion_dialog` 非 `absent` 时，仅经 `jobs._dismiss_job_match_suggestion` 点击唯一 `iv_close`（禁止 `btn_go` 与其它按钮）并核验回到职位详情，返回 `ConversationStartResult(status="skipped", reason="job_match_suggestion", evidence=...)`，不登记会话、不进入发送；结构歧义/标题不符/关闭未证实按 `job_match_suggestion_ambiguous`/`unrecognized`/`close_unverified` 保守失败，点击后 `effect_may_have_occurred=True`。`models.ConversationStartResult` 新增默认字段 `status`/`reason`/`evidence`，旧四参构造与既有成功/已有会话语义不变；普通 dialog 确认、登录页、`communication_action_unavailable` 与 unknown 不重放合同不变。

2026-12-26 聊天滚动可选小跨度慢速参数（离线实施，未实机）：`chat.scroll_conversation` 增加可选 `swipe_fraction`（0.1–0.5）与 `swipe_duration_ms`（100–2000 毫秒整数），`runtime._swipe` 按需使用指定跨度/时长；校验复用/新增 `actions.boss.types` helper，拒绝 bool/非整数/越界，非法值在读取设备或手势前 `ValueError`。未传参数时保持既有聊天 25%–75% 跨度与 300ms 默认，列表/导航/清理既有调用与证据格式不变；`BossActions.scroll_conversation` trace 仅记录可选数值参数，不含 XML/正文。仅合成 XML/替身验证。

`actions.boss.messages` 是 BOSS 会话列表与聊天动作的兼容包：原单体消息动作模块已按职责拆入本目录（旧单体文件已删除，`actions.boss.messages` 现为包），`__init__.py` 重新导出旧公开契约与既有引用/测试 patch 符号。`tests/test_boss_messages_package_compat.py` 断言子模块集合、每个函数/类只在唯一子模块定义且兼容包导出同一对象。

## 目录职责

实现 B2 沟通/身份/输入/发送增量核验、B3 筛选应用与恢复、会话列表解析/滚动、聊天打开/读取/滚动、消息与会话只读定位、角标/截图未读证据与 PNG 解码；复用 `actions.boss.types`、`actions.boss._xml` 与已绑定 device 接口，不实现 ADB、工作流顺序、模型决策或业务库持久化。

## 文件索引

- `__init__.py`：兼容导出；`_MessagesPackage` 在替换包属性时同步已导入子模块的符号，保持既有测试 patch 生效。
- `models.py`：BOSS 会话列表与聊天的数据模型、会话筛选/类型枚举和动作结果类型（`ConversationRef`、`ConversationSummary`、`Message` 含默认关闭的边界/几何裁切标记 `boundary_clipped`/`geometry_clipped`、`ConversationStartResult` 的跳过状态/原因/脱敏证据字段、`SendTextResult` 等）。
- `png.py`：解码配对截图 PNG、校验行过滤器与计算小角标区域红色像素。
- `identity.py`：归一会话身份（公司+联系人，依次回退联系人+职位、联系人+预览 SHA-256）、匹配列表行与会话引用、计算跨视口重叠引用。
- `list_parser.py`：解析会话列表 XML/截图，生成会话摘要、筛选状态与边界证据；缺失筛选控件/容器且页面为带 RecyclerView 消息列表时判未筛选（保留 `filter_control_absent`），控件存在但选中态不明仍 `filter_state_unknown`；消息列表顶部唯一可见 `et_input` 搜索框（占位符、行外、屏幕上且在列表视口上方）作为 `top_visible` 证据，隐藏/离屏/行内/已输入文本/非消息页不误判；HR/SYSTEM 分类与未读角标证据。
- `runtime.py`：消息动作共享的页面读取、错误构造、列表快照、`before` 复用守卫与滚动原语（`_swipe` 支持可选 `swipe_fraction`、`swipe_duration_ms`、聊天视口落点 `gesture_bounds` 与内部 `gesture_variant` 换点重试，默认 300/800ms 与居中坐标不变；全屏/无边界保持原坐标算法）。
- `filters.py`：`set_conversation_filter` 面板定位/选项轮询/确认与失败收尾，`restore_conversation_filter` 清除已激活筛选、保留已激活状态与遮挡恢复。
- `listing.py`：`read_conversation_list` 配对截图读取与 `before` XML 复用、`scroll_conversations` 方向/手势/进展与边界证据。
- `chat.py`：解析聊天视口消息方向/类型/正文，定位 `mRecycleView` 或唯一可滚动 RecyclerView 中的气泡、非消息卡片/名片/PK/图片/语音上下文行（含连续无文本行，按卡片语义标记归 `CARD`），纯日期/时间/送达/已读元数据文本（`_is_system_metadata_text`）在无气泡或方向不明时归 `SYSTEM`；按行自身 bounds（缺失回退可见后代包络）与 RecyclerView/根视口交集（允许屏幕外负坐标的局部解析）识别视口首尾被边界裁切的节点写入 `Message.boundary_clipped` 并标记 `geometry_clipped`，内部越界节点记 `message_geometry_clipped`，无 bounds 证据不猜测；核验聊天身份，`open_conversation`/`read_conversation`/`scroll_conversation` 与列表复用重试；`scroll_conversation` 以当前聊天视口 `gesture_bounds` 限制手势落点（无边界 XML 回退全屏原算法），可选 `swipe_fraction`/`swipe_duration_ms` 供历史扫描小步慢滚（显式小步慢滚视口完全未移动时最多换 3 个落点有界重试，默认调用保持单次手势不变）。
- `send.py`：`start_conversation` 沟通开始与不匹配建议层安全关闭跳过、输入草稿哈希与替换保护、`send_text` 输入全文/发送前预留/单次点击/输入消费/唯一新增出站核验、`chat_input_draft_sha256`、`chat_input_is_empty`。
- `locate.py`：`locate_message`/`locate_conversation` 只读定位、匹配/歧义/预算与短哈希键。
- `AGENTS.md`：本目录职责、索引与维护要求。
- `CLAUDE.md`：仅通过 `@AGENTS.md` 转引本指南。

## 约束与合同

- 外部与测试继续通过 `from actions.boss.messages import ...` 或 `actions.boss.messages.<子模块>` 引用；`__all__` 仅保留既有公开导出名单，旧符号不删除。
- 每个函数/类只在一个子模块定义，`__init__.py` 不复制实现；新增或移动符号时同步 `__init__.py` 兼容导出与 `tests/test_boss_messages_package_compat.py`。
- 发送、筛选恢复、身份、草稿保护、unknown 不重放与证据复用合同不变；不在本目录实现 ADB 或写业务库。
- `Message.boundary_clipped` 仅由明确几何边界证据标记当前视口首/尾被裁切的局部消息节点（默认 False，普通读取/核对不消费该字段）；视口内部越界节点保留 `message_geometry_clipped` 不完整标记，缺少 bounds 时不标记，不按固定像素或猜测放宽。
- 本目录职责与文件变化同步 `actions/boss/AGENTS.md`。

## 验证

在仓库根运行 `python -m unittest discover -s tests -v`（已覆盖相关测试）；定向兼容检查为 `python -m unittest tests.test_boss_messages_package_compat -v`，行为测试位于 `tests/test_boss_messages/`。
