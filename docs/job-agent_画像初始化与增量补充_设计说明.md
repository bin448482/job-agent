# 画像初始化、增量补充与简历 HTML

## 用途与事实源

本流程在本机建立和维护求职画像，并由已确认事实生成派生的 ResumeData JSON 和单文件 HTML 简历。画像 JSON 是唯一长期事实源；HTML 和 ResumeData 都可重建，直接修改它们不会更新画像，也不会扩大模型可回答范围。

默认画像路径为 `llm/profile/profile.local.json`。同一个项目目录只支持一个人使用；多人共用一台开发机时必须各自使用独立的项目目录/独立 checkout（或独立副本），各自拥有独立的 `.env`、业务数据库、`llm/profile/` 画像、trace 日志和 `data/` 输出，不要共用同一个项目目录后靠参数互换数据。`--profile` 只作为同一使用者的多画像选项（同一使用者管理多份画像时在后续命令中始终带同一个 `--profile` 路径），不是多人共用目录的隔离方案；当前 `.env` 只有一份且含模型配置，`new-jobs` 拒绝 `--db`，`inbox`/`cleanup`/`auto run` 等也不能完整按用户切换数据，默认画像、日志、`data/profile`、`data/resume`、`data/reports`、`data/evals` 仍是项目级共享路径。真实画像、导入资料、候选文件和成品只放在被忽略的 `llm/profile/*.local.json`、`llm/profile/private/` 或 `data/` 下，不提交到公开仓库。
访谈与资料整理的操作边界见 [简历访谈与资料沉淀 skill](../skills/resume-interview/SKILL.md)。

## 画像事实流

```mermaid
flowchart TD
    A["profile init 建立本机画像"] --> C["profile import 读取资料并生成候选"]
    B["对话整理或用户提供资料"] --> C
    C --> D["候选默认 needs_human"]
    D --> E["用户审阅并明确选择"]
    E --> F["profile apply 写回画像"]
    F --> G["确认的事实标为 answerable"]
    F --> H["未确认条目保持 needs_human"]
    F --> R["旧快照移除的事实退役为 internal_only"]
    I["profile pending 汇总缺失事实"] --> T["生成待补问题模板"]
    T --> J["用户填写答案并标记确认"]
    J --> K["inbox supplement 按确认状态回写画像"]
    K -->|"已确认"| G
    K -->|"未确认"| H
    L["profile extract 从人工已核验回复生成候选"] --> D
    U["人工 inbox reply 成功或对话给出新个人事实"] --> V["agent/bot 主动询问是否整理进 profile"]
    V -->|"用户同意"| L
    V -->|"用户拒绝"| W["profile 保持不变，仅保留聊天/发送记录"]
    L --> X["完整回显候选并请用户明确确认"]
    X --> E
    G --> M["profile render"]
    M --> N["派生 ResumeData JSON 与单文件 HTML"]
    G --> O["画像作为唯一长期事实源"]
    H --> O
    R --> O
    N --> O
    P["真实资料只留本机忽略目录"] -.-> O
    K -.-> Q["不发送消息、不关闭原待办"]
```

`profile pending` 只汇总待补问题；`profile extract` 只从人工已核验回复生成待确认候选。`inbox supplement` 的回写只更新本次答案文件提供的事实项：其他既有 `answerable` 事实保留原 handling/source/verified_at/source_revision，既有 `internal_only`/`needs_human` 与指针事实保持不变；本次 `confirmed:true` 的答案写为 `answerable`，`confirmed:false` 的答案写为 `needs_human`，不会把未提供答案的旧可答事实降级。回写要求答案经过用户确认，但不会发送消息或结清原待办。`profile apply` 将确认项写为 `answerable`、未确认项保留为 `needs_human`，并将旧快照中移除的事实退役为 `internal_only`；渲染只把可展示的已确认事实生成可重建成品。人工 `inbox reply`、HR 追问/缺失事实（`inbox show` 的 `missing_fact_keys`/`profile pending`/`inbox supplement`）、`auto run` 的 `needs_user`/`review` 审核项交互、Inbox 待办处理或普通对话带出新个人事实时，agent/bot 须主动脱敏询问是否整理进 profile，用户同意后才按候选、完整回显、明确确认和 `profile apply` 的顺序写入；用户拒绝则 profile 保持不变且不反复追问。

## 新用户流程

先用用户明确提供的披露句、可选招呼语和业务偏好初始化，再导入资料、集中确认候选、写回画像、渲染成品：

```powershell
python -m cli profile init --profile <path> --disclosure "<披露句>" [--greeting "<招呼>"] [--keeps-contact|--no-keeps-contact] [--salary-floor-k N]
python -m cli profile import --from <FILE> --profile <path> --out data/profile/candidates.json
python -m cli profile apply --candidates data/profile/candidates.json --confirm-ids <id1,id2> --profile <path>
python -m cli profile render --profile <path> --template default
```

需要检查未读工作流配置时，可另行运行 `python -m cli doctor check --workflow unread-messages --profile <path> --json`；它是本地预检，不是画像写入或渲染的必经步骤。

`profile init` 不应覆盖已有画像。`profile import` 接受 Markdown/文本或 ResumeData JSON（可用 `--format` 指定），只生成候选并统计冲突，不自动合并。候选必须完整回显并经用户确认；`profile apply` 只写入 `--confirm-ids` 或用户明确选择的 `--confirm-all`，未确认内容保持 `needs_human`。

## 三类资料入口

