# cli 模块索引

2026-12-30 Inbox 自动只读已送达收敛（离线实施，未实机）：`python -m cli inbox reconcile-reply ITEM --decision-id N --serial SERIAL --auto-verify-sent` 与批量 `python -m cli inbox reconcile-reply --all --serial SERIAL --auto-verify-sent`（自动单条/批量均可用 `--max-seconds 0`；无限总预算下每个设备动作仍传有限 90 秒超时，绝不传 inf）接入自动只读核对：不要求用户确认、不发送/不点击/不重放，仅在身份/本地历史锚点/顺序通过、新增后缀恰好一条未记录原文哈希匹配出站且页面明确送达/已读时收敛 `auto_verified_sent`，失败保持 unknown 零写并返回稳定原因、批量逐项继续；原 `--confirmed-not-sent`/`--confirmed-sent` 互斥二选一及单条 `--decision-id` 合同保持兼容，显式模式拒绝 `--all`，自动模式与显式模式互斥；成功输出 `status=auto_verified_sent`/`counts.auto_verified_sent`，重复单条返回 `already_closed` 零设备读取。`auto run` 在顶部入口 reconcile 预检后新增只读 `inbox reconcile-reply --all --auto-verify-sent --max-seconds 0` 预检（无子进程硬超时），摘要写入 `reply_unknown_preflight`/journal；`--max-seconds 0` 只表示整批总预算无限，CLI 为每个设备动作使用有限 90 秒超时，不向动作/设备层传 inf；批量 `return_to` 的 `BossActionError` 被捕获为当前目标 blocked 并继续，预算耗尽逐项报告剩余目标；失败或仍未收敛只报告、不阻塞 supervisor 与普通流程。`inbox reply` 发送后 fresh reread 失败时可用 `send_text` 已核验最终 XML 兜底记 sent。仅合成/临时 SQLite/XML 验证。

2026-12-27 `unread-reply` 显式目标 holding 恢复扩展（离线实施，未实机）：命令行参数、预检/设备锁/脱敏输出不变；显式 `--conversation <conversation_key|item_id>` 除 pending 纯附件/联系方式待办外，也可安全恢复“待办仅被旧 holding 出站对账误结案 answered”与“确认文本被旧租约复用写成假 performed/new_outbound_verified”的 matched 会话：先原子清理假记录/重开待办，再按新作用域租约真实输入发送固定确认句并只收敛一次，已真实完成的顶部动作不重做；非显式、正常真实回复、未决 unknown/人工已答或结构化拒绝保持原已答/拒绝路径。仅合成验证。

2026-12-27 `unread-reply` 显式目标 holding 恢复（离线实施，未实机）：参数与预检/设备锁/输出脱敏合同不变；`unread-reply --conversation <conversation_key|item_id>` 在显式目标遇到旧版 matched 附件/联系方式 holding 且仍有 pending 纯原因 `hr_followup` 时，由图表按新恢复条件绕过 already_answered 执行顶部动作（含内嵌附件请求唯一同意）并发送一次固定确认句，保留旧 holding 与新确认出站审计并关闭待办；重复运行、非显式目标、混合原因/非 matched 或其它不满足条件保持原行为。仅合成 XML/临时 SQLite/替身验证。

2026-12-27 新职位岗位方向过滤输出（离线实施，未实机）：`new-jobs` 读取本机画像并传入 `run_new_job_batch(profile=...)`，在打开/开聊/发送前按岗位方向匹配过滤列表卡片与详情，明确 mismatch/uncertain 记 `job_role_filter` 跳过并返回列表，不产生 unknown；单行 JSON 新增 `skipped_role_mismatch`/`skipped_role_uncertain` 计数，只给 matched 偏好岗位发送首页版固定招呼，参数、退出码、脱敏与既有去重/恢复合同不变。

2026-12-27 新职位重复会话跳过输出（离线实施，未实机）：`new-jobs` 输出新增 `skipped_duplicate` 计数（同时计入 `duplicates_skipped`），重复会话职位在打开/开聊/发送前记 `job_duplicate` 跳过，不重复发送、不产生新 unknown；既有 `send_text=unknown` 重复职位原记录/审核项保留不重放并跳过继续其它职位。参数、单行 JSON 脱敏、serial 设备锁与退出码合同不变。

2026-12-26 新职位不匹配建议层跳过与遗留 unknown 自动恢复（离线实施，未实机）：`python -m cli workflow new-jobs --serial SERIAL [--max-seconds N] [--manual] [--evidence-dir DIR]` 参数不变，入口自动先对遗留 unknown `conversation_start` 做只读身份/冲突校验与现场核对，安全关闭唯一不匹配建议层后原子收敛并跳过该职位，同批可继续下一职位；恢复失败/证据不足/页面或身份不符/弹窗缺失或歧义/关闭未证实保持 unknown 零写库不重放、不全局暂停，列表扫描按待核对跳过该职位后继续其他职位（设备非 READY/读状态失败仍 `skipped/device_*`）。单行 JSON 结果新增 `skipped_mismatch`/`recovered_conversation_start` 计数；旧参数拒绝、授权来源、serial 设备锁、退出码与脱敏合同不变。

2026-12-30 Inbox `reconcile-reply --confirmed-sent` 本地历史锚点增量核对（离线实施，未实机）：`inbox.py` 接线与显式二选一输出合同不变；已发送模式只读打开目标会话并滚动到聊天底部，从最新文本气泡向上逐条与本地 `hr_messages` 已保存历史比对：本地没有的文本消息记入新增后缀，遇到第一条本地已有锚点即停止，锚点以上旧历史不再扫描；卡片/日期/送达等非消息上下文不作为连续拼接条件，不依赖固定滑动距离/步长/次数，滚动只用于移动视口，按实际消息内容、锚点与页面边界/预算推进或停止。核对要求会话身份匹配、目标 HR 入站存在于本地历史/证据且不晚于锚点、锚点之后到最底部的新增后缀中恰好一条未记录文本出站的原始正文 UTF-8 SHA-256 与 unknown 决定的 `reply_sha256` 精确一致且位于目标入站之后；无锚点/目标缺失或重复或内容不符/多候选/哈希不符/顺序或锚点冲突/预算耗尽/身份异常均保持 blocked 与 unknown 零写库，不发送、点击、输入或重放；成功跨 operation 单事务收敛为 `performed`/`sent`（`resolution=confirmed_sent`），保存唯一 `new_outbound_verified` 出站并结清 pending 待办，重复执行返回 `already_closed` 且零设备读取。 仅合成/临时 SQLite/XML 验证。

