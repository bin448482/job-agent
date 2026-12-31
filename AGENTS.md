# job-agent 项目指南

## 一、项目基本信息

- **项目名称**：job-agent，依据根目录 README.md 的标题确认。
- **用途与当前范围**：跨平台求职投递辅助；核心流程已有真机现场运行记录（新职位批次核心流程跑通并发送固定招呼；未读 HR 主流程含整批消费会话、语义判断、按授权执行和真实发送回复；消息 Inbox 人工回复与核对收敛、消息清理正式删除），但剩余边界和异常情形仍待确定性验收覆盖，不能宣称所有情形已整体通过。验收口径以确定性门禁为准（设备接口合同测试、固定页面回放、直连测试手机的设备层测试和离线合成黄金集），不依赖真实手机/HR 的不可控输入；真实 BOSS 手机运行只作现场观察、发布冒烟与问题发现，不作为验收通过必要条件，也不把离线结果冒称为“真机通过”。
- **本仓库自身的技术栈与运行环境**：运行时使用 Python 标准库、Pydantic v2、SQLite、Android SDK Platform-Tools ADB；自动检查使用标准库 unittest。开发期 `evals/promptfoo/` 另需 Node.js/npm 和固定版本 Promptfoo，不进入运行时依赖。
- **消费方运行环境**：`actions/device/` 提供设备原语（原第一层 D0–D3 设备接口）；`actions/boss/` 提供 B0导航、B1职位、B2沟通发送、B3会话读取、B4会话删除；`workflows/boss/new_jobs.py` 编排新职位批次，`workflows/boss/unread_messages.py` 编排未读 HR，`workflows/boss/message_cleanup.py` 提供只读 dry-run 清理扫描与有删除副作用的正式清理批次；CLI 入口为 `python -m cli workflow new-jobs --serial SERIAL [--manual] [--evidence-dir DIR]`、`python -m cli workflow unread-messages --serial SERIAL [--db PATH] [--max-conversations N]`、`python -m cli workflow cleanup --serial SERIAL --dry-run` 和 `python -m cli workflow cleanup --serial SERIAL --delete`，均输出单行 JSON；`--evidence-dir` 仅把 B1 open_job 同次点击前后证据写入忽略的本机目录；`new-jobs` 仅在真实职位详情/弹层识别并仅关闭“与职位要求不匹配”建议层（`btn_go` 不点）记 `not_performed`/`job_match_suggestion` 跳过，成功进入聊天页（`CHAT`）后聊天卡片等 `tv_desc`/`tv_reason`/`btn_go`/`iv_close` 通用字段不误判建议层并继续发送首页版固定招呼/写 `send_text`/`job_completed`；入口对遗留 unknown `conversation_start` 尽力只读核对身份后安全关闭收敛/跳过，恢复失败（如手机停在聊天页、现场不在目标职位详情/页面未知/身份不符/证据不足/冲突）保持 unknown 零写库不重放（如 job191/decision 1545 保留 unknown），不全局阻塞批次，扫描时按待核对跳过该职位并继续其它职位（离线合成实现，未实机复验）。`cleanup` 必须在 `--dry-run`（只读扫描）与 `--delete`（正式删除：已读筛选、先审计后删除、unknown 停止、恢复筛选）之间显式二选一，互斥且缺省返回 `mode_required`；B4 删除动作已合入 main 并有合成回归；`cleanup --delete` 已真机实际执行并成功删除超期会话（本机数据库记录保留），但整批仍可能返回 `partial / top_not_verified`（列表顶部覆盖未证明），列表底部约 30 天边界未证明，完整扫描覆盖尚未全量验收。
- **入口与模块关系**：README.md 是项目说明入口；新职位批次状态见 `docs/BOSS直聘_新职位批次工作流_实施计划.md`，未读 HR 语义及工作流状态见 `docs/BOSS直聘_未读消息工作流_实施计划.md` 和 `llm/AGENTS.md`，消息清理（只读 dry-run 与正式删除）状态见 `docs/BOSS直聘_消息清理工作流_实施计划.md`。数据库继续使用现有 SQLite 七表。
- **项目约束与已知限制**：**单人单项目边界**——同一个项目目录只支持一个人使用，不支持两个人共用同一个项目目录；多人共用一台开发机时必须各自独立的项目目录/独立 checkout（或独立副本）和独立的 `.env`、业务数据库、`llm/profile/` 画像、trace 日志与 `data/` 输出。`--profile`/`--db` 只是同一使用者管理多份画像/数据库的局部选项，不是多人共用目录的隔离方案；当前 `.env` 只有一份且含模型配置，`new-jobs` 拒绝 `--db`，`inbox`/`cleanup`/`auto run` 等不能完整按用户切换数据，默认画像、日志、`data/profile`、`data/resume`、`data/reports`、`data/evals` 仍是项目级共享路径，代码没有多人共用目录拦截。配置只读 `.env` 文件，不读取系统环境变量；BOSS 新职位批次默认 `BATCH_SIZE=5`、`DAILY_JOB_LIMIT=10`、`JOB_COOLDOWN_MINUTES=30`；其固定招呼默认使用通用句（含个人主页 `www.miidea.top`，不含 GitHub 项目链接；项目实现链接保留在 HR 回复后的披露句），可由本机画像 `new_job_greeting` 覆盖，不调用 LLM，也不要求 `LLM_*` 配置；消息清理保留期默认 `MESSAGE_CLEANUP_DAYS=7`（正整数天，严格按 N 个 24 小时计）。本次未操作真实手机、正式业务库、真实 LLM 或发送真实消息；promptfoo 正式评估仅用合成黄金集，模型配置由所选项目根目录 `.env` 提供，结果写入同根忽略的 `data/evals/`。README 引用前身项目 job-application-openagent 仅作背景，不是本仓库依赖。.gitignore 忽略 data/、.env、*.local.json、llm/profile/*.local.json、llm/profile/private/、.venv/、venv/、Python 缓存和字节码；真实用户画像和真实问答语料只留在本机，禁止提交。

## 二、根目录索引

- .gitignore：忽略 Python 缓存与字节码、虚拟环境、本机 data/、.env 和 *.local.json；用于避免本机数据与密钥进入 Git。
- .env.example：本机配置模板，包含批次参数、未读 HR 的 LLM 及可选 grader 配置键；配置模块只读取 .env、不读取系统环境变量。
- README.md：项目定位、需求状态、开发纪律及本机开发环境说明。
- LICENSE：项目自身使用的 MIT License；第三方 vendored 组件许可另行保留。
- CONTRIBUTING.md：开源贡献指南，含本地检查命令与公开仓库脱敏规范（禁止项、虚构示例、截图/日志打码、泄漏处理），与 README 快速开始互补。
- SECURITY.md：私有漏洞报告、敏感信息处理、支持范围和响应预期说明。
- .github/：GitHub Actions 工作流与 PR/Issue 模板；CI 合同见 .github/workflows/AGENTS.md，密钥扫描配置见根目录 .gitleaks.toml。
- AGENTS.md：本项目全局工作规则与项目事实索引。第三部分的规则原文依据外部初始化提示词维护；修改该规则时须同步维护母本及已生成项目文档。
- CLAUDE.md：仅通过 @AGENTS.md 引用本文件，供 Claude Code 加载同一套规则。
- docs/：文档目录；第二层入口为 BOSS直聘_第二层业务动作_设计说明.md，第三层入口为 BOSS直聘_新职位批次工作流_实施计划.md，零背景新用户引导见 job-agent_新用户引导_说明.md，测试验收体系与遗漏见 job-agent_测试验收体系_说明.md，剩余验收计划见 job-agent_剩余验收任务_实施计划.md，skill 管理见 Skill管理与Agent配置指南.md；文件索引和维护约束见 docs/AGENTS.md。
- docs/BOSS直聘_第二层业务动作_设计说明.md：BOSS 导航、职位、沟通、会话读取与清理动作的范围和证据要求。
- docs/BOSS直聘_新职位批次工作流_实施计划.md：新职位批次的命令、行为边界及验收状态。
- docs/BOSS直聘_未读消息工作流_实施计划.md：未读采集、语义决策、授权动作及异常恢复边界。
- docs/BOSS直聘_消息Inbox工作流_实施计划.md：本地 Inbox 的查看、核对、补充、回复（含发送后 `send_text` 最终 XML 只读兜底）、显式确认与 `--auto-verify-sent` 自动只读已送达收敛（页面须明确送达/已读）及关闭。
- docs/BOSS直聘_消息清理工作流_实施计划.md：只读扫描与正式删除的条件、审计及限制。
- docs/BOSS直聘_自动工作编排_设计说明.md：`auto plan` 调度建议与 `auto run` 执行边界。
- docs/BOSS直聘_聊天顶部入口工作流_实施计划.md：当前会话的发简历、交换联系方式和取消预览操作。
- docs/job-agent_画像初始化与增量补充_设计说明.md：资料导入、事实确认、增量补充和简历 HTML。
- docs/job-agent_个人偏好自定义_设计说明.md：公开代码与本地忽略偏好的边界、偏好文件路径/JSON schema/占位模板、校验与隐私 lint 命令、新增偏好维度开发流程、CI 门禁及已知限制（不含真实偏好值）。
- docs/job-agent_个人偏好自定义_配置模板.json：公开偏好模板（仅虚构占位值）；独立 `data/preferences.json` 与本地 profile 顶层 `preferences` 共用同一套 schema（`schema_version`/`role_preferences.priority`/`avoid`/`notes`/`reply_guidance`/`sensitive_topics`/`disclosure_note`）；渲染/校验与隐私扫描由 `scripts/check_local_preferences.py`、`scripts/check_public_privacy.py` 及 CI 执行。
- docs/job-agent_黄金测试集与话术定制_使用说明.md：新用户画像话术定制、HR 回复修正闭环、黄金集入口与复验边界。
- docs/job-agent_JobSupervisor技能_实施计划.md：岗位样本池分析、个人差距报告及输入输出边界。
- docs/job-agent_回放语料库_实施计划.md：本机语料、离线回放门禁及验证边界。
- docs/job-agent_测试验收体系_说明.md：确定性验收分层、门禁命令、覆盖矩阵与已知遗漏；测试缺口整改实施计划见 `docs/job-agent_测试体系增强_实施计划.md`（2026-12-28 规划稿，含近期真机问题归类、夹具/脏状态场景/规则矩阵/回放与 skip 清单任务）。
- docs/job-agent_测试工程与冗余治理_调研报告.md：本地测试基线与性能分析、冗余候选及断言保留依据、后续治理与复验建议。
- docs/job-agent_剩余验收任务_实施计划.md：剩余验收任务的确定性门禁分层、任务排期、依赖与真机观察边界。
- docs/job-agent_新用户引导_说明.md：零背景新用户首次接触引导、默认策略（未读五类动作默认全开、不追加确认、用户说自动运行即真实执行 `auto run`）、各工作流真实边界、手机可随时断开与 unknown 处理、隐私数据流及执行后汇报，与 `job-agent-onboarding` skill 同一套语义。
- docs/Skill管理与Agent配置指南.md：skill 入口、同步副本和维护流程。
- docs/数据库_ER图.md：当前 SQLite 业务库的实体关系概览。
- docs/数据库_Schema_设计说明.md：表结构、索引、视图及迁移边界。
- actions/：平台业务动作包，当前含 BOSS 实现，猎聘待实现；设备原语（原第一层设备接口）已并入 `actions/device/`，不再作为独立顶层包；模块文档见 actions/AGENTS.md。
- actions/boss/：BOSS B0导航、B1职位读取、B2沟通发送（含仅在真实职位详情/弹层识别“与职位要求不匹配”建议层、仅点唯一 `iv_close` 关闭跳过、普通聊天页通用字段返回 absent 且 after-effect 不误判建议层、遗留现场 `recover_job_match_suggestion` 身份/证据核对）、B3配对截图/XML的会话读取（消息明确送达/已读状态 `delivery_status` 解析）、未读筛选应用/恢复、聊天顶部发简历/换微信/换电话与确认、消息流内嵌附件请求唯一可点击“同意”单次点击（精确标题+唯一 `tv_dialog_btn_right`，不点拒绝/普通弹窗）、内嵌卡与真实弹窗区分、精确识别已知“求职防骗提醒 / 谨防假offer”信息弹窗（`navigation.anti_fraud_info_dialog` 要求精确标题+副标题+共同作用域内唯一可点击“知道了”或唯一已知关闭控件且无其它带标签可点击控件，ChatRoomActivity 上无独立 dialog 资源也识别为 DIALOG；`acknowledge_dialog(..., expected_surface="anti_fraud_info")` 点击前按新鲜 XML 复核精确弹窗与边界只点一次；`dismiss_anti_fraud_visual` 仅对视觉合同确认的精确弹窗在 BOSS ChatRoomActivity 执行一次固定安全 BACK 并重读，不按坐标点击控件）、ChatRoomActivity 空/不可解析 `<hierarchy/>` 的统一页面读取（含识页/开消息/读聊天/取证）抛 `empty_ui` 且 page 为带 `empty_hierarchy`/`chat_activity` 标记的 UNKNOWN，不伪装成空聊天页；`capture_recovery_evidence` 在聊天 Activity 的 XML 采集失败/空层级时仅降级为 `visual_only` 截图证据供视觉精确复核（其它页面/前台保持原错误）、共享页面/列表/错误类型与统一 facade（会话行分类不让预览正文中的 system/新职位等词把明确 HR 行降级为 SYSTEM，真正无 HR 结构的系统卡片仍跳过）；短列表消息列表解析在存在 RecyclerView 且 XML 明确无筛选控件/容器时判未筛选（filter_active=False/filter_source=unfiltered、保留 filter_control_absent），筛选控件存在但选中态不明仍 filter_state_unknown，Inbox/未读收尾恢复/拒绝删除/清理共享该判定；消息列表顶部唯一可见 `et_input` 搜索框（行外、屏幕内、RecyclerView 上方、占位符 `搜索联系人、公司、聊天记录`）作为 `top_visible` 顶部边界证据，隐藏/离屏/行内/输入态/非消息页不误判，滚离顶部搜索框消失后不报顶部；模块文档见 actions/boss/AGENTS.md。
- actions/device/：actions 内部的 Android ADB 设备原语（原第一层设备接口），含设备发现/绑定、读取、基础操作、文本输入与输入法恢复、结构化错误、JSONL trace 与只读 doctor；模块文档见 actions/device/AGENTS.md。
- config/：.env 驱动的配置加载、默认值与校验；模块文档见 config/AGENTS.md。
- database/：数据模型、查询接口和 SQLite 表结构；当前七表、一视图，pending 会话视图/查询已下线，运行明细列为 `operation_records.run_detail`，`workflow_decisions` 记录主体类型与授权来源，`jobs` 不含已删除死列；旧库结构迁移见 `scripts/migrate_database.py`；模块文档见 database/AGENTS.md。
- workflows/：实现 BOSS 新职位批次与未读 HR 正式持久化 LangGraph（前台判定、筛选、循环采集、语义判断、顶部三动作、文本回复、异常恢复与收尾）、每次采集独立保存当前可读聊天快照与读取范围、七表记录、HR 语义适配（含通用偏好驱动岗位分级 `workflows/boss/role_fit.py`：从本机忽略配置加载可选 `role_preferences.priority`/`avoid` 词项与画像 `salary_floor_k`，结合岗位标题/公司/职责/薪资/合同做保守 matched/uncertain/mismatch 分级；无偏好时中性默认不按行业岗位过滤；命中优先词且未命中排除词为 matched 但意图仍由 LLM 判断、不自动 interested，命中排除词且未命中优先词覆盖为 declined/draft 中性固定婉拒、`role_mismatch` 与跳过顶部三动作，混合命中、配置偏好但未命中优先词、低于薪资底线或缺岗位上下文证据保守 needs_human 并跳过动作，词项不作职业方向的通用事实不会自动 interested；敏感承诺、受保护子意图、缺失事实与顶部动作最终门控保持不变，仅允许最终 matched+未跳过、LLM 原始纯附件/联系方式单一人工分支且无缺失事实时执行顶部动作）及异常弹窗取证/断点续接：`workflows/boss/unread_recovery.py` 只在 XML 精确匹配已知防骗弹窗时点击其弹窗内唯一关闭控件一次；XML 采集失败/空层级时以截图证据调用受限 `ui_recovery` 合同（新增 `anti_fraud_info_dialog`/`page_restored` 判读与固定 `cand_anti_fraud_dismiss` 候选，仅精确弹窗可触发一次固定安全 BACK，关闭后重读 XML 或经视觉确认正常聊天页恢复才继续同一轮采集），未知/相似文案/按钮缺失/多候选/额外确认或权限登录支付类弹窗一律零动作暂停，`anti_fraud_modal_dismissed` 跨检查点防重复且仅在确认页面真正离开弹窗并恢复为无弹窗/空层级/仅截图标记的普通聊天或消息页后才清除（仍停留弹窗/title-only/歧义/未确认页保留标记不重复点击），`empty_ui` 等空/不可解析层级在识页/开消息/采集/续接真实入口进入同一恢复，`scan_list` 等入口保持原触发恢复阶段，不再因此类已知弹窗产生 `capture_needs_review`；恢复成功后回到原采集/打开/读取步骤继续处理会话，页面未恢复保持稳定暂停与脱敏审计；未读会话间复用刚读列表与打开视口减少重复列表/聊天读取，未读筛选下接受红点/角标 unknown 的完整 HR 行并按既有滚动/边界合同覆盖首屏外会话，旧“全部”列表、矛盾/裁切行或恢复后残留未处理未读行报 `partial/list_coverage_unproven` 而非 completed，发送前可凭业务库已核实的失败自动输入哈希安全替换遗留草稿（离线实施，待确定性场景验收覆盖）；`workflows/boss/new_jobs.py` 在打开/开聊/发送前按同一可选偏好分级过滤列表卡片与详情（明确不匹配/不确定跳过并记 `job_role_filter`、结果含 `skipped_role_mismatch`/`skipped_role_uncertain`，只给 matched 偏好岗位发首页版招呼）、职位身份解析在唯一同 title/company 候选（别名或 fallback）历史 `jobs.recruiter` 为空时补齐当前招聘者并复用职位、多候选/空 recruiter 冲突仍 `job_identity_ambiguous`、非空招聘者不一致按 `job_recruiter_mismatch` 拒绝且更新 SQL 只补空不覆盖已有非空招聘者、识别不匹配建议层跳过、开聊进入聊天页后继续发送首页版招呼并写 `send_text`/`job_completed`、在打开/详情后/开聊后发送前按会话键识别同一会话已由其它职位核验或处理中的重复职位并写 `job_duplicate` 跳过（不重复开聊/发送、不产生新 unknown；结果含 `skipped_duplicate`，既有 `send_text=unknown` 重复职位原记录保留不重放且不阻塞其它职位）、并在入口对遗留 unknown `conversation_start` 尽力做只读身份/冲突校验与现场关闭原子收敛（失败如聊天页现场保持 unknown 零写库不重放并继续其它职位，不全局阻塞，离线实施未实机）；`workflows/boss/message_cleanup.py` 提供消息清理只读 dry-run 扫描与有删除副作用的正式清理批次；`inbox reconcile-reply --auto-verify-sent`（单条/`--all` 批量）与 `auto run` 预检（`reply_unknown_preflight`）在只读验证本地历史锚点/唯一原文哈希/明确送达状态后自动收敛 unknown 人工回复为 `auto_verified_sent`，失败保持 unknown 零写库且不阻塞普通流程，不自动 `confirmed_not_sent`；根目录 `auto_scheduler.py` 提供只读调度策略建议（未读 > 新职位 > 清理；`review_pending>0` 返回 idle/review_pending），`unread_classification.py` 提供未读 A/B/C/unknown/device 纯分类，`unread_review.py` 复用 `workflow_decisions` 持久 `unread_review` 待审核项（无新表/列），`auto_supervisor.py` 提供循环骨架（unknown 隔离并切只读且 needs_user、设备断开非静默停止；未读仅 completed 才清零优先级，A 类有界重试耗尽以 `unread_incomplete`+`needs_user` 停机，B/C 不重试以 `review_required` 非静默停机，均不降级到 cleanup/new_jobs），模块本身不直接执行任务，设备副作用由 `cli auto run` 串行调用现有工作流 CLI 完成；`workflows/decision.py` 仅保留 `WorkflowDecision` 决定值对象，旧通用外部决定管线与 `workflows/handlers.py` 已移除，真实 BOSS 工作流直接使用 `BossActions`/records；短列表缺筛选控件按未筛选后未读收尾恢复零点击确认、拒绝删除不再跳过，未读短列表无筛选控件滚动无变化时按方向同侧边界（up 需 `top_reached=True`、down 需 `bottom_reached=True`）判 `list_exhausted` 正常完成并带 `coverage_unproven=False`/`scan_direction`，down 未到底反向切 up，无同侧边界证明仍 `partial/list_scroll_no_progress`，其中顶部 `top_reached=True` 可由消息列表顶部可见 `et_input` 搜索框（占位符、行外、屏幕内、列表视口上方）证明、滚离顶部搜索框消失或隐藏/输入态不算；模块文档见 workflows/AGENTS.md。
- llm/：Pydantic v2 决策/画像合同（含 `HumanReasonCode=role_mismatch`/`commitment_requires_human` 与可选本机偏好模型）、`preferences.py` 偏好加载与决策上下文投影、外置提示词（`hr_decision_v2_20261229_3` 通用偏好机制/职责匹配/LLM 主导与安全边界）、合成模板、JSON 客户端、PNG 图像输入、共享预检及 Job Supervisor 受限语义抽取；模块文档见 llm/AGENTS.md，真实画像与真实偏好只留本机忽略文件。
- market/：Job Supervisor 样本池分析层，含只读岗位语料、版本化词表、受限 LLM 抽取、聚合/缺口矩阵与确定性报告（市场报告同时输出 Markdown 与单文件 HTML：HTML 默认用程序模板确定性生成（`--html-style default`），显式 `--html-style agent` 才交外部 agent 按统计摘要生成，`market html-verify` 校验结构/禁用标签/外链/必需章节与数字后才采用，`--html-style model` 由 CLI 调模型；单 JD 模式仅 Markdown）；正式 CLI 位于 `cli/commands/market.py`；画像标签映射使用按画像版本、词表版本和事实内容寻址的 `data/market/cache/profile_tags.jsonl` 缓存，并支持独立刷新；模块文档见 market/AGENTS.md。
- doctor/：只读环境检查（含可选 Node/promptfoo 状态与显式合成 LLM 探针）、默认未读 HR 共享预检、退出码/结果模型、安全本地修复、复用同一只读 ADB 合同的独立诊断、未读列表故障的有限运行期分类；模块文档见 doctor/AGENTS.md。
- cli/：`python -m cli` 命令行接口，含 Inbox list/show/dismiss/verify/reply/reconcile-reply（含 `--auto-verify-sent` 单条/批量自动只读收敛与原有显式确认）与纯本地 supplement 问题导出和已确认答案回写（不发送消息、不结清待办），统一同机 serial 设备互斥，以及只读 `market analyze`（标签抽取、确定性报告、忽略目录产物；JD 抽取和画像映射缓存独立，画像映射可用 `--refresh-profile-map` 刷新并在结果中披露来源/版本；HTML 默认用程序模板（`--html-style default`），显式 `agent` 才交外部 agent 生成并由 `market html-verify` 按摘要校验，`model` 由 CLI 调模型）；含 doctor check/fix（`doctor check --workflow unread-messages` 默认合成探针，`--no-probe-llm` 关闭；其他检查由 `--probe-llm` 显式开启，fix 不允许开启）、query、BOSS 新职位批次和未读 HR workflow JSON 入口、单会话回复入口 `unread-reply --conversation <conversation_key|item_id>`（必填，`--authorize-replies` 默认开启，可用 `--no-authorize-replies` 关闭，当前视口无 HR 文本入站时有界上滑到最近入站视口并以重算键为目标，不补读完整历史、不删除；顶部三动作按授权执行，默认开启；显式目标存在旧版 matched 附件/联系方式 holding 且同入站为纯原因 pending 待办、仅被旧 holding 出站对账误结案 answered 的待办或无自身作用域发送动作的假确认记录时，先幂等修复假记录/重开待办，允许绕过 already_answered 执行顶部动作（含内嵌附件请求唯一同意，已真实完成动作不重做），新确认用独立作用域租约真实输入发送并经唯一新增出站核验后只写一次确认/结案，保留旧 holding 与新确认审计且不放宽正常已真实回复/unknown 不重放边界）、`cleanup --dry-run` 只读清理与 `cleanup --delete` 正式删除入口；未读工作流支持 `--db PATH`、`--max-conversations N`；打开未读会话已消耗未读状态，故 `--authorize-replies/--authorize-resume/--authorize-wechat/--authorize-phone/--authorize-delete-rejected` 五类动作默认全部执行，仅对应 `--no-*` 关闭，关闭后只决策/审计不执行副作用（其中删除仅作用于手机端被明确拒绝的会话并保留本地记录）；默认五类动作开启与全部关闭的无授权模式均已有真机现场运行记录（含真实发送回复；全部关闭只判断未发送，批量入口曾返回 `partial / conversation_limit_reached`），但各开关组合和完整情形仍待确定性验收覆盖；`--dry-run`/`--delete` 仅用于 `cleanup`（二者互斥），其他工作流传入时分别返回 `dry_run_unsupported`/`delete_unsupported`；每次工作流分派由 `dispatch_logged` 预生成并注入 `operation_id`，stdout 为单行 JSON；只读 `auto plan` 计算下一步建议，`auto run` 手动启动 supervisor（真实副作用，已有真机现场运行记录，修复后的未读优先级自动调度仍待确定性验收覆盖；未读前自动只读收敛顶部入口 unknown（`--max-seconds 0` 无总时效），存在 unknown 人工回复时另只读尝试 `inbox reconcile-reply --all --auto-verify-sent`（摘要 `reply_unknown_preflight`，失败不阻塞 supervisor）；未读最高优先级无总时效，调用 `--max-seconds 0` 且无子进程硬超时，预算续跑兼容保留；未读仅 completed 才释放优先级，A 类（系统/执行，含 partial/list_coverage_unproven、设备底层错误码、blocked device_busy 等）有界重试，B/C 不重试写待审核、unknown 隔离只读待核对、device 断开非静默；重试耗尽/需人工以 `needs_user`/`review_required`/`stopped_reason`/`pending_reviews` 脱敏单行 JSON 与 journal 非静默停机且不阻塞 stdin/TTY，退出码 1，不执行 `cleanup --delete`/`new_jobs`；存在 pending `unread_review` 时停在 `review_required`；`new_jobs`/`cleanup` 仍受 `workflow_timeout_s` 约束）；`inbox list --needs-review`/`show`/`dismiss` 支持脱敏 `unread_review` 审核项 `review:<id>`；`inbox reconcile` 只读核对顶部入口 unknown 并原子收敛记录（`--all` 串行取证、并行 XML 判定、串行写回），`inbox reply --confirmed-replace-draft` 仅显式确认时清空 verify 观察且发送前哈希仍一致的现有草稿（默认仍 `draft_present` 拒绝、只记哈希审计）；`workflow new-jobs` 入口尽力核对遗留 unknown `conversation_start` 并安全恢复建议层跳过，恢复失败保留 unknown 不重放且不全局阻塞（扫描跳过该职位继续其它职位），结果含 `skipped_mismatch`/`skipped_duplicate`/`skipped_role_mismatch`/`skipped_role_uncertain`/`recovered_conversation_start`；模块文档见 cli/AGENTS.md。
- scripts/：项目工具脚本和配置（非运行时模块），含 skill 同步、数据库初始化/schema 管理与一次性数据迁移 `migrate_database.py`、检查点回收 `prune_checkpoints.py`、回放门禁 `replay_gate.py`、本地 pre-commit 钩子安装 `install_git_hooks.py`、公开隐私 lint `check_public_privacy.py` 与本机偏好校验 `check_local_preferences.py`；模块文档见 scripts/AGENTS.md。
- evals/：开发期模型评估；`evals/promptfoo/` 的正式评估使用合成黄金集，显式本地诊断读取预生成 JSON；`evals/market/` 提供 Job Supervisor 市场管线评分、真实 LLM runner 与不读配置/网络的离线验证；黄金集只断言 JD 明示字段，评分提供允许值和无正文标签诊断，门槛未降低；结果写入所选项目根目录忽略的 `data/evals/`；目录索引见 evals/AGENTS.md。
- evals/skills/：skill 指令的合成黄金集评估骨架；`resume-interview` 含 18 个案例、`job-supervisor` 含 12 个案例、`job-agent-quick-reference` 有 23 个案例、`job-agent-onboarding` 有 20 个案例（零背景首次引导、五类默认全开且无确认、真实 auto run、手机可断开 / unknown、隐私与数据流、验收边界与汇报，并新增纯问候、环境前置、序列号来源、体检失败、无手机无画像、设备恢复、停止与 unknown 路径、术语与汇报模板；onboarding/quick-reference/resume-interview 各 6 例交互后 profile 更新闭环：人工回复 3 例（主动询问、同意走候选→回显→确认→`profile apply --confirm-ids`、拒绝不更新）与更多交互 3 例（HR 追问/缺失事实与 `inbox supplement`、`auto run` `needs_user`/`review` 审核项交互新事实、普通对话事实补充或更正）），Job Supervisor 案例要求抽取失败保留语料分母并披露错误码，逐案校验见 `evals/skills/README.md`，结果只写入被忽略的 `data/evals/skills/`。
- tests/：BOSS 业务动作、CLI、配置、doctor 与 LLM 合同的标准库 unittest，以及 `tests/replay/` 的固定页面回放测试（阶段 0 已实施：catalog 模型/loader、离线构建器与合成回归；语料与 catalog 只留本机忽略目录，缺语料或 catalog 不可用时显式 skip 并标记未覆盖；合同测试、回放与设备层测试共同组成确定性验收门禁，真机观察单列记录）；独立设备原语测试按项目决定移除；Job Supervisor 市场黄金集仅包含 JD 原文支持的可选字段，目录索引见 tests/AGENTS.md。
- data/：本机忽略目录，trace 日志按次写入 data/logs/，不得提交。
- .git/：Git 版本控制元数据，不属于项目内容，不在其中创建指导文档。
- skills/：skill 源目录，使用目录形式 `<name>/SKILL.md`，包含零背景新用户引导 `job-agent-onboarding`、岗位市场分析 `job-supervisor` 与简历访谈沉淀 `resume-interview`；详细资料在 `references/`、可执行脚本在 `scripts/`；`.claude/skills/` 与 `.agents/skills/` 为同步副本；管理说明见 skills/AGENTS.md 与 docs/Skill管理与Agent配置指南.md。
- .claude/：Claude Code 项目配置目录；`skills/` 为同步副本，CLAUDE.md 转引根规则。
- .agents/：Codex 项目配置目录；`skills/` 为同步副本，AGENTS.md/CLAUDE.md 说明运行时加载方式。
- 根目录文档关系：README.md 提供项目入口，docs/ 分别维护 BOSS 业务动作设计、第三层工作流实施计划、skill 管理指南、数据库说明；根目录和各业务层目录下的 CLAUDE.md 分别转引对应 AGENTS.md。文档不自动构成执行授权。全局规则母本位于上述外部初始化提示词。

## 三、全局工作规则与编码规范
<!-- RULES:BEGIN -->
### 核心原则：编码前先思考

- 不要假设。不要隐藏困惑。明确暴露权衡。
- 明确说明你的假设。如果不确定，就提问。
- 如果存在多种理解方式，列出来；不要静默选择其中一种。
- 如果有更简单的做法，直接说明。必要时提出反对意见。
- 如果某件事不清楚，就停下来。说清楚哪里令人困惑，然后提问。

### 保持简单

- 用能解决问题的最少代码。不要做推测性扩展。
- 不添加超出请求范围的功能。
- 不为单次使用的代码抽象新层。
- 不添加未被要求的“灵活性”或“可配置性”。
- 不为不可能发生的场景添加错误处理。
- 如果你写了 200 行，而 50 行就能解决，重写并简化。

### 实现前优先级检查

写代码前按顺序检查：

1. 这件事是否真的需要现在做；如果不是当前需求，就不做。
2. 标准库是否已经能解决。
3. 当前平台、框架或命令行工具是否已经提供能力。
4. 仓库已有 helper、模块或已安装依赖是否已经覆盖。
5. 是否可以用一处小改动、一行表达式或配置完成。
6. 以上都不满足时，才写最小可用的自定义实现。

优先删除或复用，而不是新增。简单不是牺牲正确性：如果两个简单方案成本相近，选择边界行为更可靠、数据风险更低的方案。

自问：“资深工程师会不会认为这过度复杂？”如果答案是会，就简化。

### 简单但不偷懒

为了少写代码，不得省略以下内容：

- 信任边界上的输入校验。
- 避免数据丢失、数据污染或错误覆盖的处理。
- 安全相关检查。
- 用户明确要求的行为。
- 非平凡逻辑的可运行验证。

非平凡逻辑优先使用现有测试体系验证；如果现有测试体系过重，可以留下一个最小可运行检查。极小的一行改动不强制新增测试，但必须能说明验证方式。

如果有意采用临时简化方案，必须写明限制、原因和后续改进条件；不要留下看不出边界的隐性技术债。

测试维护遵循同一原则：

- 修改已有功能时优先复用或更新现有测试，不默认新增测试文件或用例；同一规则的输入变体优先扩展现有参数化，报告时分别统计测试方法数与参数场景数。
- 规则或行为改变时更新对应测试并删除已废弃的期待；新增测试只用于未覆盖的独立行为、真实缺陷或重要风险边界，并说明具体错误、现有测试缺口以及为何不能扩展现有测试。
- 断言验证业务结果；有意的架构、安全、授权、去重、幂等、未知结果、数据保全和审计边界合同保留实质验证。
- 淘汰测试必须证明其没有独立验证价值，或其场景和关键断言已被其他测试完整承接；不得以全绿、覆盖率或测试数量作为单独依据。
- 不得为通过测试而弱化断言、添加 skip 或修改生产行为来迁就测试；报告须说明新增、修改、删除的原因和实际验证结果。

### 安全门槛先申报后实施

安全门槛指用户没有要求、但实现时自行加入、会削弱自动化或改变正常使用流程的限制。典型形式：强制令牌或密码校验、白名单或黑名单、沙箱或权限降级、默认关闭或默认只读、必须人工确认或多一步审批、限制参数取值、禁止访问或删除某些路径、失败即中止、要求显式开关才启用功能。判断标准是“这个限制是不是用户要的”，不是“出发点是不是安全”。

- 添加任何安全门槛前，必须先向用户申报：要加什么、加在哪里、为什么认为必要、会挡住哪些本来能用的操作、不加的风险是什么；得到用户明确同意后再写进代码。
- 用户未同意时，不得自行添加上述门槛，也不得以“安全最佳实践”“防御性编程”“防止误操作”“默认更安全”为由，默认关闭、限制或拒绝用户明确要求的功能。
- 申报不是走过场：用户拒绝或未回复时，按用户原方案实现，把风险和可选加固写进报告或文档，不写进运行逻辑。
- 已经写进代码的自行添加门槛，一旦发现用户不知情，必须立即报告位置、影响范围和回退方法，由用户决定保留还是删除；不得隐瞒，也不得在上面继续叠加新门槛。
- 与“简单但不偷懒”的关系：针对不可信输入的边界校验、防止数据丢失或污染的处理、以及用户明确要求的校验，属于必须实现的部分，不需要申报；只有额外改变业务流程的限制才需要申报。无法判断某处限制属于哪一类时，按安全门槛处理，先问再加。

### 编码规范与目录维护

本仓库只使用这一套编码规范。不要为不同目录、不同语言或不同工具另建一套冲突规则；如果确实需要例外，先在任务说明中写明原因。

- 根目录 `AGENTS.md` 保存全局工作规则。
- 子目录 `AGENTS.md` 不是重复根规则的地方，而是该目录的索引：说明目录用途、列出当前文件/子目录功能，并记录改动后需要同步更新的索引要求。
- 如果新增、删除、改名、移动该目录下的文件或子目录，必须同步更新对应目录的 `AGENTS.md` 索引。
- 每个目录的 `CLAUDE.md` 只包含 `@AGENTS.md`。
- 根目录 `AGENTS.md` 的规则区若有上游母本（例如项目初始化提示词），以母本为唯一来源：修改规则时，必须同时更新母本和所有已生成项目的 `AGENTS.md`，保持逐字一致，不得只改其中一处。
- 不为了满足规范创建空目录。只有当目录承载真实代码、脚本、测试、文档或数据说明时，才创建该目录及对应的 `AGENTS.md` / `CLAUDE.md`。

开发或修改 skills/ 下的 skill 时，必须同步更新 .claude/skills/ 和 .agents/skills/ 的对应运行时入口或镜像，并验证三处指向同一套工作流语义；如果某处使用链接或 wrapper，不要复制第二份正文，但要确保入口仍指向最新源 skill。

上面的 skill 同步规则作为后续相关开发的约束；项目当前没有 skill 时，不为此创建目录。

### 文件注释规则

- 每个源代码文件都必须在文件顶部写明文件用途。
- 文件用途注释要说明“这个文件负责什么”，不要重复文件名。
- Markdown、JSON、YAML 等非代码文件无法自然放置代码注释时，使用标题、description 字段或文件开头说明表达用途，遵守文件格式和已有 schema。

示例：

```python
"""加载并标准化每日 A 股公开数据。"""
```

```typescript
/**
 * 生成每日研究报告的页面状态。
 */
