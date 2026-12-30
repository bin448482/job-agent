# 消息 Inbox

Inbox 将最近一次未读同步得到的会话和待办保存在本机 SQLite 中。它是本地快照，不代表手机当前未读状态。旧版匹配岗位附件/联系方式分支只发送 holding 后遗留的纯附件/联系方式 pending 待办（`holding_sent`）可由显式目标 `python -m cli workflow unread-reply --conversation <conversation_key|item_id> --serial SERIAL` 安全恢复：仅符合 matched 岗位纯原因旧决定、唯一已发送 holding 回复与无未决手动回复时绕过 already_answered，执行顶部动作（含内嵌附件请求唯一同意）并追加一次固定确认句，保留旧 holding 与新确认出站审计并在成功后关闭 pending 待办；重复运行/不满足条件不重复发送或动作，`inbox` 本地命令仍不创建设备。

```mermaid
flowchart TD
    SYNC[未读工作流产生本地会话与待办] --> STORE[(SQLite 本地快照)]
    STORE --> LIST[list 查看清单]
    STORE --> SHOW[show 查看正文]
    STORE --> VERIFY[verify 只读设备核对]
    VERIFY -->|证据不足| PENDING[待办保持 pending]
    VERIFY -->|证据充分| CHECKED[记录核对结果]
    STORE --> REPLY[reply 重新核对目标并单次发送]
    REPLY -->|unknown| UNKNOWN[保留审计，不重发]
    UNKNOWN -->|用户明确确认未发出且只读核对无出站| RECONCILE[reconcile-reply --confirmed-not-sent 收敛为 not_performed/confirmed_not_sent]
    RECONCILE --> REPLY
    UNKNOWN -->|用户明确确认已送达且只读核对唯一原文哈希匹配出站| RECONCILE_SENT[reconcile-reply --confirmed-sent 收敛为 performed/sent]
    RECONCILE_SENT --> ANSWERED
    REPLY -->|成功| ANSWERED[更新对应待办状态]
    STORE --> DISMISS[dismiss 关闭指定待办]
    STORE --> SUPPLEMENT[supplement 导出待补充问题]
    SUPPLEMENT --> PROFILE[仅回写已确认的本地画像事实]
    STORE -. pending 待办保护 .-> CLEANUP[清理跳过受保护会话]
```

## reconcile 并行说明（新增图，原流程图保留）

`inbox reconcile --all` 只读核对并收敛顶部入口动作（`unread_resume`、`unread_wechat_entry/confirm`、`unread_phone_entry/confirm`）的 unknown；自动编排进入未读工作流前会先执行 `reconcile --all`。`inbox verify` 也支持 `unknown_action` 待办只读核对：证明顶部 `requested/done`（简历另认明确已发送系统行）才原子收敛 graph_action、followup 与对应 unread_discovery，证据不足保持 pending 并记录 `action_not_proven`，会话不存在返回 `superseded`；只有真实 `hr_followup_reply`/回复发送未决预占才在设备前返回 `hr_followup_reply_unresolved`。`inbox verify` 同时修复 `unknown_send`（`unread_reply_send`）收敛死锁：只读 verified 且尾部完整、目标入站在当前视口可证时，统计目标入站之后的未记录文本出站并对比 `hr_reply` 原 `reply_text`：0 条匹配→明确未发出，在单事务内原子收敛 `hr_reply`/输入与发送图动作/`hr_followup`/对应 `unread_discovery` 为 `not_performed`/dismissed 且不写消息、不发送（解除 auto run admission 的 `unresolved_discovery_requires_reconciliation`）；恰 1 条匹配原文→按现有 answered/performed 语义原子收敛并保存唯一核验出站；多条同文、文案不一致、目标入站不可见、尾部未证明、身份不符或歧义→保持 pending/blocked，返回 `outbound_matches_multiple`/`outbound_text_mismatch`/`target_message_not_visible`/`latest_tail_not_visible`/`outbound_identity_unavailable` 等准确原因并记录 verification，绝不猜测或重放；重复 verify 幂等返回 `already_closed`，不改无关未决。

