# 未读 HR 消息工作流

未读工作流从 BOSS 未读列表发现会话，采集当前可读聊天，保存本地快照，再决定是否执行顶部动作或回复。打开会话会消耗手机端未读状态。入口：

```mermaid
flowchart TD
    START[启动] --> PREFLIGHT[配置画像提示词预检与合成探针]
    PREFLIGHT -->|失败| STOP[不启动工作流]
    PREFLIGHT -->|通过| FILTER[读取页面并应用未读筛选]
    FILTER --> SCAN[读取或复用当前列表视口]
    SCAN --> NEXT{有待处理会话}
    NEXT -->|没有| RESTORE[恢复原筛选并收尾]
    NEXT -->|有| OPEN[打开目标并读取聊天]
    OPEN --> CAPTURE[保存可读快照并审核]
    CAPTURE --> C_RESULT{采集结果}
    C_RESULT -->|页面或身份不可用| PAUSE[暂停并保留现场]
    C_RESULT -->|需要复核或无 HR 入站| REVIEW[记 needs_review 与部分快照]
    REVIEW --> RETURN[返回列表并继续]
    C_RESULT -->|可判断| DECIDE[语义判断并审计]
    DECIDE --> REJECT{明确拒绝}
    REJECT -->|是| AUTH{拒绝删除已授权}
    AUTH -->|是| DELETE[审计后尝试手机端删除]
    AUTH -->|否| RETURN
    DELETE --> D_RESULT{删除结果}
    D_RESULT -->|unknown| D_UNKNOWN[记待核对并只读返回列表]
    D_UNKNOWN --> FILTER_STATE{筛选状态可确认}
    FILTER_STATE -->|是| RETURN
    FILTER_STATE -->|否| PAUSE
    D_RESULT -->|已完成或未执行| RETURN
    REJECT -->|否| TOP[按授权处理顶部入口]
    TOP --> REPLY[按授权核对并单次回复]
    REPLY --> EFFECT{副作用结果}
    EFFECT -->|unknown| UNKNOWN[保留待核对记录，不重放]
    EFFECT -->|已核验或无需动作| RETURN
    UNKNOWN --> RETURN
    RETURN --> SCAN
    RESTORE --> END[输出审计结果]
```

## 并行设计说明（新增图，原流程图保留）

```mermaid
flowchart TD
    F_START[进入筛选] --> F_MODE{视觉模式}
    F_MODE -->|always| F_ALWAYS[准备筛选审核]
    F_MODE -->|非 always| F_SERIAL[串行应用筛选并读取列表]
    F_ALWAYS -->|并行| F_REVIEW[后台只读筛选审核]
    F_ALWAYS -->|并行| F_LIST[主线程读取列表]
    F_REVIEW --> F_JOIN{筛选汇合 等待两支}
    F_LIST --> F_JOIN
    F_SERIAL --> F_JOIN
    F_JOIN --> F_SCAN[扫描列表]
    F_SCAN --> CAP[采集完成]
    CAP -->|并行| C_CTX[上下文审核]
    CAP -->|并行| C_INTENT[HR 意图推理]
    CAP -->|并行| C_TOP[顶部入口联合审核]
    C_CTX --> C_JOIN{采集合流 等待三支}
    C_INTENT --> C_JOIN
    C_TOP --> C_JOIN
    C_JOIN --> PERSIST[串行持久化与统一处置]
    PERSIST --> NEXT[继续后续流程]
```

- 筛选为 `always` 时，后台筛选审核与主线程列表读取并行，二者汇合后才进入扫描；其他模式沿原串行路径汇入同一汇合点。
- 采集完成后，上下文审核、HR 意图推理和顶部入口联合审核三条只读分支并行扇出，汇合节点等待三支全部结束，再进入串行持久化。
- 采集后的三条只读分支不碰设备、业务库、计数或证据序号，只写各自的私有结果。
- 分支异常收敛为私有 `error`、`invalid` 或 `pause`；汇合后的串行节点统一审计和处置，顶部审核证据不足则 `deferred` 给串行重采，不因并行缺证据直接暂停。
- 汇合是硬同步，必须等全部分支结束；并行只发生在 `always` 筛选审核路径和采集后的三条只读分支，fallback 等路径仍串行。
- 本图是原流程图的放大说明，补充执行关系，不改变原流程合同。

