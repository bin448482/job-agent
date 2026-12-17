# job-agent_画像初始化与增量补充_设计说明

- 日期：2026-12-11
- 状态：P0+P1 与 P2 独立命令版已离线实施（合成验证通过）；未实机验收，不构成真实画像/正式库操作结论
- 适用：换人后从零建立画像；运行期自动发现缺失事实并交由人工确认

## 1. 设计提出时的背景（2026-12-11）

设计提出时，`llm/profile/profile.local.json` 由使用者本人手工整理；项目已有画像合同、简历渲染、HR 追问待办和人工补充回写，但尚未形成"换人初始化 → 运行期发现 → 人工确认 → 回写 → 下次回复可用"的闭环。本文件后续章节记录方案和实施结果，当前状态见文末复核。

用户提出的两个需求：

1. 换一个人时，最好有一个初始化方法，例如从简历导入；
2. 定期的、在回复过程中自动补充画像事实。

### 1.1 现状盘点

| 能力 | 位置 | 实际形态 |
|---|---|---|
| 空画像初始化 | `doctor/fixer.py` 的 `fix_unread_templates` | `doctor fix --workflow unread-messages` 从 `profile.example.json` 复制一份 `facts=[]` 的 `profile.local.json`，不覆盖已有文件 |
| 画像合同 | `llm/schemas.py` 的 `Profile` / `ProfileFact` | `identity.disclosure`、`keeps_contact`、`new_job_greeting`、`salary_floor_k`、`facts[].handling/section/order` |
| 简历访谈与导入 | `skills/resume-interview/SKILL.md` | 对话创建、已有简历、外部资料三个入口；整理候选事实、人工确认、写画像、生成 ResumeData JSON / HTML。它是 **agent 指令**，不是可执行 CLI |
| 简历渲染 | `llm/resume_html.py` | 纯函数 `render_resume_html(profile, template=...)`；由 `python -m cli profile render` 调用并写出派生 HTML/JSON |
| 画像与 ResumeData 互转 | `llm/resume_data.py` | `resume_data_from_profile`、`apply_resume_data`、`diff_resume_data`、`supplement_questions`；只投影 `answerable` 且非指针事实 |
| HR 追问记录 | `workflows/boss/hr_decision.py`、`workflows/records.py` | 模型发现缺事实时把 `missing_fact_keys` 写入 `hr_followup` 待办 |
| 增量补充 | `cli/commands/inbox.py` 的 `_supplement` | `inbox supplement` 导出问题；`--answers-file` 回写画像（备份、原子写、revision+1、confirmed→answerable、未确认→needs_human、重生成 canonical JSON） |
| 多画像 | `cli/commands/unread_messages.py`、`unread_reply.py` | 已支持 `--profile`，缺省仍使用 `llm/profile/profile.local.json` |

### 1.2 实施前缺口与当前状态

1. **实施前换人没有初始化入口。** 设计起点只有"空模板"和"agent 按 skill 手工整理"两条路；当前已提供 `profile init`，并由 `profile import` 从约定 Markdown/文本生成候选事实。
2. **身份类配置需要明确确认。** `profile init` 可通过参数设置 `identity.disclosure`、`new_job_greeting`、`keeps_contact`、`salary_floor_k`；更新现有画像仍遵循 skill 的单独确认边界。
3. **增量补充仍为显式人工流程。** `inbox supplement` 不会在回复后自动运行，也没有内置定期任务；`profile pending` 汇总现有待办，不自动生成事实。
4. **画像与业务库隔离仍由使用者安排。** 工作流已支持 `--profile`，未读入口支持 `--db`；不同画像共用同一业务库仍可能混合会话事实，建议每人独立业务库。
5. **自动补充范围受限。** P2 `profile extract` 可从人工已核验答复生成待确认候选；不会把模型草稿或自动回复直接沉淀为可答事实，候选需显式确认。

### 1.3 设计结论

