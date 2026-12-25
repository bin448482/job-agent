# 工作流测试目录索引

2026-12-25 会话行系统标记误判回归（离线合成）：`UnreadFilterCoverageTests` 新增 1 方法，用合成未读筛选列表（系统卡片 + `badge_view` 计数 1 的 HR 行，HR 预览含 `System design`）驱动 `scan_list`，验证仅系统卡片计 `system_skipped`、HR 行成为候选并路由 `open_capture`，恢复“全部”后未处理 HR 行仍报 `partial/list_coverage_unproven`；动作层解析回归见 `tests/test_boss_messages.py`。仅合成 XML/替身，未实机。

2026-12-25 默认披露与招呼加入项目实现链接（离线合成）：`IdentityDisclosureWordingTests` 更新默认披露/招呼/模板逐字断言，覆盖新披露 83 字符通过 `ProfileIdentity` 100 字符上限、101 字符拒绝、旧披露句不再作为默认输出、旧 `www.miidea.top` 不在默认招呼中、holding 回退含完整披露且 ≤120 字、英文星期仍按词边界拦截、legacy Mapping 使用新默认句、模型草稿已含披露时 grounding 不因链接数字误判且最终链接只出现一次；固定确认句断言披露句内数字放行、确认语正文数字仍拒绝。仅合成画像/替身，未读取真实画像或操作设备/模型。

2026-12-25 未读筛选覆盖回归（离线合成）：`test_workflows.py` 新增 `UnreadFilterCoverageTests` 5 方法，覆盖未读筛选下红点 unknown 完整 HR 行作为候选、明确已读/裁切/旧列表标记报 `partial/list_coverage_unproven`、首屏外红点会话经滚动发现、动作层筛选内容未确认传递到扫描、恢复“全部”后未处理未读行报 `coverage_unproven` 且已处理行重复恢复保持幂等；`test_boss_messages.py` 新增 4 方法覆盖筛选确认后旧“全部”视口有界补读、持续旧列表标记、面板外同名选项不误点、离屏页脚不证明到底与小角标红点/计数识别。仅合成 XML/PNG/替身与临时库，未实机。

2026-12-25 Inbox `unknown_send` 只读证据收敛回归（离线合成）：`test_workflows.py` 新增 `UnknownSendReconcileRecordTests` 3 方法，覆盖 `reconcile_unknown_unread_reply_send` 零匹配收敛 `not_performed` 全关联记录并解除 admission、重复收敛幂等；唯一匹配收敛 `performed`/`sent`/answered 并只写一条唯一 `new_outbound_verified` 出站、重复幂等；证据缺失/文案不一致/身份不符整体拒绝且不部分更新；扩展 `InboxVerifyTailProofTests` 2 方法，覆盖目标入站早于最新入站时仍返回目标之后未记录文本出站、目标不可见时标记且不伪造范围。仅临时/内存 SQLite 与合成视口，未实机。

2026-12-24 Inbox 显式确认清空现有草稿回归（离线合成）：`test_inbox_reply_flow.py` 新增 6 方法覆盖默认 flag/不可读草稿仍拒绝、确认替换不同文清空重输单次发送且哈希级审计无草稿正文、同文续发、发送前草稿改变/消失/不同哈希零输入零点击、输入后 freshness 哈希不符不点击、无草稿时正常发送；`test_boss_messages.py` 新增 1 方法覆盖 `required_replace_draft_sha256` 两次读屏严格匹配与标记变化/消失拒绝；`test_workflows.py` 的 `KnownAutoDraftTests` 新增 1 方法覆盖预留 payload 哈希审计、非法哈希拒绝与不影响自动草稿集合。仅临时 SQLite/合成 XML/替身，未操作设备、模型或正式库。

2026-12-24 Inbox 激活筛选清除与条件恢复回归（离线合成）：`test_workflows.py` 新增 `InboxVerifyFilterRestoreTests` 5 方法，验证 activate filter 仅含“取消筛选”时 verify 经 `restore_conversation_filter(original_active=False)` 清除并定位/核对、模式未知如实返回 `not_restored_original_mode_unknown` 且不猜模式、模式已知 unread/read 显式恢复并确认、恢复失败/未确认返回 `filter_restore_failed`、控件缺失/面板遮挡/清除确认失败返回真实 blocked 原因、清除后核对失败保留核心 unverified 原因；`test_inbox_reply_flow.py` 新增 4 方法覆盖激活筛选下 reply 核对与单次发送、模式未知/已知恢复、恢复失败保留 sent 警告及清除失败发送前 blocked。仅 MagicMock 动作/临时 SQLite/合成消息，未操作设备、模型或正式库。