跨会话可复用刚读列表和打开视口以减少重复读取；副作用 unknown 不重放，页面、身份或证据不可用时暂停。启动/进入应用后首帧暂态 `unknown` 由 B0 动作层在单动作共享预算内小间隔重读新页面，识别为 jobs/messages 等支持页面后继续原导航；持续到预算耗尽仍 unknown、登录页、真实弹窗或非 BOSS 前台才按既有 `unsupported_page`/`launch_not_confirmed` 暂停并交 auto 分类，不再把启动瞬态当成 C 类待审核；该修复仅以合成 XML/替身回归覆盖，未操作真实手机。

相邻读屏证据复用：顶部入口结构判定复用 `read_conversation` 已读到的同次 XML，不再追加一次 dump；结构明确可执行时用同页 XML 配对一次新鲜截图并暂存在本进程 runtime，供紧邻 `tap_chat_shortcut` 作为 `before`（动作层重新核对前台包/Activity/聊天页分类/尺寸/唯一标签，任一不满足回退完整读取），requested/done 不截图，unknown 仍回退视觉。打开会话审核与采集上下文审核合并为同一帧、同一证据引用，fallback 跳过与审核不通过语义不变，不重复保存帧。顶部点击返回 DIALOG 后把 `tap.after` 作为 `confirm_chat_shortcut` 的 `before`，确认动作重新核对前台/Activity、弹窗分类、截屏尺寸与唯一确认语义/动作绑定，语义不符或失效回退完整读取，仍只确认一次且保留 after 证据与 unknown/暂停语义。回复发送成功后的最终 CHAT 页面/XML 只暂存 runtime，仅同会话的 `return_to` 核对前台包/Activity/页面分类后可作 `before` 复用；返回消息列表时同时取得最终 XML，紧邻 `read_conversation_list` 以 `before=` 复用该 XML，但仍重新截图按配对条件生成未读证据，缺失、类型/前台/页面/XML 变化、截图失败或证据不可配对一律回退完整读取，不复用陈旧截图。原始 XML/PNG/聊天正文不进入 trace、图状态、检查点或业务库，也不写日志；这些复用以合成合同测试覆盖，不等同于真实设备时序，未改变授权、动作次数、unknown 不重放、证据/隐私边界。

```powershell
python -m cli workflow unread-messages --serial SERIAL [--db PATH] [--max-conversations N]
python -m cli workflow unread-reply --serial SERIAL --conversation CONVERSATION_OR_ITEM
```

未读语义判断需要 `.env` 中的 LLM 配置；启动前会检查配置、画像、提示词和隐私设置，并发送不含业务数据或凭据的固定合成探针。未读是最高优先级，默认不设整批时限；单次设备动作和滚动/恢复仍有界。输出为单行 JSON，不包含聊天正文。

## 等待话术与人工审核文本边界

- `needs_human/human_review` 与 `intent_and_todo_only` 的等待/兜底文本增加确定性边界校验：`hr_decision.py` 拒绝以冒号、逗号、分号、省略号、破折号或连字符结尾的残句、空占位及无下文引导语（如“我先说明一下”），并同时校验移除披露句后的正文完整；`generate_holding_message` 模型输出不合格时回退固定安全等待模板。
- 上层在会话历史已披露时移除重复披露句之后，以及回复节点发送前，再次通过 `resolve_holding_reply` 校验并按披露状态回退固定安全等待句（未披露/未知保留一次披露，已披露不重复），空 `human_review` 回复不凭空生成发送。完整安全 holding 文案、披露追加/去重、数字/长度/承诺边界与固定确认句语义保持不变；`holding_message` 提示词升至 `holding_message_v3` 要求完整可直接发送的过渡句。仅合成验证，未实机。

## 授权与动作顺序

打开未读会话即消耗未读状态，所以批量入口的五类动作默认执行：文本回复、发简历、换微信、换电话，以及对语义判断为明确拒绝的会话执行手机端删除。对应的 `--no-authorize-replies`、`--no-authorize-resume`、`--no-authorize-wechat`、`--no-authorize-phone`、`--no-authorize-delete-rejected` 可逐项关闭副作用；关闭后仍保留决策与审计。默认五类动作开启已有真机现场运行记录（含真实发送回复）；全部关闭的无授权模式也已有真机现场运行记录（只判断未发送，批量入口曾返回 `partial / conversation_limit_reached`）。各授权开关的合同由合成测试覆盖，完整流程由确定性验收门禁判断；真实 HR 回复内容与具体页面状态属现场观察，不列为可排期必达验收条件；第一次仍建议先关闭发送类开关观察。

