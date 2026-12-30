2026-12-30 未读采集聊天历史改为底部向上本地锚点后缀同步（离线实施，未实机）：删除 `boss/unread_capture.py` 旧 `collect_conversation_history`、`_history_messages` 与固定次数/时长/短视口补读常量；新 `sync_conversation_history` 从当前底部向上逐条比对本地 `hr_messages`，遇第一条本地锚点即停只取锚点后新增后缀，无锚点时按顶部边界/预算有界向上，预算耗尽或证据不足保守返回未完成；卡片/日期/系统元数据不参与锚点与移动判断，不依赖固定滑动参数/次数，滚动只移动视口并回底核对最新业务消息与目标入站。`prepare_capture` 将新增后缀按序接入决策上下文，完整同步时更早新增后缀（`history_suffix` 条目）与最新视口新增消息幂等追加 `hr_messages`，重复采集不重写旧消息/不重复追加；旧 `history_skipped_short_viewport`/`history_budget_skipped` 字段移除，快照改为 `history_anchor_found`/`history_complete`/`history_partial`。仅合成 XML/临时 SQLite/替身验证，未操作真实手机、正式库、模型或网络。

2026-12-30 Inbox `reconcile-reply --confirmed-sent` 底部初始视口多步扫描、元数据节点与几何裁切兼容（离线实施，未实机）：实机初始视口在底部且含待核对出站/大卡片/披露消息，向上小步一帧因日期/送达元数据或几何裁切误报 `history_view_incomplete`。现 `actions/boss/messages` 识别纯日期/时间/送达状态文本为 `SYSTEM` 元数据，解析器记录单节点 `geometry_clipped` 并按行自身 bounds 判定；`boss/inbox_verify.py` 对无 ID 元数据文本按 `SYSTEM` 上下文处理、带单节点标记的几何裁切条目按局部证据规则保留、滚动单帧不完整有限重试继续向上，并用完整帧指纹（含边界）识别回弹/真正无进展，避免小步滚动同一屏消息集合误判；只读、显式确认、唯一目标/出站哈希、身份与真实断档/超限/预算/unknown 不重放及原子收敛合同不变。仅合成 Message/XML/临时 SQLite/替身验证，未操作真实手机或正式库。

2026-12-30 Inbox `reconcile-reply --confirmed-sent` 大卡片分页/无文本节点与滚动落点修复（离线实施，未实机）：实机长会话多个大非消息卡片与跨屏消息下仍报 `history_viewport_gap`。现 `actions/boss/messages` 把自定义大卡片/名片/PK 行作为上下文解析并保留顺序，`scroll_conversation` 在显式小步慢滚未移动时换 3 个落点有界重试；`boss/inbox_verify.py` 历史扫描改用有界 `swipe_fraction=0.1`，无文本非文本节点（卡片/图片/语音空壳）不再冒充业务消息：有平台 ID 作上下文锚点、无 ID 忽略，边界连续空残片按首尾整段排除，裁切非文本上下文卡片的无 ID 局部正文支持子串锚点补全；其余只读、显式确认、恰好一条未记录文本出站与原文哈希、目标唯一、身份/重叠冲突、真实断档/无进展超限/预算、unknown 不重放及原子收敛合同不变。仅合成 XML/Message/临时 SQLite/替身验证，未操作真实手机或正式库。

2026-12-30 Inbox `reconcile-reply --confirmed-sent` 跨视口长消息/大卡片锚点与回弹重试（离线实施，未实机）：实机长会话夹有较大非消息卡片且消息跨多视口，向上慢滚仍报 `history_viewport_gap` / `history_view_incomplete`。现 `boss/inbox_verify.py` 按可识别锚点拼接历史：首/尾 `boundary_clipped` 但字段完整的 TEXT 长消息或非文本上下文卡片可参与跨视口重叠并在未裁切视口补全，同 ID 业务内容冲突仍身份歧义；字段不完整无 ID 的局部节点忽略、空边界残片仍排除；`_history_complete_messages` 兼容入口保持只返回未裁切完整消息。页面回弹、滚动未生效或短暂回到已看视口在剩余预算和 3 次连续重试内继续向上，重试耗尽、真实断档、内部裁切、未知方向 TEXT/UNKNOWN、重复 ID、目标缺失/歧义、哈希不符、多条未记录出站、外部未知、预算/滚动上限仍稳定 blocked 零写库保持 unknown；只读、显式确认、原子收敛与禁止发送/点击/输入/重放不变。仅合成 Message/临时 SQLite/替身验证，未操作真实手机或正式库。

2026-12-29 等待/人工审核文本截断引导语修复（离线实施，未实机）：实机 `needs_human/human_review` 回复发送半截 `我先说明一下：`（模型等待话术引导披露句，历史已披露移除披露后留下悬空引导语，发送前无复检）。现 `boss/hr_decision.py` 新增确定性残句/引导语校验（拒绝冒号/逗号/分号/省略号/破折号/连字符结尾或空占位、无下文引导语；同时验证披露移除后的正文），`generate_holding_message` 不合格回退固定安全等待模板；`resolve_holding_reply` 供 `boss/unread/nodes_actions.py` 披露去重后与 `boss/unread/nodes_reply.py` 发送前复检，残句/违规文本按披露状态回退固定安全等待句，空 `human_review` 文本仍不发送；完整安全 holding、披露追加/去重、数字/长度/承诺边界与固定确认句保持；`holding_message` 提示词升至 `holding_message_v3`。仅合成回归验证，未操作真实手机、正式库或模型。

2026-12-28 新职位职位身份招聘者缺失补齐（离线实施，未实机）：实机 `job 213` 唯一 title/company 别名对应职位历史 `jobs.recruiter=NULL`，当前列表卡片可解析招聘者（如猎头联系人）时，`records/jobs.py::_resolve_job_id` 因 stored recruiter 为空而排除唯一候选并误报 `job_identity_ambiguous`，导致 `new-jobs` 批次在保存该职位后暂停、无法继续后续职位。现同 title/company 已存唯一 alias/job 候选（含 `stable_id` 命中与无 `stable_id` 的 same title/company fallback）历史 recruiter 为空且当前 recruiter 非空时允许匹配并补齐 `jobs.recruiter`；多个兼容候选或空招聘者与其它招聘者冲突仍 `job_identity_ambiguous`，唯一精确招聘者候选仍优先，全部非空但均不匹配保持原分离新职位行为，已存非空 recruiter 与当前不一致（含 `stable_id` 命中）按 `job_recruiter_mismatch` 拒绝且不覆盖；更新 SQL 仅在 recruiter 为 NULL 或空空白时显式补空，不覆盖已有非空招聘者。无 schema 变化，仅合成内存 SQLite 验证。

2026-12-28 短列表顶部搜索框边界证据修复（离线实施，未实机）：实机短列表滚回顶部后列表页没有“顶部”文字标签，解析得到 `top_evidence=None`/`top_reached=None`，`scroll_list` 在 `scan_direction=up`、`changed=False` 时仍报 `partial/list_scroll_no_progress` 并导致 `auto run` 重试耗尽停机。现列表解析将消息列表顶部唯一可见 `et_input` 搜索框（行子树外、屏幕内、RecyclerView 上方、占位符 `搜索联系人、公司、聊天记录`）识别为 `top_reached=True`；隐藏/离屏/行内/输入态搜索框及非消息页不证明顶部，列表滚离顶部后搜索框消失 `top_reached` 恢复 None。`boss/unread/nodes_entry.scroll_list` 既有方向同侧边界合同不变，只在 `filter_control_absent=True` 且 `changed is not True` 时按方向判 `list_exhausted`；长列表无边界证据仍 `list_scroll_no_progress`。仅合成 XML/临时库/替身验证，未操作真实手机或正式库。

2026-12-28 短列表无筛选控件滚动方向边界修复（离线实施，未实机）：实机短消息列表（约 10 条、首屏约 8 行、无筛选控件）在底部向上滚回顶部后 `changed=False` 且 `top_reached=True`/`bottom_reached=False`，旧修正在 `scan_direction=up` 时错查 `bottom_reached is True`，仍判 `partial/list_scroll_no_progress` 令 `auto run` 重试耗尽停机。现 `boss/unread/nodes_entry.scroll_list` 在 `filter_control_absent=True`、`changed is not True` 时按当前方向检查同侧边界：`direction=up` 需 `top_reached is True`，`direction=down` 需 `bottom_reached is True`，满足才返回 `list_exhausted`；`direction=down` 未到底时保留反向切 `up` 并重置 `seen_viewports`（`filter_control_absent` 之外不放宽）；没有同侧边界证明（仅对侧边界、边界 unknown 或长列表）仍保留 `partial/list_scroll_no_progress` 与覆盖未证明保护。`scan_list`/`scroll_list` 的 `list_exhausted` 统一返回 `coverage_unproven=False` 与 `scan_direction`，`boss/unread/routes._route_after_scan`/`_route_after_scroll` 将 `list_exhausted` 路由到 `restore_filter` 正常收尾；短列表先处理未读候选再收尾、空短列表同样完成；不放宽未知不重放与 canonical list coverage。仅合成 XML/临时库/替身验证。

2026-12-29 偏好契约与岗位/附件门控（离线实施，未实机）：`boss/role_fit.py` 改为纯函数读取本机可选偏好 `role_preferences.priority`/`avoid` 与可容忍说明，无偏好时中性默认不按行业岗位过滤；命中排除词且未命中优先词为 mismatch（`declined/draft` 中性婉拒、`role_mismatch`、skip），混合命中或配置偏好但未命中优先词为 uncertain；`hr_decision.py` 将 `profile.preferences` 与可选 `data/preferences.json` 字段级合并后的上下文注入 HR 决策请求，`sensitive_topics` 始终转人工，受保护子意图/敏感承诺任何 response_mode 禁止顶部动作并保留 LLM 缺失事实，任何非空 `missing_fact_keys` 禁止顶部动作，纯联系方式确认句不声称简历已发，个人经历/资格肯定声称需非泛化事实支撑（失败重试一次后安全 holding）。`records.load_hr_decision_material` 在会话无关联 `jobs` 行时回退 `hr_conversations.position`/`company` 保留岗位上下文；纯请求卡无上下文保守 uncertain。仅合成 XML/临时 SQLite/替身验证。

2026-12-27 matched 岗位附件/联系方式确认分支（离线实施，未实机）：仅 `role_fit=matched` 且 `intent=needs_human`、`response_mode=none/human_review`、非空原因全部属于附件/联系方式且来自 LLM 原始 `sub_intents`、无缺失事实、任一顶部授权且未 `skip_top_actions` 时可生成固定确认句；纯联系方式使用独立联系确认句，不声称简历已发送；其他 needs_human/uncertain/rejected/解析失败/未知仍跳过；仅合成验证。

2026-12-27 岗位分级与顶部动作门控（离线实施，未实机）：`boss/role_fit.py` 按本机可选偏好的优先/排除词项、薪资底线与岗位标题/公司/职责/薪资/合同输出 matched/uncertain/mismatch；`hr_decision.py` 复用分级并输出 `role_fit`/`skip_top_actions`，无偏好时中性默认不做行业岗位过滤；顶部动作仅允许最终 matched、未跳过、无缺失事实、未命中敏感主题且原因码仅对应 LLM 原始动作子意图的 interested 或纯附件/联系方式单一人工分支；`new_jobs` 在打开/开聊/发送前按同一偏好做列表卡片与详情过滤并记 `job_role_filter`，后续批次按 `skipped_role_mismatch`/`skipped_role_uncertain` 跳过。合成画像/XML/临时 SQLite/替身验证。

2026-12-27 未读 HR 语义适配与 `role_mismatch`（离线实施，未实机）：`boss/hr_decision.py` 与 HR 提示词保留 `role_mismatch` 原因码与 `skip_top_actions` 透传；敏感主题、受保护子意图和明确偏好排除可保守转人工/固定中性婉拒，语言能力等非方向事实不单独作为职业方向；`unread_messages._model_result` 透传 `skip_top_actions`，`unread/helpers._skip_top_actions` 兼容 `role_mismatch`，路由绕开顶部动作；`nodes_actions._persist_decision` 仅对 `below_salary_floor` 计 `skipped_below_floor`；合成测试覆盖。

2026-12-27 新职位重复会话防重（离线实施，未实机）：多个不同 `job_id` 映射到同一 `conversation_key` 时，前一个已核验招呼后后续重复职位继续执行 `conversation_start`/`send_text` 会导致同文新增出站歧义 `new_outbound_message_ambiguous` 与 `send_text=unknown`。现 `workflows/boss/new_jobs.py` 在打开前、详情后及开聊后发招呼前调用 `records.duplicate_job_skip_reason`：按公司+联系人（缺公司依次联系人+职位、预览哈希）及已存决定/会话映射识别目标会话是否已有其它职位已核验招呼（`job_completed` performed、`jobs.communication_note=conversation_and_greeting_verified`、`send_text` performed）或其它职位仍在处理（同会话 `send_text` pending/unknown 或活跃会话映射）；命中时经 `records.record_duplicate_job_skip` 幂等写入独立 `job_duplicate`（`not_performed`，原因 `duplicate_greeting_already_verified`/`duplicate_job_conversation`，脱敏证据仅会话键与职位 ID）并跳过，不打开/开聊/创建 `send_text`，不触发歧义，结果新增 `skipped_duplicate` 并计入 `duplicates_skipped`；后续批次凭决定跳过不重试。开聊成功但发招呼前才发现同会话已有核验招呼时，`conversation_start` 如实记 `performed`、不创建 `send_text`、不产生新 unknown，记录重复决定后返回列表继续。既有 `send_text=unknown` 的重复职位在 `job_decision_state` 返回 `skipped_duplicate`（仅当存在 `send_text` 决定并命中重复；仅有 `conversation_start=unknown` 的既有待核对职位仍返回 `needs_reconciliation`），扫描跳过该职位、原 unknown 决定/旧 operation/审核项原样保留不伪造成 performed/not_performed 且不阻塞其它职位。不同会话或不同职位未命中重复仍正常发送；真正多条新增出站歧义仍 `unknown` 不重放，开始沟通、发送、预算、冷却、unknown 不重放合同不变；仅合成 XML/临时 SQLite/替身验证。

