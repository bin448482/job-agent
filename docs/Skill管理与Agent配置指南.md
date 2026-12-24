# Skill 管理与 Agent 配置指南

## 目录角色

- `skills/` 是唯一的 skill 源库，每个 skill 使用 `<name>/SKILL.md`（也兼容旧的平面 `<name>.md`）。
- `.claude/skills/` 和 `.agents/skills/` 是运行时副本，分别供 Claude 和 Codex 使用。
- [`scripts/sync_skills.py`](../scripts/sync_skills.py) 负责复制源文件并更新三个位置的 `index.json`；运行时不要直接编辑副本。

skill 文档是行为说明，不是设备或发送授权。真实画像、岗位样本、聊天内容和凭据必须留在被忽略的本机路径。

## 来源、同步与加载

```mermaid
flowchart TD
    A["skills/ 唯一源目录"] --> B["编辑 skill 源文件"]
    B --> C["运行 sync_skills.py sync"]
    C --> D["复制到 .claude/skills/"]
    C --> E["复制到 .agents/skills/"]
    C --> F["更新三处 index.json"]
    D --> G["Claude 从运行时副本加载"]
    E --> H["Codex 从运行时副本加载"]
    G --> I["按 skill 说明使用正式入口"]
    H --> I
    I --> J["skill 不授予设备、发送或画像确认权限"]
```

源目录是唯一编辑入口；运行时副本由同步脚本覆盖生成。修改 skill 的内容时先改源文件，再同步并核对两个副本与三处索引。运行时加载 skill 只提供行为说明，不改变 CLI 的确认、隐私或副作用边界。

## 使用 skill

Claude 与 Codex 从各自运行时目录加载同名 skill。项目内的 skill 主要包括：

- `job-agent-onboarding`：零背景新用户首次使用与实机运行引导，含纯问候入口、环境前置、体检结果映射、设备分支、选项前置、默认策略（未读五类动作默认全开、不追加确认、说“自动运行”即真实 `auto run`）、`auto run` 非静默停机与 `needs_user`/Inbox 待审核项交互闭环（agent/bot 不能阻塞 stdin、必须向用户白话解释原因与选项并等待用户选择，不静默停止/不替用户批准）、人工回复/交互后主动询问是否更新 profile（`inbox reply` 人工回复、HR 追问/缺失事实与 `inbox supplement`、`auto run` 审核项交互、Inbox 待办处理、普通对话事实补充/更正；`inbox reply` 不写 profile、候选回显、用户明确确认后才 `profile apply --confirm-ids`、拒绝不更新且不反复追问、询问不是启动审批）、各工作流真实边界、手机可断开/停止与 unknown 正向路径、跨 skill 回路与 6 行汇报模板；与 [新用户引导说明](job-agent_新用户引导_说明.md) 同一套语义。
- `job-supervisor`：岗位样本需求与个人差距分析，只读生成本地报告。
- `resume-interview`：访谈、资料导入、事实确认、HR 追问补充与交互后主动询问是否沉淀进 profile（`inbox reply`、`missing_fact_keys`/`profile pending`/`inbox supplement`、`auto run` 审核项交互、Inbox 待办处理、普通对话事实补充/更正；同意则 `profile extract`/`inbox supplement` 候选→完整回显→用户明确确认→`profile apply --confirm-ids`，拒绝则 profile 保持不变且不反复追问）和本地简历 HTML 生成。
- `job-agent-quick-reference`：面向已入门/维护者的项目 CLI 与工作流快速参考（文首声明零背景先走 `job-agent-onboarding`），含 `inbox reply` 不写 profile、`profile extract` 只生成待确认候选、`profile apply --confirm-ids` 显式确认与交互后主动询问闭环（交互场景与边界同 onboarding）。

先阅读 skill 的硬边界和快速开始，再按其中的正式 CLI 操作。skill 不会获得发送消息、操作设备或绕过画像确认的权限。

## 修改与同步

1. 在 `skills/<name>/SKILL.md` 修改源文档；保持 front matter 中的 `id`、`name`、`description` 和支持的 agent 信息准确。
2. 检查示例是否为虚构值，路径是否指向被忽略的本机目录，是否误把离线检查写成实机验收。
3. 同步到两个运行时目录：

```powershell
python scripts/sync_skills.py sync
```

只同步一个 skill 时：

```powershell
python scripts/sync_skills.py sync-claude <skill_name>
python scripts/sync_skills.py sync-codex <skill_name>
```

查看源目录中的可用 skill：

```powershell
python scripts/sync_skills.py list
```

同步会替换目标中的同名目录或文件，并重建 `index.json`。删除源 skill 后，检查两个运行时目录并清理已失效副本，再运行同步和相关检查。

## 维护检查清单

- 源文档、两个运行时副本和索引是否一致。
- 新入口是否说明输入、输出、缓存和隐私边界。
- 未确认事实是否仍标为待人工确认；未把 skill 描述成自动发送或自动投递。
- 人工回复后 profile 更新口径是否一致：`inbox reply` 不写 profile，`profile extract` 只生成待确认候选并需完整回显，`profile apply` 需用户显式 `--confirm-ids`，用户拒绝则 profile 保持不变；相关合成评测案例与三处 skill 副本同步。
- 命令、路径和参数是否与 CLI 帮助一致。
- 示例、日志和截图是否脱敏；不提交 `.env`、`data/`、`*.local.json` 或真实画像。
- 修改后至少运行同步脚本，并按受影响 skill 的说明执行离线检查。

## 常见问题

**能否直接编辑 `.claude/skills/` 或 `.agents/skills/`？** 不能。它们会被下一次同步覆盖，应修改 `skills/` 源库。

**Claude 和 Codex 能否使用不同正文？** 不建议。两边应保持同一套工作流语义；需要平台差异时在同一源文档中说明。

**skill 的 `index.json` 是什么？** 它是同步脚本生成的可用 skill 清单和数量，不是事实数据库，也不替代各 skill 的正文。

**如何验证修改？** 先运行 `python scripts/sync_skills.py sync` 同步三处副本，再运行 `python evals/skills/validate_offline.py` 和受影响仓库测试；如改动影响正式评估基线，按流程补跑对应 skill 的正式评估或记录明确豁免。离线/合成结果不冒称为“真机通过”；真实 BOSS 手机运行仅作现场观察。
