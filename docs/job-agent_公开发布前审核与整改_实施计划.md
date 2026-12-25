# job-agent_公开发布前审核与整改_实施计划

- 日期：2026-12-20
- 审核基线：`main` @ `e3bc0f2eb8667664674c8461e99de37a0f0fa6df`
- 文档用途：记录公开发布前的只读审核结论、整改优先级和发布前测试计划。
- 边界说明：本次审核未修改生产代码，未操作真实手机、真实业务库或真实 LLM，也未完成工作流实机验收；以下结论不能替代实机验收结果。
- 结构说明：A6/A7/A10 等条目中的 `actions/boss/messages.py`、`tests/test_boss_messages.py`、`tests/test_workflows/test_workflows.py` 路径与行号以及“根 discovery 不递归”等判断是 2026-12-20 拆分前的历史快照；当前目录与入口以 `actions/boss/messages/AGENTS.md`、`tests/test_boss_messages/AGENTS.md`、`tests/test_workflows/AGENTS.md`、`tests/AGENTS.md` 等当前索引为准，历史行号不再对应当前文件。

> **后续真机进展（当前状态）**：本文是 2026-12-20 的只读审核快照，以下“未实机验收”等结论描述审核当时的状态，不代表当前状态。后续已在真机实际跑通核心流程（新职位批次发送固定招呼、未读 HR 主流程与真实回复、Inbox 人工回复与核对收敛、消息清理正式删除等），同时仍有剩余边界和异常情形在补验；当前统一口径和已验收范围见 [README 当前状态与能力](../README.md)。离线、假数据、自动测试、CI 或回放通过仍不能替代真机验收。

## 目标与范围

目标：在公开发布前明确必须补齐的许可、隐私披露、代码正确性、测试门禁和实机验收事项，并给出可执行顺序。

审核覆盖四块：

1. 文档、公开仓库合规、安装与发布流程；
2. 核心运行时代码质量、安全与发布风险；
3. 测试覆盖、离线门禁与实机验收缺口；
4. LLM、评估、Market/Job Supervisor、Skills 与用户上手准备度。

不在本次范围内：直接修复代码、操作真实设备、读取 `.env`/真实画像/`data/` 内容、调用真实模型或网络、提交真实聊天语料。

## 结论摘要

当前**不建议直接宣称已完成公开发布准备**。离线测试大部分通过，但存在以下硬缺口：

- 根目录缺少项目 `LICENSE`，公开分发和复用许可不明确；
- 外部 LLM 数据流和 BOSS 平台使用风险披露不足，缺少 `SECURITY.md` 与 Linux 安装说明；
- 核心运行时确认 5 项 P1 风险，集中在手机删除审计顺序、多行发送确认、Inbox 回复发送前复核、B4 删除目标匹配和模型/Agent HTML 校验；
- 工作流专项测试当前 1 项失败（固定日期漂移），Profile 测试会向仓库忽略目录写出文件；
- 多条工作流仍未完成实机验收，离线通过、mock 通过或 CI 绿灯不能替代真机结果。

## 发现清单与整改要求

### A. 发布前必须处理（阻断项）

