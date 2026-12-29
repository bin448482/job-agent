# 黄金测试集与话术定制使用说明

本文面向第一次配置 job-agent 的求职者，说明如何准备模型与画像、调整话术、使用合成黄金集检查改动，并理解离线结果的边界。所有示例内容均为虚构；真实画像、真实聊天、密钥和评估产物只留在本机忽略目录。

## 建议的上手顺序

### 1. 安装依赖并准备本机配置

按根目录 README 安装 Python 依赖，复制 `.env.example` 为项目根目录 `.env`。项目配置只读取这个 `.env` 文件，不读取系统环境变量。未读 HR 需要完整的 `LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY`；可选评估评分模型 `LLM_GRADER_BASE_URL`、`LLM_GRADER_MODEL`、`LLM_GRADER_API_KEY` 也放在同一个文件。密钥不要写入文档或 Git。未读工作流会把 HR 会话消息和已确认画像投影发送到你配置的 OpenAI 兼容端点；视觉审核需要时还可能发送截图，留存、训练和删除政策由服务商决定，请先确认服务商和必要同意范围。

### 2. 检查未读工作流配置

```powershell
python -m cli doctor check --workflow unread-messages --json
```

未读检查会做本地配置、画像和提示词预检，并发出一次固定的合成连通性探针，确认模型接口可用。探针只发送固定测试内容，不含画像、聊天或凭据；它不是 HR 回复评估，也不操作手机。真正启动未读工作流后，HR 会话消息和已确认画像投影会按上述配置发送到外部端点，视觉审核可能附带截图。可用 `--no-probe-llm` 关闭探针，只检查本地配置。未读工作流自身启动时仍会强制运行共享预检和探针。

### 3. 建立画像、导入简历并确认事实

复杂简历可通过 `resume-interview` skill 整理成 `ResumeData`；`profile import` 对约定 Markdown/文本做确定性解析，生成待确认候选，不调用模型、不自动写成可答事实。审阅候选后用 `profile apply` 明确确认，再用 `profile render` 生成派生 JSON 和 HTML：

```powershell
python -m cli profile init --profile llm/profile/candidate.local.json --disclosure "我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通。项目实现：https://github.com/bin448482/job-agent"
python -m cli profile import --from data/resume-input.md --profile llm/profile/candidate.local.json --out data/profile/candidates.json
python -m cli profile apply --candidates data/profile/candidates.json --confirm-ids <已核实候选ID> --profile llm/profile/candidate.local.json
python -m cli profile render --profile llm/profile/candidate.local.json --template default
```

只有用户确认、且 `handling="answerable"` 的事实会进入模型投影；`needs_human`、`internal_only` 等未确认或内部事实不会用于生成个人事实回复。真实画像应放在被忽略的本机路径，不能提交。简历模板 `default`、`timeline`、`modern` 只改变 HTML 展示，不改变事实或模型可回答范围。

边界提醒：同一个项目目录只支持一个人使用；多人共用一台开发机时必须各自独立的项目目录/checkout（或独立副本）和独立的 `.env`、业务数据库、`llm/profile/` 画像、trace 日志与 `data/` 输出。`--profile`/`--db` 只是同一使用者管理多份画像/数据库的局部选项，部分工作流不支持按用户切换数据，不能用它们在同一个项目目录里隔离多人。

### 4. 先定制画像字段，再考虑提示词

普通用户的主要定制入口是自己的 profile，详见下方“三档定制”。新职位固定招呼、披露句、回答偏好等有明确画像字段；默认招呼与默认披露句都明确写明“求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能）”，默认新职位招呼附个人主页 `www.miidea.top`（不含 GitHub 项目链接），默认披露句保留项目实现链接 `https://github.com/bin448482/job-agent`，避免被误解为 BOSS 直聘官方或内置功能。等待话术与业务决策提示词属于维护者路径，不是每个用户都要改的个人配置。

### 5. 先做离线检查，再谨慎小范围真机试跑

先运行相关离线校验和单元测试。若要观察未读流程，第一次建议关闭会发送或删除的授权动作，只观察决策和审计：

```powershell
python -m cli workflow unread-messages --serial SERIAL --no-authorize-replies --no-authorize-resume --no-authorize-wechat --no-authorize-phone --no-authorize-delete-rejected
```

