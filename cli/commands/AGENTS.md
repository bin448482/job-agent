# cli/commands 目录指南

2026-12-24 Inbox 显式确认清空现有草稿入口（离线实施，未实机）：`main.py` 为 `inbox reply` 新增默认关闭的 `--confirmed-replace-draft`，帮助文本说明仅在用户确认现有草稿非本人留下/同意清空时使用及草稿变化即拒绝；`inbox.py` 仅把该显式布尔值传入 `InboxReplyInput.confirmed_replace_draft`，默认关闭且不读取环境变量；输出 JSON/退出码/脱敏合同与 reconcile-reply、known_auto_draft_hashes 等既有路径不变。仅合成测试，未实机。

2026-12-24 Inbox 筛选恢复结果透传（离线实施，未实机）：`inbox.py` 的 `verify` 保留 `filter_restore`（含 `not_restored_original_mode_unknown`）并在验证审计中记录非默认值；`reconcile`/`reply`/`reconcile-reply` 单条结果透传 `filter_restore`，已 sent 的恢复失败仍保留 `sent` 并附加 `failed` 警告，不将未知模式无精确恢复误报为 blocked。无新参数或 schema；仅合成验证。

2026-12-24 auto review 时间戳回归（离线合成）：`test_auto.py` 扩展 `auto run` 运行级停机审核用例，在 `operation_records.created_at` 仍保留旧 `CURRENT_TIMESTAMP` 默认值的临时库中多轮写入审核操作（含既有 ISO 行与重复幂等调用），验证 `operation_records` 的 `started_at`/`ended_at`/`created_at` 与审核决定时间均为本地 +08:00 ISO，且 `validate_schema_report` 不再报 `timestamp_format_mixed`；`workflows/unread_review.py` 的 `record_run_review` 显式写入 `created_at`。不操作设备、模型、真实库或 `.env`。

2026-12-24 Inbox 顶部动作产物核对接线（离线实施，未实机）：`inbox.py` 的 `verify` 路径额外读取 `database.queries.recorded_top_action_context` 并传给 `run_inbox_verify(top_action_context=...)`，使自动未读流程已审计 `performed` 顶部动作产生的出站卡片/请求不再被误判 `answered_external`；真正未记录外部人工文本仍触发保护，旧待办已 superseded、无 pending 时 `inbox reply` 仍可按会话键或历史消息键解析并发送。无新参数、输出或 schema 变化。

`market.py` 实现 `python -m cli market analyze`：重复 `--title-contains` 与平台、时间、地域、规模筛选只读既有岗位语料；读取 `.env` LLM 配置和本机画像，模型调用负责结构化标签抽取/画像映射，程序负责聚合和渲染。市场报告固定同时写 Markdown 与同名单文件 HTML，stdout 用 `report_html` 披露路径，单 JD（N=1）模式为 `null`；两个报告路径都要通过 `git check-ignore` 才写入。HTML 默认用程序模板确定性生成（`--html-style default`）：analyze 直接写出 HTML，stdout 的 `report_html` 指向该页面，`html_brief`/`html_target` 为 null，不调用页面模型。显式 `--html-style agent` 才交外部 agent：analyze 只写 Markdown、`*.brief.json` 统计摘要与 `html_target` 目标路径，stdout 用 `html_brief`/`html_target` 披露，`report_html` 为 null；`market html-verify --brief PATH --html PATH` 只读校验页面（形状/禁用标签/外链/闭合/必需章节与数字），通过返回 `status=ok`、失败返回稳定 `reason` 与退出码 1、读不了文件返回 `input_unreadable` 与 2。`--html-style model` 仍由 CLI 流式调用模型，失败或校验不过回退程序内联 SVG 模板，并在 stdout 用 `html_style=fallback` 与 `html_style_error` 披露稳定原因。抽取失败未达阈值时继续分析成功项，并通过报告样本说明和 stdout 的 `failed_jobs`/唯一 `error_codes` 披露；趋势仅使用成功抽取项，需求占比分母保持筛选后的语料使用数。`--probe-llm` 才发送固定合成探针，抽取缓存位于忽略目录 `data/market/cache/extractions.jsonl`，在抽取循环结束后原子写入。画像映射按画像 revision、词表版本和六个事实字段内容寻址，缓存位于 `data/market/cache/profile_tags.jsonl`，坏行或非法映射视为未命中；成功映射立即原子写缓存，最多对无效映射或可恢复 LLM 请求错误重试一次。`--refresh-extractions` 和 `--refresh-profile-map` 分别只刷新对应缓存。报告与 stdout 标注 `cache`/`fresh` 来源、画像 revision 和词表版本，stdout 不回显正文或画像事实。级别与领域使用分开的 Markdown 表，简历调整方向显示已有事实主题和 `fact_id`。退出码 0/2/1 分别表示成功、参数或配置错误、分析/写入失败。缺库不创建，功能不写业务库、不登记 operation、不创建设备、不改画像。定向测试：`python -m unittest discover -s tests/test_market -v`；help 不读取 `.env`。