- **初始化**：新增 `profile` CLI，负责校验、候选生成、确认写回和渲染；当前已离线实现 `init/import/apply/render/pending/extract`。“从简历提取语义”仍优先由 `resume-interview` skill / agent 完成，CLI 只做确定性处理。
- **增量**：自动发现（汇总 `missing_fact_keys`）→ 人工确认 → 写回；不自动把聊天内容标成可答事实。
- **定期**：外部 cron / Orca automation 只运行只读 `profile pending`；项目内不引入守护进程、调度引擎或新表。

## 2. 目标与非目标

### 2.1 目标

- 新用户在同一台机器上，用纯文本 / Markdown 简历或对话整理结果，建立一份通过 `Profile` 校验的画像。
- 运行期自动汇总缺失事实，生成可直接填写的确认模板，减少手工 `inbox list/show` 查找。
- 所有写回仍经过人工确认，保留现有备份、原子写、revision 和隐私边界。
- 支持指定画像路径，使多个使用者可以在同一仓库下使用不同画像文件。

### 2.2 非目标

- 不自动从聊天、模型输出或招聘方消息中生成 `answerable` 事实。
- 不引入调度器、后台进程、新数据库表或跨主机服务。
- 首版不解析 PDF / DOCX；扫描版 PDF 不做 OCR。
- 不做多租户服务端、账号体系或远程画像同步。
- 不改变现有发送、删除、授权和实机验收合同。

## 3. 设计原则与现有约束

| 原则 | 落地方式 |
|---|---|
| 画像唯一事实源 | `profile.local.json` 是长期事实源；ResumeData JSON 和 HTML 都是派生副本，不反向成为事实 |
| 确认后可用 | 新事实默认 `needs_human`；只有明确列出的 ID 才转 `answerable`，并记录 `source=human_confirmed`、`verified_at` |
| 不猜数字 | 导入解析不判断数字真实性；数字仍需用户在确认环节逐项核对 |
| 幂等与可恢复 | 写前备份，备份必须被 Git 忽略；原子替换；派生 JSON 写入失败时恢复画像 |
| 隐私边界 | 联系方式不得进入 `facts`；候选、答案、HTML 只写本机忽略目录；stdout 不输出事实正文 |
| 不新增业务表 | 复用现有画像文件、`hr_followup` 与 `records` 查询；不新增数据库结构 |
| 最小改动 | 复用 `apply_resume_data`、`resume_data_from_profile`、`render_resume_html`、`supplement_questions` |

## 4. 总体架构

### 4.1 组件

| 组件 | 职责 |
|---|---|
| `cli/commands/profile.py` | `profile init/import/apply/render/pending/extract` 子命令；只做参数校验、调用纯函数、输出单行 JSON |
| `cli/commands/_profile_store.py`（建议） | 从 `inbox.py` 抽出共享的备份、原子写、Git 忽略检查；`inbox` 与 `profile` 共用，避免复制 |
| `llm/resume_import.py`（建议） | 纯函数：Markdown / 文本 → 候选 `ResumeData`；不调用模型、不写文件 |
| `llm/profile_extract.py` + `prompts/profile_extract/system.md` | P2 运行时抽取适配器：仅从人工已核验答复原文抽取待确认候选，数字溯源与去重后交 CLI 台账/快照管理 |
| `llm/resume_data.py` | 现有确认、差异、写回语义保持不变 |
| `llm/resume_html.py` | 现有渲染函数不变 |
| `skills/resume-interview` | 复杂简历的语义提取入口；产出候选 ResumeData JSON 后交给 `profile apply` |
| 未读工作流 | 继续记录 `missing_fact_keys`；批次结束只给计数和提示，不自动写画像 |

### 4.2 初始化数据流

```text
简历/笔记（Markdown/文本）
        │
        ├── 复杂版式：resume-interview skill / agent 提取
        │        └── 候选 ResumeData JSON（全部 needs_human）
        │
        └── 约定的 Markdown 标题合同：profile import 确定性解析
                 └── 候选 ResumeData JSON（全部 needs_human）
                          │
                          ▼
              profile apply --candidates ... --confirm-ids ...
                          │
                          ├── 备份 profile.local.json（Git 忽略）
                          ├── 原子写 profile.local.json（revision+1）
                          ├── 原子写 data/resume/<stem>-resume.json
                          └── 失败时恢复画像
                          │
                          ▼
              profile render --template default|timeline|modern
                          └── data/resume/<stem>-resume-<template>.html
```

