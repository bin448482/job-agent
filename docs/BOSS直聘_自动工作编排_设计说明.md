# 自动工作编排

`auto plan` 根据本机业务库和设备状态给出只读下一步建议；`auto run` 手动启动一次 supervisor，串行调用现有未读、新职位和清理工作流。

```mermaid
flowchart TD
    PLAN[auto plan 读取状态] --> PLAN_DEVICE{设备可用}
    PLAN_DEVICE -->|否| PLAN_RESULT[只输出停止建议，不执行]
    PLAN_DEVICE -->|是| PRIORITY{未读优先，其次职位，再清理}
    PRIORITY --> PLAN_RESULT[只输出建议，不执行]
    RUN[auto run 启动] --> RECONCILE[只读核对顶部入口 reconcile 待办]
    RECONCILE --> REPLY_RECONCILE[只读自动收敛 unknown 人工回复 auto-verify-sent]
    REPLY_RECONCILE --> DEVICE{设备在线}
    DEVICE -->|否| STOP[停止运行]
    DEVICE -->|是| NIGHT{是否处于夜间}
    NIGHT -->|是| SELECT_NIGHT{未读或清理待处理}
    NIGHT -->|否| SELECT{选择下一项}
    SELECT_NIGHT -->|有未读| UNREAD[运行未读工作流]
    SELECT_NIGHT -->|无未读但清理待处理| CLEAN[运行清理工作流]
    SELECT_NIGHT -->|都没有| IDLE[空闲或结束]
    SELECT -->|未读| UNREAD
    SELECT -->|新职位| JOBS[运行新职位工作流]
    SELECT -->|清理| CLEAN
    SELECT -->|无任务| IDLE
    UNREAD --> UNREAD_STATE{未读结果分类}
    UNREAD_STATE -->|completed| RESULT{结果含 unknown 或未核实副作用}
    UNREAD_STATE -->|A 可重试未完成| RETRY[保持未读优先并有界重试]
    UNREAD_STATE -->|B 意图/人工判断| REVIEW_STOP[写待审核并 needs_user 非静默停机]
    UNREAD_STATE -->|C 需用户确认| REVIEW_STOP
    RETRY -->|重试耗尽| REVIEW_STOP
    RETRY -->|本轮继续| NIGHT
    JOBS --> RESULT
    CLEAN --> RESULT
    RESULT -->|是| QUARANTINE[隔离对应动作并切换只读]
    QUARANTINE --> DRY[仅允许 cleanup dry-run]
    RESULT -->|否| NIGHT
```

## RECONCILE 内部并行说明（新增图，原流程图保留）

```mermaid
flowchart TD
    ENTRY[auto run 未读前置阶段] --> CAPTURE[串行取证：逐条打开目标会话、保存 XML、返回列表]
    CAPTURE --> FANOUT{按目标 XML 分发判定}
    FANOUT --> JUDGE_A[纯本地规则 XML 判定]
    FANOUT --> JUDGE_B[纯本地规则 XML 判定]
    FANOUT --> JUDGE_MORE[其他 XML 判定，线程池最多并行 4 项]
    JUDGE_A --> JOIN[保序汇合：按输入顺序收集结果]
    JUDGE_B --> JOIN
    JUDGE_MORE --> JOIN
    JOIN --> WRITEBACK[串行写回本地记录]
    WRITEBACK --> RESUME[返回原流程图，继续设备检查与未读调度]
```

- 并行只发生在 reconcile 内部的 XML 判定阶段；该阶段只用本地规则，不访问设备、数据库或 LLM。
- 目标会话取证逐条串行进行；判定结果按输入顺序汇合，再串行写回本地记录。
- XML 判定完成的先后顺序不会改变写回顺序。
- 此处 reconcile 用于只读核对并收敛顶部入口 unknown（unread_resume 及 wechat/phone 入口/确认），不发送消息、不删除会话；核对结果会更新 graph_action/followup/discovery 记录。`auto run` 检测到任一顶部入口 `reconcile` 待办即运行该前置阶段；证据不足时仍保持 pending 并留下可操作原因，未读 admission 继续保守暂停，不重放副作用。
- 随后若存在 `hr_followup_reply` unknown（人工回复预占），`auto run` 还会调用 `inbox reconcile-reply --all --auto-verify-sent --serial SERIAL --max-seconds 0`（只读、无子进程硬超时；每个设备动作仍使用有限超时，不传 inf）自动收敛已明确送达/已读的唯一哈希匹配回复；只有身份/本地历史锚点/顺序/唯一原文哈希/明确送达状态/唯一未记录出站全部满足才收敛 `auto_verified_sent`，失败保持 unknown 零写并继续其它项；摘要写入 `reply_unknown_preflight` 与 journal，失败或仍有未收敛项只报告、不阻塞 supervisor 与普通流程，也不自动执行 `confirmed_not_sent`。
- 自动层的未读、新职位、清理工作流仍按优先级顺序调度；图中的扇出只表示 reconcile 内部判定并行，不表示多个工作流并行运行。

