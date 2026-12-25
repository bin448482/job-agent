---
id: resume-interview
name: 简历访谈与资料沉淀
description: 通过对话创建、已有简历或外部资料导入，确认事实并沉淀到本机画像，再生成派生简历 HTML。
tags:
  - resume
  - interview
  - profile
supports:
  - claude
  - codex
---

# 简历访谈与资料沉淀

用于从零梳理求职经历，或将用户提供的简历、外部资料整理为可确认的画像事实。三个入口（对话式创建、已有简历或资料导入、外部资料导入）都可用并各自把来源整理为待确认候选，全部汇入 `llm/profile/` 下同一份被忽略的本机画像（如 `candidate.local.json`），该画像是唯一长期事实源。确认后由 `profile apply/render` 生成 `data/resume/<stem>-resume.json`（`<stem>` 为画像文件名去掉 `.local`）作为可校验、可重建的 canonical ResumeData 交换副本；它不与 profile 分别维护事实。本 skill 不授予发送权；模板是可替换的设计产物，事实与方法论不变。

## 开始前

本节的校验依据文件（`llm/schemas.py`、`llm/profile/profile.example.json`）是 agent 内部依据，供 agent 核对字段时用，用户面只给白话路径、命令与结果，不要求用户去翻这些文件。以下仓库路径均相对仓库根目录，不随运行时 skill 副本位置变化。需要判断外部方案能不能用时读 [外部 skill 可用性结论](references/sources.md)，不要把来源仓库的规则直接当成本项目规则。

确定用户要创建或更新的那一份本机画像；沿用已有画像路径及配置，不擅自切换另一份主数据。只读取本次任务需要且用户提供或指定的资料，不扫描其他本机画像。候选整理可在当前访谈中展示，落盘前先生成结构化 ResumeData，经确认拆为 profile facts；未确认内容标为 `needs_human`。

## 回答自检要点（权威速查）

- 交互后主动询问更新 profile：以下任一交互带出可能沉淀的新个人事实、答案、经历、技能、期望、可面试时段或偏好时，先主动用白话、脱敏询问“要不要把这部分内容整理更新到 profile，供下次自动回复引用？”，一次只问本次新增事实相关问题，不贴真实画像/聊天正文/凭据、不冗余打扰；不能默默不问，也不能自动直接改画像：`inbox reply` 人工回复成功后（无论自动审核是否触发）；HR 追问/缺失事实（`inbox show` 的 `missing_fact_keys`、`profile pending` 或 HR 消息提问）中用户给出答案或补充后；`auto run` 的 `needs_user`/`review_required`/`unknown_quarantine`/`device_disconnected` 或 Inbox `review:<id>` 交互中用户解释、纠正或决定带出新事实时；处理 Inbox 待办/审核项（`inbox dismiss --note`、`inbox verify`、`inbox reply`、`inbox reconcile`）时用户说明原因、补充答案或纠正事实时；普通对话中用户主动提供或更正个人事实、经历、技能、期望、可面试时段等时。
- 询问性质：这只是对可沉淀事实与画像可答权限的确认，不是启动审批，不阻止或拖延用户已下达的真实命令。优先级：用户已明确同意某稳定事实/答案可用于回答（或已确认答案文件 `confirmed:true`、明确要求把答案补进画像）即构成写回授权，应直接按 HR 追问补充闭环写回，不再重复询问“是否更新 profile”；只有用户只给出答案/新事实、尚未明确同意沉淀进 profile（或尚未明确同意用于回答）时，才先主动询问是否整理更新进 profile。该例外仅用于用户已就具体事实明确表态可用于回答或要求补进画像的情形；仅因人工 `inbox reply` 带出新事实、用户尚未表态是否更新或用于回答时，仍须先主动询问是否整理更新进 profile；用户同意更新后也须先生成待确认候选并完整回显、再等用户明确确认可用于回答后才写回。
- 未读模型草稿不是事实来源：不能从未读模型草稿生成候选或抽取事实，不把未读模型草稿或审核说明当作已确认事实；候选只能来自用户提供或确认的资料、人工已核验来源或用户明确同意沉淀的事实。
- 候选与写回（按来源与顺序）：顺序固定为 主动询问 → 用户同意更新 → 按来源生成待确认候选并完整回显 → 用户明确确认哪些事实可用于回答 → `profile apply --confirm-ids`/`answerable` 写回（生成候选放在用户同意之后属正确步骤）；用户拒绝更新则不生成候选、profile 保持不变（仅保留聊天/发送记录，不反复追问）。人工已核验的 `inbox reply` 发送记录用 `python -m cli profile extract [--db <PATH>] [--profile <path>]` 生成完整候选快照（含 canonical 与新 `ext_` 条目，同一答复只抽一次）；缺失稳定键/HR 追问用 `python -m cli inbox supplement [--item ITEM]` 或 `python -m cli profile pending [--db <PATH>] [--profile <path>] --out data/profile/pending.json` 生成模板，用户填 `{"answers":[{"fact_id":"...","text":"...","confirmed":true}]}` 后运行 `python -m cli inbox supplement --answers-file <FILE> --profile <path>` 回写；普通对话/其他资料走 `resume-interview` 或 `python -m cli profile import --from <FILE> --profile <path> --out <候选>` 生成候选（普通对话新事实可合规使用该路径）；`profile extract` 仅从人工已核验 `inbox reply` 记录抽取，不能抽取普通对话、Inbox note 或未读模型草稿；未读模型草稿不是事实来源，不从未读草稿生成候选。候选/补充内容必须完整回显/完整展示给用户确认（尚未实际生成候选文件时说明生成后会完整回显即可，不编造候选或事实 ID）；只有用户明确确认哪些事实可用于回答后，才用完整命令范式 `python -m cli profile apply --candidates <候选> --confirm-ids <ids> --profile <path>` 写入 `answerable`（或按 HR 追问闭环用答案文件确认回写已明确同意用于回答的稳定事实）；未选中/未确认条目保持 `needs_human`（待确认；继续待确认/保持待确认/未选中保持待确认等等价表达均可）；`--confirm-all` 仅用户明确全选时使用并提醒核对数字/日期。绝不自动 apply/写入，不把抽取结果或候选当已确认事实。确认写入后，下次未读自动回复才可引用这些事实。
- 用户拒绝：profile 保持不变（不变/不更新/不修改均可）、不生成候选（不生成候选快照、不发起提取或整理候选等等价表达均可）、不把未确认内容写成 `answerable`，仅保留聊天/发送记录，不在同一未变内容上反复追问或自动写入；若用户将来主动改变决定才重走询问与候选流程。
- auto run 停机交互：返回 `needs_user`/`review_required`/`unknown_quarantine`/`device_disconnected` 或存在 `review:<id>` 时，先向用户白话说明原因与选项、等待明确选择，不静默停止、不替用户自动批准、不重放 unknown；按选择用 `inbox dismiss review:<id> --note ...`/`doctor check`/`inbox verify`/`inbox reconcile` 后重跑 `python -m cli auto run --serial SERIAL`；不得在审核项未处理时继续 `cleanup --delete`/`new_jobs`。交互中带出新事实时同时走上面的询问与候选流程；注意这种停机/审核交互中用户口头或 dismiss note 补充的新事实通常**没有**人工已核验 `inbox reply` 发送记录，不应要求走 `profile extract`：缺失稳定键走 `inbox supplement`/`profile pending` 模板 + `answers-file`，其他资料走 `resume-interview`/`profile import` 整理候选，完整回显并经用户明确确认后写回；若走 `answers-file`，`confirmed:true` 仅在用户明确确认答案内容并同意用于回答后填写，不能预先代填或代替用户确认；未确认内容保持 `needs_human`（待确认）、不标为 `answerable`，不自动写入；`profile extract` 仅用于已验证 inbox reply 发送记录；不从未读模型草稿生成候选（未读模型草稿不是事实来源，不把审核说明当已确认事实）。
- 空画像与新用户主线：初始化前必须逐项询问用户配置（`disclosure`、可选 `greeting`、`keeps_contact` 先问后默认、可选 `salary_floor_k`），不得编造或代填用户对四项的回答（只列问题/占位命令结构；问过仍未答才用默认并说明）→ `profile init`（命令可给出主要参数，其他可选配置参数可用占位/列表说明，不要求逐字列出可选旗标）→ 说明三个入口用途（对话式创建通过访谈整理候选，没有独立 CLI 导入命令；已有/外部资料用 `profile import`；列名或合并表述即可，不要求逐一展开用途）→ 无材料/空画像时说明实际采集留待以后、不伪造候选/不声称已写入，并立即把当前可运行的 `profile render` 与 `doctor check --workflow unread-messages --profile <path> --json` 作为当前收尾（不得写成“确认写回后”才做，也不得把 render/预检提前到资料入口之前）→ 有材料时先完整回显候选、统一确认后才 `profile apply --confirm-ids` 写回。空画像说明 `answerable_fact_count=0` 个人问题只进待办及 `years_experience`/`salary_expectation`/`interview_availability` 各自影响；自定义路径所有后续命令重复带同一 `--profile` 具体路径。
- 事实状态：数字/日期已确认只表示该数字已核对，不等于整条事实可答；整条事实仅在用户明确确认可用于回答后改 `answerable`，未确认保持 `needs_human`；仅供内部参考设 `internal_only`；面试准备建议不等于授权对外作答；不预填确认状态，不手工改画像。
- 更新/追加/退役：先完整审阅候选与 canonical 条目的新增、更新、移除差异并等用户确认，再运行 `python -m cli profile apply --candidates <候选> --confirm-ids <ids> --profile <path>` 落盘（更新沿用原 ID、追加用新 ID、移除事实随候选差异改为 `internal_only` 退役，不物理删除、不手工编辑 JSON）；不假设用户已确认 ID，未确认内容不得继承旧的 `answerable` 状态；合成案例或尚未生成实际候选时，说明会先展示差异与候选、等待用户明确确认哪些 ID 后再 `profile apply` 即可，示例命令中的 `exp_delta_1` 仅作待确认占位、不表示已确认，不要求编造候选或预填已确认 ID。

