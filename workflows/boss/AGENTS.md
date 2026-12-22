# workflows/boss 目录指南

2026-12-23 Inbox 已知出站识别修复（离线实施，未实机）：实机暴露 `inbox reply` 将未读工作流自动回复误判 `answered_external` 并 supersede 旧待办；根因是自动发送以不透明 `boss:unread:outbound:<sha256>` 入库，而 `inbox_verify` 只用视口派生的 `outbound_message_key_for_view` 键与旧 item context 的键比对，键不相等即被当作未记录人工出站。现 `inbox_verify` 新增 `KnownOutboundMessage` 与 `known_outbound_from_rows`，`inbox_reply`/`cli inbox verify` 均用 `recorded_outbound_messages` 读取完整会话出站；已记录键直接命中，剩余未按键命中的 `new_outbound_verified` 记录按同类型同文出现顺序对齐视口出站，仅真正未记录的人工文本出站触发 `answered_external`/superseded。`inbox_reply._verified_outbound` 复用同一视口出站状态，避免同文自动旧出站干扰新人工出站证据；人工已答保护、单次点击、unknown 不重放、无 pending 待办时按会话级回复发送与审计保留。仅合成/内存库验证。

2026-12-22 Inbox 会话级回复修复（离线实施，未实机）：`inbox_verify` 以会话身份、最新尾部与未记录人工出站核对，不因目标旧消息滚出视口或最新入站变化拒绝，连续 HR 入站视为同一上下文；`inbox_reply` 不要求 pending 待办绑定或最新入站相等，允许同一会话在无未决发送时连续多次手动回复，同文连续出站按已知出站键区分新证据；`records.reserve_hr_followup_reply` 支持非最新入站锚点与可选 `followup_id`，已成功回复可再次预留，未决/unknown 仍阻塞；成功回复统一关闭会话 pending 待办。身份/联系人/公司/预览校验、人工已答阻止、单次点击、审计脱敏与 unknown 不重放保留；完整多消息发送批次接口未实现，需多次显式调用。仅合成验证。

2026-12-17 失败自动输入草稿安全替换（离线实施，未实机复验）：`records.known_auto_draft_hashes` 只读列出本会话可替换的旧自动输入草稿哈希：关联职位 `send_text` 明确 `failed/action_taken=0`（兼容旧记录按 `hr_conversations.job_id`，新决定携带 `conversation_key`），或未读 `unread_reply_input` performed/unknown 且该入站最新 `hr_reply` 非 performed 的 `hr_decision.reply_text` 哈希；`unknown`/已成功回复不列入。`new_jobs` 发送前透传该集合且 send_text 决定保存 `conversation_key`；未读回复节点、兼容 `unread_messages` 回复路径和 Inbox 回复也透传 `send_text(..., replace_verified_draft_sha256=...)`。动作层只对哈希精确匹配的旧自动草稿清空重输/同文续发，其它已有草稿仍 `draft_present` 零触碰；业务库不返回正文，状态/检查点、全文核验、单次发送、unknown 不重放合同不变。仅合成验证，未实机复验。

2026-12-17 会话间列表/聊天读取复用（离线实施，未实机复验）：`return_list` 继续扫描时读取一次带截图列表并由紧邻 `scan_list` 直接复用，不再返回后连续读两次；`scan_list` 将选中候选的本屏列表经本进程句柄交给 `open_capture`，再透传 `open_conversation(..., listing=)`，动作层保留前台包/Activity 新鲜度核对与失效回退完整读取，跳过动作内部整页列表读取；`begin_capture_unread` 直接复用 `open_conversation` 返回的已核验聊天视口，跳过立即二次 `read_conversation`（非有效视口/旧替身仍回退原读取）。句柄缺失、类型不符、重启、目标模式与未知/失败恢复均安全回退原路径，列表/XML/正文仍不入图状态或检查点；`conversation_limit`、`restore_filter`、`apply_filter`、筛选/身份/授权/unknown 不重放合同不变。仅离线合成与回放验证，未实机复验。

2026-12-13 顶部动作全部完成时直接回复：同一会话 `unread_resume`、`unread_wechat_entry`、`unread_wechat_confirm`、`unread_phone_entry`、`unread_phone_confirm` 五种记录的最新状态均为 `performed` 时，串行 `review_top_entries` 只读业务库记录即返回 `top_actions_settled=true` 并路由到 `reply`，零帧读取、零模型调用、不写 top_entries 缓存；并行的 `review_top_entries_parallel` 只消费串行预取的同一标记。`not_performed`/`unknown`/`reserved`/缺失记录、未授权以及 terminal/recover 仍走原联合审核与三动作路径；去重、授权、unknown、拒绝删除、薪资底线和回复合同不变。纯优化未实机。

2026-12-12 清理审计脱敏：`message_cleanup` 预留的 `subject_key` 由明文 `fields|hr|姓名|公司|职位` 改为 `fields:<sha256[:32]>`，`scan` 不再保存明文身份列表，只保留 `scan_subject_digest` 与 `identity_kind`；同次运行去重语义不变（哈希确定）。历史 112 条已迁移（备份 `backup-job_agent-pre-cleanup-key-hash-20261212-091019`），明文键剩余 0、integrity ok。

## 目录职责

实现 BOSS 新职位批次、持久化未读 HR 图、单会话目标模式、HR 语义适配、独立顶部入口、消息清理及 Inbox 核对/回复；不承载通用 YAML 引擎，不自行拼 ADB，不新增批次表。使用 actions.boss、workflows.records 及现有 schema，不用旧文档的表数判断库结构。

## 文件索引