2026-12-24 auto review 时间格式回归（离线合成）：`test_workflows.py` 的 `UnreadReviewRecordTests` 新增 `test_record_run_review_writes_local_iso_operation_timestamps`，在旧 `CURRENT_TIMESTAMP` 默认值临时库上保留既有 ISO 行并多轮调用 `record_run_review`（含同键幂等重复），验证 `operation_records` 与 `workflow_decisions` 时间显式本地 +08:00 ISO 且 `validate_schema_report` 通过。仅临时 SQLite，未操作设备/模型/正式库。

2026-12-24 Inbox 顶部动作产物识别回归（离线合成）：扩展 `test_inbox_reply_flow.py` 覆盖已记录 auto holding + performed resume/wechat/phone 顶部产物手动回复发送收尾、外部未记录文本仍 answered_external/superseded（锚点后/锚点前超额）、仅顶部动作无 holding 的同钟点同文与卡片产物、异钟点外部拒绝、同文产物不干扰发送后新出站，以及旧待办 superseded 无 pending 仍可发送；扩展 `test_workflows.py` 的 `InboxVerifyTailProofTests` 覆盖顶部动作上下文归属、外部文本、旧动作与钟点冲突。仅临时 SQLite/合成消息/替身，未实机复验。

2026-12-24 身份披露措辞回归（离线合成）：`test_workflows.py` 新增 `IdentityDisclosureWordingTests` 3 方法（默认招呼与画像模板明确含“独立开发/非 BOSS 直聘官方功能”、`compose_greeting` 自定义覆盖、holding 消息原样包含披露及缺失回退、自定义披露原样保留、旧 legacy Mapping 兜底使用新默认）；更新既有决策/固定确认句用例使用新默认披露并验证固定确认句在未披露时追加披露；`test_cli/test_profile.py` 扩展 1 方法验证 `profile init` 默认披露模板与自定义披露保留。仅合成画像/替身，未实机。

2026-12-24 未读覆盖未证明与 operation 终态回归（离线合成）：`test_workflows.py` 的 `UnknownActionReconcileAndOperationFinalizeTests` 新增 1 方法并扩展 1 方法，验证 `partial/list_coverage_unproven` 收尾写入准确 `ended_at`/`final_status`/`final_reason`、结果 payload 暴露脱敏 `coverage_unproven`/`observed_viewports`、复用 paused operation 后再次收尾更新终态（从旧 paused 更新为 partial），并验证 unknown discovery 保留时终态为 `partial/unread_items_pending` 且 `ended_at` 非空。仅内存 SQLite/合成运行时，未实机。

2026-12-23 Inbox 已知出站误判回归（离线合成）：扩展 `test_inbox_reply_flow.py`（9→12 方法），新增自动回复不透明 `new_outbound_verified` 出站记录后手动回复仍真实 verify 并发送收尾、旧待办 superseded 且无 pending 时仍发送并留 performed 审计、真正未记录外部人工出站仍 `answered_external` 且零发送，以及 `_verified_outbound` 跳过库内不透明键同文旧出站只接受唯一新增同文；扩展 `test_workflows.py` 的 `InboxVerifyTailProofTests`（8→11 方法）覆盖不透明键已知出站、已记录历史旁的新增外部出站、超出已记录出现次数的同文出站仍判外部。仅临时 SQLite/合成消息/替身，未实机。

2026-12-22 Inbox 会话级回复回归（离线合成）：扩展 `test_inbox_reply_flow.py`（4→9 方法），覆盖身份不符首次核对阻断、目标旧消息/最新入站变化仍发送并收尾旧待办、同一轮多条连续 HR 入站待办作为同一上下文回复（最新 answered、更早 superseded）、待办关闭后同会话连续多次手动回复、连续同文出站按已知出站键区分新证据；更新 freshness 用例保留人工已答/未核实尾部/身份异常阻止点击，更新 `InboxVerifyTailProofTests` 期待并新增目标旧消息不在视口核对通过用例，`InboxReplyRecordTests` 新增非最新入站锚点/重复预留/unknown 仍阻塞记录层回归。使用临时 SQLite、合成帧与替身设备，仅合成验证，未实机复验。

2026-12-23 Inbox unknown_action 核对与未读终态回归（离线合成）：`test_workflows.py` 新增 `UnknownActionReconcileAndOperationFinalizeTests` 3 方法，覆盖 wechat unknown 原子收敛并解除 admission 暂停、暂停/完成路径写 ended_at/final_status/final_reason 与真实计数、失败终态与暂停 operation 复用；`test_inbox_reply_flow.py` 既有 4 方法保持通过。仅内存库/合成 XML，未实机复验。