- **对话创建**：按目标、工作经历、项目、教育和技能整理候选；工作经历与项目分别记录背景、本人职责、行动和结果。
- **已有简历或资料**：先解析为候选，缺失、冲突和无法辨读的数字标为待补，不能猜测。
- **用户提供的外部资料**：只处理公开可访问或用户提供的导出内容；遇到登录墙或内容不全时请用户提供文本或文件，不绕过访问控制。

所有入口都经过同一确认流程。新事实默认 `needs_human`，只有用户明确确认可用于回答时才进入 `answerable`；用户仅供内部参考的内容可设为 `internal_only`。数字、日期、金额、百分比和个人贡献需逐项核对，团队结果不能直接归为个人成果。冲突未决时不覆盖已有事实。

联系方式（电话、邮箱、微信号）不能写入 `facts`，也不能通过改 ID 或拆分字段规避；如需出现在成品，由用户在本机展示环节另行处理。不要从岗位要求反推个人经历或技能。

## 增量补充与 HR 追问

汇总待补事实：

```powershell
python -m cli profile pending --db <PATH> --profile <path> --out data/profile/pending.json
```

用户确认答案后，用 `inbox supplement` 回写画像并生成 canonical ResumeData；补充不会发送消息，也不会结清原 inbox 待办。对人工已核验的 `inbox reply` 记录，可运行：

```powershell
python -m cli profile extract --db <PATH> --profile <path> --out data/profile/candidates-extract.json
```

该命令只生成待确认候选，不直接修改画像；仍需审阅后运行 `profile apply`。未读模型草稿不是事实来源。

### 交互后主动询问与沉淀流程

- `inbox reply` 本身只发送人工回复并保留聊天/发送记录，不写 profile；自动运行和未读自动回复也不自动写入 profile。
- agent/bot 在以下任一交互带出可能沉淀的新个人事实、答案、经历、技能、期望、可面试时段或偏好时，必须主动用白话、脱敏询问是否把这部分内容整理进 profile 供下次自动回复引用（一次只问与本次新增事实相关的问题，不粘贴真实画像、聊天正文或凭据）：`inbox reply` 人工回复 HR 成功后（无论自动审核是否触发）；`inbox show` 出现 `missing_fact_keys`、`profile pending` 或 HR 新消息提出个人问题且用户给出答案/补充时；`auto run` 返回 `needs_user`/`review_required`/`unknown_quarantine`/`device_disconnected` 或 Inbox 有 `review:<id>` 待审核项且用户交互提供新事实时；处理 Inbox 待办/审核项（`inbox dismiss --note`、`inbox verify`、`inbox reply`、`inbox reconcile` 等）时用户说明原因、补充答案或纠正事实时；普通对话中用户主动提供或更正个人事实时。不能默默不问，也不能自动直接修改画像。
- 用户同意时：先运行 `profile extract --db <PATH> --profile <path>`（默认把完整候选快照写到 `data/profile/candidates-extract.json`）生成待确认候选并完整回显；缺失稳定键问题通过 `inbox supplement` 导出问题并在用户确认答案后回写。只有用户明确确认哪些事实可用于回答后，才运行 `profile apply --candidates <候选> --confirm-ids <ids> --profile <path>` 写入 `answerable` 事实；未选中的条目保持 `needs_human`。确认后下次未读自动回复才可引用这些事实。绝不自动写入，不把抽取结果当已确认事实，不从未读模型草稿生成候选。
- 用户不同意时：profile 保持不变，本次人工回复只保留聊天/发送记录；不把未确认内容写成 `answerable`，不从未读模型草稿生成候选，不自动 apply，也不在后续同一未变内容上反复追问。
- 该询问是对可沉淀事实与画像可答权限的确认，不是阻止或拖延用户已下达真实命令的额外启动审批；用户拒绝后不再反复追问，不自动写入。

## 简历成品

```powershell
python -m cli profile render --profile <path> --template default
python -m cli profile render --profile <path> --template timeline
python -m cli profile render --profile <path> --template modern
```

渲染只使用 `handling="answerable"` 且非指针事实，按固定板块和 `order` 稳定排序，转义全部文本，省略空板块，生成单文件内联 CSS HTML；不含脚本、外链资源或外部字体。`default`、`timeline`、`modern` 是当前支持的版式，未知版式报错，不静默回退。输出目录默认为 `data/resume/`，同时可生成 canonical ResumeData JSON；成品是派生展示，不是事实源。

简历内容应保持证据边界：不把愿望写成经验，不把原型/离线验证写成上线，不补造数字或作品，不把占位文字放入成品。需要改动事实时回到导入、确认和 `apply` 流程。

## 隐私与发送边界

访谈、导入、确认和渲染均为本地资料整理，不授权发送消息、打开设备或投递简历。发送仍使用项目已有的独立 CLI 和授权流程。公开仓库中的示例必须是虚构内容；不得把真实画像、聊天、岗位全文、凭据或数据库写入 skill、文档、测试或 Git。

## 验证与限制

建议在新画像完成后运行：

```powershell
python -m cli profile init --help
python -m cli profile import --help
python -m cli profile apply --help
python -m cli profile render --help
python -m cli profile pending --help
python -m cli profile extract --help
python -m cli doctor check --workflow unread-messages --profile <path> --json
python -m unittest discover -s tests -q
```

自动化测试和合成资料属于确定性验收门禁的本地/离线合同，不冒称为“真机通过”；真实设备与真实资料只留本机并另行观察。画像路径、数据库路径和输出目录由用户自行保护；本文件不读取 `.env`、`data/` 或真实画像。
