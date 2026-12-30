# tests/test_boss_messages/ 目录指南

BOSS 消息测试按主题拆分为本包（不再保留旧单体文件；兼容导入经 `__init__.py` 重新导出 `helpers` 中的常用夹具，供其它测试沿用旧引用）。全部测试只使用合成 XML/PNG、替身设备与假时钟，不读取 `data/`、`.env` 或真实画像/聊天/数据库，不连接真实设备或模型。

## 文件索引

- `__init__.py`：声明测试包并重新导出 `helpers` 中的常用合成夹具，兼容既有外部测试导入。
- `helpers.py`：共享合成 XML/PNG 编码器、未读筛选列表（含可选顶部 `et_input` 搜索框）、角标/聊天/确认框/详情构造器、不匹配建议弹层与详情叠加合成夹具、`_FakeDevice`、`_FakeClock`（共享 `tests.support.clock.FakeClock` 的兼容别名，保留固定 `now=1000.0` 语义）与 actions 工厂；仅组织合成输入。通用覆盖字段与建议层弹层分别转调 `tests.support.xml` 的 `generic_overlay_fields`/`job_match_suggestion_sheet`，不复制生成器。
- `test_badge_evidence.py`（13 方法）：未读角标/红点/计数证据、截图配对、PNG 行过滤器解码、损坏/裁切/错位/矛盾信号保持 unknown、无可用小角标区域边界，以及短列表缺筛选控件时按未筛选（`filter_active=False`/`filter_source=unfiltered`、保留 `filter_control_absent`）仍由 XML 角标或截图红点确认未读候选。
- `test_conversation_list.py`（14 方法）：`parse_conversation_list`/`read_conversation_list` 行解析、HR/SYSTEM 分类（显式行类型与 HR 结构优先，预览正文 `System design`/`新职位`/`system` 等词不降级）、公司/职位拆分、边界证据（消息列表顶部可见 `et_input` 搜索框作 `top_visible`/`top_reached=True`，隐藏/滚离/离屏/行内/聚焦输入态/非消息页不误判）与 facade 透传。
- `test_conversation_open.py`（18 方法）：`open_conversation` 角标消耗、身份核对、列表 `before` 复用、有界读取、首次点击后列表重定位补点一次与失败/歧义边界。
- `test_conversation_read.py`（11 方法）：聊天消息解析（含自定义大卡片/名片/PK 行、纯日期时间与送达元数据 SYSTEM 归类、连续无文本上下文与明确送达/已读状态 `delivery_status`，未读/发送中/失败/无状态不冒充送达，独立状态行不作为消息且不跨入站/卡片/带状态卡片附着）、`read_conversation`/`scroll_conversation` 视口身份核验、方向/类型/正文与 `before` 复用、聊天滚动默认单次手势与脱敏 trace、消息视口内手势边界，以及列表截图开关与 `before` 复用/回退守卫。
- `test_conversation_start.py`（23 方法）：顶部入口标签分类、`classify_top_entry_labels`、`start_conversation` 身份/真实确认框/`cl_container` 结构/已沟通继续沟通语义、点击立即沟通进入含 `tv_desc`/`tv_reason`/`btn_go`/`iv_close` 通用字段聊天页仍成功且不误判建议层、`job_match_suggestion_dialog` 对普通聊天/详情/弹窗通用字段返回 absent，以及共享建议层夹具独占容器/标题缺失/容器外通用字段边界、不匹配建议弹层只点唯一 `iv_close` 跳过（绝不点 `btn_go`）、结构歧义/标题不符/关闭未证实/普通 dialog/登录页保守失败与遗留现场 `recover_job_match_suggestion` 身份/证据核对（含聊天页通用字段仍 page_mismatch 零点击）。
- `test_filter_apply.py`（16 方法）：`set_conversation_filter` 面板容器内定位、选项轮询、确认、`before` 复用、旧“全部”视口 `filter_content_unconfirmed` 与失败收尾诊断。
- `test_filter_restore.py`（9 方法）：`restore_conversation_filter` 取消控件单击、未筛选确认、短列表缺筛选控件零点击只读确认、遮挡恢复、保留已激活状态与失败原因。
- `test_list_scroll.py`（8 方法）：`scroll_conversations` 方向/`swipe_count`/`swipe_fraction` 参数校验、进展/边界/视口重叠证据、`before` 复用、离屏 `tv_foot` 不证明到底，以及短列表无筛选控件滚动无变化时保留 `filter_control_absent`/视口页脚 `bottom_reached=True`/相同视口签名；顶部搜索框可见时 `top_reached=True`，滚离顶部搜索框消失后 `top_reached=None` 不误报顶部。
- `test_locate.py`（4 方法）：`locate_message`/`locate_conversation` 匹配、歧义、不支持页、预算与零点击边界。
- `test_send_text.py`（24 方法）：`send_text` 输入全文与占位判空、发送后追加无方向独立 `tv_status` 已送达行仍 performed 且不破坏新增差分、陌生草稿 `draft_present` 零触碰、`replace_verified_draft_sha256`/`required_replace_draft_sha256` 严格匹配、输入失败/歧义救援、`on_input_verified`/点击前预留、单次发送/输入消费/唯一新增出站（含同文历史存在但新增多条同文出站仍 `unknown/new_outbound_message_ambiguous`）/失败/发送中/输入法恢复；发送后键盘仍弹出时安全 BACK 收起、状态未知不按键（IME 状态下复用共享 `SnapshotDevice` 的合成命令）、后续核对滚动限定聊天视口不污染输入框且确认为空。