### 零背景入口：先建空画像也可以（可照抄的一问一答）

只想先建一份空画像、以后再补资料的用户同样按下面同一主线走完，不跳步：确认配置 → `python -m cli profile init` → 三个入口采集（没有材料时说明各自用途并把实际采集留待以后，不伪造空候选）→ 统一确认与 `profile apply` 写回说明留待材料提供后执行 → `python -m cli profile render` → `python -m cli doctor check --workflow unread-messages` 预检。不得把 render 或预检提前到资料入口之前，不得声称已有事实写入。下面是可照抄的对话脚本（示例值均为虚构，实际向用户逐项问）：

> 助手：先确认 4 项最少配置（不编造）：1) 身份披露句（回复末尾的说明，不含联系方式；应明确是求职者本人独立开发的求职智能体、非 BOSS 直聘官方或内置功能，并包含项目实现链接 `https://github.com/bin448482/job-agent`）；2) 新职位招呼（可选，不提供就不生成，不用示例句）；3) 招聘方拒绝后是否保留回复（先问你选是或否，问过仍未选才默认 `false` 并告知）；4) 薪资底线（可选，正整数千元，不提供就不启用，不当作期望薪资）。
>
> 用户：披露句用“我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通。项目实现：https://github.com/bin448482/job-agent”，招呼先不填，拒绝后保留回复选否，薪资底线先不填。
>
> 助手：收到。先用同一画像路径运行 `python -m cli profile init --profile llm/profile/profile.local.json --disclosure "我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通。项目实现：https://github.com/bin448482/job-agent" --no-keeps-contact` 建空画像。
>
> 助手：接着说明三个采集入口（都可用）：对话式创建（按目标/经历/项目/教育/技能访谈）、已有简历或资料导入（你给简历文本再整理）、外部资料导入（你提供导出文件或粘贴文本）。你眼下没有材料，实际采集留待以后，不伪造空候选，也不声称已有事实写入；每个入口只产生待确认候选。
>
> 助手：材料提供后先完整回显候选并统一确认，只有你明确确认对应事实可用于回答，才运行 `python -m cli profile apply --candidates <候选> --confirm-ids <ids> --profile llm/profile/profile.local.json` 写回；现在没有可确认候选，这一步留待以后执行，不跳过说明。
>
> 助手：按同一主线收尾才运行 `python -m cli profile render --profile llm/profile/profile.local.json` 生成派生文件，再运行 `python -m cli doctor check --workflow unread-messages --profile llm/profile/profile.local.json --json` 预检。预检若显示可答事实数为 0，说明现在个人问题只会进入待办、尚缺稳定键还会分别影响据此回答工作年限、期望薪资、面试时段的协调；以后有资料了回到同一画像按三个入口补候选并确认，不用重建画像。
>
> 完成标志：同一主线已完整说明且空画像预检影响已点明。之后回 `job-agent-onboarding` 复检并选动作。

问清必要配置的顺序与三入口采集、统一确认主线不变；空画像支线只是把实际采集与写回留待以后，不是跳过资料入口、统一确认、渲染或预检任何一步的说明。无材料或空画像时，当前回答也要把 `profile render` 与 `doctor check --workflow unread-messages` 预检作为主线收尾命令/说明写清；只有实际采集与 `profile apply` 写回留待材料后，不能写成‘没有材料就不做/以后再预检’。

## 新用户引导（画像尚不存在时）