市场 HTML brief 保留既有字段，并增加 `glossary`、`display`、`pair_insights`、`priority_pair_links` 展示数据；新字段只由已有报告统计与 taxonomy 展示释义派生。CLI 将词表释义传给 brief 和 `default`/`model` 回退程序 HTML，缺释义时仍显示原 tag。程序模板采用暖米色编辑部视觉（sticky 锚点导航、双栏报头与 cover-plate、panel/行动卡/深色页脚、内联 SVG）与通用组合解读，保持 0–8 节、既有数字/标签事实及 `verify_model_html` 合同；第 2 节以文字洞察卡为主、其余组合折叠展示，第 4 节有数据的级别/领域用响应式紧凑计数卡直接展示（最小列宽容纳常见 7 字中文级别名、数字不折行、超长名安全换行），单次项仅在与多项主项并存且较多时折叠，无数据的薪资/级别/领域子块不生成、不写占位；需求条形图标签列按内容自适应避免长标签截断，散点图标签确定性避让且不丢标签；打印去除阴影与背景。

2026-12-11 已移除运行监控包装与提示；workflow.py 保留 operation_id 注入和 serial 设备锁，inbox.py 保留业务结果、审计与单行 JSON。

2026-12-23 Inbox 发送前只读 freshness 与显式未发出收敛（离线实施，未实机）：`inbox reply` 的发送前 freshness 改为 `freshness_only=True`，只读当前聊天一次，不导航、不滚动，避免改变输入后控件布局并重复消耗预算（实机 05:14–05:16 trace 显示输入后完整核对滚动两次、发送点击落在旧布局且 90 秒预算耗尽）。新增 `inbox reconcile-reply ITEM --decision-id N --serial SERIAL --confirmed-not-sent [--max-seconds N]`：显式确认并经只读核对无未记录出站后，经 `confirm_hr_followup_reply_not_sent` 将 unknown `hr_followup_reply` 收敛为 `not_performed`/`resolution=confirmed_not_sent`，保留历史与证据并只保存确认时输入框残留草稿 SHA-256（不保存正文）；收敛本身零发送，重试时 `known_auto_draft_hashes` 仅对确认未发出且其后无 performed 的记录列出草稿哈希，匹配时同文续发或清空替换，不匹配仍 `draft_present` 零触碰。缺确认返回 `inbox_reconcile_reply_confirmation_required`（2），证据不足/发现出站/非 unknown 拒绝且不降级。合成回归通过，未实机复验。

2026-12-12 授权来源由 `main.py` 按原始 CLI 开关记录并透传至 `RunContext`：显式开启为 `user_explicit`，默认开启为 `policy_default`，关闭或无法判断为 `none`；不改变未读动作默认值或执行行为。Inbox reply/dismiss 标记为显式用户操作，新职位批次保持原有默认发送并记为 `policy_default`。

