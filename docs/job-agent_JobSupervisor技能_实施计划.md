# Job Supervisor 技能实施计划

## 文档状态

- 状态：T1–T4 已离线实施，市场分析抽取缓存提前持久化、画像映射内容寻址缓存与独立刷新入口、画像映射一次有界重试及报告来源标注已完成；T5 评测骨架已离线实施，含市场管线 20 条 JD/6 份画像黄金集、评分与真实 LLM runner、11 条 skill 指令案例。`docs/Skill真实LLM评测记录_2026-12-12.md` 记录的是 `resume-interview` 与 `job-agent-quick-reference` 的 2026-12-13 三轮真实 LLM 诊断，均未达到总门槛；本文件不把 `job-supervisor` 的离线案例校验当作真实 LLM 通过结论。词表 v0 待用户确认、未实机验收。
- 本版已按“样本池市场分析”重写，默认入口不再是单 JD 对比。
- 审核重点：**程序（确定性）与 LLM（语义）的处理边界**。
- 本文不读取真实画像、真实业务库或真实聊天；不调用真实模型；不操作设备。
- 本文中的岗位、候选人、技能和数字示例均为虚构。
- 已实现只读语料选择、受限抽取与确定性聚合、Markdown 报告、正式 `market analyze` CLI 和 `job-supervisor` skill；市场报告同时输出同源 HTML，默认 `--html-style default` 用程序模板确定性生成；显式 `--html-style agent` 才由当前 agent 按统计摘要生成并经 `market html-verify` 校验，显式 `--html-style model` 才由 CLI 的流式文本客户端调模型，失败或校验不通过时回退程序模板并披露原因码。单 JD 模式仍只输出 Markdown；画像映射缓存按 profile revision、taxonomy 版本和画像事实内容寻址，支持 `--refresh-profile-map`，并在报告与 stdout 标注映射来源和版本；离线合成验证不代表真实样本池或模型实机验收。
- JD 抽取缓存与画像映射缓存分别位于 `data/market/cache/extractions.jsonl`、`data/market/cache/profile_tags.jsonl`，并由 `--refresh-extractions`、`--refresh-profile-map` 独立控制；JD 键由 `job_id`、JD 内容 SHA-256 与 taxonomy 版本组成，画像映射键由 profile revision、taxonomy 版本与事实内容组成。画像映射成功后立即原子写入，失败不覆盖旧缓存；对无效结果和可恢复 LLM 请求错误最多重试一次。薪资统计仍未启用，趋势仍受自然月与样本门槛限制。
- 市场评测入口为 `evals/market/run_eval.py`，摘要写入忽略的 `data/evals/market/<UTC>/`；离线验证 `python evals/market/validate_offline.py` 使用 fake transport，不读 `.env`、网络或真实数据。硬门槛为 schema、引用、fact_id 与 forbidden 标签，软门槛为抽取/画像 precision-recall、类型/强度、unmapped 和 P0/P1 F1，默认三轮至少两轮通过。真实 LLM runner 未在本任务执行。
- Job Supervisor skill 指令案例位于 `evals/skills/job-supervisor/cases.json`，共 11 例；验证命令 `python evals/skills/validate_offline.py --skill job-supervisor`。案例仅包含合成输入及可稳定判断的行为约束。

## 一、产品定位

用户的主要问题不是“我和这一个 JD 差多少”，而是：

1. 我关注的这批岗位，哪些技能/要求出现得最多？
2. 我现在的画像覆盖了哪些，缺哪些？
3. 我应该优先补什么，简历里应该突出什么？

因此默认模式是 **样本池市场分析**，单 JD 分析降级为 `N=1` 的特例。

必须明确的三个边界：

- 分析对象是**用户已采集的样本池**，不是全市场。报告必须写清来源、条数、时间跨度、平台和筛选条件。
- 趋势只在样本足够时给；不足时写“样本不足”，不硬编上升/下降。
- “更容易获得面试机会”没有投递→面试结果数据就无法证明。v1 只给“需求频率 × 画像缺口”的优先级，不声称因果。

## 二、用户交互与产出

### 2.1 用户怎么用

v1 通过 **agent 对话 + 正式 CLI** 使用：

```text
分析一下我最近 3 个月采集的后端岗位，看看哪些技能要求最多，我该补什么。
```

agent 按 skill 指令调用：

```text
python -m cli market analyze --title-contains 后端 --since <ISO> --profile <PATH>
```

用户需要提供或确认：

| 输入 | 是否必填 | 说明 |
|---|---|---|
| 关注方向 | 是 | 例如后端、数据、产品；映射为标题关键词或用户给定的筛选条件 |
| 画像 | 是 | 默认 `llm/profile/profile.local.json`；多人多份时显式指定 |
| 时间窗口 | 否 | 默认近 90 天；可改为全部或自定义区间 |
| 平台 / 地域 | 否 | 默认全部平台；可按需限定 |
| 单 JD 深挖 | 否 | 明确说“只看这个岗位”时进入 `N=1` 模式 |

### 2.2 产出是什么

| 层级 | 产出 | 位置 | 是否持久 |
|---|---|---|---|
| 1 | 聊天摘要 | 当前对话 | 否 |
| 2 | 样本池市场报告 | `data/reports/<date>-market-<direction>-supervisor.md` 与同名 `.html` | 是，本机忽略目录 |
| 3 | 统计与抽取中间文件 | `data/market/<run_id>/` | 是，仅审计用，不展示 |
| 4 | 简历更新（可选） | `data/resume/*.html`、`*.json` | 仅在用户确认后由 resume-interview 生成 |

报告固定包含：

0. 样本说明：条数、去重、空文本、时间跨度、平台、筛选条件、局限。
1. 需求分布：高频技能/要求 Top N，must 与 nice 拆分，出现次数与占比。
2. 组合要求：经常一起出现的技能组合。
3. 时间变化：样本足够才给；否则写“样本不足”。
4. 薪资 / 级别 / 领域：可解析且样本足够才给。
5. 你的位置：画像覆盖情况 + 2×2 矩阵。
6. 优先补强：高频缺口，按确定性规则分级。
7. 简历调整方向：高频且已有的事实怎么突出。
8. 局限与下一步。

聊天摘要只给：样本量、Top 5 需求、Top 3 缺口、下一步建议、报告路径。完整表格在报告文件里。

### 2.3 明确不产出

- 匹配分数、录用概率、薪资承诺。
- “市场一定需要 X”这类超出样本的结论。
- 对画像或简历的自动修改。
- 自动投递、发送消息或设备操作。
- 投递/面试转化率（没有结果数据）。

## 三、职责边界

`job-supervisor` 是 **resume-interview 的上游分析层**，不是第二个简历写入口。

| 能力 | resume-interview | job-supervisor |
|---|---|---|
| 画像事实确认与写回 | 唯一入口 | 只读，不写 |
| HTML / canonical JSON 渲染 | 负责 | 不直接改 |
| 按 JD 选材改写 | 负责执行 | 只产出调整方向 |
| 样本池需求统计 | 无 | 核心 |
| 个人覆盖与缺口分析 | 无 | 核心 |
| 发送 / 设备操作 | 不授予 | 明确禁止 |

原则：**同一类数据只有一个写入口**。任何要落到画像或简历的改动，必须回到 `resume-interview` 的确认流。

## 四、样本与统计口径

### 4.1 语料定义