### 4.3 增量数据流

```text
未读工作流回复
   └── HR 追问缺失事实 → hr_decision.missing_fact_keys
            └── hr_followup 待办（现有）
                     │
                     ▼
        profile pending（只读汇总、去重、跳过已可答）
                     │
                     ├── 问题清单（stdout / JSON）
                     └── answers-template.json（本机忽略目录）
                     │
                     ▼
        用户逐项填写并确认
                     │
                     ▼
        inbox supplement --answers-file ...（既有回写，不复制第二份）
                     │
                     ▼
        下一次未读批次可引用新的 answerable 事实
```

### 4.4 定期发现

- 项目不内建定时器。可由外部 cron、Windows 计划任务或 Orca automation 定期运行：
  `python -m cli profile pending --format json --out data/profile/pending-<date>.json`
- 该命令只读数据库和画像，不写业务记录、不发送、不操作设备、不调用模型。
- 如果没有任何待补事实，返回 `status=completed`、`questions=0`，不产生副作用。

## 5. CLI 合同

### 5.0 通用约定

- 新增命令组：`python -m cli profile <subcommand>`。
- 所有命令输出单行 JSON；退出码沿用现有约定：0 完成，1 运行时/写盘失败，2 参数或画像校验失败。
- 画像路径解析：默认 `Path.cwd()/llm/profile/profile.local.json`；`--profile` 可为相对或绝对路径；必须位于仓库内且受 Git 忽略保护，否则预检按 `profile_privacy_invalid` 拒绝。
- 命令不得把事实正文、联系方式、答案文本或真实姓名写入 stdout；只输出计数、稳定 ID、相对路径和稳定错误码。
- 候选与答案文件只能写到本机忽略目录（建议 `data/profile/`、`data/resume/`）；写入前用 `git check-ignore` 确认。

### 5.1 `profile init`

```text
python -m cli profile init [--profile PATH] [--disclosure TEXT] [--greeting TEXT]
                           [--keeps-contact | --no-keeps-contact]
                           [--salary-floor-k N]
```

行为：

- 从 `llm/profile/profile.example.json` 读取结构，生成 `facts=[]` 的新画像。
- `--disclosure` 覆盖身份披露文本；未提供时使用模板默认值。
- `--greeting` 设置 `new_job_greeting`；未提供时移除模板中的虚构示例字段，不把示例招呼写入新画像。
- `--keeps-contact` / `--no-keeps-contact` 设置布尔值；默认 `false`。
- `--salary-floor-k` 必须是正整数（单位千）；未提供时为未设置。
- 目标文件已存在时返回 `profile_exists`，不覆盖、不自动备份；需要重建时由用户先显式移走旧文件或改用新路径。首版不提供 `--force`。
- 写入前用 `Profile.model_validate` 校验完整文档；失败返回 `profile_invalid`，不留下半成品（写盘失败返回 `profile_write_failed`）。

### 5.2 `profile import`

```text
python -m cli profile import --from FILE [--format auto|markdown|resume-json]
                             [--profile PATH] [--out PATH]
```

行为：

- `--format auto` 按扩展名判断：`.json` 走 `ResumeData` 严格校验，其余按 Markdown / 文本解析。
- 输出候选 `ResumeData`：所有条目 `needs_human`，不带 `source`、`verified_at`。
- 默认输出到 `data/profile/import-<timestamp>.json`；`--out` 指定时同样要求在忽略目录内。
- 如果提供 `--profile`，只用于统计与现有画像的 ID 冲突、已可答重复，不自动合并。
- stdout 只给：条目数、板块分布、疑似重复数、输出相对路径；不输出正文。
- 解析或校验失败返回 `profile_import_invalid`，不写文件。

