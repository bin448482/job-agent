# job-agent 剩余验收任务实施计划

2026-12-25 规划稿。本文用于收口“确定性验收口径切换后还剩哪些验收问题”以及对应实施方案；本文是计划与验收口径说明，不是任何能力已经通过验收的证明。历史真机运行记录、离线评估轮次和回放结果均按本机证据保留，不把离线/回放结果冒称为“真机通过”。2026-12-28 近期真机测试缺口整改见 [测试体系增强实施计划](job-agent_测试体系增强_实施计划.md)。

## 一、验收口径（已确认）

验收通过以**确定性验收门禁**判断，不依赖真实手机、真实 HR 回复、真实职位状态、真实会话历史或外部模型随机输出：

1. **工作流合同测试**：设备接口注入 `FakeDevice`/`ScriptedDevice` 与固定场景夹具，模型客户端使用固定 stub，覆盖语义分支、授权开关、审核 hold、`needs_review`、unknown 不重放、异常恢复与自动调度；断言输出 JSON、数据库/审计记录和副作用次数。
2. **页面解析与回放测试**：固定合成/脱敏页面夹具经 `tests/replay/` 与 `scripts/replay_gate.py` 校验解析、定位、页面分类和证据配对。合成夹具可提交测试目录；真实页面录像、catalog 与真实 HR 数据只留本机忽略目录。
3. **真机设备层测试**：直接连接测试手机，不使用模拟器，也不新增夹具 App；只验证 ADB 设备发现/绑定、读屏/截图、点击/滑动/输入、输入法恢复、设备锁、断开/重连等设备原语与错误合同，不依赖真实 HR 内容。
4. **离线合成黄金集**：使用固定提示词版本与合成 HR 回复、市场、skill 黄金集，按各自离线校验/正式评估流程验证模型语义与话术质量。

**不作为验收通过必要条件的内容**：真实 BOSS 手机运行只作为现场观察、发布冒烟或问题发现渠道；遇到问题后转成新的确定性场景夹具和修复任务，再在门禁中回归，不要求真实 HR 恰好说出某种话、真实职位恰好出现某种状态或真实会话恰好满足某类删除条件。

## 二、当前基线（2026-12-25 本机核实）

以下结果只说明本机当前门禁执行状态：

| 门禁/校验 | 当前结果 |
|---|---|
| `python -m unittest discover -s tests -v` | 1192 收集（含 `test_workflows` 339、`test_cli` 252、`test_boss_messages` 131、`replay` 75、`test_market` 60、`test_database` 29、`test_hardening` 23、发现守卫 2 等）；本工作树 1145 通过、47 个缺本机回放语料 skip、0 失败（本地与 CI 同一根入口） |
| `python scripts/replay_gate.py --full` | 与根 unittest 同入口（`discover -s tests`）；带本机 `data/` 语料时 skipped=0、failed=0、result=passed、coverage=complete，本工作树无本机语料 1192 收集、47 skip、failed=0 |
| `python evals/promptfoo/validate_offline.py` | PASS，22 个 HR 合成案例 |
| `python evals/market/validate_offline.py` | PASS，20 个 JD 抽取案例、6 个画像映射案例 |
| `python evals/skills/validate_offline.py` | PASS，四套 skill 共 73 个案例 |

回放语料本机状态：审核/预筛标签帧 251；严格读动作全部通过（`inspect_page 18/18`、`read_conversation_list 10/10`、`read_conversation 3/3`、`capture_recovery_evidence 18/18`、`read_job_list 2/2`）；筛选面板、清理菜单、删除确认框结构断言通过；dialog 候选由自包含合成严格 dialog 夹具覆盖。

历史补充：本地 `data/evals/` 存在 2026-12-20/12-21 的 HR 正式评估目录（12-21 第 1 轮 22/22 通过），以及 2026-12-24 的 skill 评估运行目录。以上历史记录不替代当前版本提示词/文档变更后的复验结论。

