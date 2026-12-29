# job-agent 测试验收体系说明

2026-12-25 整理，2026-12-25 补充 R3 用户豁免记录，2026-12-28 增补测试体系增强计划入口与 skip 清单门禁说明。本文记录当前可复跑的测试/验收门禁、每层能证明什么、已覆盖能力与已知遗漏；它是测试体系索引，不是“全部已通过”的声明。剩余整改任务和顺序见 [剩余验收任务实施计划](job-agent_剩余验收任务_实施计划.md)；近期真机问题暴露的测试缺口归类与后续整改见 [测试体系增强实施计划](job-agent_测试体系增强_实施计划.md)。

> 说明：本文保留 2026-12-25 验收记录和当日基线数字作为历史快照；当前工作树收集数/通过数/耗时以 `tests/AGENTS.md` 记录和实施前实测为准。测试体系增强不改变历史验收结论，也不削弱已记录的 R3 豁免边界。

## 一、验收口径

验收通过以**确定性验收门禁**判断，不依赖真实手机、真实 HR 回复、真实职位状态或外部模型的随机输出。真实 BOSS 手机运行只作为现场观察、发布冒烟与问题发现渠道，不作为验收通过的必要条件；发现问题后转成确定性场景夹具和修复任务，再在门禁中回归。

门禁分为四层：

| 层 | 证明什么 | 不证明什么 |
|---|---|---|
| 1. 工作流合同/单元测试 | 设备接口之后的流程、状态、授权、审计、输出与恢复合同 | 真实 BOSS 页面与真实设备行为 |
| 2. 页面解析/回放测试 | 固定页面夹具上的页面识别、定位、解析、证据配对与只读动作 | 实时动画时序、输入法实现、真实发送/删除效果 |
| 3. 真机设备层测试（直连测试手机） | ADB 设备发现/绑定、读屏/截图、点击/滑动/输入、输入法恢复、设备锁、断开/重连等设备原语与错误合同 | 真实 HR 交互、业务语义或 BOSS 账号状态 |
| 4. 离线合成黄金集/模型评估 | 固定提示词版本下的语义决策、事实引用、话术与 skill 指令质量 | 真实 HR 对话效果、真实平台副作用或设备行为 |

## 二、门禁命令与当前基线（2026-12-25 本机）

| 门禁 | 命令 | 当前结果 |
|---|---|---|
| 根 unittest | `python -m unittest discover -s tests -v` | 1192 收集（含 `test_workflows` 339、`test_cli` 252、`test_boss_messages` 131、`replay` 75、`test_market` 60、`test_database` 29、`test_hardening` 23、发现守卫 2 等）；本工作树 1145 通过、47 个缺本机回放语料 skip、0 失败 |
| Skip 清单门禁 | `python scripts/test_gate.py --manifest tests/testdata/expected_skips.json --strict-manifest -v` | 一次 unittest 发现运行与根 `unittest discover -s tests` 相同测试集并核对跳过清单；无本机语料工作树当前实测 1285 收集、1238 通过、47 个 skip、0 失败，实际 skip 集合与 `tests/testdata/expected_skips.json` 精确一致。未登记/新增 skip、原因变化或清单项缺失失败；本地带 `data/` 语料时用非 strict（允许实际 skip 少于清单，含 0 skip）；skip 不计为通过 |
| 回放门禁 | `python scripts/replay_gate.py --full` | 与根 unittest 同入口（`discover -s tests`）；带本机 `data/` 语料时 skipped=0、failed=0、result=passed、coverage=complete，本工作树无本机语料为 1192 收集、47 skip、failed=0、coverage incomplete（环境边界） |
| HR 离线校验 | `python evals/promptfoo/validate_offline.py` | PASS，22 个合成案例 |
| 市场离线校验 | `python evals/market/validate_offline.py` | PASS，20 个抽取案例、6 个画像映射案例 |
| Skill 离线校验 | `python evals/skills/validate_offline.py` | PASS，四套共 73 个案例 |
| 静态检查 | `python -m ruff check .` | 需在已安装开发依赖的环境运行 |

注意：

