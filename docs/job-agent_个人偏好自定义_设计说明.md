# 个人偏好自定义设计说明

## 1. 背景、目标与原则

job-agent 是公开仓库，任何人都可以看到并复用代码、提示词、测试和文档。不同使用者的求职方向、回复风格、敏感话题和披露话术各不相同，这些属于个人隐私，不能写进公开仓库。

本机制的目标是把“通用机制”和“个人取值”彻底分开：

- **公开仓库只放通用机制**：偏好文件加载器（loader）、schema 校验、提示词占位与通用说明、公开配置模板（仅虚构占位值）、文档、合成回归测试、隐私 lint 脚本与 CI 规则。
- **个人偏好/画像/披露/HR 信息永远不提交到公开仓库**：真实偏好只保存在本机被 `.gitignore` 忽略的 `data/preferences.json`；真实 `.env`、画像、HR 聊天、截图、日志、数据库、凭据同样禁止提交。
- **LLM 主导语义判断**：岗位方向匹配、回复意图和回复措辞由 LLM 结合注入的偏好上下文做语义判断，代码不按关键词硬编码“用户意图”。
- **确定性代码只做保守边界**：schema/类型校验、事实 grounding、敏感承诺/安全门控、授权与发送边界、未知结果不重放等既有保守逻辑保持不变。
- **默认中性安全**：没有本地偏好文件或字段缺失时，不内置任何 owner 偏好，按中性安全默认行为运行（保守转人工、不自动动作或既有安全默认）。

> 一句话：代码回答“怎么处理偏好”，本地文件回答“我的偏好是什么”。两者不能混在一起。

## 2. 公开仓库与本机配置边界

| 内容 | 位置 | 是否可以提交到公开仓库 |
| --- | --- | --- |
| 偏好加载器、schema 校验、提示词占位/通用说明 | 公开源码、`llm/` 等 | 可以（不得含真实取值） |
| 公开配置模板（仅虚构占位值） | `docs/job-agent_个人偏好自定义_配置模板.json` | 可以 |
| 本设计说明与操作文档 | `docs/job-agent_个人偏好自定义_设计说明.md` | 可以 |
| 合成回归测试（仅虚构值） | `tests/` | 可以 |
| 隐私 lint / 本地偏好校验脚本 | `scripts/check_public_privacy.py`、`scripts/check_local_preferences.py` | 可以 |
| CI 工作流与测试门禁接入 | `.github/workflows/`、`scripts/test_gate.py` | 可以 |
| 真实个人偏好值 | `data/preferences.json`（本机） | **禁止提交** |
| 环境变量与 API 凭据 | `.env`、`*.local.json` | **禁止提交**（`.env.example` 除外） |
| 真实用户画像与私有资料 | `llm/profile/*.local.json`、`llm/profile/private/**` | **禁止提交** |
| 真实 HR 聊天、真实问答、真实简历、截图、日志 | `data/**` 等本机目录 | **禁止提交** |
| 数据库文件 | `*.sqlite*` 及 `data/` 下产物 | **禁止提交** |

判断标准很简单：**只要一个值是“我本人的真实偏好/资料”，它就只属于本机，不属于 Git。**

## 3. 本地偏好文件与 schema

### 3.1 文件路径

- 本机真实偏好文件：`data/preferences.json`（由 `.gitignore` 的 `data/` 规则忽略，不得被 Git 跟踪）。
- 公开模板（仅虚构占位值）：`docs/job-agent_个人偏好自定义_配置模板.json`。

### 3.2 schema_version 1 结构与字段说明

```json
{
  "schema_version": 1,
  "role_preferences": {
    "priority": ["example_priority_role"],
    "avoid": ["example_avoid_role"],
    "notes": ["Free-text guidance for matching role directions."]
  },
  "reply_guidance": [
    "Free-text reply preference interpreted by the LLM."
  ],
  "sensitive_topics": [
    "example_sensitive_topic"
  ],
  "disclosure_note": "Optional free-text disclosure note."
}
```