#### 5.2.1 Markdown 标题合同

首版只保证按以下标题识别板块；未识别标题归入 `other` 并计数。

| 标题关键词 | section |
|---|---|
| 目标、简介、摘要、求职意向 | `summary` |
| 教育、学历、学校 | `education` |
| 工作、经历、实习、任职 | `experience` |
| 项目、作品 | `project` |
| 技能、能力、技术栈 | `skill` |
| 奖项、荣誉、证书、认证 | `award` |
| 其他 | `other` |

解析规则：

- `#`/`##`/`###` 标题切换当前板块；第一个标题前的文本归 `other`。
- `- `、`* ` 列表项各生成一条事实；换行缩进续行并入同一条。
- 空行分隔的普通段落各生成一条事实。
- `topic` 取该条首行前 120 字符；`text` 上限 2000 字符；总条目上限 500。
- `order` 为板块内出现顺序，从 0 开始。
- `id` 使用 `imp_<sha256(section + "\x1f" + text)[:12]>`，同文本重复导入保持稳定；碰撞时追加 `_2`、`_3`。
- 联系方式校验复用 `ResumeEntry`；含手机号/邮箱的条目直接拒绝，不静默清洗。

示例（虚构）：

```markdown
# 求职目标
后端开发，关注服务稳定性。

## 工作经历
- 示例公司甲（2021-2024）：负责订单服务，参与缓存改造。
- 示例公司乙（2024-2026）：负责支付对账。

## 项目
- 示例项目乙：处理效率约提高 20%（数字待本人确认）。
```

#### 5.2.2 ResumeData JSON

- 输入必须是 `ResumeData` 严格合同：`schema_version=1`、`revision>=0`、`entries<=500`、唯一 ID、非空 topic/text、无联系方式。
- 适合 `resume-interview` skill 或 agent 从复杂简历提取后产出。
- `profile import`/`apply` 在边界处剥离条目里已知的权限类字段 `handling/source/verified_at/source_revision` 并忽略其取值（候选不授予可答权限，权限只由 `apply` 的显式确认决定），剥离数计入结果；`ResumeData` 本体仍是严格合同，其余未知字段按 `profile_import_invalid` 拒绝、不写文件。正式演进新字段须改合同/升版，不靠吞字段。

### 5.3 `profile apply`

```text
python -m cli profile apply --candidates FILE [--confirm-ids id1,id2 | --confirm-all] [--profile PATH] [--resume-json PATH]
```

行为：

- `--candidates`：以当前画像的 `resume_data_from_profile` 为旧快照，候选文件为新快照；`--confirm-ids` 中的 ID 转 `answerable`，其余 `needs_human`；`--confirm-all` 是显式全选，不做数字逐项门槛，结果带 `notice="数字/日期需自行核对"`。
- 待补答案不复制第二份回写逻辑：`profile pending` 生成的 answers 模板仍经既有 `inbox supplement --answers-file` 回写（allowed 键、备份、原子写、revision 语义不变）。
- 旧快照存在、新快照移除的 ID 退役为 `internal_only`，保留原 topic/text；新增 ID 追加；同 ID 更新保留 ID。
- 写入前备份到同目录 `<stem>.<timestamp>.local.json`，并确认备份被 Git 忽略；否则返回 `profile_backup_not_ignored`。
- 原子写画像与 canonical JSON；JSON 失败时恢复画像；任何失败都不留下半写状态。
- revision 只会加一；返回 `applied`、`confirmed`、`needs_human`、`retired` 计数。
- 未知 `fact_id` 返回 `profile_confirm_unknown_id`，整批不写入。

### 5.4 `profile render`

```text
python -m cli profile render [--profile PATH] [--template default|timeline|modern] [--out DIR]
```

行为：

- 读取并校验画像，调用 `render_resume_html(profile, template=...)`。
- 默认写 `data/resume/<stem>-resume-<template>.html`，同时生成 canonical `data/resume/<stem>-resume.json`。
- `<stem>` 由画像文件名去掉 `.local` 得到，不使用身份字段猜姓名。
- 输出相对路径和绝对路径，并带 `notice="HTML 为派生展示，不是画像事实源"`。
- 未知模板返回 `resume_template_unknown`，不静默回退。

