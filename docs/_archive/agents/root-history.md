# AGENTS.md 历史原文

来源：`AGENTS.md`。以下为正文精简时被删除或替换区间的逐字原文（含原空行及旧合同），按原行号顺序保存；章节整体重整时包含旧索引/模板。现行规则以来源正文为准，旧记录不构成执行授权或当前验收结论。

## 来源行 182–182：## 四、命令与验证

2026-12-11 未读时延 A/B/C/D/E/G（离线已实施，未实机复验）：已答复断点终态改为 `superseded`，身份不可判定仍为 `not_performed`，不删除发现、消息或会话；续接前唯一列表行的预览 SHA-256 与库内最后消息一致且已答复时直接放弃并复用列表，其余情况完整续接。顶部只读并行分支用已存帧先判 XML，三入口明确则零模型缓存，unknown 才调用一次模型，失败 deferred 给串行节点。回复直接使用采集上下文与草稿，保留目标键及聊天身份核验、发送只点一次、出站增量确认和 unknown 不重放。固定确认句按顶部任一授权生成，不要求动作 performed；XML 输入全文明确时不做输入视觉审核，歧义才调用零参 `before_send` 救援。用户已接受忽略约 70 秒动作期间的新消息，以及“先声称、后补做；若动作失败则措辞与事实不符”的风险。正常输入仍在点击前写 input 终态与 send inflight，绑定已存采集帧；截图/XML 与检查点合同保留。工作流专项 173 方法通过；全量 624 方法（576 执行通过、48 既有缺语料 skip），未新增 skip；`git diff --check` 无错。约 180 秒只是目标，实际耗时与异常恢复待实机测量。

## 来源行 184–220：## 四、命令与验证

2026-12-11 断点已答复放弃（已实机验证）：旧 pending 每轮重开同一已答会话且永不结案。`resume_pending` 在采集为 `needs_review` 且 `records.conversation_last_message_answered` 成立时把发现记 `not_performed`、计 `resume_stale_abandoned` 并回全新扫描；未答复/查询异常保持原行为。实机 run `unread-df6a1afc…`：断点被放弃（`unresolved_pending` 0）、随后正常处理 1 个新会话并送达授权回复，同轮最终确认 2.9ms、设备取证 5 次（改前同路径 11 次）。新增 2 个回归方法；工作流 167、全量 623 方法（1 既有 skip）通过，`git diff --check` 无错。

2026-12-11 Inbox 精确关闭（离线实施，未实机）：`inbox dismiss --followup-id N` 支持按待办主键关闭同会话中较早的一条（Inbox item 只投影最新 pending，无法用它关闭较早条）；`item` 与 `--followup-id` 二选一，否则 `inbox_dismiss_target_invalid`（2）。只读解析走新增 `database.queries.pending_followup_target`，关闭仍经 `resolve_hr_followup` 审计，不批量、不跨会话。新增 2 个 CLI 测试方法；CLI 112 方法、全量 609 方法（1 既有 skip）、数据库 6 方法通过，`git diff --check` 无错。未操作手机/真实模型，未改业务判定。实用结果：`followup 213`（附件待办）已按授权关闭，`followup 218`（unknown 微信入口）因 `inbox verify` 返回 `unverified/action_not_proven` 保持 pending，待人工确认后处置。

2026-12-11 已答会话结案与扫描去重（离线实施，未实机复验）：当日有界实机同一已答会话每轮被打开两次、pending 不归零。扫描路径 `already_answered` 在持久化节点先按已存出站对账待办（`records.reconcile_pending_followups_after_outbound`，最新入站 answered/更早 superseded）再结案发现；已答持久化分支同步对账；`scan_list` 按 `records.conversation_already_answered`（预览哈希仍等于库中最后消息且已答复）跳过打开，计 `already_answered_skipped`，预览变化/查询失败不跳过。新增 3 个回归方法，未新增 skip、未弱化断言；工作流专项 165、监控 56、数据库 6、全量 606 方法（1 既有 skip）通过，`git diff --check` 无错。未操作手机/真实模型/正式库；实机复验待办为手机端手动读完目标会话后跑一轮确认不再循环。