字段语义：

- `schema_version`：整数，当前固定为 `1`。
- `role_preferences.priority`：字符串列表，本地自定义的优先岗位方向词或短语，供通用机制和 LLM 使用。公开代码不得内置真实用户的岗位偏好类别。
- `role_preferences.avoid`：字符串列表，本地自定义的回避岗位方向词或短语。
- `role_preferences.notes`：字符串列表，用自然语言补充说明岗位方向偏好，帮助 LLM 理解语义。
- `reply_guidance`：字符串列表，用户自定义的回复偏好，注入 LLM 决策上下文；由 LLM 做语义理解，公开代码不按关键词硬编码意图。
- `sensitive_topics`：字符串列表，用户希望始终转人工或先确认的主题词或说明。
- `disclosure_note`：可选字符串；配置后由 LLM 或既有披露机制使用，公开代码不硬编码真实披露文本。

### 3.3 缺失时的中性默认

- 本机没有 `data/preferences.json`：使用中性安全默认行为，不内置 owner 偏好。
- 文件存在但字段缺失：缺失字段按中性默认处理（例如无偏好列表即不额外加权/回避，无 `reply_guidance` 即不追加自定义回复偏好，无 `sensitive_topics` 即不增加额外敏感话题），其余已配置字段正常生效。
- 校验失败（类型错误、缺少 `schema_version`、版本不支持等）：拒绝注入偏好上下文，报告错误路径与字段，不猜测、不回退到任何真实偏好。

> 示例中的值 `example_priority_role`、`example_avoid_role`、`example_sensitive_topic` 以及英文说明句都是**纯虚构占位值**，仅用于展示结构。不要在其中填入自己的真实偏好后再提交。

## 4. 架构与数据流

```mermaid
flowchart TD
    A["本地 data/preferences.json（gitignored）"] --> B["通用 loader 读取并做 schema/类型校验"]
    B -->|"文件缺失/字段缺失"| Z["中性安全默认上下文"]
    B -->|"校验失败"| E["拒绝注入，报告字段路径，不输出真实值"]
    B -->|"校验通过且确认被忽略/未跟踪"| C["生成中性偏好上下文段落"]
    C --> D["注入 LLM hr_decision 决策上下文（模板仅占位）"]
    D --> F["LLM 输出结构化决策"]
    F --> G["确定性安全与发送边界：schema/事实 grounding/敏感承诺/授权/发送门控/unknown 不重放"]
    G --> H["按既有工作流执行或转人工/待审核"]
    Z --> D
```

关键点：

1. **校验与忽略检查**：loader 先校验 schema、类型和版本，再检查偏好文件是否处于被忽略且未被 Git 跟踪的状态。
2. **中性上下文生成**：只把泛化后的偏好上下文注入提示词，提示词模板本身只有占位符和通用说明，不出现任何真实取值。
3. **LLM 主导语义**：回复意图、岗位方向理解和话术由 LLM 判断；不再在确定性代码中新增关键词匹配表来猜测用户意图。
4. **确定性安全边界**：LLM 的结构化输出仍必须通过既有 schema、事实 grounding、敏感承诺、授权和发送安全门控；任何越界输出被拦截或转人工，不会因偏好配置而放宽发送安全边界。
5. **失败保守**：偏好读取/校验失败时宁可不注入偏好，也不回退到关键词硬编码或内置真实偏好。

## 5. 使用步骤

以下命令在仓库根目录执行（Windows PowerShell 或类 Unix shell 均可）。

### 5.1 复制公开模板到本地

```sh
mkdir -p data
cp docs/job-agent_个人偏好自定义_配置模板.json data/preferences.json
```

PowerShell：

```powershell
New-Item -ItemType Directory -Force data | Out-Null
Copy-Item docs\job-agent_个人偏好自定义_配置模板.json data\preferences.json
```

### 5.2 编辑本地文件