五类动作默认都是授权开启的：文字回复、发简历、换微信、换电话、删除明确拒绝的手机端会话。每个 `--no-*` 只关闭对应副作用。即使关闭副作用，打开会话仍会消耗手机端未读状态；设备操作也应在用户方便时进行。先检查结果，再决定是否在小范围内逐步启用动作。

出问题时查看本地 Inbox 待办（`python -m cli inbox list --needs-review`）及 `data/evals/` 下的离线评估结果。离线黄金集/校验属于确定性验收门禁的组成部分，但不冒称为“真机通过”；真实 BOSS 手机运行只作现场观察，当前测试体系与遗漏见[测试验收体系说明](job-agent_测试验收体系_说明.md)。

## 一条 HR 回复如何产生

下面按实际处理顺序说明从 HR 消息到草稿、动作和待办的链路。可核对点帮助定位问题；授权开关只控制对应副作用，不会把模型建议变成授权。

| 步骤 | 处理内容 | 用户可核对的位置 / 影响开关 |
|---|---|---|
| 1. 启动预检 | 检查 `.env`、画像、提示词版本/哈希和隐私边界，再发固定合成探针；失败时不启动工作流。 | `python -m cli doctor check --workflow unread-messages --json`；`--no-probe-llm` 只关闭 doctor 的探针，工作流入口仍强制探针。 |
| 2. 采集当前会话 | 打开未读会话，采集可读消息并保存本地快照；打开会话会消耗未读状态。 | 看工作流 JSON、Inbox 与本地审计；`VISUAL_REVIEW_MODE` 决定视觉审核是 fallback 还是 always，不决定发送授权。 |
| 3. 投影画像事实 | 只把已确认的 `answerable` 事实投影给模型。`kind="fact"` 可作为直接事实；`kind="transfer"` 只能按相近能力可迁移/可复用来表达，不可声称做过目标情境中的具体产品或项目。 | `profile render` 检查已确认事实；未确认项在 profile 中仍为 `needs_human`，不会进入模型投影。 |
| 4. 生成决策与草稿 | `hr_decision` 提示词结合当前消息和允许的事实，输出意图、子意图、证据、已用事实、缺失事实、`response_mode` 与 `reply_text`。 | 可在 Inbox 查看待办和决策记录；关闭 `--no-authorize-replies` 不影响草稿决策，只阻止自动文字回复。 |
| 5. 程序侧合同处理 | 程序核对证据引用与数字/实体 grounding，并按同会话已记录/已核实出站状态处理 disclosure：首次（或历史未知）在草稿末尾追加一次默认明确说明独立开发、非 BOSS 直聘官方功能并含项目实现链接的披露句；历史出站已含完整披露句或批准项目链接时不重复追加，并移除当前草稿里重复写出的句子；仅含新职位个人主页 `www.miidea.top` 的招呼不算已发项目链接；薪资固定推迟/承接句由程序确定性替换；`holding_message` 独立生成等待话术，不回答业务问题、不作承诺且必须原样包含 disclosure，历史已披露时发送前去除重复披露句；发送前校验完整句子并拒绝截断引导语/空占位，披露去除后或发送前不合格回退固定安全等待句；当 `intent=needs_human`、模式为 `none`/`human_review`、人工原因仅为附件/联系方式、至少一个顶部动作获授权且非 `skip_top_actions` 时，程序可生成固定确认句，不要求动作已执行；混合原因不适用，未披露时仍追加 disclosure。 | 通过 `inbox show ITEM --format json` 查看可见待办和核对状态；`--no-authorize-replies` 关闭普通文字发送。个人话术应改画像字段，程序兜底合同不靠自写数字覆盖。 |
| 6. 按授权执行动作 | 按运行合同处理发简历、换微信、换电话和文字回复；五类动作默认授权开启。 | `--no-authorize-resume`、`--no-authorize-wechat`、`--no-authorize-phone`、`--no-authorize-replies` 分别关闭对应动作；`--no-authorize-delete-rejected` 关闭明确拒绝会话的手机端删除。 |
| 7. 核验并收尾 | 记录动作和消息；结果 unknown 时保留现场与 Inbox 待核对项，不重发、不重放。采集不足或事实缺失时保留待办。 | `python -m cli inbox list --needs-review`、`python -m cli inbox show ITEM --format json`；按待办类型选择只读核对、人工回复或补充事实。 |

