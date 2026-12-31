# BOSS 业务动作

本文说明 `actions/boss/` 提供的设备业务动作及其边界。动作层读取和操作当前 BOSS 页面；工作流负责业务顺序、授权、持久化与恢复。命令行用户通常从 [工作流入口](BOSS直聘_新职位批次工作流_实施计划.md)、[未读消息](BOSS直聘_未读消息工作流_实施计划.md)、[聊天顶部入口](BOSS直聘_聊天顶部入口工作流_实施计划.md) 或[消息清理](BOSS直聘_消息清理工作流_实施计划.md)调用这些能力。

```mermaid
flowchart LR
    CLI[命令行] --> WF[业务工作流]
    WF --> BOSS[BossActions]
    BOSS --> B0[B0 导航]
    BOSS --> B1[B1 职位]
    BOSS --> B2[B2 沟通发送]
    BOSS --> B3[B3 会话读取]
    BOSS --> B4[B4 会话删除]
    BOSS --> TOP[聊天顶部入口]
    B0 --> DEVICE[Android 设备原语]
    B1 --> DEVICE
    B2 --> DEVICE
    B3 --> DEVICE
    B4 --> DEVICE
    TOP --> DEVICE
    DEVICE --> APP[BOSS 应用]
    WF --> DB[(本地业务库与审计)]
    BOSS -. 配对证据与 trace 留在本机 .-> LOCAL[忽略目录]
    BOSS -. unknown 交调用方处理 .-> WF
```

动作层负责按当前页面证据执行单项操作；业务顺序、授权、持久化和恢复由工作流负责。

## 动作范围