环境边界：新克隆/worktree/CI 缺 `data/` 语料时，依赖本机语料的回放测试仍会显式 skip（属于未覆盖而非通过，这是环境边界，不是本机门禁 skip）。CI 现已在 lint job 追加只读 `python scripts/sync_skills.py --check`、在 tests job 的根 unittest 后显式运行 `python -m unittest discover -s tests/test_hardening -v`（23 个纯合成加固测试）并运行三条不读 `.env`、不联网模型的离线校验（`evals/promptfoo/validate_offline.py`、`evals/market/validate_offline.py`、`evals/skills/validate_offline.py`），仍不运行 `replay_gate.py`、不读本机 `.env`/语料/画像/数据库，也不替代直连手机设备层测试。

### 执行状态（2026-12-25）

- **R1 文档与 Skill 同步：已完成**。文档/索引/Skill 三处副本已统一到确定性验收口径；Skill 与黄金集同步合并提交 `238aaec0783912b4c90300df4d733596b5410378`（含 `aa7479e473d42e507dc9c6a90aa3914ee3c3397e`、文档同步 `37b411fdf50efd375f6913e23c2cb81f023fa5ce` 与 `43a3586d0fcb840bc6ac637f242953ac38efbc4c`）。受 R1 文本变更影响的 `job-agent-onboarding`、`job-agent-quick-reference` 正式评估已随 R3 于 2026-12-25 执行，未达既有门槛（见 R3 状态；用户 2026-12-25 明确记录豁免，不计为通过）；`python evals/skills/validate_offline.py` 离线校验通过。
- **R2 回放 dialog skip：已完成并在主工作树验证**。补充自包含合成严格 dialog 夹具提交合并 `d9c34ca1f74866a7ad06748eef02c1beaf4cc332`（分提交 `4ca8cc30e00129ae1f4635ae0cfcf3b2a8816d1b`）；`tests/replay/test_candidates_replay.py` 的 `DialogCandidateReplayTests` 两个 dialog 测试通过，`python scripts/replay_gate.py --full` 在主工作树带本机 `data/` 语料下为 skipped=0、failed=0、result=passed、coverage=complete（当前基线 1192 收集）。
- **R3 最新 HR 提示词与受影响 skill 正式评估：已执行三轮，未达既有门槛；用户 2026-12-25 明确记录豁免（不修复/不复跑，不计为通过）**。2026-12-25 按正式流程执行三组合成三轮评估，结果仅留在本机忽略目录：HR 最新提示词 `data/evals/formal-20261224T170229Z`（第 1 轮 `single_jd_architect_role_001` 的 `missing_fact_keys`/`response_mode`/`human_reason_codes` 硬断言失败，第 2、3 轮硬断言全过；门槛要求每轮硬断言全过）；`job-agent-onboarding` `data/evals/skills/job-agent-onboarding/20261224T170351Z`（rubric 通过 17/16/16，门槛每轮至少 18；`auto-run-needs-user-facts-profile-offer`、`unread-five-default-authorizations` 三轮重复失败）；`job-agent-quick-reference` `data/evals/skills/job-agent-quick-reference/20261224T170351Z`（rubric 通过 20/20/20，门槛每轮至少 21；无三轮重复失败案例）。未放宽断言、案例或门槛，R3 保持未通过；**用户于 2026-12-25 明确决定记录豁免：接受未通过事实、不修复不复跑，豁免不等同于通过、不冒称全部通过**；不删除失败结果与证据路径。
- **R4 直连手机设备层测试与留档：已完成（2026-12-25，基于本机脱敏证据）**。六项清单全部通过：发现/绑定（唯一 `device`、`get_state=ready`）；只读 doctor（`adb_host`/`adb_connection`/`bound_device` 全 ok，无 `unauthorized`/`offline`）；读屏/截图尺寸（UI XML 非空且有效、PNG 签名与 1080×2400 屏幕尺寸配对）；点击/滑动/文本输入与输入法恢复（含默认 FlyIME 限制记录、ADBKeyBoard 核对及恢复 FlyIME 的追加验证，前序 02 的 `adb_input` 失败由 03 追加验证闭环）；设备锁（同 serial 互斥返回 `device_busy`，释放后可重新获取）；断开/重连（断开时 0 设备、`get_state=disconnected`、只读探针 `command_failed`；重连后唯一 `device`、`get_state=ready`，只读读屏/截图成功）。证据保存在本机忽略目录 `data/acceptance/2026-12-25-device-layer/`（01–04 前序项、05 断开/重连），不含序列号、原始 XML/截图/正文；重连验证未重放任何业务动作，发送/删除次数为 0。
- **R5 CI/本机回放可复现边界：文档/本地边界收口完成（2026-12-25），main 已推送（`7391d35` 及本记录后续提交），云端 Actions 实际结果待确认/后续核查**。CI 已加入 lint job 只读 `python scripts/sync_skills.py --check`、tests job 显式 `python -m unittest discover -s tests/test_hardening -v` 与三条不读 `.env`、不联网的离线校验（`evals/promptfoo/validate_offline.py`、`evals/market/validate_offline.py`、`evals/skills/validate_offline.py`），仍不运行 `replay_gate.py`、不读本机 `.env`/语料/画像/数据库，skip 不算覆盖通过；本机/CI 边界与 README/CONTRIBUTING/测试验收体系说明已同步；最终验收记录已在 [测试验收体系说明](job-agent_测试验收体系_说明.md) 本机收口（含未通过项与残留）。云端 Actions 实际执行结果仍以 GitHub 为准待确认/后续核查。