### 路线 A：人工回复并修正事实

这是日常的事实层闭环。先用 `inbox show` 核对 HR 原问题、已保存证据和待办原因。若缺少个人资料，运行 `python -m cli inbox supplement --item ITEM --format json` 导出问题；填写用户确认的答案，再用 `python -m cli inbox supplement --item ITEM --answers-file data/inbox/answers.json --profile <画像路径>` 回写。补充操作不发送消息，也不自动关闭原待办。

如需由用户直接回复 HR，可准备本机文本文件并运行 `python -m cli inbox reply ITEM --text-file data/inbox/reply.txt --serial SERIAL`。命令原样发送文件内容（含换行），每次调用只发送一次并重新核对会话身份与最新尾部；手动回复面向整个会话，目标旧消息滚出视口、最新入站变化或旧待办已关闭仍可发送，同会话无未决发送时可连续多次调用（含分条发送）。unknown 保留待办、不重发。成功发送后该会话 pending 待办正确收尾（最新入站 answered，同会话更早待办标记为 `superseded`）；补资料待办仍需按 Inbox 合同处理。人工出站回复会作为会话中已回应的立场，后续决策不会重复回答已经答过的问题。

对已核验的人工问答，可再运行 `python -m cli profile extract --db <业务库路径> --profile <画像路径> --out data/profile/candidates-extract.json`。它最多从每条答复抽取 3 个候选，数字必须出现在答复原文中；输出只是待确认 `ResumeData`，不会自动写画像或授予可答权限。审阅候选后必须显式运行 `python -m cli profile apply --candidates data/profile/candidates-extract.json --confirm-ids <已核实候选ID> --profile <画像路径>`；确认写回的事实才会成为 `answerable` 并影响后续草稿。人工回复不会自动改提示词，也不会未经确认就变为可答事实。

### 路线 B：维护者修正黄金集与提示词

当同类话术错误反复出现，先判断根因是提示词规则、画像事实投影还是程序兜底。提示词适配问题应先抽象为纯合成案例：使用虚构人物、公司和数字，写清预期与逐案 rubric，再按仓库维护流程更新 `tests/testdata/hr_reply_golden.json`。不得把真实聊天、画像或模型原始输出写入仓库。

维护者随后修改 `llm/prompts/hr_decision/system.md` 或 `llm/prompts/holding_message/system.md` 中对应规则，递增文件首行 version 标记，并同步更新 `llm/AGENTS.md` 索引。HR 决策提示词 `hr_decision_v2_20261227_2` 明确薪资期望不进入 `missing_fact_keys`、附件/联系方式待办不是缺失个人事实、多意图逐项核对个人事实且薪资等子意图规则不得清空其他缺失键、面试时间未配置时保留 `interview_availability`、多 JD 的经验匹配度不代表候选人主观偏好、岗位匹配/胜任回复要把 JD 职责与相关画像事实对应说明、通用岗位匹配与职业方向规则（语言能力事实不是职业方向；教学/培训、销售/退税/底薪提成、客服/售后/社群运营、低薪无技术内容等明确非目标类别应 declined/draft 礼貌婉拒、原因码 `role_mismatch`；泛产品/运维/外包/联合创始人/硬件缺经历等不确定岗位应 needs_human/human_review、空回复；均不自动发简历/换微信/换电话，只有语言能力事实或缺少职业方向证据时保守转人工，真正匹配的 AI Agent/大模型/算法/后端/全栈/数据/架构/FDE/技术负责人/CTO/AI 技术产品等技术岗保持 interested，程序侧有确定性兜底与顶部动作二次门控）、重复正文不因 processing_pointer 而消歧、真正缺少理解语义的前文时使用 uncertain/none/空草稿，并要求身份说明原样使用 `identity.disclosure`、不得暗示 BOSS 直聘官方或内置功能；等待话术提示词 `holding_message_v3` 同样要求原样包含 `identity.disclosure`，不得改写其中的身份说明，也不得暗示 BOSS 直聘官方或内置功能，并要求输出完整可直接发送的过渡句、不得只写无下文引导语或以冒号/逗号/破折号/省略号结尾或只含披露句；程序侧另校验披露移除后的正文并回退固定安全等待模板。Promptfoo rubric 对每个语义检查提供显式描述，并只在合成 grader 上下文中说明程序侧薪资底线和确定性固定无数字婉拒；婉拒可说明岗位薪资条件不适合或因此不继续沟通，披露禁令针对候选人期望薪资的金额或区间；生产模型请求不携带该字段。依次运行对应 `validate_offline.py`、需要时运行三轮 `python evals/promptfoo/run_formal.py --rounds 3`、doctor 合成探针，最后做小范围真机观察。三轮正式评估结果只留在 `data/evals/`；不得降低硬断言或 rubric 分母。