- `tests/test_workflows/`、`tests/test_cli/`、`tests/test_boss_messages/`、`tests/test_database/`、`tests/test_hardening/`、`tests/test_scripts/` 等含 `test_*.py` 的子目录已通过各自的 `__init__.py` 纳入根 `discover -s tests`；根 `python -m unittest discover -s tests -v` 一个入口覆盖全部测试，CI 经 `scripts/test_gate.py` 的 strict skip 清单守卫运行同一测试集，无需另跑工作流或 CLI 专项。`tests/test_test_discovery.py` 守卫要求含 `test_*.py` 的子目录具备 `__init__.py` 并断言根发现可到达 database/workflows；`TestInboxSupplement` 现位于 `tests/test_cli/test_inbox_local.py`，每个测试只收集一份。
- 回放 dialog 严格帧用例已由自包含合成严格 dialog 夹具（`tests/replay/test_candidates_replay.py` 的 `DialogCandidateReplayTests`）覆盖；本机带语料门禁不再有 skip，上表为 2026-12-26 基线（带本机语料 skipped=0、failed=0、passed、coverage complete；`--full` 与根 unittest 同入口，当前基线 1192 收集）。
- 本机语料与 catalog 位于被忽略的 `data/`；新克隆/worktree/CI 缺语料时依赖本机语料的回放测试仍会显式 skip（本工作树根发现 47 个既有 skip），属于“未覆盖”而非通过（这是 CI/新克隆环境边界，不是本机门禁 skip）。skip 清单守卫（W6）在 `scripts/test_gate.py` 一次运行中收集 executed/skipped/failed 与每个 skip 的测试 id/原因：`--manifest` 下未登记/新增 skip 或原因变化必非零退出；`--strict-manifest` 还要求实际 skip 集合与 `tests/testdata/expected_skips.json` 精确相等（清单项缺失也失败），供无本机语料的 CI tests job 根测试步骤使用；本地带语料时非 strict 模式允许实际 skip 少于清单（含 0 skip），不提供环境变量或宽松参数绕过，skip 始终不计为通过。
- CI（`.github/workflows/ci.yml`）现已加入三条不读 `.env`、不联网模型的离线校验（HR、市场、Skill），并在 lint job 追加只读 `python scripts/sync_skills.py --check`；tests job 根测试步骤使用 `python scripts/test_gate.py --manifest tests/testdata/expected_skips.json --strict-manifest -v`，随后显式运行 `python -m unittest discover -s tests/test_hardening -v`（23 个纯合成加固测试，根发现已覆盖，此步固化该层）；CI 仍不运行本机 `replay_gate.py`、不读本机 `.env`/语料/画像/数据库，也不替代本机语料回放与直连手机设备层测试；main 已推送（`7391d35` 及本记录后续提交），云端实际执行结果仍以 GitHub Actions 为准待确认/后续核查。
- 真机设备层（R4）六项清单已于 2026-12-25 基于本机脱敏证据全部通过：发现/绑定、只读 doctor、读屏/截图尺寸、点击/滑动/文本输入与输入法恢复（含 FlyIME 限制与 ADBKeyBoard 核对）、设备锁、断开/重连；证据保存在本机忽略目录 `data/acceptance/2026-12-25-device-layer/`，不含序列号、原始 XML、截图或聊天正文；设备层不依赖真实 HR 内容，重连验证只读且未重放业务动作。
- 2026-12-25 本地最终验收记录（含未通过项与残留）见本文第六节；它是确定性/本机证据结论，不是“全部通过”或“真机通过”声明；R3 未达门槛已由用户于 2026-12-25 明确决定记录豁免（不等于通过，未通过事实保留）。

## 三、覆盖矩阵

