# tests/ 目录指南

## 目录职责

承载 BOSS 业务动作、CLI、配置、doctor、数据库、LLM 合同、离线加固、脚本工具及回放测试的标准库 unittest。`actions/device` 独立测试已按项目决定移除，设备集成行为由 BOSS/CLI/doctor 覆盖。全部测试使用合成夹具、临时库与替身；缺本机语料时按既有约定显式 skip，skip 不计为覆盖通过。

## 当前结构

根文件：
- `test_boss_navigation.py`：B0 识页/通知/返回、启动/进入后暂态 unknown 有界重读到 jobs/messages、`open_messages` unknown `before` 不复用、持续 unknown/登录/弹窗/非 BOSS 仍按原合同失败、trace 父子关联与 `read_page_snapshot` 实际 `page_kind`、顶部标签分类、简历发送成功后系统行（含「您的附件简历…已发送给Boss」，请求行不算）、海外 HR 跨境简历同意框（「确定与对方交换简历吗？」识别与唯一确认）、交换确认框、真实弹窗与内嵌卡区分、消息流内嵌附件请求卡唯一标题/唯一可点击 `tv_dialog_btn_right`「同意」解析与单次同意点击（重复/不可点击/缺失/身份不符零点击，不误点拒绝或普通弹窗）、已知“求职防骗提醒 / 谨防假offer”弹窗精确识别/作用域/无 dialog 资源 DIALOG 分类/相似与其它弹窗拒绝、ChatRoomActivity 空/损坏 `<hierarchy/>` 抛 `empty_ui` 与非聊天 Activity 原语义、XML 失败与空层级仅聊天 Activity `visual_only` 降级、`expected_surface="anti_fraud_info"` 单次点击与新鲜复核、固定安全 BACK 仅对视觉确认弹窗且不点坐标（post-BACK 读回 `invalid_output`/`empty_ui` 返回 visual_only 良性确认）、恢复候选的语义/唯一性/陈旧/歧义/unknown 边界；含 `return_to`/`tap_chat_shortcut`/`confirm_chat_shortcut`/`tap_inline_attachment_consent` 的 `before` 复用守卫、失效回退与单次点击断言。
- `test_boss_jobs.py`：B1 视口、来源、方向/预算、点击区可见性、最新 XML 唯一重定位、partial 详情、字段差异以详情为准、角色/客户公司归一、代理公司排除及同次取证。
- `test_boss_cleanup.py`：B4 唯一目标、身份不足/歧义零删除、菜单外框/邻接/同包同 Activity、专有 UNKNOWN 确认框的精确联系人及唯一按钮、拒绝分支关闭菜单、删除后目标消失与非空邻居锚点、`confirm_clicks≤1` 和 unknown 不重放；素材为合成坐标/XML，不能用真实身份取代。
- `test_boss_messages_package_compat.py`：`actions.boss.messages` 拆包后的兼容导出、旧单体模块已删除、每个函数/类只在唯一子模块定义且 `__all__`/测试 patch 锚点保持；行为用例见 `test_boss_messages/`。
- `test_config.py`：仅 `.env` 配置、系统环境忽略、默认/覆盖、未知键与非法值、清理天数正整数合同。
- `test_llm_recovery.py`：恢复请求/响应严格合同、候选绑定、`anti_fraud_info_dialog`/`page_restored` 判读绑定校验、PNG 多模态与传输前拒绝、请求 User-Agent；另含新职位 CLI 同次取证。
- `test_llm_visual_review.py`：逐帧视觉审核、输入任务/业务数据分离、控件绑定、观察校验、简历确认/请求中及路由。
- `test_llm_resume_html.py`：七板块/排序/兜底、隐私事实排除、转义/无外部引用、确定性及输入不变、虚构模板；`apply_resume_data` 的默认未确认降级、`preserved_ids` 原样保留既有事实/冲突拒绝与顶层虚构占位 `preferences`/身份披露行为保留；另检查 resume-interview skill 三入口与确认后可答合同。不读取真实画像，不替代打印/ATS 实测。
- `test_llm_resume_import.py`：Markdown 候选板块映射、稳定 ID/续行、联系方式拒绝和条数边界，候选全部待确认。
- `test_llm_profile_extract.py`：人工已核验答复的候选抽取、数字溯源、去重、错误透传和无效输出稳定码。
- `test_replay_gate.py`：暂存文件相关性、unittest 摘要、钩子内容/卸载保护的纯逻辑，不跑子进程或碰真实 hooks。
- `test_test_discovery.py`：只读守卫；扫描 `tests/` 下含 `test_*.py` 的子目录，缺少 `__init__.py` 时失败，并断言根 `unittest` discovery 入口可递归到达 `test_database` 与 `test_workflows`。