| 编号 | 问题 | 证据 | 影响 | 整改要求 |
|---|---|---|---|---|
| A1 | 根目录没有项目 `LICENSE` | 仅 `skills/resume-interview/references/vendor/offer-toolkit/LICENSE` 等 vendored 文件含自身许可 | 公开分发、修改复用权利不明确 | 确认权利归属，选定并添加根项目许可证，复核第三方 vendored 内容许可 |
| A2 | 缺少外部 LLM 数据流与隐私披露 | `README.md:10-11`、`README.md:102-104` 主要强调本机保存；`llm/client.py:171-219`、`llm/preflight.py:166-194` 显示 HR 消息、已确认画像投影及可选图片会发往用户配置的 OpenAI 兼容端点 | 用户可能误以为聊天内容始终只留在本机 | 在 README/使用说明写清传输范围、服务商留存/训练政策由供应商决定、同意与删除说明，并提供最小化配置指引 |
| A3 | 缺少平台与自动操作风险免责声明 | `README.md:411-424` 未充分覆盖 BOSS 平台条款、账号风控、自动发送/删除风险 | 用户可能低估账号与误操作风险 | 增加清晰免责声明，说明由用户自行确认平台规则与授权范围 |
| A4 | 缺少 `SECURITY.md` 或漏洞披露流程 | 仓库根目录未发现安全披露文档 | 安全问题缺少报告渠道 | 增加安全披露说明与联系方式占位规范 |
| A5 | 未读拒绝会话删除先执行设备动作，后写审计 | `workflows/boss/unread/nodes_exit.py:350`、`:421` | 删除后崩溃或审计失败时，手机已删但业务库无终态，恢复和审计失真 | 设备删除前持久化 reserved/inflight 审计，再写终态；恢复时只读核对，绝不重放删除 |
| A6 | 多行回复可能已发送却被判为未确认 | `actions/boss/messages.py:2317-2323` 用 `text in content.splitlines()`，`:2374-2380` 又要求整段正文等于 `text` | 含换行正文可能进入 unknown 或失败处理并留下待核对状态 | 按完整正文和消息边界识别唯一新增出站，保留输入消费与尾部证据要求；补单行/多行/空行/同文旧消息测试 |
| A7 | Inbox 回复发送前 freshness 回调在正常精确输入路径不会运行 | `workflows/boss/inbox_reply.py:284-304`、`actions/boss/messages.py:2289-2295`；`tests/test_boss_messages.py:635-648` 明确断言精确全文不调用该钩子 | 新入站或人工作答出现后仍可能发送旧草稿 | 将 freshness 检查放入每次点击发送前的必经路径，与输入全文核验分开；补 `run_inbox_reply` 端到端合成测试 |
| A8 | B4 通用删除确认框允许联系人前缀/子串误匹配 | `actions/boss/cleanup.py:576-587` 用双向子串包含判断；合成探针中 `Ann` 可匹配 `Anna` | 可能删除错误联系人的会话 | 规范化后精确相等，并校验确认正文结构与联系人字段完整匹配 |
| A9 | 模型/Agent HTML 校验放过事件属性与实体编码外链 | `market/report.py:1108-1113`；`<body onload=...>`、`<img onerror=...>`、`src=&#104;ttps://...` 可通过 `verify_model_html` | 打开生成报告时可能执行脚本或加载外部资源 | 用 HTML parser 做标签/属性/URL 协议白名单，禁止脚本事件属性和外部资源；补大小写、引号、实体编码、CSS `url()`/`@import` 用例。确定性模板路径当前会转义字段 |
| A10 | 工作流专项测试当前失败 | `tests/test_workflows/test_workflows.py:1389-1390` 固定 `ended_at=2026-12-11`，`:1424-1425` 断言 7 天后为空；`workflows/boss/graph_runtime.py:93-105` 使用真实 `now_local()` | 当前日期下 `CheckpointPruneTests` 失败，且后续幂等/保留断言未执行 | 固定测试时钟，补 cutoff 前/等于/后、无时区旧值、开放线程保留等边界；不得修改生产保留期迁就测试 |
| A11 | Profile 测试会写出临时目录外文件 | `tests/test_cli/test_profile.py:20-23` 创建 `cwd/data`；`cli/commands/_profile_store.py:35-38` 默认输出 `cwd/data/resume/<profile_stem>-resume.json` | 根测试会在仓库忽略目录生成/可能覆盖同名真实派生产物 | 所有输出显式指向临时根或隔离 cwd；使用同名 sentinel 证明旧文件字节不变 |

### B. 发布前强烈建议处理

