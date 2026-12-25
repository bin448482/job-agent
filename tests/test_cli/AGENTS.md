# CLI 测试目录索引

2026-12-25 默认披露加入项目实现链接（离线合成）：`test_profile.py` 更新 `profile init` 未传 `--disclosure` 的逐字断言，验证默认披露包含“项目实现：https://github.com/bin448482/job-agent”且不再出现旧 `www.miidea.top`，自定义 `--disclosure` 仍原样保留、未传招呼仍不继承模板虚构示例。仅临时画像/CLI，未读取或修改本机真实画像，未操作设备或模型。

2026-12-25 Inbox `unknown_send` 核对收敛回归（离线合成）：`test_workflow.py` 新增 `TestInboxVerifyUnknownSend` 6 方法，用临时 SQLite、替身只读设备动作与合成消息视口覆盖：尾部/目标完整且 0 条未记录文本出站→原子收敛 `hr_reply`/input/send 图动作/`hr_followup`/`unread_discovery` 为 `not_performed`/dismissed、无新出站、item closed、admission 解除，且重复 verify 返回 `already_closed` 且零设备调用/零记录变更；唯一同文匹配→`performed`/`sent`/answered 并保存唯一 `new_outbound_verified` 出站；多条同文与文案不一致→保持 pending/unknown 并返回 `outbound_matches_multiple`/`outbound_text_mismatch` 且记录 verification；目标入站不可见与尾部未证明→`target_message_not_visible`/`latest_tail_not_visible` 保持 pending；身份不符→blocked 零写入。仅替身/合成数据，未实机。

2026-12-24 Inbox 显式确认清空现有草稿回归（离线合成）：`test_main.py` 新增 1 方法验证 `inbox reply --confirmed-replace-draft` 默认 False、显式 True、帮助含清空说明且 verify 拒绝该参数；`test_workflow.py` 的 `TestInboxReplyConversationScope` 新增 1 方法验证仅显式 flag 传入 `InboxReplyInput.confirmed_replace_draft`。仅参数解析与替身回复入口，未操作设备、模型或真实库。

2026-12-24 Inbox 激活筛选清除与条件恢复回归（离线合成）：`test_inbox_reconcile.py` 新增 `ReconcileFilterTests` 4 方法，验证 reconcile 激活筛选经取消控件清除、模式未知记录 `not_restored_original_mode_unknown`、模式已知显式恢复并确认、恢复失败 blocked 以及控件缺失/遮挡/清除确认失败真实原因；`test_workflow.py` 新增 1 方法验证 CLI reply 在 sent 且模式未知结果中透传 `filter_restore` 警告。仅 MagicMock 动作/临时 SQLite/合成输入，未操作设备、模型或真实库。

2026-12-24 auto review 时间格式回归（离线合成）：`test_auto.py` 新增 `test_auto_run_review_timestamps_stay_local_iso_across_rounds`，在旧 `CURRENT_TIMESTAMP` 默认值临时库上多次 `auto run` 运行级审核，验证操作/决定时间显式本地 +08:00 ISO、重复审核幂等、既有行保留且 schema 校验无混格式。仅临时库与假执行器，未实机。

2026-12-24 身份披露措辞回归（离线合成）：`test_profile.py` 扩展 `ProfileCliTests`，验证 `profile init` 未传 `--disclosure` 时使用明确独立开发、非 BOSS 官方功能的默认披露，自定义 `--disclosure` 原样保留，未传招呼仍不继承模板虚构示例。仅临时画像/CLI，未实机。

2026-12-24 Inbox supplement 回写回归（离线合成）：`test_workflow.py` 扩展/新增覆盖旧 answerable/needs_human/internal_only/指针事实在只提交新 confirmed 答案后原样保留（含 verified_at/source/source_revision）、mixed confirmed/unconfirmed、空既有 answerable、已有 fixture 的旧可答事实不降级、非法 answers 与权限/写失败回滚；仅临时合成画像/七表库，未读取真实画像、未操作设备或模型。

2026-12-24 auto 未读未完成优先级回归（离线合成）：`test_auto.py` 新增 5 方法，覆盖未读 `partial/list_coverage_unproven` 保持 `unread_pending` 同轮续跑且完成后才允许 cleanup delete、持续 partial 达到 `max_unread_retries` 后 `stopped_reason=unread_incomplete`/`halted_reason=unread_retry_exhausted` 停机且不执行 cleanup/new_jobs、partial 各原因与 blocked 均保持优先并有界停机、`partial/list_coverage_unproven` 分类为无副作用 partial、`auto run` 未读未完成以 status=halted/退出码 1 且 JSON/journal 记录 `unread_incomplete`/`unread_retries`；既有 `unread_budget_exhausted` 同轮续跑与只读 cleanup dry-run 断言保留。使用假执行器/临时库，未实机。