| 能力/模块 | 确定性合同/单元测试 | 回放/合成序列 | 黄金集/模型评估 | 备注与边界 |
|---|---|---|---|---|
| BOSS 导航/页面识别/弹窗 | `tests/test_boss_navigation.py` | `tests/replay/test_page_replay.py`、`test_device_replay.py`（严格帧） | — | 覆盖识页、恢复、顶部入口确认/取消、复用守卫、unknown 与歧义边界 |
| 职位读取/新职位批次 | `tests/test_boss_jobs.py`、`tests/test_workflows/test_new_jobs.py`、`tests/test_cli/test_new_jobs_evidence.py`、`tests/test_cli/test_workflow_command.py` | `tests/replay/test_jobs_replay.py`（有本机语料时） | — | 包含去重跳过、预算余量、草稿哈希替换、证据目录；真实岗位状态属现场观察 |
| 未读 HR 工作流/语义 | `tests/test_workflows/test_unread_capture_reply.py`、`test_top_actions.py`、`test_unread_recovery.py`、`test_unread_filter.py`、`test_visual_review.py`、`test_contract_filter.py`、`tests/test_cli/test_unread_workflow.py`、`tests/test_llm_visual_review.py`、`tests/test_llm_recovery.py` | `tests/replay/test_unread_graph_replay.py`（合成序列）、`test_candidates_replay.py` | `tests/testdata/hr_reply_golden.json` 28 例（含虚构占位偏好驱动的岗位匹配/不确定/婉拒与敏感承诺合成案例）；`evals/promptfoo` | 覆盖授权、审核 hold、`needs_review`、unknown、并行分支、恢复、顶部动作；真实 HR 回复只作现场观察 |
| 消息 Inbox（verify/reply/reconcile/supplement/dismiss） | `tests/test_workflows/test_inbox_reply_flow.py`、`test_inbox_verify_and_records.py`、`test_contract_inbox_reply.py`、`tests/test_cli/test_inbox_reconcile.py`、`test_inbox_reply.py`、`test_inbox_verify.py`、`test_inbox_local.py`、`test_main.py` | `test_unread_graph_replay.py` 相关合成预演 | — | 覆盖草稿哈希、显式替换/确认未发出、外部人工出站保护、恢复失败警告、supplement 事实保留；真实发送/删除属现场观察 |
| 单会话回复 `unread-reply` | `tests/test_cli/test_unread_workflow.py`、`tests/test_workflows/test_unread_capture_reply.py` | 合成序列 | — | 覆盖目标键、授权透传、未知键 `not_found`、当前视口无 HR 文本的有界上滑 |
| 聊天顶部入口 `chat-shortcut` | `tests/test_boss_navigation.py`、`tests/test_cli/test_chat_shortcut.py`、`tests/test_workflows/test_top_actions.py` | 合成序列 | — | 覆盖入口/确认/取消、真实弹窗与内嵌卡区分、单次点击、unknown 不重放 |
| 消息清理 | `tests/test_boss_cleanup.py`、`tests/test_cli/test_cleanup_workflow.py`、`tests/test_cli/test_cleanup_delete.py`、`tests/test_workflows/test_cleanup_helpers_split.py` | `tests/replay/test_candidates_replay.py`（筛选/清理菜单/确认框结构）、`test_conversations_replay.py` | — | 覆盖模式二选一、清除/恢复筛选、最旧端、视口重叠、先审计后删除、unknown 不重放、pending 保护 |
| 自动调度 `auto plan/run` | `tests/test_cli/test_auto.py`、`tests/test_workflows/test_inbox_verify_and_records.py`、`tests/test_database/test_database.py` | — | — | 覆盖未读优先级、A/B/C/unknown/device 分类、重试耗尽停机、reconcile 预收敛、夜间窗口、journal 脱敏 |
| 画像/简历/本地补充 | `tests/test_llm_resume_html.py`、`tests/test_llm_resume_import.py`、`tests/test_llm_profile_extract.py`、`tests/test_cli/test_profile.py`、`tests/test_cli/test_inbox_local.py` | — | `tests/testdata/resume_profile_golden.json` | 纯本地/离线合同；公开夹具只用虚构数据 |
| 岗位市场分析（Job Supervisor） | `tests/test_market/` | — | `tests/testdata/market_golden.json` 20 JD + 6 画像；`evals/market` | 真实模型评估按 `evals/market` 流程，输入为合成数据 |
| Doctor/配置/数据库 | `tests/test_config.py`、`tests/test_doctor/`、`tests/test_cli/test_doctor.py`、`tests/test_database/test_database.py` | — | — | 迁移在临时库验证；未操作 `data/` 真实业务库；doctor 不替代实机设备层 |
| Skill 指令 | `tests/test_llm_resume_html.py`、`python evals/skills/validate_offline.py` | — | `evals/skills/<skill>/cases.json`（四套共 73 例） | 模型正式评估需按流程执行，结果留忽略目录；离线校验不等于正式评估 |
| 回放语料库 | `tests/replay/*` | 本机 catalog + 合成序列 | — | 本机当前：251 审核/预筛标签帧；严格读动作 `inspect_page 18/18`、`read_job_list 2/2`、`read_conversation_list 10/10`、`read_conversation 3/3`、`capture_recovery_evidence 18/18`；dialog 候选由自包含合成严格 dialog 夹具覆盖；`--full` 与根 unittest 同入口（当前基线 1192 收集），本机带语料回放门禁 skipped=0/failed=0/coverage=complete，本工作树无本机语料 47 skip；覆盖限制见下文 |

## 四、当前已知遗漏与边界

### 已确认项与残留（对应剩余实施计划）

