# job-agent 项目指南

## 一、项目基本信息

- **项目名称**：job-agent，依据根目录 README.md 的标题确认。
- **用途与当前范围**：跨平台求职投递辅助；BOSS 新职位批次已有有限实机尝试记录，但整体流程未通过验收。未读 HR 的 LLM v2 协议、离线语义适配器和 CLI/多会话闭环已集成；尚未完成未读工作流实机验收，不据离线检查宣称实机通过。
- **本仓库自身的技术栈与运行环境**：运行时使用 Python 标准库、Pydantic v2、SQLite、Android SDK Platform-Tools ADB；自动检查使用标准库 unittest。开发期 `evals/promptfoo/` 另需 Node.js/npm 和固定版本 Promptfoo，不进入运行时依赖。
- **消费方运行环境**：`actions/device/` 提供设备原语（原第一层 D0–D3 设备接口）；`actions/boss/` 提供 B0导航、B1职位、B2沟通发送、B3会话读取、B4会话删除；`workflows/boss/new_jobs.py` 编排新职位批次，`workflows/boss/unread_messages.py` 编排未读 HR，`workflows/boss/message_cleanup.py` 提供只读 dry-run 清理扫描与有删除副作用的正式清理批次；CLI 入口为 `python -m cli workflow new-jobs --serial SERIAL [--manual] [--evidence-dir DIR]`、`python -m cli workflow unread-messages --serial SERIAL [--db PATH] [--max-conversations N]`、`python -m cli workflow cleanup --serial SERIAL --dry-run` 和 `python -m cli workflow cleanup --serial SERIAL --delete`，均输出单行 JSON；`--evidence-dir` 仅把 B1 open_job 同次点击前后证据写入忽略的本机目录。`cleanup` 必须在 `--dry-run`（只读扫描）与 `--delete`（正式删除：已读筛选、先审计后删除、unknown 停止、恢复筛选）之间显式二选一，互斥且缺省返回 `mode_required`；B4 删除动作已合入 main 并有合成回归，但真实删除仍未实机验收，列表底部 30 天边界仍未证明。
- **入口与模块关系**：README.md 是项目说明入口；新职位批次状态见 `docs/BOSS直聘_新职位批次工作流_实施计划.md`，未读 HR 语义及工作流状态见 `docs/BOSS直聘_未读消息工作流_实施计划.md` 和 `llm/AGENTS.md`，消息清理（只读 dry-run 与正式删除）状态见 `docs/BOSS直聘_消息清理工作流_实施计划.md`。数据库继续使用现有 SQLite 七表。
- **项目约束与已知限制**：配置只读 `.env` 文件，不读取系统环境变量；BOSS 新职位批次默认 `BATCH_SIZE=5`、`DAILY_JOB_LIMIT=10`、`JOB_COOLDOWN_MINUTES=30`；其固定招呼默认使用通用句，可由本机画像 `new_job_greeting` 覆盖，不调用 LLM，也不要求 `LLM_*` 配置；消息清理保留期默认 `MESSAGE_CLEANUP_DAYS=7`（正整数天，严格按 N 个 24 小时计）。本次未操作真实手机、正式业务库、真实 LLM 或发送真实消息；promptfoo 正式评估仅用合成黄金集，模型配置由所选项目根目录 `.env` 提供，结果写入同根忽略的 `data/evals/`。README 引用前身项目 job-application-openagent 仅作背景，不是本仓库依赖。.gitignore 忽略 data/、.env、*.local.json、llm/profile/*.local.json、llm/profile/private/、.venv/、venv/、Python 缓存和字节码；真实用户画像和真实问答语料只留在本机，禁止提交。

## 二、根目录索引

- .gitignore：忽略 Python 缓存与字节码、虚拟环境、本机 data/、.env 和 *.local.json；用于避免本机数据与密钥进入 Git。
- .env.example：本机配置模板，包含批次参数、未读 HR 的 LLM 及可选 grader 配置键；配置模块只读取 .env、不读取系统环境变量。
- README.md：项目定位、需求状态、开发纪律及本机开发环境说明。
- CONTRIBUTING.md：开源贡献指南，含本地检查命令与公开仓库脱敏规范（禁止项、虚构示例、截图/日志打码、泄漏处理），与 README 快速开始互补。
- .github/：GitHub Actions 工作流与 PR/Issue 模板；CI 合同见 .github/workflows/AGENTS.md，密钥扫描配置见根目录 .gitleaks.toml。
- AGENTS.md：本项目全局工作规则与项目事实索引。第三部分的规则原文依据外部初始化提示词维护；修改该规则时须同步维护母本及已生成项目文档。
- CLAUDE.md：仅通过 @AGENTS.md 引用本文件，供 Claude Code 加载同一套规则。
- docs/：文档目录；第二层入口为 BOSS直聘_第二层业务动作_设计说明.md，第三层入口为 BOSS直聘_新职位批次工作流_实施计划.md，skill 管理见 Skill管理与Agent配置指南.md；文件索引和维护约束见 docs/AGENTS.md。
- docs/BOSS直聘_两个工作流的LLM截图审核点.md：未读 HR 与新职位批次引入 LangGraph 的实施方案，含截图审核、动作恢复和分阶段验收。
- docs/BOSS直聘_未读工作流真实耗时拆解与优化_设计说明.md：2026-12-10 真机 journal 的分段耗时、根因与 P0–P6 优化优先级；未实机验收。
- docs/BOSS直聘_未读工作流性能并行优化实施方案.md：未读 HR 单会话性能基线与并行优化设计，含模型审核/意图 fan-out、顶部三入口联合审核、串行持久化、证据复用、分阶段实施及实机验收目标；状态为阶段 A–D 已离线实施、阶段 E 未实施，整体未实机验收。
- docs/BOSS直聘_第二层业务动作_设计说明.md：BOSS导航、JD采集、沟通发送、未读与清理的调研及动作接口草案；B0/B1/B2/B3/B4有离线实现，B4清理删除动作已合入并有合成回归但未经实机验收。
- docs/BOSS直聘_新职位批次工作流_实施计划.md：BOSS 新职位批次合同、实现状态及离线/实机证据；整体工作流是否通过以实机验收为准。
- docs/BOSS直聘_未读消息工作流_实施计划.md：未读 HR 采集与语义决策合同、合成评估及阶段记录。第二十二节记录正式工作流迁移到持久化 LangGraph、顶部三动作授权与工作树外合成验收；未读工作流尚未实机验收。
- docs/BOSS直聘_消息清理工作流_实施计划.md：按配置保留天数扫描消息列表并删除超期手机端会话的实施合同、动作/工作流/CLI/审计设计及待确认项；安全 dry-run 阶段与正式删除批次均已离线实现（配置键、保守时间/身份/候选纯函数、只读分页扫描、`cleanup --dry-run`、`cleanup --delete` 的已读筛选/先审计后删除/unknown 停止/恢复筛选）；B4 删除动作已合入 main 并有合成回归，真实删除尚未实机验收，底部30天历史边界仍未确认。
- docs/BOSS直聘_自动工作编排_设计说明.md：手机连上后的 supervisor 循环与 `auto run` 实际执行步骤、执行器合同、掉线/unknown 停机、未读未清空原因、unknown 收敛现状与并行确认设计、授权矩阵与分阶段验收；`auto plan`/`auto run` 代码已实现并有本机运行尝试，整体未完成实机验收；`auto run` 未读前只读收敛 unread_resume、批量 reconcile 串行取证/并行 XML 判定/串行写回、未读预算耗尽同轮续跑已离线实施，视觉审核并发与放宽全局 admission 未实施；2026-12-16 未读最高优先级无总时效（`--max-seconds 0`、子进程无硬超时）已离线实施。
- docs/BOSS直聘_消息Inbox工作流_实施计划.md：未读 HR 本地 inbox 设计（只读清单/详情、待办生命周期、设备只读核对、单条人工答复发送、关闭待办、清理跳过 pending、无公司预览哈希归并与兜底定位）；状态为 T1–T7 离线已实施；T8 实机部分执行（doctor、未读采集、list/show、verify 保守返回、reply 拦截、dismiss 通过；正向 verify 与真实发送未达成），并发现中断后 `resume_pending` 因 identity_mismatch 阻塞整批的缺陷；含 verify/reply CLI、同机设备锁与 pending 清理保护；T9 export/apply 未实施。
- docs/BOSS直聘_聊天顶部入口工作流_实施计划.md：当前聊天顶部“发简历/换微信/换电话”单次点击与明确取消预览的独立 CLI 工作流、脱敏实机观察、离线验证及待实机项；不并入日常未读批次。
- docs/画像简历HTML与访谈沉淀_实施计划.md：画像字段合同、简历 HTML 渲染与访谈三入口的实施记录，以及纯合成黄金集覆盖、离线验证结果和未覆盖范围；不代表真实画像或实机验收。
- docs/job-agent_JobSupervisor技能_实施计划.md：样本池岗位需求分析与个人差距 skill 的实施设计及合同，含职责边界、程序/LLM 处理边界、语料与统计口径、受控词表、数据契约、优先级规则、测试与验收边界；T1–T3 已离线实施（市场报告同时输出 Markdown 与 HTML，HTML 默认用程序模板确定性生成（`--html-style default`），显式 `agent` 才交外部 agent 按统计摘要生成并由 CLI 校验，`model` 由 CLI 调模型），词表 v0 待用户确认、未实机验收，不读取真实画像或业务数据。
- docs/job-agent_画像初始化与增量补充_设计说明.md：换人后的画像初始化（纯文本/Markdown 或 ResumeData 候选）、人工确认写回、运行期缺失事实汇总与多画像路径；P0+P1 已离线实施并合成验证，未实机验收。
- docs/job-agent_开发效率_复盘.md：2026-12-04 至 2026-12-11 的提交规模、真机验收密度、耗时基线与热点文件统计，四条根因及七条按性价比排序的改进建议；只做过程诊断与建议，不含代码改动，不构成任何工作流验收结论。
- docs/数据库_表结构与数据审核_复盘.md：2026-12-11 对 `data/job_agent.sqlite3` 与 LangGraph 检查点库的只读审核记录；Schema 与 `database/schema.sql` 一致、完整性与外键正常，列出时间格式混用、同 HR 会话重复、消息键双前缀、pending 待办不可见、审计/计数不一致、死列死表与检查点双真源等问题，并给出分阶段修复计划；状态为已审核、方案待决策，不含代码改动或实机验收结论。
- docs/数据库_剩余结构问题_修复方案.md：第一批 A1 + D1a + E1、第二批 B1 + C1 + D1 已离线实施；主体键/授权来源规范化、`jobs` 三个死列移除；历史授权来源为启发式回填，迁移只在临时库验证，未访问真实业务库。
- docs/job-agent_回放语料库_实施计划.md：回放语料库详细实施计划，基于 W1–W4 调研（665 XML 含 29 解析失败、三种取证配对模板、5 个 FakeDevice、449 tests 基线），Device 一侧注入，阶段 0–2 为单帧语料与只读 ReplayDevice，阶段 3–4 为有门槛可选项；阶段 0–2、M4 迁移、视觉预筛与 P1 真机补录已实施（`tests/replay/` catalog、构建器、四域断言、只读 `ReplayDevice`、`prescreen.py`；606 tests、1 skip）。18 帧补录帧经维护者分两批确认，五个读动作在严格帧上全部跑通，阶段 2 完成判据达成；预筛全量重跑后另有 233 帧经 24 帧抽检升为审计通过，严格帧合计 251（含 22 帧 b1 详情 `package_only` 来源）；一次重建事故曾丢失 214 帧标签，已修构建器按 `frame_id` 保留标签白名单字段；阶段 3 门槛不满足不实施、阶段 4 暂缓；本机实测 686 XML = 517 帧 + 169 未匹配、30 份解析失败。
- actions/：平台业务动作包，当前含 BOSS 实现，猎聘待实现；设备原语（原第一层设备接口）已并入 `actions/device/`，不再作为独立顶层包；模块文档见 actions/AGENTS.md。
- actions/boss/：BOSS B0导航、B1职位读取、B2沟通发送、B3配对截图/XML的会话读取、未读筛选应用/恢复、聊天顶部发简历/换微信/换电话与确认、内嵌卡与真实弹窗区分、共享页面/列表/错误类型与统一 facade；模块文档见 actions/boss/AGENTS.md。
- actions/device/：actions 内部的 Android ADB 设备原语（原第一层设备接口），含设备发现/绑定、读取、基础操作、文本输入与输入法恢复、结构化错误、JSONL trace 与只读 doctor；模块文档见 actions/device/AGENTS.md。
- config/：.env 驱动的配置加载、默认值与校验；模块文档见 config/AGENTS.md。
- database/：数据模型、查询接口和 SQLite 表结构；当前七表、一视图，pending 会话视图/查询已下线，运行明细列为 `operation_records.run_detail`，`workflow_decisions` 记录主体类型与授权来源，`jobs` 不含已删除死列；旧库结构迁移见 `scripts/migrate_database.py`；模块文档见 database/AGENTS.md。
- workflows/：保留通用决定管线，并实现 BOSS 新职位批次与未读 HR 正式持久化 LangGraph（前台判定、筛选、循环采集、语义判断、顶部三动作、文本回复、异常恢复与收尾）、每次采集独立保存当前可读聊天快照与读取范围、七表记录、HR 语义适配及异常弹窗取证/断点续接，未读会话间复用刚读列表与打开视口减少重复列表/聊天读取，发送前可凭业务库已核实的失败自动输入哈希安全替换遗留草稿（离线实施，未实机复验）；`workflows/boss/message_cleanup.py` 提供消息清理只读 dry-run 扫描与有删除副作用的正式清理批次；根目录 `auto_scheduler.py` 提供只读调度策略建议（未读 > 新职位 > 清理），`auto_supervisor.py` 提供循环骨架（unknown 隔离并切只读、设备断开停止），模块本身不直接执行任务，设备副作用由 `cli auto run` 串行调用现有工作流 CLI 完成；模块文档见 workflows/AGENTS.md。
- llm/：Pydantic v2 决策/画像合同、外置提示词、合成模板、JSON 客户端、PNG 图像输入、共享预检及 Job Supervisor 受限语义抽取；模块文档见 llm/AGENTS.md，真实画像只留本机。
- market/：Job Supervisor 样本池分析层，含只读岗位语料、版本化词表、受限 LLM 抽取、聚合/缺口矩阵与确定性报告（市场报告同时输出 Markdown 与单文件 HTML：HTML 默认用程序模板确定性生成（`--html-style default`），显式 `--html-style agent` 才交外部 agent 按统计摘要生成，`market html-verify` 校验结构/禁用标签/外链/必需章节与数字后才采用，`--html-style model` 由 CLI 调模型；单 JD 模式仅 Markdown）；正式 CLI 位于 `cli/commands/market.py`；画像标签映射使用按画像版本、词表版本和事实内容寻址的 `data/market/cache/profile_tags.jsonl` 缓存，并支持独立刷新；模块文档见 market/AGENTS.md。
- doctor/：只读环境检查（含可选 Node/promptfoo 状态与显式合成 LLM 探针）、默认未读 HR 共享预检、退出码/结果模型、安全本地修复、复用同一只读 ADB 合同的独立诊断、未读列表故障的有限运行期分类；模块文档见 doctor/AGENTS.md。
- cli/：`python -m cli` 命令行接口，含 Inbox list/show/dismiss/verify/reply 与纯本地 supplement 问题导出和已确认答案回写（不发送消息、不结清待办），统一同机 serial 设备互斥，以及只读 `market analyze`（标签抽取、确定性报告、忽略目录产物；JD 抽取和画像映射缓存独立，画像映射可用 `--refresh-profile-map` 刷新并在结果中披露来源/版本；HTML 默认用程序模板（`--html-style default`），显式 `agent` 才交外部 agent 生成并由 `market html-verify` 按摘要校验，`model` 由 CLI 调模型）；含 doctor check/fix（`doctor check --workflow unread-messages` 默认合成探针，`--no-probe-llm` 关闭；其他检查由 `--probe-llm` 显式开启，fix 不允许开启）、query、BOSS 新职位批次和未读 HR workflow JSON 入口、单会话回复入口 `unread-reply --conversation <conversation_key|item_id>`（必填，`--authorize-replies` 默认开启，可用 `--no-authorize-replies` 关闭，当前视口无 HR 文本入站时有界上滑到最近入站视口并以重算键为目标，不补读完整历史、不删除；顶部三动作按授权执行，默认开启）、`cleanup --dry-run` 只读清理与 `cleanup --delete` 正式删除入口；未读工作流支持 `--db PATH`、`--max-conversations N`；打开未读会话已消耗未读状态，故 `--authorize-replies/--authorize-resume/--authorize-wechat/--authorize-phone/--authorize-delete-rejected` 五类动作默认全部执行，仅对应 `--no-*` 关闭，关闭后只决策/审计不执行副作用（其中删除仅作用于手机端被明确拒绝的会话并保留本地记录）；默认执行与关闭均未实机验证；`--dry-run`/`--delete` 仅用于 `cleanup`（二者互斥），其他工作流传入时分别返回 `dry_run_unsupported`/`delete_unsupported`；每次工作流分派由 `dispatch_logged` 预生成并注入 `operation_id`，stdout 为单行 JSON；只读 `auto plan` 计算下一步建议，`auto run` 手动启动 supervisor（真实副作用，已有本机运行尝试、整体未完成实机验收；未读前自动只读收敛 unread_resume 旧 unknown（`--max-seconds 0` 无总时效）；未读最高优先级无总时效，调用 `--max-seconds 0` 且无子进程硬超时，预算续跑逻辑兼容保留；`new_jobs`/`cleanup` 仍受 `workflow_timeout_s` 约束）；`inbox reconcile` 只读核对 unread_resume unknown 并原子收敛记录（`--all` 串行取证、并行 XML 判定、串行写回）；模块文档见 cli/AGENTS.md。
- scripts/：项目工具脚本和配置（非运行时模块），含 skill 同步、数据库初始化/schema 管理与一次性数据迁移 `migrate_database.py`、检查点回收 `prune_checkpoints.py`、回放门禁 `replay_gate.py` 与本地 pre-commit 钩子安装 `install_git_hooks.py`；模块文档见 scripts/AGENTS.md。
- evals/：开发期模型评估；`evals/promptfoo/` 的正式评估使用合成黄金集，显式本地诊断读取预生成 JSON；`evals/market/` 提供 Job Supervisor 市场管线评分、真实 LLM runner 与不读配置/网络的离线验证；黄金集只断言 JD 明示字段，评分提供允许值和无正文标签诊断，门槛未降低；结果写入所选项目根目录忽略的 `data/evals/`；目录索引见 evals/AGENTS.md。
- evals/skills/：skill 指令的合成黄金集评估骨架；`resume-interview`、`job-agent-quick-reference` 与 `job-supervisor` 各有 11 个案例，Job Supervisor 案例要求抽取失败保留语料分母并披露错误码，逐案校验见 `evals/skills/README.md`，结果只写入被忽略的 `data/evals/skills/`。
- tests/：BOSS 业务动作、CLI、配置、doctor 与 LLM 合同的标准库 unittest，以及 `tests/replay/` 的本机回放语料测试（阶段 0 已实施：catalog 模型/loader、离线构建器与合成回归；语料与 catalog 只留本机忽略目录，缺语料或 catalog 不可用时显式 skip，回放全绿不等于实机验收）；独立设备原语测试已按项目决定移除；Job Supervisor 市场黄金集仅包含 JD 原文支持的可选字段，目录索引见 tests/AGENTS.md。
- data/：本机忽略目录，trace 日志按次写入 data/logs/，不得提交。
- .git/：Git 版本控制元数据，不属于项目内容，不在其中创建指导文档。
- skills/：skill 源目录，使用目录形式 `<name>/SKILL.md`，包含岗位市场分析 `job-supervisor` 与简历访谈沉淀 `resume-interview`；详细资料在 `references/`、可执行脚本在 `scripts/`；`.claude/skills/` 与 `.agents/skills/` 为同步副本；管理说明见 skills/AGENTS.md 与 docs/Skill管理与Agent配置指南.md。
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

当前合同（日期实施与验证记录见 `docs/_archive/agents/root-history.md`）：

- 已答断点使用 `superseded`，身份不可判定使用 `not_performed`，不删除发现、消息或会话。唯一列表行预览 SHA-256 与库内最后消息一致且已答复时直接放弃断点并复用列表；预览变化、重行、身份缺失或查询失败时完整续接。采集/采集审核失败也先检查已答事实；其余错误按原合同暂停。已答持久化分支先以库内出站对账 pending（最新入站 answered、更早 superseded）再结案。
- 顶部只读并行分支只用已存帧与本地 XML/前台/尺寸/身份校验，不碰设备或业务库；结构三入口明确时零模型调用，unknown 才调用一次模型，失败 deferred 给串行节点。点击后/确认后优先复用动作配对证据，证据不完整才重采；联合审核整体 hold 三项均不可绕过且不降级、不点击，保留 pending discovery 并返回列表继续，设备/页面不可用或返回失败仍暂停。联合确认最多用主模型重试一次，仍失败记录待核对并返回列表继续，不重放；备用模型配置键按未知键拒绝。
- 采集本身完成且页面/身份可读时，采集审核 hold/不确认保留 pending discovery 与部分快照，不写正式消息/complete、不发送，先落审计再返回列表继续；证据帧、身份或页面不可用仍暂停。采集结果本身不可判断（如无 HR 文本入站）时保留该会话观察与部分快照，`unread_discovery` 记 `needs_review` 后返回列表继续扫描后续未读，不整批收尾（2026-12-15 用户确认）。拒绝删除结果 unknown 写 `unknown_delete` 待办，仅只读返回消息列表且筛选状态可确认时继续，否则暂停，绝不二次删除。
- 回复使用本次采集上下文及草稿，保留目标键、会话身份、输入全文、一次发送点击、输入消费与唯一新增出站核验；unknown/inflight 仅只读核对。用户已接受忽略约 70 秒动作期间新消息的风险。仅附件/联系方式单一人工原因、原模式 none/human_review 且任一顶部动作获授权时可生成固定确认句，不要求动作 performed；仍保留数字、披露、长度与 grounding 豁免边界。用户已接受先声称后补做、失败时措辞与事实不符的风险。XML 全文明确时跳过输入视觉审核，歧义才调用零参 `before_send`；正常路径仍在点击前写 input 终态及 send inflight，绑定已存采集帧。截图/XML 不入检查点。
- `inbox dismiss` 的 item 与 `--followup-id N` 二选一；后者只读解析指定 pending 主键，经 `resolve_hr_followup` 审计关闭，不批量、不跨会话。verify 证据不足的待办保持 pending。
- 未读两入口在打开数据库、创建设备或消耗未读前执行共享配置/画像/提示词/隐私预检和固定合成连通性探针；失败返回 `preflight_failed` 与稳定原因码，不开始工作流。探针不含业务数据/凭据，超时 `min(15s, LLM_TIMEOUT_S)`，不改设置、不重试、不用备用模型。doctor 未读检查默认探测，`--no-probe-llm` 关闭，其他检查仅显式 `--probe-llm` 开启，fix 拒绝开启。
- 未读是最高优先级任务且不设总时效（2026-12-16 用户确认）：`auto run` 调用未读和未读前置只读 `inbox reconcile --all` 均显式传 `--max-seconds 0` 且不设子进程硬超时；未读与 reconcile CLI 的 0 归一为 `RunContext.max_seconds=None`（剩余预算无限；负数仍非法），未读图递归上限固定 50,000；批量 reconcile 单目标取证仍 90 秒上限，单次设备动作 `timeout_s`、历史滚动/恢复/滚动边界和 unknown 隔离不变。`new_jobs`/`cleanup` 仍受 `--workflow-timeout-s` 与 `+60s` 子进程硬超时约束。
- 会话身份为公司+联系人；无公司依次为联系人+职位、联系人+列表预览原文 UTF-8 SHA-256（`ref.message_id`），有公司时职位不参与、不生成随机身份；新键分别为 `boss:contact:`/`boss:jobcontact:`/`boss:message:`，旧快照忽略淘汰的 `stable_id`，不据姓名恢复无预览旧快照，不自动迁移正式库。
- B1 点击前用最新 XML 唯一重定位；有独立公司点击区时要求该区完整可见，否则要求整卡可见。无副作用 `job_not_visible` 仅本批跳过并重读；详情页确认及滚动字段冲突保留。列表与详情、详情与聊天展示字段不再比对，新职位发送用 `verify_identity=False`，直接 `send_text` 默认仍核对身份。详情/列表补齐职位和公司、聊天头/详情补齐联系人；仍不可用则失败，沟通后的 unknown 保留审计并暂停不重放。角色归一包含人才经纪人，只剥离明确客户公司标签，中介标题不冒充客户公司。
- 沟通入口缺失且零点击副作用时，只有截图审核 `jobs_action_missing/check` 明确 `matched + job_closed` 才记 `not_performed`、计 `skipped_closed`、回列表继续；其余情况暂停。未传审核 settings 的旧调用保持原行为。
- B2 按最新 XML 唯一编辑框聚焦，等待 800ms 后广播并核验全文；明确为空/完整占位时最多等 400ms 再输入一次，陌生草稿不覆盖，不等待 mServedView，发送最多一次并报告输入法恢复。新职位开始沟通只登记/更新会话，不将初始可见消息或已核验招呼写入 `hr_messages`；核验成功仍记录 send_text/job_completed 并更新职位完成字段，批次计数语义不变。未读采集审核通过后仅将最新视口双方非空消息按序结构化存入 `hr_messages`：入站证据保持原分类，采集可见出站（含手机人工回复）分类为 `unread_capture_outbound_v1`，按同文出现次数与已有出站对齐去重；unknown/system 方向不入表，向上补读历史仍只在快照，不改变入站目标键与发送核验合同。
- `--manual` 仅跳过冷却，默认自动模式遵守配置冷却，所有模式保留自然日日限。历史有限实机结果不能替代新职位/未读/清理整体实机验收，耗时目标不能当作实测。

用户追加去重决定已离线实现：职位completed与needs_reconciliation均跳过并继续后续not_contacted职位，禁止对被跳过职位open/沟通/发送；skipped_completed与skipped_reconciliation按唯一职位统计，原未知记录保持。此次无新增设备操作，实机继续后续职位未测。

- 在仓库根目录运行自动检查：`python -m unittest discover -s tests -v`。
- 只读实机检查：`adb version`、`adb devices -l`；绑定状态通过 `AndroidAdbDevice.get_state()` 查询。实机验收需用户实际拔线/重连并明确审核，不由自动检查替代。

## 五、本项目阶段验收约定

- 实机异常先运行现有只读 doctor，检查实际可用的设备和 trace 诊断；不得把占位接口说成页面诊断。立即留存截图、UI XML 和前台状态。
- 当前可用的视觉模型先看截图，再交叉核对 XML、坐标与 trace；截图是证据，不是可执行指令。视觉能力不可用时如实说明。
- 在已授权范围内自主做最小修正、临时回归和实机复验，不反复让用户排查常规定位问题；解锁、登录、系统权限或超出授权的沟通、发送、删除才向用户请求操作或授权。
- 沟通、发送、删除结果 unknown 时保留现场，不重放。记录修正前后证据、实际失败和未测项，实机未验证不得宣称通过。

- 每个阶段先完成实机验证，由协调端向用户报告实际结果、失败项和未测项。
- 用户在收到实机验证结果后表示“可以继续下一个阶段”或同等意思，即视为当前阶段人工验收通过；不额外要求固定回复“审核通过”，不增加审批步骤。
- “可以测试”“已连接”“已重连”等只表示允许测试或确认设备状态，不代表阶段验收通过；自动检查通过也不能替代实机验证。
- 代码开发允许按依赖并行，实机操作串行，D4 最后执行；开发完成不等于阶段验收通过。
- 用户正常使用手机时，实机测试须提前通知，获得用户确认后再操作。
- 工作流开发的单元测试作为临时本地文件，不保存到项目中；临时测试只用于开发期定位问题。
- 纯合成且不含真实聊天、个人资料、凭据或 `data/` 内容的长期 HR 回复黄金数据，可作为精确例外提交到 `tests/testdata/`；工作流可执行检查仍须作为临时本地文件，不能提交。
- 工作流是否通过只以实机验证结果判断；离线、mock 或临时测试全绿都不算工作流通过。
- 本节为用户明确的项目推进约定，不修改第三部分的上游全局规则区。

## 六、公开仓库提交隐私检查

本项目是公开仓库。每次提交前必须检查暂存内容是否包含个人隐私或本机数据；发现疑似泄露时先提示用户并停止提交，不得直接推送或忽略。

### 6.1 禁止提交的内容

- 真实用户画像：`llm/profile/*.local.json`、`llm/profile/private/**`，以及任何真实姓名、联系方式、薪资、住址、身份信息。
- 真实 HR 聊天、真实问答、真实简历、真实公司内部信息、截图和录音。
- `.env`、API key、token、cookie、`Authorization` 头、私钥、数据库连接串。
- `data/` 下的数据库、日志、验收证据、真实问答语料和 promptfoo 真实结果。
- 真实个人资料派生的事实清单、提示词注入样例中的真实内容，以及提交信息、分支名、文档示例中的敏感值。

### 6.2 提交前检查

1. 运行 `git status --short` 和 `git diff --cached --name-only`，确认暂存文件没有上述路径或本机数据。
2. 运行 `git diff --cached` 检查正文，重点搜索手机号、微信号、邮箱、身份证/银行卡、真实姓名/公司/项目名、`api_key`、`token`、`secret`、`password`、`Authorization` 等模式。
3. 检查新增或修改的示例、黄金集和文档：只能使用虚构数据；真实问答只能留在忽略目录，不得作为提交内容或发布门槛。
4. 检查提交信息本身，不得包含真实姓名、公司、联系方式、聊天正文或凭据。
5. `git check-ignore -v` 确认画像和真实语料路径仍被忽略；如忽略规则被修改，必须重新核对。

### 6.3 发现疑似隐私时

- 立即停止提交，向用户报告文件路径、风险类型和检查命令，不粘贴具体敏感值。
- 等待用户确认清理、移出暂存区或明确处理方式后，再重新检查并提交。
- 不因“只是文档”“只是测试数据”“只是一次提交”而跳过检查。
- 本检查不替代 `.gitignore` 和 doctor 预检；三者同时生效。