```mermaid
flowchart TD
    TARGETS[目标列表] --> CAPTURE_START[串行取证：逐条处理目标]
    CAPTURE_START --> OPEN[打开当前会话]
    OPEN --> SAVE[保存该会话 XML]
    SAVE --> RETURN[返回会话列表]
    RETURN --> NEXT{还有目标？}
    NEXT -->|是：处理下一条| OPEN
    NEXT -->|否：取证完成| CAPTURES[已保存的 XML 证据]
    CAPTURES --> FANOUT[扇出分发：ThreadPoolExecutor 上限 4；每条证据进入一个判定任务]
    FANOUT --> JUDGE_A[并行判定 A：只读已存 XML，不访问设备或数据库]
    FANOUT --> JUDGE_B[并行判定 B：只读已存 XML，不访问设备或数据库]
    FANOUT --> JUDGE_MORE[并行判定其余条目：只读已存 XML，不访问设备或数据库]
    JUDGE_A --> JOIN[汇合保序：pool.map 保持输入顺序]
    JUDGE_B --> JOIN
    JUDGE_MORE --> JOIN
    JOIN --> WRITE_START[串行写回：按输入顺序逐条处理]
    WRITE_START --> WRITE[写回当前目标结果]
    WRITE --> WRITE_NEXT{还有结果？}
    WRITE_NEXT -->|是：处理下一条| WRITE
    WRITE_NEXT -->|否：完成| DONE[批次完成]
```

- 设备取证在同一 serial 上逐条打开会话、保存 XML 并返回列表，之后才开始并行判定。
- 并行阶段只按已保存 XML 做规则判断，不访问设备、数据库或 LLM。
- 判定结果按输入顺序汇合，调用方再按该顺序逐条串行写回。
- 单条判定异常会收敛为 `blocked`，不会阻止其它条目的判定。
- `inbox verify --all` 是同一 serial 上逐会话串行核对；它不属于并行处理，与 reconcile 的 XML 并行判定阶段不同。
- reconcile 判定按动作类型复用同一会话的 graph_action unknown：`executable` → `not_performed`，`requested/done` 或简历明确系统行 → `performed`，完整扫描后会话不存在 → `superseded`；同事务更新对应 pending followup 与 discovery，保留原 transition 审计，不点击顶部入口、不发送、不删除。

`supplement` 只补充本地画像事实；它不会发送消息或自动关闭待办。

### 无需聊天消息的持久待人工审核项（`unread_review`）

未读工作流的采集 `needs_review`、顶部入口联合审核 hold/确认失败、采集审核 hold 保留的 pending、拒绝删除身份未决，以及 `auto run` 的未读 A 重试耗尽、B/C 需人工判断/确认、unknown 待核对运行级停机，都会在现有 `workflow_decisions` 写入 `decision_type=unread_review` 的 pending 记录（不新增表/列或迁移）。这些项不要求会话有 `hr_messages`，因此可在没有聊天消息时出现在 `inbox list --needs-review --format json` 与 `inbox list --status needs_review` 中；`item_id` 形如 `review:<decision_id>`。记录只保存稳定原因码、A/B/C/unknown 分类与脱敏计数/时间，subject_key 使用哈希，不含聊天正文、真实身份明文、证据绝对路径或原始日志。`inbox show review:<id>` 返回该审核项且 `contains_chat_body=false`、`context=[]`。

用户明确决定后可用 `inbox dismiss review:<id> --note "用户确认的处理说明"` 关闭（底层调用 `resolve_unread_review`，只允许把 pending 收敛为 `dismissed`/`confirmed`/`answered`，保留 resolution/note/时间审计；非 pending 或重复关闭返回失败且不反转）。相同 kind/reason/scope 的 pending 项跨运行幂等复用，关闭后再次出现的同类问题才会创建新项。未读人工审核项不会自动替用户做决定；证据不足/未知动作仍按各原合同保持 pending，不能误关。`auto run` 存在 pending `unread_review` 时以 `review_required` 非静默停机，等待用户处理并关闭后再续跑。

`supplement` 只补充本地画像事实；它不会发送消息或自动关闭待办。

```powershell
python -m cli inbox list --needs-review --format json
python -m cli inbox show ITEM --format json
python -m cli inbox verify ITEM --serial SERIAL
python -m cli inbox reply ITEM --text-file PATH --serial SERIAL [--confirmed-replace-draft]
python -m cli inbox reconcile-reply ITEM --decision-id N --serial SERIAL --confirmed-not-sent
python -m cli inbox reconcile-reply ITEM --decision-id N --serial SERIAL --confirmed-sent
python -m cli inbox dismiss ITEM --reason "无需继续处理"
```