2026-12-11 纯本地 `profile init/import/apply/render/pending` 已离线实施：`init` 从虚构模板建空事实画像（参数式，不覆盖已有）、`import` 将标题合同 Markdown 或 ResumeData JSON 规范为全待确认候选、`apply` 仅经 `--confirm-ids`/`--confirm-all` 写回、`render` 复用 `render_resume_html` 生成派生 HTML、`pending` 复用 `inbox._supplement_questions` 跨会话去重并写回写模板（答案仍经既有 `inbox supplement --answers-file`）。`new-jobs`/`unread-messages`/`unread-reply`/`inbox show` 支持 `--profile`；未读批次结果带 `pending_fact_questions` 并在 stderr 提示。设计见 `docs/job-agent_画像初始化与增量补充_设计说明.md`；合成验证通过，未实机。

2026-12-11 `unread_reply.py` 的正常、not_found 与启动失败结果均包含脱敏 `recover_stage`、`recovery_reason`、`recovery_attempts`。前两项表示尚未解除的恢复请求及稳定触发原因（无请求为 null）；次数来自图内当前目标累计恢复摘要，无尝试为 0。不投影检查点、正文或证据路径；未实机验证。

清单白名单包含脱敏 `resolution`，可区分 answered_external/answered/dismissed；verify --all 在相邻核对之间返回消息列表，使用同一 operation 和总预算，不把显示组当作写入目标。

2026-12-11：unknown 动作待办沿用 `hr_followup`，list/show 投影 `reason_codes`、动作类型与相对证据引用；verify 仅在对应只读证据成立时关闭 performed，否则保持 pending。dismiss 支持 `--note`（兼容 `--reason`）。离线实现，未实机。

2026-12-23 Inbox 已知出站识别修复（离线实施，未实机）：`inbox.py` 的 `verify` 路径改用 `recorded_outbound_messages`/`known_outbound_from_rows` 将完整会话已记录出站（含不透明键 `new_outbound_verified`）传给 `run_inbox_verify`，不再只依赖 item context 键集合；只有真正未记录的人工出站才判 `answered_external`。`reply` 的会话级入口继续支持旧消息键回退解析与无 pending followup 时发送，合成回归覆盖 answered/superseded/无 followup 与旧消息键/会话键入口。无实机复验。

2026-12-22 Inbox 会话级回复修复（离线实施，未实机）：`inbox reply` 改为会话级授权，不要求回复绑定特定入站消息或 pending 待办；目标旧消息滚出视口、最新入站变化或旧待办已关闭仍可发送，历史消息键可回退解析到所属会话，同会话无未决发送时可连续多次手动回复（含同文出站，按已知出站键排除旧证据）。`inbox_verify` 不再因更新入站判 superseded；`reserve_hr_followup_reply` 允许非最新入站锚点与可选 `followup_id`，仅未决/unknown 阻塞，成功回复统一关闭会话 pending 待办。身份/联系人/公司/预览校验、最新尾部核对、人工已答阻止、单次点击、审计脱敏与 unknown 不重放保留；完整多消息发送批次接口未实现，需多次显式调用。仅合成验证。

2026-12-10 T7：`inbox.py` 已装配设备核对与单条原文回复，公开 CLI 为 `inbox verify ITEM|--all --serial SERIAL`、`inbox reply ITEM --text-file PATH --serial SERIAL`。verify 复用 T3，记录 verification 展示依据或通过既有生命周期结清；reply 复用 T6，每次重新核对、预留并核验原文出站。正文只出 show，设备结果只有 item/状态/计数/operation_id；失败不回显文件路径或原文。`workflow.py.dispatch_logged` 为 inbox 与四种既有设备工作流共用 serial 文件锁，设备占用立即 device_busy（退出码 1），不等待、不抢占。默认预算 90 秒。list/show/dismiss 仍不操作设备，全部 Inbox 命令不调用 LLM。离线已实施，未实机。

chat_shortcut 分派 confirm-resume/confirm-wechat/confirm-phone，通过当前对应弹窗的标题与唯一确认控件核实动作。

## 目录职责