2026-12-20 Inbox freshness 与发送回归：新增 `test_inbox_reply_flow.py` 4 方法，直接调用 `run_inbox_reply` 和真实 `BossActions.send_text`，覆盖精确输入后的新入站/人工已答/目标变化 freshness、全文读回不一致零发送、正常单次发送与待办结清、unknown 重入不重复输入/点击；使用临时 SQLite、合成 XML 帧并替换只读 freshness/发送后证据结果。仅合成验证，未实机复验。

2026-12-17 Inbox 尾部证明回归（离线合成）：新增 `InboxVerifyTailProofTests` 4 方法，验证真机无 XML 尾部标记时下滚签名不变可正向 verified、明确标记跳过下滚、下滚揭示更新入站判 superseded、持续变化保持 unverified；此前 Inbox verify/reply 无直接测试。仅替身动作，未实机复验。

2026-12-17 失败自动输入草稿哈希回归：新增 `KnownAutoDraftTests` 2 方法，验证只列出关联职位 `send_text failed/action_taken=0` 与未尝试发送的未读回复输入草稿，排除 unknown 与已成功回复；`UnreadSkipTopActionsTests` 新增 1 方法验证回复节点把哈希透传 `send_text(..., replace_verified_draft_sha256=...)`（缺省为空）；`test_boss_messages.py` 新增 1 方法验证动作层仅对核实哈希替换旧自动草稿、错误哈希仍 `draft_present`。仅合成/内存库，未实机。

2026-12-15 未读清空/unknown 收敛设计文档更新：仅在 `docs/BOSS直聘_自动工作编排_设计说明.md` 补充 `auto run` 实际步骤、未读未清空原因与 unknown 并行确认建议；本次不改运行代码或测试，不改既有测试合同。

2026-12-15 采集 needs_review 继续扫描回归：新增 `test_capture_needs_review_records_discovery_and_returns_to_scan` 1 方法，验证仅含出站/系统行的批量采集得到 `needs_review` 后，持久化仍写部分快照/观察，`pending_finish_result=needs_review`，发现记 `needs_review` 并保留 `capture_key`，路由经 `finish_conversation` 回 `return_list` 继续扫描而非整批 finalize。仅内存库/替身设备，未调用模型或实机。

2026-12-15 简历点击后视觉确认回归：新增 `ResumeAfterVisualTests` 1 方法，验证只有视觉审核通过且观察到 `resume_check_appeared`/`resume_requesting` 才确认简历已发送；可操作、无变化、加载、失败或缺失均不确认。仅替身对象，不调用模型/设备。

2026-12-14 新职位关闭页结构跳过回归：新增 `NewJobClosedPageTests` 3 方法，覆盖详情页 XML 明确「该职位已关闭/停止招聘」时结构命中、命中后零视觉模型调用，以及无关闭文案时仍回退到视觉审核 `matched + job_closed`。仅合成帧/替身，未操作设备。

2026-12-13 顶部动作全部完成短路回归：新增 `UnreadTopActionsSettledTests` 5 方法，覆盖 `latest_graph_action_states` 跨 operation 取每个动作类型最新状态、旧 performed 被新 not_performed 取代及坏 JSON/缺字段/异主体行跳过；串行 `review_top_entries` 在五种记录全 performed 时零帧、零模型、不写缓存并返回 settled，`_route_after_top_entries` 路由 `reply`；并行分支只读采集 scratch 预取的 settled 标记且缺标记/False/未授权保持 deferred；`not_performed`、缺 `unread_wechat_confirm`、`unknown` 三种情况均不短路并回 `resume_action`；终态/恢复优先于 settled，真实图含 `review_top_entries→reply` 连边。既有 skip_top_actions、拒绝、回复授权测试未改并继续覆盖原分支。合并后专项 181 方法、全量 664 方法（1 既有 skip）通过，仅合成内存库，未实机。

2026-12-13 目标回复与收尾收敛回归：扩展 `test_material_merge_uses_database_keys_and_deduplicates_snapshot_rows`，新增同一目标键但已存类型为 card 的场景，要求补入行按键去重、目标键唯一；`UnreadResumeAbandonTests` 新增 1 方法，验证非暂停收尾只把本 operation 的 pending 发现记为 superseded，保留 unknown 与其他 operation 的 pending，并保守报 partial。未新增文件；仅合成内存 SQLite，未操作正式库/设备。