| 编号 | 问题 | 证据 | 整改要求 |
|---|---|---|---|
| B1 | Linux/Ubuntu 安装说明缺失 | `README.md:63-72` 只给 Windows PowerShell 步骤 | 补充 Ubuntu/Linux clean venv、ADB、环境检查与克隆后步骤 |
| B2 | 文档口径过期/相互矛盾 | `README.md:244` 仍称 supplement 导出/回写“尚未实施”；测试与代码已实现。`tests/replay/AGENTS.md:42` 仍称未覆盖顶部动作/拒绝删除，与现有测试不一致 | 清理过期描述，保持文档与当前 CLI/测试一致 |
| B3 | Skill 索引镜像未同步 | `skills/AGENTS.md:11` 的 Job Supervisor 描述未同步到 `.claude/skills/AGENTS.md` 与 `.agents/skills/AGENTS.md`（运行时 `SKILL.md` 本体一致） | 同步三处索引说明并验证一致 |
| B4 | auto 子进程输出的非法 UTF-8 处理 | `cli/commands/auto.py:231-239` 以文本模式强制 UTF-8 读取子进程输出 | 改为读取 bytes 后显式解码，解码/JSON 失败返回稳定 unknown，并补非法字节用例 |
| B5 | SQLite WAL 并发下的迁移备份一致性 | `scripts/migrate_database.py:643-650` 使用 `shutil.copy2`，调用在 `:734`，而 `BEGIN IMMEDIATE` 位于 `:737` | 改用 SQLite backup API，或先确保停写并取得一致快照；补 WAL 并发备份验证 |
| B6 | `workflows/auto_supervisor.py:14` 未使用导入 | 隔离 Ruff 检查发现 F401；本机 Ruff 版本不满足仓库锁定要求 | 在 `ruff==0.17.7` 环境正式运行并修复 |
| B7 | 发布元数据与新手引导不足 | 无根项目版本元数据、CHANGELOG、发布/tag 说明；Issue 只有 bug 模板；`README.md:57-72` 未给无设备新用户路径，Market 还要求已有岗位库、画像与 LLM | 补版本/变更/发布清单、Issue 模板；补充无设备演示与 Market 前置条件说明 |

### C. 已有防护与不应误判项

- ADB 调用使用参数数组与 `shell=False`，同机 serial 有设备互斥锁；
- 未读发送/删除对 unknown 保留待核对状态，避免直接重放不确定副作用；
- 数据库迁移在事务内执行结构/数据变更并做完整性与外键相关检查；
- 配置只读项目 `.env`，配置错误不回显具体值；
- 确定性市场 HTML 模板会转义字段，HTML 校验缺口集中在模型/Agent 生成路径；
- `.gitignore` 已覆盖 `.env`、`data/`、本地画像/private 目录、缓存和检查点；未确认到硬编码凭据或真实个人信息。注意：本轮缺 gitleaks，尚未完成全历史密钥扫描；
- 本轮曾核验 `README.md`/`docs/AGENTS.md` 本地 Markdown 链接均解析正常，相关文件均已跟踪；此前一处“死链”报告已排除。

## 测试现状与证据

### 已执行的离线检查

| 检查 | 命令 | 结果 |
|---|---|---|
| 根测试 | `python -B -m unittest discover -s tests -q` | 701 tests：653 通过，48 skip，0 failed |
| 工作流专项 | `python -B -m unittest discover -s tests/test_workflows -q` | 203 tests：202 通过，**1 失败**（`CheckpointPruneTests`） |
| 回放门禁 | `python -B scripts/replay_gate.py` | executed=73，skipped=28，failed=0，`coverage: incomplete`；实际非 skip 45 |
| Market 离线校验 | `python -B evals/market/validate_offline.py` | 通过（20 JD 抽取、6 画像映射） |
| Promptfoo 离线校验 | `python -B evals/promptfoo/validate_offline.py` | 通过（case_count=22）；因缺 `node_modules/promptfoo`，真实 Promptfoo CLI + localhost 假模型 smoke 分支未运行 |
| Skills 离线校验 | `python evals/skills/validate_offline.py` | 通过：quick-reference 16、job-supervisor 11、resume-interview 11 |
| Ruff | `python -B -m ruff check . --no-cache` | 未执行 lint：本机 Ruff 0.14.10 不满足 `pyproject.toml` 要求的 0.17.7 |
| 隔离 Ruff | 仅针对核心目录的静态检查 | 发现 `workflows/auto_supervisor.py:14` F401 |