2026-12-25 Inbox `unknown_send` 只读收敛（离线实施，未实机）：`inbox verify`/`inbox.py` 按目标入站后完整只读证据自动收敛 `unknown_send`（0 条未记录文本出站且尾部/目标完整→not_performed/未决关闭并解除 discovery admission；唯一同文匹配→performed/answered 并保存唯一出站；多匹配/文案不一致/目标不可见/尾部未证明/身份不符保持 pending/blocked 并返回准确原因），重复 verify 幂等返回 `already_closed`，不重放发送、不改无关未决、输出脱敏；合成/临时 SQLite 验证，未实机。

chat-shortcut 的 --action confirm-resume/confirm-wechat/confirm-phone 在当前预览确认框内点击一次。2026-12-24 Inbox 显式确认清空现有草稿（离线实施，未实机）：`inbox reply` 新增默认关闭的 `--confirmed-replace-draft`，仅用户明确确认输入框现有草稿非本人留下/同意清空时开启；透传 `InboxReplyInput.confirmed_replace_draft`，其余命令/默认行为与脱敏输出不变，不与环境变量或自动推断联动。2026-12-24 Inbox 筛选恢复（离线实施，未实机）：`inbox verify/reply/reconcile/reconcile-reply` 单条结果透传 `filter_restore`（含 `not_restored_original_mode_unknown`、已 sent 恢复失败的 `failed` 警告），验证审计可记录非默认值；无新参数或 schema。

## 目录职责

`cli/` 是 job-agent 的命令行接口模块，提供本地开发和测试的 CLI 工具。

## 文件结构

- `__init__.py`: 导出主函数 `main()`
- `__main__.py`: 支持 `python -m cli` 的入口点
- `main.py`: 命令路由和参数解析（argparse）
- `main.py` 在应用工作流默认值前后保留授权开关来源快照，透传 `user_explicit`、`policy_default` 或 `none`；不改变开关默认值与动作执行语义。
- `_output.py`: 共享的单行 JSON 输出 helper，统一 doctor/query 之外工作流命令的序列化与退出码
- `AGENTS.md`：本模块职责、文件索引与当前命令合同。
- `CLAUDE.md`：仅通过 @AGENTS.md 转引本指南。
- `commands/`: 子命令实现模块
  - `__init__.py`: 导出 doctor、query 和通用 workflow 处理器
  - `doctor.py`: 诊断工具（ADB、数据库、工作流）
  - `query.py`: 数据查询工具
  - `inbox.py`: 纯本地消息 Inbox 清单、正文详情、待办关闭、补充问题导出与已确认答案回写，以及设备 `verify/reply/reconcile`；补充复用 `llm.resume_data`，verify 支持顶部入口 unknown_action 与 `unknown_send` 只读核对收敛，reconcile 只读核对顶部入口 unknown 并原子收敛 graph_action/followup/discovery；不调用模型
  - `profile.py`: 纯本地画像 `init/import/apply/render/pending`；复用模板、`apply_resume_data`、`render_resume_html` 与 inbox 问题生成，不复制第二份回写逻辑
  - `workflow.py`: 路由工作流，预生成并注入 operation_id，在 serial 设备锁内执行业务调用，保留单行 JSON 和退出码
  - `_workflow_support.py`: 未读工作流 CLI 共用的启动预检（`run_shared_preflight`，含配置/画像/提示词/隐私预检与合成探针）与既有 SQLite 健康校验（`check_existing_database`，quick_check + 七表完整性），供 `unread_messages.py`/`unread_reply.py` 复用
  - `new_jobs.py`: BOSS 新职位批次专用 CLI，读取本机画像招呼覆盖（缺失时用默认句）并把画像及本机可选偏好传入岗位方向过滤，不校验 LLM 配置；把 `Settings` 与 `--evidence-dir` 透传给工作流，用于“沟通入口缺失”时的截图审核（仅判定职位已关闭才跳过）与遗留 unknown `conversation_start` 尽力现场核对恢复（失败保留 unknown 并在扫描时跳过该职位，不阻塞其它职位）；输出含 `skipped_mismatch`/`skipped_duplicate`/`skipped_role_mismatch`/`skipped_role_uncertain`/`recovered_conversation_start`
  - `unread_messages.py`: 未读工作流共享预检/profile 加载、既有数据库校验、设备资源构造与单行 JSON 输出
  - `unread_reply.py`: 单会话目标入口，校验参数/预检与既有数据库后构建设备，调用 `workflows.boss.unread_graph.run_unread_graph(target_conversation=...)`；`ctx` 按关键字传递，图启动异常只输出异常类名；不筛选/扫描列表/补读完整历史，当前视口无 HR 文本入站时向上有界滚动到最近入站视口并以重算键为目标；默认执行 resume/wechat/phone/reply 与拒绝删除；对应 `--no-authorize-*` 关闭，输出脱敏 `actions` 摘要及 `sent|no_reply|not_found|blocked|unknown`
  - `chat_shortcut.py`: 当前聊天顶部入口单次点击/取消预览，校验参数后构建设备，输出单行脱敏 JSON
  - `cleanup.py`: 消息清理入口，`--dry-run` 构建设备执行只读扫描，`--delete` 打开既有业务库执行正式删除批次；二者互斥、缺省 `mode_required`
  - `market.py`: `market analyze` 只读选取已存在岗位库，读取画像 answerable 事实，调用受限抽取与纯函数聚合，并将 Markdown、自包含 HTML（内联 SVG 图表）和 JSONL/JSON 运行产物写入本机忽略目录；不写业务库、不创建设备
  - `auto.py`: `auto plan` 只读计算下一步动作；`auto run` 手动启动一次 supervisor，串行调用现有工作流并在 unknown 后隔离/切只读；进入未读前在顶部入口 reconcile 预检后，若存在 unknown `hr_followup_reply` 则调用 `inbox reconcile-reply --all --auto-verify-sent --max-seconds 0`（无子进程硬超时）只读尝试自动收敛，摘要写入 `reply_unknown_preflight`/journal，失败不阻塞 supervisor；按 `workflows/unread_classification.py` 分类未读非完成结果，输出 `needs_user`/`review_required`/`pending_reviews` 并把运行级停机幂等写入持久 `unread_review` 审核项（不阻塞 stdin/TTY）；不复制工作流业务逻辑
  - `AGENTS.md`: 子命令目录索引与公共约束
  - `CLAUDE.md`: 仅通过 `@AGENTS.md` 转引子命令指南