- `__init__.py`：按需导出入口、operation ID、结果类型和 HR 适配，避免新职位导入未读语义依赖。
- `new_jobs.py`：通知导航、职位发现/保存、固定招呼、沟通/发送、额度/冷却及收尾。
- `hr_decision.py`：Pydantic v2/外置提示词的意图、事实/证据/披露/薪资校验与等待话术；不操作设备、不写业务库、不发送。
- `unread_messages.py`：run_unread_message_batch 校验后委托正式图，保留列表读取/决策视图/发送预留 helper；所有路径需要 Profile/语义适配，不设跳过模型的仅采集分支。
- `unread_graph.py`：正式图公共兼容导出（run_unread_graph/build_unread_graph/状态/常量）及既有测试 monkeypatch 转发；实现已拆入 unread/，CLI 单会话目标也用该入口。`run_unread_graph(max_seconds=None)` 表示无总时效（`auto run` 未读使用）；递归上限固定 50,000，局部设备调用与恢复/滚动边界不变。
- `unread/`：持久化图实现，graph.py 装配/执行、state.py 状态、runtime.py 进程缓存、helpers.py 共用计算、routes.py 路由、nodes.py 聚合节点、nodes_base.py 共享操作、nodes_entry.py 入口/筛选、nodes_capture.py 采集/断点、nodes_actions.py 顶部/删除、nodes_reply.py 回复、nodes_exit.py 收尾、__init__.py 包入口；不把聊天正文放图状态。
- `unread_capture.py`：发现/打开、prepare/commit、独立快照、消息键、读取范围、有限历史补读/回底及恢复同一 capture_key。`outbound_message_key_for_view` 按采集落库同一算法（稳定签名加出现次数）为视口出站派生键，供 Inbox 核验/回复证据对齐。
- `unread_reply.py`：保留的旧独立回复兼容实现/测试；正式 CLI 已用 unread_graph 目标模式，兼容入口的强制输入审核仍保留。
- `unread_recovery.py`：取证、确定性弹窗关闭、受限 ui_recovery 及有界无副作用设备恢复；事件仅阶段/稳定码/枚举/相对证据。
- `unread_visual.py`：配对帧/前台事实、受限视觉请求、execute/skip/hold、VisualEvidenceStore 和相对引用；无点击/业务写库/发送授权，review_top_entries 返回 TopEntryReview/三项状态，失败 entries 为空不放行。
- `checkpoint.py`：workflow_decisions 中 unread_checkpoint 的阶段/目标/稳定键/恢复/预留/inflight/页面/筛选/副作用/证据引用；只读最新开放断点，暂停保留、正常关闭、无需旧库迁移。
- `graph_runtime.py`：同步 LangGraph/SqliteSaver 会话配置、按业务库派生 <业务库>.lg-checkpoints.sqlite3、终态线程回收；不持有设备/模型/业务顺序。
- `chat_shortcut.py`：当前聊天顶部入口单次点击/显式取消预览，证据写忽略目录，summary 类型 chat_shortcut、计数 clicks，unknown 不重放；独立于日常未读批次。
- `message_cleanup.py`：时间/严格 N×24h cutoff/身份/候选纯函数、只读 run_message_cleanup(dry_run=True) 与 run_message_cleanup_delete；资格、分页、先审计后删除与停止合同见下。
- `inbox_verify.py`：不可变 InboxVerifyInput/Result 与 run_inbox_verify，复用 T0 快照及 B3 导航/定位/打开/读取/恢复；不查询业务库、不写待办/消息、不发送。手动回复是会话级授权：只核对会话身份、最新尾部与未记录人工出站，不要求目标旧消息仍在视口或仍是最新入站；连续 HR 入站视为同一上下文，最新入站键只作为上下文返回。真机 XML 无 at_bottom 类尾部标记时须以有界下滚（最多 6 次）业务签名不变证明位于最新尾部（`_prove_latest_tail`），无证明保持 `unverified/latest_tail_not_visible`，不冒称 verified。入口在其他会话的聊天页时先探身份，不符回列表重新定位目标，不直接 blocked；无平台 ID 的未记录出站以采集同一算法的稳定签名加出现次数派生键判 answered_external；`followup_id=0` 表示无 pending 待办绑定的会话级回复。
- `inbox_reconcile.py`：`inbox reconcile` 的只读顶部入口核对与记录收敛；仅处理 `reconcile` + `unread_resume` unknown。`capture_inbox_reconcile` 在单手机串行取证并保存 XML，`judge_inbox_reconcile_capture` 纯规则判定（不调用 LLM），`run_inbox_reconcile_batch` 将多条 XML 用 `ThreadPoolExecutor` 有界并行判定并保持输入顺序，CLI 再按顺序串行 `apply_inbox_reconcile` 单事务更新 graph_action、followup、discovery；不发送、不删除。`auto run` 进入未读前会调用一次有界 `inbox reconcile --all` 收敛可核对旧 unknown。
- `inbox_reply.py`：InboxReplyInput/Result/run_inbox_reply，重做 verify、T2 预留、一次 send_text、VerifiedOutbound 与同事务消息/待办收尾；不嵌套设备锁。发送后出站核验与 verify 共用 `_prove_latest_tail` 下滚签名证明，出站键以 `outbound_message_key_for_view` 按采集同一算法派生（无平台 ID 用稳定签名加出现次数）；草稿哈希查询在预留之前完成，unknown 预留仅允许凭该核验出站证据收敛为 sent。
- HR 决策材料由 `records.load_hr_decision_material` 在串行节点预取：合并当前采集、`hr_messages` 与最多 5 份快照回填，标注 `hr`/`visible_outbound`/`verified_outbound`/`system`/`unknown` 来源；匹配存量的当前消息以当前解析键绑定来源（含仅平台 ID 或无 ID 的出站），补入消息同时间戳时按原存量/快照插入顺序排列。补入行按消息键去重：同一键已出现在当前视口时不再追加，避免平台解析类型变化（如 card 与 text）导致决策视口键冲突并返回 `input_invalid`。最多 30 条/6000 字符，保留头尾和处理目标，截断标记 `material_truncated`。职位上下文单独传递，描述最多 2000 字符；材料正文仅存 runtime scratch 与当前请求，并行线程不访问数据库。
- `AGENTS.md`：目录职责、索引、现行合同与同步维护。
- `CLAUDE.md`：仅通过 @AGENTS.md 转引本指南。