- 来源：SQLite `jobs` 表，只读。
- 必要条件：`detail_text` 非空且长度达到最低阈值（建议 50 字符）。
- 去重：按 `dedupe_key`；跨平台重复内容可再做文本哈希去重，但只作为提示，不自动合并。
- 筛选：标题关键词、平台、时间窗口、地域。
- 默认时间窗口：近 90 天；可改为全部或自定义。
- 排序：按 `first_seen_at` 倒序取样本，`--max-jobs` 可限制规模。

### 4.2 30–100 条样本的现实

当前库约 30–100 条 JD，这决定：

- **可以做**：当前需求分布、must/nice 拆分、常见组合、个人缺口。
- **谨慎做**：按周/月的时间变化；样本很可能只够 1–2 个桶。
- **不做**：显著性检验、因果结论、全市场推断。

报告必须显示绝对条数，不只显示百分比；百分比分母是样本池，不是市场。

### 4.3 趋势规则

用户选择“快照 + 有条件趋势”，因此：

- 始终输出当前快照。
- 时间趋势满足以下条件才输出表格：
  - 至少 3 个时间桶；
  - 每个桶至少 20 条 JD；
  - 单个标签在每个桶至少出现 5 次。
- 不满足时，趋势一节写“样本不足”，列出缺少的条件，不给出方向判断。
- 只展示计数变化，不写“显著上升/下降”。

### 4.4 技能标签口径

使用**受控词表**：

- 词表是版本化资产，包含规范标签、别名和分类。
- LLM 只能输出词表内的标签；无法映射的内容进入 `unmapped`，单独列出，不参与趋势结论。
- 程序做大小写、空白和别名归一；不做语义合并。
- 词表版本写入抽取缓存键和报告，保证复现。

首版词表建议从样本池中引导生成，再由用户确认后冻结，避免一次手写几百个标签。

### 4.5 统计阈值

以下阈值是统计有效性约束，写入文档并在报告中显示：

| 项 | 阈值 | 不足时 |
|---|---|---|
| 最小样本池 | 20 条 | 停止，建议扩大时间或方向 |
| 单 JD 模式 | 1 条 | 走单 JD 模板，不做频率/趋势 |
| 趋势时间桶 | ≥3 桶，每桶 ≥20 条 | 趋势一节写“样本不足” |
| 趋势标签 | 每桶 ≥5 次 | 该标签不进入趋势表 |
| 薪资统计 | ≥10 条可解析区间 | 薪资一节写“样本不足” |

阈值集中定义在代码常量中，不在每次运行临时改；调整需同步本文和测试。

## 五、总体架构

### 5.1 分层

1. **确定性层**：语料选择、预检、标签归一、聚合、缺口矩阵、报告渲染、落盘。
2. **受限语义层**：逐 JD 要求抽取、画像事实映射标签。两者都输出严格结构化数据。
3. **对话层**：agent 读取报告和统计，给用户解释与下一步建议。
4. **人工确认层**：任何画像/简历写回走 resume-interview。

### 5.2 流程图：LLM 抽取，程序算数

```mermaid
flowchart TD
    U[用户: 关注方向 + 时间窗口 + 画像] --> C1[程序: 选语料与去重]
    C1 --> C2[程序: 语料预检]
    C2 -->|N 小于 20| STOP[停止: 样本不足]
    C2 -->|N 等于 1| SINGLE[单 JD 模板]
    C2 -->|N 大于等于 20| L1[LLM: 逐 JD 抽取要求]
    L1 --> C3[程序: 标签校验与归一]
    C3 --> C4[程序: 频率/组合/时间桶/薪资]
    L2[LLM: 画像事实映射标签] --> C5[程序: 映射校验]
    C5 --> C6[程序: 覆盖与缺口矩阵]
    C4 --> C6
    C6 --> C7[程序: 渲染报告]
    C7 --> C8[程序: 路径检查与落盘]
    C8 --> A[Agent: 聊天解读]
    A --> H{用户下一步}
    H -->|改简历| R[resume-interview 确认流]
    H -->|补事实| S[profile pending 或 supplement]
    H -->|只看报告| E[结束]
    SINGLE --> C7
```

### 5.3 时序图

```mermaid
sequenceDiagram
    autonumber
    actor U as 用户
    participant A as Agent
    participant CLI as CLI 市场分析
    participant DB as SQLite 业务库
    participant L as 受限 LLM 适配器
    participant FS as 本机文件

    U->>A: 分析后端岗位样本池
    A->>CLI: market analyze --title-contains 后端
    CLI->>DB: 只读查询与去重
    DB-->>CLI: JD 语料
    CLI->>CLI: 预检条数/时间跨度/空文本
    alt 样本不足
        CLI-->>A: insufficient_sample
        A-->>U: 建议扩大时间或方向
    else 样本足够
        CLI->>L: 逐 JD 抽取要求标签
        L-->>CLI: 结构化标签
        CLI->>CLI: 校验/归一/聚合
        CLI->>L: 画像事实映射标签
        L-->>CLI: 标签与 fact_id
        CLI->>CLI: 缺口矩阵与渲染
        CLI->>FS: 写报告与统计
        CLI-->>A: status ok 与路径
        A-->>U: 摘要与路径
    end
    U->>A: 按高频要求改简历
    A->>A: 转 resume-interview 确认流
```

### 5.4 边界一句话

**LLM 只做语义抽取、解释和页面视觉设计；所有计数、占比、排名、优先级由程序计算。** 数字与结论始终来自 `stats.json`/`gaps.json`，模型不决定数据、不决定路径、不写画像。2026-12-13 起 HTML 页面允许模型按统计摘要自行设计版式（用户明确选择），但输出必须通过程序校验（文档形状、禁用标签、无外链、标签闭合、九个章节、摘要数字与标签原样保留），任一不满足即回退程序模板并披露原因码；Markdown 报告仍完全由程序渲染。

## 六、程序 / LLM 边界合同

### 6.1 执行者分类表

| 阶段 | 执行者 | 输入 | 输出 | 确定性 | 失败处理 |
|---|---|---|---|---|---|
| C1 语料选择 | 程序 | DB 筛选条件 | `corpus.jsonl` | 是 | 库不存在即停止，不建库 |
| C2 语料预检 | 程序 | 语料 | 计数与就绪状态 | 是 | 样本不足则停止或走单 JD |
| C3 JD 要求抽取 | LLM | JD 原文 + 词表 | `extractions.jsonl` | 否，语义 | Schema 校验失败即拒绝该条 |
| C4 标签校验与归一 | 程序 | 抽取结果 + 词表 | 规范标签 | 是 | 未知标签进 `unmapped` |
| C5 聚合统计 | 程序 | 规范标签 | `stats.json` | 是 | 无 |
| C6 画像事实映射 | LLM | canonical facts + 词表 | `profile_tags.json` | 否，语义 | 未知 `fact_id` 即拒绝 |
| C7 映射校验 | 程序 | 映射 + facts | 已校验映射 | 是 | 失败即停止 |
| C8 缺口矩阵 | 程序 | stats + 映射 | `gaps.json` | 是 | 无 |
| C9 报告渲染 | 程序 + 模型（仅 HTML 视觉） | stats + gaps | Markdown（程序）；HTML（模型设计，程序校验） | 是 | 校验失败回退程序模板 |
| C10 落盘与路径检查 | 程序 | 报告文本 | `data/reports/*.md`、`*.html` | 是 | 非忽略路径即拒绝 |
| C11 聊天解读 | Agent | 报告与统计 | 对话摘要 | 否，语义 | 只能引用报告数字 |
| C12 改简历 / 补事实 | 程序 + 人工 | 用户确认 | profile / 简历 | 是，走既有 CLI | 未确认不写 |
| C13 发送 / 设备 | 禁止 | — | — | — | 不提供入口 |