- **B0 导航**：识别页面并进入职位或消息区域；启动/进入应用后 BOSS 包内首帧暂态 `unknown` 在动作共享预算内小间隔重读新前台/XML，直到识别为已支持页面或预算耗尽，登录页、真实弹窗、持续未知与非 BOSS 前台仍返回明确失败，不猜坐标。`open_messages(before=...)` 仅复用已识别、XML 有效且前台包/Activity/分类一致的快照，unknown/登录/弹窗/失效时重新读取；`read_page_snapshot` 等返回页面与 XML 的动作 trace 记录实际 `page_kind`。上述仅经合成 XML/替身合同测试覆盖，未宣称实机时序通过。
- **B1 职位**：读取当前可见职位与详情，点击前按最新页面证据唯一定位。详情是页面可见信息，不保证完整 JD。`navigation.job_match_suggestion_dialog` 仅按唯一 `tv_title=与职位要求不匹配`、唯一含“建议完善简历/沟通其他职位”的 `tv_desc` 与唯一可见可点击有效 bounds 的 `iv_close` 识别“与职位要求不匹配”建议弹层（`ready`/`ambiguous`/`unrecognized`/`absent`）；无该标题时只有建议层独占容器 `cl_match_sheet` 或带上述建议说明标记的 `tv_desc` 才返回 `unrecognized`，普通聊天、普通职位详情与普通弹窗里的 `tv_desc`/`tv_reason`/`btn_go`/`iv_close` 通用字段一律返回 `absent`，不把普通 dialog、登录页、任意弹窗或聊天页当作建议层。`BossActions.recover_job_match_suggestion(ref)` 用于遗留 unknown 现场只读核对：要求当前为 BOSS 职位详情/详情 Activity、明细身份与职位记录一致（详情 Activity 弹层仅含弹层节点时允许关闭后复核身份）且结构 `ready`，只点击唯一 `iv_close`（禁止 `btn_go`）并复核回到无弹层详情且身份仍一致；缺失、页面/身份不符、歧义或关闭未证实抛稳定 `job_match_suggestion_*` 错误且不写库（聊天页含通用字段仍按 `job_match_suggestion_page_mismatch` 零点击拒绝）。
- **B2 沟通与发送**：开始职位沟通、核对输入全文并发送文本。`start_conversation` 仅在 BOSS `JOB_DETAIL`/`DIALOG` 页面执行开始前/点击后（含继续沟通异步复查）不匹配建议层检测；成功进入 `CHAT` 或其它非详情/非弹层页面时跳过建议层识别并继续既有成功路径（含返回 `ConversationStartResult` 供后续 `send_text`），不因聊天页消息卡片/关闭控件的通用字段误判 `job_match_suggestion_unrecognized`。检测到真实建议层时只点击唯一 `iv_close`，核验回到职位详情后返回 `ConversationStartResult(status="skipped", reason="job_match_suggestion", evidence=...)`，不登记会话、不进入发送；结构歧义、标题不符（保留 overlay 独占字段）、多个/缺失 `iv_close`、关闭后仍未回详情按 `job_match_suggestion_ambiguous`/`unrecognized`/`close_unverified` 保守失败（点击后 `effect_may_have_occurred=True`），绝不点 `btn_go`/去补充/去完善。陌生草稿不会被覆盖；仅在调用方显式提供精确草稿哈希（如用户确认清空当前观察草稿）且发送前两次读屏仍精确匹配时才清空重输，草稿变化或消失按 `draft_present` 拒绝；发送只点击一次，并核验新增的我方消息。输入法恢复默认 IME 后仅在 `dumpsys input_method` 唯一明确 `mInputShown=true` 时发送一次 BACK 安全收起仍弹出的键盘（隐藏/未知/冲突状态不按键），避免后续核对滚动落入键盘区域插入残留草稿；手动 `inbox reply` 与自动 `unread-messages` 回复共用该恢复路径。`chat_input_is_empty` 严格识别唯一输入框为空/占位，供发送后核对拒绝残留草稿。
- **B3 会话**：读取和滚动会话列表/聊天、应用或恢复未读筛选、按已存目标只读定位。列表解析在页面为消息列表、存在 RecyclerView 且 XML 明确无可见 `tv_filter` 与无 `ll_filter_container` 时判未筛选（`filter_active=False`、`filter_source="unfiltered"`、`filter_mode="all"`），保留 `filter_control_absent` status_evidence 与角标/截图未读识别；筛选控件存在但选中态无法识别、仅有面板容器、无 RecyclerView 或非消息列表仍保守判 `filter_state_unknown` 阻断。激活筛选的清除使用 `restore_conversation_filter(original_active=False)` 经“取消筛选”控件确认 `filter_active=False`，`set_conversation_filter` 仅从“筛选”入口打开面板，选项只在已展开的 `ll_filter_container` 内定位可见 `ll_options`/精确 `tv_option_name`，容器外同名节点不参与；点“确定”后有界补读等待列表刷新，仍返回旧“全部”/明确冲突内容时附 `filter_content_unconfirmed` 供工作流报覆盖未证明。原筛选模式明确时由调用方在结束后显式 `set_conversation_filter(mode)` 恢复并确认，模式未知时不猜测 unread/read。列表边界证据仅承认与视口有交集的页脚/标记（离屏 `tv_foot` 不证明到底），消息列表顶部唯一可见 `et_input` 搜索框（行子树外、屏幕内、位于 RecyclerView 视口上方且仍显示占位符 `搜索联系人、公司、聊天记录`）作为 `top_evidence="top_visible"`/`top_reached=True` 的顶部证据，隐藏节点/祖先、离屏、行内、已输入其它文本的搜索态与非消息列表页面不作顶部证据，列表滚离顶部搜索框消失时不报顶部；小角标容器可按配对截图红点确认未读，`badge_view` 容器纯数字计数作为可见未读计数。会话列表滚动支持可选的小步手势跨度比例，供清理连续性遍历保留相邻视口重叠。聊天滚动 `scroll_conversation` 为单次手势，手势落点限制在当前聊天 XML 的消息视口内避免键盘区域，XML 无边界或覆盖全屏时保持原全屏 25%–75% 坐标算法，聊天默认手势时长 300ms。聊天消息节点按资源/语义标记优先识别卡片容器为 `CARD`（含职位详情/联系人名片/PK/详情卡片等标记），卡片内 `tv_content_text` 不再改判为人工文本气泡；消息模型另记录可选 `delivery_status`（仅从正文气泡外的同行状态节点或紧邻出站文本气泡的独立 `tv_status`/状态元数据行识别：明确 `送达`/`已送达`/`已读`/`对方已读`/`已读回执`/`delivered`/`read` 为 `delivered`，`发送中`/`正在发送`/`sending`/`pending`/`uploading`/`上传中` 为 `pending`，`发送失败`/`未送达`/`failed`/`retry` 为 `failed`；未读/无状态/正文词/仅草稿不冒充送达，冲突按失败>发送中>非送达；独立状态元数据行不加入 `Message` 消息列表/不参与 `send_text` 新增差分，只附着到相邻出站文本且不跨入站/卡片/带状态卡片）；消息流定位优先 `mRecycleView` 否则取唯一可滚动 RecyclerView，无 `tv_content_text`/`ll_card_view` 但带卡片/非文本语义标记或方向明确的标签行也作为上下文/消息节点保留顺序，连续无文本卡片行不再丢失；纯日期/时间/送达/已读元数据文本在无气泡或方向不明时归类 `SYSTEM`，不冒充人工消息。会话行 HR/SYSTEM 分类不把 `tv_msg`/`tv_content_text` 等预览正文当作系统标记，仅显式 `system`/`notification` 行类型或非预览标题字段可判 `visible_system_marker`；有明确 HR 结构字段（联系人/公司/职位或 `hr`/`recruiter` 类型）时优先 HR，英文标记按词边界匹配，真正无 HR 结构的系统卡片仍跳过。
- **B4 删除**：对指定手机端会话执行删除并核验结果。是否符合保留期、待办保护和审计要求由清理工作流决定。
- **已知求职防骗信息弹窗**：`navigation.anti_fraud_info_dialog(xml)` 只在可见精确标题“求职防骗提醒”、精确副标题“谨防假offer”各自唯一、共同作用域排除消息流内嵌卡片且不是混入聊天内容的无界层级、作用域内有唯一可见可点击有效 bounds 的“知道了”或唯一已知关闭控件（关闭/关闭弹窗或 `iv_close`）且无其它带标签可点击控件（确认/取消/支付/授权等）时返回 `ready`；缺失、相似文案、重复、额外控件或其它弹窗返回 `ambiguous`/`absent`，绝不自动点击。ChatRoomActivity 上即使没有独立 dialog 资源也按该精确结构分类为 DIALOG；`dialog_roots`/`dialog_candidates` 只纳入 ready 弹窗作用域，排除底层同名按钮。`_read_page` 在 BOSS ChatRoomActivity 遇到空 `<hierarchy/>` 或损坏层级时抛稳定 `empty_ui`（page UNKNOWN、markers `empty_hierarchy`/`chat_activity`、effect=false），由上层识页/开消息/读聊天/采集/续接入口进入受限恢复，不再把空层级伪装成普通 CHAT 空视口或触发 `identity_unavailable`/`needs_review`；非聊天 Activity 保持原 UNKNOWN/`invalid_page` 语义。`capture_recovery_evidence` 在聊天 Activity XML 采集失败、`empty_ui` 或返回空 `<hierarchy/>` 时仅降级为 `ui_xml=""`、`visual_only` 标记的截图证据（候选为空），其它 Activity/前台/设备错误保持原错误。`acknowledge_dialog(..., expected_surface="anti_fraud_info")` 点击前按新鲜 XML 再核对精确弹窗、目标边界与语义，只点一次。`dismiss_anti_fraud_visual(timeout_s)` 仅供上层在受限视觉合同已确认该精确弹窗后调用：要求当前前台为 BOSS ChatRoomActivity，执行一次固定安全 BACK（不按坐标点击控件、绝不点确认/发送/删除）并重读；重读 XML 仍不可用（`invalid_output`/`command_failed`/`empty_ui`）时返回 `visual_only` 保守页面交上层重新视觉核对并可由视觉 `page_restored` 确认恢复，不当作未知动作错误、不重试动作。真实弹窗 UI/截图形态与 BACK 关闭行为待真机复验。
- **聊天顶部入口与内嵌附件请求**：按精确入口标签操作发简历、换微信、换电话；确认和取消是独立动作，见[专用说明](BOSS直聘_聊天顶部入口工作流_实施计划.md)。另提供 `tap_inline_attachment_consent(ref, timeout_s, before=...)`：仅在当前 BOSS 聊天消息流卡片子树内按精确标题 `我想要一份您的附件简历，您是否同意` 与同一卡片内唯一可见、可点击、有效 bounds 的 `tv_dialog_btn_right` 精确标签 `同意` 识别目标（标题缺失 `inline_absent`、重复 `ambiguous`、结构或按钮不可用 `unavailable`，绝不返回或点击 `拒绝` 或普通弹窗）；点击前核对目标会话身份（`before` 满足前台/聊天页/尺寸/身份/卡片就绪守卫才复用，否则回退完整读取），点击一次后读取最新页面与配对证据并标记 `surface=inline_attachment_request`。`inline_attachment_consent_target(xml)` 是只读解析入口；动作层不决定业务授权或声称发送完成，由工作流在匹配岗位/授权/门控通过后调用并按既有系统行与状态分类确认。