2026-12-23 Inbox 会话级回复入口扩展回归（离线合成）：`test_workflow.py` 的 `TestInboxReplyConversationScope` 扩展为 5 个场景（answered/superseded/无 followup 待办 × 旧消息键/会话键入口），验证均可回退或直接解析目标会话并调用回复入口、`followup_ids=()`。另在 `test_database.py` 新增 1 方法验证 `recorded_outbound_messages` 返回同会话全部出站记录并排除入站/他会话。使用临时七表库与替身设备，未实机。

2026-12-22 Inbox 会话级回复 CLI 回归（离线合成）：`test_workflow.py` 新增 `TestInboxReplyConversationScope` 1 方法，验证待办已关闭且使用历史消息键时 `inbox reply` 仍回退解析所属会话并调用会话级回复入口（`followup_ids=()`），不再误报 `inbox_followup_unavailable`。使用临时七表库、替身设备/动作与单行输出断言，未实机复验。

2026-12-23 Inbox unknown_action 核对与未读终态回归（离线合成）：`test_workflow.py` 新增 `TestInboxVerifyUnknownAction` 3 方法，覆盖 status=reconcile 的 unread_wechat_entry 在 requested/done 下只读收敛三项记录、证据不足保持 pending/action_not_proven、真实 hr_followup_reply 预占仍在设备前返回 hr_followup_reply_unresolved；`test_inbox_reconcile.py` 新增 2 方法覆盖 wechat/phone 正式 reconcile（含重复收敛幂等、旧 operation 已关闭仍可收敛 executable→not_performed）；`test_auto.py` 扩展预收敛触发覆盖 unread_wechat_entry。仅临时库/替身设备，未实机复验。

2026-12-17 auto 干净暂停分类回归（离线合成）：`test_auto.py` 新增 3 方法，验证无未知计数的未读 paused、新职位 paused（`effect_may_have_occurred=False`）、清理 stopped 归 partial 不隔离，带副作用标记/缺标记/unknown 计数仍隔离；新职位 partial 本轮不重复派发且步骤记录 `result_reason`。既有预算续跑与 unknown 隔离用例保持。仅替身/临时库，未实机复验。

2026-12-16 未读无总时效回归（离线合成）：`test_auto.py` 扩展/新增覆盖未读与未读前置 reconcile 命令 `--max-seconds 0`、无子进程硬超时、`RunContext(max_seconds=None)` 无限预算；`test_workflow.py` 扩展 `TestUnreadActionAuthorizations._invoke` 并新增 1 方法，验证未读 CLI `--max-seconds 0` 将批次预算转为 None、负数仍返回 2；`test_inbox_reconcile.py` 新增 1 方法验证 `timeout_s=None` 批量无总时效且单目标取证仍 90 秒；回放门禁另行执行。仅临时库/替身，不访问设备或模型；未实机复验。

2026-12-15 自动收敛与预算续跑回归（离线合成）：`test_auto.py` 新增 5 方法，覆盖 `auto run` 只读 reconcile 命令有界 180 秒与摘要、preflight 仅对 `reconcile/unread_resume` 触发、`_run_command` 先预收敛再启动 supervisor、未读 `unread_budget_exhausted` 无 unknown 计数/未决图动作时分类为可续跑 `partial` 且 supervisor 同轮续跑、带 `*_unknown` 计数或 `action_counts.pending` 仍隔离；`test_inbox_reconcile.py` 新增 `ReconcileBatchTests` 1 方法，用屏障证明批量 reconcile 先串行取证再有界并行 XML 判定并保持输入顺序。共新增 6 方法，仅临时库/替身/线程屏障，不访问设备或模型；全量结果见提交说明。

2026-12-13 夜间模式范围修正：`auto run` 夜间（默认 22:00–08:00）只清零新职位额度，未读回复与清理仍按原优先级执行；新增 `_night_state` 纯函数与 1 个测试方法，验证夜间未读、清理状态不变且仅新职位额度为 0，白天额度保持。未新增文件，临时七表库合成验证，不访问设备。

2026-12-11 cleanup 计数回归：`test_workflow.py` 新增 1 方法，直接调用 `cleanup._finalize` 验证终态按本 operation 的决定行回填 `action_count`/`decisions_count`，不再保持 0/0。

2026-12-11 删除运行监控专属参数解析用例、监控夹具和停止哨兵/日志失败用例；候选删除及 unknown 停止改为直接断言动作次数、计数和审计，既有 new-jobs 路由方法扩展为 4 个参数场景，覆盖操作 ID 生成/保留、锁释放、设备忙/锁错误的 blocked 返回、单行 JSON、静默 stderr 和业务退出码；profile 合成调用使用现有业务参数。

2026-12-11 `test_workflow.py` 新增 1 个恢复字段投影方法（1 场景），验证 blocked 结果保留恢复阶段/稳定触发原因/次数且不泄露图内正文/路径；扩展既有 sent、not_found 与异常结果方法，验证恢复字段默认 null/null/0。仅合成 CLI，不操作实机或真实模型。