2026-12-12 无公司职位层身份回归：扩展既有 `ConversationKeyTests.test_missing_company_observations_reuse_job_key_then_preview_fallback`（原预览哈希用例改名），覆盖无公司有职位时预览变化仍复用 `boss:jobcontact:`、不同职位区分、无职位时预览哈希兜底及旧 `boss:observed:` 按联系人+职位唯一复用；动作层 `test_boss_messages` 身份用例补职位层匹配与跨层预览回退、公司/职位冲突不回退。未新增测试方法或文件；仅合成内存库，未操作正式库/设备/模型。

2026-12-12 最新视口双方消息回归：扩展既有 `ConversationKeyTests.test_saved_key_recapture_reuses_inbound_evidence`，保留原入站复用断言并增加 9 个参数场景，覆盖入站/人工出站顺序、system/unknown 方向和空正文排除、五种出站类型、平台 ID/无 ID 稳定键、重放时间与行序不变、已核验出站复用、重复同文只补缺少次数、历史仅快照、目标入站键不变、末条新出站已答与 Inbox context 投影、finalize 及同键冲突回滚。未新增/删除测试方法或文件；仅合成内存 SQLite，未操作正式库/设备/模型。

2026-12-11 列表别名收敛回归：`JobListingAliasTests` 新增 1 方法，验证招聘者首次缺失、详情回填后第二次保存仍复用同一职位、别名只保留一行且键迁移为有值版本，职位与发现各 1 条。仅合成内存库，未操作真实库/设备。

2026-12-11 检查点回收回归：新增 `CheckpointPruneTests` 1 方法，验证只删除终态 operation 的 `checkpoints`/`writes`、保留开放线程、预演不删除、`keep_days` 生效且重复执行幂等。仅合成 SQLite，未操作真实库/设备。

2026-12-11 时延 A/B/C/D/E/G 回归：既有类内新增 4 方法、14 个参数场景，覆盖真实内存库 superseded 终态及不删数据、预览命中列表只消费一次/变化重行读取失败未答复完整续接、纯 XML 缓存零设备零模型/unknown 模型一次/失败 deferred、回复零重读与目标键反例、正常输入无视觉/歧义救援/已核验输入不降级。扩展既有 A/E 与缓存/视觉审核期待，移除被新需求取代的“必须 performed 才固定确认”“并行永远 deferred”“正常输入必调视觉”期待，保留其余业务断言；skip_top_actions 相关测试方法及断言未修改。专项 173 方法全部通过，无删除方法或新增 skip。动作层另新增 1 方法及更新 2 方法，见 tests/AGENTS.md；全量 624 方法（576 执行通过、48 既有缺语料 skip）。仅合成/内存库，未实机，约 180 秒目标待测。

2026-12-12 新职位消息写入合同回归：更新既有 `ConversationKeyTests.test_new_job_start_and_verified_greeting_do_not_save_hr_messages`（原 `test_conversation_start_message_key_has_no_double_prefix`），验证开聊仍登记关联职位的会话，但初始可见消息和已核验招呼均不新增 `hr_messages`，同时 `send_text` 转为 performed、`job_completed` 与职位完成字段仍保存。原测试期待一条开聊观察消息；该期待已随新职位不写消息行的合同废弃。2026-12-11 同类记录层回归还验证旧 `boss:observed:` 会话复用。仅合成 SQLite，未操作正式库/设备。

2026-12-11 断点已答复放弃回归：`test_workflows.py` 新增 2 方法，验证续接 `needs_review` 且库内最后消息已答复时放弃（`not_performed`、`resume_stale_abandoned=1`、路由回 `open_messages`），未答复时保持 `pending_captured`；既有对账用例扩展 `conversation_last_message_answered` 正反例。167 方法通过。已实机验证放弃路径。

2026-12-11 移除 journal 夹具与事件断言；恢复测试直接检查 recover_stage/recover_reason，原有路由、恢复次数、结果字段、未知动作与零发送/删除断言继续保留。

2026-12-11 已答结案与扫描去重回归：`test_workflows.py` 新增 3 方法，验证已存出站对账关闭 pending 待办与扫描去重谓词（预览变化不命中）、已答持久化接线对账、扫描跳过已答未读行并计数，162→165 方法通过。仅合成验证，未实机。

2026-12-11 顶部动作证据复用回归：`test_workflows.py` 新增 2 方法，验证交换入口点击后配对证据（含请求中标签）直接复用且零 `_capture` 调用、最终联合确认复用暂存的完成帧且不重新采集/不调模型；既有替身返回非 `RecoveryEvidence` 时仍回退原采集路径，160→162 方法通过。仅合成验证，未实机。