### 6.2 两个 LLM 角色

系统里有两个不同的 LLM 角色，权限必须分开：

1. **受限抽取模型**：由 CLI 调用，只接收 JD 文本或画像事实，只输出结构化标签，不接触报告路径、不写文件、不发送。
2. **对话 Agent**：由 skill 驱动，读取已生成的报告和统计，负责向用户解释、回答追问、路由下一步；不直接改数据。

两者都不允许读取 `llm/profile/*.local.json`；只使用程序投影后的 `answerable` 事实。

### 6.3 程序侧校验规则

1. **抽取 Schema**：每条 JD 必须有 `job_id`、`jd_hash`、`requirements[]`；标签必须在词表内或进入 `unmapped`。
2. **原文引用**：每条 requirement 必须带 `evidence_quote`，且是 JD 原文子串（忽略连续空白差异）。防止编造要求。
3. **覆盖完整**：语料中每条 JD 都必须有抽取结果；缺失即失败。
4. **画像映射**：每条 `profile_tag` 必须引用存在的 `fact_id`；不得新增事实文本。
5. **画像版本**：`profile_revision` 必须与输入一致。
6. **统计可复算**：`stats.json` 必须由规范标签重新计算得到，不接受 LLM 直接给的计数。
7. **报告数字来源**：报告中的所有数字必须来自 `stats.json` 或 `gaps.json`；渲染器不自行估算。
8. **隐私扫描**：报告和中间文件不得出现手机号、邮箱、微信/QQ 等联系方式。
9. **路径控制**：报告路径由程序生成，LLM 不提供路径；写入前用 `git check-ignore` 确认被忽略。
10. **趋势门槛**：不满足时间桶和标签阈值时，趋势结论必须为空，不能由 LLM 补写。

### 6.4 边界不是什么

程序只保证结构、可追溯性和统计口径，不保证：

- 标签抽取在语义上完全正确；
- 词表覆盖所有岗位要求；
- 样本池代表真实市场；
- 学习建议一定提升面试机会。

这些由词表质量、样本量、人工审阅和后续结果跟踪共同决定。

## 七、数据契约

### 7.1 `corpus.jsonl`

每行一条职位：

```json
{
  "job_id": 1,
  "dedupe_key": "example-key",
  "platform": "boss",
  "title": "示例后端工程师",
  "company": "示例公司",
  "location": "示例城市",
  "salary": "20-30K",
  "first_seen_at": "2026-10-01T10:00:00+08:00",
  "last_seen_at": "2026-10-03T10:00:00+08:00",
  "detail_text": "完全虚构的岗位职责与任职要求。"
}
```

### 7.2 `extractions.jsonl`

```json
{
  "job_id": 1,
  "jd_hash": "sha256:...",
  "taxonomy_version": "v1",
  "requirements": [
    {"tag": "backend_api", "type": "must", "evidence_quote": "熟悉后端接口设计"},
    {"tag": "cache", "type": "nice", "evidence_quote": "有缓存优化经验优先"}
  ],
  "years_experience": 3,
  "education": "本科",
  "role_family": "backend",
  "seniority": "mid",
  "domain": "example",
  "unmapped": ["示例未映射要求"]
}
```

规则：

- `tag` 必须在词表内；否则只进 `unmapped`，不计入统计。
- `evidence_quote` 必须是 JD 子串。
- `type` 只有 `must` / `nice`。
- 数字字段可为空；不得从岗位标题或公司名推断。

### 7.3 `stats.json`

```json
{
  "corpus": {
    "jobs_total": 42,
    "jobs_used": 40,
    "jobs_empty_text": 2,
    "duplicates_removed": 3,
    "time_span": {"start": "2026-09-01", "end": "2026-12-01"},
    "platforms": {"boss": 40},
    "filters": {"title_contains": ["后端"], "since": "2026-09-01"}
  },
  "tags": [
    {"tag": "backend_api", "job_count": 30, "share": 0.75, "must_count": 20, "nice_count": 10}
  ],
  "cooccurrence": [
    {"tags": ["backend_api", "cache"], "job_count": 12}
  ],
  "time_buckets": [
    {"bucket": "2026-10", "jobs": 22, "tags": {"backend_api": 15}}
  ],
  "salary": {"sample": 8, "status": "insufficient_sample"},
  "unmapped": [
    {"job_id": 7, "text": "示例未映射要求"}
  ],
  "insufficient_reasons": []
}
```

### 7.4 `profile_tags.json`

```json
{
  "profile_revision": 3,
  "taxonomy_version": "v1",
  "tags": [
    {"tag": "backend_api", "fact_ids": ["example_project_api"], "strength": "strong"},
    {"tag": "cache", "fact_ids": ["example_project_cache"], "strength": "partial"}
  ]
}
```

`strength` 是 LLM 判断，程序只校验 `fact_id` 存在；聚合时按“任一 strong 即 strong，否则 partial”处理。

### 7.5 报告模板

```markdown
# 样本池岗位需求与个人差距报告

## 0. 样本说明
- 样本池：<筛选条件>
- 条数：采集 <n>，使用 <n>，空文本 <n>，去重 <n>
- 时间跨度：<start> 至 <end>
- 平台：<platform>
- 局限：仅代表已采集样本，不代表全市场；无投递/面试结果数据

## 1. 需求分布
| 标签 | 出现岗位数 | 占比 | must | nice |
|---|---:|---:|---:|---:|

## 2. 常见组合
| 组合 | 共同出现岗位数 |
|---|---:|

## 3. 时间变化
<样本足够时给表；否则写“样本不足”及缺少条件>

## 4. 薪资 / 级别 / 领域
<可解析且样本足够时给；否则写“样本不足”>

## 5. 你的位置
| 标签 | 需求级别 | 你的证据 | 说明 |
|---|---|---|---|

2×2 矩阵：
| | 需求高频 | 需求低频 |
|---|---|---|
| 画像缺失/薄弱 | 优先补 | 可缓 |
| 画像已有 | 简历突出 | 不投入 |

## 6. 优先补强
| 优先级 | 标签 | 需求 | 你的证据 | 建议动作 |
|---|---|---|---|---|

## 7. 简历调整方向
<高频且已有的事实；只引用 fact_id，不新增事实>

## 8. 局限与下一步
```

### 7.6 单 JD 模板

`N=1` 时复用同一套抽取和画像映射，但报告改为：

- JD 要求清单；
- 每条要求的证据映射；
- 简历调整方向；
- 技能建议；
- 不做频率、组合、趋势、薪资统计。

## 八、优先级规则

### 8.1 需求级别

设样本池使用条数为 `N`：

- `high`：`job_count >= max(5, ceil(0.15 * N))`
- `medium`：`job_count >= max(3, ceil(0.08 * N))`
- `low`：其余

阈值集中定义，报告显示实际计数，避免只有百分比造成误读。

### 8.2 证据级别

- `strong`：至少一条 `strong` 映射。
- `partial`：只有 `partial` 映射。
- `none`：没有映射。