用任意文本编辑器打开 `data/preferences.json`，把虚构占位值替换成自己的真实偏好，保持 JSON 合法并保留 `"schema_version": 1`。只编辑本机 `data/preferences.json`，不要修改公开模板来放真实值。

### 5.3 校验本地偏好文件

```sh
python scripts/check_local_preferences.py --file data/preferences.json
```

预期行为：

- 校验通过：stdout 只输出 `ok` 及简要状态，退出码 0；不回显任何真实偏好值。
- 校验失败：stdout 输出错误路径与字段（例如某字段类型不符、`schema_version` 缺失或不受支持、文件未被忽略/已被跟踪），退出码非 0，同样不打印真实值。

### 5.4 运行公开仓库隐私 lint

```sh
python scripts/check_public_privacy.py --preferences-file data/preferences.json
```

预期行为：

- 检查 tracked/staged 路径是否命中 `.env*`（`.env.example` 除外）、`data/**`、`*.local.json`、`llm/profile/private/**`、`*.sqlite*`、日志/截图/密钥等黑名单；
- 若传入的本地偏好文件存在，扫描公开 tracked/staged 文本是否出现了其中的真实偏好值/敏感字段值；
- 输出只包含文件、字段和命中规则，不输出原值；
- 通过时退出码 0；命中时退出码非 0 并列出需要处理的位置。

无本地偏好文件时仍会执行路径检查，所以 CI 中也可以安全运行路径检查部分。

### 5.5 确认文件已被 gitignore

```sh
git check-ignore -v data/preferences.json
git status --short
```

预期：第一条命令输出类似 `.gitignore:9:data/	data/preferences.json` 的匹配规则；`git status --short` 中不出现 `data/preferences.json`。若 `git status` 能看到该文件，说明它被误跟踪或忽略规则被改动，请立即停止提交并检查 `.gitignore`。

### 5.6 常见错误与修复（示例）

| 现象 | 原因 | 修复 |
| --- | --- | --- |
| 校验报错缺少 `schema_version` 或版本不支持 | 手工删了字段或写了其它版本号 | 恢复 `"schema_version": 1`，参考公开模板结构 |
| 校验报字段类型错误 | 把列表写成了单个字符串，或把 `schema_version` 写成了字符串 | 按 schema 改为字符串数组/整数，例如 `"reply_guidance": ["..."]` |
| 校验报文件未被忽略或已被跟踪 | `.gitignore` 被改或曾执行过 `git add -f data/preferences.json` | 恢复 `data/` 忽略规则；如已跟踪则从索引移除并检查历史，不要直接推送 |
| lint 报公开文件中出现本地偏好值 | 不小心把真实偏好写进了代码、测试、文档或提示词 | 把公开文件改回通用逻辑/虚构占位值，重新运行 lint 与测试门禁 |
| 编辑后 JSON 无法解析 | 多了或少了逗号、引号不配对 | 用 JSON 校验工具或校验脚本定位行/字段，修复语法 |

## 6. 自定义开发新偏好维度

当需要新增一种偏好能力（例如新的结构化偏好字段）时，按固定流程在公开仓库实现通用机制，真实取值仍只写在本地文件：

1. **schema**：在公开 schema 中增加字段、类型说明与默认值语义，并保持 `schema_version` 兼容或按明确迁移策略递增。
2. **loader/校验**：更新通用 loader 与 `scripts/check_local_preferences.py`，支持新字段的类型校验、缺失默认与错误路径报告，确保不回显真实值。
3. **提示词占位/引用**：在 `llm/` 的提示词模板中增加占位符或通用说明，把新维度纳入注入的偏好上下文；模板中不得写死任何真实偏好。
4. **虚构合成回归测试**：在 `tests/` 中只用虚构占位值覆盖新字段的解析、缺失默认、非法输入、上下文注入和确定性安全门控。
5. **文档与模板**：更新本说明和公开配置模板（仍只用虚构占位值），补充字段语义与示例。
6. **CI 规则**：把新字段纳入本地值扫描/隐私 lint 与测试门禁，确保真实取值不会进入公开仓库。