若要复盘真实语料，只能由用户明确在本机使用 `export_reference_qa.py --include-real` 导出到忽略的 `data/evals/reference-qa/`，先用 `diagnose_local.py --include-real ... --dry-run` 检查，再决定是否进行本机非门槛诊断。原始导出、诊断配置和模型回答不得提交或上传；只有经过脱敏、虚构化和人工审核的独立合成案例，才可考虑进入长期黄金集。

## 这不是自动学习

系统没有定期自动训练、自动改写提示词或自动把真实聊天转成黄金集的机制。`auto run` 只按既定优先级调度未读、新职位和清理工作流，不会学习用户的人工回复。所谓“定期修正”是用户或维护者主动执行的人工闭环：

| 建议频率 | 检查与命令 | 产物 | 完成标准 |
|---|---|---|---|
| 每次未读批次前 | `python -m cli doctor check --workflow unread-messages --json` | 配置、画像、提示词预检与合成探针结果 | 预检无错误；探针成功或用户明确知道关闭探针仅检查本地配置。 |
| 每批处理后 | `python -m cli inbox list --needs-review`，逐条用 `inbox show ITEM --format json` | 待人工处理、unknown 或事实缺口清单 | unknown 只核对不重放；缺资料的待办有明确后续处理。 |
| 出现事实缺口时 | `inbox supplement`；必要时对已核验问答运行 `profile extract`，审阅后 `profile apply --confirm-ids ...` | 经确认的 profile 事实 | 只有确认项进入 `answerable`；原待办按其合同单独收尾。 |
| 发现重复话术模式错误时 | 新增/调整纯合成黄金案例，改对应提示词并递增版本；运行相关 `validate_offline.py` 和三轮 promptfoo | 黄金集、提示词 diff、忽略目录评估摘要 | 硬断言与 rubric 分母不降低；结果可复核且不含真实资料。 |
| 提示词或运行规则调整后 | 对应离线校验与单元测试；需要时正式三轮评估；可选真机观察 | 本机诊断记录与实际观察 | 先确认确定性门禁结果，再单独记录真机现场观察；离线/合成结果不冒称为“真机通过”。 |

普通用户日常优先走路线 A；只有维护者在复现稳定的系统性话术错误时才走路线 B。

## 黄金集地图：三层各自证明什么

| 层 | 数据与入口 | 是否调用模型 | 能说明什么 | 不能说明什么 |
|---|---|---|---|---|
| HR 回复决策 | `tests/testdata/hr_reply_golden.json`；离线校验：`python evals/promptfoo/validate_offline.py`；正式三轮：`python evals/promptfoo/run_formal.py --rounds 3` | 离线校验不读 `.env`、不调模型；正式评估调用生产 `decide_hr_intent` 和独立 rubric judge。若未完整配置 `LLM_GRADER_*`，会回退到 `LLM_*` 同模型自评并在摘要披露。 | 检查合成 HR 情境下的意图、证据、事实引用及禁止编造等合同。 | 不证明真实 HR 对话效果、设备行为或“真机通过”。正式评估需 Node.js、固定版本 Promptfoo 和本机 `.env`；结果写入忽略的 `data/evals/`。案例数量以 `tests/testdata/hr_reply_golden.json` 数据为准。 |
| Job Supervisor 市场管线 | `tests/testdata/market_golden.json`；`python evals/market/validate_offline.py` | 离线校验使用假服务，不读真实配置、不访问模型；正式评估 `python evals/market/run_eval.py --project-root <项目根目录> --env-file <本机.env> --rounds 3` 会调用模型。 | 检查合成 JD 要求抽取、画像标签映射和确定性聚合管线。 | 不证明真实岗位样本质量、HR 回复或手机工作流。 |
| Skills 指令 | `evals/skills/<skill_id>/cases.json`（当前计数：`resume-interview` 18 例、`job-supervisor` 12 例、`job-agent-quick-reference` 23 例、`job-agent-onboarding` 20 例）；`python evals/skills/validate_offline.py` | 离线校验使用临时合成数据和假服务；正式三轮 `python evals/skills/run_skill_eval.py --skill <id> --rounds 3 --env-file <项目根目录>/.env` 调用模型。 | 检查 `resume-interview`、`job-agent-quick-reference`、`job-supervisor`、`job-agent-onboarding` 等 skill 在合成任务中的指令表现（含零背景入口、体检失败映射、设备分支、停止/unknown 路径、汇报模板与交互后主动询问是否更新 profile 场景）。 | 不证明画像事实真实、技能适用于所有情形或真机流程通过。 |