2026-12-26 未读采集复用 confirmed-sent 已核实出站同键记录（离线实施，未实机）：实机 `unread-messages` 采集看到此前 `inbox reconcile-reply --confirmed-sent` 保存的 `new_outbound_verified` 出站时，因既有行分类/原因/观察时间与采集期望的 `unread_capture_outbound_v1` / `unread_visible_outbound_message` 不同而误报 `hr_evidence_message_key_conflict` 暂停整批。现 `records.capture._save_hr_message` 对同 `message_key`、同会话、同平台、同方向、同类型、同正文的已记录出站（`new_outbound_verified` 限 `text`，及 `unread_capture_outbound_v1`）接受审计字段差异并返回既有 id，保留原分类/reason/observed_at 与行内容、不新增重复行；inbound 同分类且业务字段一致时同样复用原行并保留原 reason/observed_at。业务身份字段或分类不兼容（含 inbound/未知/手工分类冲突）仍抛 `hr_evidence_message_key_conflict`；现有 `unread_capture_outbound_v1` 同键幂等、跨键仅对齐 `new_outbound_verified` 的去重规则、unknown 不重放与删除合同不变。采集成功后该出站仍以原 `new_outbound_verified` 参与决策材料来源 `verified_outbound` 与披露链接去重，新入站可按正常策略决策并进入授权删除路径。仅合成 XML/临时 SQLite/替身验证，未实机。

2026-12-26 Inbox `reconcile-reply --confirmed-sent` 历史扫描小跨度慢滚（离线实施，未实机）：实机向上历史扫描沿用聊天默认 300ms 快速手势与 25%–75% 跨度，一次滚动因惯性跳过多条消息使相邻完整视口无重叠（`history_viewport_gap`）。现 `BossActions.scroll_conversation` 与 `messages.chat.scroll_conversation` 增加可选 `swipe_fraction`（0.1–0.5）与 `swipe_duration_ms`（100–2000 整数毫秒），`messages.runtime._swipe` 支持慢速拖动；非法值在读取/手势前 `ValueError`，未传保持聊天 25%–75% 与 300ms 默认、列表/清理/普通 verify/tail proof 既有调用不变，trace 仅记脱敏数值。`boss/inbox_verify.py` 仅 confirmed-sent 向上历史扫描传 `swipe_fraction=0.2`、`swipe_duration_ms=900`，仍逐屏校验完整消息稳定键重叠/无缺口，无重叠、跳过中间消息、无进展、裁切不完整、预算或滚动上限仍返回既有 blocked 原因零写库保持 unknown；成功原子收敛、关闭待办与幂等合同不变。仅合成 XML/临时 SQLite 验证，未实机复验。

2026-12-25 Inbox `reconcile-reply --confirmed-sent` 真机视口空卡片残片与合法未知方向卡片兼容（离线实施，未实机）：实机滚动视口顶部仅露局部且 XML `bounds` 已裁切到可见区时，节点表现为 `direction=unknown/type=card` 空正文、无平台 ID、`boundary_clipped=False`、`missing_or_truncated` 为空；正常微信名片则为 `direction=unknown/type=card` 非空正文，旧逻辑一律按未知方向拒绝。现 `boss/inbox_verify.py` 的 `_history_complete_messages` 首/尾除显式 `boundary_clipped` 外至多各排除一个方向未知、类型为非文本（card/image/voice）、无正文/平台 ID 的空边界残片；完整序列允许方向未知但类型明确非文本且正文非空的卡片等上下文消息参与稳定键/顺序/重叠去重而不当作入站或未记录文本出站，仍拒绝内部空卡片/残片、方向未知+类型 UNKNOWN、空 TEXT、未解析类型/方向、正文截断、重复平台 ID 与重叠字段冲突；尾部原始末条为裁切或空残片仍拒绝证明最新尾部。排除残片后相邻视口仍须完整消息稳定键重叠且同键 `(message_id, direction, type, content)` 一致，全残片/无重叠/无进展/缺口仍 blocked；只读/零发送/确认/哈希/原子收敛/幂等/unknown 不重放合同不变，仅合成 XML/临时 SQLite 验证，未实机复验。

2026-12-25 Inbox `reconcile-reply --confirmed-sent` 视口边界裁切兼容（离线实施，未实机）：实机长会话滚到最新尾部时首/尾局部消息被视口裁切，旧 `history_view_incomplete` 阻断已发送确认。现 `boss/inbox_verify.py` 的 `_history_complete_messages` 仅排除明确 `boundary_clipped=True` 的原始首/尾条目（相邻完整重叠视口负责补全；内部 `boundary_clipped`、失序/空结果/重复平台 ID、除可由裁切 UNKNOWN 解释的 `message_type_unresolved` 外任何不完整/裁切标记、正文为空的 TEXT、完整 UNKNOWN 类型或 UNKNOWN 方向均仍拒绝）；尾部视口最后一条原始消息被边界裁切不能证明“无更新消息”而拒绝。历史签名、无进展、重叠/拼接、目标/出站识别与最新键均只基于完整序列；相邻视口需完整消息重叠且同键 `(message_id, direction, type, content)` 一致，否则沿用 `history_viewport_gap`/`history_identity_ambiguous` 零写库。成功仍唯一匹配 `reply_sha256` 经 `confirm_hr_followup_reply_sent` 原子收敛、不发送、重复 `already_closed`；generic verify/unknown_send/`--confirmed-not-sent` 合同不变。仅合成 XML/临时 SQLite 验证，未实机复验。

2026-12-25 Inbox `reconcile-reply --confirmed-sent` 长会话历史核对（离线实施，未实机）：`boss/inbox_verify.py` 的 `run_inbox_verify` 新增仅已发送核对使用的 `scan_history_for_target`/`target_inbound_content`（默认关闭，generic verify/unknown_send/`--confirmed-not-sent` 合同不变）：从已证明最新尾部向上有界 `scroll_conversation("up")` 读取，以包含系统行/日期分隔/卡片在内的稳定键对相邻视口重叠对齐去重，按 DB 目标正文与平台 ID 派生键唯一识别目标入站；目标缺失/重复或身份冲突、滚动无进展、视口断档、裁切/消息不完整、预算或滚动上限、尾部未证、回复后仍有更新业务/新入站均返回稳定 blocked 零写库；成功时沿完整历史收集目标后的唯一未记录文本出站原文并校验其仍为最新非系统消息，再经既有 `confirm_hr_followup_reply_sent` 单事务收敛。`locate_message(ref=...)` 只证明页面/身份，空查询 `matched_count=0` 不代表目标已见；不发送/点击/输入/重放，重复已收敛仍 `already_closed` 零设备读取；仅合成/临时 SQLite 验证，未实机。

2026-12-25 Inbox 人工回复 `unknown` 显式已发送收敛（离线实施，未实机）：`boss/inbox_verify.py` 的 `InboxVerifyResult` 新增 `outbound_after_target_contents` 保留目标入站后未记录文本出站原始正文（展示 texts 仍去首尾空白）；`boss/inbox_reply.py` 的 `InboxReconcileReplyInput/Result` 支持 `confirmed_sent`，与 `confirmed_not_sent` 互斥且必须显式二选一，`run_inbox_reconcile_reply` 已发送模式经同一只读 verify 的历史尾部向上核对（身份/尾部/历史扫描唯一目标入站/已知出站对齐/顶部动作归属）要求恰好一条未记录文本出站且 UTF-8 SHA-256 精确匹配决定 `reply_sha256`，再经 `records.confirm_hr_followup_reply_sent` 跨 operation 单事务收敛 `performed`/`sent`、保存唯一 `new_outbound_verified` 出站并结清 pending 待办；零匹配/多匹配/哈希不符/目标不可见/尾部未证/身份异常/非 unknown 或决定不属该 item 均拒绝且零写库保持 unknown，重复已收敛返回 `already_closed` 零设备读取，不发送/点击/输入/重放。`records.followups` 新增 `_validate_sent_verification`、`confirm_hr_followup_reply_sent`，并与 `record_hr_followup_reply_result` 共用 `_store_followup_reply_outbound`；无 schema 变化，`confirmed-not-sent` 原语义与全部既有保护不变；仅合成/临时 SQLite 验证，未实机。

2026-12-25 未读筛选漏处理与错误 completed 修复（离线实施，未实机）：`boss/unread/nodes_entry.scan_list` 在已确认未读筛选下接受红点/角标无法证实为 unknown 的完整 HR 行候选（仍需过滤/未答/身份检查），对明确已读 HR 行、裁切行或动作层 `filter_content_unconfirmed` 标记报 `partial/list_coverage_unproven` 而非 completed；跨屏仍按既有 scroll_list/视口去重与边界合同滚动覆盖首屏之外的会话。`nodes_exit.restore_filter` 在恢复“全部”后发现未处理明确未读行（排除本批 handled、已答与达到 max_conversations 的预期余留）同样记 `list_coverage_unproven`/`coverage_unproven`，不改写幂等已处理行；筛选原状态未知仍暂停、known active 仍保留原筛选，重复运行不重复打开已处理/已答会话。仅合成 XML/列表与内存/临时库验证，未操作真实手机或正式库。

2026-12-25 Inbox `unknown_send` 只读收敛（离线实施，未实机）：`boss/inbox_verify.py` 在结果中补充目标入站可见性与目标入站之后未记录文本出站证据；`records.reconcile_unknown_unread_reply_send` 在单事务内校验只读 verified 证据并原子收敛 `hr_reply`、`unread_reply_input`/`unread_reply_send` 图动作、`hr_followup` 与对应 `unread_discovery`：尾部/目标范围完整且零匹配收敛 `not_performed`（不写消息、不发送、解除 admission），唯一匹配原回复原文收敛 `performed`/`sent`/answered 并写入唯一 `new_outbound_verified` 出站，多匹配/文案不一致/证据不足整体拒绝且不留下部分更新；重复收敛幂等，证据仅存脱敏原因与相对引用，不存聊天正文。无 schema 变化；仅合成/临时 SQLite 验证。

2026-12-24 Inbox 用户确认清空现有草稿（离线实施，未实机）：`InboxReplyInput` 新增默认关闭的 `confirmed_replace_draft`；`run_inbox_reply` 仅在显式开启且只读 verify 观察到 `input_draft_sha256` 时，将该哈希与 `known_auto_draft_hashes` 合并传给 `send_text`，并以 `required_replace_draft_sha256` 要求发送前两次读屏仍精确存在；草稿期间改变/消失/变为其它哈希仍 `draft_present` 零输入零点击，`freshness_only` 复核也返回当前草稿哈希并在确认替换路径要求等于本次回复全文哈希否则不点击。`records.reserve_hr_followup_reply` 新增可选 `confirmed_replace_draft_sha256` 仅在预留 payload 保存哈希级审计（不存正文，不加入自动草稿集合），无 schema 变化；默认行为、known_auto_draft_hashes、reconcile-reply、顶部动作产物识别、身份/freshness/unknown 不重放合同不变。仅合成临时 SQLite/XML 验证。

2026-12-24 Inbox 激活筛选清除与条件恢复（离线实施，未实机）：实机 `inbox reply`/`inbox verify` 在列表 `filter_active=True`（`tv_filter=取消筛选`）时误调 `set_conversation_filter("all")` 按“筛选”定位失败为 `blocked/target_unavailable`。`workflows/boss/inbox_verify.py` 与 `workflows/boss/inbox_reconcile.py` 现改用 `restore_conversation_filter(original_active=False)` 单次取消并确认 `filter_active=False`；原模式可由 `listing.filter_mode` 明确识别为 unread/read/all 时结束后显式 `set_conversation_filter(mode)` 恢复并确认，失败/未确认报 `filter_restore_failed`；模式未知时不猜 unread/read，继续完成 verify/reply 核心动作并记录 `filter_restore=not_restored_original_mode_unknown`，保持未筛选。`inbox_reply` 延迟恢复至发送/放弃确定后，已 sent 而恢复失败保留 sent 并附加 `filter_restore=failed`；清除本身失败返回真实 blocked 原因。CLI 与验证审计透传 `filter_restore`；合成回归覆盖未知/已知模式、清除与恢复失败、reconcile/reply 路径，未操作真实设备/库。详见 `boss/AGENTS.md` 与 Inbox 实施计划。

