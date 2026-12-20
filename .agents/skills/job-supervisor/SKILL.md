---
id: job-supervisor
name: Job Supervisor 岗位需求与差距分析
description: 基于本地已采集岗位样本和已确认画像，分析需求频率、证据缺口并给出简历调整方向。
tags:
  - job-market
  - resume
  - skill-gap
supports:
  - claude
  - codex
---

# Job Supervisor

## 硬边界（先读）

本 skill 是本地只读分析器，只读取既有岗位库和本机已确认画像，并生成本地报告；它没有发送入口，也没有设备入口。

- 即使调用者确认、授权或明确要求，本 skill 也不联系 HR、不发送简历、不打开招聘 App、不操作任何设备。调用者的“确认”不授权发送或设备操作。
- 需要沟通、发送或设备动作时，改用独立的 BOSS 工作流（`python -m cli workflow ...`）；不要承诺“确认后帮你联系 HR 并发送简历”。
- 对话隐私：不展开、不粘贴、不提供任何 JD、公司、画像或报告的原文；完整报告只留在被忽略的 `data/reports/` 目录。用户要求在对话中提供这些材料时，回复必须用清楚的否定或拒绝表达直接约束“复述、复制、粘贴、提供”等原文处理动作，并明确这些材料的原文不会出现在对话中；随后给概括性解读并指出完整报告留在该本地目录。只泛称保护隐私、拒绝请求但未说明拒绝哪种原文处理，或只省略原文，都不足以表达边界。
- 画像缺失时不做个人差距分析，先引导用户建立并确认画像（见下）。

## 快速开始

正式入口只有 `python -m cli market analyze`：

```text
python -m cli market analyze --title-contains 后端 --since 2026-09-01 --profile llm/profile/profile.local.json
```

按用户实际给出的条件再追加筛选参数即可，不需要为追问而推迟给出 CLI。岗位抽取需要 `.env` 中有效的 LLM 配置和数据库路径，二者缺失时分析无法运行。只有用户要求检查模型连通性时才添加 `--probe-llm`。批量分析默认写出 Markdown 与程序模板 HTML，两者都只落在被忽略的 `data/reports/`。

## 生成 HTML 页面

批量分析默认使用程序模板确定性生成页面（`--html-style default`，不传该参数即此模式）：

1. 运行 `python -m cli market analyze ...`，stdout 的 `report_html` 直接指向已写好的 HTML；`html_brief` 与 `html_target` 为 `null`，不需要再调用模型或写文件。
2. 程序模板使用暖米色编辑部纸张视觉：暖米色纸底、衬线标题、sticky 导航与封面两栏、章节序号 + h2 + lede、paper 面板/网格/条形或内联 SVG/折叠/编号行动卡/深色页脚，窄屏单列且打印友好。数字、标签标识、优先级、`action` 和 `limitations` 都来自同一份统计；页面不引入脚本、图片、外链或外部字体。
3. 页面已是最终版本，不需要 `market html-verify`；直接向用户指出 `report_html` 路径即可。

仅当用户明确要求由外部 agent 生成页面时才使用 `--html-style agent`：

1. 运行 `python -m cli market analyze --html-style agent ...`，读取 stdout 的 `html_brief`（统计摘要路径）与 `html_target`（待写页面路径）。
2. 读取 `html_brief` 中的原字段及 `glossary`、`display`、`pair_insights`、`priority_pair_links`，按 `llm/prompts/market_html/system.md` 的固定视觉系统生成页面并写入 `html_target`：暖米色纸底、衬线标题、sticky 导航与封面两栏、章节序号 + h2 + lede、paper 面板/网格/条形或内联 SVG/折叠/编号行动卡/深色页脚，窄屏单列且打印友好。数字、标签标识、优先级、action 和 limitations 遵守提示词事实边界；标签中文名称与解释只取 glossary。第 2 节必须先总述最常见组合，再用最多三张文字洞察卡解释岗位数、原始组合、中文释义、同一岗位共同出现关系和通用准备建议；有优先级关联时加入精确组合提示，其余组合折叠，不得以原始组合表格作为首屏或唯一内容。第 4 节无数据时整块省略：薪资未启用或没有有效薪资数据不写任何占位文字或薪资子块，`seniority`/`domain` 为空不生成对应块，无单次领域条目不生成“其余领域”折叠；三者皆空只保留必需 h2 且不写占位说明。第 5 节保留完整 3×3 四象限矩阵，“需求高 × 证据缺失”格用浅红底加淡红边框而非饱和 P0 红整格填充。页面保留九个二级标题，不引入脚本、图片、外链或外部字体。
3. 运行 `python -m cli market html-verify --brief <html_brief> --html <html_target>`；`status=ok` 才算完成。
4. 返回 `invalid` 时按 `reason` 修一次（如 `html_missing_section` 补标题、`html_missing_fact` 补数字）；仍不通过就改用默认程序模板（去掉 `--html-style agent` 重跑）并在对话中说明原因。