夜间策略只暂停新职位；设备掉线停止运行。未读没有整批总时限，新职位和清理受各自超时约束。

```powershell
python -m cli auto plan --serial SERIAL
python -m cli auto run --serial SERIAL
python -m cli auto run --serial SERIAL --dry-run
```

调度优先级为未读消息、新职位、清理、空闲。计划命令不执行任务；运行命令可能回复、发送招呼或删除手机端会话，并继承各工作流的默认授权与限制。`--dry-run` 强制只读。夜间策略会暂停新职位，未读与清理仍按调度规则处理。

设备掉线会停止运行。若某个工作流返回 unknown 或可能已产生但未核实的副作用，supervisor 会隔离该动作并切换只读；后续只允许运行 `cleanup --dry-run`，不会执行 `cleanup --delete` 或 `new_jobs`。unknown 隔离与不重放合同不变，但不再静默：输出与 journal 以 `needs_user.kind=unknown_quarantine`、`stopped_reason=unknown_quarantine`（未与其他停机原因合并时）提示用户只读核对，并把待核对项写入 Inbox 待审核；`device_disconnected` 同样以 `needs_user.category=device` 非静默停机。只读计划不会自动收敛未知结果；正式运行前 supervisor 可对特定旧未决项做只读核对。未读任务没有整批总时限，也没有子进程硬超时；新职位与清理仍受工作流超时限制。

未读非 completed 结果由 `workflows/unread_classification.py` 的纯函数与常量分类（`cli/commands/auto.py` 与 `workflows/auto_supervisor.py` 共用），只依赖脱敏结果状态/原因码：

- **A（系统/执行问题，可同轮有界重试）**：`list_coverage_unproven`、`list_scroll_no_progress`、`unread_budget_exhausted`、前台/导航/识页/筛选恢复失败、视觉帧/审核记录/证据/恢复失败、确定无副作用的 `*_not_performed`、本地记录/台账写入失败、`reservation_active`、设备底层错误码 `timeout`/`adb_unavailable`/`command_failed`/`invalid_output` 以及 `blocked/device_busy`。默认 `max_unread_retries=2`（首次失败后最多再试 2 次）；`blocked/device_busy` 重试前做有界指数退避（上限 30 秒）避免空转。**任何 A 重试耗尽都转 `needs_user`（`kind=retry_exhausted`，带 `category=A`、`retries` 与 `review_ids`）非静默停机，不再只有静默 `unread_incomplete`**；为兼容保留 `stopped_reason=unread_incomplete`、`unread_incomplete=true`、`unread_retries`，同时 `review_required=true` 且退出码 1。
- **B（意图识别/人工判断，不重试）**：`identity_mismatch`/`identity_unavailable`/`identity_ambiguous`、`conversation_identity_*`、`candidate_identity_unavailable`、`reply_target_mismatch`、`pending_target_unavailable`、`unresolved_discovery_requires_reconciliation`、`unread_items_pending`、`rejected_delete_skipped`、采集 `no_inbound_evidence`/`duplicate_message_identity` 等。B 类使当前未读返回非 completed 时不重试，写待审核并 `stopped_reason=review_required` 非静默停机；工作流内部可判断的 B 项会记录持久 Inbox 待审核并继续扫描同批其他会话。
- **C（不确定/需用户确认，不重试）**：视觉/筛选 `*_not_confirmed`、`*_undetermined`、非预期弹窗、`hr_decision_unavailable`/`hr_response_mode_invalid`、`reply_text_unavailable`/`reply_input_review_hold`、可能已输入/发送但需核对的 `reply_input_unknown`/`reply_send_unknown`/`reply_already_reserved`、`rejected_delete_*` 待核对/未授权、`conversation_limit_reached`、`preexisting_filter_scope_limited`、`reply_authorization_missing`，以及配置/前置失败（`failed/preflight_failed`、`profile_invalid`、`database_unavailable`、`database_schema_invalid`、`workflow_setup_failed`、`serial_required`、`settings_invalid` 等；这些不再误当业务 unknown 隔离）。启动/进入应用后的暂态未知页由 B0 动作层在单动作预算内有界重读，识别成功后不再产生 `unsupported_page` C 类审核；持续到预算耗尽仍 unknown、登录页、真实弹窗或非 BOSS 前台导致的 `unsupported_page` 仍归 C 停待审核，不重试、不自动放行。未列出的原因默认归 C，需用户审核后停，不擅自重试或静默完成。
- **unknown（结果未知/可能副作用）**：`*_unknown` 计数 >0、`action_counts.pending/unknown>0`、`status=unknown` 与非配置类 `failed`（含未捕获 `graph_execution_failed`）仍保守隔离、切只读且不重放；同时输出 `needs_user.kind=unknown_quarantine`。**device**：`device_disconnected/device_offline/device_unauthorized` 直接非静默停机并给出 `needs_user.kind=device_disconnected`。