2026-12-24 auto review 操作时间格式修复（离线实施，未实机）：`workflows/unread_review.py` 的 `record_run_review` 插入 `operation_records` 时显式写入 `created_at=now`（与 `started_at`/`ended_at` 同为 `now_local_iso()` 的本地 +08:00 ISO），不再依赖旧库可能残留的 `CURRENT_TIMESTAMP` 默认值；`workflow_decisions` 审核项继续显式写本地 ISO。修复 `auto run` 每次写 `auto-review-*` 操作记录后在 `operation_records.created_at` 产生空格旧格式、进而令 `doctor check` 的 `database.schema` 报 `timestamp_format_mixed` 的问题；幂等、审计与 unknown 不重放合同不变，已有旧行仍由迁移兼容处理；仅合成临时 SQLite 验证。

2026-12-24 Inbox 顶部动作产物识别修复（离线实施，未实机）：新增 `database.queries.recorded_top_action_context` 只读返回同会话顶部 `graph_action` 最新状态/时间/operation 与同 operation 已核验回复出站键；`workflows/boss/inbox_verify.py` 的 `KnownTopAction`/`TopActionContext` 与动作归属规则把最近入站后已审计 `performed` 顶部动作产生的出站卡片/请求标为内部已知：同 operation 已记录 holding 出站前锚点候选按动作类别数有界归属，超额/锚点后/异钟点/旧动作前文本仍走 `answered_external` 与 superseded，无关键词猜测、不忽略所有出站；`inbox_reply`（verify/发送前 freshness/发送后证据/reconcile-reply）与 `cli inbox verify` 透传上下文；动作层卡片容器优先归类 `CARD`，取消无 pending 旧现场仍可会话级发送。无 schema/审计/unknown 不重放变化；仅合成/临时 SQLite 验证。

2026-12-24 未读结果分类、非静默停机与持久审核项（离线实施，未实机复验）：新增 `workflows/unread_classification.py` 纯函数/常量，`cli/commands/auto.py` 与 `workflows/auto_supervisor.py` 共用 A（系统/执行可重试，含列表覆盖/滚动未证明、视觉/恢复失败、确定无副作用未完成、`reservation_active`、设备底层 `timeout`/`adb_unavailable`/`command_failed`/`invalid_output`、`blocked/device_busy`；device_busy 重试前有界退避上限 30s；耗尽转 `needs_user` 并保留 `stopped_reason=unread_incomplete`/`unread_incomplete`/`unread_retries` 兼容字段）、B（意图/人工判断，不重试，写待审核并停在 `review_required`）、C（需用户确认，不重试；配置/前置失败从 unknown 改为 C；未列原因默认 C）、unknown（隔离只读待核对并 needs_user，不重放）与 device（断开/离线/未授权非静默停机）。`SchedulerState` 新增 `review_pending`，`plan_next` 返回 `idle/review_pending` 并压过未读/新职位/清理（只读 cleanup dry-run 保留），supervisor 停在 `review_required` 不再越过。新增 `workflows/unread_review.py`，复用 `workflow_decisions` 的 `decision_type=unread_review`（不新增表/列/迁移）幂等持久待审核项，subject_key 哈希、只存脱敏代码；供 Inbox 投影与 `inbox dismiss review:<id>`；工作流在采集 `needs_review`、顶部入口联合审核 hold/确认失败、采集审核 hold 的 preserve_pending 与拒绝删除身份未决时写审核项；`auto run` 运行级停机（A 耗尽、B/C、unknown；device 仅即时提示）幂等写入。`auto run` 单行 JSON/journal 新增 `needs_user`/`review_required`/`pending_reviews`/`pending_review_count`，不阻塞 stdin/TTY；`docs/`、`cli/AGENTS.md`、`workflows/boss/AGENTS.md`、`database/AGENTS.md`、`tests/AGENTS.md` 与三处 skill 同步。仅内存库/假执行器验证，未操作真实手机/正式库/模型。

2026-12-24 auto run 未读未完成优先级修复（离线实施，未实机复验）：`auto_supervisor.run_supervisor` 仅在未读 `completed` 时清零 `unread_pending` 并刷新；`partial`（含 `list_coverage_unproven`/`list_scroll_no_progress`/`unread_budget_exhausted` 等）或 `blocked` 等非完成结果保持未读最高优先级，在同一轮有界重试（默认 `max_unread_retries=2`，首次失败后最多再试 2 次），耗尽以 `stopped_reason=unread_incomplete`、步骤 `halted_reason=unread_retry_exhausted` 停机，不执行 cleanup --delete/new_jobs 等低优先级副作用，不伪报 completed；unknown/可能副作用仍沿用 quarantine+read_only（仅 cleanup dry-run）。每次重试仍由未读工作流自行做身份/已消费/幂等保护。`auto run` 载荷与 journal 增加脱敏 `unread_incomplete`/`unread_retries`，未读未完成停机时 status=halted、退出码 1。未读结果补充脱敏 `coverage_unproven`/`observed_viewports`，仍保留 partial/list_coverage_unproven 与既有覆盖边界，不改写 completed、不放宽未证明覆盖；operation partial/unknown/paused 收尾与复用 paused operation 后的准确 ended_at/final_status/final_reason 已补合成回归。`docs/BOSS直聘_自动工作编排_设计说明.md` 等已同步；本机未实机复验，不操作真实手机/正式库。

2026-12-23 Inbox 已知出站识别修复（离线实施，未实机）：`boss/inbox_verify.py` 的 `KnownOutboundMessage`/`known_outbound_from_rows` 与 `_outbound_view_status` 将完整会话已记录出站（含 `new_outbound_verified` 不透明键）按键或同类型同文出现次数对齐视口出站；`boss/inbox_reply.py` 与 `cli inbox verify` 使用 `database.queries.recorded_outbound_messages` 提供的完整会话历史，不再依赖旧 item 上下文键匹配。只有真正未记录的人工出站仍触发 `answered_external` 与待办 superseded；同文旧自动出站不干扰手动回复核验，无 pending 待办时仍可会话级发送。仅合成/内存库验证，未实机复验。

2026-12-22 Inbox 会话级回复修复（离线实施，未实机）：`workflows/boss/inbox_verify.py` 按会话身份、最新尾部与未记录人工出站核对，不再因目标旧消息滚出视口或最新入站变化拒绝（连续 HR 入站视为同一回复上下文）；`workflows/boss/inbox_reply.py` 不再要求 pending 待办绑定或最新入站相等，`_verified_outbound` 按已知出站键排除旧同文出站以支持连续多次手动回复；`records.reserve_hr_followup_reply` 允许非最新入站锚点与可选 `followup_id`，已成功回复可再次预留，仅未决/unknown 阻塞；成功回复仍关闭会话 pending 待办（最新入站 answered、更早片段 superseded）。身份/联系人/公司/预览校验、最新尾部证明、人工已答阻止、单次点击、审计脱敏与 unknown 不重放保留。仅合成验证。

2026-12-23 Inbox 发送前只读核对与显式未发出收敛（离线实施，未实机）：`inbox_reply` 发送前 `on_input_verified` 改为 `run_inbox_verify(..., freshness_only=True)`，只读当前聊天一次，不导航、不滚动，避免输入后改变控件布局与重复消耗 90 秒预算；`records.confirm_hr_followup_reply_not_sent` 仅允许显式确认 + verified 无未记录出站证据时跨 operation 把 `hr_followup_reply` unknown 收敛为 `not_performed`/`resolution=confirmed_not_sent` 并保留证据/历史，不自动降级、不覆盖非 unknown 状态；同时只读捕获手机输入框残留草稿 SHA-256（不存正文），预算/重试时 `known_auto_draft_hashes` 仅对已确认未发出且其后无 performed 的记录列出哈希，匹配时安全续发同文或清空替换不同原文，不匹配保持 `draft_present` 零触碰，收敛本身不触发发送。合成回归通过，未实机复验。

2026-12-23 Inbox unknown_action 核对与未读终态审计（离线实施，未实机复验）：`records.reconcile_unknown_unread_action` 可按顶部入口动作类型（resume/wechat/phone 入口与确认）原子收敛 graph_action/followup/discovery，`reconcile_unknown_unread_resume` 保留旧兼容语义；`inbox verify` 对 unknown_action 待办只读核对顶部 `requested/done`（简历另认系统已发送行），证明完成才结清，证据不足保持 pending 并记录 `action_not_proven`，会话完整不存在返回 superseded；只有真实 `hr_followup_reply`/回复发送未决预占才在设备前返回 `hr_followup_reply_unresolved`。`inbox reconcile` 与 `auto run` 前置收敛覆盖全部顶部入口 unknown，证据不足时未读 admission 仍保守暂停不重放。未读图暂停也写 `final_status=paused` 与 ended_at/final_reason，异常失败写 failed；暂停 operation 仍可被下一次根运行复用且保留检查点。仅合成验证。

2026-12-21 薪资底线婉拒措辞收敛（离线）：低于薪资底线时的固定回复说明岗位薪资条件不适合，不提候选人预期；Promptfoo rubric 明确“岗位条件不适合/因此不继续”不构成披露薪资金额或区间。低于底线判定、`declined/draft`、原因码、顶部动作跳过与无数字合同不变；本地离线评估，不代表实机验收。

2026-12-17 失败自动输入草稿安全替换（离线实施，未实机复验）：`records.known_auto_draft_hashes` 只读提取该会话本系统此前自动输入且未发送的旧草稿 SHA-256（关联职位 `send_text=failed/action_taken=0`，兼容旧记录按 `hr_conversations.job_id` 与新增 `conversation_key` 关联；或未读回复输入已尝试但最新回复非 `performed`；`unknown`/已成功回复不列入）。`new_jobs` 的 send_text 决定保存 `conversation_key`；未读回复节点、兼容未读入口与 Inbox 回复将其透传 `send_text(..., replace_verified_draft_sha256=...)`。动作层仅输入框非空草稿哈希精确匹配时清空重输（同文按已核验草稿直接发送），其它草稿仍 `draft_present` 零触碰；业务库不返回正文，图状态/检查点、全文核验、单次发送、unknown 不重放合同不变。合成回归通过；未实机复验。

2026-12-17 未读会话间读取复用（离线实施，未实机复验）：`unread/nodes_exit.return_list` 继续扫描路径只读取一次带截图列表并交给紧邻 `unread/nodes_entry.scan_list` 复用，会话间不再连续两次读列表；`scan_list` 把选中候选的本屏列表经 `candidate_listing_handle` 交给 `unread/nodes_capture.open_capture`，再透传 `begin_capture_unread(..., listing=)` 到 `BossActions.open_conversation(..., listing=)`，动作层保留前台包/Activity 新鲜度核对与失效回退完整读取，跳过动作内部整页列表读取；`begin_capture_unread` 复用打开返回的已核验聊天视口，跳过立即二次 `read_conversation`。句柄缺失、类型不符、重启、目标模式、未知/失败恢复均回退原路径；列表/XML/正文仍不入图状态或检查点，`conversation_limit`/`restore_filter`/`apply_filter`、筛选、身份、授权与 unknown 不重放合同不变。工作流专项 188 方法通过、回放 10 方法通过；全量 686 方法通过（48 既有缺语料 skip）；`git diff --check` 无输出。未操作真实手机、正式库、模型或网络，未实机验证。

2026-12-13 未读顶部动作全部完成时直接回复（离线实施）：`records.latest_graph_action_states` 只读返回同一会话各 `graph_action` 类型的最新状态（跨 operation 取最新、坏 JSON/缺字段跳过）；五种顶部动作记录全为 `performed` 时串行联合审核返回 `top_actions_settled` 并经 `_route_after_top_entries` 直达 `reply`，不读帧、不调模型、不写缓存；并行分支只消费串行预取的同一标记且未授权仍 deferred。`not_performed`/`unknown`/`reserved`/缺失记录及 terminal/recover 保持原路径，去重、授权、unknown、拒绝删除、薪资底线和回复合同不变。合并后工作流专项 181 方法通过；全量 664 方法通过（1 既有 skip）；`git diff --check` 无输出。未操作真实手机、正式库、模型或网络，未实机验证。

2026-12-13 目标回复上滑定位与收尾收敛（实机已发送 2 条回复）：目标模式在当前视口没有 HR 文本入站时，向上有界滚动到最近入站视口并以该视口重算目标键（`latest_inbound_unavailable` 暂停）；决策视口按消息键去重已存/快照补入行，避免同键不同解析类型触发 `input_invalid`；operation 非暂停收尾把本 operation 残留 pending 观察记为 `superseded`，unknown 保留。未读批次实机发送 2 条文本回复；目标会话本身因附件请求已处理被模型判 `none`，未发送。

2026-12-16 未读无总时效：用户确认未读最高优先级且不设时效。`cli auto run` 调用未读和未读前置只读 `inbox reconcile --all` 均显式传 `--max-seconds 0` 且不设子进程硬超时；`unread-messages` 与 `inbox reconcile` CLI 允许 `--max-seconds 0` 并归一为 `RunContext.max_seconds=None`（负数仍非法），`RunContext.remaining_seconds()` 对 None 返回无限；`run_unread_graph` 接受 `max_seconds=None` 且递归上限固定 50,000；`run_inbox_reconcile_batch(timeout_s=None)` 整批无总时效但单目标取证仍 90 秒上限；单次设备调用 `timeout_s`、历史滚动/恢复/unknown 隔离边界保留。`new_jobs`/`cleanup` 的 `--workflow-timeout-s` 与子进程硬超时不变；自动预算续跑分类保留为兼容。离线合成验证，未实机复验。