2026-12-11 `inbox dismiss` 支持 `--followup-id N` 按待办主键精确关闭：同会话多条 pending 待办共享同一入站消息时，Inbox item 只投影最新一条，因此新增 `pending_followup_target`（只读，要求 `hr_followup`/`message`/`pending`）解析目标；`item` 与 `--followup-id` 必须且只能给一个，否则 `inbox_dismiss_target_invalid`（2），目标非 pending 返回 `inbox_followup_unavailable`（1）。`show` 显式要求 item（`inbox_item_required`）。关闭仍经 `resolve_hr_followup` 审计，不批量、不跨会话。新增 2 个 CLI 测试方法，CLI 112 方法、全量 609 方法（1 既有 skip）通过；未实机。

提供 `python -m cli` 的命令处理器。新职位和未读 HR 命令负责加载已解析配置、检查各自启动合同、绑定调用方给出的设备 serial 和格式化状态 JSON；业务顺序分别由工作流模块实现。

## 文件索引

- `doctor.py`：环境 doctor check/fix、未读 HR 共享预检与设备/数据库/工作流诊断命令；`doctor adb`/`status` 的 ADB 诊断复用共享只读二进制、server 和唯一设备合同，不启动 server。
- `query.py`：SQLite 职位查询命令；旧 pending 会话视图及其查询入口已下线。
- `inbox.py`：本地 Inbox `list/show/dismiss` 和设备 `verify/reply/reconcile/reconcile-reply`（接线见上文）；`reply` 支持默认关闭的显式 `--confirmed-replace-draft` 并透传草稿替换确认；清单按公司和联系人生成展示组并保留具体 item，`show` 是 stdout 正文例外并显示当前画像披露配置，`dismiss` 经 T2 `resolve_hr_followup` 关闭选定 followup、保留原因和 operation 终态；reconcile-reply 仅在显式确认未发出且只读核对无未记录出站后收敛 unknown `hr_followup_reply`；verify 可只读核对顶部入口 unknown_action（含 unread_wechat_entry），仅真实回复未决预占才在设备前返回 hr_followup_reply_unresolved；reconcile 只读核对顶部入口 unknown 并原子收敛 graph_action/followup/discovery；`reconcile --all` 使用批量“串行取证 + 并行 XML 判定 + 串行写回”，并会把 `superseded` 也写回收敛（修复原漏写），`--max-seconds 0` 表示整批无总时效（单目标取证仍 90 秒上限），有限预算耗尽返回 unverified；本地三命令不创建设备，所有 Inbox 命令不调用 LLM。
- `inbox.py` 的 `supplement` 是本地补充问题导出与答案回写：只读查询 pending followup，答案范围限制在本次生成的问题；回写只更新本次 answers 提供的事实项，其他既有 answerable 保留原 handling/source/verified_at/source_revision，needs_human/internal_only 与指针事实保持不变；本次 confirmed=true 写为 answerable、confirmed=false 写为 needs_human；画像和 canonical JSON 经过完整校验后写入，先备份并原子替换画像，派生 JSON 写入失败时恢复画像。补充不发送消息、不关闭 followup；followup 仍 pending，需 `reply/dismiss` 显式处理。
- `profile.py`：画像命令组 `init/import/apply/render/pending/extract`；不创建设备、不写业务库（`pending/extract` 只读业务库），仅 `extract` 调用受限 LLM 从人工已核验答复抽取待确认候选。`_profile_store.py`：共享画像路径解析、Git 忽略检查、备份与原子写，`inbox supplement` 与 `profile` 共用。
- `workflow.py`：保留通用工作流命令，并将 `new-jobs`、`unread-messages`、`chat-shortcut` 和 `cleanup` 路由到专用处理器；数据库路径覆盖仅用于未读，`--profile` 仅用于 `new-jobs`/`unread-messages`/`unread-reply`，`--action` 仅用于顶部入口，`--dry-run`/`--delete` 仅用于清理。
- `auto.py`：`auto plan` 只读计算下一步调度建议；`auto run` 手动启动一次 supervisor，串行调用现有工作流并在 unknown 后隔离/切只读。正常模式进入未读前若存在任一顶部入口 `reconcile` 待办，先执行一次只读 `inbox reconcile --all --max-seconds 0`（无子进程硬超时，单目标取证 90 秒上限），摘要写入 `unknown_preflight` 与 journal；未读为最高优先级，调用 `unread-messages` 显式传 `--max-seconds 0` 且子进程不设硬超时（`new_jobs`/`cleanup` 仍用 `workflow_timeout_s` 与 `+60s` 硬超时）；未读只有 `completed` 才释放优先级，`unread_budget_exhausted` 等 partial/blocked 保持 `unread_pending` 有界重试，耗尽以 `unread_incomplete` halted 停机且不执行 `cleanup --delete`/`new_jobs`；载荷与 journal 记录 `unread_incomplete`/`unread_retries`，未读未完成/隔离时 status=halted、退出码 1。读取既有库额度/冷却/清理到期与可选 `adb devices` 清单；plan 不登记 operation、不取设备锁、不执行任务；run 的副作用由各工作流 CLI 自己登记和持锁。
- `new_jobs.py`：读取本机画像的 `new_job_greeting`（缺失/非法时用通用默认句，明确独立开发、非 BOSS 官方功能）、临时连接/trace 资源及 `new-jobs` 单行 JSON 输出；不校验 LLM 配置。
- `unread_messages.py`：入口先执行 LLM/profile/prompt 共享预检，成功后才打开并校验既有 SQLite 业务库，再构建设备资源运行 `unread-messages`；失败不隐式建库。工作流返回脱敏运行期恢复摘要；CLI 不自行调用 `doctor fix`。`--max-seconds 0` 表示无总时效（转为 `RunContext.max_seconds=None` 传给批次），负数仍返回 `max_seconds_invalid`；有限正整数保持原预算语义。
- `chat_shortcut.py`：校验 `serial/action/cancel 会话键` 后构建设备运行当前聊天顶部入口单次点击或取消预览；不打开数据库、不调用模型，输出单行脱敏 JSON。
- `cleanup.py`：消息清理入口；`--dry-run` 校验 `serial/--max-seconds` 并构建设备运行只读扫描，`--delete` 打开既有业务库、登记 operation、构建设备运行正式删除批次并在结束后落终态；两种模式互斥，缺省 `mode_required`，拒绝其他工作流专属选项。
- `__init__.py`：按需导出 doctor、query 和通用 workflow 处理器，隔离各命令的运行时依赖。
- `AGENTS.md`：本目录索引和 CLI 输出约束。
- `CLAUDE.md`：仅包含 `@AGENTS.md`。

