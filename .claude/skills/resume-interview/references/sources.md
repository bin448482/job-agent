# 简历功能公开方案调研归档

供 job-agent 简历访谈 skill 的后续设计者查阅，记录公开方案的组织方式、工作流规则及本项目的取舍依据。

## 一、调研范围声明

- 检索时间：2026-12-10。
- 检索方式：GitHub raw 文件直读，仅阅读公开 Markdown 与许可证文件，未运行参考仓库代码。
- 本轮只覆盖 `yanliudesign/offer-toolkit-skill` 与 `Paramchoudhary/ResumeSkills` 两个公开仓库，未做全量扫描，也未逐一检查所有模板和子 skill。
- 下文结合任务提供的已知材料与本轮直读结果整理；“未核实”表示本轮证据不足，不代表仓库没有相应能力。
- 所引 raw 地址使用 `main` 分支，未固定提交号；本文件记录本次观察，不保证后续分支内容不变。

## 二、仓库对比表

| 仓库 | 许可证 | skill 组织方式 | 简历相关入口数及口径 | 模板数量 | 是否含访谈流程 | 是否含批量导入 | 是否自动发送 |
|---|---|---|---|---|---|---|---|
| `yanliudesign/offer-toolkit-skill`（版本标记 v1.2.0） | MIT | 顶层意图路由，捆绑 6 个子 skill | 简历子 skill 有 3 条正式入口：已有简历美化、LinkedIn 导入、对话式创建；换模板为已有数据重渲染，不另计入口 | 12 套 HTML | 有，从零采集简历事实的访谈 | 支持已有简历或整份资料导入；未核实多文件批处理。顶层允许批量采集节奏，不能等同于批处理导入 | 明确不代投递、不代发消息 |
| `Paramchoudhary/ResumeSkills` | MIT | 一项任务一个 skill，以优化和定制为主 | README 列出 20 个简历及求职相关 skill；本轮重点读取 4 个：ATS 优化、成果句改写、JD 分析、简历定制。20 是相关任务总数，不是从零创建入口数 | 未核实；已读材料未给固定 HTML 模板总数 | 有面试准备入口；未核实从零采集简历事实的访谈，二者不可混同 | 未核实；已读材料以输入简历与 JD 为主 | 已读入口未定义自动发送步骤；未审计整个仓库，不作全仓结论 |

来源：A 的 [README][a-readme]、[简历入口][a-skill]；B 的 [README][b-readme]；许可证见第六节。

## 三、逐仓库要点

### A：yanliudesign/offer-toolkit-skill

**相关目录与职责**

| 路径 | 职责 |
|---|---|
| `SKILL.md` | 在 job-hunt、job-description、resume、bq、offer-compare、salary-negotiation 六个方向间路由 |
| `resume-skill/SKILL.md` | 简历入口路由、渲染步骤与硬规则 |
| `resume-skill/schema/resume-data.md` | 各入口共用的结构化字段 |
| `resume-skill/prompts/interview.md` | 对话式事实采集与确认 |
| `resume-skill/prompts/beautify.md` | 已有简历解析、诊断及改写 |
| `resume-skill/prompts/linkedin-import.md` | LinkedIn 资料导入及受阻后的替代路径 |
| `resume-skill/prompts/editable-version.md` | 浏览器可编辑成品的生成说明 |
| `resume-skill/guides/writing-tips.md` | 成果句、量化、关键词及常见问题的写作参考 |
| `resume-skill/templates/*.html` | 12 套打印布局：classic-ats、ledger、modern-sidebar、pillar、elegant-serif、atelier、timeline、swiss、executive、editorial-banner、photo-corporate、photo-minimal |

**工作流入口**