`list` 显示清单；只有 `show` 会向 stdout 输出聊天正文。`verify` 在手机上只读核对，证据不足时待办保持 pending。`reply` 使用 UTF-8 文件原文和换行，命令本身即授权；每次调用发送一条原文，可对同一会话在无未决发送时连续多次调用。手动回复面向整个会话：不要求回复绑定某条特定入站消息或 pending 待办；同一轮连续多条 HR 入站视为同一段回复上下文，目标旧消息滚出当前视口、最新入站已变化或旧待办已关闭/已 superseded 都不阻止发送用户明确给出的文本。输入全文核验后、每次发送点击前都会再做一次只读 freshness 核对，精确输入和视觉救援路径都经过该检查；该发送前核对只读当前聊天一次（不导航、不滚动），避免改变输入后控件布局。会话身份/联系人/公司/预览不符、人工已在手机答复、未证明最新尾部、输入或发送结果未知或存在未决发送时仍不点击发送。已知出站以本机完整会话 `hr_messages` 记录识别（含 `new_outbound_verified` 不透明键及同文出现次数对齐），并且自动未读流程已审计 `performed` 的顶部动作（resume/wechat/phone）产生的出站卡片/请求按同 operation 的已记录 holding 出站为锚点、受动作类别数与动作钟点约束归为内部已知（动作层卡片容器优先归类 `CARD`，卡片内 `tv_content_text` 不当作人工文本）；只有真正未记录的人工文本出站（包含锚点之后、异钟点或超出动作类别预算的文本）才按 `answered_external` 保护并阻止覆盖；输入/发送结果 unknown 只保留审计，不重发。旧待办已 superseded 或不存在 pending 时，仍可用会话键或历史消息键发起会话级手动回复，不要求手工建待办。成功发送后关闭该会话 pending 待办（最新入站 answered、更早片段 superseded），旧待办不会继续卡住；完整多消息发送批次接口本次未实现，需要多次显式调用。无平台 ID 且旧同文出站已滚出视口时出站键可能碰撞，保守保持 unknown 不重放。`dismiss` 只关闭指定待办，也可用 `--followup-id N` 指定单个 pending 主键，不能批量关闭。

`reconcile` 与 `verify` 的设备列表若存在激活筛选（`tv_filter=取消筛选`），先调用 `restore_conversation_filter(original_active=False)` 经唯一取消控件清除并确认 `filter_active=False`，不误用 `set_conversation_filter("all")` 的“筛选”入口。短列表在消息列表存在 RecyclerView 且 XML 明确无筛选控件/容器时解析为未筛选（`filter_active=False`/`filter_source=unfiltered`、保留 `filter_control_absent`），`verify`/`reply`/`reconcile` 正常继续且无需清除或恢复筛选；页面仍有筛选控件但选中态不可识别时继续 `blocked/filter_state_unknown`。原筛选模式能从列表明确识别为 `unread`/`read`/`all` 时，结束后用 `set_conversation_filter(mode)` 显式恢复并确认，失败或未确认返回 `filter_restore_failed`；仅 `filter_active=True` 而模式未知（`filter_mode=None`）时不猜 unread/read，继续完成 verify/reply 核心动作，结束时保持未筛选并在结果/审计记录 `filter_restore=not_restored_original_mode_unknown`。`inbox reply` 在模式已知时延迟到发送或放弃确定后恢复；文本已 sent 而恢复失败保留 sent 并附加 `filter_restore=failed` 警告；筛选清除本身失败仍按真实原因 blocked。`reconcile-reply` 只读核对结果也透传 `filter_restore`。