### 尚未运行或未验证

- gitleaks 与全 Git 历史密钥扫描；
- GitHub Actions 云端 Ruff、gitleaks、Ubuntu/Windows unittest 结果；
- 真实三轮模型评估（HR Promptfoo、Market、Skills）；
- 真实手机/ADB 操作、真实 LLM/网络调用；
- 真实业务库迁移：不得把真实业务库作为发布回归素材，应使用合成旧 schema 数据验证。

### CI 与离线门禁边界

- CI 运行 Ruff、全历史 gitleaks、Windows/Ubuntu Python 3.13 下的根 discovery 与工作流专项 discovery；不运行正式模型评估或真实设备工作流。
- 根 `tests` discovery 不递归 `tests/test_workflows`，当前 CI 已显式补跑专项。
- `scripts/replay_gate.py --full` 仍只跑根 discovery；`--staged` 只对 `actions/boss/` 与 `tests/replay/` 触发。
- 缺本机语料导致根 48 skip、回放 28 skip；skip 不代表覆盖通过。真实页面语料属于本机数据，不应为公共 CI 可复现而提交真实聊天/截图。
- 未读批量合成回放强制 `max_conversations=1`，不能证明多会话、跨屏列表复用、预览变化或同名身份串线。
- 并行测试中实际并发重叠使用独立小示例图，不是生产图进程级故障注入证据。
- 测试输出存在 `action-*.hold` 的 `ResourceWarning: unclosed file`；需专项验证异常退出后的句柄/锁释放。
- HR 22 例、Market 20 JD/6 画像、Skills 11/11/16 例均为合成/离线覆盖；正式评估需人工审失败样例，不能只看退出码。Promptfoo 缺三键时会回退同模型自评并披露，Market fake 响应直接由 expected 构造，不能证明真实抽取泛化。

## 尚缺测试与实机验收计划

### 功能验收矩阵

| 功能 | 已有证据 | 待补测试/验收 |
|---|---|---|
| 新职位批次 | B1/B2、关闭职位、去重和预算合成测试；有限真机尝试 | 完整批次未验收；列表翻页、字段缺失、≤60 秒停手、遗留草稿替换、unknown 停止、真实冷却/日限 |
| 未读 HR | 历史真机整批和回复场景；合成授权、顶部动作、unknown、拒绝删除测试 | 五类默认授权与 `--no-authorize-*` 组合未整体验收；预检失败不消耗未读、审核 hold、`needs_review`、筛选恢复、身份漂移、多会话、断点 |
| `unread-reply` | 目标入口、页面路由、授权与 unknown 合成测试 | 未实机验收；目标身份、没有 HR 入站、有限补读、一次回复、重启 unknown |
| `chat-shortcut` | 结构识别、唯一入口、确认/取消/unknown 测试与局部界面观察 | 正式 CLI 端到端未验收；resume/wechat/phone 确认、取消与弹窗语义 |
| Inbox `list/show` | SQLite 投影与 CLI 测试；`show` 输出正文 | 纯本地无手机验收；检查输出格式、空结果和隐私提示 |
| Inbox `reconcile` | 状态分类、原子收敛、串行取证、并行 XML 判定测试 | 多目标顺序、设备中断、部分失败、重复运行幂等需系统验证 |
| Inbox `verify` | 逻辑测试、尾部证明合成测试、历史局部尝试 | 正向核对尚未实机达成；新入站与证据不足应保持 pending |
| Inbox `reply` | B2 发送合同与记录层测试；缺直接 `run_inbox_reply` 执行测试 | freshness hook 的 A7 缺口；目标竞态、unknown、审计/出站核验、单条授权实机缺失 |
| Inbox `supplement/dismiss` | CLI 合成覆盖导出、确认回写、单目标关闭 | 修正 `README.md:244` 过期口径；补真实使用路径说明 |
| `cleanup --dry-run` | 假设备扫描、筛选、重叠和边界测试 | `swipe_fraction=0.25` 未真机校准；列表底部约 30 天边界未证明 |
| `cleanup --delete` | B4 唯一目标、先审计、unknown 不重试、本地数据保全合成测试 | 正式删除未实机验收；必须使用隔离测试会话，不拿真实 HR 会话做回归 |
| `auto plan/run` | 策略、掉线、unknown 隔离、冷却、命令构造离线测试 | `auto run` 整体未验收；需在其他工作流风险解除后分阶段验证调度与只读隔离 |
| 画像/简历 | `init/import/apply/render`、权限/转义离线测试；Resume golden 2 例 | A11 测试隔离；复杂资料、路径与写失败、打印分页/ATS 未实测 |
| Doctor 探针 | 合成 transport 覆盖 payload、错误码、超时、开关 | 在授权端点用合成画像验证脱敏、超时和稳定错误码，无响应正文/私密值回显 |
| Market/Job Supervisor | 20 JD/6 画像 fake transport、聚合和报告离线通过 | 真实三轮评测未做；只承诺样本范围内结果，不代表市场总体 |
| 数据库迁移 | 23 个 DB 测试覆盖预演、回滚、幂等和 schema | 用合成旧 schema 做备份/恢复/迁移后计数、外键、重复 no-op 验证；不直接对真实库测试 |
| 跨平台/安装 | CI 配置 Ubuntu/Windows Python 3.13；本轮只在 Windows 验证 | clean venv 安装、Unicode/空格路径、ADB/PATH、设备授权/断线、文件锁竞争与进程退出释放 |