| 入口 | 流程摘要 |
|---|---|
| 美化已有简历 | 读取 → 解析到 schema，缺项标 `[缺失]` → 给出诊断 → 用户同意后仅改善表达、不改变事实 → 渲染 |
| LinkedIn 导入 | 尝试读取公开资料 → 受登录墙阻挡或内容不全时，改用用户导出的 PDF 或复制粘贴内容 → 结构化 → 补问并确认 → 渲染 |
| 对话式创建 | 目标与联系方式 → 逐段经历（基本信息、行动、成果数字）→ 项目 → 教育 → 技能 → 可选板块 → 完整回显并列出数字供确认 → 渲染 |
| 换模板 | 复用已确认的结构化数据重渲染，无需重新采集；属于后续操作 |

来源：[美化流程][a-beautify]、[导入流程][a-import]、[访谈流程][a-interview]、[入口与渲染][a-skill]。

**硬规则与细节**

- 简历子 skill 要求不编造经历和数字；数字须求证，不确定处标 `[待确认]`；先结构化、确认后再渲染。
- 访谈采集采用一次一问、根据回答追问。顶层共性规则允许各子 skill 采用单问或批量采集节奏，因此不能将一次一问推广为整套工具包的统一限制。
- 访谈收尾是完整回显结构化资料，并一次列出全部数字供用户逐个确认；不能把它误写成必须逐条问答的收尾流程。
- 字段包括：`name/headline/location/email/phone/photo/links`、`summary`、`experience[company,role,location,start,end,bullets]`、`projects[name,role,link,date,bullets]`、`education[school,degree,location,start,end,detail]`、`skills[group,items]`，以及证书、奖项、语言、出版与志愿经历等可选板块。
- 经历等板块按时间倒序；时间以 `YYYY-MM` 为主并保持一致；应届或转行可突出项目和教育。
- 渲染时，少于 10 年经验优先一页；保持模板 CSS；删除整个空板块；替换模板示例数字；公开分享前提醒联系方式脱敏。
- 顶层明确将投递和消息发送留给用户；生成物留在本地的约定不等于模型调用完全离线。

来源：[顶层规则][a-readme]、[简历规则][a-skill]、[字段约定][a-schema]、[访谈收尾][a-interview]。

### B：Paramchoudhary/ResumeSkills

**相关目录与入口**

| 路径 | 入口职责与流程 |
|---|---|
| `skills/resume-ats-optimizer/SKILL.md` | 检查可解析性与格式 → 对照 JD 提取关键词 → 分析匹配 → 提出排版和关键词建议 |
| `skills/resume-bullet-writer/SKILL.md` | 识别薄弱成果句 → 梳理行动、结果和指标 → 改写为突出影响的条目 |
| `skills/job-description-analyzer/SKILL.md` | 解析必需与优先条件 → 分析匹配与差距 → 形成定制建议；位于简历定制之前 |
| `skills/resume-tailor/SKILL.md` | 根据 JD 分析调整摘要、技能和经历重点，产出针对单个岗位的版本 |
| `skills/cover-letter-generator/` | README 列出的求职信辅助入口，本轮未逐读其流程 |
| `skills/interview-prep-generator/` | README 列出的面试准备入口，基于已有经历准备故事与问题；不据此认定具有简历事实采集访谈 |

来源：[入口清单][b-readme]、[ATS][b-ats]、[成果句][b-bullet]、[JD 分析][b-jd]、[岗位定制][b-tailor]。

**硬规则与边界**

- 采用按任务拆分的组织方式，将分析、改写、定制等工作分开；主要面向已有资料的优化。
- 成果句强调用动作说明做了什么、产生何种影响，并尽量量化；其成果句 skill 还要求每条至少一个数字，在没有精确数字时建议近似值、范围或保守估计。这些是来源仓库的要求与建议，不直接作为 job-agent 的事实依据。
- 单岗位定制强调真实性：选择并突出真实经历，而非为匹配 JD 编造能力；先做 JD 分析，再调整简历重点。
- ATS 入口偏向可提取文字、常规标题与简洁布局，避免用图片承载关键信息；这些是来源的格式建议，不构成对所有招聘系统的实测保证。
- JD 与 ATS 入口提供匹配计算和建议阈值；本轮没有验证这些评分与实际招聘结果的关系。
- README 还列出量化补强等入口；未完整阅读全部 20 个 skill，不将个别入口的真实性约定视为全仓已经一致执行的证明。