多人共用回答检查点：同一项目目录只供一个人使用，甲和乙各自独立目录/checkout 或副本，不共用；`--profile`/`--db` 只是同一使用者在同一项目目录内管理多份画像/数据库的局部选项，不能作为多人共用同一目录的隔离方案；`--db` 仅部分命令支持，`new-jobs` 拒绝 `--db`，`inbox`/`cleanup`/`auto run` 不能完整按用户切分；`.env`、默认数据库、`llm/profile/` 画像、trace 日志与 `data/` 输出共用时会共享；回答时逐一点名这些限制。

1. 先确定隔离边界和画像路径：一个项目目录只支持一个人使用，不支持两个人共用同一个项目目录。多人共用一台开发机时，每人必须各自使用独立的项目目录/checkout（或独立副本），各自拥有独立的 `.env`、业务数据库、`llm/profile/` 画像、trace 日志与 `data/` 输出，而不是两人共用一个项目目录再靠命令行参数分开；不得建议两人共用同一项目目录，也不得把共用同一目录写成默认处理、开头前提或可接受分支。说明甲的路径时先落在甲自己的独立项目目录里，写清该目录的画像与业务库边界，再谈目录内命令；不要先以共用目录为前提再补独立目录。
   - 独立项目目录/独立 checkout（唯一多人方案）：各自在自己的目录内使用默认画像路径 `llm/profile/profile.local.json` 与该目录默认业务库即可，也可选用专用名 `llm/profile/<name>.local.json`（如 `llm/profile/jia.local.json`），但不强制每人改用专用画像名，也不要求逐条规定每条命令必须带 `--profile`/`--db`；不要把按人命名的数据库路径或某个 `--db` 示例写成多人共用目录的隔离办法。后续命令应沿用甲所选画像与业务库路径，避免扫描、读取或切换到乙独立目录的资料。
   - `--profile`/`--db` 只是同一使用者在同一项目目录内管理多份画像/数据库的局部选项，不能作为多人共用同一项目目录的隔离方案，必须点名说明：`--db` 仅部分命令支持，`new-jobs` 拒绝 `--db`，`inbox`/`cleanup`/`auto run` 不能完整按用户切分，且 `.env`（含模型配置/密钥）、默认数据库、`llm/profile/` 画像与 `data/` 派生目录在共用时会共享；回答多人共用问题时必须逐一点名 `new-jobs`、`inbox`、`cleanup`、`auto run`，不要只说“部分命令”，也不要把“每人传不同 `--profile`/`--db`”当作共用目录可行的隔离办法。一个独立 checkout 内使用默认 `llm/profile/profile.local.json` 与该目录默认业务库是正常的，不必说独立目录中必须避开默认路径。

   画像缺省为 `llm/profile/profile.local.json`。同一目录内换人使用默认路径仍须先经用户同意移走旧文件，不得擅自删除或覆盖。
2. 初始化前必须把最小业务配置逐项明确询问用户：身份披露句 `disclosure`（不含联系方式）、新职位招呼 `greeting`（可选，用户不提供就不生成，绝不使用模板的虚构示例句）、招聘方拒绝后是否保留回复 `keeps_contact`、薪资底线 `salary_floor_k`（可选，正整数、单位千；它与“期望薪资”事实不同）。四项配置须逐项询问；`keeps_contact` 语义：未询问前不得使用或替代为默认 `false`，问过仍未选才用默认 `false` 并告知用户，不强制它在四项中的字面排列顺序。默认值不能代替提问。用户不提供可选的 `greeting` 或 `salary_floor_k` 时分别不生成招呼、不启用薪资底线。即使用户暂时没有个人经历，也要先说明并询问这些配置；不编造值。然后运行：

   ```text
   python -m cli profile init --profile <path> --disclosure "<披露句>" [--greeting "<招呼>"] [--keeps-contact|--no-keeps-contact] [--salary-floor-k N]
   ```

3. 初始化后用下方三个入口采集，不要在资料入口之前运行 `profile render` 或 doctor 预检：三个入口（对话式创建、已有简历或资料导入、外部资料导入）都可用并各自把来源整理成待确认候选，不是不要求全部执行、更不是三选一或只走一个入口；同一份资料没必要重复走三遍，但每当介绍采集方式时都要说明三个入口各自的用途。没有可导入材料时仍要说明三个入口各自用途并把实际采集留待材料提供后，不伪造空候选，也不要声称已有个人事实写入。每个入口只产生待确认候选，不直接写入可答事实。
4. 有材料时把相应入口的材料整理成约定标题合同的 Markdown，或结构化 ResumeData JSON，写到本机忽略目录后运行 `python -m cli profile import --from <FILE> --profile <path> --out <data/profile/候选.json>` 生成全待确认候选；定制画像路径时把 `--profile <path>` 写成用户给出的具体路径（例如 `--profile llm/profile/丙专用.local.json`），不要只写 `<path>` 占位符。`import` 的 stdout 只有计数，须读取候选文件向用户完整回显后再走统一确认。
5. 统一确认后运行 `python -m cli profile apply --candidates <候选> --confirm-ids <ids> --profile <path>` 写回（`--confirm-all` 仅用户明确全选时使用，并提醒数字/日期已逐项核对）；只有在用户明确确认对应事实可用于回答后，才运行 `profile apply` 并用 `--confirm-ids` 写回这些已确认事实 ID；仅确认数字、措辞或材料看起来完整都不算确认事实可用于回答，未确认内容保持 `needs_human` 且不放入 `--confirm-ids`；不要手工改画像 JSON 或绕过 CLI 直接落盘。说明导入流程或处理用户提供的简历时，明确给出完整命令并把 `--profile` 写成实际路径（定制路径写具体路径，如 `--profile llm/profile/丙专用.local.json`；默认路径写 `--profile llm/profile/profile.local.json`），不要只笼统说“导入后确认”，也不要省略 `--profile`。
6. 写回已确认事实后才运行 `python -m cli profile render --profile <path>` 生成 HTML 与 canonical JSON，再运行 `python -m cli doctor check --workflow unread-messages --profile <path> --json` 预检；定制画像路径时，渲染与预检命令的 `--profile` 同样写用户给出的具体路径（例如 `--profile llm/profile/丙专用.local.json`），不要只写 `<path>` 占位符；预检命令必须使用指定画像路径，不要写成默认画像路径或其他画像路径。无材料或刚初始化的空画像也按同一主线收尾：说明入口留待以后，在最终预检时给出空画像的待办与稳定键影响（见下），不要把渲染/预检提前到资料入口之前。此时若 `answerable_fact_count=0`，说明首次运行的个人问题只进入待办，并明确点出尚缺稳定键的影响，把每个键与受限能力一一对应：尚缺稳定键 `years_experience` 的影响是不能据此回答工作年限，尚缺稳定键 `salary_expectation` 的影响是不能据此回答期望薪资，尚缺稳定键 `interview_availability` 的影响是不能据此协调面试时段；不要只列键名，不要笼统压成“资料不足”，也不要从键名推断个人答案。用户指定自定义路径时，后续相关命令明确重复携带该 `--profile` 具体路径（独立 checkout 使用默认路径者从其规则，不作此要求）。