统一入口是 `actions.boss.BossActions`，它基于已绑定的 Android 设备接口工作，不承担 LLM 决策或业务库写入。页面变化后重新读取并定位目标；对可能已产生副作用但无法确认的动作返回 `unknown`，调用方必须保留现场并核对，不得自动重放。`recover_job_match_suggestion` 与不匹配建议层识别/关闭、已知防骗信息弹窗精确识别/仅截图降级/固定安全 BACK 均为离线合成实现，仅经合成 XML/PNG/替身合同测试覆盖，未实机复验；既有登录、权限、普通 dialog、附件简历确认、支付、job_closed、unsupported 与 `unknown` 不重放合同保持不变。

## 身份与证据

会话身份优先为公司与联系人；缺公司时使用联系人与职位，再缺职位时使用联系人与列表预览内容的 SHA-256。预览摘要是本地定位键，不是平台消息 ID。职位身份以当前列表中唯一匹配的卡片定位。页面字段冲突、重复目标或证据不足时不扩大匹配范围。

动作可使用同次读取的页面 XML 和配对截图核对目标。`tap_inline_attachment_consent` 的 `before` 额外要求 XML 仍含唯一就绪附件请求卡且身份匹配，否则回退完整读取；卡片存在但按钮歧义/不可用时零点击。`return_to_snapshot`（及 `return_to(..., before=)`）核对前台包、Activity 和页面分类后复用紧邻动作刚读到的页面/XML，并返回最终列表 XML；`read_conversation_list(..., before=)` 仅复用该新鲜 XML，仍重新截图并按尺寸/格式配对完成未读证据，缺失、类型或前台/页面变化、截图失败/不可配对一律回退完整读取，不复用陈旧截图。`tap_chat_shortcut`/`confirm_chat_shortcut` 的可选 `before` 配对证据复用前重新核对前台包、Activity、聊天/弹窗分类、截屏尺寸与唯一标签或确认语义及动作绑定，任一不符回退完整读取，旧帧不当作当前授权，点击/确认仍只发生一次。`ConversationView.ui_xml`、`SendTextResult.ui_xml` 仅为同次读取的瞬态字段（不参与比较、repr、序列化或 trace），只供紧邻动作复用。证据引用及 trace 留在本机忽略目录；聊天正文、截图和 XML 不进入公开日志或图检查点。截图审核只能提供观察结果，程序仍校验页面、目标、授权和动作状态；模型不提供点击坐标，也不授予执行权。上述读取复用由合成合同测试/合成回放覆盖，未宣称真实设备时序通过；真实页面状态只作现场观察，不列为可排期必达验收条件。

## 使用与验证

用户通过 `python -m cli workflow ...` 运行完整流程。常用工作流及其副作用见各主题文档；动作层不是面向任意页面的通用 ADB 接口。开发者可在仓库根目录运行 `python -m unittest discover -s tests -v` 检查合成与离线行为。离线检查和单项观察不代表完整真实设备流程通过；各工作流当前验收边界见对应文档。