## 命令接口

`python -m cli market analyze [--db PATH] [--profile PATH] [--title-contains TEXT ...] [--platform boss|liepin] [--since ISO] [--until ISO] [--location-contains TEXT] [--max-jobs N] [--out DIR] [--refresh-extractions] [--refresh-profile-map] [--probe-llm] [--html-style agent|model|default]` 分析已采集职位池，标题参数可重复。命令读取 `.env` Settings 并校验 LLM 配置，默认不探针；画像仅投影 answerable 事实。数据库以只读方式打开，缺库不创建。0 条或 2–19 条返回 `insufficient_sample`，1 条输出单 JD 报告，20 条及以上生成市场报告。市场报告固定同时输出 Markdown 与同名单文件 HTML（节次同为 0–8），stdout 以 `report_html` 给出 HTML 路径，单 JD 模式为 `null`；两份报告路径都须通过 `git check-ignore`。HTML 默认用程序模板确定性生成（`--html-style default`）：analyze 直接写出 HTML 并以 `report_html` 返回路径，`html_brief`/`html_target` 为 null，不调用页面模型；显式 `--html-style agent` 才交外部 agent 生成：analyze 只写 Markdown、`*.brief.json` 统计摘要与 `html_target` 目标路径；agent 按 `llm/prompts/market_html/system.md` 写入页面后运行 `python -m cli market html-verify --brief PATH --html PATH` 校验（页面形状、禁用标签、外链、标签闭合、必需章节与摘要数字），通过才算完成。`--html-style model` 仍由 CLI 流式调用模型，失败或校验不过回退程序模板并以 `html_style`（`model`/`default`/`fallback`）与 `html_style_error` 披露。报告第 0 节披露抽取成功/失败数、唯一错误码和占比分母，并标注画像映射来源、profile revision 与词表版本；失败 JD 不计入需求计数，趋势仅统计成功抽取。stdout 为单行 JSON，增加 `profile_map_source`、`profile_revision`、`taxonomy_version`，不含 JD 正文、联系人或画像事实。报告写入 Git 忽略路径，抽取缓存及 `data/market/cache/profile_tags.jsonl` 画像映射缓存与本次运行 JSONL/JSON 位于 `data/market/`；`--refresh-extractions` 与 `--refresh-profile-map` 分别刷新对应缓存。退出码 0 表示报告成功，2 表示参数/配置错误，1 表示语料、模型或写入失败。此命令不登记 operation、不操作设备、不写业务库或画像。

`python -m cli inbox supplement [--item ITEM] [--format text|json] [--profile PATH] [--answers-file PATH] [--resume-json PATH]` 只读打开既有库并设为 `query_only`，按 pending followup 导出 `supplement_questions` 问题；给定 item 精确定位单条会话，省略时遍历 Inbox 既有顺序。`--answers-file` 接受 `{"answers":[{"fact_id":"...","text":"...","confirmed":true}]}`，可选 `topic/section/order/kind`；只有本次导出允许的事实键可回写。回写只更新本次 answers 提供的事实项：其他既有 answerable 事实保留原 handling/source/verified_at/source_revision，既有 needs_human/internal_only 与指针事实保持不变；新增 confirmed=true 写为 answerable，confirmed=false 写为 needs_human，revision 加一。回写复用 `apply_resume_data`（以 `preserved_ids` 保留未回答的旧可答项），备份画像至 git 忽略的同目录文件并原子替换，随后生成 canonical ResumeData JSON；JSON 写入失败会恢复画像。结果不含答案文本，confirmed=false 保持 `needs_human`。补充不发送消息、不改变 pending 状态，仍须显式 `inbox reply` 或 `dismiss`。该命令不创建设备、取设备锁、登记 operation 或调用 LLM。

### auto（只读调度计划）

```text
python -m cli auto plan [--serial SERIAL] [--db PATH] [--unread-pending N]
                        [--device-available auto|yes|no]
                        [--cleanup-due auto|yes|no] [--format json|text]
python -m cli auto run --serial SERIAL [--max-actions N] [--max-idle-waits N]
                       [--workflow-timeout-s N] [--unread-refresh-s N]
                       [--night-start HH:MM] [--night-end HH:MM] [--dry-run]
```

只读 `auto plan` 计算下一步建议：`unread_messages` > `new_jobs` > `cleanup` > `idle`。未读计数由调用方提供；新职位额度/冷却从既有 `workflow_decisions`/`operation_records` 计算；清理到期按最近一次 `message_cleanup` 结束时间约 24 小时判断。`--device-available=auto` 只读查询 `adb devices`，缺 `--serial` 返回 `serial_required`；`yes/no` 用于显式注入状态。数据库以只读 URI 打开，缺库返回 `db_unavailable`。stdout 为单行 JSON（含 `action`、`reason`、`next_wait_s`、`device_state` 和脱敏 `state`），不登记 operation、不取设备锁、不执行任务、不写业务库或画像。退出码 0 成功，2 参数/配置/库/设备查询错误。