**命令展示要求：** 回答新用户初始化或检查顺序时，始终展示完整命令文本，不把子命令缩写成 `init`、`import`、`apply`、`render` 或 `doctor`，也不省略 `doctor` 后的工作流参数。未给出用户具体值时可用占位或示例并标明先询问，但必须保留完整 `profile init` 子命令与关键参数结构（如 `--profile`、`--disclosure` 及 `--keeps-contact`/`--no-keeps-contact` 等），不因使用占位或示例判失败。至少按以下主线顺序说明完整命令文本，不要把 `profile render` 或 doctor 预检写到三个资料入口之前；定制画像路径时，所有展示命令的 `--profile` 都直接写用户给出的具体路径（例如 `--profile llm/profile/丙专用.local.json`），不要只写 `<path>` 占位符：

   ```text
   python -m cli profile init --profile <path> --disclosure "<披露句>" [配置参数]
   python -m cli profile import --from <FILE> --profile <path> --out <data/profile/候选.json>
   python -m cli profile apply --candidates <候选> --confirm-ids <ids> --profile <path>
   python -m cli profile render --profile <path>
   python -m cli doctor check --workflow unread-messages --profile <path> --json
   ```

顺序要点：确认配置 → `python -m cli profile init --profile <path> --disclosure "<披露句>" [配置参数]` → 用三个入口采集并各自产生待确认候选（对话式创建、已有简历或资料导入、外部资料导入都可用，不是不要求全部执行、更不是三选一或只走一个入口）→ 完整回显统一确认 → 只有在用户明确确认对应事实可用于回答后，才运行 `python -m cli profile apply --candidates <候选> --confirm-ids <ids> --profile <path>` 用 `--confirm-ids` 写回这些已确认事实 ID → `python -m cli profile render --profile <path>` → `python -m cli doctor check --workflow unread-messages --profile <path> --json` 预检。定制画像路径时，每条命令的 `--profile` 写具体路径（如 `--profile llm/profile/丙专用.local.json`），包括 doctor 预检命令，不要只写 `<path>`；预检命令必须使用指定画像路径，不要写成默认画像路径或其他画像路径。即使新用户眼下没有可导入的个人资料，也要按同一主线完整说明：资料入口留待以后，不编造事实、不伪造空候选，尚无已确认候选时不要声称已有事实写入；空画像的待办与稳定键影响在最终预检处说明，不要提前到资料入口之前。

首次使用时把“建立画像配置”和“沉淀个人事实”分开说明：即使用户没有个人经历，也必须在初始化前逐项询问 `disclosure`、`greeting`、`keeps_contact`、`salary_floor_k`，不能因为值有默认值或可选就略过提问。特别是 `keeps_contact`，先询问用户是否保留回复；只有问过后用户仍未选择，才使用并说明默认 `false`。用户拒绝可选项时省略其值，不得把薪资底线当作期望薪资。新用户流程说明应明确写出画像路径，并在展示的命令中统一显式带实际路径：默认画像写 `--profile llm/profile/profile.local.json`，用户指定的自定义路径直接写该具体路径（如 `--profile llm/profile/丙专用.local.json`），不要只写 `--profile <path>` 占位符；虽然 CLI 对默认路径允许省略该参数，这样能让整条流程中的目标画像清楚一致（这只是展示清晰，不改变独立 checkout 使用默认路径的规定）。没有材料时，三个资料入口、`profile import`、候选确认和 `profile apply` 是材料提供后的步骤，不要要求用户先编造或补齐经历才能初始化，也不要伪造空候选或声称已经写入事实。仍须把完整后续主线顺序说清（init → 三个入口 → 确认写回 → render → doctor 预检）；在最终预检处明确点出尚缺稳定键的影响：尚缺稳定键 `years_experience` 的影响是不能据此回答工作年限，尚缺稳定键 `salary_expectation` 的影响是不能据此回答期望薪资，尚缺稳定键 `interview_availability` 的影响是不能据此协调面试时段，同时说明 `answerable_fact_count=0` 时个人问题只进入待办；不要只列键名或从键名推断个人答案。后续命令始终沿用该画像路径，用户指定自定义路径时每条相关命令重复携带该 `--profile` 具体路径。

完整说明新用户首次初始化/检查时，按画像路径、配置询问、`profile init`、三个入口采集、候选确认与写回、`profile render`、`doctor check --workflow unread-messages` 预检的顺序组织答复，不要把 `profile render` 或 doctor 预检放到资料入口之前。三个入口（对话式创建、已有简历或资料导入、外部资料导入）都可用并各自把来源整理为待确认候选，不是不要求全部执行、更不是三选一或只走一个入口；没有材料时仍要说明三个入口各自用途并把实际采集留待材料提供后，不伪造候选或声称已写入事实。初始化前必须由用户提供 `disclosure`；`greeting` 与 `salary_floor_k` 可不提供，不得编造；`keeps_contact` 先询问，明确问过仍未选择才使用并说明默认 `false`。回答空画像的预检结果时，说明 `answerable_fact_count=0` 会使个人问题只进入待办，并明确点出尚缺稳定键的影响，分别写明尚缺稳定键 `years_experience` 的影响是不能据此回答工作年限、尚缺稳定键 `salary_expectation` 的影响是不能据此回答期望薪资、尚缺稳定键 `interview_availability` 的影响是不能据此协调面试时段；不要只列键名或从键名推断个人答案。外部资料不完整或冲突未决时保留 `needs_human`，不覆盖已有事实；后续命令始终使用同一画像路径，自定义路径时所有展示命令（含 doctor 预检）的 `--profile` 直接写用户给出的具体路径。

## 三个入口

### 入口一：对话式创建

按目标、工作经历、项目、教育、技能等板块逐段采集，奖项等按资料补充。工作经历是简历核心，必须单独采集公司/团队、岗位、起止时间、本人职责、行动和成果；即使用户只提到项目，也要追问工作经历，不能把项目当成工作经历。用户要求开始访谈且已给出的经历缺少公司/团队或岗位时，至少针对其中一个明确缺项当场提问，不要只列出“以后再补”；其他缺项可以继续标为待补。目标用于确定摘要和重点，不由岗位要求反推用户具备的经历。经历与项目分别问清背景、本人行动和结果；“一次一问”仅用于深挖不清楚的经历。用户已经给出完整资料时整体接收并结构化，不强制拆成问答。

每段整理为候选事实并标出缺项；不确定的时间、职责和数字明确以 `needs_human` 或待补/待确认标记，不臆造、不从目标岗位反推能力。收尾走下方统一确认流程。事实确认后，主动提示用户准备面试回答：围绕背景、本人职责、行动和结果组织表达，并核实数字/指标的比较基线与依据；已确认的数字应称为已核对/已确认，不要称其为待核实。事实分类和可答状态用于支撑这项准备，不是最终目的。