### 5.5 `profile pending`

```text
python -m cli profile pending [--db PATH] [--item ITEM] [--profile PATH] [--out FILE] [--format text|json]
```

行为：

- 只读打开既有业务库；`--db` 缺省使用 `.env` 的 `DB_PATH`。
- 复用既有 `inbox._supplement_questions`（pending 遍历与 `supplement_questions` 已实现），不再重写一遍 DB 扫描；仅在其结果上做跨会话按 `fact_id` 去重，并跳过已可答键（helper 已过滤）。
- 填写后经既有 `inbox supplement --answers-file` 回写，不在 `profile` 中复制答案校验与写盘逻辑。
- `--out` 写出 answers 模板（默认 `data/profile/pending-<timestamp>.json`），每条含 `fact_id`、`question`、`section`、`text` 空串、`confirmed=false`。
- 无待补事实时返回 `questions=0`，退出 0。
- 不写业务记录、不关闭待办、不发送、不操作设备、不调用模型。

### 5.6 多画像

```text
python -m cli workflow unread-messages --profile PATH ...
python -m cli workflow unread-reply --profile PATH ...
python -m cli workflow new-jobs --profile PATH ...
python -m cli inbox show ITEM --profile PATH
python -m cli doctor check --workflow unread-messages --profile PATH
python -m cli doctor fix --workflow unread-messages --profile PATH
```

- `doctor check/fix --profile` 复用既有 `DoctorSettings.workflow_profile_path` 穿线到共享预检/模板初始化；缺省仍用默认画像。

- 缺省路径保持 `llm/profile/profile.local.json`，现有单画像用法不变。
- 相对路径按当前工作目录解析；解析后必须位于仓库根内，并受 `.gitignore` 保护，否则预检阻断。
- 每个使用者建议独立业务库：未读入口已支持 `--db`；`new-jobs` 目前不支持 `--db`，多人共用时需分别运行在不同工作目录或后续再评估，不在本设计内扩大范围。
- 检查点文件按业务库派生；不同业务库天然隔离，不同画像共用同一业务库会导致会话事实混在一起，报告中明确提示。

### 5.7 `profile extract`（P2，已确认边界）

```text
python -m cli profile extract [--db PATH] [--profile PATH] [--limit N]
                              [--out data/profile/candidates-extract.json]
                              [--ledger data/profile/extracted-ledger.json]
```

- 独立命令定期运行（手动/外部定时/agent），不耦合回复路径；处理失败不影响已完成的回复。
- 来源仅限**人工**已核验答复：库中存在 `hr_followup_reply` 已发送决定（`performed`）且出站标记 `new_outbound_verified` 的文本出站；未读模型草稿、等待话术与固定句不作来源。问题上下文取同会话此前最新入站。
- 运行时 LLM 受限提示词（`profile_extract_v1`）只从答复原文抽取，最多 3 条/答复；数字必须在答复原文出现，重复文本丢弃；模型错误不写台账（下次可重试），结果为 `partial`、退出码 1。
- 台账（忽略目录 JSON，按出站键+内容哈希）保证同一答复只抽取一次；输出是**完整候选快照**（当前 canonical 条目 + 未应用队列 + 本次新条目，`ext_` 稳定 ID），因此可直接 `profile apply --candidates <快照> --confirm-ids <保留的 canonical ID…>,<选中的 ext ID…>`；未确认的 ext 条目保持 `needs_human`，绝不自动成为可答事实。
- 只读业务库、不发送、不操作设备、不写画像；stdout 只给计数与相对路径。

## 6. 批次结束提示（P1）

- 未读批次结果 JSON 新增脱敏计数：`pending_fact_questions`（本批次决定中出现的唯一 `missing_fact_keys` 数，不含问题文本）。
- 批次结束时 stderr 提示：`有 N 条待补事实，运行 python -m cli profile pending 查看`。
- 不自动写画像、不自动生成答案、不额外调用模型、不改变任何动作授权。
- 计数只来自本批次决定，不额外扫描数据库；跨批次去重由 `profile pending` 完成。