测试子目录（含 `test_*.py` 的目录均有 `__init__.py`，由根 discovery 递归发现）：
- `test_workflows/`：工作流合同、身份/语义/筛选（含职位身份唯一候选历史 recruiter 缺失补齐、多候选/招聘者冲突拒绝）、通用岗位方向分级与顶部动作门控（含后续内嵌请求卡保留会话岗位上下文、无岗位上下文纯请求卡保守不确定）、内嵌附件请求同意与已发 holding 显式目标恢复（含作用域租约隔离、假确认清理、误结案重开、unknown 不重放与并发准备/预留）、等待/人工审核文本截断引导语边界（生成、决策结果与回复节点回退安全等待句）、Inbox 与记录层回归（含 confirmed-sent 本地历史锚点/新增后缀核对、发送后证据只读兜底正反例与自动只读已送达收敛/送达状态门槛），共 437 个测试方法；`workflow_test_helpers.py` 提供拆分后共享夹具与回复节点执行器；`test_records_package_compat.py` 与 `test_cleanup_helpers_split.py` 分别校验 `workflows.records` 拆包兼容/无重复定义、`message_cleanup_helpers` 与 `nodes_actions_helpers` 纯 helper 迁移及旧入口/patch 兼容。详细索引见 `test_workflows/AGENTS.md`。
- `test_cli/`：参数/路由/输出/退出码/脱敏/设备锁及 Inbox/profile/workflow 集成，共 266 个测试方法；`_runner.py` 提供隔离临时目录 CLI 运行辅助，`_cleanup_helpers.py` 提供清理测试共享合成设备动作。按主题拆分为 `test_main.py`、`test_doctor.py`、`test_query.py`、`test_workflow_command.py`、`test_unread_workflow.py`、`test_cleanup_workflow.py`、`test_cleanup_delete.py`、`test_chat_shortcut.py`、`test_auto.py`、`test_inbox_local.py`、`test_inbox_reply.py`、`test_inbox_verify.py`、`test_inbox_reconcile.py`、`test_integration.py`、`test_profile.py`、`test_new_jobs_evidence.py`。详细索引见 `test_cli/AGENTS.md`。
- `test_boss_messages/`：B2 沟通/发送与 B3 列表/筛选/聊天读取/定位测试拆分包（140 方法），含 `helpers.py` 共享合成夹具和 `__init__.py` 兼容导出；覆盖行分类不因预览词误判、聊天消息方向/类型/正文解析（含卡片/名片/PK 行、元数据 SYSTEM 归类、明确送达状态 `delivery_status` 与独立状态行不破坏发送差分/不跨卡附着）、聊天默认单次滚动/消息视口内手势边界/trace 脱敏、角标/截图未读证据（短列表缺筛选控件按未筛选）、列表顶部可见 `et_input` 搜索框边界证据（隐藏/滚离/离屏/行内/输入态/非消息页不误判）、列表滚动（短列表无筛选控件滚动无变化保留 `filter_control_absent`/页脚 `bottom_reached=True`/视口签名、顶部搜索框 `top_reached=True` 及滚离顶部不误报）、筛选应用/恢复（短列表零点击只读确认）、`before` 复用、草稿保护与单次发送核验、恢复 IME 后键盘仍弹出时安全收起/未知不误按键与后续滚动不污染输入框、开聊进入含通用 `tv_desc`/`tv_reason`/`btn_go`/`iv_close` 字段的聊天页仍成功且不误判建议层、普通聊天/详情/弹窗通用字段返回 absent、不匹配建议弹层独占容器/标题缺失或不符/结构歧义保守失败/只关闭跳过/遗留现场恢复。索引见 `test_boss_messages/AGENTS.md`。
- `test_hardening/`：纯合成离线加固层（23 方法）——页面解析/稳定性边界、LLM 结构化输出与 HR 重算合同、提示注入对抗约束；不读 `data/`/`.env`、不连设备/模型/网络。索引见 `test_hardening/AGENTS.md`。
- `test_scripts/`（共 51 个测试方法）：`test_sync_skills.py`（4 方法）校验 `scripts/sync_skills.py --check` 的一致/差异退出码、差异输出、只读不变性与当前仓库一致性；`test_test_gate.py`（15 方法）纯离线校验 `scripts/test_gate.py` 的 skip 清单加载与子集/strict 比较、未登记 skip、原因变化、清单缺失/损坏、重复项，以及可选 `--timing` 关闭默认合同不变、开启后完整测试 ID/耗时/子测试次数、完整模块路径区分同名文件与稳定排序、失败/错误/skip 计数一致和单行确定性计时 JSON，不运行全量套件；`test_check_local_preferences.py`（22 方法）用临时 Git 仓库与虚构偏好校验本机偏好 schema/合并/忽略与脱敏输出，含 `preferences: null` 未配置与重复键/非有限数/BOM/过深嵌套 JSON 反例；`test_check_public_privacy.py`（10 方法）验证公开隐私 lint 路径与偏好值泄漏检查、`test_gate` 接入及 CLI 输出。索引见 `test_scripts/AGENTS.md`。
- `test_database/`：数据库回归入口 `test_database.py`（29 方法），已通过 `__init__.py` 纳入根 discovery；覆盖 +08:00 时间/旧库写入/迁移、Inbox pending 投影与 `unread_review` 审核项投影/脱敏/show/关闭隐藏、operation 计数回填，以及 pending 视图下线、run_detail 改名、会话唯一约束重建与迁移幂等；不对真实库运行。
- `test_doctor/`：doctor 数据类、只读 ADB 合同、Windows 子进程和运行期故障分类（26 方法）；见其 AGENTS.md。
- `test_market/`：Job Supervisor 市场分析及评测测试（60 方法），只使用纯合成数据与临时路径；目录索引见 `test_market/AGENTS.md`。
- `support/`：共享纯合成测试基础夹具，只组织合成输入与确定性等待/数据库模板，不访问设备、模型或业务数据。`fakes.py` 提供内存快照设备 `SnapshotDevice`（可选 `advance_on_dump=False` 读页后推进/瞬态页序列，`swipes` 记录手势起止坐标与时长，`commands`/`ime_shown`/`ime_shown_reply`/`ime_shown_on_restore`/`ime_dismissals`/`on_ime_dismiss` 提供最小 IME 可见状态与收起回调；保留 `dump_error_at`/`dump_snapshots`/`swallow_first_tap`/`on_back` 等既有注入点与默认行为）；`xml.py` 提供合成 XML 构造器（既有列表/弹窗/聊天/详情默认输出不变，新增 `chat_message`/`chat_viewport` 参数化方向/类型/稳定 ID/边界与残片，`generic_overlay_fields` 通用 `tv_desc`/`tv_reason`/`btn_go`/`iv_close` 字段，`job_match_suggestion_sheet` 独占容器 `cl_match_sheet` 与标题/关闭按钮/说明变体，`inline_attachment_consent_card` 内嵌附件请求唯一/重复/不可点击「同意」）；`factories.py` 提供隔离 trace/页面/设备上下文；`clock.py` 提供确定性测试时钟 `FakeClock`（默认固定 `now=1000.0`，兼容既有 `_FakeClock`）、`deterministic_clock` 上下文（进入时以真实 `time.monotonic()` 初始化并退出恢复原 `time.monotonic/sleep`，兼容显式 patch 嵌套）、`with_deterministic_clock` 装饰器与 `ClockTestCase` 基类（每测重建并恢复，避免污染其它测试；仅用于不依赖真实时间区间的单线程测试，线程并发/真实等待测试仍保持真实 sleep）；`database.py` 提供 `schema_db()` 进程内缓存的当前 `SCHEMA_PATH` 序列化字节模板（首次经 `open_db(":memory:")` 与 `serialize()` 生成，不落静态文件）和 `initialized_db(path, initialize=True, create=True, timeout=5.0)` 快速文件库初始化（仅目标不存在且父目录可写时写入模板后 `open_db(path, initialize=False, create=False)`；已存在、目录、非法路径、异常或任一开关关闭均回退原 `open_db` 语义）；`state.py` 提供 `dirty_db`/`legacy_schema_sql` 与 operation/decision/job/job_alias/job_discovery 等最小临时 SQLite 脏状态种子夹具（自动清理临时目录，不碰正式库），供跨 operation/跨 job 场景复用。
- `replay/`：catalog/构建器/默认只读 ReplayDevice/预筛与四域回放（77 方法）；`sequence.py` 提供独立版本的帧序列加载与分类写签名转移，`sequence_fixtures.py` 默认提供九帧与严格 dialog 合成帧/临时 catalog helper。本机只读回放通过 `load_catalog_cached`/`catalog_usable_cached` 与只读 XML 正文缓存复用进程内结果，临时合成 catalog 和 loader 负例仍走非缓存入口。无本机语料时依赖语料的 corpus 用例显式 skip，合成 dialog 用例不 skip；详见其 AGENTS.md。
- `testdata/`：长期纯合成黄金数据及 AGENTS.md/CLAUDE.md；`hr_reply_golden.json` 覆盖意图/待办/披露/证据（含 28 个合成案例：虚构占位偏好驱动的岗位匹配/不确定/婉拒、局部固定模板、敏感承诺 `commitment_requires_human` 与混合句双原因码），`resume_profile_golden.json` 覆盖简历板块/排序/handling/transfer/转义，`market_golden.json` 覆盖 20 个 JD 抽取、6 份画像映射与生产聚合管线评测，可选字段仅依据 JD 明示事实，`role_family` 不参与评分。`expected_skips.json` 是纯合成的无本机语料固定 skip 清单（当前 47 项，仅测试 id + 固定原因），供 `scripts/test_gate.py` 一次运行守卫，不含路径/正文/身份。人物、机构、项目、奖项、数值和时间均须虚构。