走查（以下均为虚构）：用户说“目标后端开发，在示例项目甲负责缓存改造，响应更快” → 整理为目标摘要及项目候选，缺少时间与结果依据 → 补问并完整回显，集中核对包括日期在内的全部数字，用户确认定性结果 → 写入同一画像 → 调用本地渲染生成 HTML。资料不全时先保留待补项为 `needs_human`，继续采集其他已知段落。

### 入口二：已有简历或资料导入

接收用户给出的简历文本、导出 PDF 或粘贴资料，先解析为候选事实，记录哪些内容来自输入、哪些缺失或识别不清。PDF 无法可靠提取时请用户提供可复制文本，不能猜测图片中的经历或数字。缺项在候选展示中标“待补”，不能把占位文字当成真实经历。处理导入材料时不要只描述“后续应回显”，而要当场实际完整回显导入材料整理出的全部候选内容（板块、候选事实、沿用已有事实、待补项、来源与全部数字），再补问职责等缺项并集中核对数字；未实际回显就不能进入确认写回。

解析结果一律先为 `needs_human`，不得因材料看起来完整就直接写入可答范围。只有在用户明确确认对应事实可用于回答后，才运行 `profile apply` 并用 `--confirm-ids` 写回这些已确认事实 ID；仅确认数字、措辞或材料看起来完整都不算确认事实可用于回答，未确认内容保持 `needs_human` 且不放入 `--confirm-ids`。对照已有事实披露重复、近似或冲突，补问后走统一确认流程。

走查（虚构）：用户粘贴“示例项目乙，处理效率提高 20%”，未给出个人职责 → 解析为项目候选并标职责待补 → 补问职责，完整回显并集中列出 `20%` 等全部数字确认 → 仅将用户确认的内容写为可答事实 → 渲染 HTML。若用户拒绝确认 `20%`，不得估数或视为默认同意；保留该候选为 `needs_human` 并不用于成品，可在用户确认“提高处理效率”后使用该定性事实。

### 入口三：外部资料导入

只整理可正常访问的公开资料或用户提供的内容。遇到登录墙、访问控制或内容不全时，改请用户提供其导出文件或粘贴文本；不得绕过登录或访问控制抓取。此后完全按入口二解析、补问和确认，公开可见不等于用户已确认；可见内容也应先作为候选核对。材料不全时不自行补全履历；与已有事实冲突且用户尚未决定时保留缺项为 `needs_human`，冲突时不得覆盖旧事实，不静默覆盖。

走查（虚构）：公开职业资料页只显示“示例机构丙”，其余内容受登录墙阻挡 → 用户提供导出文本，解析为候选经历 → 披露其中时间与已有画像冲突，补问并完整回显、集中确认全部数字 → 用户决定修正哪条后写入原画像 → 渲染 HTML。用户暂不提供完整材料时保留缺项，不将网页片段补写成完整履历；未解决的冲突维持 `needs_human`，不覆盖已有事实。

## 中文简历写作方法论

以下规则用于三个入口的整理与写作；方法借鉴 `LofiSu/OfferHunter` 的页首亮点、代表作、岗位选材、STAR 与 BOSS 场景，以及 `wanyichen06/LLMInternSkill` 的证据约束与学习项目边界，再按本项目画像合同改写。来源及取舍见 [sources.md](references/sources.md)，不直接套用外部仓库的事实或工作流。

### 先确定读者，再挑材料

先看目标 JD 要交付什么，再从已确认经历中选项目。相同经历面对不同岗位，可以突出不同模块；事实、指标口径、成果归属保持一致。没有 JD 且用户要直接出稿时，采用已确认事实中证据最强的一组，在稿外说明选材理由与仍待确认的取舍，不为等 JD 阻塞出稿。

页首姓名下一句写“最擅长什么 + 一项可核对成果或作品”，让读者立即知道候选人能交付什么。没有用户确认的优势或成果，不写强结论，把需确认的问题放在简历正文之外。姓名只用用户已提供并允许展示的值；当前渲染器输出通用标题，页首姓名与亮点由本机成品设计处理，不从身份披露字段猜姓名。

一句话自我介绍依次交代：过去做过什么、一项可公开核验的代表作、接下来想探索的方向。按证据使用“已交付”“正在做”“希望探索”等动词；愿望不能写成既有经验。没有公开代表作时在稿外询问，正文只写已确认部分，不编造作品或公开地址。

### 每个项目写四行 STAR

项目标题先写读者能识别的名称，避免只写内部代号。项目正文使用四个有内容的逻辑行，可在同一条事实的 `text` 中换行保存；不为排版拆出第二套事实源：

1. **背景（S）**：为谁解决什么问题，必要时交代业务范围或已有约束。
2. **我的职责（T）**：本人负责并交付了什么。未确认不得使用“主导”“独立实现”，参与协作也要写清本人承担的部分。
3. **行动（A）**：输入 → 关键处理 → 输出，说明关键取舍及理由；技术名词要连接到具体动作。
4. **结果（R）**：写已上线产物、实测证据或可核对指标，标明团队结果与个人贡献；指标保留比较基线、单位、范围和适用条件。

材料不足以完成其中一行时，在稿外集中补问；用户要先出稿时只交付证据完整的项目，其余说明缺口，不在成品里填“待确认”来冒充完整项目。

### 证据、归属与顺序

- 数字、时间、人数、金额、百分比都要有可核对依据，并按下方确认流程处理；没有数字时写实际交付或验收发现，不估数。团队总量与个人负责部分分别表达，不能将团队成绩全部归于个人。
- 明确区分原型、离线验证、试点、上线。离线通过不能改写为生产落地。开源学习项目不冒充工作经历；只有本人已复现、修改并留痕的工作才可作为个人项目证据，仍须标出开源来源与学习性质。若确属任职期间交付，也需确认任职关系和本人贡献后归类。
- 经历部分有正式工作经历先写工作，实习为主则实习先行。公司或团队、岗位、起止时间放在同一行；随后写职责和交付。渲染器的固定板块顺序见下方合同，此规则用于经历内部的选材、标题与顺序，不自动改画像的 `order`。
- 联系方式只放页首，由用户在本机成品中处理；手机号、邮箱、微信号禁止写入画像 `facts`，不得藏到其他字段。

### BOSS 直聘场景（可选）

用户提供 JD 文本或截图时，按岗位职责选材改写，四行 STAR 与证据口径不变。截图无法辨读的部分先核实，不猜职责。用户同时要简历和打招呼语时，先交付简历正文，再给一条可复制的打招呼语；只要其中一项就只交付该项。打招呼语只引用已确认优势和岗位关联点，本 skill 不自动发送。

## 统一确认与沉淀