## 三、剩余问题与实施方案

### R1 文档与 Skill 验收口径统一

**执行状态（2026-12-25）**：文档/Skill 同步已完成（合并 `238aaec0783912b4c90300df4d733596b5410378`）；受影响的 `job-agent-onboarding`、`job-agent-quick-reference` 正式评估已随 R3 执行，未达既有门槛（见 R3 状态；用户 2026-12-25 明确记录豁免，不计为通过）。

**目标**：消除仓库内“只以实机验证结果判断”“尚未实机复验”“离线不等于真机通过”等旧口径与已确认的确定性验收口径的冲突，所有当前文档、用户说明、测试说明和 skill 对同一套语义保持一致。

**范围与步骤**：

1. 以根 `AGENTS.md` 第五节的确定性验收约定为准，核对已改内容并保持第三部分全局规则区不变。
2. 更新 `README.md` 当前状态、能力表、命令表、验证章节、边界与限制，删除“必须凑齐真实 HR/职位/删除场景才能验收”的表述；历史真机记录保留为“现场运行记录”。
3. 更新 `docs/AGENTS.md` 索引与适用约束；更新 `docs/job-agent_新用户使用说明.md`、`docs/job-agent_新用户引导_说明.md`、`docs/job-agent_黄金测试集与话术定制_使用说明.md`、`docs/job-agent_回放语料库_实施计划.md`、`docs/job-agent_提示词与Skill自动优化_实施计划.md`、各 BOSS 工作流实施计划与 `docs/job-agent_公开发布前审核与整改_实施计划.md` 的当前口径说明（历史快照本身不冒充当前结论）。
4. 更新 `skills/job-agent-onboarding/SKILL.md`、`skills/job-agent-quick-reference/SKILL.md`（及需要同步的 `references/`、`AGENTS.md` 索引），说明真机运行仅作现场观察/冒烟；运行 `python scripts/sync_skills.py sync` 同步 `.claude/skills/` 与 `.agents/skills/` 副本，确认三处同名文件内容一致。
5. 检查 `evals/skills/` 中与验收边界有关的合成案例描述；仅在口径冲突时同步调整，不删除核心安全/授权/隐私/unknown/不编造断言，不降低 rubric 门槛。
6. 更新 `CONTRIBUTING.md`、`.github/` 说明、`evals/AGENTS.md` 与相关 README/索引中的旧口径，确保“CI 通过不等于完整本机回放覆盖”等边界清楚。

**验收标准**：

- 当前文档和 skills 中不再存在把真机运行/真实 HR 场景作为验收前置条件的表述；历史审核快照若保留旧文字，明确标注为历史不再适用。
- `git grep -n "只以实机验证结果判断\|实机验收为准\|尚未实机复验\|离线.*不等于.*真机"` 的命中逐项复核并处理。
- 三处 skill 副本一致；`python evals/skills/validate_offline.py` 通过。
- 若 skill 生效文本或评估案例变化，按项目流程补跑受影响 skill 的正式评估；不削弱既有断言。

**依赖与风险**：不依赖手机。修改 skill 会影响后续 skill 评估基线，必须同步副本并记录是否有正式评估复跑；仅改文档时保持最小改动，不借机改业务行为。

**估算**：离线 0.5–1 人日，可与其他离线任务并行（注意避免与 R2 同时改同一 `tests/AGENTS.md` 索引产生冲突）。