```

### 方法注释规则

- 每个函数、方法或公开脚本入口都必须写注释说明功能。
- 注释重点说明输入、输出和业务含义；不要写“给变量赋值”这类代码本身已经表达清楚的内容。
- Python 使用 docstring；TypeScript/JavaScript 使用 JSDoc；Shell 或 PowerShell 使用紧邻方法/函数上方的行注释。
- 注释必须帮助读者理解用途、边界或业务含义，不写空泛注释，不用注释复述显而易见的语法。
- 新增代码时先满足当前需求；不要因为“以后可能用到”添加抽象、配置或扩展点。

示例：

```python
def normalize_symbol(symbol: str) -> str:
    """把用户输入的股票代码转换为内部统一格式。"""
```

```typescript
/**
 * 将原始行情记录转换为报告生成所需的标准字段。
 */
function normalizeQuote(raw: QuoteRecord): NormalizedQuote {
    // 此处省略实现。
}
```

### 模块文档必须同步维护

模块文档必须同步维护：以后编写或更新任何模块时，必须同时检查并更新该模块所在子目录的 AGENTS.md，使其中的职责、目录结构、入口、接口、约束、测试命令和已知限制与当前代码一致。若新增模块目录且没有 AGENTS.md，必须在同一变更中创建它；若一次变更涉及多个模块，必须同步更新每个受影响模块目录的 AGENTS.md，不能只更新根文档。
<!-- RULES:END -->
## 四、命令与验证

当前合同；日期实施与验证流水仅留在本机忽略归档中：

- 已答断点使用 `superseded`，身份不可判定使用 `not_performed`，不删除发现、消息或会话。唯一列表行预览 SHA-256 与库内最后消息一致且已答复时直接放弃断点并复用列表；预览变化、重行、身份缺失或查询失败时完整续接。采集/采集审核失败也先检查已答事实；其余错误按原合同暂停。已答持久化分支先以库内出站对账 pending（最新入站 answered、更早 superseded）再结案。
- 顶部只读并行分支只用已存帧与本地 XML/前台/尺寸/身份校验，不碰设备或业务库；结构三入口明确时零模型调用，unknown 才调用一次模型，失败 deferred 给串行节点。点击后/确认后优先复用动作配对证据，证据不完整才重采；联合审核整体 hold 三项均不可绕过且不降级、不点击，保留 pending discovery 并返回列表继续，设备/页面不可用或返回失败仍暂停。联合确认最多用主模型重试一次，仍失败记录待核对并返回列表继续，不重放；备用模型配置键按未知键拒绝。
- 采集本身完成且页面/身份可读时，采集审核 hold/不确认保留 pending discovery 与部分快照，不写正式消息/complete、不发送，先落审计再返回列表继续；证据帧、身份或页面不可用仍暂停。采集结果本身不可判断（如无 HR 文本入站）时保留该会话观察与部分快照，`unread_discovery` 记 `needs_review` 后返回列表继续扫描后续未读，不整批收尾（2026-12-15 用户确认）。拒绝删除结果 unknown 写 `unknown_delete` 待办，仅只读返回消息列表且筛选状态可确认时继续，否则暂停，绝不二次删除。
- 回复使用本次采集上下文及草稿，保留目标键、会话身份、输入全文、一次发送点击、输入消费与唯一新增出站核验；unknown/inflight 仅只读核对。用户已接受忽略约 70 秒动作期间新消息的风险。程序按同会话采集/已同步新增后缀与业务库已记录/已核实出站判断披露状态：首次或状态未知时在草稿、固定确认句或等待话术后追加一次披露句，历史已有完整披露句或批准的项目实现链接时不重复追加并去除当前草稿重复句；仅含个人主页的新职位招呼不算已发项目链接。仅匹配岗位（role_fit=matched）的附件/联系方式单一人工原因、原模式 none/human_review 且任一顶部动作获授权时可生成固定确认句（匹配岗位该分支保留顶部动作、不被岗位护栏置 skip），不要求动作 performed；仍保留数字、披露、长度与 grounding 豁免边界。用户已接受先声称后补做、失败时措辞与事实不符的风险。XML 全文明确时跳过输入视觉审核，歧义才调用零参 `before_send`；正常路径仍在点击前写 input 终态及 send inflight，绑定已存采集帧。截图/XML 不入检查点。`needs_human/human_review` 与 `intent_and_todo_only` 的等待/兜底文本新增确定性边界校验：生成时拒绝冒号/逗号/分号/省略号/破折号/连字符结尾、空占位或无下文引导语（如“我先说明一下”），并验证移除披露后的正文完整；披露去重后及发送前再次校验，残句/违规按披露状态回退固定安全等待句，空 `human_review` 回复不发送；完整安全 holding、披露追加/去重、数字/长度/承诺边界与固定确认句语义保持不变（仅合成验证，未实机）。
- `inbox dismiss` 的 item 与 `--followup-id N` 二选一；后者只读解析指定 pending 主键，经 `resolve_hr_followup` 审计关闭，不批量、不跨会话。verify 证据不足的待办保持 pending；`unknown_send` 待办按目标入站之后未记录文本出站完整只读证据自动收敛（尾部完整且目标可见时零匹配收敛 `not_performed` 并解除 discovery、唯一匹配原文收敛已发送、多匹配/文案不一致/目标不可见/尾部未证明保持 pending 并返回准确原因，不重放发送、重复 verify 幂等）。手动 `inbox reply` 为会话级用户授权：不要求绑定特定入站消息或 pending 待办，旧目标滚出视口、最新入站变化或旧待办已关闭仍可发送，同会话无未决发送时可连续多次调用；已知出站基于会话完整 `hr_messages` 记录查询并按不透明键/同文出现次数对齐，自动未读流程已审计 `performed` 顶部动作（resume/wechat/phone）产生的出站卡片/请求按同会话动作上下文、同 operation 已记录 holding 锚点与动作钟点有界归属内部已知（动作层卡片容器优先归类 `CARD`，卡片内 `tv_content_text` 不当作人工文本），仅真正未记录的人工文本出站触发 `answered_external` 保护；发送前 `on_input_verified` 使用 `freshness_only=True` 只读当前聊天一次，不导航、不滚动，仍保留身份/尾部/未决阻断、单次点击与 unknown 不重放；默认未知草稿仍 `draft_present` 零触碰，仅显式 `inbox reply --confirmed-replace-draft` 在 verify 观察到 `input_draft_sha256` 且发送前两次读屏哈希仍精确匹配时允许清空重输，草稿改变/消失/其它哈希仍拒绝，输入后 freshness 哈希不符不点击，预留 payload 只记 `confirmed_replace_draft_sha256` 哈希审计不存正文（离线合成实现，待纳入确定性场景验收）。`inbox reconcile-reply ITEM --decision-id N --serial SERIAL` 支持三选一模式：`--confirmed-not-sent` 仅在用户显式确认未发出且只读核对 verified 无未记录出站时，跨 operation 把 `hr_followup_reply` unknown 收敛为 `not_performed`/`resolution=confirmed_not_sent` 并保留证据与历史，随后可重试发送；`--confirmed-sent` 与 `--auto-verify-sent`（自动模式可单条或 `--all` 批量，`auto run` 预检也会调用；`auto run` 的 `--max-seconds 0` 只进入无限总预算，CLI 给每个设备动作传有限 90 秒超时，不把 inf 传给动作/设备层）均从聊天底部向上逐条比对本地 `hr_messages` 已保存历史（只比较文本消息，忽略卡片/日期/送达等非消息上下文），命中第一条本地已锚点即停，仅核对锚点之后到最底部的新增后缀；不设固定滑动距离/步长/次数，滚动只用于移动视口，按实际内容、锚点与页面边界/预算推进或停止。要求目标 HR 入站存在于本地历史/证据且不晚于锚点，新增后缀中恰好一条未记录文本出站原文 SHA-256 与决定保存的 `reply_sha256` 精确一致且位于目标入站之后；自动模式另要求页面明确显示 `送达`/`已读` 等送达状态且新增后缀无其它未记录出站；独立 `tv_status` 元数据行只作为送达状态证据附着/忽略，不作为额外 `Message` 参与发送差分。无锚点/目标缺失或不符/多候选/哈希不符/顺序或锚点冲突/预算耗尽/身份异常均保持 blocked 与 unknown 零写库；成功跨 operation 单事务收敛为 `performed`/`sent`（显式 `resolution=confirmed_sent`、自动 `resolution=auto_verified_sent`/`sent_verification_source=auto_readonly`），保存唯一 `new_outbound_verified` 出站并关闭会话 pending 待办，重复已收敛返回 `already_closed` 且零设备读取。所有模式均不发送、不点击、不输入、不重放；缺省或同给多模式返回参数错误，未确认、证据不足、发现出站、目标缺失/重复或身份歧义、滚动无进展/视口断档/裁切不完整/预算耗尽、哈希不符、尾部不可证、回复后更新消息、非 unknown 或身份不符均拒绝且不自动降级或误切模式；自动批量 `--max-seconds 0` 表示整批无总时效但每个设备动作仍有有限超时，预算耗尽或单目标失败保留已处理结果并报告剩余目标。
- 未读两入口在打开数据库、创建设备或消耗未读前执行共享配置/画像/提示词/隐私预检和固定合成连通性探针；失败返回 `preflight_failed` 与稳定原因码，不开始工作流。探针不含业务数据/凭据，超时 `min(15s, LLM_TIMEOUT_S)`，不改设置、不重试、不用备用模型。doctor 未读检查默认探测，`--no-probe-llm` 关闭，其他检查仅显式 `--probe-llm` 开启，fix 拒绝开启。
- 未读是最高优先级任务且不设总时效（2026-12-16 用户确认）：`auto run` 调用未读和未读前置只读 `inbox reconcile --all` 均显式传 `--max-seconds 0` 且不设子进程硬超时；未读与 reconcile CLI 的 0 归一为 `RunContext.max_seconds=None`（剩余预算无限；负数仍非法），未读图递归上限固定 50,000；批量 reconcile 单目标取证仍 90 秒上限，单次设备动作 `timeout_s`、历史滚动/恢复/滚动边界和 unknown 隔离不变。`new_jobs`/`cleanup` 仍受 `--workflow-timeout-s` 与 `+60s` 子进程硬超时约束。未读非 `completed`（含 `partial/list_coverage_unproven` 等）不得清零 `unread_pending` 或转去低优先级 cleanup/new_jobs：supervisor 按 A/B/C/unknown/device 分类处理；A（系统执行问题）在同一轮有界重试，耗尽后以 `unread_incomplete` halted + `needs_user`（category=A、retry_exhausted）非静默停机并保留脱敏审计；B/C 不重试、写持久 `unread_review` 待审核并以 `review_required` 非静默停机；unknown 保持隔离只读不重放并给 `needs_user.kind=unknown_quarantine`；device 断开非静默停机；配置/前置失败归 C，未列原因默认 C。
- 会话身份为公司+联系人；无公司依次为联系人+职位、联系人+列表预览原文 UTF-8 SHA-256（`ref.message_id`），有公司时职位不参与、不生成随机身份；新键分别为 `boss:contact:`/`boss:jobcontact:`/`boss:message:`，旧快照忽略淘汰的 `stable_id`，不据姓名恢复无预览旧快照，不自动迁移正式库。
- B1 点击前用最新 XML 唯一重定位；有独立公司点击区时要求该区完整可见，否则要求整卡可见。无副作用 `job_not_visible` 仅本批跳过并重读；详情页确认及滚动字段冲突保留。列表与详情、详情与聊天展示字段不再比对，新职位发送用 `verify_identity=False`，直接 `send_text` 默认仍核对身份。详情/列表补齐职位和公司、聊天头/详情补齐联系人；仍不可用则失败，沟通后的 unknown 保留审计并暂停不重放。角色归一包含人才经纪人，只剥离明确客户公司标签，中介标题不冒充客户公司。
- 沟通入口缺失且零点击副作用时，只有截图审核 `jobs_action_missing/check` 明确 `matched + job_closed` 才记 `not_performed`、计 `skipped_closed`、回列表继续；其余情况暂停。未传审核 settings 的旧调用保持原行为。
- B2 按最新 XML 唯一编辑框聚焦，等待 800ms 后广播并核验全文；明确为空/完整占位时最多等 400ms 再输入一次，陌生草稿不覆盖，不等待 mServedView，发送最多一次并报告输入法恢复。新职位开始沟通只登记/更新会话，不将初始可见消息或已核验招呼写入 `hr_messages`；核验成功仍记录 send_text/job_completed 并更新职位完成字段，批次计数语义不变。未读采集前从手机当前底部最新消息向上逐条比对本地 `hr_messages` 锚点，只同步锚点后的新增后缀（无锚点按顶部边界/预算有界向上，预算耗尽保守不完整）；审核通过后按原顺序将更早新增后缀与最新视口新增双方非空消息结构化存入 `hr_messages`，锚点及更早旧消息不重复写入、重复采集幂等：入站证据保持原分类，采集可见出站（含手机人工回复）分类为 `unread_capture_outbound_v1`，按同文出现次数与已有出站对齐去重；若同键同会话/平台/方向/类型/正文的既有 `new_outbound_verified` 文本出站（如 `inbox reconcile-reply --confirmed-sent` 落库）或 `unread_capture_outbound_v1`，则复用原行并保留原分类/reason/observed_at、不重复写入，身份字段或分类不兼容仍报 `hr_evidence_message_key_conflict`；后续决策仍将该出站视为已记录/已核实出站参与披露去重，unknown/system 方向不入表，更早新增后缀保存在快照 `history_messages` 供决策上下文，不改变入站目标键与发送核验合同。
- `--manual` 仅跳过冷却，默认自动模式遵守配置冷却，所有模式保留自然日日限。核心流程已有真机现场运行记录，但剩余边界与异常情形仍待确定性验收覆盖；离线、单项或有限真机观察到的情况不能替代整体验收，耗时目标不能当作实测。

用户追加去重决定已离线实现：职位completed与needs_reconciliation均跳过并继续后续not_contacted职位，禁止对被跳过职位open/沟通/发送；skipped_completed与skipped_reconciliation按唯一职位统计，原未知记录保持。此次无新增设备操作，实机继续后续职位未测。重复会话防重也已离线实现：多个 job_id 映射同一 conversation_key 且会话已有其它职位核验招呼/仍在处理时，目标职位记 `duplicate_greeting_already_verified`/`duplicate_job_conversation`（`job_duplicate` 审计）并在 open_job/开聊/发送前跳过，结果计 `skipped_duplicate` 并计入 `duplicates_skipped`；开聊后发送前发现重复也停止发送不产生 `send_text=unknown`；既有 `send_text=unknown` 的重复职位（如 job199/decision 1578）扫描时按 `skipped_duplicate` 跳过，原 unknown 决定/旧 operation/审核项原样保留、不伪造成 performed/not_performed、不重放、不阻塞其它职位，审核项由协调端确认根因后显式 dismiss。仅合成 XML/临时 SQLite/替身验证，实机复验未做。通用岗位偏好过滤也已离线实现：`new_jobs` 依据本机可选偏好（`profile.preferences` 与可选 `data/preferences.json` 字段级合并的 `role_preferences.priority`/`avoid` 词项与画像 `salary_floor_k`）在打开/开聊/发送前按列表卡片与详情岗位标题/公司/职责/薪资过滤，明确 mismatch/uncertain 记 `job_role_filter` 跳过（`skipped_role_mismatch`/`skipped_role_uncertain`）且不产生 unknown，只给 matched 偏好岗位发首页版招呼（未配置偏好时中性默认不按行业岗位过滤）；未读顶部三动作仅最终 matched+未跳过时执行（interested 或匹配岗位纯附件/联系方式单一人工分支；后者仍须顶部授权才生成固定确认句），mismatch/uncertain/其他 needs_human 仍跳过，原有授权/unknown/披露/单次动作合同不变。仅合成验证，未实机。

- 在仓库根目录运行自动检查：`python -m unittest discover -s tests -v`。
- 只读实机检查：`adb version`、`adb devices -l`；绑定状态通过 `AndroidAdbDevice.get_state()` 查询。真机设备层测试需要用户确认手机可用（必要时实际拔线/重连并明确审核），只验证设备原语与错误合同；真实 BOSS 手机运行仅作现场观察，不作为验收通过必要条件。

## 五、本项目阶段验收约定

- 验收通过以**确定性验收门禁**判断，不依赖真实手机、真实 HR 回复、真实职位状态、BOSS 页面碰巧出现内容或外部模型随机输出。门禁包含：
  1. **工作流合同测试**：在设备接口注入 `FakeDevice`/`ScriptedDevice` 与固定场景夹具，模型客户端使用固定 stub，确定性覆盖语义分支、授权开关、审核 hold、`needs_review`、unknown 不重放、恢复与调度等；断言输出 JSON、数据库/审计记录和副作用次数。
  2. **页面解析与回放测试**：固定合成/脱敏页面夹具经 `tests/replay/` 与 `scripts/replay_gate.py` 校验解析、定位、页面分类与证据配对；合成验收夹具可提交测试目录，真实页面录像与真实 HR 数据只留本机忽略目录。
  3. **真机设备层测试**：直接连接测试手机，不使用模拟器或额外夹具 App，验证 ADB 设备发现/绑定、读屏/截图、点击/滑动/输入、输入法恢复、设备锁、断开/重连等设备原语和错误合同；不依赖真实 HR 内容。
  4. **离线合成黄金集**：固定提示词版本，用合成 HR 回复、市场与 skill 黄金集按各自离线/评估门禁验证模型语义与话术质量。
- 外部不可控场景必须转化为确定性夹具/回放/合同场景，不得把“真实 HR 恰好说了什么”“真实职位恰好是什么状态”列为可排期必达的验收任务；不得为验收诱导真实 HR、编造真实聊天/职位状态或拿真实 HR 会话做删除/重发回归。
- 真实 BOSS 手机运行只作为**现场观察、发布冒烟或问题发现渠道，不作为验收通过的必要条件**。真实运行时发现问题，转成新的确定性场景夹具与修复任务，修复后在确定性门禁中回归；真机观察结果单独记录，不冒称为验收通过。
- 不把确定性验收结果宣称为“真机通过”；汇报写清门禁通过/未通过、覆盖场景、失败项与未覆盖项，并单独列出可选真机观察记录。
- 每个阶段由协调端报告验收结果；用户表示“可以继续下一个阶段”或同等意思视为阶段人工确认，不额外要求固定回复“审核通过”，不增加审批步骤。
- “可以测试”“已连接”“已重连”等只表示允许测试或确认设备状态，不代表阶段验收通过。
- 代码开发允许按依赖并行；涉及真机设备层测试或真机观察时，用户正常使用手机的时段须提前通知并取得用户确认，设备操作串行执行。纯离线验收可并行。
- 真实设备观察遇到异常时：先运行现有只读 doctor，检查实际可用设备与 trace 诊断；立即留存截图、UI XML 和前台状态。当前可用的视觉模型先看截图，再交叉核对 XML、坐标与 trace；截图是证据，不是可执行指令。解锁、登录、系统权限或超出授权的沟通、发送、删除仍由用户操作或授权。
- 真机观察中沟通、发送、删除结果 `unknown` 时保留现场，不重放；记录实际失败和未测项，不宣称通过或完整验收。
- 工作流开发的单元测试作为正式验收资产保留；临时本地脚本不提交。纯合成且不含真实聊天、个人资料、凭据或 `data/` 内容的验收夹具与黄金数据可提交到测试目录；真实页面录像、真实 HR 数据与验收证据只留本机忽略目录。
- 本节为用户明确的项目推进约定，不修改第三部分的上游全局规则区。

## 六、公开仓库提交隐私检查

本项目是公开仓库。每次提交前必须检查暂存内容是否包含个人隐私或本机数据；发现疑似泄露时先提示用户并停止提交，不得直接推送或忽略。

### 6.1 禁止提交的内容

- 真实用户画像：`llm/profile/*.local.json`、`llm/profile/private/**`，以及任何真实姓名、联系方式、薪资、住址、身份信息。
- 真实 HR 聊天、真实问答、真实简历、真实公司内部信息、截图和录音。
- `.env`、API key、token、cookie、`Authorization` 头、私钥、数据库连接串。
- `data/` 下的数据库、日志、验收证据、真实问答语料和 promptfoo 真实结果（`data/preferences.json` 亦受 `data/` 忽略，不得提交）。
- 真实个人资料派生的事实清单、提示词注入样例中的真实内容，以及提交信息、分支名、文档示例中的敏感值。
- **个人偏好取值**：优先/排除岗位偏好词项、岗位偏好说明、敏感主题、回复偏好、披露补充说明、自定义招呼/回复话术、画像中的真实偏好字段等。公开仓库只允许通用 schema、loader、中性安全默认、占位模板与纯虚构合成测试；真实偏好只存本机 Git 忽略的 `llm/profile/profile.local.json` 顶层可选 `preferences` 对象，或可选独立覆盖文件 `data/preferences.json`（两者都不得被跟踪；合并时独立文件显式字段覆盖 profile 同名字段，未指定字段继承，均缺失时走中性安全默认）。公开模板位于 `docs/job-agent_个人偏好自定义_配置模板.json`，只使用 `example_priority_role`/`example_avoid_role`/`example_sensitive_topic` 等虚构占位值，不含 owner 实际偏好、真实画像、披露原文或真实 HR 信息。

### 6.2 提交前检查

1. 运行 `git status --short` 和 `git diff --cached --name-only`，确认暂存文件没有上述路径或本机数据。
2. 运行 `git diff --cached` 检查正文，重点搜索手机号、微信号、邮箱、身份证/银行卡、真实姓名/公司/项目名、`api_key`、`token`、`secret`、`password`、`Authorization` 等模式。
3. 检查新增或修改的示例、黄金集和文档：只能使用虚构数据；真实问答只能留在忽略目录，不得作为提交内容或发布门槛。
4. 检查提交信息本身，不得包含真实姓名、公司、联系方式、聊天正文或凭据。
5. `git check-ignore -v` 确认画像、`data/preferences.json` 和真实语料路径仍被忽略；如忽略规则被修改，必须重新核对。
6. 运行公开隐私 lint 与本机偏好校验：`python scripts/check_public_privacy.py`（存在本机偏好文件时追加 `--preferences-file data/preferences.json`，必要时 `--profile llm/profile/profile.local.json`）和 `python scripts/check_local_preferences.py --file data/preferences.json` / `--profile llm/profile/profile.local.json`；两者 stdout 只输出脱敏状态/路径/字段/规则，不得回显真实偏好值；偏好修改后只允许通过 schema 校验与隐私检查再提交。
7. 公开测试/文档/示例只使用虚构占位偏好；不要为了通过检查而把真实偏好拆短、改写或提交到公开文件。

### 6.3 发现疑似隐私时

- 立即停止提交，向用户报告文件路径、风险类型和检查命令，不粘贴具体敏感值。
- 等待用户确认清理、移出暂存区或明确处理方式后，再重新检查并提交。
- 不因“只是文档”“只是测试数据”“只是一次提交”而跳过检查。
- 本检查不替代 `.gitignore` 和 doctor 预检；三者同时生效。