## 运行合同

`python -m cli inbox list [--status STATUS] [--needs-review] [--since ISO] [--limit N] [--run OPERATION_ID] [--format text|json]` 默认全部有消息记录的会话，按最后观察时间倒序；透传 T1 查询过滤，无默认条数限制。文本按公司+联系人（无公司按联系人）展示组，JSON 保留 `items` 平铺行及 `display_groups.item_ids`；分组只展示，不作为写入目标。两种格式都有 `data_asof` 与“数据来自上次同步，非手机实时未读”，不含问题、上下文或建议草稿。`show ITEM [--format text|json] [--profile PATH]` 按精确 item/conversation key 读取正文、上下文、草稿及原因，`contains_chat_body=true` 明确 stdout 正文例外；披露文本按 `--profile`（缺省当前工作目录的 `llm/profile/profile.local.json`）读取，缺失/非法时展示稳定原因码，不阻断详情。

`python -m cli inbox dismiss ITEM --reason TEXT` 只关闭所选 item 的具体 `followup_id`，不关闭展示组或其他 pending；原因只写本地生命周期审计，不回显 stdout。本次通过 `create_hr_operation`/`finalize_operation` 保存运行始末，结果为单行脱敏 JSON（item、followup_id、counts、operation_id）。所有本地命令只读 `.env` 配置，通过 `open_db(initialize=False, create=False)` 打开既有库，不创建或迁移库；list/show 连接另设 `query_only`，不写业务记录、不进行设备或 LLM 预检。退出码 0 为完成，2 为参数/配置错误，1 为查无 item、库/查询/审计或待办状态失败；错误不回显输入原文、路径、正文或关闭原因。缺失子命令、必填参数或非法输出格式由 argparse 返回 2。verify/reply 已由 T7 接入设备命令。