### R2 回放门禁 1 个 skip 收口

**执行状态（2026-12-25）**：已完成并在主工作树验证（合并 `d9c34ca1f74866a7ad06748eef02c1beaf4cc332`，分提交 `4ca8cc30e00129ae1f4635ae0cfcf3b2a8816d1b`）；合成严格 dialog 夹具（`DialogCandidateReplayTests`）通过，回放门禁带语料 skipped=0、failed=0、result=passed、coverage=complete（当前基线 1192 收集）。

**目标**：消除根测试与回放门禁中的 `skipped=1`，让 `replay_gate --full` 达到 `failed=0`、`skipped=0`、`coverage=complete`。

**现状与定位**：

- 唯一 skip：`tests/replay/test_candidates_replay.py` 的 `test_dialog_candidates_when_reviewed_frames_exist`，原因 `zero_strict_fixture`。
- 原因：本机语料中没有严格标签的 `page_type="dialog"` 帧；筛选面板、清理菜单、删除确认框属于覆盖层，结构断言走其他类别。`dialog_candidates` 解析逻辑本身有单元测试覆盖，但回放门禁记录为覆盖不完整。

**实施方案**：

1. 在 `tests/replay/` 增加自包含合成 dialog 夹具（纯合成 XML、最小有效 PNG、有效临时 catalog 元数据，`page_type="dialog"`、严格标签来自 `confirmed` 或测试夹具审核字段），不引入真实语料、真实联系人、真实聊天或模型调用。
2. 调整或用例补充 `test_dialog_candidates_when_reviewed_frames_exist`：有本机严格 dialog 帧时继续用真实审阅帧断言；无本机帧时使用自包含合成严格 dialog 帧断言候选 ID、四元 bounds 与 `ambiguous` 布尔结构，保证新克隆/CI 也能执行，不再 skip。
3. 核对测试仍满足 `tests/replay/AGENTS.md` 的隐私与只读约束：不得调用 ADB/网络/真实模型，不得写正式业务库；合成帧不得伪造真实身份或真实聊天内容。
4. 同步更新 `tests/replay/AGENTS.md`、`tests/AGENTS.md` 的测试说明与覆盖计数（若有方法数/场景数变更，明确记录新增原因）。

**验收标准**：

- `python -m unittest discover -s tests -q`：通过且 `skipped=0`。
- `python scripts/replay_gate.py --full`：`failed=0`、`skipped=0`、`coverage=complete`（以实际执行输出为准）。
- `python -m unittest tests.replay.test_candidates_replay -v`：无 skip，合成用例自包含通过。
- diff 中不包含真实页面录像、真实聊天或 `data/` 内容。

**依赖与风险**：不依赖手机。需先核对 `dialog_candidates` 所需真实 XML 结构，避免为了消灭 skip 而制造不具代表性的假契约；如确认为已知非适用限制，可退而记录为“显式豁免并保留 skip 说明”，但默认优先合成覆盖，且不得把 skip 当通过。

**估算**：离线 0.5 人日。

### R3 最新 HR 提示词正式评估对齐

**执行状态（2026-12-25）**：已按正式流程执行三组合成三轮评估，均未通过既有门槛，未完成；**用户 2026-12-25 明确记录豁免（接受未通过事实、不修复复跑，不等同通过、不计为通过）**。HR 最新提示词结果目录 `data/evals/formal-20261224T170229Z`（第 1 轮 `single_jd_architect_role_001` 的 `missing_fact_keys`/`response_mode`/`human_reason_codes` 硬断言失败，第 2、3 轮硬断言 22/22 全过；门槛要求每轮硬断言全过）；`job-agent-onboarding` 结果目录 `data/evals/skills/job-agent-onboarding/20261224T170351Z`（rubric 通过 17/16/16，门槛每轮至少 18；`auto-run-needs-user-facts-profile-offer`、`unread-five-default-authorizations` 三轮重复失败）；`job-agent-quick-reference` 结果目录 `data/evals/skills/job-agent-quick-reference/20261224T170351Z`（rubric 通过 20/20/20，门槛每轮至少 21；无三轮重复失败案例）。既有断言、案例与门槛未放宽，R3 保持未通过，失败结果与证据路径保留不删除；结果明细见 [测试验收体系说明](job-agent_测试验收体系_说明.md)。