2026-12-15 自动编排改进实施：`auto run` 正常模式进入未读前检测 `reconcile/unread_resume` 待办并执行有界只读 `inbox reconcile --all`（180 秒上限，摘要 `unknown_preflight`+journal，失败仍按保守 admission 阻塞）；`inbox reconcile --all` 拆为串行取证 `capture_inbox_reconcile`、有界并行 XML 判定 `ThreadPoolExecutor` 与按顺序串行写回，`superseded` 同步写回，未新增 LLM 调用；未读 `paused/unread_budget_exhausted` 且无 `*_unknown` 计数分类为 `partial`，supervisor 保留 `unread_pending` 在同一轮续跑直至完成或 `max_actions`。`docs/BOSS直聘_自动工作编排_设计说明.md` 已同步；视觉审核并发、放宽 admission 未实施；本机未实机复验。

2026-12-12 自动调度只读原型：新增 `auto_scheduler.py` 纯策略（未读 > 新职位 > 清理，unknown 停机）与 `cli auto plan`；只读现有七表额度/冷却/清理时间和设备清单，不执行工作流、不新增表或运行时引擎。另新增 `auto_supervisor.py` 循环骨架：unknown 隔离动作并切只读（仅 cleanup dry-run），设备断开停止；`cli auto run` 真实执行器已接入现有 CLI，已有真机运行尝试，修复后的未读优先级自动调度尚未实机复验，整体仍有未验收边界。

2026-12-11 列表别名收敛（离线实施）：`records.save_job_discovery` 在招聘者由空变有（或稳定 ID 由空变有）导致 `alias_key` 变化时，复用同职位同列表身份的既有别名行并迁移其键，不再新增第二行；本机正式库已删除 5 行空招聘者版本别名（删除前备份保留在本地忽略目录），别名总数 42→37、重复分组归零。列表摘要首次保存时招聘者偶发为空的解析原因未定位，未实机复验。

2026-12-11 未读时延 A/B/C/D/E/G（离线已实施，未实机复验）：已答复断点终态改为 `superseded`，身份不可判定仍为 `not_performed`，不删除发现、消息或会话；续接前唯一列表行的预览 SHA-256 与库内最后消息一致且已答复时直接放弃并复用列表，其余情况完整续接。顶部只读并行分支用已存帧先判 XML，三入口明确则零模型缓存，unknown 才调用一次模型，失败 deferred 给串行节点。回复直接使用采集上下文与草稿，保留目标键及聊天身份核验、发送只点一次、出站增量确认和 unknown 不重放。固定确认句按顶部任一授权生成，不要求动作 performed；XML 输入全文明确时不做输入视觉审核，歧义才调用零参 `before_send` 救援。用户已接受忽略约 70 秒动作期间的新消息，以及“先声称、后补做；若动作失败则措辞与事实不符”的风险。正常输入仍在点击前写 input 终态与 send inflight，绑定已存采集帧；截图/XML 与检查点合同保留。工作流专项 173 方法通过；全量 624 方法（576 执行通过、48 既有缺语料 skip），未新增 skip；`git diff --check` 无错。约 180 秒只是目标，实际耗时与异常恢复待实机测量。

2026-12-11 断点已答复时放弃（已实机验证）：`boss/unread_graph.py` 续接采集为 `needs_review` 且库内最后消息已答复时，把旧发现记 `not_performed`、计数 `resume_stale_abandoned`，回全新扫描；未答复保持原行为。实机 run `unread-df6a1afc…` 验证断点被放弃、随后正常处理新会话，同轮最终确认 2.9ms、设备取证 5 次（改前 11 次）。细节见 `boss/AGENTS.md`。

2026-12-11 已答会话结案与扫描去重（离线实施，未实机复验）：`boss/unread_graph.py` 扫描路径已答时先对账待办再结案发现，已答持久化分支同步对账；`records.reconcile_pending_followups_after_outbound`/`conversation_already_answered` 新增，业务计数新增 `already_answered_skipped`；预览变化或查询失败不跳过。细节见 `boss/AGENTS.md`。

2026-12-11 已删除运行事件日志及停止哨兵；工作流直接执行，records 的 device_operation_id/device_trace 持久化保留。未读结果中的 record_phase、phase_timings、latest_phase_end 和 _timed 继续计时；resume_stale_abandoned 与 _abandon_pending(counter=...) 的业务结案和计数保留。

2026-12-11 `boss/unread_graph.py` 顶部动作复用点击/确认返回的配对证据构帧，最终联合确认复用最后一个动作的完成帧，证据不完整才回退重新采集；粗估每会话省约 10–22 秒，未实机复验，细节与暂缓项见 `boss/AGENTS.md`。

2026-12-11 `boss/unread_graph.py` 顶部入口结构分类复用 `read_conversation(expected_ref=ref)` 的页面/身份核验，再读取一次 XML；结构可执行时不再采集未使用的入口帧。每个顶部动作减少一次 `inspect_page` 与一次 `_capture`；真机实测 `resume/wechat/phone` 为 6.2/6.1/5.8 秒，三动作后结构确认 3.7 秒。回复仍受慢模型与预算影响，`send_text` 读屏节奏未调整。

# workflows 目录索引

2026-12-27 holding 恢复发送租约隔离与假确认/误结案恢复（离线实施，未实机）：`workflows/boss/unread/nodes_reply.py` 的回复输入/发送 `graph_action` 在 `holding_recovery` 新确认路径使用 `records.holding_recovery_reply_scope(reply_decision_id)` 独立作用域，旧 holding 已 `performed` 的同消息输入/发送租约不再被取用；新确认必须真实输入、点击发送并由 B2 唯一新增出站核验后写 `performed/sent`，否则按未知/未执行保留且不结案，unknown 只读核对不重放；新确认出站键包含作用域避免与同入站旧 holding 或假记录确定性键冲突。`workflows/boss/unread/nodes_actions.py` 显式目标恢复判定扩展为待办 pending、仅被旧 holding 出站对账误结案 answered、以及缺少自身 scoped 发送动作的假确认记录；保存决定前调用 `records.prepare_attachment_holding_recovery` 原子失效假确认、仅删除精确匹配的假 `new_outbound_verified` 文本出站并重开误结案待办（`holding_recovery_invalidated_reply_id`/`holding_recovery_reopened_followup_ids` 审计进决定参数）；回复节点在预留前再次幂等准备并由 `reserve_hr_reply(allow_holding_recovery=True)` 硬校验只追加一次，真实确认成功后 detector 返回 None 拒绝再次预留。`workflows/boss/unread/nodes_capture.py` 未决发送检查使用 `any_scope=True` 发现新作用域租约；`workflows/boss/unread_messages.py` 的 `_outbound_record` 支持可选 scope。非显式目标、未决回复/人工已答、非纯原因/非 matched、其它已核验回复仍按原 already_answered 或拒绝路径，不放宽正常防重复边界。仅合成 XML/临时 SQLite/替身（含并发准备）验证。

2026-12-27 内嵌附件请求唯一同意与已发 holding 的显式目标恢复（离线实施，未实机）：`actions.boss.shortcuts.inline_attachment_consent_target/tap_inline_attachment_consent` 只认消息流卡片内精确标题 `我想要一份您的附件简历，您是否同意` 与同卡唯一可见可点击 `tv_dialog_btn_right` 精确标签 `同意`；`boss/unread/nodes_actions.py` 的 resume 顶部动作在既有 `role_fit=matched`、resume 授权与纯附件/联系方式二次门控通过后，改为优先单次点击该同意按钮（缺失才回退原顶部入口），标题存在但歧义/不可点击时零点记 unknown，已有 unknown/inflight 不重放，点击后仅凭既有已发送系统行/顶部状态/after-click 视觉确认实际发送才记 performed 并继续后续动作与固定确认句。`boss/unread/nodes_reply.py` 与 `workflows/records/` 的 `pending_attachment_holding_recovery`/`reserve_hr_reply(allow_holding_recovery=...)` 支持显式目标 `unread-reply --conversation` 对“最新 `hr_reply` 已发送 holding + 同入站纯附件/联系方式 pending `hr_followup` + 旧决定为 matched 岗位 `needs_human` `none/human_review` 纯原因分支 + 无未决 `hr_followup_reply`”绕过 already_answered，复用旧参数重建顶部门控并发送一次固定确认句；保留旧 holding 与新确认两段出站/回复审计，成功后按同会话出站对账关闭待办，重复恢复/其他 performed 回复/非显式目标仍拒绝或保持原 `already_answered`。仅合成 XML/临时 SQLite/替身验证。

2026-12-26 开聊后聊天页不误判不匹配建议层与 job191/decision 1545 保留策略（离线实施，未实机）：修复 `actions.boss.messages.send.start_conversation` 成功进入 `CHAT` 后聊天页通用 `tv_desc`/`tv_reason`/`btn_go`/`iv_close` 被误判 `job_match_suggestion_unrecognized` 的缺陷；现建议层检测仅限 BOSS `JOB_DETAIL`/`DIALOG`，`CHAT` 等页面继续既有成功路径并进入 `send_text`/`job_completed`。已错误落库的 job191/decision 1545 `conversation_start=unknown` 保持原样、不自动发送或重放；下一次 new-jobs 入口恢复在聊天页失败（零写库）后，列表扫描按 `needs_reconciliation` 跳过 job190/job191 并继续下一 eligible 职位发首页版招呼；1545 后续清理另行显式处理。真实不匹配弹层跳过、恢复/跳过 unknown 不阻塞批次及全部既有合同不变。

2026-12-26 新职位不匹配建议层跳过与遗留 unknown `conversation_start` 尽力自动恢复（离线实施，未实机）：`workflows/boss/new_jobs.py` 识别 `start_conversation` 返回的 `status=skipped/reason=job_match_suggestion`，记 `conversation_start=not_performed`（`action_taken=False`，`decision_value.reason=job_match_suggestion` 与脱敏证据）、计 `skipped_mismatch` 后回职位列表继续下一职位，不写 send_text/问候语、不重试同职位；错误仍按 `effect_may_have_occurred` 记 failed/unknown 并暂停。批次入口在 pending operation/非沟通发送未决检查后、日限/冷却前对 `records.unknown_conversation_start_decisions` 逐条先校验决定/operation/job 身份且无 performed/pending conversation_start、任何 send_text、job_completed、jobs 完成字段、关联 hr_conversation 冲突，再调用 `BossActions.recover_job_match_suggestion` 核对 BOSS 职位详情身份与不匹配建议层并只点唯一 `iv_close`，成功后经 `records.converge_unknown_conversation_start` 单事务把旧 unknown 收敛 `not_performed`/跳过（保留旧 operation 终态、原 payload/device_operation_id、恢复证据与 transition），同批可继续处理下一职位并发新招呼。恢复失败（当前不在目标职位详情、页面未知/身份不符、弹层缺失或歧义、关闭未证实、证据不足、记录冲突）保持 unknown 零写库不重放并继续其它候选与正常列表扫描，按 needs_reconciliation 跳过该职位（`skipped_reconciliation`）后处理其它职位，不整批 paused/unsupported_page 阻塞；设备非 READY/状态读取失败仍 `skipped/device_*`，时间预算耗尽 `skipped/time_budget_reached`，设备级动作失败仍暂停。结果含 `skipped_mismatch`/`recovered_conversation_start`；`workflows/records/jobs.py` 新增跳过原因常量、`job_decision_state=skipped_mismatch`、可选 `finish_decision(reason/evidence)` 及恢复身份校验/原子收敛函数；既有去重、预算、额度/冷却、pending operation 与 unknown 不重放合同不变。仅合成 XML/内存 SQLite/替身验证。

2026-12-12 `RunContext.authorization_sources` 保存 CLI 授权来源快照；授权决定写库时以明确来源记录 `user_explicit`/`policy_default`，缺失或关闭记录 `none`，授权布尔值和工作流执行判定不变。

2026-12-12 数据库结构第二批：`records.save_unread_checkpoint` 将主体键写为 `conversation_key`/`observation_key`，无主体时写 `operation`+`operation_id`；结案按 `operation_id` 定位。视觉审核将 `frame_ref` 存为主体键，逻辑审核引用仍保存在记录 JSON。授权来源由 CLI 透传到业务记录。未改发送、删除、身份匹配或待办生命周期语义。

2026-12-12 HR 决策材料：`records.load_hr_decision_material` 只读读取会话 `hr_messages`、最近最多 5 份可解码 `hr_capture` 回填（含快照 `history_messages` 已同步新增后缀）和关联职位上下文；决策输入按当前采集为顺序骨架合并，匹配来源绑定当前消息解析键，补入消息同时间戳保持存量/快照插入顺序。限制 30 条/6000 正文字符，丢弃时标记 `material_truncated`。正文只经串行预取进入 runtime scratch/本次请求，不进图状态或检查点。

2026-12-11 清理计数与检查点治理（离线实施，未实机）：`cli/commands/cleanup.py::_finalize` 现在按本 operation 的决定行回填 `action_count`/`decisions_count`，不再固定 0；`scripts/migrate_database.py --apply` 增加历史 operation 计数回填（本机 15 条）。`graph_runtime` 新增终态线程回收，`run_unread_graph` 在 operation 关闭后自动回收本次检查点线程；历史检查点由 `scripts/prune_checkpoints.py` 清理（本机 55 线程/236 checkpoint，VACUUM 后 20KB）。未实机。