`auto run` 是手动启动一次的 supervisor：按优先级串行调用现有 `unread-messages`、`new-jobs`、`cleanup` CLI；每次读取单行 JSON，子进程输出先按 UTF-8 严格解码，非法字节或 JSON 解析失败归入稳定 `unparsable_output` unknown 并隔离该动作；未知副作用（unknown 状态、`_unknown` 计数、未决图动作、新职位 `effect_may_have_occurred` 标记、清理 unknown/审计失败）隔离该动作并切只读（只继续 `cleanup --dry-run`），但以 `needs_user.kind=unknown_quarantine` 非静默提示并把待核对项写入 Inbox 待审核。未读非 completed 结果按 `workflows/unread_classification.py` 分类（auto.py 与 supervisor 共用）：A（系统/执行：`list_coverage_unproven`/`list_scroll_no_progress`/`unread_budget_exhausted`/视觉与恢复失败/确定无副作用未完成/`reservation_active`/设备底层 `timeout`/`adb_unavailable`/`command_failed`/`invalid_output`/`blocked device_busy`）保持未读优先并有界重试（`max_unread_retries` 默认 2；device_busy 重试前有界指数退避上限 30s），**重试耗尽转 `needs_user`（category=A、kind=retry_exhausted、retries）并保留 `stopped_reason=unread_incomplete`、`unread_incomplete`/`unread_retries` 兼容字段**；B（意图/人工：身份/目标歧义、`unread_items_pending`、`rejected_delete_skipped`、采集 needs_review 等）与 C（需用户确认：`*_not_confirmed`/`*_undetermined`、`hr_decision_unavailable`、`reply_*` 审核/未知、`rejected_delete_*` 待核对、范围受限、以及配置/前置失败如 `preflight_failed`/`profile_invalid`/`database_unavailable`/`settings_invalid` 等不再当 unknown）不重试，以 `stopped_reason=review_required` 非静默停机并写待审核；未列原因默认 C；device 断开/离线/未授权非静默停机并给 `needs_user.kind=device_disconnected`。新职位 unknown/failed/不确定 paused 隔离，partial 本轮不再重复派发；清理 unknown/审计失败隔离，安全 stopped 归 partial。所有需用户停机均不执行 `cleanup --delete`/`new_jobs`；存在 pending `unread_review` 审核项时 `plan_next` 返回 `idle/review_pending`（只读 cleanup dry-run 压制保留），supervisor 以 `review_required` 停在批次边界。显式传未读五类授权开关；夜间（默认 22:00–08:00）只清零新职位额度，未读回复与清理保持可用；`--dry-run` 强制只读。额度/冷却/清理到期从配置库只读读取；不新增表、不持有设备锁（工作流 CLI 各自持锁）。stdout 单行 JSON 保持单行、**不阻塞 stdin/TTY 提问**，含步骤、`stopped_reason`、隔离动作、`unread_incomplete`/`unread_retries`、`review_required`、`needs_user`（`required`/`category`/`kind`/`reason`/`options`/`review_ids`/`review_count` 或 null）、`pending_reviews`、`pending_review_count` 与是否写日志；运行级停机（A 耗尽、B/C、unknown；device 只即时提示）非 dry_run 时幂等写入 `unread_review` 决策记录；journal 写同批脱敏字段。隔离/未完成/需用户/设备断开停机时 status=halted、退出码 1，正常结束 0，参数/配置/库错误 2。真实执行器代码已实现，已有真机运行尝试，修复后的未读优先级自动调度尚未实机复验，整体仍有未验收边界。

### profile（本地画像维护）

```text
python -m cli profile init [--profile PATH] [--disclosure TEXT] [--greeting TEXT] [--keeps-contact|--no-keeps-contact] [--salary-floor-k N]
python -m cli profile import --from FILE [--format auto|markdown|resume-json] [--profile PATH] [--out PATH]
python -m cli profile apply --candidates FILE [--confirm-ids IDS|--confirm-all] [--profile PATH] [--resume-json PATH]
python -m cli profile render [--profile PATH] [--template default|timeline|modern] [--out DIR]
python -m cli profile pending [--db PATH] [--item ITEM] [--profile PATH] [--out FILE]
```

纯本地、不调用设备；`init` 与 `doctor fix` 同源模板且不覆盖已有文件，`apply` 只经显式确认转 `answerable`，`render` 只生成派生 HTML/JSON，`pending` 复用 inbox 问题生成并写模板（答案经既有 `inbox supplement --answers-file` 回写）。CLI 测试必须显式把 canonical ResumeData JSON 写入临时路径，不使用默认 `cwd/data/resume` 派生产物路径。P2 `profile extract [--db PATH] [--profile PATH] [--limit N]` 为独立命令：仅从人工已核验答复调用受限 LLM 抽取待确认候选（数字溯源、台账只抽一次），输出完整候选快照，仍须经 `apply` 显式确认。详见 `docs/job-agent_画像初始化与增量补充_设计说明.md`。

### doctor（诊断工具）
```
python -m cli doctor [status|adb|database|workflow|check|fix] [--format text|json] [--workflow unread-messages] [--profile PATH] [--probe-llm | --no-probe-llm]
```
调用 `doctor` 模块的诊断函数，输出诊断报告。`check` 默认包含未读 HR 共享预检和 Node/promptfoo 可选状态；`--workflow unread-messages` 显示目标工作流；`fix --workflow unread-messages` 只初始化缺失的工作流模板和目录。check/fix 以当前工作目录为项目根读取 `.env`，不会依赖主仓库配置。ADB 命令、绝对路径或项目根相对路径读取 `.env` 的 `ADB_PATH`；默认 IME 按 `ADB_KEYBOARD_PACKAGE` 检查唯一注册组件，不要求改变设备默认输入法。`doctor check --workflow unread-messages` 默认发送一次固定合成连通性探针，可用 `--no-probe-llm` 关闭；未指定 workflow 的检查默认不探测，`--probe-llm` 可显式开启。`doctor fix` 不允许开启探针。参数 None/False/True 分别表示按 workflow 默认、显式关闭、显式开启。


### query（数据查询）
```
python -m cli query jobs [--limit N] [--platform PLATFORM] [--format text|json]
```
调用 `database.queries.list_jobs` 格式化输出职位表格或 JSON。历史 pending 会话视图查询已下线；`--db` 省略时使用 `.env` 的 `DB_PATH`。

### inbox（本地消息收件箱）

```
python -m cli inbox list [--status STATUS] [--needs-review] [--since ISO] [--limit N] [--run OPERATION_ID] [--format text|json]
python -m cli inbox show ITEM [--format text|json]
python -m cli inbox dismiss [ITEM | --followup-id N] --note TEXT [--reason TEXT]
python -m cli inbox verify ITEM|--all --serial SERIAL [--max-seconds N]
python -m cli inbox reply ITEM --text-file PATH --serial SERIAL [--max-seconds N] [--confirmed-replace-draft]
python -m cli inbox reconcile ITEM|--all --serial SERIAL [--max-seconds N]
python -m cli inbox reconcile-reply ITEM --decision-id N --serial SERIAL (--confirmed-not-sent | --confirmed-sent | --auto-verify-sent) [--max-seconds N]
python -m cli inbox reconcile-reply --all --serial SERIAL --auto-verify-sent [--max-seconds N]
```