- `AGENTS.md`：本目录职责、文件索引、约束与验证入口。
- `CLAUDE.md`：仅通过 @AGENTS.md 转引本指南。

## 现行验证合同

- 删除/发送回归必须验证业务结果、动作次数与持久化审计；unknown 或可能生效不得重放，失败不删后续条，确认只点一次，不得为全绿削弱这些断言。
- 会话身份为公司+联系人、缺公司依次为联系人+职位、联系人+预览 SHA-256（有公司时职位不参与）；淘汰会话 ID 不参与。`send_text` 默认身份校验与显式 `verify_identity=False` 都保留机械发送核验；新职位以详情/聊天实读字段为准，测试不得恢复已经淘汰的展示字段比对。
- XML 全文明确时零输入视觉调用；歧义救援通过才允许点击前预留及单次发送，拒绝零发送。已答断点 superseded、身份不可判定 not_performed；图状态/检查点不得包含聊天正文、草稿、截图字节或设备对象。
- 薪资/附件/联系方式固定回复仍保留披露、数字、长度及混合受保护原因边界；固定确认句按顶部授权生成，无需动作 performed，不得保留旧“必须 performed”的期待。disclosure unknown 按未披露追加声明一次；默认披露明确“求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能）”并保留项目实现链接 `https://github.com/bin448482/job-agent`，默认固定招呼为同身份措辞的个人主页 `www.miidea.top` 版且不含 GitHub 项目链接/“项目实现”；程序同时检查同会话采集/已同步新增后缀和业务库已记录/已核实出站，已有披露句或批准项目链接后不再重复追加，当前草稿重复的披露句会去重，仅首页招呼不算已发项目链接；用户自定义披露原样保留，legacy Mapping 兜底使用新默认披露句；披露句内链接数字不计入确认语正文的禁数字边界。
- 正式 `response_mode` 仅 `draft`/`none`/`human_review`/`intent_and_todo_only`；`decision_pending` 只能作黄金集策略注记。候选人拒绝同时锚定目标入站及拒绝出站；未配置档期事实不可作为可答输入。