2026-12-11 记录层键与审计一致性（离线实施，未实机）：`save_conversation_start` 的消息键不再拼接会话键（旧数据曾产生 54 条 `boss:boss:observed:`）；`register_boss_hr` 在规范键不存在时按公司+联系人回退旧 `boss:observed:` 会话，避免未读路径与开聊路径各建一条；`record_graph_action_result`/`mark_graph_action_inflight` 的 transition `from` 取上一条 `to`，终态清除 `inflight`（历史记录不改写）。未读时间统一 +08:00 由 `RunContext.now_local` 和 `database.models` 提供。全量 623 方法通过（1 既有 skip），未操作真实库。

2026-12-11 开头列表与拒绝跳过收尾读取优化（离线完成，未实机）：`boss/unread_graph.open_messages` 只读取 XML/筛选及行身份（`include_screenshot=False`），后续 `scan_list` 仍保留截图/角标分析。拒绝删除的无删除跳过路径把已有列表放 runtime scratch，以独立 `restore_filter_listing_handle` 带到收尾，扫描只释放普通列表句柄；删除已派发的 performed/not_performed 路径不复用旧列表。恢复优先独立句柄、其次普通句柄，随后释放并清空两者；未触碰/原筛选保留时只清理，缺失/类型错误或前台/Activity 不符仍回退完整读取。图状态/检查点没有新增 XML/列表正文，筛选/删除/扫描/暂停合同保持。专项 159 方法通过，全量 571 方法（525 执行通过、46 缺语料 skip），新增 3 方法/13 参数场景，`git diff --check` 无错；预计入口省 7–10 秒、拒绝跳过恢复省约 10 秒，未实机验证。细节见 `boss/AGENTS.md` 与未读实施计划。

2026-12-11 未读列表入口读取复用（离线完成，未实机）：`boss/unread_graph.identify_page` 使用只读 `read_page_snapshot`，快照只留 runtime scratch，图状态/检查点仅携带 `page_snapshot_handle`；`open_messages` 消费快照，经 `_open_messages_with_recovery(..., before=...)` 传给动作层，再把已读列表存为 `filter_listing_handle`。`apply_filter` 消费有效 ListPage 给 `set_conversation_filter(before=...)`，句柄缺失、进程重启、被淘汰或类型错误均传 None 回退；动作层核对 BOSS 前台及同 Activity。fallback 下已确认未读列表经现有 `stash_prefetched_listing` 供紧邻 `scan_list` 消费一次，仅非 resume 路径启用，后续扫描仍原读取。页面、筛选确认、身份、点击/扫描次数、暂停原因及 unknown 不重放不变。专项 156 方法全通过，全量 571 方法（525 执行通过、46 skip），`git diff --check` 无错；预计每批节省约 14–19 秒，未实机验证，详情见 `boss/AGENTS.md` 和未读实施计划。

2026-12-11 未读批量收尾复用（离线完成，未实机）：`boss/unread_messages._read_message_list` 默认保持截图读取，可透传 `include_screenshot=False`（含恢复重读）；`boss/unread_graph.return_list` 只读结构，把列表存在 runtime scratch 并在正常/上限两条路径返回随机句柄，XML/行内容不入图状态。`restore_filter` 透传有效列表给动作 `before` 并消费句柄，fallback 对明确 MESSAGES + 未筛选的返回结构跳过视觉确认，always/不确定仍走既有审核与暂停；继续扫描时释放旧列表防止跨滚动复用。专项 153 方法、全量 559 方法通过（全量 29 项缺本机语料 skip），`git diff --check` 无错；预计节省 20–25 秒/批，未操作真机、真实模型、正式库或画像。接口与测试细节见 `boss/AGENTS.md` 和未读实施计划文末。

2026-12-11 完整批量实机：`unread-messages --max-conversations 1` 消费一个新未读会话，简历按系统提示判定已完成、微信/电话执行、回复送达、筛选恢复；模型端点因默认 `Python-urllib` UA 被 Cloudflare 1010 拒绝的问题已在 `llm/client.py` 修复为 `job-agent/1.0`。

2026-12-11 `boss/unread_graph.py` 清除续跑及采集成功后的失效恢复控制状态，防止目标聊天采集成功后被旧检查点导向 recover；成功后继续三路只读审核，审核 hold 仍暂停，真实设备错误保留受限恢复。图结果增加 `recover_stage/recovery_reason/recovery_attempts`；不改变身份、unknown 或发送/删除合同。合成验证，未实机。

2026-12-11 单会话目标采集先识别当前页面：`boss/unread_capture.py` 的 `allow_read=True` 路径在已打开 CHAT 时通过 `read_conversation(expected_ref=ref)` 核验后直接读取，仅身份不符或不可用时才返回消息列表重开；列表起点和弹窗恢复沿用原路径。批量 `allow_read=False` 仍先列表打开再读取，身份校验与 unknown 不重放合同保持。仅离线合成验证，未实机验证。

2026-12-11 目标模式读取瞬间页面切换：已打开 CHAT 的首次读取在确定无副作用时遇到 `identity_mismatch`、`identity_unavailable`、`unsupported_page` 或 `invalid_page`，统一返回消息列表后重新打开并读取；目标图节点对最终页面状态错误直接暂停，不请求设备恢复。其它错误、可能已发生副作用和批量 `allow_read=False` 保持原行为。仅离线合成验证，未实机验证。

顶部动作使用 XML 结构判定优先；三个精确标签均唯一时直接执行/跳过，只有结构 unknown 才视觉回退。三动作完成后统一进行一次联合视觉确认，失败最多重试一次，两次均使用主模型；连通性由启动合成探针检查。仍失败暂停且不重放。未实机验证。

2026-12-11 目标模式采集入口与顶部入口判定：`begin_capture_unread(allow_read=True)` 在已打开匹配 CHAT 时直接读取，页面已切换到非列表页（首页/职位）时先 `open_messages` 再打开，读取瞬间 `effect=false` 的页面/身份错误返回列表重开；批量路径不变。交换入口按点击后标签只记一次结果，无弹窗且仍可操作时复读并在仍可操作下补点一次，仍无效记 unknown；unknown 写 Inbox 待办。事实校验允许复述当前会话中的项目/公司实体，数字仍只来自所选事实。顶部标签分类按真实视觉顺序“电话、微信、简历”配对，并把「查看微信」「查看电话」记为 done；无 dialog 资源的交换确认框按唯一标题/交换号/取消确认识别为 DIALOG。三动作完成后的联合确认先结构判定（简历标签保持「发简历」时要求记录为 performed/already_done），失败才视觉重试一次。附件/联系方式固定确认句接受 none 与 human_review，确认决定保存后使用新决定 id 预留发送。2026-12-11 实机：正式库与验收库目标均返回 `sent`。

`reconcile_unknown_unread_reply_send` 在 BEGIN IMMEDIATE 单事务内要求 `hr_reply`/followup/evidence 身份一致与只读 verified 证据通过（尾部/目标入站可见、匹配数为 0 或唯一匹配原文、无绝对路径/正文存储）；`performed` 原子更新 hr_reply 为 `performed/sent`、写唯一 `new_outbound_verified` 出站、图动作 send/input 为 performed、待办 answered/resolution=performed、discovery performed；`not_performed` 收敛 hr_reply/图动作/待办/对应 discovery 为 not_performed/dismissed/not_performed 且不写消息；已一致终态幂等跳过，任一项冲突整体回滚，不改无关未决。

`resolve_hr_followup(..., external_outbound_keys: tuple[str, ...] | None = None)` 向后兼容旧调用；可选证据只用于 answered，在同事务将 resolution=answered_external 与 external_outbound_message_keys 写入原待办 payload，action_result 仍 answered。note 仅为可读审计，普通 answered/dismissed 不变。

unknown 外部动作（文本发送、顶部入口、拒绝删除）通过 `records.save_unknown_action_followup` 幂等写入 `hr_followup` Inbox，原因码为 `unknown_send`/`unknown_action`/`unknown_delete`，并保存会话键、动作类型和相对证据引用。Inbox `verify` 只读核对；只有唯一同文出站、入口请求中/已处理或完整列表确认会话不存在时才关闭为 performed，无法证明保持 pending。pending unknown 的拒绝删除在重复运行时跳过，不能重放；未实机验证。

2026-12-10 T7：`records`（`holds.py`）新增 `acquire_device_hold(serial)`，以去除首尾空白的设备 serial SHA-256 为同机 OS 锁键，不依赖业务库、decision 或工作树；忙时返回 None，进程退出自动释放。CLI 六种设备入口共用该锁，不承诺跨主机。`record_hr_followup_verification(ctx, decision_id, *, verification)` 通过 BEGIN IMMEDIATE 只更新 pending 待办的 verification/updated_at，保留其它 payload 与 action 字段，终态返回 False；仅接受已知状态/原因码、有效时间、相对证据引用及可选筛选恢复状态 `filter_restore`（`restored`/`failed`/`not_needed`/`not_restored_original_mode_unknown`）。成功 verified 也保存以清除旧 missing 等展示依据。会话键统一引用 database.queries.boss_conversation_key；预留复用 has_unresolved_inbox_send，禁止同会话未决人工/自动回复和会话级图动作下的新人工发送。仅离线已实施，未实机。

本目录实现求职工作流的业务编排、持久化边界和 BOSS 专属支持能力。当前对外可见的工作流由 CLI 分为 `new-jobs`、`unread-messages`、`unread-reply`（单会话回复）、`chat-shortcut` 和 `cleanup`（只读 dry-run 与正式删除两种模式）；根目录保留共享运行时与 `WorkflowDecision` 决定值对象，`boss/` 承载 BOSS 专属工作流、页面语义和恢复逻辑。

## 目录职责

- 根目录：共享运行上下文、`WorkflowDecision` 决定值对象、SQLite 七表记录、兼容入口及 BOSS 子包导出。
- `boss/`：BOSS 新职位批次、未读 HR 持久化图、聊天顶部单次动作、HR 语义判断、采集、视觉审核、异常恢复、检查点、消息清理只读扫描与正式删除批次。
- 本目录不实现设备原语或页面动作；设备与 BOSS 页面能力由 `actions/device/`、`actions/boss/` 提供。
- 工作流使用现有 SQLite 七表；除 LangGraph 检查点文件外，不新增业务表或调度引擎。根目录 `auto_scheduler.py` 只提供只读策略建议，不执行任务、不构成运行时调度引擎。

## 记录持久化

未读采集审核通过后，`records.commit_hr_capture` 按原顺序结构化保存本次锚点后新增后缀与最新视口新增双方消息（含手机上人工发出的回复），锚点及更早旧消息不重复写入；入站仍使用 `unread_hr_evidence_v1` / `unread_inbound_message_evidence`，采集可见出站使用 `unread_capture_outbound_v1` / `unread_visible_outbound_message`，保留解析类型，不冒充 `new_outbound_verified`。system/unknown 方向及空正文不写入；更早新增后缀先在 `prepare_capture` 转为带 `history_suffix` 标记的条目，与最新视口新增条目按旧到新顺序追加，快照 `history_messages` 仍携带已同步更早新增后缀供决策上下文。出站键优先平台 ID，否则由会话、方向、类型、正文、时间与视口内同字段出现次数派生；同键仍校验全部业务字段，一致时重放复用，不一致时报冲突；其中同键同会话/平台/方向/类型/正文的既有 `new_outbound_verified`（文本）或 `unread_capture_outbound_v1` 出站直接复用原行并保留原分类/reason/observed_at（不因审计字段差异冲突或重复写入），身份字段或分类不兼容仍报 `hr_evidence_message_key_conflict`。不同键仅将最新视口出站与同会话、类型、正文的已核验出站按视口出现次数对齐，避免同一条已核验发送重复入账（历史后缀新增出站不作跨键吞并）；旧采集出站不参与跨键计数，故视口外的历史同文消息不会抑制当前视口的新键消息。一次提交的新行共用采集时间并先更早新增后缀后最新视口新消息的顺序插入，重放保留首次时间和行序；`evidence_saved_count` 继续只计新增入站。最新视口双方消息与快照保持同事务，入站目标键、待办锚定、快照 payload 和图状态正文限制不变。仅合成验证，未实机。

`workflows/records/`（兼容包，`records` 为原导入名）的结果写入函数支持可选顶层字段 `device_operation_id` 与 `device_trace`：
`record_graph_action_result()`、`record_message_cleanup_result()` 和 `finish_decision()` 均接受关键字参数 `device_operation_id: str | None = None` 和 `device_trace: dict[str, Any] | None = None`。仅当调用方提供非 `None` 值时，对应键才写入 `workflow_decisions.decision_value` JSON；缺省时不写该键，也从不写 null。`device_operation_id` 来自 `BossActionError.device_operation_id`（op-N 格式），来源包括 `unread_graph` 的顶部动作/发送失败、`new_jobs` 的 conversation_start/send_text 失败、`message_cleanup` 的 delete_conversation 结果。`device_trace` 在设备 trace 不可用时由 `actions.device.trace.trace_unavailable_marker()` 生成，形如 `{"available": false, "error": "trace_create_failed"}`，只在记录失败/unknown 时写入。不改 database/schema.sql、database/models.py、database/queries.py；不新增表/列/迁移；对旧记录无影响。


## 文件分类

文件按职责拆分，不按“每个文件一个工作流”拆分：