非拒绝会话按发简历、换微信、换电话、文本回复的顺序处理。顶部动作只有在授权且结构/视觉证据通过程序校验后执行；视觉模型只提供观察，不决定授权或下一步。自动未读回复只有当前可确认的 HR 入站可作为回复目标；发送前复核目标和全文，最多点击一次。手动 `inbox reply` 是独立的会话级用户授权语义，不受“必须绑定最新入站目标”约束（见消息 Inbox 实施计划）。顶部动作产生的出站卡片/请求由卡片容器 `CARD` 分类与同会话已审计 `performed` 顶部动作上下文识别为内部产物，不按关键词猜测；同 operation 已记录 holding 出站为锚点时有界归属锚点前未记录出站，超额、锚点后或异钟点文本及真正未记录外部人工文本仍触发 `answered_external` 保护。旧待办已 superseded/无 pending 时手动回复仍可用会话键或历史消息键完成。

## 内嵌附件请求同意与已发 holding 恢复

- 顶部 resume 动作在既有授权、岗位 `role_fit=matched` 与纯附件/联系方式二次门控通过后，优先检查当前聊天 XML 中消息流附件请求卡：仅当唯一标题 `我想要一份您的附件简历，您是否同意` 与同卡唯一可见可点击的 `tv_dialog_btn_right` 精确标签 `同意` 同时成立时，调用 `tap_inline_attachment_consent` 在既有 `unread_resume` 预留、inflight、身份/卡片核验合同下点击该同意按钮一次（绝不点 `拒绝`、普通弹窗或其它 `同意`）；点击后不追加二次弹窗确认，只有既有系统发送行、顶部请求中/已发送或 after-click 视觉确认实际发送后才记 `performed` 并继续后续顶部动作与固定确认句，未确认则记 `unknown` 待办并跳过后续动作/确认句，不重放。请求卡不存在时回退原顶部入口；标题存在但结构或按钮歧义/不可用时零点并记录 `unknown`。已有 `unread_resume` unknown/inflight 只读返回 unknown，不重复点击。
- 对旧版门控只发送了 holding 的 matched 纯附件/联系方式会话，显式目标 `python -m cli workflow unread-reply --conversation <conversation_key|item_id> --serial SERIAL` 可安全恢复：只读判定要求唯一旧 holding `hr_reply` 为 `performed/sent` 且 linked `hr_decision` 为 `role_fit=matched`、`intent=needs_human`、`response_mode in {human_review, none}`、非空原因全部属于 `attachment_action_requires_todo`/`contact_exchange_requires_todo`，同会话无未决 `hr_followup_reply`、无未决 pending/unknown 回复/图动作，且同入站存在以下之一（a）纯原因 pending `hr_followup`；（b）待办仅被旧 holding 出站对账误结案为 answered（无真实回复决定号且 outbound 键等于旧 holding）而尚无真实确认；（c）确认回复为 `holding_recovery=true` 但缺少该回复自身 scoped `unread_reply_send` performed 图动作的假 `performed/sent` 记录。命中后准备阶段原子修复：假确认收敛 `not_performed`/`unverified_send_invalidated` 并保留无效化出站键/哈希审计，仅删除精确匹配的假 `new_outbound_verified` 文本行，误结案待办重开 pending；随后绕过 already_answered 复用旧决定参数重建门控（`holding_recovery=true`，记录源决定/回复/待办与修复 ID），不重发 holding、不新建重复待办。顶部动作按既有会话+动作类型去重（resume/wechat/phone 已真实 performed 不重做），新确认回复的 input/send 使用按新 `hr_reply` id 隔离的 `unread_reply:{id}` 作用域图动作租约，绝不复用同 target_key 旧 holding 已 performed 租约；必须真实输入、点击发送并由 B2 唯一新增出站核验后才记 `performed/sent`、写带作用域的新 `new_outbound_verified` 出站并关闭待办，未执行/unknown 不写 sent 不结案且 unknown 只读核对不重放。旧 holding 与新确认两段 `hr_reply`/`hr_messages` 审计保留（假记录以失效审计替代）；真实确认回复（有自身 scoped 发送 performed）、已由其它真实回复/人工结案、非显式目标、混合原因/非 matched、未决回复或重复恢复保持原 already_answered 或拒绝，不放宽正常防重复边界。仅合成 XML/临时 SQLite/替身（含并发准备与旧 performed 租约回归）验证，未实机；`chat-shortcut --action resume` 仍只点顶部入口，不代替该恢复路径。