仅使用 `.env` 的既有数据库配置，不读取系统环境，不创建或迁移库，不创建设备、不调用模型或 LLM 预检。list 默认显示全部有消息记录的会话，按最后观察时间倒序；表格和单行 JSON 都显示 `data_asof` 和“数据来自上次同步，非手机实时未读”。list 只含身份、时间、状态、原因码等清单投影，不含正文。展示按公司+联系人归组（无公司按联系人），JSON 用 `display_groups.item_ids` 引用独立 `items`；展示组不能用于关闭。list 还合并 pending `unread_review` 特殊审核项（`item_id=review:<decision_id>`、`status=needs_review`、`review_kind`/`review_category`/`review_decision_id`、`contact_name/company/conversation_key=null`，无正文/身份明文/绝对路径），`--needs-review` 与 `--status needs_review` 可见；`--run` 按审核项所属 operation_id 过滤；`--since` 按创建时间过滤。

dismiss 的 item 与 --followup-id N 必须二选一，缺省/同给 inbox_dismiss_target_invalid（2）；主键只读解析要求 hr_followup/message/pending，关闭仍经 resolve_hr_followup 审计，不批量、不跨会话。verify/reply 复用 T3/T6，UTF-8 文本原样保留换行；核对结果经 records 保存展示依据，终态走现有生命周期，verify --all 相邻会话返回列表且共用总预算/同一设备锁。手动 reply 面向整个会话：不要求 pending 待办绑定，已关闭待办的历史消息键可解析到所属会话，目标旧消息滚出视口或最新入站变化仍可发送，同会话无未决发送时可连续多次手动回复；默认输入框有未知非空草稿仍 `draft_present` 零触碰，仅显式 `--confirmed-replace-draft`（帮助说明含义与风险、默认关闭）在只读 verify 观察到草稿哈希且发送前两次读屏仍精确匹配时允许清空重输（草稿改变/消失/变为其它哈希仍拒绝，输入后 freshness 哈希不符不点击，审计只存 `confirmed_replace_draft_sha256` 不存正文）；仍核对会话身份/最新尾部/未记录人工出站与 unknown 不重放。发送前 freshness 核对使用 `freshness_only=True` 只读当前聊天一次，不导航、不滚动，避免改变输入后待点击控件布局。设备命令 --max-seconds 默认90，参数/配置错误2，verify 的 verified/missing/ambiguous/superseded 为0、unverified/blocked/unknown 为1；每次设备命令的 operation_records 终态按实际结果写 completed/blocked/unknown/unverified/failed，不伪报 completed。verify 的 unknown_action 待办按保存身份只读打开目标并核对顶部入口 `requested/done`（简历还认明确已发送系统行）；证明完成才原子收敛 graph_action、followup 与 unread_discovery，无法证明保持 pending 并记录 action_not_proven，会话完整不存在返回 superseded；只有真实 `hr_followup_reply`/回复未决预占才在设备前返回 hr_followup_reply_unresolved，不把通用 reconcile 状态当作该错误。`unknown_send` 待办在 verified 且目标入站可见、尾部完整时按目标入站后未记录文本出站分流：零匹配收敛 `not_performed`/dismissed 并结清对应 unread_discovery（不写消息、不发送、admission 解除），唯一同文匹配收敛已发送/answered 并保存唯一出站，多条/文案不一致/目标不可见/尾部未证明/身份不符保持 pending/blocked 并返回准确原因；重复 verify 返回 `already_closed` 幂等结果。

`inbox reconcile-reply ITEM --decision-id N --serial SERIAL (--confirmed-not-sent | --confirmed-sent | --auto-verify-sent) [--max-seconds N]` 与自动批量 `--all --auto-verify-sent` 是 `hr_followup_reply` unknown 的收敛入口：缺任一模式返回 `inbox_reconcile_reply_confirmation_required`（2），同给多模式返回 `inbox_reconcile_reply_confirmation_conflict`（2），均不创建设备或写库；显式模式要求精确 `--decision-id` 且拒绝 `--all`，自动模式可单条或 `--all` 批量，且 `--max-seconds 0` 对自动单条/批量都表示整批无限总预算（每个设备动作仍使用有限 90 秒超时，绝不向动作/设备层传 inf）；按 item/conversation_key/decision_id/decision_type 校验目标。`--confirmed-not-sent` 要求设备只读核对 verified 且无未记录出站，在单事务内把指定 unknown 收敛为 `not_performed`/`resolution=confirmed_not_sent`，保存核对证据与当时手机输入框残留草稿 SHA-256（不保存正文），保留历史与 transitions；已 performed/reserved/非 unknown、证据不足、发现出站或目标不符返回 blocked/not_performed（退出 1）且不降级；成功后输出 `status=confirmed_not_sent`/`counts.confirmed_not_sent`/`decision_id`，之后可用同一会话 `inbox reply` 重试（残留草稿哈希匹配可安全续发同文或清空替换，不匹配仍 `draft_present` 零触碰）。`--confirmed-sent` 与 `--auto-verify-sent` 只读打开目标会话并滚动到聊天底部，从最新文本气泡向上逐条与本地 `hr_messages` 已保存历史比对：本地没有的文本消息记入新增后缀，遇到第一条本地已有锚点即停止，锚点以上旧历史不再扫描；卡片/日期/送达等非消息上下文不作为连续拼接条件，不依赖固定滑动距离/步长/次数，滚动只用于移动视口，按实际消息内容、锚点与页面边界/预算推进或停止。核对要求会话身份匹配、目标 HR 入站存在于本地历史/证据且不晚于锚点、锚点之后到最底部的新增后缀中恰好一条未记录文本出站的原始正文 UTF-8 SHA-256 与 unknown 决定的 `reply_sha256` 精确一致且位于目标入站之后；自动模式另要求页面明确显示 `送达`/`已读` 等送达状态且新增后缀无其它未记录出站（独立 `tv_status` 元数据行只作状态证据，不作为额外消息破坏发送差分）；无锚点/目标缺失或重复或内容不符/多候选/哈希不符/顺序或锚点冲突/预算耗尽/身份异常均保持 blocked 与 unknown 零写库，不发送、点击、输入或重放；成功跨 operation 单事务收敛为 `performed`/`sent`（显式 `resolution=confirmed_sent`、自动 `resolution=auto_verified_sent`/`sent_verification_source=auto_readonly`），保存唯一 `new_outbound_verified` 出站并结清 pending 待办，重复单条返回 `already_closed` 且零设备读取；批量逐项继续并在预算耗尽时逐项报告剩余目标、捕获 `return_to` 的 `BossActionError` 不中止丢失已处理结果。 成功后输出 `status=confirmed_sent`/`counts.confirmed_sent`/`decision_id`，自动输出 `status=auto_verified_sent`/`counts.auto_verified_sent`/`decision_id`；重复执行已收敛项返回 `confirmed_sent`/`auto_verified_sent`/`already_closed`（0 变更、零设备读取）。