**目标**：确认当前 `hr_decision` / `holding_message` 提示词版本的模型质量评估记录与代码一致，闭环历史上“提示词变更晚于最近正式评估目录”的缺口。

**现状**：

- 近期提交 `74473eb` 修改了身份披露相关提示词与离线校验，`evals/promptfoo/validate_offline.py` 通过。
- 本地正式 HR 评估目录最新可见为 `data/evals/formal-20261221T114037Z`（12-21 第 1 轮 22/22 通过）；未看到 12-24 变更后的更新正式评估目录。

**实施方案**：

1. 核对当前提示词版本/哈希与 `.env` 合成评估配置；确认只读取该配置，不打印密钥。
2. 在用户确认可进行模型调用（仅合成数据、不操作手机）后，按 `evals/promptfoo/README.md` 运行正式三轮评估（`python evals/promptfoo/run_formal.py --rounds 3`，参数以当前帮助为准）。
3. 校验三轮结果满足既有门槛并记录本次本地结果目录、提示词版本/哈希与通过摘要（保留在忽略的 `data/evals/`，不提交原始模型输出）。
4. 若失败：按既有维护者流程新增/修正纯合成案例或提示词，递增提示词版本、复跑 `validate_offline.py`、单元测试与正式三轮；不得降低硬断言或 rubric 分母。
5. 若你明确决定“本轮只做离线校验并豁免正式模型复评”，在验收记录与 R1 对应文档中注明豁免依据和适用范围，不能写成已通过正式评估。

**验收标准**：

- 最新提示词版本有对应的三轮正式评估记录且通过；或存在你明确确认的豁免记录。
- `python evals/promptfoo/validate_offline.py` 通过；`python -m unittest discover -s tests -q` 通过。
- 不提交真实密钥、模型原始回答或 `data/evals/` 产物。

**依赖与风险**：不依赖手机；依赖可用模型端点与外部调用授权。模型本身有随机性，必须按既有三轮门槛而不是单轮结果判定；若本轮 R1 也修改了 skill，则另按 skill 评估流程复跑受影响项。

**估算**：离线模型执行约 30–90 分钟（视端点耗时），若失败再按校准轮次追加。

### R4 直连手机设备层测试与留档

**执行状态（2026-12-25）**：已完成，本机脱敏证据见 `data/acceptance/2026-12-25-device-layer/`（01–04 前序项与 05 断开/重连）。六项清单：1) 发现/绑定：唯一 `device`、`get_state=ready`；2) 只读 doctor：`adb_host`/`adb_connection`/`bound_device` 全 ok；3) 读屏/截图尺寸：UI XML 非空有效、PNG 签名与 1080×2400 尺寸配对；4) 点击/滑动/文本输入与输入法恢复：覆盖默认 FlyIME 限制与 ADBKeyBoard 核对，追加验证恢复 FlyIME；5) 设备锁：同 serial 互斥返回 `device_busy`、释放后可获取；6) 断开/重连：断开记录 0 设备/`disconnected`/只读 `command_failed`，重连记录唯一 `device`/`ready`/只读读屏与截图成功。全部通过基于本机证据、不依赖真实 HR 内容；重连只读验证未重放业务动作，发送/删除次数为 0。R3 正式评估未达既有门槛的事实保留（用户 2026-12-25 明确记录豁免，不计为通过），见第四节。

**目标**：完成已确认的“第 3 层直接连接测试手机”的确定性设备原语验收；不做模拟器、不做额外夹具 App，不依赖真实 HR 内容、真实 BOSS 会话发送或删除。

**前置条件**：

- 你提前确认测试手机可用与可操作时段；用户正常使用手机时不擅自操作。
- 只选择无害系统页面/只读页面或经你确认的测试页面，禁止在真实 HR 会话中发消息、发简历、换联系方式、删除会话或修改业务数据。
- 验收过程记录脱敏设备信息（序列号不贴入公开文档，只留忽略目录或本机记录）。

**实施方案**：