原 R1（文档与 Skill 口径统一）、R2（回放 dialog skip）和 R4（直连手机设备层六项清单）已完成；R5 最终验收记录已本地收口（本记录与第六节），main 已推送（`7391d35` 及本记录后续提交），云端 Actions 实际结果仍以 GitHub 为准待确认/后续核查；R3 正式评估已执行三轮但未达既有门槛，用户于 2026-12-25 明确决定记录豁免（接受未通过事实、不修复/不复跑，豁免不等同于通过、不冒称全部通过）。

- 原 R2（回放 dialog skip）已由自包含合成严格 dialog 夹具解决并验证，不再列为待收口项。

1. **R1 文档与 Skill 口径统一（文档/Skill 同步已完成，正式评估复跑已随 R3 执行但未达门槛）**：当前文档与三处 skill 副本已统一到确定性验收口径并保持同步；历史校准记录中的旧措辞仅作历史保留。R1 改动影响的 `job-agent-onboarding` 与 `job-agent-quick-reference` 正式评估已于 2026-12-25 随 R3 执行，未达既有门槛，见下条。
2. **R3 最新 HR 提示词与受影响 skill 正式评估（已执行三轮，未达既有门槛；用户 2026-12-25 明确记录豁免，不修复复跑、不计为通过）**：2026-12-25 按正式流程运行三组合成三轮评估，结果仅保存在本机忽略目录、未提交。HR 最新提示词结果目录 `data/evals/formal-20261224T170229Z`：第 1 轮 `single_jd_architect_role_001` 的 `missing_fact_keys`/`response_mode`/`human_reason_codes` 硬断言失败（rubric 21/22，第 2、3 轮硬断言 22/22 全过），门槛要求每轮硬断言全过故未通过；`job-agent-onboarding` 结果目录 `data/evals/skills/job-agent-onboarding/20261224T170351Z`：rubric 通过 17/16/16（门槛每轮至少 18），`auto-run-needs-user-facts-profile-offer`、`unread-five-default-authorizations` 三轮重复失败；`job-agent-quick-reference` 结果目录 `data/evals/skills/job-agent-quick-reference/20261224T170351Z`：rubric 通过 20/20/20（门槛每轮至少 21），无三轮重复失败案例。既有断言、案例与门槛均未放宽，R3 保持未通过；**用户于 2026-12-25 明确决定记录豁免：接受未通过事实、不修复/不复跑，豁免不等同于通过、不冒称全部通过**；不删除失败结果与证据路径。
3. **R4 真机设备层测试记录（已完成，2026-12-25）**：直连测试手机的六项设备原语清单已基于本机脱敏证据全部通过——发现/绑定（唯一 `device`、`get_state=ready`）、只读 doctor、读屏/截图尺寸（UI XML 有效、PNG 与 1080×2400 配对）、点击/滑动/文本输入与输入法恢复（含默认 FlyIME 限制记录、ADBKeyBoard 核对及恢复 FlyIME 追加验证）、设备锁（同 serial 互斥 `device_busy`、释放可获取）、断开/重连（断开时 0 设备/`disconnected`/只读 `command_failed`；重连后唯一 `device`/`ready`/只读读屏与截图成功）。证据仅留本机忽略目录 `data/acceptance/2026-12-25-device-layer/`，不写序列号、原始 XML、截图或正文；设备层不依赖真实 HR 内容，重连验证只读、未重放业务动作、发送/删除次数为 0。
4. **R5 CI/本机回放可复现边界（本地文档收口已完成并已推送 main；云端 Actions 结果待确认）**：`.github/workflows/ci.yml` 运行 Ruff、gitleaks 密钥扫描、根 unittest（覆盖含工作流与数据库在内的全部测试），以及三条不读 `.env`、不联网的离线校验（`evals/promptfoo/validate_offline.py`、`evals/market/validate_offline.py`、`evals/skills/validate_offline.py`），但仍不运行 `replay_gate.py`。真实页面语料/catalog 在忽略目录，CI/新克隆缺语料时回放测试 skip（环境边界，不是本机门禁 skip）。本机完整回放验收证据与设备层证据只留本机忽略目录；CI 绿灯不代表本机完整回放或直连手机设备层已覆盖。最终验收记录已在本机收口，main 已推送（`7391d35` 及本记录后续提交），云端 Actions 实际执行结果仍以 GitHub 为准待确认/后续核查。

### 其他已知边界（不阻塞当前验收口径）