## 根 operation、幂等与数据保全

- run_unread_graph 使用同步 StateGraph+SqliteSaver，未结根 operation_id 作 thread_id，不同业务库隔离。workflow_id=unread_hr；ensure_root_operation 用 BEGIN IMMEDIATE 原子复用/创建。重启统一从入口前台识页，再依业务库 pending/未决动作恢复，不以新 UI 计划或空/滞后 snapshot 冒充原目标。
- latest_root_graph_action 优先按根 operation 绑定原预留/实际步骤；业务键为 workflow+subject_type/subject_key+action_type，同会话简历/微信/电话独立、同动作跨批跳过，文本按入站键独立。reserve_graph_action 在同一 BEGIN IMMEDIATE 写事务内取得本机 OS 执行锁再提交；锁无 TTL，死亡由 OS 释放，活跃持有者期间仅 reservation_active 暂停，不得抢写 not_performed/unknown。未读节点跟踪本节点取得的 GraphActionHold，在动作终态审计后或节点任意退出路径的 finally 中关闭句柄，进程崩溃仍由 OS 释放锁。
- 有 unresolved_root_graph_action 不开始新步骤，有 has_unresolved_graph_action 不结束根 operation；暂停不结束，完成/部分/失败且无未决动作才收尾。必做业务 not_performed/unknown 不得报完成；graph_action_counts 只计本根 operation。非暂停收尾先把本 operation 残留的 pending `unread_discovery` 记为 `superseded`（unknown 保留待人工核对），避免关闭后仍被全局未收敛观察计入 `unread_items_pending`。
- record_graph_action_result 幂等；unknown 每次运行单次只读观察预算内可凭新证据升级 performed/not_performed，不设永久累计上限挡新证据，执行永不重放。每个真实点击前写 inflight；重启见 inflight/unknown 只读核对，证据不足暂停，不输入/不发送/不删除。
- 恢复时要求两次计划/识页一致；计划缺失、同键异步骤、登录/空身份、异会话/异包、原预留异键/异步骤均零执行暂停。原动作要求重读前台/页面/身份；明确复用已存证据的优化仍守 BOSS 包、Activity 与绑定目标，不能用新授权核销旧预留。
- 图状态/检查点仅稳定键、枚举、计数、稳定原因、相对证据和随机短句柄；不含聊天正文/模型原文/草稿/等待话术/PNG/XML/设备对象/凭据/证据绝对路径。正文只存进程 runtime scratch，锁保护；证据 operation+递增序号，重启从最大序号续接、不覆盖，序号只由串行节点分配。
- 发送恢复只用该预留行绑定的发送前 frame_ref，不能取任意 latest_reference。重读核对会话身份、目标入站仍可见、同文出站比原快照恰多一，并以前后帧审核；足够证据时 graph_action/hr_reply 同一观察一致收敛，outbound 只入库一次；错会话/不足/仍未知保持暂停不重放。发送结果记录失败保留 pending 预留。
- 已关闭 operation 的检查点线程才可回收（final_status 非空），暂停/开放线程保留；本轮 operation 终态后自动回收本线程，回收失败不影响业务结果。独立脚本默认预演、apply 先备份、vacuum 可选，不以清检查点替代业务结案。

## 未读入口、采集与筛选