| 类别 | 当前文件 | 职责 |
|---|---|---|
| CLI 可见业务入口 | `boss/new_jobs.py`、`boss/unread_messages.py`、`boss/unread_reply.py`、`boss/chat_shortcut.py`、`boss/message_cleanup.py` | 接收参数、执行一个明确的业务批次或单次动作；对外工作流入口为 `new-jobs`、`unread-messages`、`unread-reply`、`chat-shortcut` 与 `cleanup`（只读 dry-run / 正式删除）。 |
| 图编排与检查点 | `boss/unread_graph.py`（兼容导出）、`boss/unread/`（图实现包，含 `nodes_actions_helpers.py` 纯判定 helper 与 `nodes_actions_records.py` 顶部动作预留/审计 mixin）、`boss/checkpoint.py`、`boss/graph_runtime.py` | 保存未读工作流的节点顺序、条件边、恢复状态和 LangGraph/SqliteSaver 装配；节点拆分与合同见 `boss/AGENTS.md`。 |
| 采集、语义与视觉 | `boss/unread_capture.py`、`boss/hr_decision.py`、`boss/unread_visual.py` | 分别负责会话采集、HR 语义判定和受限截图审核；不直接发送或删除。 |
| 异常恢复 | `boss/unread_recovery.py` | 识别弹窗、保存现场、生成恢复候选并执行单步复核。 |
| 只读清理扫描 | `boss/message_cleanup.py`、`boss/message_cleanup_helpers.py` | 保守时间/身份/候选纯函数（迁入 helper 模块并由旧模块重导出）、只读分页 dry-run，以及先审计后删除的正式删除批次。 |
| 自动调度策略 | `auto_scheduler.py` | 纯函数选择下一类任务；只读额度/冷却/清理到期与 pending 审核数；`review_pending>0` 返回 `idle/review_pending` 压过未读/新职位/清理（只读 cleanup 保留）；不执行设备或工作流，不新增表或运行时引擎。 |
| 未读结果分类 | `unread_classification.py` | 纯函数把未读状态/原因码分为 A/B/C/unknown/device（A 可重试；B/C 不重试需审核；unknown 隔离不重放；device 非静默停机；配置/前置失败为 C、未列原因默认 C）；不读设备/数据库/正文。 |
| 自动调度循环 | `auto_supervisor.py` | 离线循环骨架：注入状态提供器和执行器，unknown 隔离并切只读且 needs_user；设备断开停止。未读 `completed` 释放 `unread_pending`；A 保持最高优先级并有界重试（device_busy 退避），耗尽 `unread_incomplete` + needs_user（retry_exhausted）；B/C 不重试、`review_required` 非静默停机；`idle/review_pending` → `review_required`；均不把 cleanup/new_jobs 提到未读之前。新职位暂停、清理安全停手不隔离且新职位本轮不再重复派发；步骤记录 `result_reason`。 |
| 持久未读审核项 | `unread_review.py` | 复用 `workflow_decisions` 的 `unread_review` 记录幂等保存/关闭待人工审核项（无新表/列），哈希 subject_key、只存脱敏代码；供 Inbox 投影、`inbox dismiss review:<id>` 与 `auto run` 运行级停机交接；`record_run_review` 最佳努力写库，操作与决定时间均显式使用本地 +08:00 ISO（不依赖旧库默认值），未捕获内容或路径。 |
| 共享运行与持久化 | `context.py`、`records/`（兼容包）、`decision.py`、`llm.py` | 运行上下文、七表事务与兼容导出（子模块按职责拆分，见 `records/AGENTS.md`）、`WorkflowDecision` 决定值对象和模型适配边界；供多个工作流复用。 |
| 包导出与文档 | `__init__.py`、`AGENTS.md`、`CLAUDE.md` | 惰性导出、目录索引和运行时规则转引，不承载业务顺序。 |

`workflows/boss/` 中辅助文件的存在不等于新增对外工作流；只有 CLI 合同和实机验收都定义后，才能登记为新的工作流入口。消息清理登记只读 dry-run 与正式删除两种模式；删除批次继续复用 `workflows/records/` 的派发预留/审计与 `actions/boss/cleanup.py` 的删除动作，不得在本目录复制设备原语或另建第二套持久化层。

## 对外工作流入口

### 1. 新职位批次 `new-jobs`

```text
python -m cli workflow new-jobs --serial SERIAL [--manual] [--evidence-dir DIR]
  -> cli/commands/new_jobs.py
  -> workflows/boss/new_jobs.py:run_new_job_batch
  -> actions/boss
  -> workflows/records/
```

`boss/new_jobs.py` 负责通知导航、职位发现与保存、岗位方向过滤（`role_fit`；明确 mismatch/uncertain 在打开/开聊/发送前记 `job_role_filter` 跳过并返回列表，结果含 `skipped_role_mismatch`/`skipped_role_uncertain`）、职位级去重（含同一会话重复职位识别与 `job_duplicate` 跳过）、固定招呼沟通与发送核验、日限/冷却判断及批次收尾。结果计数包含 `skipped_duplicate`：目标会话已有其它职位核验招呼或仍在处理时，在打开/开聊/发送前安全跳过重复职位；既有 `send_text=unknown` 重复职位扫描时同样跳过并保留原 unknown/审核项不重放、不阻塞其它职位，开聊后发送前发现重复也停止发送不产生新 unknown。固定招呼由 CLI 从本机画像 `new_job_greeting` 取得（未配置时用通用默认句，默认明确独立开发、非 BOSS 官方功能并含个人主页 `www.miidea.top`，不含 GitHub 项目链接；项目实现链接只在 HR 回复披露句），不调用 LLM。新职位开始沟通只登记/更新 `hr_conversations`，不将初始可见消息写入 `hr_messages`；发送核验成功仍更新 `send_text`、`job_completed`、职位完成字段和批次计数，但不写招呼消息行。未读采集的 `hr_messages` 合同不变。职位级 `completed` 或 `needs_reconciliation` 会跳过并继续后续未沟通职位；`job_not_visible` 仅在确认无副作用时重读列表继续，其他未知结果暂停且不重放。写入失败必须停止后续外部动作。批次是否通过只以对应实机验收为准。选定 candidate 后、`open_job` 点击前还有预算余量保护：剩余预算不高于 `NEW_JOB_CHAIN_RESERVE_SECONDS`（60，依据真机单职位完整链路约 55–60s，未实机校准）时按既有 `time_budget_reached` 干净收尾，不派发打开/沟通/输入/发送副作用，也不产生新的未决沟通/发送决定，已保存 discovery 与已完成计数保留。

2026-12-11 `boss/unread_graph.py` 的单会话回复规则：只有非明确拒绝、原语义决定为 `human_review` 或 `none` 且原因码纯属附件/联系方式，并且顶部 resume/wechat/phone 本次至少一项被授权，才改为固定无数字确认句草稿；无顶部授权或同时含薪资等受保护原因时不生成，继续人工审核；用户接受先声称后补做及失败时措辞不符的风险。披露按同会话历史出站只追加一次（历史已有披露句/项目链接不重复；仅首页新职位招呼不算），长度与数字兜底仍生效。`cli/commands/unread_reply.py` 以关键字传递 `ctx`，图启动异常摘要只输出异常类型。仅合成/离线验证，未实机。

批次结束写入统一 `new_jobs` summary（计数白名单见 `SUMMARY_COUNTS`）；每个阶段记录成对的 `phase.start`/`phase.end`。

### 2. 未读 HR 消息 `unread-messages`

```text
python -m cli workflow unread-messages --serial SERIAL [--db PATH] [--max-conversations N] [--authorize-replies | --no-authorize-replies] [--authorize-resume | --no-authorize-resume] [--authorize-wechat | --no-authorize-wechat] [--authorize-phone | --no-authorize-phone] [--authorize-delete-rejected | --no-authorize-delete-rejected]
  -> cli/commands/unread_messages.py
  -> workflows/boss/unread_messages.py:run_unread_message_batch
  -> workflows/boss/unread_graph.py:run_unread_graph
```

这是本目录最复杂的工作流：`unread_messages.py` 只校验参数并保留图节点复用的 helper，真正业务顺序由同步 LangGraph `StateGraph` 承担。图内依次处理业务准入、前台读取、应用切换、识页、消息页导航、原筛选记录/应用、列表循环、会话恢复、开聊与采集、HR 语义判断、发简历/换微信/换电话、文本回复、返回列表、筛选恢复和收尾。

未读正式合同：扫描优先使用消息页右上角“筛选→未读”；仅当识别的会话列表没有筛选入口时才逐屏滚动兜底。筛选入口存在但选项不可核实时保留现场并暂停。

- 每次采集先登记 observation，再审核打开页/身份与实际采集页，通过后才写正式消息和完整快照并做语义判断；采集完成且页面/身份可读时审核 hold/不确认先落审计，保留 pending discovery 与部分快照，不写正式消息/complete、不发送，返回列表继续，证据帧/身份/页面不可用仍暂停。采集结果本身不可判断（如 `no_inbound_evidence`）时保留观察与部分快照，`unread_discovery` 记 `needs_review` 后回列表继续扫描后续未读，不整批收尾（2026-12-15 用户确认）。
- 拒绝分支（`intent=rejected`）跳过三个顶部动作并进入独立 `rejected_delete` 节点：默认开启删除，先返回消息列表按会话身份唯一定位；唯一命中后每次 B4 前先写 `unknown/delete_inflight` 预留，失败不派发，动作终态在该预留行核销为 performed/not_performed/unknown。终态审计失败时保留 inflight，恢复只暂停待核对且不重放；`not_performed`（确定无副作用）保存证据后复用 `UnreadRecovery` 做一次有界恢复，第二次删除前重新预留，最多再删一次；`unknown` 或可能已生效保留现场并写 `unknown_delete` 待办，仅只读返回消息列表且筛选状态可确认时继续扫描，否则暂停，绝不二次删除。身份歧义/缺失/页面或筛选不可确认时写 `skipped_identity_unresolved` 跳过并继续；`--no-authorize-delete-rejected` 关闭时只写 `rejected_delete/not_authorized` 审计并回落到原拒绝路径。仅删手机端会话，本地 `hr_conversations`/`hr_messages` 保留；未实机验证。非拒绝按发简历、换微信、换电话顺序执行，最后按已采集上下文与草稿回复；用户接受忽略约 70 秒动作期间的新消息。决定带 `skip_top_actions=true`（例如岗位薪资低于本机底线）时同样直接进入文本回复，不进入联合审核或任何顶部入口，即便三入口全部授权也零点击；文本回复仍只按 `--authorize-replies` 决定是否发送。
- 未读采集前用 `unread_capture.sync_conversation_history` 从手机当前底部最新消息向上逐条比对本地 `hr_messages`：本地不存在的非系统消息记录为新增，遇到第一条本地已存在消息（锚点）即停，锚点以上旧消息不重扫，锚点后到最底部为本次新增完整后缀；无本地锚点（全新会话）时在预算内继续向上直到显式顶部边界或预算耗尽。卡片/日期/送达状态/系统提示不参与锚点或移动判断，滚动只移动视口，按实际消息内容/锚点/顶部边界推进，不依赖固定滑动距离/步长/次数/高度。预算耗尽或证据不足保守返回 `complete=False`/`partial=True`，不伪造完整历史；完整同步时更早新增后缀与最新视口新增消息按原顺序幂等追加 `hr_messages`，重复采集不重写旧消息、不重复追加。发生滚动后按实际最新业务消息或显式最新尾部回底并只读核对最新业务消息与目标入站仍在，身份/页面异常直接上抛，回位失败仍 `history_restore_unconfirmed` 暂停不决策、不发送。待办恢复的 `_open_pending_conversation` 列表两侧定位每方向另受 `PENDING_SCAN_SCROLL_LIMIT`（60 次）硬上限约束，超限按既有 `target_unavailable` 暂停；目标模式无入站定位使用独立 `LATEST_INBOUND_*` 常量。
- 顶部动作按目标会话和动作类型在 `graph_action` 去重；文本回复按入站消息键在 `hr_reply` 去重。
- 所有外部动作在点击前预留，点击前写 `inflight`，未知结果只观察、不重放；证据不足或错会话暂停并保留现场。
- 顶部动作返回 `unknown` 时，经对应动作节点路由到 `finish_conversation`，记录待核对项并继续列表扫描；resume/wechat/phone 三个条件边都必须映射该目标，避免 LangGraph 抛 `KeyError` 并跳过收尾与筛选恢复。
- `--authorize-replies` 与 `--authorize-resume/--authorize-wechat/--authorize-phone` 相互独立；打开未读会话已消耗未读状态，故 CLI 侧五项动作（含删除）默认全部执行，只有对应 `--no-*` 显式关闭时才不执行该副作用并走既有 `*_not_authorized` 审计。仍可用 `--authorize-*` 显式开启；默认五类动作开启与全部关闭的无授权模式均已有真机运行记录（含真实发送回复；全部关闭只判断未发送，批量入口曾返回 `partial / conversation_limit_reached`），各开关组合和完整情形尚未全部验收。
- `--max-conversations` 必须为正整数，并计入 pending 恢复和新未读采集；每次运行都要求 Profile 与语义适配器，不提供跳过模型判断的仅采集模式。
- 同一业务库的未结根 operation 作为 LangGraph thread 复用，不同业务库使用独立检查点文件；图状态不保存聊天正文、截图字节、设备句柄或凭据。
- 相邻读屏复用：结构判定复用 read_conversation 的同次 XML（不再追加 dump_ui），结构可执行时同一页 XML 配对截图暂存 runtime 供 tap_chat_shortcut 作 before（前台包/Activity/页面分类/尺寸/标签任一不符回退完整读取）；打开会话审核与采集上下文共用同一帧、同一引用；tap DIALOG 的 after 证据供 confirm_chat_shortcut 作 before，重新核对前台/弹窗语义与动作绑定，语义不符回退；回复成功后的最终 CHAT 页面/XML 暂存 runtime，仅同会话 return_to 可作 before 复用，返回列表的最终 XML 再作 read_conversation_list(before=)，仍重新截图配对、任一守卫失败回退完整读取。原始 XML/PNG/聊天正文不进入 trace、图状态或检查点；仍只点击/确认一次，unknown 不重放；未实机验证。