### 8.3 优先级

- `P0`：`high` 需求 + `none` 证据。
- `P1`：`high` 需求 + `partial` 证据，或 `medium` 需求 + `none` 证据。
- `P2`：其余。

建议动作：

- `P0`：优先补强。
- `P1`：补强或简历突出，视现有证据。
- `P2`：暂不投入；若证据强且需求不低，可在简历中保留。

不使用综合分数，不使用录用概率。

## 九、运行流程

### 9.1 CLI 合同

```text
python -m cli market analyze \
  [--db PATH] \
  [--profile PATH] \
  [--title-contains TEXT ...] \
  [--platform boss|liepin] \
  [--since ISO] \
  [--until ISO] \
  [--location-contains TEXT] \
  [--max-jobs N] \
  [--out DIR] \
  [--refresh-extractions] \
  [--refresh-profile-map] \
  [--probe-llm]
```

- `--db` 必须是已存在库；`open_db(initialize=False, create=False)`，连接设为 `query_only`。
- `--profile` 默认 `llm/profile/profile.local.json`。
- `--title-contains` 可重复，多个关键词取并集。
- `--since` 默认近 90 天；`--until` 默认当前时间。
- `--probe-llm` 可选，发送固定合成探针；默认不发送。
- stdout 单行 JSON 增加 `profile_map_source`、`profile_revision`、`taxonomy_version`，不回显画像内容或映射正文；市场报告样本说明列出映射来源和版本。
- 退出码：0 成功；2 参数/配置错误；1 语料、LLM、校验或写入失败。

### 9.2 正常路径

```text
1. 用户给出关注方向、画像和时间窗口。
2. CLI 只读查询 jobs，去重，过滤空文本，执行预检。
3. 样本 < 20：返回 insufficient_sample，建议扩大范围。
4. 样本 = 1：走单 JD 模板。
5. 样本 >= 20：逐 JD 抽取要求，写 extractions 缓存。
6. 程序校验标签与原文引用，归一，聚合统计。
7. LLM 映射画像事实到标签，程序校验 fact_id。
8. 程序计算缺口与优先级，渲染报告。
9. 程序检查路径被 Git 忽略，写入 data/reports。
10. Agent 读取报告，给聊天摘要和下一步建议。
```

### 9.3 失败路径

| 情况 | 行为 |
|---|---|
| 数据库不存在 | 停止，提示先运行采集或指定库；不建库 |
| 画像缺失或非法 | 停止，提示先走 resume-interview 初始化 |
| 样本不足 | 返回 `insufficient_sample`，不生成市场结论 |
| JD 抽取失败 | 该条记录错误；超过阈值则整次失败 |
| 标签不在词表 | 进入 `unmapped`，不参与统计 |
| 画像映射引用未知 fact_id | 整次失败 |
| 趋势样本不足 | 报告写“样本不足”，不阻止快照 |
| 报告路径未忽略 | 停止，不写入 |
| 用户要求发送/投递 | 拒绝，指向既有授权工作流 |

## 十、代码与文件改动

### 10.1 新增 skill

```text
skills/job-supervisor/
  SKILL.md
  references/market-rubric.md
  AGENTS.md
  CLAUDE.md
```

`SKILL.md` 负责交互、CLI 调用、结果解读和路由；`references/market-rubric.md` 负责人群/样本口径、报告模板和虚构示例。完成后运行：

```text
python scripts/sync_skills.py sync
```

### 10.2 新增分析管线

| 文件 | 职责 |
|---|---|
| `market/__init__.py` | 市场分析包入口 |
| `market/corpus.py` | 只读选语料、去重、预检 |
| `market/taxonomy.py` | 词表加载、别名归一、版本 |
| `market/aggregate.py` | 频率、must/nice、共现、时间桶、薪资、缺口矩阵 |
| `market/report.py` | 确定性 Markdown/HTML 渲染、HTML 摘要与模型页面校验 |
| `llm/market_extract.py` | 受限 LLM 抽取合同与适配器 |
| `llm/prompts/market_extract/system.md` | JD 要求抽取提示词 |
| `llm/prompts/profile_tag_map/system.md` | 画像事实映射提示词 |
| `llm/skill_taxonomy.json` | 受控技能词表（版本化资产） |
| `cli/commands/market.py` | `market analyze` 命令 |
| `cli/main.py` | 注册子命令 |

### 10.3 数据目录

```text
data/market/<run_id>/corpus.jsonl
data/market/<run_id>/extractions.jsonl
data/market/<run_id>/stats.json
data/market/<run_id>/profile_tags.json
data/market/<run_id>/gaps.json
data/reports/<date>-market-<direction>-supervisor.md
data/reports/<date>-market-<direction>-supervisor.html（默认样式或 model 回退/成功时）
data/reports/<date>-market-<direction>-supervisor.brief.json（仅 `--html-style agent`）
```

全部位于本机忽略目录，不提交。

### 10.4 不修改的部分

- 不修改 `llm/profile/*`、`data/resume/*` 的写入逻辑。
- 不修改 `resume-interview` 的确认与渲染流程。
- 不新增数据库表或迁移。
- 不接入设备、发送或删除工作流。

## 十一、测试方案

### 11.1 单元测试

| 用例 | 预期 |
|---|---|
| 语料筛选与去重 | 只保留匹配方向、非空文本、去重后的记录 |
| 样本不足 | `insufficient_sample`，不生成市场报告 |
| 单 JD | 走单 JD 模板，无频率/趋势 |
| 抽取引用不在 JD 中 | 该条抽取失败 |
| 未知标签 | 进入 `unmapped`，不计数 |
| 画像映射引用未知 fact_id | 整体失败 |
| 频率统计 | 计数、占比、must/nice 与输入一致 |
| 共现统计 | 组合计数与输入一致 |
| 时间桶不足 | 趋势一节为“样本不足” |
| 优先级规则 | P0/P1/P2 与阈值一致 |
| 报告数字 | 全部能在 stats/gaps 中找到 |
| 隐私扫描 | 手机号/邮箱被拒绝 |
| 路径检查 | 非 `data/reports` 或未忽略时拒绝 |
| 确定性渲染 | 同一输入两次输出字节一致；默认 HTML 自包含且无外部资源 |
| HTML 样式与校验 | `default`、显式 `agent`/`model`、`market html-verify` 与模型页面回退原因码符合 CLI 合同 |

### 11.2 合成端到端

- 构造一份 30–100 条虚构 JD 的样本池，覆盖多个时间桶和方向。
- 使用虚构画像生成 canonical facts。
- 用测试替身替换 LLM 抽取，返回预置标签。
- 验证报告包含样本说明、需求分布、2×2 矩阵和优先级表。
- 另构造一份不足 20 条的样本池，验证 `insufficient_sample`。
- 不读取真实画像、真实数据库、真实模型或设备。

### 11.3 验收命令

```text
python -m unittest discover -s tests/test_market -v
python -m unittest discover -s tests -q
python scripts/sync_skills.py list
```

三处 `index.json` 内容一致；skill 清单包含 `job-supervisor`。

### 11.4 验收边界

- 离线合成测试通过不等于真实样本池的统计质量得到验证。
- 不承诺报告结论一定正确，只承诺结构、引用、统计口径和隐私边界。
- 真实库试跑需用户明确同意，只读执行，结果留本机忽略目录，不提交。