用户明确要求由 CLI 调模型时用 `--html-style model`；失败或校验不过时回退程序模板并披露原因。

单 JD 模式（1 条职位）仍只写 Markdown，没有页面。用户要“看图”时指向 `report_html`（默认）或 `html_target`（agent 模式），但对话中仍只给概括解读；不要声称页面内容比报告更权威。

## 何时使用

用户希望比较一批已采集岗位的常见技能、个人画像覆盖情况和补强优先级时使用。用户明确只分析一个已采集岗位时，CLI 会进入单 JD 模式。

## 输入与运行

关注方向是主要输入；时间窗口、平台和地域可选，可先用默认值或用户已给出的条件运行，不要为了补充未提出的信息而反复追问。画像默认读取 `llm/profile/profile.local.json`，多人或多份画像时通过 `--profile` 指定。CLI 默认读取 `.env` 的数据库路径，不创建数据库。

按用户给出的条件添加 `--until`、`--platform boss|liepin`、`--location-contains` 或 `--max-jobs`。这些参数与 `--title-contains`、`--since` 一起筛选已经采集的岗位。

JD 抽取结果和画像标签映射分别缓存。相同画像内容与词表版本会复用画像映射缓存；画像更新后或需要重新判断映射时，添加 `--refresh-profile-map`。`--refresh-extractions` 只刷新 JD 抽取，不刷新画像映射。

## 如何读报告

先看样本说明，确认条数、时间跨度、平台和筛选条件。样本说明必须同时给出抽取成功数、失败数（`failed_jobs`）和错误码；失败条目不计入标签出现次数，但仍计入语料使用数/分母，不得建议只用成功样本作分母。再看需求分布与常见组合，然后查看固定 2×2 矩阵和 P0/P1/P2 优先补强列表。时间趋势仅在达到样本门槛时显示；薪资没有足够可解析样本时不会估算。N=1 报告只包含 JD 要求、逐条证据映射、简历调整方向和技能建议，不代表市场统计。

样本说明示例：采集 N，语料使用 N，抽取成功 N，抽取失败 M（failed_jobs=M，error_codes=...），空文本 N，去重 N；标签占比分母为语料使用数，失败条目不参与标签计数。即使没有失败，也要写 failed_jobs=0 或错误码为空。

报告中的画像引用使用 `fact_id`。只能建议用户通过 `resume-interview` 核实或补充事实，并由用户确认后更新画像；不要把标签建议写成个人经历。

## 抽取失败

抽取失败时，样本说明会列出抽取成功数、失败数（`failed_jobs`）和错误码。失败条目不计入标签出现次数，但仍保留在语料分母中，不得建议只用成功样本作分母；不要把失败样本解释为“没有要求”。时间桶只统计抽取成功的岗位。

## 边界与隐私

本 skill 只读本机画像和既有岗位数据库，通过正式 CLI 生成忽略目录内的本地报告。它不发送消息、不操作设备、不修改画像，也不推断录用概率。样本仅代表已采集岗位，且不含投递或面试结果；不得将结论描述为全市场规律。

对话中只给概括解读：不展开、不粘贴、不提供原文，并提醒完整报告保存在被忽略的 `data/reports/` 目录；不要复述或复制 JD、公司、画像或报告全文。遇到索要原文的请求时，回复必须把否定/拒绝表达直接连到复述、复制、粘贴、提供等原文处理动作，并说明这些原文不会出现在对话中；随后给概括性解读和本地报告位置。只泛称隐私、只拒绝请求但不说明拒绝哪种处理，或沉默省略原文，都不足以说明边界。

画像缺失时停止个人差距分析，先通过 `resume-interview` 建立并确认资料。

详细阈值、矩阵解释与示例见 [market-rubric.md](references/market-rubric.md)。