图运行结束写入统一 `unread_messages` summary；计数来自最终图状态/payload，涵盖打开、发现、恢复、决定、证据、人工任务、跳过、低于底线跳过顶部动作（`skipped_below_floor`）、视觉兜底跳过/回退（`visual_review_skipped`/`visual_review_fallback`）、动作执行/未执行、新入站、输入法恢复失败，以及明确拒绝删除的 `rejected_deleted`/`rejected_delete_not_performed`/`rejected_delete_unknown`/`rejected_delete_not_authorized`/`rejected_delete_skipped`，键白名单见 `SUMMARY_COUNTS`。结果 JSON 另带 `pending_fact_questions`：本批次决定中出现的唯一 `missing_fact_keys` 数（图运行时集合、只计数），CLI 在大于 0 时向 stderr 提示运行 `profile pending`。

### 3. 聊天顶部单次动作 `chat-shortcut`

```text
python -m cli workflow chat-shortcut --serial SERIAL --action resume|confirm-resume|wechat|phone|cancel ...
  -> cli/commands/chat_shortcut.py
  -> workflows/boss/chat_shortcut.py:run_chat_shortcut
  -> actions/boss
```

`boss/chat_shortcut.py` 处理当前聊天顶部入口的单次点击，或显式取消附件简历预览。它保存点击前后页面、XML、截图和脱敏摘要，未知结果不重放；该入口不并入日常未读批次，也不承担自动回复判断。

动作完成或失败均写入统一 `chat_shortcut` summary（`clicks` 计数白名单见 `SUMMARY_COUNTS`）。

### 4. 消息清理 `cleanup`（只读 dry-run 与正式删除）

```text
python -m cli workflow cleanup --serial SERIAL --dry-run [--max-seconds N]
python -m cli workflow cleanup --serial SERIAL --delete [--max-seconds N]
  -> cli/commands/cleanup.py
  -> workflows/boss/message_cleanup.py:run_message_cleanup / run_message_cleanup_delete
  -> actions/boss（B3 列表读取/滚动/筛选 + B4 delete_conversation）
```

`boss/message_cleanup.py` 定义保守时间/身份/候选纯函数（`parse_conversation_time`、`cleanup_cutoff`、`is_cleanup_eligible`、`cleanup_identity`、`classify_cleanup_candidate`）。

`run_message_cleanup(actions, *, deletion_days, dry_run, operation_id, timeout_s, now=None)` 只支持 `dry_run=True`：单次采样上海时间与严格 N 个 24 小时 cutoff，只复用 B3 打开/读取/滚动完成分页、跨屏去重和候选分类，返回脱敏计数；不删除、不写数据库、不保存证据、不切换或恢复筛选。分页滚动时 `_scroll_to_top`、`_scroll_to_bottom` 与删除批次的 `_delete_by_screen` 把刚消费的当前页作为 `before` 传给 `actions.scroll_conversations`，跳过滚动前重复读取；`before` 的 filter_source/filter_active 由当前页保证，changed/overlap/filter_source 语义不变。`_scroll_to_bottom` 与 `_delete_by_screen` 传 `swipe_fraction=0.25` 小步连续性手势，`_scroll_to_top` 与批量归位保持默认手势；`viewport_gap` 仍为硬停止条件。

`run_message_cleanup_delete(ctx, actions, *, cleanup_days, operation_id, timeout_s, evidence_root=None, now=None)` 实现正式删除：单次采样 now/cutoff；读取运行前筛选状态，已激活时单击一次“取消筛选”并核验恢复未筛选、未激活时零过滤点击、未知/取消失败则零删除停止，此后不应用任何筛选（`filter_applied` 固定 False，结束保持未筛选）；每批至多 4 次 `down` 手势快速归位最旧端，只有显式 `bottom_reached=True` 才证明到达当前可加载列表最旧端（约 30 天可见边界，未证明报 `oldest_boundary_unverified`、零删除），再单遍向较新方向逐屏删除——每屏按行顺序对“HR + 时间严格早于 cutoff + 身份唯一完整”的行执行（超期 HR 不论 unread=True/False/None 都删，dry-run 分类不变；系统/未知/时间未知/身份不完整或歧义仍跳过；同屏同身份两行记 `identity_ambiguous`），删除成功后优先用动作返回的 `after` 证据重建当前视口继续本屏（`after` 缺失或页面不是消息列表时才回退 `read_conversation_list`，列表位移带入新行），本屏无候选才 `up` 滚一屏且要求相邻视口重叠（断档即停，使用 `swipe_fraction=0.25` 小步手势），已处理身份集合防止重复派发；每条先 `records.reserve_message_cleanup` 落库成功后才调用一次 `actions.delete_conversation`，并把刚消费的 `current` 作为 `before` 传入以跳过动作阶段 1 的重复整页读取（动作仍自行做前台守卫，证据不可用时回退完整读取）；`deleted`→`record_message_cleanup_result("performed")` 继续、`not_performed` 记录后停止整批、`unknown` 记录现场后停止整批且不重试、审计失败(`audit_failed`)不派发并停止；到显式顶部标记才算完整，否则报 `scan_reason=top_not_verified`（与 dry-run 上滑未到顶的 `top_not_reached` 区分），单屏读取、滚动与单条删除都只用剩余预算；每屏继续校验仍是消息列表且未筛选，筛选被重新激活/状态未知立即停止；证据写忽略目录 `data/acceptance/<run-id>/`，stdout 只给脱敏计数、固定 `relocated_skipped=0` 和相对 `evidence_ref`；单条删除约 10–20 秒（2026-12-10 复用页面快照后预计约 12 秒，未实机校准）。删除批次打开既有业务库（`create=False`）、登记 `operation_records` 并落终态。真机已实际执行删除超期会话（本机数据库记录保留），但整批仍可能返回 `partial / top_not_verified`（列表顶部覆盖未证明），列表底部约 30 天边界与完整扫描覆盖尚未全量验收；2026-12-09 实机首跑 deleted=0/relocated_skipped=24/budget_exhausted 后已从“先全量扫描再重定位”改为逐屏定位删除，同日再改为本次清除筛选+最旧归位+单遍删除流程。


dry-run 与删除批次结束均写入统一 `message_cleanup` summary（计数白名单见 `SUMMARY_COUNTS`）：包括 scan/dry-run 状态、扫描与候选数、deleted/not_performed/unknown/audit_failed，以及跳过分类计数；monitor 另将候选事件与删除派发/终态交叉核对。

### 消息清理派发预留接口（供正式删除批次调用）

`workflows/records/`（兼容包）为删除批次提供按本次运行去重的派发预留/审计接口；dry-run 不调用它、不访问数据库，正式删除批次在取得用户授权的 `--delete` 时调用：

```text
reserve_message_cleanup(ctx, *, subject_key, scan=None) -> MessageCleanupLease
record_message_cleanup_result(ctx, decision_id, result, *, subject_key, evidence=None) -> bool
```

合同：

- 以 `workflow_decisions` 记录 `workflow_id='message_cleanup'`、`decision_type='message_cleanup'`、`subject_type='conversation'`，`subject_key` 为会话指纹（公司+联系人，缺公司时依次联系人+职位、联系人+列表预览哈希）；不写 `hr_conversations`/`hr_messages`，不新增表。
- 去重范围限定在 `ctx.operation_id`：同次运行同一 `subject_key` 最多派发一次（重复请求返回 `authority=False`、`reason='duplicate_subject'`）；本次运行已有 `reserved`（前次 pending 未落结果）或 `unknown` 时拒绝派发下一条（`authority=False`、`reason='unresolved_predecessor'`），即 unknown 后停止后续预留。
- 跨运行可重新评估：新的显式 operation 以独立去重域重新读取手机现状再派发，历史决定不直接授权删除。
- 事务用 `BEGIN IMMEDIATE`（`_begin_immediate`）串行化，使独立连接的并发派发只有一方取得执行权；`reserve` 写入失败抛 `message_cleanup_reserve_failed` 并回滚，不留下可被误认的 `reserved`。
- `record_message_cleanup_result` 允许 `performed`/`unknown`/`not_performed`：`reserved` 只能转为一次终态；相同结果且相同证据的重放是真正无操作（整行不变，含 `updated_at`，返回 `False`）；相同结果但提供新的不同证据时只追加一条观察 transition，既有证据与终态保持不变；不同结果覆盖抛 `message_cleanup_state_conflict`；写入失败抛错，调用方必须停止后续外部动作。
- `dry_run` 路径保持无库访问；正式删除批次在 `--delete` 下调用本接口，先预留再删除。

## 根目录文件索引

- `__init__.py`：按请求惰性导出决定值对象与 BOSS 工作流主要类型和入口，避免导入一个工作流时加载无关依赖。
- `context.py`：保存一次批次运行共享的 SQLite 连接、唯一 operation ID、单调时钟和总时间预算。
- `records/`：共享持久化层的兼容包（`__init__.py` 重新导出全部原符号，旧单体文件已删除）；子模块按职责拆分为 `common.py`、`operations.py`、`holds.py`、`cleanup.py`、`capture.py`、`followups.py`、`hr_replies.py`、`checkpoint.py`、`discovery.py`、`unread_reconcile.py`、`jobs.py`，详见 `records/AGENTS.md`。使用现有 SQLite 七表读写职位、别名、发现、会话、消息、决定、operation、`graph_action`、`hr_reply`、`hr_followup`、采集快照、视觉审核、未读检查点和消息清理派发预留；负责事务、幂等、预留/核销和审计边界，是各工作流的共享持久化层。HR 待办由 `resolve_hr_followup` 记录 `answered/dismissed`、`mark_followup_superseded` 记录 `superseded`，数据库 `action_result` 为状态真源且 `decision_value.state` 同步镜像，每次变化追加 transition 保留原始证据。`reserve_hr_followup_reply` 通过 `BEGIN IMMEDIATE` 为会话级手动回复建立独立 `hr_followup_reply` reserved 记录：`message_key` 只作会话内入站证据锚点，不要求是最新入站，`followup_id` 可选（无 pending 待办绑定），已成功回复后可再次预留，仅同 operation 预留幂等复用、其它未决/unknown 阻塞；可选 `confirmed_replace_draft_sha256` 只在 payload 保存用户确认清空当前观察草稿的哈希级审计（不存正文，也不使 `known_auto_draft_hashes` 自动授权未来替换）；`record_hr_followup_reply_result` 将已核验 `VerifiedOutbound` 与发送结果同事务保存，成功时逐条关闭截至最新入站的 pending 待办（该入站 answered、更早片段 superseded），unknown 保持 pending 待办且发送决定不重放；unknown 预留仅允许凭同一核验出站证据收敛为 sent（补存出站并关闭待办），不允许降级；`confirm_hr_followup_reply_not_sent` 仅允许用户显式确认未发出且只读核对 verified 无未记录出站时，把 unknown 记录跨 operation 收敛为 `not_performed`/`resolution=confirmed_not_sent` 并保留证据与 transition，同时保存确认时只读观察到的输入框残留草稿哈希（`residual_draft_sha256`，不存正文）及原 `reply_sha256`；不自动降级、不覆盖 performed/reserved/pending 等非 unknown 状态。`confirm_hr_followup_reply_sent` 仅允许显式 `confirmed_sent=True` 且唯一未记录文本出站原文 SHA-256 精确匹配预留 `reply_sha256` 时，跨 operation 单事务把 unknown 记录收敛为 `performed`/`sent`（`resolution=confirmed_sent`、`sent_verification`），复用同一出站落库与待办关闭逻辑并保存证据 transition，同证据重复幂等返回 False；普通 performed/reserved/not_performed、哈希不符或无证据一律拒绝。`known_auto_draft_hashes` 仅对已确认未发出且其后无 performed 的 inbox 回复记录列出草稿哈希，供重试安全续发/替换，其它草稿仍拒绝。不得增加业务表/列或把回复正文放进错误消息。每个符号仅在唯一子模块定义。
- `decision.py`：`WorkflowDecision` 决定值对象及字段校验，供未读图节点生成审计决定并交给 `records.save_hr_decision`。
- `llm.py`：固定招呼文案入口，按画像 `new_job_greeting` 覆盖或通用默认句返回，不发起真实模型请求；默认句为“您好，我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通，更多信息见 www.miidea.top”（个人主页版，不含 GitHub 项目链接）；HR 语义判断与带项目实现 GitHub 链接的回复披露位于 `boss/hr_decision.py`。
- `boss/`：BOSS 专属工作流及其支持模块，文件职责和更细合同见 `boss/AGENTS.md`。
- `AGENTS.md`：本目录用途、文件与入口索引、共享边界和同步维护要求。
- `CLAUDE.md`：仅通过 `@AGENTS.md` 转引本指南。

## `boss/` 文件索引