2026-12-11 顶部动作证据复用（离线实施，未实机复验）：依据当日有界实机 trace，`unread_visual.frame_from_evidence` 提取共用构帧；顶部三动作点击后/确认后优先复用动作层已返回的配对证据存库构帧，最终联合确认复用最后一个动作完成帧，证据不完整回退重新采集。点击、弹窗唯一语义、预留与 unknown 不重放合同不变；联合确认 LLM 回退与返回列表并行化因属例外路径且会改变回复前暂停/检查点语义暂缓。新增 2 个回归方法（断言复用时零额外采集），未新增 skip、未弱化断言；工作流专项 162 方法通过，全量 606 方法（1 既有 skip，根 discovery 不含 `test_workflows` 子目录为既有问题）通过，`git diff --check` 无错。未操作手机/真实模型/正式库，未实机复验；粗估每会话省约 10–22 秒待实测。

2026-12-11 移除备用模型配置：配置默认值、Settings 字段、加载赋值和模板入口已删除，旧键按未知配置拒绝；顶部三动作的联合确认失败仍最多重试一次，两次均使用主模型，仍失败以 `top_entry_confirm_unavailable` 暂停且不重放动作。启动合成探针、未读 CLI 的 `probe=True`、doctor 默认探测和 `--no-probe-llm` 保留。复用并更新 5 个既有测试方法，其中已移除配置键的拒绝检查由 1 个场景扩为 2 个；删除过期的备用模型接受期待，改为字段不存在/未知键拒绝，两次模型参数均断言为 `None`；未新增或删除测试方法、未新增 skip、未弱化断言。全量 `python -m unittest discover -s tests -q` 579 方法（533 通过、46 个既有缺语料 skip），工作流专项 `python -m unittest discover -s tests/test_workflows -q` 159 方法通过，`git diff --check` 无错。未操作手机/ADB、真实模型、正式库或画像，未修改本机 `.env`，未实机验证。

2026-12-11 未读启动连通性预检：`unread-messages`/`unread-reply` 在打开数据库、创建设备或消耗未读前强制执行一次共享固定合成探针；本地配置/画像/prompt/隐私检查失败时不发送，探针失败以 `preflight_failed` 和稳定错误码返回，不开始工作流。探针正文不含业务数据或凭据，默认超时为 `min(15s, LLM_TIMEOUT_S)`，不修改全局设置、不重试、不使用备用模型兜底。doctor 未读检查默认探测，`--no-probe-llm` 显式关闭；其他检查仅显式 `--probe-llm` 开启，fix 不允许开启。新增 6 个测试方法（33 个场景），更新 4 个既有方法的共享探针/三态参数期待；主测试集 579 方法（46 个既有 skip）、工作流集 159 方法通过，未新增 skip、未弱化或删除断言。仅合成传输验证，未操作手机、真实模型、正式库或画像，未实机验收。

2026-12-10 会话身份按用户设计收敛（未实机）：删除 `ConversationRef.stable_id`，列表预览 `tv_msg` 的 UTF-8 SHA-256 保存为 `ref.message_id`。统一规则为公司+联系人；无公司时联系人+预览哈希；职位不参与会话身份。B3 定位/打开/跨屏重叠、B4 删除、未读断点、清理去重和记录层已接线；新登记有公司会话仍为 `boss:contact:` 键，无公司改为 `boss:message:` 键，不生成随机会话身份。未迁移正式库；既有测试定义已更新，本轮未运行测试、未操作手机/真实模型。详情见 actions/boss、workflows 与 workflows/boss 的目录指南。

2026-12-10 新职位沟通入口缺失时按截图判定轮空：第三次实机批次成功 12 个后停在一个已停止招聘的职位（详情首屏无沟通按钮，其余 12 个均在底部固定位置，截图显示停止招聘/该职位已关闭）。新增视觉审核点 `jobs_action_missing/check`（`identity_required=False`），`new_jobs` 仅在 `communication_action_unavailable` 且零点击副作用时取证当前详情页：视觉审核明确 `job_closed` 才跳过该职位、返回列表继续，其余情况保持原暂停合同；`run_new_job_batch` 新增可选 `settings/transport/prompt_dir/evidence_root`，结果保留 `skipped_closed` 计数。提示词升为 `visual_review_v6`。本机临时合成检查 6 例判定矩阵与 1 例端到端通过，全量 455 项 unittest 通过；未操作手机、未调用真实模型，实机验收待执行。