## 7. 文件与接口影响

| 文件 | 变更 | 风险 |
|---|---|---|
| `cli/main.py` | 新增 `profile` 子命令组；为工作流与 `inbox show` 增加 `--profile` | 参数冲突需回归 |
| `cli/commands/profile.py` | 新增命令处理 | 新增文件，需同步 `cli/commands/AGENTS.md` |
| `cli/commands/_profile_store.py` | 抽出备份/原子写/Git 忽略检查 | 需保持 `inbox supplement` 行为不变 |
| `cli/commands/inbox.py` | 复用共享写盘 helper；`show` 支持 `--profile` | 现有 34+ 测试需通过 |
| `cli/commands/unread_messages.py` | 解析 `--profile` | 预检路径与默认值不变 |
| `cli/commands/unread_reply.py` | 解析 `--profile` | 同上 |
| `cli/commands/new_jobs.py` | 解析 `--profile`；缺失/非法仍回退默认招呼 | 不影响不传参的旧行为 |
| `llm/resume_import.py` | 新增 Markdown/文本 → 候选 `ResumeData` 纯函数 | 解析边界需测试 |
| `workflows/boss/unread_graph.py` 或 CLI 结果层 | 增加 `pending_fact_questions` 计数 | 只读计数，不改变业务 |
| `docs/AGENTS.md`、根 `AGENTS.md` | 登记本文 | 索引必须同步 |
| `cli/AGENTS.md`、`cli/commands/AGENTS.md`、`llm/AGENTS.md` | 登记新命令/新模块 | 模块文档必须同步 |
| `tests/test_cli/test_profile.py`、`tests/test_llm_resume_import.py` | 新增合成测试 | 只用虚构数据 |

## 8. 错误码

| 错误码 | 含义 | 退出码 |
|---|---|---|
| `profile_exists` | `init` 目标已存在 | 2 |
| `profile_invalid` | 画像未通过 `Profile` 校验 | 2 |
| `profile_missing` | 画像文件不存在 | 2 |
| `profile_privacy_invalid` | 画像未被忽略或位于仓库外 | 2 |
| `profile_import_invalid` | 导入文件解析或合同校验失败 | 2 |
| `profile_out_not_ignored` | 候选/答案输出路径未被 Git 忽略 | 2 |
| `profile_confirm_unknown_id` | `confirm-ids` 含模板外 ID | 2 |
| `profile_backup_not_ignored` | 备份路径未被忽略 | 1 |
| `profile_write_failed` | 写盘或恢复失败 | 1 |
| `resume_template_unknown` | 未知渲染模板 | 2 |
| `database_unavailable` | `pending` 无法打开既有业务库 | 1 |
| `questions=0` | 没有待补事实（不是错误） | 0 |

## 9. 隐私与安全

- 真实画像、候选文件、答案文件、HTML 只写本机忽略目录；测试只用 `tests/testdata/` 的虚构数据。
- 候选文件和答案模板可能含真实经历，stdout 不输出正文；仅 `inbox show` 保留既有正文例外。
- `Profile` / `ResumeEntry` 继续拒绝联系方式进入事实；导入不做"清洗后放行"。
- 备份文件命名沿用现有 `*.local.json` 规则，并先做 Git 忽略检查。
- `--confirm-all` 不额外增加数字审批门槛，但报告必须提示数字/日期需人工核对；这是文档提示，不改变用户显式确认的语义。
- 不把模型输出直接写入 `answerable`；自动发现只产生候选与待确认项。

## 10. 验收

### 10.1 自动检查

- `python -m unittest tests.test_llm_resume_import -v`
  - 标题映射、列表/段落、order、稳定 ID、重复文本、联系方式拒绝、500 条上限、空文件。