- CLI 共享预检成功后才打开库/创建设备，所有运行加载模型及 Profile。CLI 默认开启回复/简历/微信/电话/拒绝删除，各 --no-* 只关对应副作用、保留扫描/决策/持久化/审计；图 API 仍显式布尔参数（默认 False），不把调用方缺省当授权。decision_pending 不发送，先 HR 决定与待办落库，再按授权执行；待办不阻断扫描。
- 正常批量先读 filter_active：未筛选用 set_conversation_filter(unread) 并确认 filter_active=True/filter_mode=unread；已有筛选保持且范围 partial，状态未知暂停。无筛选入口而已识别列表时可逐屏查找明确未读 HR；按钮存在但选项无法核实则留证暂停。保留 filter_source；收尾先回消息列表并读当前视口，原先未筛选时取消一次且确认 False，失败不报完整完成。checkpoint 分原始/当前/是否已应用，重启不丢原基准；写失败不能返回 completed/partial。
- max_conversations 为正整数、缺省不限，恢复/新采集都计入；到上限不再读下一候选，仍回列表/恢复筛选。unknown 导航/未读/身份/采集不能提升可处理范围。max_seconds 总预算，recursion_limit 缺省随其派生，不能先于时间预算无故截断。
- 每次先存 unread_discovery observation，再打开；begin_* / prepare_capture 只落部分快照及本进程 capture/entries，不先写 hr_messages/complete。审核/汇合有效后串行 save_visual_review（skipped 不要求记录）→commit_hr_capture→HR 决定/待办→计数/断点；审核不通过只保留 discovery/pending/审核/部分范围/诊断，不写正式消息/complete、不发送，图只读意图分支结果不提交。恢复同 observation 沿用 capture_key；快照不等于消息键/发送授权。
- 双方快照按可见顺序，不在首个我方出站停止；设备失败/预算耗尽落已读范围。目标用最新 HR 入站键，以保存 conversation_key 为消息命名空间；公司+联系人或缺公司时依次联系人+职位、联系人+预览哈希，有公司时职位不参与，无公司新身份不生成 observed 随机键，历史 observed 不迁移/不回填，旧无公司无预览快照不得按姓名恢复跨屏定位。
- `prepare_capture` 的 entries 仅在进程缓存中按最新视口顺序携带 message_key/content/direction/message_type；审核后同事务保存入站证据和采集可见出站（含手机人工回复），不保存 system/unknown 方向或空正文。入站分类/原因仍为 `unread_hr_evidence_v1` / `unread_inbound_message_evidence`；出站为 `unread_capture_outbound_v1` / `unread_visible_outbound_message`，保留实际类型，未经本轮发送核验。出站键优先平台 ID，否则用可见字段及视口内同字段出现次数；同键校验全部业务字段，一致时重放幂等，不一致时报冲突。跨键去重只将同会话、类型、正文的视口出站与 `new_outbound_verified` 已核验出站按出现次数对齐，避免已核验发送重复入账；早先采集出站不参与该计数，视口外同文历史不会抑制当前新键消息。新行共用本次时间且按视口顺序插入；重放不改首次时间/行序，evidence_saved_count 只计入站。入站身份、inbound_keys、target_message_key、待办与发送核验合同不变，快照结构不变。仅合成验证，未实机。
- resume_pending 的旧目标无法唯一定位（identity_mismatch/unavailable/ambiguous、pending_identity_unavailable）时发现记 not_performed、计 resume_abandoned、回新扫描；审计失败 resume_abandon_failed 暂停，其它 read_failed 等保留原暂停，不重放。capture needs_review 或采集审核阻断时，若 records.conversation_last_message_answered（末条出站或入站已有 performed 回复）成立，则 superseded、计 resume_stale_abandoned、abandon_reason=resume_stale_answered、回新扫描；未答/查询失败/无键不放弃，不删除记录。
- 续接前仅唯一列表行预览 SHA-256 等于库末条内容且已答时直接放弃并复用列表；预览变化/读取失败/重行/身份不全完整打开采集，未决发送优先只读核对。scan_list 用同已答谓词跳过打开并计 already_answered_skipped；已答持久化分支先 reconcile_pending_followups_after_outbound（最新入站 answered、更早 superseded，reason=already_answered_reconciled，无回复决定号）再结案，不能留下永远 pending。
- 目标模式 target_conversation 由已存键/item 恢复引用，load_target→open_capture，不 apply_filter/scan_list、不补读完整历史，已读可打开。当前视口没有 HR 文本入站时向上有界滚动（沿用补读的预算/次数/停留判定）到最近入站视口并以该视口重算目标键，预算/次数耗尽或明确顶部仍无入站报 `latest_inbound_unavailable` 暂停不发送；已有入站时不滚动。当前 CHAT 先 read_conversation(expected_ref)，正确目标直接采集，零列表重开；仅 effect=false 的身份/unsupported_page/invalid_page 返回 messages 一次后正常打开，其它错误原样抛出。非列表/非弹窗先 open_messages；DIALOG 走既有恢复，最终 unsupported/invalid 按页面暂停不进入设备恢复。批量 allow_read=False 仍列表打开后读。
- 成功采集及续跑重新识页前清除旧 recover_stage/recover_device_failure 等五个失效恢复字段；新恢复请求统一 request(stage, reason)。结果 recover_stage/recovery_reason 为待处理稳定触发信息、无请求 null，recovery_attempts 为当前目标累计次数、无尝试0；审核 hold 仍暂停，真实错误受限恢复。

## 有限历史与并行/证据复用

- collect_conversation_history 只为批量补读上下文；最新非 system 业务消息≤8 条不滚动、空历史并标 history_skipped_short_viewport。剩余预算<90秒跳过（history_budget_skipped）；向上最多6次/20秒先到即止、超限 history_partial=True，并仍回底。每次业务签名与前屏相同即停，明确起点也停，向上失败保留已收集后回底。目标模式不调用本函数；无入站视口时 `find_latest_inbound_view` 按同一预算/次数常量有界上滑到第一个含 HR 文本入站的视口即停（不回底），失败报 `latest_inbound_unavailable` 暂停。
- 历史按稳定消息键（显式 ID 优先、否则方向/类型/正文/时间）去重旧到新且排除 system；scope=current_viewport_plus_history，记录 count/reached_top/partial/budget_skipped。回底必须最后非 system 键不变且目标入站仍是原键；任一不符、回位读取/滚动失败 history_restore_unconfirmed 暂停不决策不发送。history_messages 进入语义/披露/context_digest，messages/entries/inbound_keys/target 及 hr_messages 写入仍只限最新视口，身份仍由 expected_ref 核对。
- open_capture 同一 superstep 扇出 context_review/hr_intent/top_entries 三个只读分支，列表汇合边等待全部后校验，再串行持久化。分支只写私有结果，不改顶层 stage/status/pause_reason/counts/target，不写库/计数/设备/证据序号；异常收敛私有 error/invalid/pause。数据库 check_same_thread=True，hr_reply_state/previous_hr_decision 由 open_capture 串行预取；工作线程不得读库。句柄缺失重启时 status=recompute，主线程按 capture_key 补算再汇合，不重放设备。失败视觉结论与证据由串行审计节点保存再暂停。
- 顶部并行仅 load_frame 加本地 XML/页面/前台/尺寸/头身份；失败构造也不读真实设备。不授权或采集非 performed 零动作跳过；证据不足 top_entry_parallel_deferred=True 给串行重采，不因并行缺证据直接暂停。结构三入口明确零模型缓存，unknown 才一次模型；缓存绑定 capture_key/evidence_ref/route，串行成功命中不重复审核。
- VISUAL_REVIEW_MODE=fallback 默认，always 保留审核；fallback 对已确认筛选、已核对 CHAT、performed 采集跳过模型，发送 performed 精确证据可跳 send_check；XML 全文明确跳 input_check，歧义才 before_send 救援。跳过不写 visual_review，计 visual_review_skipped/fallback。always 筛选审核后台只读、主线程预读列表，审核拒绝丢弃该列表并暂停。phase_timings 用单调时钟，只阶段/耗时/等待wait_ms/状态，保留 capture/context_review/hr_intent/merge/persist/top_entries/各动作/reply/filter_review/scan_wait；不恢复运行观察器/事件跟随。
- 开始列表 include_screenshot=False 只读筛选和身份，不消费未读角标；筛选后 scan_list 仍配对截图。前台快照/列表仅 runtime 句柄，紧邻新 scan 消费一次，resume/重启/失效回退；筛选改变用新列表。return_list 优先以 return_to_snapshot 取得最终 MESSAGES 页面与 XML；发送成功时 reply 节点把 send_text 最终 CHAT 页面与 XML 暂存 runtime（仅本进程，不入状态/检查点），return_list 仅在会话键一致时作为 return_to(..., before=) 复用，缺失或失效回退完整读取；返回后的列表读取把 (page, XML) 作为 read_conversation_list(before=) 复用 XML，仍重新截图配对，任一前台/页面/证据不符回退完整读取。继续扫描时读一次带截图列表并由 `messages_listing_handle` 交紧邻 scan_list 直接复用（不再返回后连读两次），同时留 `filter_listing_handle` 供 apply_filter/restore 复用；达到会话上限或筛选被清除时只读结构，供 restore_filter/apply_filter 的 before 复用；列表/XML 不入状态或检查点。scan_list 选中候选时把本屏列表经 `candidate_listing_handle` 交给 open_capture；open_capture 一次消费后透传 `begin_capture_unread(..., listing=)`，动作层先做前台包/Activity 新鲜度核对，通过则复用行位置、跳过整页列表读取，缺失/类型不符/重启/目标模式/失效仍回退完整读取。打开返回的已核验聊天视口直接复用于采集，不再立即二次 `read_conversation`（非有效视口/旧替身回退原读取）。fallback 明确 MESSAGES 且未筛选可跳恢复截图/模型，always 或不确定仍审核。拒绝未调用删除的跳过列表用独立 restore_filter_listing_handle，performed/not_performed 不缓存删除前列表，缺失/失效/类型不符回退，任何返回清句柄。
- 打开会话审核与采集上下文复用同一帧：`_review_open` 采集一次帧并按会话键暂存，`open_capture` 与 `resume_pending` 的 `_confirm_capture` 优先消费同一帧，不再连续采集两帧；审核不通过或 fallback 跳过时清理/不重复审核，证据引用保持稳定且同一帧只保存一次。顶部结构判定复用 `read_conversation` 已读到的瞬态 XML（原始 XML 不进 trace/状态/检查点/业务库），不再追加 dump_ui；结构明确 executable 时用同一页 XML 配对一次新鲜截图并暂存 runtime，`tap_chat_shortcut` 核对前台/Activity/聊天页/尺寸/标签后复用，任一不满足回退完整读取；requested/done 不截图，unknown 回退视觉。点击返回 DIALOG 后把 tap.after 作为 confirm_chat_shortcut 的 before，确认动作重新核对前台/弹窗分类/唯一语义与动作绑定，语义或证据不符回退完整读取，仍只确认一次。
- 顶部点击后/确认后优先 frame_from_evidence 复用动作返回配对证据，不完整才重采；最终联合确认复用最后动作帧。联合确认模型回退与返回列表并行暂不实施，不能移动原暂停/检查点边界。截图/XML 原文始终不进状态/检查点。