HR 的 `diagnose_local.py` 与 `export_reference_qa.py` 是显式启用的本机真实语料诊断工具，不是门槛，不进入正式黄金集。导出文件、诊断配置和结果可能包含真实输入或模型回答，只能留在本机 `data/`，不得提交或上传。

## 三档定制

### 第一档：普通用户修改本机画像

| 字段或选项 | 在哪里改、如何验证 | 约束与生效范围 |
|---|---|---|
| `new_job_greeting` | 在本机 profile JSON 中设置；新职位批次使用画像值，否则回退通用默认句。可运行 `python -m cli workflow new-jobs --help` 查看入口。 | 单行，最多 500 字符。只影响新职位固定招呼，不调用 LLM。默认句明确写明“求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能）”并附个人主页 `www.miidea.top`，不含 GitHub 项目链接。 |
| `identity.disclosure` | `profile init --disclosure "..."` 初始化，或按画像流程更新；用 doctor 未读检查验证 profile 预检。 | 必填，最多 100 字符；拒绝电话、邮箱等联系方式。程序按同会话历史出站只在尚未披露时于模型草稿、等待话术或固定确认句后追加一次披露句；历史已有完整披露句/项目实现链接时不重复发送。默认句为“我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通。项目实现：https://github.com/bin448482/job-agent”；自定义值仍按用户配置原样使用。 |
| `salary_floor_k` | `profile init --salary-floor-k N`；也可在本机画像中维护。 | 正整数（千元单位）。只供程序进行薪资底线判断，不投影给模型，也不进入模型请求与普通日志。 |
| `facts[].kind`、`handling` | 通过 `profile import`、人工核对和 `profile apply` 管理，不建议直接绕过确认流程改写。 | 只有 `handling="answerable"` 的事实会投影；`kind="fact"` 是直接事实，`kind="transfer"` 是可迁移能力。迁移事实只能表达同类能力可复用，不能声称做过目标问题中的具体产品、项目或数字。未确认事实不会生效。 |
| `keeps_contact` | 初始化画像时用 `--keeps-contact` / `--no-keeps-contact`，或更新本机画像。 | 表示招聘方拒绝后是否保留回复偏好；不是对所有会话的通用发送授权。 |
| `facts[].section`、`facts[].order` 与简历模板 | 确认事实时指定板块与非负顺序；运行 `python -m cli profile render --profile <画像路径> --template default|timeline|modern`。 | 板块影响简历展示顺序；模板只改变布局。HTML/ResumeData 是派生文件，profile 仍是长期事实源。 |

画像字段和导入、确认的完整说明见[画像初始化与增量补充设计说明](job-agent_画像初始化与增量补充_设计说明.md)。`resume-interview` skill 负责把访谈或复杂材料整理为 ResumeData；`profile import` 对约定文本做确定性解析并产生待确认候选；`profile apply` 才把用户确认的事实写入画像；`profile render` 选择模板生成简历成品。直接编辑派生 JSON/HTML 不会改变模型可回答范围。

### 第二档：运行模式与动作授权

`.env` 的 `VISUAL_REVIEW_MODE` 选择视觉审核策略：`fallback` 在结构证据不明确时才调用视觉模型，`always` 保持全量视觉审核。它不是回复语气或话术设置。未读工作流的五类 `--no-authorize-*` 开关关闭对应设备副作用；这些选项也不改模型提示词或草稿风格。

### 第三档：维护者修改提示词