- **真实世界行为**：真实 HR 回复内容、真实职位状态、真实 BOSS 页面改版、真实发送/删除后的平台效果、输入法实现差异和耗时，属于真机现场观察与发布冒烟范围；不把它们列成必达验收场景，发现问题转夹具/修复任务。
- **模型质量边界**：工作流合同测试使用固定 stub；真实模型语义质量由合成黄金集和正式评估衡量，受模型版本和随机性影响，不保证真实对话效果。视觉/OCR 或真实多模态能力同样按固定夹具和离线评估验证。
- **授权组合**：合同测试覆盖各授权开关及代表性组合，但未穷举全部 32 种开关组合；如需穷举可在合成合同测试中参数化补强，不作为真实设备验收前置。
- **数据库迁移**：迁移/幂等/视图下线在临时库测试；未在 `data/` 下真实业务库执行，属于上线前运维核验项，不是工作流逻辑验收门禁。
- **范围外功能**：猎聘业务动作尚未实现；不属于当前验收范围。
- **回放标签局限**：`_classify_ui` 对筛选面板、长按菜单、删除确认框等覆盖层通常只能给出 `messages`/`unknown`，相关结构断言按 XML 结构/合成夹具覆盖；严格 `page_type=dialog` 候选已由自包含合成严格 dialog 夹具覆盖（不再 skip）；真实语料缺前台/尺寸时只能做受限断言。

## 五、验收记录与关闭标准

- 每次验收记录提交哈希、执行日期、各门禁命令的实际 executed/skipped/failed、本机语料帧摘要（不含真实内容）、已知豁免和未测项；原始日志、模型输出、真实录像/聊天/画像/序列号只留本机忽略目录，不进入 Git。
- 收口最低标准：根测试全部通过（根 discovery 已含工作流与数据库测试）；回放门禁 `failed=0` 且 skip 已处理或明确豁免；三条离线校验通过；HR 最新提示词有正式评估或明确豁免；真机设备层清单有通过/阻塞记录；文档与 skill 口径一致。
- 发现问题时的顺序：先补确定性场景夹具/合同测试复现，再修复，再回归门禁；不以“真机偶然遇到”替代可复跑场景。

## 六、最终验收记录（2026-12-25，本机）

> 本节是 2026-12-25 的确定性/本机证据结论，**不是“全部通过”或“真机通过”声明**。真实 BOSS 手机运行仍只作现场观察、发布冒烟与问题发现；确定性门禁与设备层结果不冒称为真实 HR 对话效果、真实发送/删除效果或所有情形已覆盖。

### 总体状态

- **本机确定性门禁通过**：根 unittest 1192 收集（含 `test_workflows` 339、`test_cli` 252、`test_boss_messages` 131、`test_database` 29、`test_hardening` 23、发现守卫 2 等；带语料主工作树记录 0 skip，本工作树缺语料执行 1145 通过、47 个既有 corpus skip、0 失败）、本机带 `data/` 语料回放门禁 `skipped=0 / failed=0 / result=passed / coverage=complete`（`--full` 与根 unittest 同入口）、三条离线合成黄金集校验通过。
- **R4 直连手机设备层六项清单通过**：基于本机脱敏证据，不依赖真实 HR 内容。
- **R3 正式模型评估未达既有门槛，已按用户决定记录豁免**：最新 HR 提示词与受影响的 `job-agent-onboarding`、`job-agent-quick-reference` 三轮正式评估均未达到既有门槛；断言、案例与门槛未放宽。**用户于 2026-12-25 明确决定记录豁免**：接受该未通过事实，不修复、不复跑；豁免不等同于通过，不冒称全部通过；不删除失败结果与证据路径。
- **CI 云端结果待确认**：`.github/workflows/ci.yml` 已含 Ruff + 只读 `sync_skills.py --check`、gitleaks、根 unittest、显式 `tests/test_hardening` 合成层与三条离线校验；main 已推送（`7391d35` 及本记录后续提交），云端 Actions 实际执行结果仍以 GitHub 为准待确认/后续核查。

**结论**：本机确定性门禁与 R4 设备层已通过；R3 正式模型评估未达门槛，但已按用户决定记录豁免（未通过事实保留，不计为通过）；CI 云端 Actions 结果待确认；因此不宣称全部验收通过或真机通过。

### 分层门禁结果