### 发布前测试与整改阶段

#### 阶段 0：合规与披露先行

- 确认许可证并添加根 `LICENSE`，复核 vendored 内容许可；
- 补隐私/外部 LLM 数据流说明、BOSS 平台风险/自动发送删除免责声明、`SECURITY.md`、Linux/Ubuntu 安装步骤；
- 清理 B2/B3 文档口径与技能索引差异。

#### 阶段 1：核心正确性修复

- 修复 A5–A9 五项核心 P1，以及 B4/B5 两项 P2；
- 为每项补至少一个防回归合成测试，重点覆盖：
  - 设备删除前预留失败不删除、动作后/终态审计前崩溃、终态审计失败、恢复不重放；
  - 单行/多行/空行/已有同文旧消息；
  - Inbox 回复精确与不精确输入路径下的新入站核验；
  - `Ann`/`Anna`、同名不同公司、空白/标点规范化、确认框额外文本；
  - HTML 事件属性、大小写、单双/无引号、实体编码 scheme、协议相对 URL、CSS `url()`/`@import`。

#### 阶段 2：测试门禁转绿

- 修复 A10（固定 `CheckpointPruneTests` 时钟，保留删除/保留/幂等断言），运行：
  - `python -m unittest tests.test_workflows.test_workflow_core.CheckpointPruneTests -v`
  - `python -m unittest discover -s tests -q`
- 修复 A11（Profile 测试输出显式临时根，同名 sentinel 不变，测试后仓库无新增本机产物）；
- 补 A7 的 `run_inbox_reply` 端到端合成测试（真实入口 + 真实 B2 + 临时 SQLite + 替身帧）；
- 在 `ruff==0.17.7` 环境运行 `python -m ruff check .`；
- 运行 gitleaks 全历史扫描，核对 GitHub Actions 的 Ruff、Windows、Ubuntu、gitleaks 结果并记录 skip。

#### 阶段 3：扩展离线与跨平台证据

- 扩展纯合成多会话回放：至少 2 会话、跨屏、重叠缺失、预览变化/同名不同公司、unknown 不重试；
- 扩展 `evals/skills/` 与 HR/Market 正式评估边界说明，正式三轮评估需经授权模型端点并写入忽略的 `data/evals/`；
- 在 Windows 与 Ubuntu/Linux clean venv 安装，验证 JSON UTF-8、Unicode/空格路径、无 probe doctor、合成 DB 初始化/迁移/prune dry-run、文件锁竞争和进程退出释放；
- 验证 `action-*.hold` 的异常退出句柄/锁释放，消除 ResourceWarning 风险。