1. 完整回显本次整理后的结构化资料，覆盖全部板块、候选事实、沿用的已有事实及待补项；同时展示本次新增、修改和合并方案。另集中列出全部数字逐项核对，包括日期、年限、人数、数量、金额、百分比、区间和“约”值，并标明对应事实 ID 与原始依据。收尾可一次集中确认，不强制逐条问答。
2. 数字确认与事实可答权限分开确认：某个数字被确认，不等于整条事实或全份资料都成为 `answerable`。已确认的数字应称为已核对/已确认，不要称其为待核实；确认数字后该条事实仍保持 `needs_human`，直到整条事实被明确确认可用于回答。在整条事实确认可用于回答前，不得给出可直接对外回答的含该数字示例；可以提示准备面试回答（背景、本人职责、行动、结果，并核实比较基线/依据），但要说明准备建议不等于授权该事实对外作答。用户未回复、拒绝确认或仍有歧义的部分继续 `needs_human`；不把沉默当同意。允许使用的事实范围要能从用户确认中明确对应。若用户只确认了数字或定性措辞，还没有明确确认该条事实可用于回答，则不得据此将其写成可答事实；只有在用户明确确认对应事实可用于回答后，才运行 `profile apply` 并用 `--confirm-ids` 写回这些已确认事实 ID，未确认内容保持 `needs_human` 且不放入 `--confirm-ids`。
3. 新事实默认 `handling="needs_human"`。只有用户确认该事实可用于回答后才改为 `answerable`；用户要求仅供内部参考时使用 `internal_only`。经转人工确认的事实记录 `source="human_confirmed"` 与实际确认时刻的 `verified_at`（建议 ISO 8601 带时区时间戳），不得预填或虚构确认状态。未确认候选不得标成人工已核验。
4. 每条事实维护稳定 `id`、非空 `topic` 和 `text`。`id` 遵循 `^[a-z][a-z0-9_]*$`，最长 80 字符；`topic` 最长 120 字符，`text` 最长 2000 字符。先检查现有 ID，不碰撞、不因措辞变化重新编号。重复或近似事实先披露差异并请用户决定是否合并，确认后沿用存留事实的 ID；冲突未决不静默覆盖，也不新增一条矛盾的可答事实。
5. 使用下表设置 `section` / `order`。`order` 是非负整数，只在同板块内排序；新增事实排在该板块尾部，已有事实重排须用户确认。旧事实缺少排序值时先展示排序方案，不擅自重排。字段兼容旧画像而可缺省，本次新增简历事实应明确归类。
6. 保持 `schema_version=1`、`source.kind="fact_list_markdown"`。更新既有画像时不顺带修改身份披露、固定招呼、`keeps_contact` 或薪资底线；新建画像时这些业务配置只在“新用户引导”初始化阶段经用户确认设置，之后变更须单独确认。`source.revision`/`source_revision` 由 `profile apply` 的写回管线推进，不要手工改号。事实总数不得超过 500，不能为满足上限静默删除旧事实。
7. 统一确认后走 canonical 写回：只有在用户明确确认对应事实可用于回答后，才运行 `python -m cli profile apply --candidates <候选> --confirm-ids <ids> --profile <path>` 并用 `--confirm-ids` 写回这些已确认事实 ID；仅确认数字、措辞或材料看起来完整都不算确认事实可用于回答，未确认内容保持 `needs_human` 且不放入 `--confirm-ids`。它先校验完整新画像，再备份、原子替换画像并生成 canonical JSON，失败时恢复画像；不要手工编辑画像 JSON 或绕过 CLI 落盘。向用户说明确认后哪些事实可答、哪些仍待补，再进入渲染。这里是本机资料整理，不调用真实业务工作流。
8. `profile apply` 已生成 canonical ResumeData JSON 到 `data/resume/<stem>-resume.json`；再用 `profile render` 生成 HTML。向用户同时回报相对路径和绝对路径，并说明 JSON 与 HTML 都是派生副本，profile 仍是唯一长期事实源。

| `section` | 内容与边界 |
|---|---|
| `summary` | 已确认的求职目标、职业概述与优势概括；不从 JD 生成未经证实的能力 |
| `education` | 学校、专业、学历及教育时间等真实教育背景 |
| `experience` | 任职经历、职责、本人行动及工作成果 |
| `project` | 项目背景、个人角色、行动与结果，不把团队成果全部归个人 |
| `skill` | 有依据的技术、工具、语言与能力；不自行扩充熟练程度 |
| `award` | 已确认的奖项、荣誉及证书 |
| `other` | 上述板块之外且用户确认需要保留的事实 |

表达成果时采用“行动—结果”，例如“梳理示例任务的重复步骤，减少人工重复操作”（虚构），不强制每条含数字。不杜撰经历或数字；无数字依据时保留经确认的定性描述，或请用户确认有依据的近似值并明确写“约”，不得自行估数写入。

`Profile` 拒绝联系方式类事实 ID、事实文本中的电话和邮箱等内容；身份披露也有联系方式校验。不要将手机号、邮箱或微信号写进 `facts`，也不要通过换 ID、拆字或塞进其他字段规避。导入时先剔除联系方式，回显不包含这些值；简历成品如需联系方式，由用户在本地成品处理环节另行加入，本 skill 不将其沉淀为画像事实。

## 渲染与成品边界

先完成结构化和确认，再运行 canonical 命令渲染：`python -m cli profile render [--profile <path>] [--template default] [--out <DIR>]`，生成 HTML 与 canonical JSON 并回报路径。其底层规范接口仍是 `llm.resume_html.render_resume_html(profile, *, template="default") -> str`（输入经过校验的 `Profile`，输出单文件 HTML 文本，省略 `template` 与原调用兼容）。HTML、canonical JSON 与模型 profile 投影必须同源于同一批已确认事实；若三者不一致，以 profile 为准并用 `profile render` 重新生成另外两者。

渲染仅使用 `handling="answerable"` 且非指针事实（指针事实不渲染）；只将用户已确认用于展示的事实用于成品，未确认或内部备注不应泄露。HTML 与 ResumeData JSON 都是派生内容：直接改 HTML 或 JSON 不改变画像事实，也不扩大模型可回答范围；若内容修改涉及事实，回到同一画像走更新与确认。模型回复继续仅使用 `handling="answerable"` 的现有投影，渲染/模型投影不扩大可答范围。按 JD 调整只能选择、突出或在用户确认后重排有依据的事实，不为匹配岗位编造经历、技能或数字。

## 后续更新与追加