禁止在代码、提示词、测试、文档或示例中写死真实偏好；owner 侧只需编辑本地 `data/preferences.json` 并运行第 5 节的校验命令即可使用新维度。

## 7. CI 与本地 Lint

- **CI 做什么**：运行公开仓库隐私 lint 的路径黑名单/忽略检查、运行测试门禁（含偏好机制的合成回归），不读取任何 secrets，也不接触本地真实偏好文件。
- **本地做什么**：除路径检查外，还使用本地 `data/preferences.json` 扫描公开 tracked/staged 文本是否泄漏真实偏好值/敏感字段值。只有本地知道真实取值。
- **为什么值扫描只能在本地**：CI 运行在公开仓库上下文中，拿不到也不应该拿到真实个人偏好；把真实值放进 CI 变量或仓库等于把隐私搬到云端和公开配置中，违反本机制边界。因此 CI 负责“路径和结构不出错”，本地负责“真实值没有泄漏进公开文件”。
- **测试门禁接入**：隐私 lint 接入 `scripts/test_gate.py`（strict 模式）和现有 CI；若 CI 未运行隐私 lint 或缺少工作流，应补最小工作流只跑隐私 lint 与测试门禁（不读取 secrets）。

本地验证建议在提交前依次运行：

```sh
python scripts/check_local_preferences.py --file data/preferences.json
python scripts/check_public_privacy.py --preferences-file data/preferences.json
python -m unittest discover -s tests -q
```

## 8. 安全、隐私、版本迁移与排查

### 安全与隐私

- 偏好上下文只影响语义判断，不放宽确定性安全边界：敏感承诺、事实 grounding、授权动作、发送前门控和 unknown 不重放仍然生效。
- `sensitive_topics` 命中时应转人工或先确认，不让 LLM 自动生成越界回复。
- 校验脚本、lint 输出和日志都不得打印真实偏好值；只报告文件、字段与规则。
- 一旦发现真实偏好进入公开文件或暂存区：立即停止提交，运行隐私 lint 定位，移除内容（必要时检查 Git 历史），再重新校验。

### 版本迁移

- 当前 schema 版本为 `1`。
- 未来不兼容变更递增 `schema_version` 并提供明确迁移说明；旧版本文件在校验时给出可操作错误，不静默猜测字段。
- 新增可选字段尽量保持向后兼容：缺失字段走中性默认，不需要用户立即修改本地文件。

### 排查清单

1. 先运行 `python scripts/check_local_preferences.py --file data/preferences.json`，确认 schema 与忽略状态。
2. 再运行 `python scripts/check_public_privacy.py --preferences-file data/preferences.json`，确认公开文件没有泄漏真实值。
3. 检查偏好是否被注入：确认本地文件存在、校验通过且被忽略；确认提示词模板仍是占位/通用说明。
4. 检查行为是否只是“语义没按偏好走”而非安全门控拦截：查看决策记录与审计，区分 LLM 判断与确定性门控拒绝。
5. 任何情况下都不要为了绕过校验或 lint 而把真实值写进公开仓库或 CI 配置。

## 9. 已知限制

- 偏好机制的语义效果依赖真实 LLM 与真实提示词版本；当前合成测试验证的是加载、校验、上下文注入和确定性安全门控，不代表真实 LLM 对所有个人偏好的理解质量已经验证。
- 真实 BOSS 手机上的端到端行为未因本机制单独做实机复验；本机制不改设备操作与发送协议。
- 本地隐私 lint 的值扫描只能发现“本地偏好文件中的确切取值/敏感字段值出现在公开 tracked/staged 文本”的情况，无法覆盖改写过、拆分过或未写入偏好文件的隐私内容；因此仍需遵守根目录 `AGENTS.md` 的公开仓库提交隐私检查。
- CI 不做真实值扫描，只做路径与结构检查；真实值泄漏防护依靠本地 lint 与提交前人工检查。