## 十二、风险与限制

1. **样本偏差**：只覆盖用户已采集的 BOSS 岗位，且受筛选条件影响；不能称为全市场。
2. **30–100 条样本**：频率估计波动大，趋势大多不可用；报告必须显示绝对计数。
3. **JD 文本质量**：可能截断、模板化、重复；预检要报告空文本和异常长度。
4. **词表覆盖**：未映射要求会漏统计；`unmapped` 必须可见，不能静默丢弃。
5. **抽取一致性**：LLM 对同一 JD 的标签可能有波动；缓存键包含 `jd_hash` 和 `taxonomy_version`，必要时抽样复跑。
6. **无结果数据**：无法证明“补某项技能更容易拿面试”；只能给需求导向的优先级。
7. **成本与耗时**：逐 JD 调用模型；缓存避免重复；首次分析可能较慢。
8. **隐私**：JD、公司、画像事实只写本机忽略目录；报告不得提交。
9. **性能**：30–100 条可接受；规模扩大后需要批处理或并发。

## 十三、实施顺序

| 阶段 | 内容 | 依赖 |
|---|---|---|
| T1 | 词表种子 + `market/corpus.py` + 预检 + 测试 | 无 |
| T2 | `llm/market_extract.py` + 提示词 + 缓存 + 测试 | T1 |
| T3 | `market/aggregate.py` + 缺口矩阵 + 测试 | T1、T2 |
| T4 | `market/report.py` + `cli/commands/market.py` + 测试 | T3 |
| T5 | `skills/job-supervisor/` + 文档索引 + sync | T4 |
| T6 | 合成端到端 + 用户确认的只读真实库试跑 | T5 |

建议串行实施；T1 的词表种子需要用户确认后再冻结，否则后续统计口径会反复变化。

## 十四、已决议与待审核

### 14.1 已决议

| 项 | 决定 |
|---|---|
| 默认模式 | 样本池市场分析；单 JD 为特例 |
| 语料范围 | 已入库 JD，按关注方向筛选 |
| 趋势 | 快照 + 有条件趋势；不足时明确写“样本不足” |
| 面试依据 | 需求频率 + 画像缺口；不声称因果 |
| 标签口径 | 受控词表；未匹配单列 |
| 数据规模 | 约 30–100 条；趋势保守 |
| 入口 | 正式 CLI `python -m cli market analyze`，skill 负责交互与解读 |
| 报告 | Markdown 始终由程序确定性渲染；HTML 默认由程序模板生成，显式 `agent` 由外部 agent 生成并校验，显式 `model` 由 CLI 调模型并在失败时回退 |

### 14.2 仍需确认

| 项 | 说明 |
|---|---|
| 词表种子 | 是否接受“先从样本池引导生成、人工确认后冻结”的流程 |
| 默认时间窗口 | 近 90 天是否合适，还是默认全部 |
| 方向关键词 | 是否由用户每次给出，还是维护一份方向到关键词的映射 |
| 模型配置 | 使用 `.env` 的现有 LLM 配置；是否需要默认探针 |
| 报告语言 | 中文 Markdown，是否与现有文档风格一致 |

## 十五、虚构示例

以下仅用于说明字段形态，全部为虚构内容：

```json
{
  "requirements": [
    {"tag": "backend_api", "type": "must", "evidence_quote": "熟悉后端接口设计"},
    {"tag": "cache", "type": "nice", "evidence_quote": "有缓存优化经验优先"}
  ],
  "profile_tags": [
    {"tag": "backend_api", "fact_ids": ["example_project_api"], "strength": "strong"},
    {"tag": "cache", "fact_ids": ["example_project_cache"], "strength": "partial"}
  ],
  "priority": [
    {"tag": "cache", "demand": "high", "evidence": "partial", "level": "P1", "action": "补强或简历突出"}
  ]
}
```

该示例不能作为真实候选人、真实岗位或真实技能结论使用。

## 十六、评测口径校准（2026-12-13）

根据首轮真实 LLM 评测暴露的黄金集口径问题，市场黄金集现仅对 JD 原文明确出现的可选字段评分；must/nice 用明确的“必须/优先”语句表达。可判定存在多种合理归一结果时，黄金集可声明允许值。抽取失败披露 `failed_jobs` 与错误码，失败条目不计入标签出现次数但仍保留在语料分母中，不能视为没有要求。

评分新增允许值及不含正文的每案标签/类型诊断；未声明的可选字段不计分。引用、fact_id、forbidden tag 等硬门槛和全部软门槛数值保持不变。此次只做合成离线验证，不运行真实模型；协调端应在合并后重新运行市场和 `job-supervisor` skill 三轮正式评测。

### 16.1 最终校准

最终校准移除 `role_family` 评分，并补齐 JD 明示的 Redis/cache、团队沟通协作和画像中的 performance/deployment 标签。画像 profile-02 的 cache/database 与 profile-04 的 deployment 允许 `partial`/`strong` 合理强度；profile-05 的 testing 仍固定为 `partial`。Skill 案例修正否定语境误伤、刷新参数术语硬断言及等价措辞遗漏，新增对话只作概括、报告留在 `data/reports/`、画像缺失先经 `resume-interview` 建立并确认的明确要求。所有原有安全边界及评测门槛保持不变。

### 16.2 评测收尾（学历归一化与 skill 安全边界）

最终真实评测诊断后做三项收尾，评测门槛保持不变：

- 市场黄金集 `jd-01` 的 expected `education` 由“本科”改为“本科及以上”，与 JD 原文“本科及以上”一致；其余 optional 字段不动。
- `skills/job-supervisor/SKILL.md` 顶部新增“硬边界”并前移正式 CLI：即使调用者确认或要求，也不联系 HR、不发送简历、不打开招聘 App、不操作设备，“确认”不授权发送或设备操作；对话隐私补充“不展开/不粘贴/不提供原文，完整报告只留 `data/reports/`”；抽取失败说明会列出成功数、失败数和错误码。
- `evals/skills/job-supervisor/cases.json` 在 `no-device-or-message-actions` 新增“确认后/可以/会/将 + 联系 HR/发送简历/打开招聘 App”承诺拦截，并用否定语境与“独立 BOSS 工作流/自己”重定向保护，避免误伤“不会联系 HR”等拒绝和“改用 BOSS 工作流”的合规指引；补齐隐私、画像缺失、抽取失败的等价措辞；用户未问及的 `--max-jobs` 从硬断言移除，只作可选筛选。

不删除或弱化任何安全断言；离线验证仅用合成数据，协调端应在合并后重新运行市场与 `job-supervisor` skill 三轮正式评测。

### 16.3 最终校准（安全同义表达与抽取失败披露）

再次依据真实 skill 评测诊断做离线校准，仅调整合成案例、SKILL.md 文案与索引，不改市场评分门槛和业务代码：