2026-12-10 删除新职位列表与详情展示字段比对：实机批次（operation 5cc486b6a3cd4985838d4a78a488c996）成功 1 个后，因第二个职位招聘者展示后缀未剥离触发 `identity_mismatch` 整批暂停；脱敏复比确认标题/公司一致、招聘者仅角色后缀差异。用户决定完全删除点击前后一致性判定——B1 `_read_detail` 删除 `expected_ref` 比对、B2 改用 `_restore_detail_fields` 只回滚读取详情字段；复测又在聊天阶段因详情公司与聊天副标题公司互不包含触发同一误判（沟通已点击后 unknown 暂停），故同日一并删除 `start_conversation` 聊天展示比对且新职位发送改走 `verify_identity=False`，点击前唯一重定位、详情页确认与详情滚动冲突保留。合成回归更新 `tests.test_boss_jobs`/`tests.test_boss_messages` 对应用例，全量通过；本轮未操作手机、未实机复验，不宣称新职位批次通过。

2026-12-07 B2 会话联系人缺失修正：`start_conversation` 使用已核验详情招聘者/职位/公司补齐列表可能缺失的字段；聊天页显示联系人时必须与详情招聘者一致，不同报 `identity_mismatch`（effect=true）；聊天和详情都没有联系人时在返回前报 `identity_unavailable`（effect=true），不得返回无联系人成功对象让 `save_conversation_start` 事后失败。`records.save_conversation_start` 的 `conversation_contact_unavailable` 保留为持久化安全网；沟通点击后的身份错误仍由工作流记为 unknown、暂停且不重放，历史 unknown 决定不清除。合成回归新增 3 方法覆盖详情兜底、无联系人拒绝和聊天联系人冲突；`tests.test_boss_messages` 40 方法、全量 220 tests 通过；本轮未操作手机、未连接真实库、未使用真实素材。

2026-12-07 招聘者角色与客户公司身份读取修正：列表 `tv_employer` 的“姓名 · 人才经纪人”与详情 `tv_boss_name` 姓名共用归一，角色词表增加“人才经纪人”；列表 `tv_company_name` 与详情 `tv_com_name` 共用客户公司规范化，仅剥离明确的 `客户公司：` 标签；`tv_boss_title` 前段只在角色不是代理机构/人才经纪人/猎头时作为公司回退，中介方不冒充客户公司；滚动后保留品牌分支要求初始公司非空。B2 沟通前继续复用 B1 的详情身份读取/匹配，聊天副标题同样排除代理机构/人才经纪人。虚构值回归 `tests.test_boss_jobs` 20 方法、`tests.test_boss_messages` 37 方法、全量 217 tests 通过；真不同公司/联系人仍拒绝；本轮未操作手机、未读取真实文件。

2026-12-07 B1 open_job 点击定位与取证最小修正：有独立公司控件时按该点击区域完整可见判断，整卡被视口截断但公司区域可见则直接点击、不再多余滚动；无独立点击区域仍按整卡可见性。点击前仍按最新 XML 唯一身份重定位，身份不唯一/目标消失/详情字段不符仍明确失败并保留可能副作用。新职位批次仅对无副作用的 job_not_visible 在本批次跳过该职位 ID 并重读列表继续。新增 CLI `--evidence-dir`，按操作 ID 和点击次数保存点击前列表截图/XML、卡片/公司矩形、实际点击点、点击后详情截图/XML 与标注 HTML；默认不启用。离线 `tests.test_boss_jobs` 17 方法、CLI 端到端取证 1 方法、整合本地 main 后全量 212 tests OK，临时批次恢复 1 方法通过；本轮未操作手机，未宣称实机或整体批次通过，真实身份冲突以配对证据为准。

2026-12-05 20:58移除mServedView硬等待，B2最新XML输入框点击后等800ms广播、全文核验，空占位最多再等400ms输入一次，发送只一次。实机job3续接sent1，后续job4/job5各sent1并返回列表成功，本轮固定招呼新增outbound共3，IME均restored、LLM0；job6打开详情timeout/导航unknown立即停止，未沟通发送。续跑visible/opened/saved=4/2/3、contacts/greetings=2/2、skipped_completed/reconciliation=3/0，正式库合计3/5/3/4→6/9/5/9、verified固定招呼总5、unknown消息0、今日completed5、integrity ok。最终新职位列表GeekInteractAllActivity，证据data/acceptance/20261205-205855-resume-job3-87aed6与20261205-210003-manual-batch-bb68bf；183既有及6临时方法通过，整体批次未通过，保留现场不重试。

2026-12-05 20:50聊天角色副标题最小修正：公司·角色剥离明确角色，纯角色不作公司，用职位卡tv_company_name补证；真实不同公司仍拒绝。当前job3联系人/公司/职位实机核验通过，续发首次固定招呼在输入连接就绪轮询阶段timeout，返回not_performed，尚未广播输入、发送控件点击0、新固定招呼outbound0，IME restored，立即停止未处理job4及后续。正式库jobs/discoveries/conversations/messages=3/5/2/3→3/5/3/4（新增消息为已发生的平台默认招呼观察），job3沟通已审计记performed、未job_completed、仍needs_reconciliation；最终ChatRoomActivity，证据data/acceptance/20261205-205050-resume-job3-0e184a。183既有测试及2临时方法通过，完整批次仍未通过。