## 顶部动作、回复及拒绝删除

- 同一会话五种顶部动作记录（简历一次，微信/电话各入口与确认）最新状态均为 `performed` 时，串行联合审核节点只读记录即返回 settled 并跳过全部顶部节点直接回复，零帧零模型且不写审核缓存；`not_performed`、`unknown`、`reserved`、缺失记录、未授权或非当前采集时仍走原联合审核与动作去重路径。
- 明确拒绝跳过顶部三动作；非拒绝且非 skip_top_actions 按简历→微信→电话→回复。结构 XML 精确 executable/requested/done，明确可执行零点击前视觉，requested/done 只记完成不点，unknown 才视觉。顶部缓存消费前须当前 BOSS CHAT/目标身份/XML 顶部/截图尺寸一致；失败不消费陈旧授权，整体联合审核 hold 三项不可绕过且不降级、不点击，记录待核对并返回列表继续；页面/设备不可用或返回失败仍暂停。只有单项缺失/无法判读可独立复核。首次动作 mark_top_touched 使缓存失效，换会话/收尾释放。
- 顶部入口与确认分步预留，inflight 在点击前写。真实附件简历/微信/电话确认框，同次会话和帧审核通过才唯一确认一次；内嵌卡不是真实弹窗；海外 HR 的「确定与对方交换简历吗？」跨境隐私同意框按简历确认框处理（用户 2026-12-15 确认允许自动点确认）。简历系统行已同意已发送/已发送/已查看/「您的附件简历…已发送给Boss」可 already_done，“请求已发送”不算；简历点击后 XML 仍为「发简历」时，用一次只读 `unread_resume/after_click` 视觉审核确认入口对勾/请求中，确认才记 performed（用户 2026-12-15 确认），失败保留 unknown；查看微信/电话为 done，不将通用 mStatusView 当三项对勾。交换点击后按 requested/done/勾记录 performed 一次，无弹窗仍 executable 时复读一次、仍 executable 才补点一次，总≤2；仍无效 unknown 暂停，不先记 performed 再记 unknown。返回/缺帧/状态未知创建 Inbox unknown 待办。
- 三动作后联合确认先结构：微信/电话 requested/done，简历标签仍发简历须本次 performed/already_done；结构不明才同一帧模型联合确认，最多重试一次，两次主模型。最终确认不可用或失败时保留 pending discovery 并返回消息列表继续扫描，不重放；页面/设备不可用或返回列表失败仍暂停，无备用模型。
- 采集本身完成且页面/身份可读时，采集审核 hold/不确认先落审核审计，保留 pending discovery 与部分快照，不写正式消息/complete、不发送，随后返回列表继续；证据帧、身份或页面不可用仍暂停。采集结果本身不可判断（如无 HR 文本入站 `no_inbound_evidence`）时，保留该会话观察与部分快照，把 `unread_discovery` 记 `needs_review`（不 supersede、不写正式消息/complete），随后返回列表继续扫描后续未读，不整批收尾（2026-12-15 用户确认）。
- 回复直接用本次采集及既有草稿，不 _same_context/_fresh_target 重读重判；已接受忽略约70秒动作期间新消息风险。仍核对保存引用/目标消息键/会话键，send_text(verify_identity=True) 核验聊天身份/输入全文/唯一出站；reserve_hr_reply 按入站键阻重复，同文异入站可独立。正常输入明确零输入帧/模型，on_input_verified 在点击前写 input 终态/send inflight，绑定采集帧；before_send 仅 XML 歧义救援，拒绝零点。always 发送后审核 before 用已存采集帧；兼容 unread_reply 保留原强制审核且不重复同次歧义。
- 仅 intent=needs_human、response_mode=none/human_review、非空人工原因全部为附件/联系方式，且任一顶部授权、非 skip_top_actions 时，保存新 interested/draft 决定并用其 id 预留固定句“简历已经发您了，方便的话我们可以进一步沟通。”；不要求动作 performed。清空人工原因/缺失/已用事实，grounding 仅此固定话术豁免，仍追加披露/限长/禁数字；明确拒绝及薪资/面试/档期/可疑/缺上下文等混合原因不覆盖。已接受先声称后补做及失败时措辞与事实不符风险。
- 回复发送路径只有 B2 唯一 performed 新增 outbound 才写 `new_outbound_verified` 正式消息；采集可见出站另用 `unread_capture_outbound_v1`，不构成本轮发送成功证据。输入和发送分开预留/核验，unknown/inflight 不重试。unknown_send/unknown_action/unknown_delete 幂等建 Inbox 待办，保存动作类型/相对证据；证据不足 verify 保持 pending，关闭前同会话同动作不重放，已有 unknown 删除待办跳过拒绝删除。
- rejected_delete 默认 CLI 开启，关闭仅一条 not_authorized 审计回原路径。开启先回列表读视口，身份缺失/歧义/非列表/筛选不明记 skipped_identity_unresolved 并继续；唯一命中后每次 B4 前先写 `unknown/delete_inflight` 预留，预留失败不派发；动作终态在该预留行核销为 performed/not_performed/unknown，避免旧 inflight 被误读为最终结果。终态审计失败保留 inflight，后续运行暂停待核对且不重放。performed 计 rejected_deleted 后继续；not_performed 且确定无副作用留配对证据，经 UnreadRecovery 一次有界恢复后至多重调一次 B4，第二次前另写预留，模型只许关闭/知悉、不得选删除。unknown 或可能生效留证并写 unknown_delete 待办；仅只读返回消息列表且筛选状态可确认时继续，页面/身份/筛选不可确认或返回失败暂停，绝不重试删除。手机端删除保留本地 hr_conversations/hr_messages。未实机验收。