## 验证方式与限制

在仓库根运行 `python -m unittest discover -s tests -v` 一个入口即可覆盖全部测试（`tests/test_workflows/`、`tests/test_cli/`、`tests/test_boss_messages/`、`tests/test_database/`、`tests/test_hardening/`、`tests/test_scripts/` 等全部子目录已由各自的 `__init__.py` 纳入，标准开发入口），无需另跑工作流或 CLI 专项。Skip 清单门禁用 `python scripts/test_gate.py --manifest tests/testdata/expected_skips.json --strict-manifest -q`（无本机语料时一次运行与根 discovery 相同测试集，实际 47 个 skip 必须与清单精确一致，未登记/新增 skip、原因变化或清单项缺失均失败；CI 使用带 `-v` 的同一 strict 口径）；本地带本机 `data/` 语料时可运行 `python scripts/test_gate.py --manifest tests/testdata/expected_skips.json -v`（非 strict，允许实际 skip 少于清单，含 0 skip），skip 不计为通过。当前基线（本工作树，无本机回放语料）：1383 收集、1336 通过、47 个缺本机回放语料 skip、0 失败；带本机语料的环境沿用既有 skip 为 0 记录。独立模块可用 `python -m unittest tests.test_llm_resume_html -v`、`python -m unittest tests.test_workflows.test_contract_filter -v` 等定向入口；CI 另显式运行 `python -m unittest discover -s tests/test_hardening -v` 固化纯合成层。历史方法数、参数场景数、实机观察和回放帧规模仅留本机忽略归档，均不是当前测试计数或整体验收结论。