来源：[成果句规则][b-bullet]、[定制原则][b-tailor]、[格式检查][b-ats]、[匹配分析][b-jd]、[其余入口][b-readme]。

## 四、可借鉴 / 不借鉴对照表

以下为后续设计建议，本次仅归档资料，不新增运行限制或改变现有工作流。

| 做法 | 来源仓库 | 我们的取舍与理由 |
|---|---|---|
| 先整理结构化事实，再生成内容 | A | **采纳**：映射到现有 profile，保持 profile 为唯一数据源；不额外维护独立的简历事实库 |
| 不杜撰经历，数字缺依据时求证 | A；B 的真实性定制原则 | **采纳**：避免导入或润色污染 profile；只有具备依据且满足现有 `handling=answerable` 条件的投影才用于回复 |
| 访谈采集一次一问 | A | **部分采纳**：适合深挖不清楚的经历，但不强制拆分用户已提供的完整资料；批量输入仍应汇入同一 profile |
| 完整回显资料并集中列出数字确认 | A | **采纳**：可统一检查事实；确认数字本身不等于将所有内容标为 `handling=answerable`，回复仍遵循现有投影规则 |
| 已有简历、资料文本及 PDF 先解析再补问 | A | **部分采纳**：借鉴批量采集和缺项诊断；解析结果是整理材料，不能作为绕过 profile 的第二数据源，也不承诺多文件批处理能力 |
| 把事实采集、诊断、改写和岗位定制分开 | A、B | **部分采纳**：借鉴任务边界与按需读取；不照搬整套多 skill 结构，阶段产物仍以 profile 为依据 |
| 用动作、工作内容和结果组织成果句 | A、B | **部分采纳**：采用表达结构；不照搬 B 的每条必含数字要求，也不把无依据的估数写入 profile；无可信数字时保留真实定性描述 |
| 按 JD 调整重点与关键词 | B | **部分采纳**：只选择、重排 profile 中有依据的事实；定制成品不能反向成为回复事实源，回复仍只取 `handling=answerable` 投影 |
| 直接另建完整 resume-data 主数据文件 | A | **不采纳**：与 profile 唯一数据源冲突；可借鉴字段名和板块划分，不建立并行的事实维护路径 |
| 将完全禁止代投递、代发消息作为项目规则 | A | **不采纳**：job-agent 已有独立的授权发送链路；简历资料整理不授予发送权，也不替换已有链路 |
| 在可编辑 HTML 或定制版本中维护事实 | A 的可编辑成品、B 的多版本方向 | **不采纳**：成品只作派生展示；直接编辑成品不能改变 profile 或扩大 `handling=answerable` 回复范围 |
| 直接引入 12 套模板及其 HTML 正文 | A | **不采纳**：当前交付是访谈设计依据；不扩展成模板工程，也避免在版本库模板或示例中混入真实画像 |
| 真实资料留本机，并区分公开资料与个人产物 | A 的本地生成思路 | **采纳**：结合现有忽略规则，真实画像与真实问答仅留本机忽略目录；公开参考归档不放个人资料 |
| 直接采用匹配分数与投递阈值 | B | **不采纳**：尚无本项目验证依据，不将外部评分当作 profile 事实、回复资格或发送授权的判据 |

取舍统计：采纳 4 条、部分采纳 5 条、不采纳 5 条。

## 五、证据入口与未核实项