- `python -m unittest tests.test_cli.test_profile -v`
  - `init` 不覆盖已有文件、字段校验、非法底线；
  - `import` 两种格式、输出路径忽略检查、正文不进 stdout；
  - `apply` 确认/未确认、未知 ID、退役、revision 加一、备份失败恢复；
  - `pending` 去重、跳过已可答、无待办退出 0、只读；
  - `render` 三种模板、未知模板拒绝；
  - `--profile` 路由与仓库外拒绝。
- `python -m unittest discover -s tests -v` 全量回归。

### 10.2 手工验收（合成数据）

1. 在临时目录按 Markdown 合同写一份虚构简历；
2. `profile init` 建空画像；
3. `profile import` 生成候选；
4. 审核候选，`profile apply --confirm-ids` 写入；
5. `profile render` 生成 HTML 与 JSON；
6. `doctor check --json --workflow unread-messages --profile <path>`（自定义画像时）确认预检通过；默认画像可省略 `--profile`；
7. 用假 transport 跑一次未读图，确认事实被引用且未确认事实不进入回复；
8. 构造 pending followup，`profile pending` 导出问题并回写。

以上均不操作真实手机、不连接正式业务库、不读取真实画像、不调用真实模型；不构成实机验收。

## 11. 分阶段

| 阶段 | 范围 | 依赖 | 验收 |
|---|---|---|---|
| P0 | `profile init/import/apply/render`；工作流 `--profile`；共享写盘 helper | 现有 `resume_data`、`resume_html`、`preflight` | 单测 + 合成端到端 |
| P1 | `profile pending`；未读批次 `pending_fact_questions` 计数与 stderr 提示 | P0、现有 `hr_followup` | 单测 + 合成库 |
| P2（已实施独立命令版） | `profile extract` 从人工已核验答复抽取待确认候选进入完整快照队列；不自动写可答、不耦合回复路径 | `llm/profile_extract.py`、台账、数字溯源过滤 | 合成测试通过（仅人工来源、只抽一次、错误不标记）；未实机/真实模型验证 |

## 12. 风险与替代方案

| 风险 | 影响 | 应对 |
|---|---|---|
| 确定性 Markdown 解析能力有限 | 任意版式简历提取不完整 | 复杂简历优先走 `resume-interview` skill / agent 产出 ResumeData JSON；Markdown 解析只承诺标题合同 |
| `--confirm-all` 把带数字事实一次标为可答 | 未经逐项核对 | 报告中提示数字/日期风险；不增加隐藏审批门槛，由用户决定 |
| 多画像共用同一业务库 | 会话事实混合 | 文档要求每人独立 `--db`；启动报告提示不含业务数据 |
| 外部调度未提供 | "定期"依赖用户环境 | 只提供只读命令；由 cron / 计划任务 / Orca automation 调用 |
| 自动发现只覆盖模型声明的键 | 静默缺口 | `profile pending` 明确显示来源为 `missing_fact_keys`；不宣称完整 |
| 抽出共享写盘 helper 影响 `inbox supplement` | 现有行为回归 | 先补/复用现有测试，保持备份命名、错误码和原子写语义不变 |

## 13. 已确认决策（2026-12-11）

1. CLI 名称用 `profile`。
2. `profile init` 纯参数式，不做交互问答；交互式访谈仍由 `resume-interview` skill 承担。
3. 导入同时接受标题合同 Markdown 与 ResumeData JSON。
4. 多画像与业务库隔离为文档建议（每人独立 `--db`），不做硬拦截。
5. `pending_fact_questions` 同时放入结果 JSON 并在 stderr 给出提示命令。
6. HTML 渲染为独立 `profile render` 命令，不并入 `apply`。
7. 不重复造车：待补答案继续经既有 `inbox supplement --answers-file` 回写；`profile pending` 复用既有问题生成；`init` 与 `doctor fix` 同源模板；写盘与渲染复用既有 helper/纯函数。
8. 候选 JSON 边界容错：仅剥离已知权限字段（`handling/source/verified_at/source_revision`）并忽略取值，其余未知字段严格拒绝；合同演进走改 schema/升版。