## 异常恢复

默认预算2个已执行恢复动作，按目标跨进程累计，尝试次数另记。每次新采页面/XML/PNG/前台，唯一“知道了/我知道了”确定性关闭，其余仅 blocking_dialog 模型计划、程序绑定 dialog_dismiss 或 stop/candidate_id=null。删除/提交/通用确定/发送/交换确认不得由恢复计划点击；动作层再按最新 XML 校验 ID/expected_label/弹窗范围/唯一性，点击前 inflight、点后新证据。多候选、未绑定/无计划/stop、语义变化、预算耗尽、unknown 或无法证明恢复后身份则暂停保留 checkpoint，不采集/决策/发送。

无副作用设备故障仅原页未变、无未决副作用、非 device_busy/身份冲突且预算足够时，按阶段白名单一次 wait_reread/retry_same，失败暂停不再试；open_messages 对 DIALOG 的 unsupported_page 进入同一弹窗恢复。有 pending 重启先看当前页，正确目标 CHAT 可直接续接，不重开列表。

## 新职位批次

- run_new_job_batch(ctx, actions, *, compose_greeting, keyboard_package, batch_size, daily_job_limit, cooldown_minutes, manual_authorized=False, ...) 由画像 new_job_greeting 或通用默认固定句提供招呼，不调 LLM、不校验 LLM 配置、不逐职位评分。manual 只跳冷却，默认自动遵守配置，所有模式保留自然日日限与 unknown 立即停。批次结果带 `effect_may_have_occurred`：仅可能已生效但未核实的动作路径（动作错误 effect、开始沟通保存失败、发送 unknown）置真，干净 paused 为假，供 auto 分类区分。
- completed 和 needs_reconciliation（沟通/发送 pending/unknown 或 performed 未完成）在列表阶段跳过，禁止 open_job/沟通/发送，继续 not_contacted；计 skipped_completed/skipped_reconciliation 按本轮唯一 job_id、duplicates_skipped 为两者总和，原待核对记录不改/不视为完成。本轮完成后再次遇到也仅计一次跳过；全局未结 operation、非沟通发送未决、设备错误/来源丢失仍暂停。
- job_not_visible 且 effect=false 仅本批跳该 ID、重读列表；可能已点击/身份冲突/导航unknown/其它错误暂停。communication_action_unavailable 且零点击可取当前详情帧：页面 XML 明确含「该职位已关闭」或「停止招聘」时按结构证据记 conversation_start=not_performed、计 skipped_closed、回列表继续（2026-12-14 用户确认，不再等待视觉模型）；否则只有 jobs_action_missing/check 明确 matched+job_closed 才跳过；审核失败/不可用/still_detail/unknown 均原暂停。settings 未传不审核，transport/prompt_dir/evidence_root 可注入，evidence_dir 只透传 B1 本机取证。
- 列表/详情/聊天展示字段不再比对，新职位 send_text 用 verify_identity=False，详情滚动冲突/必需字段可用性保留。沟通后身份/联系人缺失仍 unknown 暂停不重放，不改历史决定；同 HR 无平台 ID 可公司+联系人唯一复用，已知会话不能消歧 unknown。
- 外部动作前先存决定。contacts_started 只计 new_contact/new_job_contact，已有聊天不计；greetings_sent 只计核验本轮新增出站，平台默认招呼不冒称本轮发送。发送/输入法恢复独立报告，额度已满但发送成功且无 unknown 仍回并核验新职位列表。
- 新职位开始沟通只登记/更新 `hr_conversations`，不把初始可见消息写入 `hr_messages`；已核验招呼仍将 `send_text` 置为 performed、写入 `job_completed` 并更新职位完成字段，不写 `HRMessage`。`contacts_started`、`greetings_sent`、`completed` 计数语义不变；未读采集合同不变。
- 动作前预算余量保护：`new_jobs.NEW_JOB_CHAIN_RESERVE_SECONDS = 60`，依据 2026-12-16 真机单职位完整链路约 55–60s（open_job ~12.5s + start_conversation ~12.5s + send_text 含输入/发送核验 + return_to，脱敏摘要见 `docs/BOSS直聘_新职位批次工作流_实施计划.md`）。选定 candidate 后、`open_job` 点击前若 `ctx.remaining_seconds() <= 60`，按既有 `time_budget_reached` 收尾：status 为 `greetings_sent>0 ? completed : paused`、operation_status=`closed`；不派发 open_job/沟通/输入/发送副作用，不产生新的 conversation_start/send_text 决定，已保存的 discovery 只读事实与已完成职位计数保留。阈值尚未实机校准、不新增配置项；`--max-seconds` 低于该余量时不联系任何职位（属调用方显式选择）。