| 证据范围 | GitHub raw 直读入口 |
|---|---|
| A 的版本、六子 skill 与共性边界 | [README][a-readme] |
| A 的三入口、模板清单和渲染规则 | [resume-skill/SKILL.md][a-skill] |
| A 的事实字段及日期规则 | [schema/resume-data.md][a-schema] |
| A 的采集顺序与数字确认 | [prompts/interview.md][a-interview] |
| A 的已有资料诊断与改写 | [prompts/beautify.md][a-beautify] |
| A 的 LinkedIn 登录墙与替代输入 | [prompts/linkedin-import.md][a-import] |
| B 的 20 项入口与组织方式 | [README][b-readme] |
| B 的重点工作流与规则 | [ATS][b-ats]、[成果句][b-bullet]、[JD 分析][b-jd]、[岗位定制][b-tailor] |
| 两仓库的许可证 | [A 的 LICENSE][a-license]、[B 的 LICENSE][b-license] |

- 未核实 B 的模板总数、从零事实采集访谈和批量导入能力；未审计 B 全部 skill 的发送行为。
- 未逐个读取 A 的模板 HTML，12 套数量依据简历入口清单；未验证任一仓库的渲染、ATS 效果或运行能力。
- 未将 README 的效果宣传、关键词匹配评分或经验阈值作为已验证效果引用。
- 本轮没有操作手机、正式业务库、真实画像、真实 LLM 或真实消息发送；资料调研不构成 job-agent 任何实机验收结论。

## 六、许可证与合规说明

- 两个仓库均采用 MIT 许可证，依据各自公开的 LICENSE 文件。
- A 的版权声明为 `Copyright (c) 2026 yanliudesign`；B 为 `Copyright (c) 2026 Resume Skills`。
- 本项目仅借鉴工作流思路与字段命名，不复制参考仓库的正文或模板 HTML；本文件使用自己的话概括，不导入示例个人资料。
- 如果将来复制实质内容，必须保留相应版权声明及 MIT 许可声明，并按复制内容的来源记录归属。本文件不替代原许可证。
- 本文件不含任何真实个人信息，不含真实姓名、任职公司、联系方式或聊天内容。仓库标识与许可证权利人名称仅用于公开来源归属。
- 真实画像与真实问答继续只存本机忽略目录，不写入公开 skill、模板或本归档；回复只使用 profile 中 `handling=answerable` 的投影，发送继续由项目已有的独立授权链路处理。

[a-readme]: https://raw.githubusercontent.com/yanliudesign/offer-toolkit-skill/main/README.md
[a-skill]: https://raw.githubusercontent.com/yanliudesign/offer-toolkit-skill/main/resume-skill/SKILL.md
[a-schema]: https://raw.githubusercontent.com/yanliudesign/offer-toolkit-skill/main/resume-skill/schema/resume-data.md
[a-interview]: https://raw.githubusercontent.com/yanliudesign/offer-toolkit-skill/main/resume-skill/prompts/interview.md
[a-beautify]: https://raw.githubusercontent.com/yanliudesign/offer-toolkit-skill/main/resume-skill/prompts/beautify.md
[a-import]: https://raw.githubusercontent.com/yanliudesign/offer-toolkit-skill/main/resume-skill/prompts/linkedin-import.md
[a-license]: https://raw.githubusercontent.com/yanliudesign/offer-toolkit-skill/main/LICENSE
[b-readme]: https://raw.githubusercontent.com/Paramchoudhary/ResumeSkills/main/README.md
[b-ats]: https://raw.githubusercontent.com/Paramchoudhary/ResumeSkills/main/skills/resume-ats-optimizer/SKILL.md
[b-bullet]: https://raw.githubusercontent.com/Paramchoudhary/ResumeSkills/main/skills/resume-bullet-writer/SKILL.md
[b-jd]: https://raw.githubusercontent.com/Paramchoudhary/ResumeSkills/main/skills/job-description-analyzer/SKILL.md
[b-tailor]: https://raw.githubusercontent.com/Paramchoudhary/ResumeSkills/main/skills/resume-tailor/SKILL.md
[b-license]: https://raw.githubusercontent.com/Paramchoudhary/ResumeSkills/main/LICENSE