2026-12-05 20:35返回导航修正复验：open_messages从旧聊天返回成功，trace共3次BACK；进入新职位列表后job1 completed跳过，job2不在已读视口、未操作。job3打开保存后start_conversation返回unknown/identity_mismatch并立即停止，未输入、未点发送、固定招呼新增outbound0、LLM0；最终ChatRoomActivity截图可见新发起沟通及平台默认招呼已送达，存在沟通副作用，不能以程序contacts_started=0冒称未沟通。visible/opened/saved=3/1/1、confirmed contacts/greetings=0/0、skipped_completed/reconciliation=1/0，正式库2/3/2/3→3/5/2/3，job3保留needs_reconciliation；证据data/acceptance/20261205-203518-manual-batch-28ba24。183既有及18临时方法通过；发送后return_to分支本轮未测，完整批次未通过。

2026-12-05 20:26通知有界重试修正已跑真实批次：入口成功，job1 completed跳过，job2固定文案sent/new_outbound_verified1且job_completed已写入，随后返回列表单次BACK后timeout/导航unknown停止，未处理下一目标。visible/opened/saved=4/1/1、contacts/greetings=1/1、skipped_completed/reconciliation=1/0；正式库变为jobs/discoveries/conversations/messages=2/3/2/3（2 verified招呼+1方向核实的开始时outbound），无unknown消息，IME restored、LLM0，最终ChatRoomActivity。证据`data/acceptance/20261205-202050-manual-batch-f6dc1d`，183既有及16临时方法通过；入口本轮首击成功，实机未触发新增重试分支，完整批次仍未通过。

2026-12-05 20:10人工确认批次增加`manual_authorized=True`/CLI `--manual`，仅绕过冷却，日限保持；默认自动模式仍遵守30分钟冷却。正式库BATCH_SIZE/DAILY_JOB_LIMIT/COOLDOWN=5/10/30、今日completed=1，真实尝试在通知入口单次tap后轮询timeout，导航unknown保留现场，发送未执行；visible/opened/saved、contacts/greetings与两类跳过均0，库仍1/1/1/1，最终messages。证据`data/acceptance/20261205-200942-manual-batch-19a90f`，183既有测试与5临时方法通过；未重试导航、不调用LLM、不宣称整体工作流通过，详见实施计划。

2026-12-05 20:00按用户授权完成正式库备份与校准：jobs/discoveries/conversations/messages从1/2/1/20变为1/1/1/1，删除19条未确认unknown观察（12image/7text）和1条重复发现，保留唯一verified outbound与最早发现。删除ID/数量/原因及备份路径通过records事务写入审计，operation_records逐字段不变、冷却未改，SQLite integrity_check=ok。save_conversation_start只持久化inbound/outbound，unknown/system候选不入正式消息表；本轮仅DB/代码，无手机操作或LLM调用。备份与回归证据见实施计划最新节，未扩展为整体工作流通过。

2026-12-05 19:41授权当前会话的固定招呼已实机sent/new_outbound_verified：新增outbound1、发送按钮实际点击1次，已写正式库job_completed；输入法恢复成功。正式库jobs/discoveries/conversations/messages=1/2/1/20（19条未确认候选+1条verified），unresolved=0。证据`data/acceptance/20261205-194108-fixed-current-chat-04efa6`，最终ChatRoomActivity；未处理第二职位，整体工作流仍未宣称通过。本轮183既有测试与11临时方法通过，详见实施计划。

## 来源行 223–224：## 四、命令与验证


2026-12-05 19:18当前张女士会话单条固定招呼验证：身份核验通过，输入调用后全文未出现，返回unknown/input_text_unconfirmed；发送按钮点击0、新outbound0，输入法恢复成功。正式库jobs/discoveries/conversations/messages=1/2/1/19，其中19条均已审计标记unconfirmed_view_candidate，重复发现1条保留并在决定中标注。此前新沟通事实保留，旧未发操作已安全收尾；本轮unknown保留，禁止重试。证据`data/acceptance/20261205-191814-fixed-current-chat-029173`；最终ChatRoomActivity，未宣称发送或整体工作流通过。
