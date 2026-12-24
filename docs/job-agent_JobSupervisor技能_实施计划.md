# Job Supervisor 岗位需求与差距分析

## 用途与边界

Job Supervisor 是本地只读分析 skill：它读取已经采集的岗位样本和本机已确认画像，统计岗位需求、映射证据并生成补强与简历调整方向。它不打开招聘 App、不操作设备、不发送消息或简历，也不修改画像；需要沟通或投递时使用独立的 BOSS 工作流。

分析结果只代表输入样本，不代表全市场规律，也不推断录用概率。画像文件可读但没有可映射事实时，只做岗位需求分析，不生成个人差距结论。
操作边界与报告使用说明见 [Job Supervisor skill](../skills/job-supervisor/SKILL.md)。

## 分析流程

```mermaid
flowchart TD
    A["已采集岗位库"] --> B["按条件筛选岗位样本"]
    B --> C["检查语料是否足够"]
    C -->|"不足"| X["返回不足原因"]
    C -->|"可分析"| D["逐条受限抽取 JD 字段"]
    D --> E["失败记录保留在样本分母并披露错误码"]
    E -->|"达到失败门槛"| Y["返回抽取失败状态"]
    E -->|"可继续分析"| F["汇总需求、组合、趋势与缺口"]
    P["本机画像中的已确认事实"] --> Q["画像标签映射"]
    Q -->|"版本与内容键命中"| R["复用映射缓存"]
    Q -->|"未命中或显式刷新"| S["受限映射并更新缓存"]
    R --> F
    S --> F
    F --> G["程序计算频次、矩阵、优先级与数字"]
    G --> H["生成 Markdown 报告"]
    G --> I{"批量分析的 HTML 样式"}
    I -->|"默认"| J["程序模板生成 HTML"]
    I -->|"model"| K["模型生成并由程序校验"]
    K -->|"失败或无效"| J
    I -->|"agent"| L["输出摘要与目标路径"]
    L --> M["外部 agent 写页面"]
    M --> N["html-verify 校验"]
    H --> O["结果保存在本机忽略目录"]
    J --> O
    K --> O
    N --> O
```

JD 抽取和画像标签映射使用独立缓存；`--refresh-extractions` 与 `--refresh-profile-map` 分别刷新对应缓存。模型只处理受限抽取、映射或显式选择的页面生成，统计、缺口矩阵、优先级与报告数字由程序计算。抽取失败不计入标签出现次数，但仍留在样本分母并披露失败数与错误码。单 JD 分析只输出 Markdown；离线分析不代表真实求职流程验收。

## 快速开始

正式入口是：

```powershell
python -m cli market analyze --title-contains 后端 --since 2026-09-01 --profile llm/profile/profile.local.json
```

可按需要增加 `--db`、`--platform boss|liepin`、`--until`、`--location-contains`、`--max-jobs` 和 `--out`。默认数据库路径来自 `.env`，默认报告目录为被忽略的 `data/reports/`。岗位抽取需要有效的 `.env` LLM 配置；`--probe-llm` 只在用户明确要求连通性检查时使用。

### HTML 报告

批量分析默认同时写 Markdown 和程序模板 HTML（`--html-style default`）。stdout 的 `report_html` 是可直接打开的最终页面路径；默认模板不调用模型、不依赖脚本、图片、外链或外部字体。

仅在明确需要时选择：

- `--html-style agent`：CLI 写出统计摘要和目标路径，由外部 agent 生成 HTML，随后运行 `python -m cli market html-verify --brief <brief.json> --html <page.html>`；只有 `status=ok` 才采用。
- `--html-style model`：由 CLI 调模型生成页面；失败或校验不通过时应改用默认程序模板，并披露回退。

单 JD 模式只输出 Markdown，不代表市场统计。

## 输入、输出与缓存

- 读取已采集岗位数据库；筛选条件只限制本次分析，不创建数据库。
- 画像默认是 `llm/profile/profile.local.json`；同一个项目目录只支持一个人使用，多人共用一台开发机时必须各自独立的项目目录/checkout（或独立副本）和独立的 `.env`、业务数据库、`llm/profile/` 画像、trace 日志与 `data/` 输出。`--profile` 仅作为同一使用者多份画像的选项（同一使用者管理多份画像时用它指定并在后续命令中保持同一路径），不是多人共用目录的隔离方案；`--db` 同属同一使用者的局部选项，部分工作流不支持按用户切换数据，默认报告与缓存仍写项目级 `data/reports/` 等共享路径。
- JD 抽取和画像标签映射分别缓存。`--refresh-extractions` 只刷新 JD 抽取；`--refresh-profile-map` 只刷新画像映射。
- 相同画像内容与词表版本会复用画像映射缓存；画像更新后应刷新映射。
- Markdown、HTML、摘要和缓存都写在被 `.gitignore` 忽略的 `data/` 路径，不提交真实岗位、公司或画像内容。

报告样本说明必须披露采集数、语料使用数、抽取成功数、`failed_jobs`、错误码、空文本和去重数。抽取失败条目不计入标签出现次数，但仍保留在语料分母中；不能把失败解释成“岗位没有要求”。时间趋势只在达到代码设定的样本门槛时显示，薪资没有足够可解析样本时不估算。

## 如何使用报告

先查看样本说明，再看需求分布、常见组合、趋势和优先补强列表。画像映射使用 `fact_id`；标签或建议不能写成未经确认的个人经历。需要补充事实时，转到 `resume-interview`，由用户确认后再更新画像。

## 当前分析合同

- LLM 只负责受限字段抽取或按明确模式生成页面；频次、阈值、矩阵、优先级和报告数字由程序计算或校验。
- 画像缺失、配置无效或数据库不可用时，分析应报告错误，不编造结果。
- 只读取已确认画像；不把岗位要求反推为个人能力。
- 报告对话只给概括解读，不粘贴 JD、公司、画像或完整报告原文；完整产物留在本机忽略目录。

## 验证与限制

可用以下命令检查 CLI 合同和仓库自动化测试：

```powershell
python -m cli market analyze --help
python -m cli market html-verify --help
python -m unittest discover -s tests -q
```

自动化测试、合成黄金集和离线报告属于确定性验收门禁的组成部分，不冒称为“真机通过”；真实 BOSS 业务运行只作现场观察，不作为验收通过前置条件。词表和统计阈值仍可能随代码版本调整；以当前 CLI、`market/` 实现和本文件的使用合同为准。