## 14. 换人操作清单（设计目标）

1. 准备新画像路径，例如 `llm/profile/<name>.local.json`。
2. `python -m cli profile init --profile <path> --disclosure "..." --greeting "..." --salary-floor-k N`。
3. 准备简历 Markdown，或让 agent 按 `resume-interview` skill 生成候选 ResumeData JSON。
4. `python -m cli profile import --from <file> --profile <path>`。
5. 审核候选，`python -m cli profile apply --candidates <file> --confirm-ids <ids> --profile <path>`；数字和日期逐项核对。
6. `python -m cli profile render --profile <path> --template modern`。
7. `python -m cli doctor check --json` 确认预检通过。
8. 运行未读批次：`python -m cli workflow unread-messages --serial <serial> --profile <path> --db <per-person-db>`。
9. 批次后运行 `python -m cli profile pending --db <per-person-db> --out data/profile/pending.json`，填写 `confirmed=true` 后经既有 `python -m cli inbox supplement --answers-file data/profile/pending.json --profile <path>` 回写。

## 15. 实施记录（2026-12-11）

- 新增 `llm/resume_import.py`（标题合同 Markdown → 全待确认候选 `ResumeData`，复杂简历仍由 skill/agent 产出 ResumeData JSON）与 `cli/commands/profile.py`（`init/import/apply/render/pending` 纯本地薄封装）。
- 复用既有机制而不复制：模板同源 `profile.example.json`、确认写回复用 `apply_resume_data` 与共享 `_profile_store`（由 `inbox supplement` 抽出）、渲染复用 `render_resume_html`、待补复用 `_supplement_questions`，答案仍经既有 `inbox supplement --answers-file`。
- `new-jobs`/`unread-messages`/`unread-reply`/`inbox show` 支持 `--profile`；`unread-messages` 结果带 `pending_fact_questions` 并在批次结束时向 stderr 提示 `profile pending`。
- 合成验证：`tests.test_llm_resume_import` 6 项、`tests.test_cli.test_profile` 9 项通过；CLI 相关（`test_main`/`test_workflow`/`test_profile`/`test_llm_resume_html`）138 项、`test_workflows` 159 项通过。未操作真实手机、真实画像、正式业务库或真实模型；未实机验收。
- P2（2026-12-11）：新增 `profile extract` 独立命令与 `llm/profile_extract.py`/`prompts/profile_extract/system.md`（`profile_extract_v1`）——仅人工已核验答复为来源、LLM 结构化抽取、数字溯源与去重、台账只抽一次、输出完整候选快照（canonical+队列+`ext_` 新条目）；候选仍须经 `profile apply` 显式确认，错误不标记台账。`tests.test_llm_profile_extract` 3 项与 `test_profile` 抽取场景通过；未操作真实模型/设备/正式库，未实机验收。
- 收尾补强（2026-12-11）：`doctor check/fix --profile` 已打通既有 `workflow_profile_path`；`apply --confirm-all` 与 `render` 结果带提示 `notice`（不新增数字门槛）；候选边界仅剥离已知权限字段并忽略取值、其余未知字段严格拒绝；补测非法薪资底线、仓库外路径、输出未忽略、退役、`--confirm-all` 提示与写盘回滚，以及图运行时待补事实集合。全量回归中既有回放语料 1 项失败与本次无关（见 `tests/AGENTS.md` 既有记录），`doctor` 既有调用断言已同步新参数。

## 当前代码复核（2026-12-17）

- P0、P1 与 P2 独立 `profile extract` 命令仍为离线合成实现；候选必须经显式 `profile apply` 确认后才进入 `answerable`，`profile render` 只生成派生 HTML/JSON。
- 当前验证：`python -m unittest tests.test_cli.test_profile -v` 14 个方法通过，覆盖初始化、导入、确认写回、渲染、待补去重、人工答复抽取与失败不记台账；`python -m unittest tests.test_llm_resume_import -v` 6 个方法通过。未实机、未读取真实画像或正式业务库、未调用真实模型。