`inbox reconcile` 只处理 `reconcile` 且 `unknown_action_type` 为顶部入口动作（unread_resume、unread_wechat_entry/confirm、unread_phone_entry/confirm）的待办：按保存身份只读打开会话，核对对应顶部标签 `executable/requested/done`（简历另认明确已发送系统行）；`executable` → `not_performed`，`requested/done/系统已发送` → `performed`，完整扫描后不存在 → `superseded`；歧义、预算耗尽或标签未知保持 blocked/unknown。记录层以单事务更新 graph_action、pending followup 和可对应 unread_discovery，保留原记录/审计，不发送、不删除；`performed` 的待办记 answered 并写 resolution=performed。`reconcile` 的 `reconciled_performed/not_performed/superseded` 退出 0，blocked/unknown 退出 1。

`inbox reconcile-reply` 仅处理 `hr_followup_reply` 的 `unknown` 预占：必须带 `--confirmed-not-sent`/`--confirmed-sent`/`--auto-verify-sent` 中恰好一个，自动批量模式 `--all` 仅与 `--auto-verify-sent` 连用，自动单条/批量 `--max-seconds 0` 仅表示无限总预算且每个设备动作使用有限 90 秒超时（不传 inf），批量 `return_to` 错误被捕获为 blocked 继续、预算耗尽逐项报告剩余目标；显式模式要求精确 `--decision-id` 且拒绝 `--all`；先按 item/conversation_key 校验身份并只读核对当前会话、本地 `hr_messages` 历史与目标入站锚点。未发出模式发现出站即拒绝，通过后经 `confirm_hr_followup_reply_not_sent` 单事务记录 `not_performed`/`confirmed_not_sent` 与证据并保留历史，随后可重试；已发送模式（显式确认或自动只读）要求从聊天底部向上命中本地第一条历史锚点后仅核对新增后缀，目标 HR 入站存在于本地历史/证据且不晚于锚点，新增后缀中恰好一条未记录文本出站原文哈希精确匹配决定 `reply_sha256` 且顺序在目标之后；自动模式另要求新增后缀无其它未记录出站且该消息明确显示 `送达`/`已读` 等送达状态（发送中/失败/未读/无状态/仅草稿不算），通过后经 `confirm_hr_followup_reply_sent` 单事务收敛 `performed`/`sent`、保存唯一出站并关闭 pending 待办，自动来源记 `resolution=auto_verified_sent`/`sent_verification_source=auto_readonly`，显式来源保持 `resolution=confirmed_sent`；重复已收敛返回 `already_closed`；无锚点/顺序不清/多候选/哈希不符/证据不足均保持 unknown 零写库，不清除其他未决记录、不发送、不重放。`auto run` 预检发现 unknown 人工回复时调用该批量自动收敛，摘要 `reply_unknown_preflight` 只报告、失败不阻塞 supervisor。

show 是唯一允许向 stdout 输出聊天正文的命令，包含原问题、库内上下文、原因、草稿及当前画像披露配置；`contains_chat_body=true` 标记该例外（`review:<id>` 审核项返回 `contains_chat_body=false`、`context=[]`），画像缺失/非法时仍显示详情及稳定原因码。dismiss 只调用 T2 接口关闭所选具体 followup，不影响同组或同会话其他待办，原因保留在本地审计、不回显；单行 JSON 包含 item、followup_id、计数、operation_id。对 `review:<id>` 审核项，dismiss 经 `workflows.unread_review.resolve_unread_review` 在用户明确 note 下幂等关闭为 `dismissed` 并保留 resolution/note/时间审计，输出 `review_decision_id`、`followup_id=null`、`counts={selected:1,dismissed:1}`；已关闭错误项由 `inbox_item_not_found` 拒绝（退出 1）。退出码 0 完成，2 参数/配置错误，1 查无目标、数据库/查询/记录或状态冲突。list/show 不写记录；T7 已接入 verify/reply 设备命令。

### workflow（工作流执行）
```
python -m cli workflow WORKFLOW_ID [--format text|json]
python -m cli workflow new-jobs --serial SERIAL [--max-seconds N] [--manual] [--evidence-dir DIR] [--profile PATH]
python -m cli workflow unread-messages --serial SERIAL [--max-seconds N] [--no-authorize-replies] [--no-authorize-resume] [--no-authorize-wechat] [--no-authorize-phone] [--no-authorize-delete-rejected] [--db PATH] [--profile PATH] [--max-conversations N]
python -m cli workflow unread-reply --serial SERIAL --conversation KEY_OR_ITEM [--no-authorize-replies] [--max-seconds N] [--db PATH] [--profile PATH]
python -m cli workflow chat-shortcut --serial SERIAL --action resume|confirm-resume|wechat|confirm-wechat|phone|confirm-phone|cancel [--expect-conversation KEY] [--max-seconds N]
python -m cli workflow cleanup --serial SERIAL --dry-run [--max-seconds N]
python -m cli workflow cleanup --serial SERIAL --delete [--max-seconds N]
```
`workflow` 按 `workflow_id` 分派到对应专用处理器：`cleanup`、`chat-shortcut`、`new-jobs`、`unread-messages`、`unread-reply`；未知 `workflow_id` 输出原 stderr 错误并返回退出码 1。`new-jobs` 从 `.env` 读配置并运行 BOSS 新职位批次，始终输出单行 JSON，不需要额外格式开关，也不输出招呼正文或密钥。新职位批次不要求 LLM 配置，不会因缺少 `LLM_*` 提前结束。`--help` 不读取 `.env`。

