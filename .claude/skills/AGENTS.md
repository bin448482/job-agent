# skills/ 目录指南

项目 skill 管理目录。

## 目录结构

- `job-agent-onboarding/`：零背景新用户首次使用与实机运行引导 skill；`SKILL.md` 为入口，含纯问候入口、环境前置（ADB 安装/`ADB_PATH`、开发者选项与 USB 调试、ADBKeyBoard 安装与 `adb.ime` 只读核验、不要求设为默认输入法）、体检结果映射、`adb devices -l` 分支、选项前置、停止/unknown 正向路径、人工回复/交互后主动询问是否更新 profile（`inbox reply` 人工回复、HR 追问/缺失事实与 `inbox supplement`、`auto run` 审核项交互、Inbox 待办处理、普通对话事实补充/更正；`inbox reply` 不写 profile、候选回显、用户明确确认后才 `profile apply --confirm-ids`、拒绝不更新且不反复追问、询问不是启动审批）、跨 skill 回路与 6 行汇报模板，与 [docs/job-agent_新用户引导_说明.md](../docs/job-agent_新用户引导_说明.md) 同一套语义。
- `job-agent-quick-reference/SKILL.md`：面向已入门/维护者的正式 CLI 速查；文首声明零背景先走 `job-agent-onboarding` 并给白话导航（含环境前置 ADB 安装/`ADB_PATH`、开发者选项与 USB 调试、ADBKeyBoard 安装与 `adb.ime`），内部真机现场观察通知只留在维护验收子节；含 `inbox reply` 不写 profile、`profile extract` 只生成待确认候选、`profile apply --confirm-ids` 显式确认与交互后（`inbox reply`、HR 追问/缺失事实、`auto run` 审核项交互、Inbox 待办处理、普通对话事实补充/更正）的主动询问闭环；验收口径统一为确定性验收门禁、真机运行只作现场观察。
- `job-agent-quick-reference/references/`：doctor、BOSS action、数据库和开发验证约定的按需参考。
- `job-agent-quick-reference/scripts/doctor.py`：只委派正式 CLI 的 doctor 兼容包装器；不得扩展为工作流或设备 API 入口。
- `resume-interview/`：简历三入口访谈、canonical ResumeData JSON 交换层、更新/追加、HR 追问补充闭环、事实确认、交互后主动询问是否沉淀进 profile（`inbox reply`、HR 追问/缺失事实、`auto run` 审核项交互、Inbox 待办处理、普通对话事实补充/更正；`profile extract`/`inbox supplement` 候选→完整回显→用户明确确认→`profile apply --confirm-ids`，拒绝保持不变且不反复追问）与本机画像沉淀 skill；含零背景空画像支线（一问一答问清最小配置→init→render/预检说明可答计数→回 onboarding 复检），`SKILL.md` 为入口，`references/sources.md` 为外部 skill 可用性结论，`references/vendor/offer-toolkit/` 为 MIT 许可的第三方模板参考包（只读、不写画像），`AGENTS.md` / `CLAUDE.md` 为目录索引与转引。
- `job-supervisor/`：岗位样本需求频率、画像差距和简历调整方向分析；通过正式 `python -m cli market analyze` 使用，细则见 `references/market-rubric.md`。报告同时输出 Markdown 与 HTML，HTML 默认使用 `--html-style default`（程序模板确定性生成，不调用页面模型）：CLI 直接写出并返回 `report_html`，`html_brief`/`html_target` 为 null；仅当用户明确要求外部 agent 或 CLI 调模型时才用 `--html-style agent`（agent 按统计摘要和 `llm/prompts/market_html/system.md` 生成、CLI 校验，invalid 修一次后改用默认模板）或 `--html-style model`。HTML 摘要提供标签释义、展示字段和组合洞察，第 2 节必须用文字解释组合并将其他组合折叠；2026-12-16 起提示词与程序模板统一为暖米色编辑部风格视觉系统（sticky 导航、封面两栏与数据卡、衬线标题、纸面面板、内联图表、深色页脚），第 4 节无数据的薪资/级别/领域子块整块省略、不写占位说明。`SKILL.md` 顶部有硬边界：即使调用者确认或要求，也不联系 HR、不发送简历、不打开招聘 App、不操作设备，“确认”不授权发送或设备操作，需要发送时改用独立 BOSS 工作流；快速开始先给前置清单（已确认画像、样本门槛 0/2–19 不足与 1 条单 JD 与 20+ 市场分析、有效 LLM 配置与数据库路径，不满足给去向）与最小可跑命令再加筛选，并说明建议补事实后经 resume-interview 确认再 `--refresh-profile-map` 复跑；快速开始同时说明岗位抽取需要 `.env` 中有效的 LLM 配置和数据库路径；说明抽取成功/失败数（`failed_jobs`）与错误码（含具体样本说明示例，无失败时写 `failed_jobs=0` 或错误码为空）、失败保留语料分母且不得只用成功样本作分母、画像缺失先经 resume-interview 建立确认、画像映射独立刷新和对话隐私（不展开/不粘贴/不提供原文，完整报告只留 `data/reports/`）边界；不操作设备、不发送、不写画像。
- `index.json`：skill 索引（自动生成）。
- `AGENTS.md`：本目录管理指南。