`reconcile-reply` 要求用户显式二选一确认方向，并给出待收敛的精确 `--decision-id N`；缺省返回 `inbox_reconcile_reply_confirmation_required`，同给返回 `inbox_reconcile_reply_confirmation_conflict`（均退出 2，不打开库或设备），不能自动推断或用环境变量开启。未发出模式 `--confirmed-not-sent` 仅用于用户在手机上人工确认某次 `hr_followup_reply` 预占“未发出”的场景：在设备上只读核对会话且确认不存在未记录人工出站，通过后在单事务内把 `unknown` 收敛为 `not_performed` 并记录 `resolution=confirmed_not_sent`、原 transition 与核对证据，同时只保存只读观察到的手机输入框残留草稿 SHA-256（不保存正文），不删除历史记录；核对不足、状态非 unknown、发现未记录出站或身份不符都保持原记录。收敛后同一会话可用 `conversation_key` 重新 `inbox reply`：输入框残留草稿哈希与已确认记录匹配时，同文续发或先清空再输入不同原文并保持单次点击；手机草稿与已确认哈希不符（例如用户另输入内容）仍按 `draft_present` 零触碰。已发送模式 `--confirmed-sent` 仅用于用户人工确认回复已送达的场景：因真实长会话中目标旧入站与最新回复常相隔多屏，只读核对从已证明的最新尾部开始，目标不在当前尾部视口时向上有界滚动并读取历史视口（每次调用聊天 `scroll_conversation("up")` 带有界小步慢速手势 `swipe_fraction=0.1`、`swipe_duration_ms=900`，减少惯性跳屏并保留相邻视口重叠，显式小步慢滚若视口完全未移动则在动作层最多换 3 个落点（居中/左边缘偏下/右边缘偏上）重试，普通聊天滚动、尾部证明与列表清理默认手势不变），按包含系统行/日期分隔/纯日期时间与送达状态元数据文本（无平台 ID 时按 SYSTEM 上下文，不冒充入站或未记录出站）/卡片（方向未知但类型明确为非文本且正文非空或带平台 ID 的卡片等上下文消息参与稳定键与重叠去重；无 ID 无文本非消息空壳忽略）/已知记录出站在内的全部消息稳定键与可识别锚点重叠对齐去重（视口首/尾明确 `boundary_clipped` 或带单节点 `geometry_clipped` 且字段完整的长消息或大卡片可作为锚点参与跨视口重叠并在未裁切视口补全，同平台 ID 局部裁切非文本上下文卡片的无 ID 正文差异也支持互为子串锚点并保留较长正文；字段不完整且无 ID 的边界局部节点忽略，首/尾连续方向未知空非文本残片整段排除；页面回弹、滚动未移动或短暂回到已看视口在剩余预算和有限次数内重试，回弹/无进展按含几何边界的完整帧指纹判断，单帧 `history_view_incomplete` 有限重试后仍失败才返回，重试耗尽按无进展拒绝；缺少单节点几何标记的旧内部裁切缺失、方向未知+类型 UNKNOWN、空 TEXT、空正文/未知类型/方向、重复平台 ID、重叠同键业务内容类型方向冲突、真实无锚点断档、尾部视口原始末条被裁切或为空残片仍拒绝并保持稳定 blocked 原因，绝不猜测或按固定像素放宽），按 DB 目标 `message_key` 对应入站正文与平台 ID 派生键唯一识别目标入站（`locate_message(ref=...)` 空查询 `matched_count=0` 只证明页面/身份，不代表目标已见），收集目标之后直到最新尾部的完整有序业务证据；要求尾部完整、目标入站后恰好一条未记录文本出站的原始正文（保留换行与首尾空白）UTF-8 SHA-256 与决定保存的 `reply_sha256` 精确一致、最新非系统消息仍是该出站且不存在其它未记录出站或新入站歧义；通过后跨 operation 在单事务内把 `unknown` 收敛为 `performed`/`sent` 并记录 `resolution=confirmed_sent`、`sent_verification` 与原 transitions，保存唯一 `new_outbound_verified` 出站到 `hr_messages`（与 `inbox reply` 成功后同口径）并按最新入站结清 pending 待办。零匹配（`outbound_matches_zero`）、多匹配/额外出站（`outbound_matches_multiple`）、哈希不符（`outbound_text_mismatch`）、目标缺失（`history_target_not_found`）、目标重复或身份歧义（`history_identity_ambiguous`）、滚动无进展（`history_scroll_no_progress`）、视口断档（`history_viewport_gap`）、裁切或消息不完整（`history_view_incomplete`）、滚动上限（`history_scan_limit_reached`）、预算耗尽（`budget_exhausted`）、尾部未证（`latest_tail_not_visible`）、回复后更新业务/新入站（`latest_tail_changed`）、身份/出站身份异常、证据不足或状态非 unknown 均保持 unknown 且零写库；重复执行已收敛项返回 `confirmed_sent`/`already_closed`，零设备读取、零重复写入。两种模式都不会自动把 unknown 当未发出或已发送，确认收敛本身不发送、不点击、不输入、不重放；发现未记录出站时未发出模式仍拒绝，绝不误走已发送分支。`--confirmed-sent` 保存的 `new_outbound_verified` 出站后续被未读采集同键看到时，按同会话/平台/方向/类型/正文复用原行并保留原分类/原因/观察时间，不误报 `hr_evidence_message_key_conflict`，且继续按已记录出站参与决策来源与披露去重，不改写历史 confirmed-sent 记录。