## 岗位偏好匹配与跨领域婉拒

- 决策提示词（`hr_decision_v2_20261229_3`）与 `workflows/boss/hr_decision.py` / `workflows/boss/role_fit.py` 只声明通用偏好机制：读取本机可选 `preferences`（`profile.preferences` 与可选 `data/preferences.json` 字段级合并后的 `role_preferences.priority`/`avoid`/`notes`、`reply_guidance`、`sensitive_topics`、`disclosure_note`）；未配置偏好时采用中性安全默认，不写死任何具体目标/非目标岗位或回复偏好。
- 通用岗位匹配分级（matched/uncertain/mismatch）：
  - mismatch：岗位材料命中本机偏好排除词且未命中优先词（或低于薪资底线且未命中优先词）；即使模型误判 interested 或生成草稿，也确定性覆盖为 `declined/draft`、原因码 `role_mismatch` 与固定中性婉拒（无数字/联系方式/简历请求），清空缺失/已用事实并置 `skip_top_actions=true`。
  - uncertain：配置了偏好词项但岗位未命中优先词、同时命中优先词与排除词、敏感主题或信息不足/无岗位上下文的纯请求卡；模型 interested 草稿保守改为 `needs_human/human_review`、`other_review_required`、空 reply，置 `skip_top_actions=true`。
  - matched：岗位材料命中本机偏好优先词且未命中排除词保持正常 interested、回复与授权动作，`role_fit=matched`、`skip_top_actions=false`；无本地偏好时中性默认不按行业岗位过滤，仅保留通用安全与薪资底线边界。
- 顶部动作二次门控：`unread_resume`、`unread_wechat_entry/confirm`、`unread_phone_entry/confirm` 仅在最终 `role_fit=matched` 且 `skip_top_actions=false`、无 `missing_fact_keys`、未命中 `sensitive_topics`、原因码仅来自 LLM 原始子意图时允许执行，包含 `intent=interested` 以及 matched 纯附件/联系方式单一人工分支（`action_confirmation_pending` 二次门控，任意顶部授权才生成/发送固定确认句，保留披露去重/限长/禁数字）；`role_mismatch`/uncertain/rejected/面试或薪资等其他 `needs_human`/混合受保护原因/正则注入/解析失败/未知结果即使默认授权也不执行动作；已有授权、unknown 不重放、披露去重和单次动作合同不变。
- 后续消息岗位上下文保留：未读决策材料 `job_context` 在会话无关联 `jobs` 行时回退 `hr_conversations.position`/`company`，后续纯交换微信/附件请求卡仍按会话岗位偏好分级；无岗位上下文请求卡保守判 `uncertain/role_context_missing` 不默认 matched；非 matched 的显式 `role_fit` 不标记 `action_confirmation_pending`、不发送固定确认句并保留人工待办。
- 画像只有语言能力事实等非方向事实时，不把语言能力当作职业方向或岗位兴趣，不凭语言能力自动 interested/群发资料；配置本地偏好时未命中优先词、混合命中或缺岗位上下文保守转人工并跳过顶部动作。薪资低于本机底线仍按既有 `below_salary_floor` 固定婉拒与计数；明确偏好排除词不匹配与薪资底线同时命中时保留 `role_mismatch` 语义，不冒充 `below_salary_floor` 计数。
- `HrDecision.skip_top_actions`/`role_fit` 经 `_model_result` 与图状态透传并兼容旧决定缺少 `role_fit` 的读取；`hr_decision` schema、intent/response_mode 枚举、证据/披露/事实 grounding、敏感承诺/受保护子意图/缺失事实门控、profile 校验、unknown 不重放与既有审计输出兼容。仅合成画像、合成模型输出、临时数据与替身测试覆盖，未操作真实画像/数据库/设备/模型，未实机。