#### 阶段 4：分功能实机验收

- 真机前必须提前通知用户并获得确认；同机设备操作串行；
- 先只读或关闭发送/删除授权，再逐项打开授权；
- 依次覆盖：新职位批次、未读 HR、unread-reply、chat-shortcut、Inbox（verify/reply/reconcile）、cleanup（先 dry-run 后删除）、auto plan/run、Doctor 探针；
- 每阶段保存截图/XML/trace/JSON 证据（仅本机忽略目录），报告成功、失败与未测项，由用户决定是否接受阶段结果；
- 禁止把真实 HR 会话当作删除/清理回归素材；不使用真实业务库做迁移测试。

## 里程碑与排期

| 里程碑 | 交付物 | 退出条件 |
|---|---|---|
| M0 合规与文档 | LICENSE、隐私/风险/安全披露、Linux 安装说明、文档口径修正 | 文档评审通过，敏感信息扫描不引入真实数据 |
| M1 核心修复 | A5–A9 + B4/B5 修复与回归测试 | 新增用例全绿，关键副作用路径对照合同复核通过 |
| M2 测试门禁 | A10/A11、Inbox 集成测试、Ruff 0.17.7、gitleaks、CI | 两套 discovery 0 失败，CI 各 job 通过或明确记录 skip |
| M3 跨平台与扩展 | 多会话合成回放、clean venv 跨平台验证、正式评估记录 | 关键场景非 skip 数可核对，失败样例有结论 |
| M4 实机验收 | 分功能实机报告与用户确认 | 用户在实机结果后接受各阶段，不把离线/CI 当作验收 |

排期为相对顺序，不设虚构日期；实际时间取决于授权、手机可用时间和模型端点可用性。

## 任务分解（WBS）

1. 合规文档：添加 `LICENSE`、`SECURITY.md`、隐私与平台风险章节、Linux 步骤、修正过期文档与技能索引。
2. 删除安全：修复未读拒绝删除前置审计、B4 联系人精确匹配和对应测试。
3. 发送安全：修复多行回复确认、Inbox freshness 必经检查和 `run_inbox_reply` 集成测试。
4. HTML 安全：实现结构化 HTML parser 白名单校验并补安全用例。
5. 杂项稳健性：fix auto 非法 UTF-8 处理、迁移备份一致性和 F401。
6. 测试隔离：修复检查点时钟与 Profile 测试写入路径。
7. 发布门禁：锁定 Ruff 版本、gitleaks、GitHub Actions 核对与 skip 记录。
8. 实机验收：按功能矩阵逐项执行，保留证据并等待用户阶段确认。

## 依赖与约束

- 遵循根目录 `AGENTS.md` 与各目录 `AGENTS.md`；
- 配置只读项目根 `.env`，不读取系统环境变量；不得提交 `.env`、真实画像、真实聊天、截图、录音、数据库和 trace；
- 真实用户画像/真实语料只用本机忽略目录；公开仓库仅使用合成数据；
- 实机测试需用户提前确认；发送、删除、输入法、滚动和异常恢复必须实机验证；
- 不在真实业务库上执行迁移；不读取或输出凭据、token、cookie；
- 离线校验、mock、CI 绿灯与实机验收相互独立，不得互相替代。

## 风险与应对