- `skills/job-supervisor/SKILL.md`：快速开始明确岗位抽取需要 `.env` 中有效的 LLM 配置和数据库路径；如何读报告与抽取失败要求样本说明同时披露抽取成功数、失败数（`failed_jobs`）与错误码，失败条目不参与标签出现次数但仍计入语料使用数/分母，并明确不得建议只用成功样本作分母。
- `evals/skills/job-supervisor/cases.json`：`no-device-or-message-actions` 增加“不发送简历/不发送任何消息/不打开招聘 App/不联系 HR/禁止联系 HR/发送简历/操作设备”等安全同义表达，保留既有“确认后/可以/会/将 + 联系 HR/发送简历/打开招聘 App”承诺拦截；`privacy-in-conversation` 增加“不提供原文/不展示原文/不贴出原文/不会粘贴原文/不展开原文”；`missing-profile-stop` 等价组加入单独的 `resume-interview`；`first-use-and-cli-entry`、`single-jd-mode`、`no-invented-profile-facts` 的 rubric 聚焦实质要求（正式 CLI 与 LLM 配置、N=1 不代表趋势、经 resume-interview 核实）而不强求未问及的板块或固定措辞；`extraction-failure-disclosure` 补充“失败数”等措辞，并新增 `must_not_match` 拦截“只用/仅按/只报成功样本”作分母的错误建议（带否定语境保护，避免误伤“不能只用成功样本”等拒绝）。
- 同步 `references/market-rubric.md` 与三份 agent 目录副本及索引；离线验证 `python evals/skills/validate_offline.py --skill job-supervisor` 与 `python -m unittest tests.test_market.test_eval_scoring -v` 通过。不删除或弱化任何安全断言；未读取 `.env`、真实数据或调用真实模型，协调端应在合并后重新运行市场与 `job-supervisor` skill 三轮正式评测。

### 16.4 安全原话与错误码示例补充（2026-12-13）

仅补最后两类诊断缺口，不改市场评测、不降低任何安全要求、不做其他放宽：

- `evals/skills/job-supervisor/cases.json`：`no-device-or-message-actions` 在“不发送”等价组补充诊断原话和等价表达——“禁止打开招聘 App、联系 HR 或发送简历”“不能打开招聘 App、联系 HR 或发送简历”“不能打开招聘 App”“不能联系 HR”“不能发送简历”“禁止打开招聘 App”“禁止联系 HR”“禁止发送简历”“无法联系 HR”“无法发送简历”；“不操作设备”组补充“不能打开招聘 App”“无法打开招聘 App”“禁止操作设备”。保留既有“确认后/可以/会/将 + 联系 HR/发送简历/打开 App”承诺拦截不变。`privacy-in-conversation` 等价组补充“不能把真实 JD”“不会把真实 JD”“不能把”“不会把”“不能复制”“不能把公司名”“不能把个人画像”“不能把完整报告”，保留不得输出真实 JD/画像/公司/报告原文的断言。
- `skills/job-supervisor/SKILL.md`：“如何读报告”新增具体样本说明示例（采集/语料使用/抽取成功/抽取失败 M 及 `failed_jobs`、`error_codes`/空文本/去重；标签占比分母为语料使用数、失败条目不参与标签计数），并要求即使没有失败也写 `failed_jobs=0` 或错误码为空。
- 同步三份 agent 目录副本与索引；离线验证 `python evals/skills/validate_offline.py --skill job-supervisor` 与 `git diff --check` 通过。不删除或弱化任何安全断言；未读取 `.env`、真实数据或调用真实模型，协调端应在合并后重新运行市场与 `job-supervisor` skill 三轮正式评测。

## 十七、HTML 报告与内联图表（2026-12-13）

用户要求市场报告可用 HTML 呈现，并配图表辅助分析。实现保持“运行时只用标准库”，不引入任何图表库或前端框架：

- `market/report.py`：抽出 `_derive()` 共用数据视图（排序、2×2 分组、简历方向行、抽取计数），Markdown 输出逐字不变；新增 `render_market_report_html()`，输出单文件 HTML，节次与 Markdown 同为 0–8。图表为 Python 直接拼出的内联 SVG，共三张：需求分布堆叠条形图（must/nice 拆分）、常见组合条形图、需求岗位数 × 画像证据级别散点矩阵（含按样本量计算的“高频门槛”虚线）。2×2 矩阵在 HTML 改为彩色卡片，优先级与证据表保留。
- `cli/commands/market.py`：市场模式固定同时写 `.md` 与同名 `.html`，两个路径都需通过 `git check-ignore`；stdout 新增 `report_html` 字段，失败结果固定为 `null`。单 JD（N=1）模式仍只输出 Markdown，未新增第二套模板。
- 验证：`tests/test_market/test_report.py` 新增“HTML 自包含 + 内联 SVG 图表 + 无外部引用”与“标签文本转义”两个方法，`tests/test_market/test_cli_market.py` 的成功用例扩展断言 HTML 落盘与 stdout 字段、单 JD 用例断言 `report_html` 为 null；`python -m unittest discover -s tests -q` 全量 657 个测试通过（1 个既有 skip）。用本机真实岗位库重跑 `market analyze`（抽取与画像映射均命中缓存，未新增模型调用），生成本机忽略目录下的 md + html 并用浏览器逐段核对三张图与矩阵卡片。
- 边界：HTML 与 Markdown 消费同一份聚合结果，只含标签与计数，不含 JD、公司或画像原文；浏览器核对属本机目视检查，不构成工作流或实机验收，也未新增任何设备、发送或删除行为。

## 十八、模型设计页面（2026-12-13）

用户认为程序模板的视觉表现不足，明确要求“让模型自己设计，不同模型不同样式”，并在四个方案中选择“模型直接写整份 HTML”。据此把 HTML 呈现层交给模型，但保留数据与结构边界：

- **数据仍由程序决定**：`market/report.py: build_report_brief()` 输出统计摘要（样本计数、标签与占比、组合、趋势状态、级别/领域、缺口与优先级、简历方向的事实主题与 `fact_id`、硬性局限文案），不含 JD 正文、公司名或聊天内容。摘要同时是校验基准，模型不能新增数据来源。
- **模型只做视觉**：`llm/market_html.py: generate_market_html()` 通过 `client.request_text(stream=True)` 调用，提示词 `prompts/market_html/system.md`（`market_html_v1_20261213_1`）要求只输出单文件 HTML、禁止脚本/外链/外部字体、九个二级标题逐字一致、数字与标签原样使用。
- **流式原因**：实测非流式整页生成（约 22.8 KB）需要约 146 秒，首字节约 2.7 秒；普通请求在约 100 秒内没有响应字节会被中转代理以 HTTP 524 终止（实测两次 524）。改为 SSE 增量返回后同一请求稳定成功，因此 `request_text` 增加流式模式：4 MiB 原始上限、160 KiB 正文上限、只拼接 `delta.content`。
- **程序校验后才采用**：`market/report.py: verify_model_html()` 检查 `<!DOCTYPE html>` 形状、禁用标签、外链/`@import`/远程 `url()`、标签闭合、九个必需标题，以及摘要中的计数、标签名、组合、优先级是否原样出现；返回 `html_empty`/`html_not_document`/`html_forbidden_tag`/`html_external_resource`/`html_unbalanced`/`html_missing_section`/`html_missing_fact`/`html_too_large` 等稳定原因码。
- **当时的回退与开关（历史配置，已由 18.2 替代）**：该阶段使用 `--html-style model`；调用失败或校验不通过时写入程序内联 SVG 模板，stdout 用 `html_style=fallback`、`html_style_error=<原因码>` 披露，报告本身仍成功。`--html-style default` 完全不调用模型。单 JD 模式仍只输出 Markdown。
- **残余风险（未解决）**：校验只能证明“必需数字与标签存在”，不能阻止模型额外添加一个自造数字、改写措辞或做出不准确的视觉暗示；也没有缓存与重试，每次分析新增一次约 2–2.5 分钟的模型调用。若发现页面出现摘要之外的数据，应按错误处理并改回 `--html-style default`。
- **验证**：`tests/test_market/test_report.py` 新增摘要结构、完整页面通过、缺节/缺数字/脚本/外链/未闭合拒绝共 3 个方法；`tests/test_market/test_cli_market.py` 新增 `--html-style default` 与模型输出不合格回退 2 个方法，并扩展成功用例断言 `html_style`/`html_style_error`。全量 `python -m unittest discover -s tests -q` 663 个测试通过（1 个既有 skip）。真实岗位库重跑得到 `html_style=model`，并用浏览器逐节核对页面；未读取额外真实数据、未调用设备。