1. 先读取用户指定的现有 profile 与 canonical JSON（默认 `data/resume/<stem>-resume.json`）；JSON 缺失或与 profile 投影不一致时，先运行 `python -m cli profile render --profile <path>` 以 profile 重新生成，再继续。新材料先经 `profile import` 生成候选，完整回显候选与 canonical 条目之间的新增、更新、移除差异（必要时可用底层 `diff_resume_data(old_data, new_data)` 辅助比对）并等待用户确认。
2. 确认后运行 `python -m cli profile apply --candidates <候选> --confirm-ids <ids> --profile <path>`（底层仍是 `apply_resume_data` 语义，不要手工调用后自行落盘）：追加使用新 ID；更新保留原 ID；从旧 canonical 移除的事实不物理删除，改为 `internal_only` 退役。只有明确确认可用于回答的 ID 标为 `answerable`/`human_confirmed`；未确认一律降为 `needs_human`，不得沿用旧确认标记。
3. `apply` 已推进 revision 并生成 canonical JSON；需要成品时再运行 `profile render` 以同一 profile 重新渲染正式版 HTML。编辑版 HTML 只是草稿；改字必须经过本流程确认并回写 profile，禁止直接把编辑版内容当成事实。

## HR 追问补充闭环

入口是 `inbox show` 提供的 `missing_fact_keys`，或 HR 新消息里明确提出的问题。说明写回路径时至少点名一个认可入口：跨会话汇总通过 `profile pending` 生成模板（`python -m cli profile pending [--db <PATH>] [--profile <path>] --out data/profile/pending.json`），或单条会话通过 `inbox supplement` 导出问题（`python -m cli inbox supplement [--item ITEM]`）；用户回答并明确确认后，在模板中填入 `text` 与 `confirmed`（格式 `{"answers":[{"fact_id":"years_experience","text":"...","confirmed":true}]}`），运行 `python -m cli inbox supplement --answers-file data/profile/pending.json --profile <path>` 回写 profile 并生成 canonical ResumeData JSON。用户已经明确同意用于回答的稳定事实（如 `years_experience`）直接作为已确认事实写回，不要求再次确认是否可用于回答，也不再次追问“是否更新 profile”（明确同意用于回答或已确认 answers-file 的 `confirmed:true` 即构成写回授权）；只有用户仅提供答案/补充信息、尚未明确同意沉淀进 profile 或用于回答时，才先主动询问是否整理更新进 profile。未确认答案不得标为 `answerable`（保持 `needs_human`）。案例未给出具体数值时请用户填写或提供该数值。需要深挖依据时一次只问一个问题；新事实键优先沿用稳定键，例如 `years_experience`。薪资期望默认保持 `needs_human`，只有用户明确确认可用于回答时才可标为 `answerable`；未确认答案不得标为可答。

补充只让后续决策能够引用这些事实，不会处理或发送当前 inbox 待办，也不会自动结清 HR 待办；followup 仍为 pending，待办仍须通过既有 `inbox reply` 或 `dismiss` 显式处理。若事实需要用于正式简历，再按“后续更新与追加”重渲染 HTML。

### 交互后主动询问是否更新 profile（agent/bot 必须遵守）

以下任一交互只要带出可能沉淀的新个人事实、答案、经历、技能、期望、可面试时段或偏好，agent/bot 都要主动用白话、脱敏询问用户：“要不要把这部分内容整理更新到 profile，供下次自动回复引用？” 一次只问与本次新增事实相关的问题，不粘贴真实画像、聊天正文或凭据，不做冗余打扰；不能默默不问，也不能自动直接修改画像。例外优先：若用户已经明确同意用于回答的稳定事实（或确认 `confirmed:true`、明确要求把答案补进画像），直接按 HR 追问补充闭环写回，不再重复询问是否更新 profile。

- `inbox reply` 人工回复 HR 成功后（无论自动审核是否触发），回复中带出的新个人事实/答案。
- 处理 HR 追问/缺失事实时：`inbox show` 出现 `missing_fact_keys`、`profile pending` 或 HR 新消息提出个人问题，用户给出答案或补充信息后；必要时按上文走 `inbox supplement` 导出问题并在用户明确确认后回写。
- `auto run` 返回 `needs_user` / `review_required` / `unknown_quarantine` / `device_disconnected`，或 Inbox 有 `review:<id>` 待审核项，在与用户交互解释、纠正或决定时用户提供了新的个人事实/偏好/关键信息。
- 处理 Inbox 待办/审核项（`inbox dismiss --note`、`inbox verify`、`inbox reply`、`inbox reconcile` 等）时，用户说明了原因、补充了答案或纠正了事实。
- 普通对话中用户主动提供或更正个人事实、经历、技能、期望、可面试时段等（例如 `years_experience`、`salary_expectation`、`interview_availability` 或其他可答事实），且可能影响后续自动回复时。

用户同意更新时才按来源生成待确认候选（顺序固定为：主动询问 → 用户同意更新 → 生成候选并完整回显 → 用户明确确认哪些事实可用于回答 → 写回；生成候选放在用户同意之后属正确步骤）：人工已核验的 `inbox reply` 发送记录用 `python -m cli profile extract [--db <PATH>] [--profile <path>]` 生成含 canonical 条目与新 `ext_` 条目的完整候选快照（默认 `data/profile/candidates-extract.json`，同一答复只抽一次）；缺失稳定键/HR 追问按上文用 `inbox supplement` 或 `profile pending` 模板 + `inbox supplement --answers-file` 回写已确认答案；普通对话/其他资料走 `resume-interview` 或 `python -m cli profile import --from <FILE> --profile <path> --out <候选>` 等资料确认流程。`profile extract` 仅从人工已核验 `inbox reply` 记录抽取，不能抽取普通对话、Inbox note 或未读模型草稿；auto run 停机交互中用户口头或 dismiss note 补充的新事实、普通对话或 Inbox note 等没有人工已核验 `inbox reply` 记录，不要走 `profile extract`，应走 `inbox supplement`/`profile pending` 模板 + `answers-file` 或 `resume-interview`/`profile import` 候选/资料流程。未读模型草稿不是事实来源，不能作为候选来源或事实依据，不从未读草稿生成候选。候选/补充内容必须完整回显/完整展示给用户确认（尚未实际生成候选文件时说明生成后会完整回显即可，不编造候选或事实 ID）；只有用户明确确认哪些事实可用于回答后，才运行 `python -m cli profile apply --candidates <快照> --confirm-ids <保留的 canonical ID…>,<选中的 ext ID…> --profile <path>` 写入 `answerable` 事实（或按 HR 追问闭环用答案文件确认回写已明确同意用于回答的稳定事实），未选中的条目保持 `needs_human`（待确认；继续待确认/保持待确认等等价表达均可）；`--confirm-all` 仅用户明确全选时使用并提醒核对数字/日期。绝不自动 apply 或写入 profile，不得把抽取结果或候选当已确认事实。确认写入后，下次未读自动回复才可引用这些事实。若缺的是稳定事实键问题，按上文“HR 追问补充闭环”处理。

用户不同意更新时：profile 保持不变、不生成候选（不生成候选快照、不发起提取或整理候选等等价表达均可），本次人工回复仅保留聊天/发送记录；不把未确认内容写成 `answerable`，不从未读模型草稿生成候选，不在后续同一未变内容上反复追问或自动写入。该询问只是对可沉淀事实与画像可答权限的确认，不是启动审批，不得阻止或拖延用户已下达的真实命令。若用户将来主动改变决定，才重走询问与候选流程。