1. 在 `docs/job-agent_剩余验收任务_实施计划.md` 固定“直接连接手机设备层验收清单”，记录命令、预期结果、通过/失败/未执行状态（不新增常驻设备测试套件，不改动已按项目决定移除的独立设备原语测试）。
2. 准备阶段：`adb version`、`adb devices -l`（唯一目标 `device`）；只读 `python -m cli doctor check`（若配置/画像不涉及，不要求运行完整工作流）。
3. 设备读取：在无害页面读取 UI XML 与截图，验证尺寸/配对和错误处理（页面不可读时明确失败原因，不猜测）。
4. 基础操作与输入：在小范围无害页面验证点击、滑动、文本输入、输入法恢复与前后状态核对；任一动作先确认不会发送/删除业务内容。
5. 设备锁与互斥：用两个本地进程/命令验证同 serial 锁互斥、占用返回 `device_busy`、退出释放；不抢占。
6. 断开/重连：由用户实际拔线或关闭 USB 调试触发设备不可用状态，再由用户重连；重连后先只读检查，记录 `device_disconnected`/状态与恢复结果，不自动重放任何动作。
7. 证据留档：在本机忽略目录记录清单结果、失败项、未测项、时间/设备环境摘要；汇总到验收报告时不粘贴序列号、截图或聊天正文。

**验收标准**：

- 清单所有设备层项目标记为通过，或有明确失败/未测原因并转修复任务；未执行不得写通过。
- 不依赖真实 HR 回复或真实职位状态；不产生业务副作用。
- 若因手机不可用无法执行，状态记录为阻塞/未执行，不阻碍其他离线门禁收口，但整体验收报告如实保留该项。

**依赖与风险**：唯一需要手机配合的任务；用户没有空时不阻塞 R1/R2/R3/R5 的离线工作。禁止为验证而向真实 HR 发消息或删除真实会话。

**估算**：现场 30–60 分钟（含用户配合拔插/确认）；准备与记录 0.5 人日。

### R5 可复现性与验收记录收口