`python -m cli inbox supplement [--item ITEM] [--format text|json] [--profile PATH] [--answers-file PATH] [--resume-json PATH]` 默认只读导出问题；`--answers-file` 格式为 `{"answers":[{"fact_id":"...","text":"...","confirmed":true}]}`，选填 `topic/section/order/kind`。confirmed 缺省按 false，答案只接受本次命令生成过的问题键。回写调用 `resume_data_from_profile`/`apply_resume_data`，只更新本次 answers 提供的事实项，其他既有 answerable 保留原 handling/source/verified_at/source_revision，needs_human/internal_only 与指针事实不变；输出每项 `answerable` 或 `needs_human`，不回显答案；先验证整个新画像和 canonical JSON，再检查备份被 Git 忽略，备份画像、原子写画像与 JSON，JSON 写入失败时恢复画像。导出数据库连接设置 `query_only`，不创建设备、不调用 LLM、不登记 operation 或获取 serial 锁。profile 与答案文件错误不回显路径或内容。回写不更新待办，followup 保持 pending，必须另行 `inbox reply/dismiss`。

`python -m cli profile init/import/apply/render/pending` 为纯本地画像维护：`init` 只从虚构模板创建 `facts=[]` 画像并可参数覆盖披露/招呼/`keeps_contact`/`salary_floor_k`（未传 `--disclosure` 时使用模板默认“求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能）”披露句，自定义值原样保留），已有文件返回 `profile_exists`；`import --from FILE [--format auto|markdown|resume-json] [--profile PATH] [--out PATH]` 仅输出全待确认候选；`apply --candidates FILE --confirm-ids/--confirm-all` 复用 `apply_resume_data` 写回（备份、原子写、失败恢复，revision 只加一）；`render` 复用 `render_resume_html` 写派生 HTML 与 canonical JSON；`pending [--db PATH] [--item ITEM] [--out FILE]` 复用 `_supplement_questions` 去重后写 answers 模板，填写后经既有 `inbox supplement --answers-file` 回写。所有输出为不含正文的单行 JSON；派生文件须位于 Git 忽略目录。

2026-12-10 离线装配检查：本机忽略的 `data/t4-cli-check/check.py` 在独立合成七表库中调用 `cli.main.main()` 与真实 T1/T2 接口，37 个场景通过，覆盖 10 个展示状态、过滤、分组、正文例外、关闭范围/审计、幂等、歧义/终态冲突与配置/参数错误；设备构造、LLM 预检和模型请求均设为调用即失败。既有 `python -m unittest tests.test_cli.test_main -v` 的 34 个测试方法通过。未新增或修改已提交测试，临时脚本不提交；未操作真实设备、模型、正式库或真实画像，结果不代表实机验收。

`python -m cli workflow new-jobs --serial SERIAL [--max-seconds N] [--manual] [--evidence-dir DIR]` 使用 `.env` 文件配置，不读取系统环境变量；命令始终输出单行 JSON，无需 `--format` 开关。`--manual`将人工确认授权传给批次入口，仅绕过冷却，日限和unknown暂停保持；默认仍遵守冷却。`--evidence-dir`可选，只把 B1 open_job 同一次点击前后的截图/XML、目标矩形、实际点击点和标注 HTML 写入本机目录，默认不启用；目录应位于忽略的 `data/acceptance`，不进入 Git 或标准输出。固定文案不请求 LLM，也不校验 LLM 配置；招呼优先取本机画像 `new_job_greeting`，画像缺失或非法时使用通用默认句（明确独立开发、非 BOSS 官方功能）继续运行。输出不得包含职位/消息正文、HTTP 原始响应或 Authorization。`new-jobs`、`unread-messages` 与顶层 CLI 错误分支共用 `cli/_output.py` 的紧凑单行 JSON 序列化，避免各自复制 `json.dumps` 参数。