合成 ADB/XML/mock 和回放全绿不能替代手机实机验收。新职位/未读/清理整体实机验收仍未完成；真实删除和底部 30 天以外历史未证明。只读回放、缺失语料 skip 和业务实机范围须分别报告，不把历史失败/通过数当当前结论。

回放序列定向命令：`python -m unittest tests.replay.test_catalog.SequenceLoaderTests tests.replay.test_device_replay.VirtualReplayDeviceTests -v`；未读图预演命令：`python -m unittest tests.replay.test_unread_graph_replay -v`；回放子集门禁：`python scripts/replay_gate.py`。新增检查不因缺语料 skip；写操作只推进替身的内存帧，业务记录与 checkpoint 位于测试临时目录，不调用 ADB、网络或正式数据库。

## 工作流测试约定与同步维护

- 工作流开发期可执行单元检查只用临时本地文件，不加入仓库；既有检查目录在索引中如实列出，不授权新增长期工作流检查。
- 纯合成且不含真实聊天、个人资料、凭据或 `data/` 内容的长期 HR 黄金数据可在 `testdata/` 提交，这是临时检查规则的精确例外；可执行工作流检查仍不得提交。
- `replay/` 属于长期测试代码例外，有独立指南；语料/catalog 不得提交，缺失显式 skip，回放通过不构成实机验收。
- 新增、删除、改名、移动测试或调整覆盖合同，必须同步本索引及根 `AGENTS.md`，维护对应子目录索引；变更报告区分方法数/参数场景数，说明新增/修改/删除原因和实际结果。