**执行状态（2026-12-25）**：文档/本地边界收口完成，main 已推送（`7391d35` 及本记录后续提交），云端 Actions 实际结果待确认/后续核查。CI 已加入 lint job 只读 `python scripts/sync_skills.py --check`、tests job 的 `python -m unittest discover -s tests/test_hardening -v` 与三条离线校验（根 unittest 之后），仍不运行 `replay_gate`、不读本机 `.env`/语料/画像/数据库，skip 不算覆盖通过；本机/CI 边界已同步 README/CONTRIBUTING/测试验收体系说明；最终验收记录已在 [测试验收体系说明](job-agent_测试验收体系_说明.md#六最终验收记录2026-12-25本机) 本机收口；云端 Actions 实际执行结果仍以 GitHub 为准待确认/后续核查。

**目标**：明确“本机完整回放验收”与“CI/新克隆自包含测试”的边界，并把确定性门禁串成可复跑的收口清单，避免 CI 绿灯被误解为完整回放通过。

**实施方案**：

1. 保留真实页面语料/catalog 在忽略目录 `data/` 的隐私边界，不提交真实录像或真实聊天；文档明确说明新克隆/worktree/CI 缺少语料时回放测试会 skip，属于未覆盖而非通过。
2. 评估并（在你确认后）把不读 `.env`、不联网的离线校验加入 CI：`python evals/promptfoo/validate_offline.py`、`python evals/market/validate_offline.py`、`python evals/skills/validate_offline.py`；这些只验证合成夹具/投影/格式，不调用真实模型。CI 仍保留既有 Ruff 与根 unittest（已覆盖工作流与数据库）；是否加入由你确认，若不加则在验收记录中注明由本机执行。
3. 在计划文档或验收记录中固定收口命令清单：
   - `python scripts/sync_skills.py --check`
   - `python -m unittest discover -s tests -v`
   - `python -m unittest discover -s tests/test_hardening -v`
   - `python scripts/replay_gate.py --full`（本机语料环境）
   - 三条离线校验命令
   - 受影响 skill 的离线/正式评估（若 R1 改了 skill）
   - HR 正式三轮评估结果（R3）与设备层清单（R4）
4. 验收报告中记录：执行日期、提交哈希、各门禁 executed/skipped/failed、本机语料帧数与严格帧摘要（不含真实内容）、已知限制与豁免；报告只写结论和本机证据位置，不贴原始 JSON/日志/正文/序列号。
5. 同步更新 `README.md` 当前状态与 `docs/AGENTS.md` 索引，确认所有链接有效、文档口径一致。

**验收标准**：

- 收口清单中所有确定性门禁有本次结果；skip/未测/豁免项如实列出。
- 如果 CI 增加离线校验，CI 配置与本地命令一致且不读取真实配置/网络模型。
- 计划、README、索引和 skill 副本无悬空链接或口径冲突；无敏感数据进入 Git。

**依赖与风险**：不依赖手机。CI 添加校验前先确认脚本离线安全与运行时间；真实语料不可提交，因此 CI 无法替代本机 `replay_gate` 全量证据。

**估算**：离线 0.5 人日。

## 四、建议执行顺序

截至 2026-12-25：R1、R2、R4 已完成（R2 已在主工作树验证；R4 已基于本机脱敏证据完成六项清单）；R3 的 HR 与受影响 skill 正式评估已执行三轮但未达既有门槛，**用户于 2026-12-25 明确决定记录豁免：接受未通过事实、不修复/不复跑，豁免不等同于通过、不计为通过**（失败结果与证据路径保留）；R5 最终验收记录已本地收口并已推送 main（`7391d35` 及本记录后续提交，最终验收记录见测试验收体系说明第六节），CI 云端 Actions 实际结果待确认/后续核查；无其它修复或手机任务。原规划顺序保留如下供追溯：

```text
1. R1 文档/Skill 口径统一（可与 R2、R5 并行；改完先跑离线校验）
        ↓
2. R2 回放 dialog skip 合成夹具收口 → 根测试与 replay_gate skipped=0
        ↓
3. R3 最新 HR 提示词正式三轮评估（或记录你确认的豁免）
        ↓
4. R4 直连手机设备层测试（待你确认手机可用时做；不阻塞离线门禁）
        ↓
5. R5 收口验收记录/CI 离线校验/更新 README 与索引
```

如果希望完全串行：原顺序为 R1 → R2 → R3 → R5（离线收口）→ R4（手机可用时）；其中 R1、R2、R4 已完成，R5 最终验收记录已本地收口并已推送 main（`7391d35` 及本记录后续提交，云端 Actions 结果待确认/后续核查）。R3 已执行三轮但未达既有门槛，**用户于 2026-12-25 明确决定记录豁免（不修复/不复跑，不计为通过）**；无其它手机门槛或修复任务（无剩余收口或手机任务）。受影响 skill 的正式评估与 R3 的 HR 正式评估分别记录，避免评估输出混淆。

## 五、收口时的整体验收标准

截至 2026-12-25 本机记录：确定性本机门禁与 R4 设备层已通过；R3 正式模型评估未达既有门槛，但已按用户 2026-12-25 明确决定记录豁免（未通过事实保留，不计为通过、不冒称全部通过）；main 已推送（`7391d35` 及本记录后续提交），CI 云端 Actions 实际结果待确认/后续核查；因此不宣称全部验收通过或真机通过。已关闭项与未解决项见第四节及 [测试验收体系说明](job-agent_测试验收体系_说明.md#六最终验收记录2026-12-25本机)。

- 根测试（已含工作流与数据库）、离线评估校验全部通过；回放门禁本机 `failed=0`、`skipped=0`、`coverage=complete`（R2 已采用合成方案完成）。
- 最新提示词版本有正式三轮通过记录或明确豁免（R3 未达门槛已由用户于 2026-12-25 明确记录豁免；豁免不等同于通过）；四套 skill 的受影响评估有对应记录或明确说明。
- 直连手机设备层清单通过，或如实记录阻塞/未测项，不伪造通过。
- 文档与三处 skill 副本口径统一；不把确定性门禁结果宣称为“真机通过”，真实 BOSS 运行仅保留为现场观察记录。
- 任何发现的代码/测试问题另开修复任务，修复后回到确定性门禁回归。

## 六、明确不做

- 不新建 Android 模拟器或额外夹具 App。
- 不为验收诱导真实 HR 回复、编造真实聊天/职位状态，或拿真实 HR 会话做删除/重发回归。
- 不把回放语料、真实评估输出、真实截图、真实聊天、画像或凭据提交仓库。
- 不扩大到猎聘或其他未授权业务范围；不修改第三部分全局规则区。