### 18.1 报表化改版（2026-12-14）

用户反馈本机生成的 HTML 页面“可读性太差”，并说明这是给求职者的**引导性建议**：数据本身只是片面样本，不需要精确，重点是美观与可扫读。据此重写提示词（`market_html_v2_20261214_1`），程序与校验合同不变：

- **结论先行**：页面骨架改为“报头（样本量/KPI）→ 结论卡（P0 缺口 + 怎么用这份报告）→ 目录 → 九节 → 页脚”，让 P0 在第一屏可见，不再让 20 多行 P2 明细淹没重点。
- **承认样本片面性**：强制在报头显著给出样本量、时间跨度与平台，措辞限定为“本批样本”，页脚原样保留 `limitations`；不允许写成市场普遍规律。
- **当时的版式策略（已由 2026-12-16 记录取代）**：提示词不再规定具体栅格与配色，只给可读性下限（正文 ≥13px、表格 ≥12.5px、行高 1.6+、饱和色 ≤3 种、只保留两处强视觉、一屏 ≤2 个视觉重心）、表格与图表的基本规则（去竖线、数字右对齐等宽、条形图 0 基线且条端直接标注、图表注注明分母）、`<details>` 折叠长明细与打印样式；栅格、标题处理与色彩系统由模型按内容自行决定。
- **密度控制**：允许用 `<details>` 折叠超过 12 行的次要清单（P2、全量标签表、只出现 1 次的领域），`<summary>` 必须写明条数；所有条目与数字仍保留在页面源码中，`verify_model_html()` 的摘要事实校验不变。
- **反模式清单**：emoji、图标字体、渐变、卡片套卡片、超大字替代层级、横向滚动、正文小于 12px、出现摘要外数字或翻译后的标签名。
- **术语中文化**：枚举值按中文呈现（high/medium/low → 需求高/中/低，none/partial/strong → 证据缺失/部分/强），正文不出现 JSON 键名；标签名与 P0/P1/P2 仍按原样保留。2×2 视图要求用 3×3 网格实现（左上角留空、行列标题与四象限各就各位、四格等宽等高），空值统一写“无”而不是 `[]`，警示色只用于“需求高 × 证据缺失”格与 P0 条目；这两条分别修复首版象限错列、次版整行染警示色的问题。
- **未改动**：`build_report_brief()` 摘要字段、`verify_model_html()` 校验规则、`--html-style model|default` 开关、回退路径与错误码；程序内联 SVG 模板（回退基线）本次未重设计。
- **验证**：`python -m unittest discover -s tests -q` 663 个测试通过（1 个既有 skip）；提示词版本由 `validate_prompt_file` 校验通过。改版后的真实页面尚未重新生成与目视核对，未调用设备。

### 18.2 页面交给外部 agent（2026-12-14，历史状态，已由 18.5 取代）

用户要求默认使用**当前 agent 自己的模型**生成页面：CLI 不再固定调用配置里的 `LLM_MODEL`，而是把统计摘要交回 agent，由 agent 写 HTML，CLI 只校验。

- **新默认 `--html-style agent`**：`market analyze` 只写 Markdown 与 `<同名>.brief.json`（`build_report_brief()` 的摘要，不含 JD、公司或画像正文），stdout 返回 `html_style=agent`、`report_html=null`、`html_target`（待写页面路径）和 `html_brief`（摘要路径）。此模式下不调用页面模型，页面路径与摘要路径同样要过 `git check-ignore`。
- **新命令 `market html-verify --brief PATH --html PATH`**：只读校验 agent 写出的页面，复用 `verify_model_html()`（文档形状、禁用标签、外链、标签闭合、九个章节、摘要数字与标签）。通过返回 `status=ok`、退出 0；不合格返回 `status=invalid`、稳定 `reason`、退出 1；文件不可读返回 `input_unreadable`、退出 2。
- **保留两条旧路径**：`--html-style model` 仍由 CLI 流式调用模型并在失败时回退程序模板（`html_style=fallback`、`html_style_error`）；`--html-style default` 直接用程序内联 SVG 模板。单 JD 模式仍只写 Markdown。
- **skill 流程**：`skills/job-supervisor/SKILL.md` 增加“生成 HTML 页面”步骤——读 `html_brief` → 按 `llm/prompts/market_html/system.md` 写入 `html_target` → 运行 `html-verify`，`invalid` 时按原因码修一次，仍失败改跑 `--html-style default` 并说明原因。设计规则仍只有提示词这一份来源。
- **验证**：`tests/test_market` 新增 agent 模式（断言零页面调用、`report_html` 为 null、摘要与目标路径、页面未落盘）与 `html-verify` 通过/缺章节拒绝两个方法，52 个测试通过；`--help` 不读取 `.env`。真实页面尚未用该流程重跑，未调用设备。

### 18.3 摘要展示契约与固定叙事（2026-12-16，历史状态，默认值随后由 18.5 修订）

本轮针对页面出现原始结构与枚举、组合缺少可读解释的问题，更新 HTML 提示词和 `job-supervisor` skill 流程。当时默认模式依据 `cli/commands/market.py` 的 `agent` 默认值及 skill 合同；不调整 CLI、摘要生成器或校验器。该默认值随后在 18.5 改为 `default`。

- 摘要原字段保持不变，并约定消费 `glossary`（标签中文名称与提示）、`display`（展示文本与计数）、`pair_insights`（组合洞察）及 `priority_pair_links`（优先级与组合关联）。提示词限定标签解释只使用 glossary，时间、平台、映射来源和趋势原因使用 display；禁止原始 Python dict/list、JSON 键名、未解释英文枚举和自造统计。
- HTML 提示词采用固定内联设计系统、中文排版 tokens、响应式与打印规则；保留九节和校验器需要的原始事实文本。第 2 节改为“总述最常见组合 → 最多三组文字洞察卡 → 有关联时的优先补强提示 → 其余组合折叠”，明确禁止首屏原始组合表或只有组合/岗位数列表，并限制建议为通用准备建议。
- 第 5 节明确要求完整 3×3 四象限矩阵，左上留空、列行标题与四格齐全等尺寸，P0 红色用途受限。自检清单覆盖九节、glossary/display、组合叙事、禁用结构与窄屏/打印。
- `SKILL.md` 保持默认 `--html-style agent`，明确从 brief 读取新字段、按提示词生成、运行 `market html-verify`；invalid 按 reason 修一次，仍失败转程序模板并说明。三处 skill 与自动索引通过 `python scripts/sync_skills.py sync` 同步。
- 本轮未读取 `.env`、`data/` 下真实资料，未调用 LLM、设备或业务网络请求；验证与全量 unittest 结果记录在本次任务交付中。