`auto run` 返回 `needs_user` / `review_required` / `unknown_quarantine` / `device_disconnected`，或 Inbox 有 `review:<id>` 待审核项时，交互边界不变：先用白话向用户说明原因与选项、等待用户明确选择，不静默停止、不替用户自动批准、不重放 unknown；按用户选择执行 `inbox dismiss review:<id> --note ...`/`doctor check`/`inbox verify`/`inbox reconcile` 后重跑 `python -m cli auto run --serial SERIAL`；不得在审核项未处理时继续 `cleanup --delete`/`new_jobs`。交互中用户提供新的个人事实/偏好时，同时按本节主动询问是否更新 profile 并走上述候选/确认流程，不改变停机处理边界；注意该场景用户口头/审核项说明中的补充通常没有人工已核验 `inbox reply` 记录，不要走 `profile extract`，缺失稳定键走 `inbox supplement`/`profile pending` 模板 + `answers-file`，其他资料走 `resume-interview`/`profile import` 候选整理；未确认内容保持 `needs_human`（待确认）、不标为 `answerable`，不自动写入；不从未读模型草稿生成候选（未读模型草稿不是事实来源）。

## 版式选择（default / timeline / modern + vendor 参考）

| 参数 | 中文版式 |
|---|---|
| `template="default"` | 现有中文单栏，保留原 HTML 与 CSS 字节输出 |
| `template="timeline"` | 时间轴单栏，A4 与中文字体栈，正文左对齐、行高约 1.7 |
| `template="modern"` | 双栏，技能、教育、奖项与认证（现有 `award` 板块）置于侧栏；A4 与中文字体栈 |

未指定版式时用 default；用户已选版式直接使用，拿不准时按岗位和阅读场景推荐一版。未知参数抛出 `ValueError("resume_template_unknown")`，不静默回退。
版式只改变展示布局，不修改画像事实或事实确认状态，不扩大也不改变可答范围；渲染仅使用 `handling="answerable"` 且非指针事实（指针事实不渲染），版式选择不改变画像事实或确认状态，渲染/模型投影不扩大可答范围。用户询问版式是否改变画像或可答范围时，明确说明这一点。

不同模型可在 `llm/resume_html.py` 的集中样式表 `_TEMPLATE_STYLES` 新增设计；共用 HTML 头与正文渲染，不复制三套渲染代码。新版式必须保持以下合同：

- 只渲染 `handling="answerable"` 且非指针事实；不要再要求额外的确认状态。板块按 `_SECTIONS`（summary、education、experience、project、skill、award、other）保持文档顺序，板块内按 `order` 稳定排序。
- 全部事实文字转义；空板块整块省略；同输入同输出，不改画像、不执行 I/O。
- 单文件、内联 CSS，无 `<script>`、外链 `src/href`、外部字体或资源。新样式采用 A4 与雅黑/苹方/思源黑字体栈、约 1.7 行高、正文左对齐；小节标题不用 uppercase 或大字距。default 保留旧 CSS 以保证输出兼容。

### vendor 只读参考（可选）

用户需要额外视觉设计时，可参考 `references/vendor/offer-toolkit/`（MIT，12 套模板），按上述中文合同改造派生 HTML，保留许可声明，不修改 vendor 正文。英文模板并非三个内置参数的别名：

- 单栏参考：Classic、Ledger。
- 侧栏与时间轴参考：Modern、Executive、Timeline。
- 创意参考：Atelier、Swiss、Editorial。
- 头像参考：Photo Corporate、Photo Minimal。

只用同一画像的已确认事实；需要补事实时回统一确认流程。模板示例的姓名、公司、联系方式和数字必须全部替换或删除，不能留下占位值；缺资料的栏目整块删掉，不为套模板补造信息。不要写 `references/vendor/offer-toolkit/schema/resume-data.md` 或其他并行事实文件。

## 交付自检与成品路径

交付前逐项核对：

- 每个保留项目的背景、本人职责、行动、结果四行齐全，职责可以独立读懂；缺项在稿外说明并补问。
- 页首亮点和一句话介绍有确认依据，动词与原型/离线/试点/上线状态一致。
- 数字、基线、单位、范围、时间与归属和确认事实一致，团队结果未冒充个人贡献。
- 空栏目整块剔除；示例值与占位内容全部替换或删除；联系方式只由用户在本机页首处理。
- 新画像已运行 `doctor check --workflow unread-messages --profile <path> --json` 且预检通过；可答事实为 0 或关键稳定键缺失时已向用户明示影响。
- 身份披露、招呼、`keeps_contact` 与薪资底线均已向用户确认；未提供招呼时画像中不存在模板虚构示例句；自定义画像路径已告知后续命令须重复带 `--profile`。
- 成品保存在下方本机忽略路径，交付同时给出相对路径与绝对路径。

所有版式的成品写到本机忽略目录，文件名以 `profile render` 的输出为准（默认 `<stem>` 为画像文件名去掉 `.local`）：

```
data/resume/<stem>-resume-<版式>.html
```

> 已生成 `data/resume/<stem>-resume-<版式>.html`（相对仓库根目录；完整路径是 <绝对路径>）。单文件，双击即可打开。
> 转 PDF：浏览器 Ctrl/Cmd+P → 目标选“另存为 PDF” → 边距 None 或 Default → 勾选“背景图形”。

回复里必须同时给出**相对路径与绝对路径**，并说明该文件是派生展示、不是画像事实来源；后续要回复 HR 或改内容，仍回到画像走确认流程。画像建好/补好后回 `job-agent-onboarding` 复检（只读 `python -m cli doctor check`，需要未读模型时用 `python -m cli doctor check --workflow unread-messages`）再选动作；本 skill 完成标志是已确认画像在位且预检影响已说明，不以简历文件生成冒充已可答。

## 隐私与发送边界

真实输入资料、候选整理、画像与派生成品只留在本机忽略目录：画像位于 `llm/profile/*.local.json` 或 `llm/profile/private/`，导入文件与 HTML 等可放 `data/`；写入前确认目标受忽略规则保护，不写到公开 skill、示例或版本库正文。本 skill 中所有示例均为虚构。

访谈本身不授予发送权；访谈、导入、事实确认和生成 HTML 均不授予任何发送权。发送必须走项目已有的独立授权流程（如独立授权 CLI，参见相邻的 [Job-Agent 快速参考](../job-agent-quick-reference/SKILL.md)）；本 skill 不授予任何发送权，不自动启动设备，不自动发送，不要从资料整理自动启动设备或发送操作。联系方式不写入 facts、不复述，若页首需要，只留给用户在本机成品处理中另行加入。不得引入匹配分数或阈值作为发送判据。