每次工作流分派由 `dispatch_logged`（旧名 `_dispatch_logged`）预生成并注入 operation_id，在 serial 级 OS 设备锁内执行并保留业务退出码。锁覆盖六类设备入口，跨工作树/库/进程共享，不承诺跨主机；忙时 blocked/device_busy 立即返回1。stdout 为脱敏单行业务 JSON，保留 operation_id，不提供运行监控命令/提示/事件跟随。

`unread-messages` 与 `unread-reply` 先调用 `llm.preflight.check_llm_preflight(..., probe=True)` 校验配置、画像、提示词和隐私状态，全部通过后发送一次固定合成模型探针。探针默认至多 15 秒且不超过配置超时，请求正文不含画像事实、聊天正文、联系人或凭据；失败返回 `preflight_failed` 单行 JSON 与稳定错误码，不打开数据库、不创建设备、不消耗未读、不使用备用模型兜底。打开未读会话本身已消耗未读状态，缺省执行五类动作：先持久化完整采集、再基于该上下文决策并持久化待办，随后执行策略允许的批量文本回复（`--authorize-replies`）、发简历（`--authorize-resume`）、换微信（`--authorize-wechat`）、换电话（`--authorize-phone`）与拒绝后删除（`--authorize-delete-rejected`），均不逐条询问。每个开关都支持对应 `--no-*` 关闭；关闭后该动作只保留决策/审计，不产生设备副作用，仍可用 `--authorize-*` 显式开启。`--no-authorize-delete-rejected` 关闭后不删除；开启时允许在 `intent=rejected` 后调用一次 B4 `delete_conversation` 删除手机端会话；本地 `hr_conversations`/`hr_messages` 记录保留，每次尝试写一条 `rejected_delete` 审计决定，`unknown` 或可能已生效结果立即停止不重试，只有“确定无副作用”的失败允许一次有界恢复后再试一次。默认五类动作开启与全部 `--no-*` 关闭的无授权模式均已有真机运行记录（含真实发送回复；全部关闭只判断未发送，批量入口曾返回 `partial / conversation_limit_reached`），但各开关组合和完整情形尚未全部验收。命令装配后只调用 `workflows.boss.unread_graph.run_unread_graph` 并编码单行 JSON/退出码；业务顺序、前台读取、筛选、循环、采集、决策、三项动作、回复、恢复和收尾都在持久化状态图内。`--max-conversations N` 接受正整数并限制本次实际打开/采集会话数；省略保持原有不限量行为。未知导航、未读状态、身份或采集结果不会扩展目标范围；达到上限立即停止扫描并走既有筛选恢复路径。异常弹窗会在正式命令内自动取证并执行有界单步恢复，结果摘要包含 `runtime_recovery.ui_recovery` 和 `checkpoint`，原始证据只写本机忽略目录。输出不包含聊天正文、提示词、模型原始响应、控件标签或证据绝对路径。

当未读工作流动作结果为 `unknown` 时，系统幂等创建 Inbox 待办，原因码为 `unknown_send`、`unknown_action` 或 `unknown_delete`；待办保存动作类型和相对证据引用，`inbox list --needs-review` 与 `inbox show` 可查看。`inbox verify <item> --serial SERIAL` 仅只读核对，证据不足保持 pending；成功或人工 `dismiss --note` 关闭之前，同会话同动作不重放，拒绝删除节点会跳过已有 unknown 删除待办。核心核对/收敛已有真机验证（`inbox reply` 人工回复实际发送成功、`inbox reconcile-reply --confirmed-not-sent` 收敛后同会话重试发送成功、`inbox reconcile --all` 成功收敛旧 `unknown_action` 为 `not_performed`/`dismissed`），`--confirmed-sent` 为离线合成实现与合同测试覆盖（本地历史锚点增量核对）、尚未实机验证；其余边界与异常情形待补验。

`unread-messages --db PATH` 仅覆盖本次进程内的 `Settings.db_path`，不读取额外配置文件；未指定时仍使用 `.env` 的 `DB_PATH`。指定路径必须是已存在且通过 `quick_check`、包含完整七表的 SQLite 库，校验失败以单行 JSON 返回且不创建设备。`new-jobs` 不支持 `--db`，传入时明确返回拒绝结果。

`unread-reply` 是正式未读图目标模式：--conversation 必填（已存 conversation_key 或 Inbox item_id），共享预检/既有库检查后恢复 ConversationRef，以关键字 ctx 调用 run_unread_graph(target_conversation=...)。不 apply_filter/scan_list、不补读完整历史，已读可处理；当前已开正确 CHAT 则核验后直接采集，确定无副作用的身份/页面不匹配才一次返回 messages 正常打开；当前视口没有 HR 文本入站时向上有界滚动到最近入站视口（预算/次数/明确顶部仍无入站报 `latest_inbound_unavailable` 暂停），采集与目标键都以该视口为准。非拒绝按 resume→wechat→phone→reply，拒绝跳顶部并走 rejected_delete，各授权默认开启、对应 --no-* 关闭。输出 sent/no_reply/not_found/blocked/unknown、稳定 reason、会话/消息键、locate_scans=0、phase_timings 与 actions 摘要；recover_stage/recovery_reason 是待处理节点/稳定触发原因（无请求null），recovery_attempts 为当前目标累计次数（无尝试0），not_found/启动失败也给默认值。启动异常只暴露异常类名；成功采集清旧恢复状态，审核 hold 暂停，真错误走受限恢复。披露未知按未披露追加声明。仅 role_fit=matched、非明确拒绝、intent=needs_human、原 none/human_review 且原因非空并全部属 attachment_action_requires_todo/contact_exchange_requires_todo、任一顶部授权且非 skip_top_actions 时（匹配岗位纯附件/联系方式分支不被岗位护栏置 skip），用新决定预留固定确认句“简历已经发您了，方便的话我们可以进一步沟通。”，不要求动作 performed；清空人工原因/事实键，固定话术 grounding 豁免仍限此分支，保留披露/长度/数字边界，薪资等混合保护原因仍人工。已接受忽略动作期间新消息及先声称后补做失败时措辞不符的风险；已有部分真机运行/观察记录，关闭开关模式已有一次真机运行（只判断未发送，返回 `no_reply`），默认授权下的发送路径与完整异常情形仍待验收。