2026-12-11 画像增量收尾：`test_workflows.py` 新增 `test_persist_collects_unique_missing_fact_keys`，验证决定落库汇总本批次唯一 `missing_fact_keys`（重复键去重、非列表忽略）；假运行时补齐待补集合与锁。仅合成验证，未实机。

2026-12-11 完整批量与模型 UA 回归：`test_llm_recovery.py` 的请求头测试断言显式 `User-Agent` 且不含 urllib；`test_boss_navigation.py` 覆盖简历已发送系统行与「请求已发送」排除；`test_workflows.py` 覆盖结构读取按系统行跳过重复点击、点击后系统行计为 performed。实机批量结果见实施计划；全量 discovery 中既有回放测试有一项失败，与本轮无关。

2026-12-11 顶部入口实机走通回归：`test_boss_navigation.py` 新增交换确认框识别 1 方法（唯一标题/交换号/取消确认识别为 DIALOG，重复按钮或未知标题保持 CHAT），分类用例补「查看微信」「查看电话」done；`test_workflows.py` 的 `ExchangeEntryTests` 3 方法、`FactGroundingTests` 2 方法、目标模式非列表页导航 3 方法、最终联合确认结构优先/未记录简历回退 2 方法。无删除或弱化既有断言；实机结果见实施计划。

2026-12-11 在 `UnreadReplyEntryTests` 新增 3 个方法、7 个场景（成功采集的新/旧恢复状态两种、审核 hold 一种、设备错误/unknown/身份/busy 四种）；复用真实采集与内存库，验证成功后进入三路审核、hold 审计后暂停且零正式消息、受限恢复及结果字段。既有目标图启动方法增加真实 SQLite 检查点残留恢复状态的续跑回归，覆盖重新识页前清除控制状态；无删除测试或弱化断言。新增用例补足此前只测采集入口、未测图状态合并路由的缺口；未实机。

2026-12-11 更新 `test_workflows.py` 的 `UnreadReplyEntryTests`：新增 6 个方法、11 个参数场景，覆盖目标 CHAT 匹配直接读取（零打开/返回）、两种身份失败返回列表后打开、MESSAGES 打开、DIALOG 既有恢复、批量两种起点仍先打开，以及普通/unknown（含身份原因但可能已发生副作用）读取错误不重开。复用现有测试类、内存 SQLite 与合成动作，补齐此前未覆盖的已打开目标采集入口；无删除或改写既有测试。

本目录通过 Python 标准库 unittest 验证 workflows 模块的入口、决定校验、授权、审计与错误处理。

2026-12-23 Inbox 发送前只读核对与显式未发出收敛（离线合成）：`test_inbox_reply_flow.py` 新增发送前 `freshness_only=True` 只读当前聊天一次、不导航不滚动的回归及 inbox reply 发送前回调传入该参数断言；新增 `run_inbox_reconcile_reply` / `InboxReconcileReplyInput` 对 unknown `hr_followup_reply` 显式确认未发出后收敛成功并可用同一会话重试发送、确认时记录残留草稿哈希后同文续发仅一次发送/不同原文清空替换/草稿哈希不符保持 `draft_present` 零触碰、未记录出站/未通过/证据不足拒绝且保持阻断、未确认或非 unknown 拒绝的用例；`test_workflows.py` 的 `InboxReplyRecordTests`/`KnownAutoDraftTests` 新增 `confirm_hr_followup_reply_not_sent` 跨 operation 收敛/幂等/拒绝证据缺口与非 unknown/允许重试预留，以及确认未发出草稿哈希仅在显式收敛后列出且后续 performed 排除的合成检查。仅临时 SQLite/合成 XML/替身，未实机复验。

- `test_workflows.py`：工作流调用、同步/异步执行、授权及审计失败场景。
- `CLAUDE.md`：转引本目录指南。

新增、删除或改名测试文件时，同步更新本索引。运行命令：`python -m unittest discover -s tests/test_workflows -v`。

2026-12-11 更新 `test_workflows.py`：新增受限设备恢复白名单接受/拒绝覆盖，以及 unknown 动作 Inbox 待办按动作类型幂等复用回归；当前方法计数以 unittest 输出为准。

2026-12-10 更新 `test_workflows.py`：披露 unknown 按 not_disclosed 的合成决策、已读目标引用加载与目标图路由、附件/联系方式固定确认触发条件均有回归覆盖；新增测试方法 5 个。未读批量原有图路径测试继续保留。