## HR 语义与薪资边界

- decide_hr_intent(view, confirmed_facts, settings, *, disclosure_status="unknown", transport=None, target_message_key=None, prompt_dir=None, profile_path=None) 新调用用 Profile，兼容 Mapping[str,str]；profile_path 先共享预检。只投影 handling=answerable 非指针事实，聊天是不可信数据，提示词版本/哈希由程序绑定；schema/枚举/原文证据/事实投影/处理指针/首轮披露分别校验，未知键/重复JSON键/伪证/未投影键/缺失事实草稿/超限返回稳定码，不暴露消息/画像/模型原文。事实引用校验（used_fact_keys 未知、missing_fact_keys 冲突、草稿数字/实体 grounding、transfer 框架）首次失败带纠正提示最多重算一次，仍失败才返回 model_fact_reference_invalid；数字/实体/证据合同不放宽。
- 文本证据须锚定处理指针入站，拒绝同时锚定拒绝出站；重复入站正文引用全部重复锚点并建歧义待办，纯媒体无文本 uncertain/none。事实缺失保留意图、汇总实际缺失键并建待办；岗位信息不冒充画像缺失，也不编岗位信息。可迁移 kind=transfer 是本人确认相近经验，仅在无直接事实时引用（used_fact_keys≤1）生成迁移/复用/同类框架，不声称做过具体产品；直接和迁移都无才无事实草稿，明确否定事实如实回答。
- 草稿可复述当前会话公司/项目实体，数字仅来自所选事实；保护面试/独立档期/到岗、可疑索取、附件/联系方式、缺上下文/媒体/重复等原因，多意图逐个保留 reason code；只有面试外另有到岗/独立档期才 availability。HR拒绝仅 keeps_contact=true 可留草稿。disclosure unknown 归一 not_disclosed，程序先答后追加画像声明，保留末尾标点不重复句号；固定确认句之外的豁免不能扩张。
- 薪资优先级：below_salary_floor 固定婉拒+skip_top_actions > salary_insisted 人工 > salary_ask 固定推迟 > salary_related 且模型 none/human_review 固定承接 > 其它。追问须视口内此前入站薪资问题与其间我方回复；首次直接问期望/报价/接受金额不转人工，转述区间可正常推进，均不泄数字/期望或作承诺。固定句 interested/draft、清空原因/缺失/已用事实、仅固定句 grounding 豁免，仍证据锚/披露/长度/数字校验；模型直接问草稿若含薪资数字不固定覆盖，末尾 salary_number_disclosure 转人工。受保护混合子意图、可疑/附件/联系方式/缺上下文/媒体/重复不触发固定覆盖。
- salary_floor_k 只在本机 Profile，可选严格正整数（拒 bool/字符串/小数/≤0），无值关闭筛选，不进模型请求/事实/可答数/日志；旧 .env SALARY_FLOOR_K 为未知键。非我方最新/历史/职位卡只保守解析唯一“数字-数字K/数字K以上或起”，多区间/歧义未知；仅可确认区间上限严格低于底线才固定婉拒、below_salary_floor 待办、skip_top_actions=true。图持久化该值、旧记录可读同原因，绕过全部顶部即使授权，计 skipped_below_floor 按会话唯一；文本仍依回复授权。薪资草稿最终拒绝数字K/千万元及范围等薪资数字模式。
- HumanTaskDraft 只返回上层，不自行写库。generate_holding_message 用独立严格 {text}、≤120字、披露/敏感/承诺/联系方式边界，传输/schema/边界失败固定模板再次全校验，不合 holding_identity_invalid。拒无标签邮箱、中国可选+86/0086/分隔符号码及10/11位北美号码，正文不入日志；dedupe_key 绑定入站，不自行保证上层发送幂等。
- transport(url, headers, body, timeout_s) 可合成注入，默认 urllib 到 LLM_BASE_URL/chat/completions，不自行读 .env。缺 message_id 可 order:<order> 兼容旧视口，持久化须稳定消息键；结构/引用验证不保证自然语言无幻觉。

## 消息清理与 Inbox