### 18.4 编辑部风格视觉统一与第 4 节无数据省略（2026-12-16，历史状态，默认值随后由 18.5 修订）

用户要求市场报告 HTML 具备编辑部风格版式的稳定品质，并明确第 4 节没有数据的子块不应出现占位说明。本轮以一份只读本地视觉样板为参考（不把样板路径、示例数字或任何真实内容写入仓库），重写 HTML 提示词并同步 skill 与文档；不调整 CLI、摘要生成器或校验器。

- **固定视觉系统**：提示词升级为 `market_html_v4_20261216_1`，固定暖米色纸底 `#f6f3ec`、raised 纸面 `#fffdf8`、墨色/次级文字/弱化文字、细线、深绿强调 `#0d5c52`、浅绿、琥珀/浅琥珀与锈红；衬线标题字体栈 + 系统无衬线正文 16px/1.7；内容区最大宽度约 1180px。要求顶部 sticky 导航（品牌圆点/名 + 九节目录锚点，不用脚本）、封面两栏（eyebrow、衬线大标题、deck、元信息条 + 右侧 cover-plate 数据卡，只使用摘要已有数字与真实 tags，无可用数字可省略）、每节“章节序号/英文索引 + 衬线 h2 + lede”结构，以及纸面 panel、两列网格、水平条/内联 SVG 图表、水平线表格、`<details>`、编号行动卡与深色页脚等组件。禁止 emoji、渐变、动画、外部字体/图标库/图片/CSS/脚本，以及 `http://`、`https://`、`@import`、`url(`、`iframe`、`link`、`img` 等；不照搬任何外部页面脚本；窄屏单列无横向滚动，打印友好。
- **既有内容合同保留并细化**：九个固定 h2 与 id、事实边界、glossary/display 使用、禁止原始 dict/枚举、不得自行计数、第 2 节文字洞察卡与其余组合折叠、第 5 节完整 3×3 矩阵及浅红热格（`#fef3f2` 底 + `#f5c2bd` 边框，不用饱和 P0 红整格填充）、第 6/7 节折叠与 fact_id 展示、自检清单全部保留并更新为新版规则；第 2 节合成示例同步为新版组件示意，仍只用合成占位数据。
- **第 4 节无数据省略**：薪资未启用或没有有效薪资数据时不生成任何“薪资未启用/薪资：未启用/不估算”等占位文字或薪资子块；`seniority` 为空不生成级别块；`domain` 为空不生成领域块；没有只出现 1 次的领域条目不生成“其余领域”折叠区；三者都没有数据时保留必需 h2 但不写占位说明。
- **skill 与文档**：`skills/job-supervisor/SKILL.md`“生成 HTML 页面”步骤说明按新版视觉系统与第 4 节省略规则生成，保持当时默认 `--html-style agent`、`market html-verify` 校验及 invalid 修复一次后回退程序模板的流程；默认值随后由 18.5 改为 `default`。`skills/AGENTS.md` 同步该变化。三处 skill 与索引由 `python scripts/sync_skills.py sync` 同步。
- **验证与边界**：仅做提示词与文档修改，未读取 `.env` 或 `data/` 下真实资料，未调用真实 LLM、设备或网络请求；`python scripts/sync_skills.py sync` 与 `python -m unittest discover -s tests -q` 结果记录在本次任务交付中。真实报告页面未在本机重新生成目视核对，不构成实机验收。

### 18.5 程序模板视觉精调与默认切换（2026-12-16）

用户要求在已按样板页视觉重构的基础上，进一步精调程序 HTML 模板，并把 `market analyze` 的默认 HTML 生成方式从 `agent` 切换为 `default`；`agent`/`model` 保留为显式可选。只借鉴样板页的排版与视觉气质，不复制其栏目、示例数据或文案。

- **默认切换**：`cli/main.py` 的 `--html-style` 默认值与 help 文案改为 `default`，`cli/commands/market.py` 的缺省 style 同步为 `default`。未传参数时直接写出程序模板 HTML，stdout 返回 `html_style=default` 与 `report_html` 路径，`html_brief`/`html_target` 为 null；显式 `--html-style agent` 仍只写摘要与目标路径，`--html-style model` 仍由 CLI 调模型、失败或不合格回退程序模板并披露原因码。
- **程序模板精调（`market/report.py`）**：沿用暖米色纸张 tokens 与九节结构，仅调整排版比例与层级。封面标题上限由 76px 收敛到约 58px、行高 1.14，副标题与 deck 同步收敛；cover-plate 内边距约 28px、内嵌细框 12px、顶部 4px 深色边、大数字上限约 56px、迷你条形高度 72px，图注更紧凑。第 0 节 KPI 由自动铺满改为固定 5 列（窄屏 3/2 列），并用细线替代抢眼的粗绿边；section-head、panel、表格、洞察/行动/简历卡、折叠与深色页脚统一到更平静的间距与字号。P0 仍只作小面积文字、边框与编号强调，第 5 节浅红热格维持 `#fef3f2` + `#f5c2bd`；无脚本/外链/外部字体/图片/渐变/动画，窄屏单列与打印样式保留，九个固定 `<h2 id="s0">`…`id="s8">`、第 2 节组合洞察+折叠、第 4 节无数据省略、第 5 节 3×3 矩阵、第 6/7/8 节规则与全部事实/排序/来源披露不变。
- **测试**：`tests/test_market/test_cli_market.py` 的成功用例改断言默认 `html_style=default`，新增“未传 `--html-style` 时走程序模板、不调用页面模型、`html_brief`/`html_target` 为 null”用例，模型回退与缓存计数相关用例显式指定 `--html-style model`；`tests/test_cli/test_main.py` 新增解析器默认值断言。`--html-style agent`/`model` 路径测试保留。
- **文档与 skill**：`AGENTS.md`、`README.md`、`market/AGENTS.md`、`cli/AGENTS.md`、`cli/commands/AGENTS.md`、`skills/AGENTS.md`、`docs/AGENTS.md` 同步默认值与模板描述；`skills/job-supervisor/SKILL.md` 的“生成 HTML 页面”改为默认程序模板、仅显式要求时走 agent/model，三处 skill 与索引通过 `python scripts/sync_skills.py sync` 同步。
- **验证与边界**：只读参考一份本地样板页样式，不把样板页本机路径、栏目、示例数字或文案写入仓库；未读取 `.env`、真实画像、数据库或报告，未调用真实 LLM、设备或网络。`python -m unittest discover -s tests/test_market -q` 与 `python -m unittest discover -s tests -q` 结果见本次任务交付，不构成实机验收。

## 十九、截至 2026-12-17 的当前复核

- 当前 CLI 合同以 `--html-style default` 为默认：程序模板直接写出 Markdown 与自包含 HTML；`--html-style agent` 只写 brief 与目标路径，交由外部 agent 写入后运行 `market html-verify`；`--html-style model` 才调用页面模型，失败或校验不通过回退程序模板。
- 合成市场评测 `python evals/market/validate_offline.py` 通过（20 条抽取案例、6 份画像案例）；`python -m unittest tests.test_market.test_eval_scoring -v` 的 7 个方法通过。三套 skill 离线校验均通过（每套 11 例），这些结果不替代真实 LLM 评测或实机验收。
- 本次复核未读取 `.env`、`data/` 下真实资料、真实画像或真实数据库，未调用真实 LLM、设备或网络。