`chat-shortcut` 是当前聊天顶部入口的独立单次工作流，不读数据库、不调用 LLM、不并入未读自动批次。`--action resume|wechat|phone` 只按顶部 `mTextView` 精确标签点击对应入口一次；`--action confirm-resume|confirm-wechat|confirm-phone` 在当前对应预览确认框内点击一次；`--action cancel` 只按明确取消关闭当前预览，`--expect-conversation KEY` 用于关闭后核对原会话键。点击前后页面/XML/截图写入本机忽略目录，stdout 始终为单行 JSON，不输出聊天正文、控件标签、联系人或凭据。作用不明、仍在聊天页或读取失败保留一次点击事实，不自动重放。

`cleanup` 的 --dry-run/--delete 必须显式二选一：缺省 mode_required、同给 dry_run_delete_conflict，均在 Settings/设备/动作前校验。--dry-run 读取 MESSAGE_CLEANUP_DAYS，按 B3 导航/读取/滚动、跨屏去重与原始 unread 事实分类，单行脱敏计数，不删/不写库/不存证/不切换筛选。--delete 打开既有库（create=False、quick_check+当前完整 schema 校验，否则 database_unavailable）、登记 operation、运行 run_message_cleanup_delete 后写终态：先取消已有筛选并核验未筛选（inactive零点击，unknown/失败零删除），不应用已读/未读筛选、不恢复原筛选；每批≤4 down 手势到显式最旧端，再逐屏 up 向新，超期HR无论未读三态均按完整唯一身份删除，系统/时间或身份未知跳过，pending待办保护保留。每条先审计后删除，deleted后复用动作after继续本屏、缺失才重读，跨屏要求重叠；not_performed/unknown停止，unknown不重试，预算耗尽保留已删计数。必须明确底/顶及无断档才完整，否则 partial/top_not_verified等，不能把 changed=False 当顶部。证据写忽略目录。失败返回 audit_failed/workflow_setup_failed/workflow_failed；不得以历史10–20秒估算宣称实测吞吐。serial非空、max-seconds正整数，--db/--manual/--action/其它授权/evidence-dir 返回对应 *_unsupported。delete/dry-run用于其它工作流分别 delete_unsupported/dry_run_unsupported。stdout不含身份/职位/预览/原始证据/绝对路径，delete仅相对evidence_ref；真机已实际执行删除超期会话（本机数据库记录保留），但整批仍可能返回 `partial / top_not_verified`（列表顶部覆盖未证明），列表底部约 30 天边界与完整扫描覆盖尚未全量验收，小步滚动与重叠视口为离线候选做法、真实滚动速度/耗时未在真机校准。

`--manual`表示用户已确认本次批次，只跳过冷却；省略时自动模式仍执行冷却，日限始终执行。固定文案不请求 LLM，也不校验 LLM 配置；画像 `new_job_greeting` 可覆盖默认句（默认句明确独立开发、非 BOSS 官方功能并含个人主页 `www.miidea.top`，不含 GitHub 项目链接；项目实现链接保留在 HR 回复后的披露句）。`--evidence-dir` 可选，按 open_job 操作 ID 与点击次数保存点击前列表截图/XML、目标矩形与点击点、点击后详情截图/XML 和标注 HTML；目录建议放在忽略的 `data/acceptance` 下，传入后会增加本机诊断设备读取，默认不启用。

## 依赖

- `doctor` 模块（医生诊断）
- `database` 模块（数据库查询）
- `workflows.boss.new_jobs` 模块（BOSS 新职位批次）
- `workflows.boss.unread_messages` 模块（BOSS 未读 HR 多会话工作流）
- `workflows.boss.unread_graph` 模块（正式批量与单会话目标图）；`unread_reply` 仅旧兼容入口
- `workflows.boss.message_cleanup` 模块（BOSS 消息清理只读 dry-run 与正式删除批次）

当依赖模块不可用时，CLI 会优雅地返回错误信息。

## 测试

根入口 `python -m unittest discover -s tests -v`（已覆盖 `tests/test_cli/` 等全部测试目录）；定向 `python -m unittest discover -s tests/test_cli -v`。详细索引见 `tests/test_cli/AGENTS.md`。

覆盖范围：
- 命令行参数解析（`test_main.py`）
- 医生命令功能（`test_doctor.py`）
- 查询命令功能（`test_query.py`）
- 工作流分派/格式化（`test_workflow_command.py`）
- 未读工作流参数/授权与 `unread-reply`（`test_unread_workflow.py`）
- 消息清理 dry-run 与正式删除（`test_cleanup_workflow.py`、`test_cleanup_delete.py`）
- 聊天顶部入口（`test_chat_shortcut.py`）
- 只读调度与 supervisor（`test_auto.py`）
- Inbox 本地/supplement/审核项、会话级回复与 unknown 核对（`test_inbox_local.py`、`test_inbox_reply.py`、`test_inbox_verify.py`、`test_inbox_reconcile.py`）
- 画像与 new-jobs 证据（`test_profile.py`、`test_new_jobs_evidence.py`）
- 完整 CLI 集成（`test_integration.py`）

## 已知限制

- 新职位 CLI 有意只接受 JSON 格式；设备及输入法结果以状态码报告
- 表格格式输出有列宽限制（query 默认 100 字符，inbox 清单 200 字符），超长内容会被截断；完整 item 可从 JSON 读取
- 工作流命令只支持已接入的专用处理器，未知 `workflow_id` 输出 stderr 错误并返回 1；各工作流结果由对应处理器输出单行 JSON

## 同步维护要求

新增、删除、改名、移动入口或子目录，或调整参数、默认授权、输出/退出码、停止与设备锁合同，必须同步本索引、commands/AGENTS.md 及对应工作流指南；--help 不读取配置，未知结果不重放、审计失败不派发、设备证据不泄露的边界不可因文档精简移除。日期记录及已替换旧接口段落仅留本机忽略归档。