| 层/门禁 | 命令或位置 | 2026-12-25 结果 |
|---|---|---|
| 工作流合同/根 unittest | `python -m unittest discover -s tests -v` | 1192 收集（含 `test_workflows` 339、`test_cli` 252、`test_boss_messages` 131、`test_database` 29、`test_hardening` 23 等）；带语料主工作树通过、0 skip，本工作树 1145 通过、47 skip、0 失败 |
| 页面回放门禁（本机语料） | `python scripts/replay_gate.py --full` | 与根 unittest 同入口；带本机语料 skipped=0，failed=0，result=passed，coverage=complete |
| HR 离线校验 | `python evals/promptfoo/validate_offline.py` | PASS，22 个合成案例 |
| 市场离线校验 | `python evals/market/validate_offline.py` | PASS，20 个抽取案例 + 6 个画像映射案例 |
| Skill 离线校验 | `python evals/skills/validate_offline.py` | PASS，四套共 73 个案例（18/12/23/20） |
| 正式模型评估（R3） | HR 提示词与受影响 skill 正式三轮评估 | 未达既有门槛（已按用户决定记录豁免，不计为通过，见下） |
| 真机设备层（R4） | 直连测试手机六项清单 | 六项全部通过（本机脱敏证据） |
| CI（R5） | `.github/workflows/ci.yml` | 配置已加入且 main 已推送；云端 Actions 实际结果待确认/后续核查 |

### 未通过与待确认项

1. **R3 正式评估未达门槛，已按用户决定记录豁免（不放宽门槛、不计为通过、不冒称通过）**：
   - HR 最新提示词：结果目录 `data/evals/formal-20261224T170229Z`；第 1 轮 `single_jd_architect_role_001` 的 `missing_fact_keys`/`response_mode`/`human_reason_codes` 硬断言失败（rubric 21/22），第 2、3 轮硬断言 22/22 全过；门槛要求每轮硬断言全过，故未通过。
   - `job-agent-onboarding`：结果目录 `data/evals/skills/job-agent-onboarding/20261224T170351Z`；rubric 通过 17/16/16（门槛每轮至少 18），`auto-run-needs-user-facts-profile-offer`、`unread-five-default-authorizations` 三轮重复失败。
   - `job-agent-quick-reference`：结果目录 `data/evals/skills/job-agent-quick-reference/20261224T170351Z`；rubric 通过 20/20/20（门槛每轮至少 21），无三轮重复失败案例。
   - 状态：2026-12-25 用户明确决定记录豁免——接受未通过事实、不修复、不复跑，豁免不等同于通过；失败结果与上述本机忽略目录证据保留，不删除、不提交。
2. **CI 云端结果待确认**：三条离线校验与只读 `sync_skills.py --check`、`tests/test_hardening` 合成层已配置在 CI，main 已推送（`7391d35` 及本记录后续提交），云端 Actions 实际执行结果仍以 GitHub 为准待确认/后续核查；CI 仍不运行 `replay_gate.py`、不读 `.env`/真实画像/业务库/语料，缺语料时 skip 属环境边界而非本机门禁 skip。CI 绿灯也不代表本机完整回放或设备层已覆盖。
3. **R5 本地记录收口**：本记录即 R5 的本地文档收口并已随 main 推送；本机完整回放与直连设备层证据只留本机忽略目录，不进入 Git，CI 无法替代本机 `replay_gate` 全量证据。

### 证据位置

- R4 设备层脱敏证据：`data/acceptance/2026-12-25-device-layer/`（01–04 前序项、05 断开/重连），不含序列号、原始 XML、截图或聊天正文。
- R3 正式评估结果：上述三个本机忽略目录，保留原始输出与失败证据，不提交、不删除；2026-12-25 用户明确记录豁免（不计为通过）。
- 本机回放语料/catalog：忽略的 `data/` 目录。

### 已合并事实（参考）

- R1 文档/索引/Skill 三处副本同步：合并 `238aaec0783912b4c90300df4d733596b5410378`（skill 提交 `aa7479e473d42e507dc9c6a90aa3914ee3c3397e`；文档同步 `37b411f` 与 `43a3586` 等）。
- R2 dialog 严格帧合成夹具：合并 `d9c34ca1f74866a7ad06748eef02c1beaf4cc332`（分提交 `4ca8cc3`），主工作树验证回放门禁带语料 skipped=0、failed=0、coverage=complete（当前基线 1192 收集）。
- R3 未达门槛记录：合并 `b96b5ea` / `8c994cf`（结果见上，仍保持未通过；2026-12-25 用户明确记录豁免，不计为通过）。
- R4 设备层留档：合并 `1684f491451e1426dc0eaba2d1847b265b2b0672`（分提交 `3e537fe`）。