- run_message_cleanup(..., deletion_days, dry_run=True, operation_id, timeout_s, now=None) 只读，上海时间 now/cutoff 单次采样，严格 N×24小时；复用 B3 导航/读取/滚动、跨屏去重和原 unread 候选事实分类，不删、不写库、不存证、不切换/恢复筛选。向上 changed=False 仅无进展不证明顶部，需明确 top_reached，否则 top_not_reached；向下连续性遍历传 `swipe_fraction=0.25` 小步手势保留相邻视口重叠；仅已证最旧端+显式顶部+无断档 complete，范围限当前约30天。
- run_message_cleanup_delete(ctx, actions, *, cleanup_days, operation_id, timeout_s, evidence_root=None, now=None) 先清除已激活筛选并核验 False；inactive 零筛选点击，unknown/歧义/取消失败停止零删除；此后不应用读/未读筛选，filter_applied=False、结束保持未筛选、不恢复原筛选。每批≤4 down 手势只读最终视口，必须显式 bottom_reached 才到最旧端，否则 oldest_boundary_unverified/零删除；再逐屏 up 向新（传 `swipe_fraction=0.25` 小步手势），要求相邻重叠，断档停不跳屏。
- 本屏按序仅删 HR、时间严格早于 cutoff、身份完整唯一；超期 HR 无论 unread=True/False/None 均删，系统/未知/时间未知/身份不全/歧义跳过，同屏同身份多行 identity_ambiguous；pending_followup 仍经 cleanup_pending_followup_for_ref 保护，旧 observed/缺预览/同名多会话保守保护，计 skipped_pending_followup，不恢复淘汰私有联系人 helper。
- 每条 reserve_message_cleanup 成功后才一次 delete_conversation(before=current)，审计失败不派发；deleted→performed 继续，not_performed/unknown 记录后整批停，unknown 不重试。performed 用动作 after 的 MESSAGES+XML 解析继续本屏，缺失/类型不符完整重读；本屏无候选才滚动，新 current 作 before 避前读，已处理身份集合不重复派发。
- 每次读/滚仍校验 MESSAGES 且未筛选，重新激活 filter_active 或未知 filter_unknown 则 status=failed 停，保留已删计数；总预算 B3 timeout 返回 scan_complete=false、budget_exhausted 保留计数。仅显式 top_reached 且无断档完整，否则 top_not_verified/partial；清筛选失败才 filter_restore_failed。relocated_skipped=0，证据只忽略目录、stdout 脱敏计数/相对引用，无正文/身份/绝对路径。`swipe_fraction=0.25` 为离线校准候选值，实际滚动重叠需实机校准；真实删除、列表30天边界和耗时未完成实机验收。
- Inbox verify 输入 serial 须等设备 serial，默认90秒总预算；只用快照/B3 只读动作核对会话身份、最新尾部与最新入站上下文，不要求旧目标消息仍可见或仍是最新入站；无公司时优先按联系人+职位定位（`InboxVerifyInput.job`），预览失效再按联系人全列表唯一扫描；missing 只有边界完整证明，预算/范围不足 unverified。调用方传 `known_outbound_keys`/`known_outbound_messages`/`pending_outgoing_text`：`known_outbound_from_rows` 规整 `database.queries.recorded_outbound_messages` 的完整会话已记录出站，键命中直接排除；自动回复可能以不透明 `boss:unread:outbound:` 键入库，剩余未按键匹配的 `new_outbound_verified` 记录按同类型同文出现顺序与视口出站对齐，只有仍无库内记录的人工文本出站才判 `answered_external`；`pending_outgoing_text` 仍须核实自动/等待决定且完全匹配才排除，未给事实不冒称出站已记。
- Inbox reply 每次重新 verify 会话级 freshness：检查身份、未决发送、未记录人工出站与最新尾部；不因目标旧消息滚出视口、最新入站变化或旧 pending/已回复状态拒绝。输入核对通过后以 send_text 的无条件 `on_input_verified` 回调再次只读核对 freshness，因此精确全文与视觉救援路径都在发送点击前复核；人工已答、未核实尾部或身份不符仍阻止点击。复用 has_unresolved_inbox_send，人工/自动 pending/unknown 或会话 graph_action reserved/pending/unknown 不发送、不外部已答关闭。文本原样仅拒空白，命令本身授权；T2 预留按会话级入站证据锚定，`followup_id` 可选，已成功回复后可再次预留（同会话连续多次手动回复），unknown/未决预留仍阻塞；T2 预留后一次 send_text，unknown 审计不重放。成功重读视口内尚未记录的唯一原文出站构造 VerifiedOutbound（同文连续回复按 `known_outbound_keys`/`known_outbound_messages` 排除库内旧出站，含不透明键自动回复），同事务存消息并关闭同会话 pending 待办（最新入站 answered、更早片段 superseded）；人工已答明确传 external_outbound_keys、结构化 answered_external，更新入站 supersede 旧待办，不靠 note 前缀。无平台 ID 且旧同文出站已滚出视口时派生键可能碰撞，保守保持 unknown 不重放；完整多消息发送批次接口本次未实现，需多次显式调用。
- 同机 serial 互斥由 CLI dispatch 持有（跨工作树/库/进程、不承诺跨主机），graph_action hold 只锁单决定不能冒充设备锁，Inbox 服务不嵌套取锁。verify --all 相邻会话回消息列表，共总预算/同一设备锁；未知证据保持 pending。
- 独立 run_chat_shortcut 仅当前顶部单次/取消，支持 confirm-resume/confirm-wechat/confirm-phone 确认对应预览；证据写忽略目录，摘要无标签/身份/正文，unknown 不重放；历史人工确认仅当次授权，不给未来默认授权，requested 不等交换完成。

## 验证与同步维护

根运行 python -m unittest discover -s tests -q，工作流专项 python -m unittest discover -s tests/test_workflows -q；开发期可执行工作流检查仅本机忽略/项目外临时文件，不新增长期工作流检查。合成/回放/固定探针通过均不代替整体实机验收，实机需根指南第五节授权与结果报告。

增加、删除、移动、改名文件或调整接口/停止/授权/证据合同，必须同步本指南及父目录 workflows/AGENTS.md。日期流水、旧阶段和原验证结果逐字仅留本机忽略归档；旧默认不开启、发送前重采集、已读筛选清理等被替代口径仅供追溯，不覆盖当前规则。未读性能优化未完成整体验收，180秒是目标，不能宣称已达成。