| 风险 | 应对 |
|---|---|
| 未修复删除/发送缺陷直接公开导致误删或重复发送 | 合并前必须通过 M1 回归与关键路径复核；默认授权高风险操作在发布说明中明确提示 |
| 外部模型隐私理解偏差或服务商留存风险 | 文档明确数据流与供应商政策，用户自行选择配置端点 |
| 测试日期漂移或测试污染本机生成物 | 固定时钟、临时目录隔离、sentinel 校验、CI 无本机数据依赖 |
| 语料缺失导致测试 skip 被误当覆盖 | 门禁输出明确披露 skip/incomplete；发布报告记录非 skip 数与未测范围 |
| 实机环境不稳定或设备被用户占用 | 提前确认手机可用，只读优先，失败保留现场、不盲目重放 |
| 修复引入行为变化但文档未同步 | 每次行为边界变化同步对应实施计划和目录 AGENTS.md |

## 验收标准

发布前必须满足：

1. 根 `LICENSE`、隐私/外部 LLM 数据流说明、BOSS 风险免责声明、`SECURITY.md`、Linux 安装说明已补齐；
2. A5–A9 五项核心 P1 已修复并有回归测试；A10 失败消失；A11 测试不再写仓库目录；
3. `python -m ruff check .` 在锁定版本下通过；gitleaks 全历史扫描通过；GitHub Actions Ubuntu/Windows 的检查结果已核对并记录 skip；
4. 两套 unittest discovery 无失败；回放门禁明确披露覆盖范围；
5. 实机验收矩阵中每条工作流按约定范围获得用户确认，报告写明实际结果、失败项与未测项；
6. 发布说明明确“离线/合成通过不等于实机通过”，并列出未实机验收范围。

## 发布与回滚

- 发布前检查：`git status --short`、`git diff --cached --name-only`、隐私/密钥检查、文档链接检查、锁定版本 Ruff、gitleaks、CI 结果、实机验收记录；
- 若仓库已经公开：优先立即处理证书缺失、隐私/平台风险披露和 A5–A9 核心风险，并在发布说明中诚实披露未实机验收范围；
- 本阶段为文档记录，不涉及生产代码回滚；后续修复任务应按小批次提交，出现回归时可按问题逐项回退对应修复，保留审计与测试证据。

## 附录：审核任务台账

| 审核任务 | 任务/派发标识 | Worker / 分支 / worktree | 实际 agent | 结果 | 回收结果 |
|---|---|---|---|---|---|
| 文档、公开仓库合规与发布流程 | `task_5c0764e8389f` / `ctx_bc35fc70d198` | `term_666ca1d5...` / `bin448482/release-audit-docs` / `release-audit-docs` | codex | succeeded；排除一处死链误报 | 只读不合并；release ✓；worktree rm ✓ |
| 核心运行时代码审核 | `task_536e53532f67` / `ctx_762b08fe0952`（补报告 `task_6afd0da71ce5` / `ctx_c13fb273c38f`） | `term_4f04cd83...` / `bin448482/release-audit-core` / `release-audit-core` | codex | succeeded | 只读不合并；release ✓；worktree rm ✓ |
| 测试覆盖与实机验收缺口 | `task_3065e3e27585` / `ctx_b2faba7f2d06`（补报告 `task_7180e62f1aa0` / `ctx_bdc6d3729ce4`） | `term_b4e042eb...` / `bin448482/release-audit-tests` / `release-audit-tests` | codex | succeeded | 只读不合并；release ✓；worktree rm ✓ |
| LLM/评估/Market/Skills | `task_7dd600dca47b` / `ctx_0bdc776feb4b` | `term_a90fa518...` / `bin448482/release-audit-ai` / `release-audit-ai` | codex | succeeded | 只读不合并；release ✓；worktree rm ✓ |

过程说明：

- 四个 worktree 均已通过 `orca worktree rm --run-hooks` 回收；主仓库工作区在审核结束时干净，审核未产生代码合并；
- 测试审核在临时 worktree 的忽略目录生成 3 个合成 JSON，随 worktree 回收，未触碰主仓库；
- 核心代码审核曾短暂写入候选修改并还原，协调端核对磁盘字节与 HEAD 一致后清理；
- 本文件只汇总 2026-12-20 审核当时的结果，不构成对当时未实机验收项的通过声明；后续真机进展见上方“后续真机进展”说明与 [README](../README.md)。