所有需要用户的停机都不执行 `cleanup --delete` 或 `new_jobs`；`review_pending`（pending 的 `unread_review` 审核项数 >0）时 `plan_next` 返回 `idle/review_pending`，supervisor 以 `stopped_reason=review_required` 停在批次边界，等待用户处理后再续跑（只读 `read_only` 的 cleanup dry-run 保护边界保留）。运行级停机（A 耗尽、B/C、unknown；设备断开只做即时提示）由 `auto run` 幂等写入持久 `unread_review` 决策记录（不新增表/列），由 `inbox list --needs-review`/`inbox show review:<id>` 查看，并可通过 `inbox dismiss review:<id> --note ...` 在用户明确确认后关闭并保留审计。`auto-review-*` 审核操作的 `operation_records.started_at`/`ended_at`/`created_at` 及对应 `unread_review` 决定时间均显式写入本地 +08:00 ISO，不依赖旧库默认值，避免新记录与既有本地 ISO 行混格式导致 `doctor check` 的 `database.schema` 失败。

`auto run` 保持单行 JSON stdout 合同，**不阻塞 stdin/TTY 现场提问**。输出与 journal 在原有字段外新增稳定脱敏字段：`reply_unknown_preflight`（`status`/`reason`/`counts`/`remaining`/`ran`，无目标时 `skipped/no_unknown_manual_replies`）、`needs_user`（`required`、`category`、`kind`、`reason`、`options`、`review_ids`、`review_count`，无需求时为 `null`）、`review_required`、`pending_reviews`、`pending_review_count`、`stopped_reason` 等；`status=halted` 且退出码 1（`quarantined`/`unread_incomplete`/`review_required`/`needs_user` 任一为真）。`needs_user.options` 是稳定建议代码（如 `rerun_auto_run`、`inbox_list_needs_review`、`inbox_dismiss_review`、`inbox_verify`、`inbox_reconcile`、`doctor_check`、`reconnect_device`）。交互闭环由上层 agent/bot 读取 JSON 与 Inbox 待审核项后向用户白话解释、提问，等用户选择后再调用关闭/核对命令并重跑 `auto run`；不输出聊天正文、真实身份、证据绝对路径或原始日志。未读结果保留 `partial/list_coverage_unproven` 的真实语义，并额外暴露脱敏 `coverage_unproven`/`observed_viewports`；`unread_remaining` 在无法读取设备时仍为 `null`，不把未证明的列表覆盖改写为完整。`auto run` 已有真机现场运行记录；确定性验收以合成合同测试覆盖调度、未读 A/B/C/unknown/device 分类、重试耗尽停机与 reconcile 预收敛等合同。真实未读结果与具体页面状态只作现场观察，不列为可排期必达验收条件；当前验收状态（含 R3 正式评估未达门槛并按用户 2026-12-25 决定记录豁免、R4 设备层完成、CI 云端待确认）见 [测试验收体系说明](job-agent_测试验收体系_说明.md)。执行前应查看各工作流页面，特别是默认开启的未读五类授权动作，以及清理的删除边界。