2026-12-11 `inbox dismiss` 新增 `--followup-id N` 精确关闭（离线实施，未实机）：同会话多条 pending 待办绑同一入站时，Inbox item 只投影最新一条，无法用 item 关闭较早的一条。现在 `--followup-id` 走新增只读查询 `database.queries.pending_followup_target`（要求 `hr_followup`/`message`/`pending`），item 与 followup_id 必须且只能给出一个，否则返回 `inbox_dismiss_target_invalid`（退出码 2）；目标非 pending 返回 `inbox_followup_unavailable`（1）。`show` 改为显式要求 item（`inbox_item_required`）。关闭仍走 `resolve_hr_followup` 审计与 operation 终态，不批量、不跨会话。新增 2 个 CLI 测试方法（参数解析、只带 followup_id 关闭且同会话另一条保持 pending）；CLI 112 方法、全量 609 方法（1 既有 skip）、数据库 6 方法通过，`git diff --check` 无错。未实机操作设备，未改业务判定。

2026-12-11 `test_main.py` 新增 Inbox dismiss `--note` 参数解析及 `--reason` 兼容检查。

本目录使用标准库 unittest 和合成输入维护 CLI 参数、路由、输出与业务装配合同。

2026-12-23 Inbox 显式未发出收敛 CLI 回归（离线合成）：`test_workflow.py` 新增 `TestInboxReconcileReplyCLI` 2 方法，验证缺少 `--confirmed-not-sent` 时在设备/库写入前返回 `inbox_reconcile_reply_confirmation_required`（退出 2），以及带 `--decision-id`/`--confirmed-not-sent` 的正式 CLI 经只读核对收敛 unknown `hr_followup_reply` 为 `not_performed`/`confirmed_not_sent` 并保存确认时输入框残留草稿哈希后，同一会话 `inbox reply` 重试不再被未决阻断。使用临时七表库、替身设备与动作，未实机复验。

- `__init__.py`：声明测试包。
- `_runner.py`：提供统一 CLI 调用辅助。
- `test_main.py`：参数解析与主入口。
- `test_doctor.py`：环境检查命令；本地 promptfoo 安装夹具同时提供 POSIX/Windows 命令名，不调用可执行文件。
- `test_query.py`：查询命令。
- `test_auto.py`：只读 `auto plan` 的参数、优先级与纯策略合同；并覆盖 supervisor 离线循环的 unknown 隔离/只读、设备断开、冷却等待、隔离动作跳过、预算续跑同轮再触发、未读非完成结果（含 `list_coverage_unproven`）保持优先/有界重试/`unread_incomplete` halted 停机，以及 `auto run` 的结果归类（含 `unread_budget_exhausted`、`list_coverage_unproven`）、夜间窗口、CLI 命令构造、`--max-seconds 0` 无总时效的未读与 reconcile 命令/无子进程硬超时、preflight 触发与 halted/journal 审计。使用临时七表库、替身和显式设备状态，不访问设备。
- `test_inbox_reconcile.py`：`inbox reconcile` 的顶部 resume 状态分类（executable/requested/done/系统行）、discovery/graph_action/followup 单事务收敛，以及批量串行取证/并行 XML 判定/顺序保持；使用临时七表库、替身与线程屏障，不访问设备。
- `test_workflow.py`：工作流命令、清理候选与删除批次合成场景。会话身份按公司+联系人，无公司时依次联系人+职位、联系人+列表预览 SHA-256；审计与动作调用断言共用该身份。`unread-reply` 覆盖目标模式图调用、授权透传、actions 输出摘要及未知会话键映射 `not_found`；未读授权用例覆盖 `--max-seconds 0` 无总时效与负数拒绝。`TestInboxSupplement` 覆盖 supplement 回写只更新本次 answers 项、保留旧 answerable/needs_human/internal_only/指针事实，mixed confirmed/unconfirmed、空既有 answerable 与非法/权限/写失败回滚。
- `test_integration.py`：CLI 集成合同。
- `test_profile.py`：`profile init/import/apply/render/pending` 合成全链路、CLI 确认事实到 HR LLM 请求的端到端投影、`--profile` 路由与未读批次 `pending_fact_questions` 提示；夹具只用合成画像/库和假传输（临时目录在忽略的 `data/` 下）。
- `test_new_jobs_evidence.py`：新职位批次证据输出。
- `AGENTS.md`：目录索引。
- `CLAUDE.md`：转引本文件。

验证入口为仓库根目录 `python -m unittest discover -s tests/test_cli -v`。合成验证不代替实机验收；工作流新增可执行检查按根目录约定仅留在本机忽略目录。增删或移动文件时同步本索引和 `tests/AGENTS.md`。