`python -m cli workflow unread-messages --serial SERIAL [--max-seconds N] [--no-authorize-replies] [--no-authorize-resume] [--no-authorize-wechat] [--no-authorize-phone] [--no-authorize-delete-rejected] [--db PATH] [--max-conversations N]` 先复用 doctor 的 `check_llm_preflight()`，预检失败不得打开数据库或创建设备；只有预检成功才加载画像。所有路径均以 `open_db(settings.db_path, initialize=False, create=False)` 打开并校验既有业务库，失败时不创建文件、不构建设备。`--db` 只在本次进程内覆盖未读命令的 `Settings.db_path`，不读取额外配置文件；指定库必须已存在、`quick_check` 通过且包含完整七表。其他 workflow（包括 `new-jobs`）传入 `--db` 时明确拒绝。`--max-conversations N` 必须是正整数，范围计入被确认的 pending 恢复和新未读会话；缺省不限制并维持原有行为。达到上限后立即结束扫描并执行原筛选恢复。命令装配后只调用未读正式状态图；每次会话先持久化完整采集，再以同一采集上下文执行模型判断、草稿/等待话术生成和发送授权合同。五类授权相互独立且缺省全部执行：文本回复（`--authorize-replies`）、发简历（`--authorize-resume`）、换微信（`--authorize-wechat`）、换电话（`--authorize-phone`）与明确拒绝后的删除（`--authorize-delete-rejected`）；对应 `--no-*` 关闭后该动作只保留决策/审计、不执行副作用，仍可用 `--authorize-*` 显式开启。`open_messages` 的 DIALOG 异常和聊天弹窗进入同一有界恢复；有 pending 的重启先检查当前聊天页，已可核验时直接续接。恢复预算、inflight、原始/当前筛选和阶段摘要随 `runtime_recovery` 与 `checkpoint` 输出；原始证据只写本机忽略目录，不写入 stdout。unknown导航/未读/身份/采集结果不会扩大范围。发送授权只由 `--authorize-replies` 使用，`decision_pending` 永不构成发送授权。结果始终为单行 JSON；离线测试不构成实机验收。

本目录不运行真实设备/API 验证；批次完整离线检查位于忽略的本机临时目录。

`python -m cli workflow cleanup --serial SERIAL --dry-run [--max-seconds N]` 是只读消息清理入口，`--delete` 是正式删除入口，二者互斥且必须显式给出（缺省 `mode_required`，同时给 `dry_run_delete_conflict`）。`cli/main.py` 在校验 `serial/--max-seconds` 与模式后通过 `load_settings()` 读取 `MESSAGE_CLEANUP_DAYS`，`ConfigError` 转为 `reason=settings_invalid`（不回显 `.env` 值）；随后 `cleanup_command` 分派：`--dry-run` 经 `TraceContext`/`AndroidAdbDevice`/`BossActions` 调用 `run_message_cleanup(dry_run=True)`（不写库、不删）；`--delete` 打开既有业务库（`create=False`、`quick_check`+七表，否则 `database_unavailable`）、登记 `operation_records`、调用 `run_message_cleanup_delete`（已读筛选、先 `reserve_message_cleanup` 再 `delete_conversation`、unknown 停止、恢复筛选、证据写忽略目录）并在结束后写终态，失败返回 `audit_failed`/`workflow_setup_failed`/`workflow_failed`。`--db`、`--manual`、`--action`、`--expect-conversation`、其他工作流授权参数和 `--evidence-dir` 均返回对应 `*_unsupported`；`--delete`/`--dry-run` 用于其他工作流分别返回 `delete_unsupported`/`dry_run_unsupported`。结果始终为单行脱敏 JSON，不含联系人、公司、职位、预览、证据或本机绝对路径；离线通过不代表真实设备清理通过。

`doctor check` 使用 `llm.preflight.check_llm_preflight()` 的共享合同；需要接入未读工作流预检的编排入口也应直接复用该函数，传入同一项目的已解析 `Settings`、profile 路径、仓库根、prompt 目录和 `.env` 路径。缺少 Pydantic 时，doctor 仍能输出其他环境检查并报告该依赖阻断；这条预检不会应用于 `new-jobs`。