共 140 个测试方法；根 `python -m unittest discover -s tests -v` 通过 `__init__.py` 自动发现本包。

## 约束与合同

- 夹具与用例必须保持纯合成数据，不得包含真实身份、聊天、联系方式或 `data/` 内容。
- 短列表缺筛选控件/容器（消息列表存在 RecyclerView 且 XML 无可见 `tv_filter` 与无 `ll_filter_container`）判 `filter_active=False`/`filter_source="unfiltered"`，保留 `filter_control_absent` 与未读角标识别；控件存在但选中态不明仍 `filter_state_unknown`。消息列表顶部唯一可见 `et_input` 搜索框（行外、屏幕内、RecyclerView 上方、占位符 `搜索联系人、公司、聊天记录`）是顶部证据，隐藏/滚离/离屏/行内/输入态/非消息页不算。
- 页面/设备噪声优先复用 `tests.support.xml`（`chat_message`/`chat_viewport`/`generic_overlay_fields`/`job_match_suggestion_sheet`/`inline_attachment_consent_card`）与 `tests.support.fakes.SnapshotDevice`（读页推进/手势记录/IME 合成状态），新增变体保持默认输出向后兼容，不在主题测试复制大段 XML 生成器。
- 输入法恢复仅在合成状态明确 `mInputShown=true` 时触发一次 BACK，隐藏/未知/冲突状态不按键；聊天滚动限制在聊天视口内且不污染输入框；`chat_input_is_empty` 损坏/歧义/非空返回 False。
- 新职位发送 `verify_identity=False`、直接 `send_text` 默认仍核对身份；`draft_present` 零触碰、单次发送、unknown 不重放与证据复用边界不可弱化。不匹配建议层仅点唯一 `iv_close`，绝不点 `btn_go`；仅在真实职位详情/弹层识别，普通聊天/详情/弹窗的 `tv_desc`/`tv_reason`/`btn_go`/`iv_close` 通用字段返回 absent 且开聊进入 `CHAT` 后继续成功路径；结构歧义/标题不符（保留 `cl_match_sheet` 或建议说明标记）/关闭未证实/普通 dialog/登录页保持保守失败且不误点。
- 包含 `tv_content_text`、`ll_card_view` 或卡片/职位/名片/PK/详情等语义容器的行优先归类 `CARD`；显式 `system`/`notification` 行类型优先 SYSTEM，有明确 HR 结构字段时优先 HR；消息流位于 `mRecycleView` 或唯一可滚动 RecyclerView。
- 新增、删除或改名测试文件时同步更新本索引与 `tests/AGENTS.md`；兼容包结构变化同步 `tests/test_boss_messages_package_compat.py` 与 `actions/boss/messages/AGENTS.md`。

## 验证

根入口 `python -m unittest discover -s tests -v`；定向检查 `python -m unittest discover -s tests/test_boss_messages -v`。纯合成离线结果不代表真实设备或实机验收。