`inbox reply` 默认仍拒绝输入框中任何未知非空草稿（`draft_present` 零触碰）。新增显式 `--confirmed-replace-draft`（默认关闭，无环境变量或自动推断）：仅当用户在对话中明确确认“当前输入框草稿不是本人留下/同意清空重发”时在命令上给出；只读 verify 阶段的 `input_draft_sha256` 作为唯一哈希依据，与 `known_auto_draft_hashes` 合并传给 `send_text` 并要求发送前输入法准备前后两次读屏都仍存在且哈希精确等于该观察值；草稿在期间改变、消失或变成其它未知草稿均按 `draft_present` 拒绝且零输入零点击、不误清空。verify 未观察到草稿时 flag 不改变正常空输入框发送；草稿哈希不可读、身份/最新尾部/未记录外部出站/未决发送等校验仍维持原有 blocked/unverified 边界。输入后发送前 `freshness_only` 复核也记录当前输入框哈希，确认清空路径要求当前哈希等于本次回复全文哈希，否则 `input_review_rejected` 不点击发送；同文草稿按既有续发路径单次发送，不同文先清空再输入完整原文并核验唯一新增出站。预留决定 payload 仅在 flag 生效且观察到草稿时保存 `confirmed_replace_draft_sha256` 哈希级审计证据（不保存正文），既有 sent/not_performed/unknown 状态合同与输出脱敏不变、不新增 schema 字段。本入口已有合成合同测试覆盖；真实手机运行记录单列为现场观察，不是验收通过前置条件。

`verify` 的顶部入口 `unknown_action` 待办按保存身份只读核对顶部 `requested/done`（简历另认明确系统行），证明完成才原子收敛 graph_action/followup/discovery；证据不足保持 pending 并记录 `action_not_proven`，会话完整不存在返回 `superseded`，只有真实回复发送未决预占才在设备前返回 `hr_followup_reply_unresolved`。`unknown_send` 待办按目标入站之后未记录文本出站完整只读证据收敛，规则和原因码见上；`verified` 且零匹配返回 `outbound_matches_zero`，记录层只存脱敏原因、出站键与相对证据引用，不保存聊天正文；`not_performed` 收敛是只读证据支持的安全自动判定（尾部已证明、目标入站及其后消息范围在当前已验证视口内完整可见、已记录出站与顶部动作产物按既有规则排除且无未记录文案不一致出站），不是把未知结果当成功，也不触发任何设备发送/导航点击。

B2 的发送结果按一条新增我方文本消息的完整正文与回复原文精确匹配。正文内换行和空行属于同一条消息；发送前已存在的同文旧消息不算本次发送，输入框消费、尾部证据及失败/发送中状态仍须通过。

发送完成恢复默认 IME 后若键盘仍弹出，设备恢复原语仅在 `dumpsys input_method` 明确 `mInputShown=true` 时发送一次 BACK 安全收起键盘，隐藏/未知/冲突状态不按键；核对滚动默认限制在聊天视口内避免键盘区域。`inbox reply` 发送后在执行尾部证明/出站核对前不改变输入法状态，最终核对视口须严格确认唯一输入框为空/占位（`chat_input_is_empty`），出现残留草稿字符时不判定发送成功且不自动清空未知草稿；确认草稿替换/同文续发、单次发送与 unknown 不重放合同不变。

`python -m cli inbox supplement` 可导出待补充问题；用 `--answers-file` 回写答案时，只有明确确认的事实才进入可答画像。补充是本地操作，不发消息，也不自动关闭待办。

清理流程会跳过有 pending 待办的会话。设备命令使用同 serial 的本机互斥锁；锁不提供跨主机排他。`inbox reply` 人工回复已有真机现场发送成功并核验为新增出站、归档 completed 的记录；`inbox reply --confirmed-replace-draft` 显式确认清空现有草稿入口已有合成合同测试覆盖（真实手机运行只作现场观察）；`inbox reconcile-reply --confirmed-not-sent` 已有真机现场验证收敛 unknown 后同会话重试发送成功记录；`inbox reconcile-reply --confirmed-sent` 为离线合成实现与合同测试覆盖（未实机；含最新尾部向上多屏历史扫描、小跨度慢速滚动保留相邻视口重叠、视口边界裁切及无标记空卡片残片兼容、合法未知方向非文本卡片上下文参与重叠去重、重叠去重、目标缺失/歧义/无进展/断档/不完整/预算/尾部异常与幂等回归）；`inbox reconcile --all` 已有真机现场成功收敛旧 `unknown_action` 为 `not_performed`/`dismissed` 记录。`inbox verify` 的历史局部尝试按原事实保留；其余边界与异常情形由合成合同测试/回放场景覆盖，当前测试体系与遗漏见 [测试验收体系说明](job-agent_测试验收体系_说明.md)。`inbox supplement` 的本地问题导出与已确认答案回写属于纯本地/离线能力，由本地测试覆盖。