维护者提示词位于 `llm/prompts/`，共八个 `system.md`：`hr_decision`、`holding_message`、`visual_review`、`ui_recovery`、`profile_extract`、`market_extract`、`profile_tag_map`、`market_html`。文件首行带 `version` 标记；共享预检会检查提示词版本与哈希，完整性不符会阻断未读工作流。

普通用户通常不需要改这些文件。维护者若修改提示词正文，必须同步递增相应版本标记、更新 `llm/AGENTS.md` 索引，并运行相关离线校验；HR 决策改动还应复跑正式三轮评估。不得削弱禁止编造、证据引用、事实 grounding、联系方式和授权边界。改动后可用 `git diff -- llm/prompts/<提示词目录>/system.md` 审阅，并通过 `git checkout -- llm/prompts/<提示词目录>/system.md` 恢复尚未提交的提示词文件。

## 回复话术从哪里来

| 场景 | 话术来源与边界 |
|---|---|
| 新职位初次招呼 | profile 的 `new_job_greeting`；未设置时用通用默认句（明确说明独立开发、非 BOSS 直聘官方功能并附个人主页 `www.miidea.top`，不含 GitHub 项目链接）。固定文本，不调用模型。 |
| 未读 HR 普通回复 | 模型按 `hr_decision` 提示词、当前对话证据和已投影的可答事实生成草稿；程序按同会话历史出站状态在末尾追加一次 `identity.disclosure`（历史已有披露句/项目链接则不重复，草稿重复写出的披露句会去重）。事实不足时转待办，不编造个人事实草稿。 |
| 等待话术 | 由独立 `holding_message` 提示词（`holding_message_v3`）生成，有单独合同：完整可直接发送的过渡句、不回答业务问题、不做承诺，并须原样包含披露（不得暗示 BOSS 直聘官方或内置功能）。它不是普通回复提示词中的可配置短语。发送前按同会话历史出站去重：已有完整披露句/项目链接时移除重复披露句；去除披露后的正文或发送前文本若为悬空标点/截断引导语/空占位则回退固定安全等待句，`human_review` 空回复不发送。 |
| 薪资推迟或承接 | 程序按薪资决策确定性替换/兜底固定句。不要在自定义话术里手写薪资数字来绕过薪资判断。 |
| 附件或联系方式确认 | 当 `intent=needs_human`、模式为 `none`/`human_review`、人工原因仅为附件/联系方式、至少一个顶部动作获授权且非 `skip_top_actions` 时，程序可生成固定确认句，不要求动作已执行；混合原因不适用；按同会话历史出站只在未披露时追加一次 disclosure，已披露则不重复。 |

## 改动后的复验顺序

按成本从低到高执行与改动相符的检查：

1. 运行对应离线校验：`python evals/promptfoo/validate_offline.py`、`python evals/market/validate_offline.py`、`python evals/skills/validate_offline.py`。
2. 运行 `python -m unittest discover -s tests -q`。
3. 配置变更或未读启动前，运行 `python -m cli doctor check --workflow unread-messages --json`，检查合成探针结果。
4. 维护者修改 HR 决策提示词或需要正式度量时，再按 `evals/promptfoo/README.md` 安装固定版本 Promptfoo 并运行三轮评估。它会读取本机 `.env` 并调用模型，结果只写入忽略的 `data/evals/`。
5. 需要时在允许测试的真实手机上做小范围现场观察；它只作发布冒烟或问题发现，不是验收通过前置条件，发现的问题应转成确定性夹具与修复任务。

修改提示词前先保留清晰的 Git diff；若要撤销尚未提交的单个提示词文件，可运行 `git checkout -- llm/prompts/<目录>/system.md`。确认路径只指向本次修改的提示词文件后再执行。

## 常见误区

- 黄金集、离线校验、录像回放和 CI 是确定性验收门禁的组成部分，但不冒称为“真机通过”；真实 BOSS 手机运行只作现场观察，未覆盖项按测试验收体系如实列出。
- 真实聊天、画像、业务库和凭据不能进入长期黄金集、代码仓库或上传的评估报告。
- 个性化话术优先修改画像已有字段；普通用户不应为了改一句个人招呼而编辑系统提示词。
- 未确认的经历和答案不会被当作个人事实用于回复；先核对候选，再 `profile apply`。
- 正式模型评估读取 `.env` 并产生模型调用；`validate_offline.py` 才是不读真实 `.env`、不调模型的离线验证入口。