## 未知结果与恢复

- 可能已执行但结果不确定的发送、顶部动作或删除记为 `unknown`，保留待核对记录，不自动重放。
- 已知“求职防骗提醒 / 谨防假offer”信息弹窗：BOSS ChatRoomActivity 被该弹窗遮罩时可能 `uiautomator dump` 失败或返回空 XML，旧流程会落入 `capture_needs_review`（review category B）。现仅在页面精确匹配该弹窗（唯一标题、唯一副标题、同一作用域内唯一可点击“知道了”或唯一已知关闭控件且无其它带标签可点击控件）时自动关闭：XML 可用时点击弹窗内唯一按钮一次并传 `expected_surface="anti_fraud_info"` 复核；XML 不可用/空层级时动作层仅对聊天 Activity 降级为 `visual_only` 截图证据，经受限 `ui_recovery` 合同（新增 `anti_fraud_info_dialog`/`page_restored`，固定候选 `cand_anti_fraud_dismiss`）确认精确弹窗后只执行一次固定安全 BACK（不按坐标点击、不点确认类按钮），随后重读 XML（post-BACK 读回 `invalid_output`/`command_failed`/`empty_ui` 时进入 `visual_only` 良性确认而非 `recovery_action_unknown`）或视觉 `page_restored` 确认正常聊天页恢复才回到原采集/打开/读取步骤继续本轮，不把弹窗正文当聊天消息。`anti_fraud_modal_dismissed` 跨检查点防重复，且仅在确认页面真正离开防骗弹窗并恢复为无弹窗/空层级/仅截图标记的普通聊天或消息页后清除，仍停留弹窗/title-only/歧义/未确认时保留标记不重复点击；ChatRoomActivity 空 `<hierarchy/>`/损坏层级抛 `empty_ui` 并在识页/开消息/采集/续接真实路径触发同一恢复（`scan_list` 等入口保持原触发阶段、不混到 `open_messages`），不再回退空视口/`identity_unavailable`/`needs_review`；未知/相似文案/按钮缺失/多候选/额外确认/附件简历确认/授权权限/登录/支付等弹窗零动作暂停并保留稳定原因与审计；关闭未证实/页面未恢复不重试，保持 `recovery_xml_unavailable`/`anti_fraud_modal_close_unverified` 等保守暂停而非 `capture_needs_review`。仅合成 XML/PNG/临时 SQLite/替身验证，真实弹窗 UI/截图形态与 BACK 行为待真机复验。
- `inbox reply` 产生的 `hr_followup_reply` unknown 会持续阻断同会话后续手动回复。用户在手机上人工确认“未发出”并运行 `inbox reconcile-reply ... --decision-id N --confirmed-not-sent`，经只读核对确认不存在未记录人工出站后，才把该预占收敛为 `not_performed`（审计标记 `confirmed_not_sent`）并允许同一会话重试；或人工确认“已送达”并运行 `inbox reconcile-reply ... --decision-id N --confirmed-sent`，或使用自动只读 `--auto-verify-sent`（单条/`--all` 批量，`auto run` 预检也会尝试；无需用户确认但要求页面明确 `送达`/`已读` 且新增后缀无其它未记录出站，成功记 `resolution=auto_verified_sent`/`sent_verification_source=auto_readonly`，失败保持 unknown 零写库、不自动 `confirmed_not_sent`），只读滚动到聊天底部并从最新文本气泡向上逐条比对本地 `hr_messages` 已保存历史，命中第一条本地已有锚点即停，仅核对锚点之后到最底部的新增后缀（忽略卡片/日期/送达等非消息上下文，不依赖固定滑动距离/步长/次数；独立 `tv_status` 状态行只作为送达证据附着/忽略，不作为额外消息破坏发送差分与差分核验）；要求目标 HR 入站存在于本地历史/证据且不晚于锚点，新增后缀中恰好一条未记录文本出站原文 SHA-256 与预留 `reply_sha256` 精确匹配且位于目标入站之后，随后跨 operation 单事务收敛为 `performed`/`sent`（显式 `resolution=confirmed_sent`、自动 `auto_verified_sent`），保存唯一 `new_outbound_verified` 出站并结清 pending 待办，不重发；无锚点/目标缺失或不符/多候选/哈希不符/顺序或锚点冲突/预算耗尽/身份异常均保持 unknown 返回稳定 blocked 原因。三模式互斥且必须显式选择，缺省/同给多模式返回参数错误，不自动降级、不误切模式；自动模式不发送、不点击、不重放，失败保持 unknown 零写库。
- 未读采集提交时，若最新视口出站与库内同会话同稳定键的已记录出站（如 `inbox reconcile-reply --confirmed-sent` 保存的 `new_outbound_verified`，或既有 `unread_capture_outbound_v1`）在方向/类型/正文/会话/平台字段上完全一致，则复用既有行并保留原分类/原因/观察时间，不重复写也不因分类差异误报 `hr_evidence_message_key_conflict`；更早新增后缀条目仅按同键幂等追加、不参与该跨键对齐，锚点及更早旧消息不重写；后续决策仍将该出站视为已记录/已核实出站（来源 `verified_outbound`、披露去重识别历史项目链接、不当作未记录人工出站），新入站可正常完成决策、拒绝与授权删除路径。同键上述业务字段或分类不兼容仍报冲突，inbound/未知/手工冲突仍拒绝，unknown 不重放与删除合同不变。
- 明确拒绝会话的每次 B4 删除前先写 `unknown/delete_inflight` 审计预留；动作后在该行核销为终态。预留失败不删除，终态审计失败时恢复暂停待核对且不再次派发删除；有界重试也必须单独预留。
- 回复和动作在执行前先写入预留/审计；重启后先根据业务记录和新页面核对目标，不凭旧截图重复点击。
- 页面与身份可读但采集审核无法确认时，保留观察并继续扫描后续会话；没有可判断的 HR 文本入站时记为 `needs_review` 后继续。页面、身份或证据本身不可用时暂停。采集 `needs_review`（`no_inbound_evidence`/`duplicate_message_identity`/`conversation_identity_unavailable`）、顶部入口联合审核 hold/确认失败、采集审核 hold 保留的 pending、以及拒绝删除身份未决（`rejected_delete_skipped`）都会幂等写入持久 `unread_review` 决策记录（现有七表，无新表/列），由 `inbox list --needs-review` 与 `inbox show review:<id>` 脱敏可见；对话继续扫描，不把同批其他未读会话一并停住。审核项记录保留待人工处理，不再被批次完成静默覆盖。
- 删除只作用于明确拒绝会话的手机端记录，本地会话与消息记录保留；删除结果 unknown 时只读核对列表，不再删除。
- 顶部入口 unknown 会同时留下 `graph_action=unknown`、待核对 followup 与 `unread_discovery=unknown`；后续运行在正式只读 verify/reconcile 依据顶部 `requested/done`/`executable` 等证据收敛三项前，admission 保持保守暂停、不重放侧效；证据不足时同样保持 pending 并给出稳定原因。
- 目标模式只处理指定的已保存会话，不扫描未读列表或同步完整聊天历史；当前视口无 HR 文本时按独立 `LATEST_INBOUND_*` 定位护栏有界上滑到最近入站视口，再重新确定目标键。
- 批量采集聊天历史按底部向上本地锚点后缀同步：从手机当前底部最新消息逐条与本地 `hr_messages` 已保存消息比对，本地不存在的新增消息继续向上，遇到第一条本地已存在消息（锚点）即停，锚点以上旧消息不重扫；锚点后到最底部按原顺序作为新增后缀接入本地历史/决策上下文。全新会话无本地锚点时在预算内继续向上到显式顶部边界，顶部可见消息作为新后缀；预算耗尽或证据不足保守返回未完成（`complete=False`/`partial=True`）且不伪造完整历史。向上同步与回底均记录已见视口签名（含方向/类型/正文/时间，可区分卡片/布局变化），在无限预算下 A/B 等重复视口也有限停止：向上按 `history_scroll_no_progress` 保守未完成且不写历史后缀，回底按 `history_restore_unconfirmed` 暂停；卡片、日期/送达状态、系统提示不参与锚点或连续性条件；滚动只移动视口，不依赖固定滑动距离/步长/次数/高度。完整同步时新增后缀按顺序幂等追加 `hr_messages`，重复采集不重写旧消息、不重复追加；发生滚动后按实际最新业务消息或显式最新尾部回底并只读核对最新业务消息与目标入站，身份/页面异常直接上抛，回位失败仍 `history_restore_unconfirmed` 暂停不决策不发送。`_open_pending_conversation` 每方向列表扫描仍受 `PENDING_SCAN_SCROLL_LIMIT`（60 次）约束，超限按既有 `target_unavailable` 暂停，不重放、不产生新决策。
- 未读根 operation 在暂停时写入准确终态（`final_status=paused`、ended_at、final_reason 与真实计数），异常失败写入 `failed`，partial/unknown 收尾同样写 `ended_at`/`final_status`/`final_reason`；暂停记录仍由后续运行复用并保留检查点，复用后再次收尾会更新终态，不永钉 open 或伪报 completed。
- 列表扫描（`scan_list`/`scroll_list`）在筛选列表无法证明到达边界、缺少视口标识或视口重复时，以 `partial/list_coverage_unproven`（滚动无进展为 `partial/list_scroll_no_progress`）保守收尾；未读筛选已确认后，完整 HR 行即使红点/角标为 unknown 也按筛选语义作为候选处理（首屏外会话继续按既有滚动/视口去重合同覆盖），但列表仍出现未处理明确已读 HR 行、裁切未证明行或动作层 `filter_content_unconfirmed` 标记（点确定后补读仍返回旧“全部”列表）时直接记 `list_coverage_unproven`；恢复原未筛选后若新列表又发现未处理明确未读行（排除本批已处理、已答与 max_conversations 预期余留）同样不报 completed。该结果表示仍可能有余留未读且覆盖未证明，不改写为 completed，也不放宽覆盖边界继续越界扫描。结果 JSON 以脱敏字段 `coverage_unproven` 与 `observed_viewports` 暴露覆盖状态，`unread_remaining` 在无法核实时保持 null；`auto run` 把此类结果归为 A（系统/执行问题），保持未读最高优先级并有界重试，重试耗尽后转 `needs_user` 非静默停机（详见自动工作编排设计说明的分类规则）。筛选原状态未知仍暂停、已知开启仍保持原筛选不猜测（短列表有 RecyclerView 且 XML 明确无筛选控件/容器时解析为未筛选 `filter_active=False` 并保留 `filter_control_absent`，不属于状态未知；无筛选入口的 `manual_scan` 收尾恢复只读确认零点击，不再产生 `filter_restore_unconfirmed`；`manual_scan` 滚动无变化时按当前方向检查同侧边界：`direction=up` 且 `top_reached=True`（或 `direction=down` 且 `bottom_reached=True`）时按 `list_exhausted` 正常收尾并带 `coverage_unproven=False`/`scan_direction`，`down` 未到底仍反向切 `up`（`top_reached=True` 可由消息列表顶部唯一可见 `et_input` 搜索框的占位符状态证明，搜索框隐藏/离屏/行内/已输入文本/非消息列表或滚离顶部消失时不算；长列表无同侧边界证据仍保留 `list_scroll_no_progress`）；仅对侧边界、边界 unknown、长列表或非 `filter_control_absent` 的无进展仍保留 `partial/list_scroll_no_progress` 保护）；已处理/已答会话重复运行不重复打开。会话行分类先保证明确 HR 结构字段（联系人/公司/职位）优先 HR，系统标记只在非预览标题字段匹配且英文按词边界；真实系统卡片（无 HR 结构字段）仍 SYSTEM 跳过，避免 HR 预览里的普通词让红点会话被计入 `system_skipped`。

工作流使用持久化状态图和现有 SQLite 业务库。检查点不保存聊天正文、XML 或图片字节；证据留在本机。核心主流程已有真机现场运行记录；确定性验收由合成合同测试、固定页面回放、离线合成黄金集与直连手机的设备层测试组成，当前验收状态（含 R3 正式评估未达门槛并按用户 2026-12-25 决定记录豁免、R4 设备层完成、CI 云端待确认）以 [测试验收体系说明](job-agent_测试验收体系_说明.md) 为准。合成/离线验证不冒称为“真机通过”；真实 HR 回复与具体页面状态只作现场观察，不作为验收通过的必要条件。性能与审核方案的用户相关结论已合并于本页；更详细的内部过程不再作为当前合同。