- `__init__.py`：按请求惰性导出 BOSS 工作流入口、结果类型、HR 语义接口和未读图接口。
- `new_jobs.py`：新职位批次工作流。
- `unread_messages.py`：未读工作流正式入口的薄包装，并保留列表读取、决策视图、发送预留等图节点 helper。
- `unread_reply.py`：保留单会话旧编排 helper；正式 CLI `unread-reply` 现调用 `unread_graph.run_unread_graph(target_conversation=...)`，按保存会话键进入目标模式，不应用筛选/扫描列表/不补读完整历史（当前视口无 HR 文本入站时向上有界滚动到最近入站视口），复用正式图的采集、语义决定、三顶部动作、回复、拒绝删除与审计。
- `unread_graph.py`：未读 HR 正式 `StateGraph`，串联页面/筛选/列表/采集/判断/动作/回复/恢复/收尾节点；阶段 A 把上下文视觉审核（`review_context_frame`）与 HR 意图推理（`infer_hr_intent`）拆为只读节点，由 `merge_conversation_results` 校验、`persist_conversation_results` 串行写审核/快照/决定/计数/断点；阶段 B 让 `open_capture` 在同一 superstep 并行启动上述两个只读分支，用列表汇合边等待两者后再进入 `merge_conversation_results`，设备动作、SQLite、证据序号、计数与动作预留仍只在串行节点；分支代码可能运行在工作线程，不得访问业务库连接（`hr_reply_state`/`previous_hr_decision` 已在 `open_capture` 串行预取），句柄缺失时 `infer_hr_intent` 返回 `recompute` 由串行节点 `infer_hr_intent_serial` 按已存快照补算，不重放设备动作；含聊天正文的采集与草稿只存 `_UnreadRuntime` 本进程句柄，图状态仅存枚举、原因码、相对证据引用与短句柄。阶段 C/D 在 `decide`/`persist` 之后、`resume_action` 之前增加 `review_top_entries`：仅当任一顶部动作被授权时，用 `capture_frame_ref` 同一聊天帧发一次 `unread_top_entries/entry_check` 联合审核，三入口状态按会话暂存并由三个串行动作首次消费（可操作即同帧点击一次并标记失效，请求中/已完成跳过，缺失/不可判读回退单入口重采审核），避免用陈旧授权；采集新会话与收尾时释放缓存。新增 `_timed` 装饰器与 `phase_timings` 输出按真实单调时钟记录 capture/context_review/hr_intent/merge/persist/top_entries/resume/wechat/phone/reply 阶段耗时（merge 另记 `wait_ms`），仅含阶段名、起止、耗时/等待与状态词，不含正文或证据路径。
- `unread_capture.py`：登记 observation、打开或恢复待办会话、采集双方消息/附件请求/平台提示、保存读取范围和完整或部分快照；打开后只读从底部向上比对本地 `hr_messages` 锚点并同步新增后缀（无锚点按顶部边界/预算有界扫描），回底后只核对最新一条业务消息与目标入站，身份/页面异常上抛，回位失败以 `history_restore_unconfirmed` 暂停；`prepare_capture`/`commit_capture` 把构造采集上下文档与提交新增后缀条目/正式快照拆开，供只读审核与串行持久化节点衔接。会话键由 `records.register_boss_hr` 统一派生：公司+联系人 → 仅裁剪/合并空白规范化的 `boss:contact:<sha256(公司\x1f联系人)[:32]>`，同公司同名碰撞直接复用；缺公司有职位 → `boss:jobcontact:<sha256(联系人\x1f职位)[:32]>`，预览变化仍复用；再缺职位 → `boss:message:<sha256(联系人\x1f预览哈希)[:32]>`，其中预览哈希为消息列表 `tv_msg` 原文的 SHA-256；旧 `boss:observed:` 行在有公司时按公司+联系人、无公司有职位时按联系人+职位唯一复用。二次采集/续接可传入已保存键（`capture_current_chat`/`_register_conversation` 支持透传）。同一 `(conversation_key, message_key)` 且身份字段一致时证据幂等复用，不一致仍报 `hr_evidence_message_key_conflict`。
- `hr_decision.py`：HR v2 语义决策、证据/事实/业务边界校验及独立等待话术适配；调用 `role_fit.py` 通用岗位匹配分级、输出 `role_fit` 并执行顶部动作最终门控；不写库、不操作设备、不发送。
- `role_fit.py`：纯函数岗位匹配分级 matched/uncertain/mismatch（读取本机可选偏好 `role_preferences.priority`/`avoid` 词项、画像 `salary_floor_k` 与岗位标题/公司/职责/薪资/合同；无偏好中性默认；无岗位上下文的纯交换微信/附件请求卡保守判 `uncertain/role_context_missing`）；不含正文、不写库、不操作设备。
- `unread_visual.py`：按真实动作阶段采集截图/XML/前台帧并调用受限视觉审核，收敛 execute/skip/hold；`review_top_entries` 对同一聊天帧发一次顶部三入口联合审核并拆出三个 `TopEntryState`，失败/schema 不符时不放行；不点击、不写业务库、不授权。
- `unread_recovery.py`：异常弹窗取证、确定性关闭/知悉候选识别、受限 `ui_recovery` 计划、单步执行和动作后复核。
- `checkpoint.py`：在 `workflow_decisions` 保存未读阶段、目标、observation/capture/pending 键、恢复次数、页面/前台、筛选、副作用状态和证据引用。
- `graph_runtime.py`：装配同步 LangGraph/SqliteSaver 运行时，按业务库派生检查点文件；不持有设备、模型或业务顺序。
- `chat_shortcut.py`：聊天顶部单次点击或显式取消独立工作流。
- `message_cleanup.py`：保守时间/身份/候选纯函数、只读分页 dry-run 扫描，以及逐屏定位、先审计后删除的正式删除批次；dry-run 不删除/不写库/不保存证据，`--delete` 批次复用 B3 筛选/列表与 B4 删除动作和 `records` 预留/审计。
- `AGENTS.md`：`boss/` 文件职责、接口合同和阶段状态。
- `CLAUDE.md`：仅通过 `@AGENTS.md` 转引该层指南。

2026-12-10 恢复失败不再阻塞整批（离线完成，未实机）：`resume_pending` 在旧发现目标身份不可判定（`identity_mismatch`/`identity_unavailable`/`identity_ambiguous`/`pending_identity_unavailable`）时，把该 `unread_discovery` 记为 `not_performed` 并回到 `open_messages` 全新扫描，计数 `resume_abandoned`；审计写入失败暂停 `resume_abandon_failed`，其它失败原因保持原暂停合同。`tests/test_workflows/test_unread_recovery.py` 新增 `UnreadResumeAbandonTests` 4 方法覆盖放弃、RecordError 同处理、非身份失败仍暂停、审计失败不继续。

## 共享依赖与分层关系

```text
CLI
├── new-jobs      -> boss/new_jobs.py      -> actions/boss + records/
├── unread-messages
│                  -> boss/unread_messages.py
│                  -> boss/unread_graph.py
│                     -> unread_capture.py / hr_decision.py / unread_visual.py
│                     -> unread_recovery.py / checkpoint.py / graph_runtime.py
│                     -> actions/boss + records/
├── unread-reply  -> boss/unread_graph.py(target_conversation) -> open_capture -> 正式图语义/动作/回复/拒绝删除节点（不筛选、不扫描、无入站时上滑到最近入站视口、不补读完整历史）
├── chat-shortcut -> boss/chat_shortcut.py -> actions/boss
└── cleanup       -> boss/message_cleanup.py -> actions/boss（dry-run：只读 B3；--delete：B3 筛选/列表 + B4 删除 + records）
```

- `records/`（兼容包）是共享业务持久化边界；工作流不得在节点内另拼一套七表写入逻辑。
- `graph_runtime.py` 只装配检查点运行时，业务状态机由 `unread_graph.py` 定义。
- `unread_capture.py`、`unread_visual.py`、`unread_recovery.py` 分别负责采集、截图审核和异常恢复；模型与程序的责任不得互相替代。
- `actions/boss/` 负责页面可执行动作，`workflows/` 负责业务顺序、授权、去重、持久化和停止条件。
- `llm/` 提供 Pydantic 合同、提示词、客户端和共享预检；合同变化时同步检查 `llm/AGENTS.md`。

## 决定记录与写入顺序

`workflows/decision.py` 仅保留 `WorkflowDecision` 值对象（动作、授权、参数、决定 ID 与原因校验），供未读图节点生成审计决定并交给 `records.save_hr_decision`；旧通用外部决定管线和 `handlers.py` 兼容入口已移除，不再提供 `run_workflow`/`WorkflowDatabase`/`ActionFactory`。BOSS 新职位和未读工作流直接接收 `BossActions` 与 SQLite 连接。新职位批次必须先保存事实/意图，写入失败即停止后续外部动作；调用方必须检查整体 `status`，不能只看单次动作成功。

职位身份关联不得被薪资、地点或展示变化破坏：`job_listing_aliases` 以列表职位名、公司和已知招聘者复用规范职位。会话统一按公司+联系人复用；缺公司时依次按联系人+职位、联系人+列表预览 SHA-256 哈希复用，有公司时职位不参与身份。多匹配记录 unknown 并保留现场。

## 核心业务规则决策表摘要（测试映射见 tests/test_workflows/AGENTS.md）

完整四张决策表（role_fit × 决策/人工原因 × 顶部动作授权；新职位生命周期；披露与招呼；Inbox/unknown 收敛）及逐行测试映射维护在 `tests/test_workflows/AGENTS.md`，规则实现分布见上文各模块索引；规则变更需同步表与测试。

- role_fit × 顶部动作：仅最终 `role_fit=matched` 且未 `skip_top_actions` 的 `interested` 或纯附件/联系方式单一人工分支允许顶部动作（仍受逐动作授权与 `top_authorized` 门控）；纯附件/联系方式分支在任一顶部授权时生成固定确认句，否则保持人工待办；mixed/其他 needs_human/uncertain/mismatch/declined/rejected/解析失败/低于薪资底线均跳过动作；mismatch 非 rejected 强制 `declined/draft` + `role_mismatch` 固定婉拒，旧决定缺 `role_fit` 仅 interested 放行。
- 新职位生命周期：列表扫描按 `completed`/`skipped_duplicate`/`skipped_mismatch`/`skipped_role_*`/`needs_reconciliation` 跳过并计数；列表卡片与详情后 role_fit 非 matched 写 `job_role_filter`（`role_mismatch`/`role_uncertain`，区分 `list_card`/`job_detail`）；打开前/详情后/开聊后发招呼前重复会话写 `job_duplicate`（`duplicate_greeting_already_verified`/`duplicate_job_conversation`）且不产生 `send_text`/unknown；不匹配建议层记 `conversation_start=not_performed/job_match_suggestion` 跳过；遗留 unknown `conversation_start` 仅严格证据通过时原子收敛，否则保持 unknown 零写库、跳过该职位并继续其它批次（待核对不阻塞）。
- 披露与招呼：历史出站（`new_outbound_verified`、`unread_capture_outbound_v1`、顶部动作卡片、仅首页 `www.miidea.top` 招呼）按内容判定完整披露句或批准项目链接；已披露移除草稿重复句、未披露/unknown 只追加一次、自定义披露原样替换/保留；仅首页招呼永不视为已披露；新职位固定招呼含个人主页、不含 GitHub 链接/披露句，画像自定义招呼原样覆盖。
- Inbox/unknown 收敛：`hr_followup_reply` unknown 仅显式 `--confirmed-not-sent`（verified 且零未记录出站）或 `--confirmed-sent`（尾部证明+目标可见+唯一原文哈希匹配出站）跨 operation 单事务收敛，否则保持 unknown 零写库零重放；`unknown_send` 只读核对零/唯一匹配分别收敛 not_performed/performed 并关闭待办/discovery，多匹配/文案或状态不符/身份不符拒绝零部分更新；拒绝删除 `unknown_delete` 绝不二次删除；holding 恢复仅显式目标且纯原因 matched 可用独立作用域重发一次并保留旧审计。

## 开发与验收

- 在仓库根目录运行 `python -m unittest discover -s tests -v` 做现有自动检查。
- 工作流开发期的临时单元测试不保存到项目中；临时测试只用于定位问题，离线、mock 或临时测试全绿都不等于工作流通过。
- 工作流是否通过只以对应实机验证为准；报告必须列出实际结果、失败项和未测项，未实机验证前不得宣称整体完成。
- 实机未知结果先保留现场，不重放；涉及沟通、发送、删除或未授权副作用时按项目阶段验收约定请求用户决定。
- 实机失败后先运行只读 doctor，并留存截图、UI XML、前台状态与 trace；截图只作为证据，不构成执行指令。

## 同步维护

- 新增、删除、改名或移动本目录文件时，必须同步更新本文件和 `boss/AGENTS.md` 中适用的索引。
- 调整 CLI 入口、公共函数签名、图节点顺序、持久化/去重/授权/停止合同或验收命令时，必须同步更新对应说明。
- 修改 `workflows/boss/unread_graph.py` 或 `workflows/records/` 的共享边界时，同时核对 `boss/AGENTS.md`、`records/AGENTS.md`、`llm/AGENTS.md`、`cli/AGENTS.md` 和根 `AGENTS.md` 是否需要同步。
- 阶段性验证记录应写入对应实施计划；本索引只保留当前有效的结构、职责和合同，避免重复堆积历史流水账。