身份披露约定：`resume-interview` 对话示例与回复披露使用“我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通。项目实现：https://github.com/bin448482/job-agent”；`job-agent-onboarding` 与 `job-agent-quick-reference` 对固定招呼的说明明确独立开发、非 BOSS 官方功能并附个人主页 `www.miidea.top`（不含 GitHub 项目链接；项目实现链接仅保留在 HR 回复后的披露句）。修改 `skills/` 源后必须运行同步脚本并保持三处副本一致。

## 管理规则

1. **主目录 `skills/`（唯一真源）**：所有 skill 源文件存放地，使用目录形式 `<name>/SKILL.md`。
2. **`.claude/skills/`**：Claude agent 使用的镜像，从 `skills/` 同步。
3. **`.agents/skills/`**：Codex agent 使用的镜像，从 `skills/` 同步。
4. 三处同名 skill 的内容必须一致；运行时入口指向同一套语义，不分叉正文。

## 同步工作流

```text
编辑 skills/<name>/SKILL.md
        ↓
运行: python scripts/sync_skills.py sync
        ↓
复制到 .claude/skills/<name>/ 和 .agents/skills/<name>/
        ↓
更新三处 index.json
```

## 新增 Skill

1. 在 `skills/` 中创建目录 `{name}/` 和文件 `{name}/SKILL.md`。
2. 在 `SKILL.md` 顶部添加 YAML 前言（见下方模板）。
3. 运行 `python scripts/sync_skills.py sync` 同步到两个 agent 目录。
4. 提交变更：源目录、两个 agent 目录副本、三处 `index.json`。

## Skill YAML 模板

```yaml
---
id: skill-id
name: Skill 名称
description: 一句话说明这个 skill 的用途
tags:
  - tag1
  - tag2
supports:
  - claude
  - codex
---

# 正文（Markdown）
...
```

## Skill 检查清单

- [ ] 源文件路径是 `skills/{id}/SKILL.md`
- [ ] YAML 前言包含 `id` / `name` / `description` / `supports`
- [ ] `supports` 包含 `claude` 和 `codex`（或按需指定）
- [ ] 内容清晰明确，包含快速参考和常见用法
- [ ] 链接使用相对路径（如 `docs/`、`scripts/`）
- [ ] 编写后运行 `python scripts/sync_skills.py sync` 同步
- [ ] Git 提交时包含源目录、两个 agent 目录副本和三处 `index.json`

## 现有 Skill

| ID | 名称 | 用途 |
|----|------|------|
| `job-agent-onboarding` | 新用户引导 | 零背景首次使用与实机运行引导：纯问候入口、环境前置、体检映射与设备分支、选项前置、默认策略（未读五类默认全开、不追加确认、说自动运行即真实 `auto run`）、交互后主动询问是否更新 profile（`inbox reply`、HR 追问/缺失事实、`auto run` 审核项交互、Inbox 待办处理、普通对话事实补充/更正；`inbox reply` 不写 profile、候选回显、明确确认后 `profile apply --confirm-ids`、拒绝不更新且不反复追问）、各工作流真实边界、手机断开/unknown 正向路径与隐私数据流 |
| `job-agent-quick-reference` | Job-Agent 快速参考 | 面向已入门/维护者的 doctor、五类 workflow 与 inbox/profile/market/auto/query 正式 CLI 边界速查与 BOSS action / 数据库源码参考；含交互后 profile 更新闭环（`inbox reply` 不写 profile、`profile extract` 只生成待确认候选、`profile apply --confirm-ids` 显式确认、拒绝不更新、不从未读模型草稿生成候选）；零背景先走 onboarding |
| `resume-interview` | 简历访谈与资料沉淀 | 三入口汇入唯一本机画像，确认后派生 ResumeData JSON 与 HTML；支持更新/追加、HR 追问补充与交互后主动询问是否沉淀进 profile（`profile extract`/`inbox supplement`→完整回显→确认→`profile apply --confirm-ids`；拒绝保持不变且不反复追问），发送仍遵循已有独立授权 |
| `job-supervisor` | Job Supervisor 岗位需求与差距分析 | 基于已采集岗位样本和 answerable 画像事实生成确定性市场/单 JD 报告；补充事实路由 resume-interview 确认 |

## 同步脚本说明

位置：`scripts/sync_skills.py`

用法：

```bash
python scripts/sync_skills.py sync              # 同步所有 skill
python scripts/sync_skills.py list              # 列出所有 skill
python scripts/sync_skills.py sync-claude NAME  # 仅同步到 .claude
python scripts/sync_skills.py sync-codex NAME   # 仅同步到 .agents
python scripts/sync_skills.py --check           # 只读校验三处副本一致
```

`skills/` 是唯一真源；`.claude/skills/` 与 `.agents/skills/` 是同步镜像。`--check` 只读比较源与两个镜像的文件列表和内容哈希，输出缺失、多余或内容不一致的文件，有差异时非零退出且不写任何文件。
