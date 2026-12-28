# job-agent 测试体系增强实施计划

- 日期：2026-12-28
- 状态：规划稿，待实施；本文是实施计划与验收口径说明，不是能力已通过的证明。
- 关系文档：[测试验收体系说明](job-agent_测试验收体系_说明.md)、[回放语料库实施计划](job-agent_回放语料库_实施计划.md)、[剩余验收任务实施计划](job-agent_剩余验收任务_实施计划.md)、[贡献指南](../CONTRIBUTING.md)。

## 0. 文档定位

2026-12-23 至 2026-12-27 期间，真实 BOSS 手机现场观察与发布冒烟持续暴露了多类问题：历史扫描视口裁切与滚动惯性、聊天页通用字段误判不匹配建议层、输入法键盘遮挡与滚动落点、重复会话重复开招呼、遗留 `unknown` 恢复、既有出站与披露去重、旧库时间戳格式等。

这些问题并非说明原有测试失效：原有测试仍是授权、unknown 不重放、单次发送/点击、审计、数据库幂等和公开接口的安全网。问题在于原有测试主要覆盖“已写明的规则 × 干净输入 × 单次操作 × 理想合成页面”，对真实页面形态、历史脏状态、跨 operation 组合和新增业务规则边界覆盖不足。

本计划的目标是在不削弱、不替换原有测试的前提下，补齐确定性测试体系的输入真实度、状态深度、规则组合覆盖和 CI 门禁治理，使每个真机发现的问题都能沉淀为可复跑的确定性回归，而不是依赖下一次真机碰巧再次出现。

## 1. 背景与调研结论

### 1.1 近期问题的归类

| 类别 | 典型现象 | 例子 | 缺失的测试形态 |
|---|---|---|---|
| A. 真实页面结构与几何/交互 | 视口首尾裁切、空卡片残片、未知方向卡片、滚动惯性跳屏、聊天页通用字段被误认成建议层、启动瞬态 unknown、预览正文词误判系统通知、IME 键盘遮挡与滑动落到键盘 | `5d7a14f`、`46c94de`、`1d2ffb3`、`b550713`、`54759bf`、`70b38be`、`1d1d670`、`0226ef0` | 页面夹具过于完整、静态、干净；没有视口/键盘/惯性/瞬态的合成模型 |
| B. 跨步骤/跨 operation/历史持久化状态 | 旧库时间戳默认值导致 schema 混合格式、遗留 `unknown conversation_start` 阻塞批次、多个 job 共用同一会话重复开聊/发送、历史多屏确认已发送、已有出站/待办/草稿/筛选叠加 | `490617b`、`6204b7a`、`ac236e6`、`5d7a14f`、`46c94de`、`cc654e6`、`a0e37df`、`7e5ea67` | 测试从全新空库 + 单次操作开始，没有脏状态构造器与跨 operation 场景 |
| C. 业务规则/护栏与例外分支 | 岗位方向匹配护栏上线后误伤匹配岗位的纯附件/联系方式顶部动作；同会话披露句去重；首页招呼与项目链接区分；内嵌附件同意与旧 holding 待办恢复 | `c13e1d5`、`b4b0e7e`、`51e6654`、`861b4e4`、`2eef391`、`ad4e164` | 规则后补时只验证单一路径，没有决策表和相邻分支/组合矩阵 |
| D. 环境/平台/生成代码边界 | JSON 嵌套深度跨平台行为不一致；生成模块缺失换行；历史文档表数陈旧 | `01d010c`、`5a25941`、后续注释修正 | 平台差异与工程性检查未进入固定门禁；跨平台测试只在 CI 运行 |
| E. 需求演进/新合同 | 人工 Inbox 回复会话级授权、确认未发送/已发送收敛、只读 `unknown_send` 核对、匹配岗位附件确认 | `22d957f`、`8dddd62`、`95e77cb`、`1c6df29`、`2eef391` | 需求在真机使用后明确；旧测试不可能提前覆盖未定义的规则 |

### 1.2 为什么之前没测出来

1. **合成页面是理想模型**：测试夹具默认 XML 完整、单屏、字段语义唯一，没有真机常见的裁切 bounds、空残片、通用资源字段、滚动惯性、IME 遮挡和启动瞬态。
2. **测试从干净状态开始**：多数用例新建临时 SQLite、当前 schema、单一 operation，没有旧库默认值、旧 `unknown`、旧出站、旧草稿、旧筛选或重复 job 映射。
3. **测试按规则例子编写，缺少组合与不变量**：没有系统覆盖 `role_fit × 决策结果 × 授权 × 人工原因 × 已有历史 × 筛选/草稿/unknown` 等高风险交叉条件。
4. **部分规则本身后补**：重复会话跳过、岗位方向护栏、披露去重、内嵌附件同意等是实现后确认的新合同，属于需求缺口而非旧测试漏测。
5. **真实语料回放有隐私边界**：真实 `data/` 语料只留本机，CI 缺语料时 47 个依赖真实帧的用例显式 skip；历史真实帧数量有限，也没有自动吸收每次新真机问题的闭环。
6. **真机观察与测试夹具之间缺少强制沉淀**：过去是“真机发现问题 → 修代码 + 补若干回归”，没有统一的“同类边界 + 旧代码失败验证 + 夹具分层归属”检查。

### 1.3 核心原则

- **真机负责发现与最终发布冒烟，确定性夹具负责锁住合同和长期防回归**；两者互补，不能互相替代。
- **原有测试全部保留**：安全、授权、unknown 不重放、幂等、审计、单次动作等断言不得弱化或删除；规则变化时同步更新期待而不是删覆盖。
- **测试缺口用夹具和场景解决，不用生产逻辑降级或放宽断言解决**。
- **不提交真实页面、真实聊天、真实画像、凭据或业务数据库**；只用纯合成夹具和固定页面序列。
- **优先复用现有模块和工具**：`tests/support/`、`tests/replay/`、`workflow_test_helpers.py`、`test_cli/_runner.py`、`test_hardening/`、`tests/testdata/`；标准库 unittest，无新第三方依赖。
- **不为单次测试堆抽象**：只建立有至少两个具体使用方的共享夹具/构造器。

## 2. 目标与非目标

### 2.1 目标

| 编号 | 目标 |
|---|---|
| G1 | 建立“真机问题 → 最小合成夹具/脏状态 → 修复前失败回归 → 同类边界补全”的固定闭环；近期历史问题完成一次回溯补齐。 |
| G2 | 扩展共享页面/设备夹具能力，使裁切、空残片、通用字段冲突、场景切换、滚动重叠/惯性、IME 键盘、瞬态 unknown、内嵌交互等可参数化构造。 |
| G3 | 建立可复用的脏状态构造器和跨 operation/跨 job 场景测试，覆盖旧库、历史 unknown、旧出站、草稿、筛选、重复会话等。 |
| G4 | 把核心业务规则整理成决策表，并用参数化高风险矩阵测试建立“规则行 ↔ 测试”可追踪关系。 |
| G5 | 让新的真实页面形态能沉淀为不 skip 的结构合成夹具；保留本地真实语料回放门禁和隐私边界。 |
| G6 | 增加门禁治理：skip 清单守卫、回归测试有效性检查、性能预算、文档/索引同步和覆盖分类报告。 |

### 2.2 非目标

- 不在 CI 或公开仓库中读取/提交真实 `data/` 语料、聊天、画像、业务库、`.env` 或凭据。
- 不把真实手机、真实 HR 回复、真实职位/删除/发送效果列为验收通过前置条件；不把离线/回放结果称为真机通过。
- 不重写或替换现有测试体系，不为了提速或减少文件删除有效断言、降低安全边界、增加 skip。
- 不修改生产业务行为来迁就测试；如果新夹具暴露生产缺陷，另开修复提交并同时提交回归测试。
- 不建设通用测试 DSL、第三方测试框架或大规模属性测试平台；只做项目实际复用的最小构造器。
- 不追求复现所有历史真机页面；优先覆盖会改变决策、产生副作用或影响数据/审计的边界。

## 3. 基线、约束与可复用资产

### 3.1 当前基线（实施前重新实测并记录）

`tests/AGENTS.md` 近期记录（无本机回放语料）：**1241 收集、1194 通过、47 个缺本机回放语料 skip、0 失败**；带本机 `data/` 语料环境 skip 为 0。实施前必须在本工作树和干净无本机语料 worktree 各跑一次基线，记录实际收集数、通过/跳过/失败数和墙钟耗时；本文数字不作为后续验收的永久写死值。

| 门禁 | 命令 | 用途 |
|---|---|---|
| 根 unittest | `python -m unittest discover -s tests -q`（或 `-v`） | 全部确定性合同/合成/回放用例；本地与 CI 同入口 |
| 回放门禁 | `python scripts/replay_gate.py --full` | 回放子集/根入口摘要与覆盖率提示 |
| 静态检查 | `.venv\Scripts\python.exe -m ruff check .`（固定 `ruff==0.17.7`） | 风格和未使用导入 |
| Skill 一致性 | `python scripts/sync_skills.py --check` | `skills/` 与 `.claude/skills/`、`.agents/skills/` 一致 |
| 离线黄金集 | `python evals/promptfoo/validate_offline.py`、`evals/market/validate_offline.py`、`evals/skills/validate_offline.py` | 不读 `.env`/不联网的合成校验 |
| 加固层 | `python -m unittest discover -s tests/test_hardening -q` | 纯合成硬边界显式固化 |

### 3.2 可复用资产

| 资产 | 当前职责 | 本计划中的增强方向 |
|---|---|---|
| `tests/support/fakes.py` | `SnapshotDevice` 内存快照与调用记录 | 增加 IME 可见状态/键盘回调、窗口切换/瞬态页、可配置 swipe 推进与手势边界记录 |
| `tests/support/xml.py` | 列表/弹窗/聊天/详情基础 XML | 参数化视口裁切、边界残片、通用字段冲突、内嵌卡片、重复节点、重叠/缺口滚动窗口 |
| `tests/support/factories.py` | trace/页面/设备上下文 | 增加复用场景上下文与状态断言辅助（保持最小） |
| `tests/support/clock.py` | 确定性时钟 `ClockTestCase` | 所有新增异步/等待/超时场景统一使用，避免真实 sleep |
| `tests/support/database.py` | 当前 schema 快速模板库 | 保持当前快速初始化，补充旧 schema/脏状态构造的独立模块 |
| `tests/test_workflows/workflow_test_helpers.py` | 回复节点/未读运行夹具 | 抽出跨场景共享的断言辅助：单次发送、无重放、旧记录保留、审计追加 |
| `tests/replay/sequence_fixtures.py`、`device.py` | 合成严格 catalog/序列/虚拟设备 | 补充从真实问题抽象出的不 skip 结构帧与多屏重叠/缺口序列 |
| `tests/test_cli/_runner.py` | 隔离 CLI 子进程运行 | 新增 CLI 场景沿用，不重复实现 |
| `tests/test_test_discovery.py`、`scripts/replay_gate.py` | 发现守卫、回放摘要 | 增加 skip 清单守卫/门禁摘要（W6） |
| `tests/testdata/` | 纯合成黄金数据 | 新增 `expected_skips.json` 等固定清单，仅测试 ID/原因，不含业务数据 |

### 3.3 性能与隐私约束

- 新增测试必须使用 `ClockTestCase`、`initialized_db`、只读缓存/共享夹具，禁止真实 `sleep`、真实 ADB、网络或真实模型调用（并发真实等待测试除外）。
- 实施前记录根测试墙钟基线；新增场景目标使 Windows 本地无本机语料全量耗时增幅控制在 **≤30 秒**（以实际基线调整，不得以减少断言换取速度）；超预算优先参数化、合并夹具构造或复用场景，不删覆盖。
- 公开仓库提交前执行隐私检查：禁止真实 XML/PNG、聊天正文、姓名/公司/电话/邮箱、`.env`、数据库、`data/`、`llm/profile/*.local.json` 等；合成数据人物/机构/项目/联系方式全部虚构。
- 测试只操作临时目录/临时库；不触碰 `data/` 正式库或业务库。

## 4. 目标测试分层

| 层 | 目标 | 主要位置 | 新增内容 |
|---|---|---|---|
| L1 既有合同/单元 | 保持已定义规则、授权、安全、审计、CLI/解析合同 | 现有 `tests/` 全部模块 | 保留并随规则变化同步；不删除有效断言 |
| L2 真实页面形态合成层 | 覆盖真实 XML 几何/字段/交互噪声与瞬态 | `tests/support/xml.py`、`fakes.py`、相关 BOSS 测试 | 参数化页面/设备构造器与负例夹具 |
| L3 脏状态/跨 operation 场景层 | 覆盖旧库、历史 unknown/出站/草稿/筛选、重复会话、多轮恢复 | `tests/support/state.py`、`tests/test_workflows/test_stateful_scenarios.py`（或主题文件） | 状态构造器、ScriptedDevice/临时库场景、不变量断言 |
| L4 业务规则决策表与矩阵 | 规则交叉条件与例外分支可追踪 | `docs/` 规则表 + 主题测试参数化 | role_fit、披露、重复会话、附件/联系方式、unknown 收敛矩阵 |
| L5 真实语料回放与结构合成层 | 本机真实帧回归 + CI 可跑的结构合成帧 | `tests/replay/`、`tests/testdata/` | 本机语料保持本机；新结构合成帧不 skip；跳过的固定清单 |
| L6 真机观察闭环 | 发现新形态/新规则，确认真实发布冒烟 | 本机 `data/` 与现场记录 | 观察→分类→夹具→回归；真机结果单独记录，不冒称确定性通过 |

## 5. 工作流与任务分解（WBS）

### W1 真机问题到回归测试的闭环与历史回溯

**目标**：把“发现问题→修复”升级为“发现问题→夹具化→失败测试→修复→同类边界→门禁通过”。

**范围**：`CONTRIBUTING.md`（修复提交要求）、`docs/job-agent_测试验收体系_说明.md`（问题分类与映射索引）、各测试目录 AGENTS.md（如新增夹具/文件）。

**实施步骤**：

1. 在贡献指南补充修复类变更检查清单：
   - 分类：页面形态/历史状态/规则例外/平台环境/需求新增；
   - 是否有能在修复前代码失败的确定性回归用例；
   - 是否同时补齐同类允许/拒绝边界，而不是只加单样例；
   - 真实证据只留本机忽略目录，不进入提交。
2. 对 2026-12-23 至 2026-12-27 的生产修复做一次只读回溯审计，按类别列出：已有回归、仅单样例缺同类边界、完全没有夹具、需求新增不适用旧测试；形成待补清单并映射到 W2–W4。
3. 建立“失败前验证”操作约定：在独立分支/临时 worktree 或通过反向补丁确认测试在修复前失败；不得修改断言使其对旧代码通过。
4. 对每个后续真机问题在修复提交记录分类和测试映射；测试数量/参数场景分别统计，新增原因写清楚。

**验收**：

- 回溯审计清单完成，所有可确定性复现的近期问题都有对应测试或明确“新规则/环境边界”处理结论。
- 抽查新增修复测试：在修复前版本至少有一个用例失败，修复后通过；不能通过时说明原因。
- 修复提交无真实数据、无无依据削弱断言、无新增未登记 skip。

**估算**：1 人日；**依赖**：无（可与 W2 并行）。

---

### W2 真实页面形态与设备替身增强

**目标**：让合成 XML/设备夹具能表达真实页面噪声、几何、IME、瞬态和滚动变化，而不是只返回干净单帧。

**范围**：`tests/support/xml.py`、`tests/support/fakes.py`、`tests/support/factories.py`，相关 `tests/test_boss_navigation.py`、`tests/test_boss_jobs.py`、`tests/test_boss_messages/test_*.py`、`tests/test_workflows/test_new_jobs.py`、`test_top_actions.py` 等；同步各目录 `AGENTS.md`。

**实施步骤**：

1. **XML 构造器**（优先扩展 `tests/support/xml.py`，测试包 helper 转调，不复制生成器）：
   - 视口/裁切参数：根/recyclerview bounds、`boundary_clipped`、负坐标/超出视口、内部裁切、空卡片残片、未知方向非文本卡片、重复平台 ID、缺失 bounds；
   - 通用字段冲突：聊天页/详情页也可有 `tv_desc`/`tv_reason`/`btn_go`/`iv_close`；建议层独占容器 `cl_match_sheet` 与标题缺失/重复/歧义；
   - 页面交互结构：内嵌附件请求唯一/重复/不可点击「同意」、拒绝按钮不误点、普通弹窗、顶部动作卡片、系统行/日期分隔、名称冲突；
   - 参数化构造器保持默认输出向后兼容，避免破坏现有测试的 XML 期待。
2. **设备替身能力**（`tests/support/fakes.py` 及必要的测试包 helper）：
   - 支持按读取次数/页面切换返回序列，覆盖启动瞬态 unknown→消息页；保留 `dump_error_at`、`swallow_first_tap`、`on_back` 等现有注入点；
   - 记录 `swipe` 起止坐标与 duration，按可配置的滚动窗口/惯性/无进展/重叠/缺口推进到指定快照，供历史扫描场景复用；
   - IME 状态：可注入 `dumpsys input_method` 的 `mInputShown=true/false/缺失/冲突` 输出、`BACK` 收起回调、键盘高度/聊天视口 bounds；不新增真实设备依赖；
   - 点击/确认/输入次数与父 operation 记录仍按现有格式保留，避免重写全部断言方式。
3. **测试迁移与新增**：
   - 继续保留现有测试并扩展参数化边界；
   - 把近期页面形态类问题转为 `tests/support/xml.py` / 主题测试的负例与正例：聊天页含通用字段仍进入聊天、建议层只点唯一 `iv_close`、视口裁切首尾允许但内部裁切拒绝、IME 键盘可见才收起且滚动限制在消息视口、瞬态 unknown 有界重读后继续。
   - 对故意依赖真实时间/线程的测试（如 `test_workflows/test_visual_review.py` 并行重叠）保持原样，不使用确定性时钟。

**验收**：

- 新构造器被至少两个测试文件复用；共享代码无重复 XML 生成器。
- 每个近期页面形态 bug 对应至少一个旧代码可失败、当前通过的用例，并覆盖相邻拒绝分支。
- 新增测试全部离线、确定性、无真实 sleep；原有断言/覆盖不减少。
- 根 discover 全绿；`git diff --check`、Ruff、隐私检查通过。

**估算**：2–3 人日；**依赖**：W1 分类结果；先冻结共享构造器 API 再让 W3/W4 并行复用。

---

### W3 脏状态构造器与跨 operation 场景套件

**目标**：覆盖真实业务库的历史状态和多轮运行组合，避免“干净临时库 + 单次操作”盲区。

**范围**：新增 `tests/support/state.py`（或扩展 `tests/support/database.py` 并保持 API 清晰），新增场景测试优先 `tests/test_workflows/test_stateful_scenarios.py`（如主题太大再拆分并同步索引），并扩展 `tests/test_cli/`、`tests/test_database/test_database.py` 相关用例；同步目录 `AGENTS.md` 与 `tests/AGENTS.md`。

**实施步骤**：

1. 在 `tests/support/state.py` 提供可组合的最小状态夹具（不引入测试 DSL）：
   - 旧 schema 变体库（例如 `operation_records.created_at` 的旧 `CURRENT_TIMESTAMP` 默认值，复用 `SCHEMA_PATH` 文本替换与 `initialized_db` 约束）；
   - 种子函数：旧 `operation_records`、`workflow_decisions`（`unknown`/`unread_review`/未决待办）、`hr_conversations`/`hr_messages`（`new_outbound_verified`、`unread_capture_outbound_v1`、顶部动作卡片、人工出站）、`hr_followups`（pending/answered/superseded）、`job_discoveries`/职位别名与同一 conversation_key 的多 job_id 映射；
   - 读取/断言辅助：按测试场景临时库事务写入，不依赖正式库；返回可清理的临时路径/连接。
2. 编写跨 operation 场景测试（合成设备序列 + 工作流图/CLI 进程内路径 + 临时库）：
   - **旧库时间戳**：旧默认值库上多轮 `auto run` 审核后 `validate_schema_report` 通过，已有旧行保留，新行本地 ISO 一致；
   - **遗留 unknown 恢复**：`conversation_start=unknown` 可恢复/不可恢复/聊天页现场/冲突身份分别收敛或保持 unknown，不阻塞后续职位，不重放；
   - **重复会话**：多个 job_id 映射同一 conversation_key 在打开前、开聊前、发送前分别跳过并写审计，已有 `send_text=unknown` 原记录保留；
   - **历史确认与出站**：多屏已发送确认（裁切、空残片、重叠、惯性/缺口/无进展/预算上限/哈希不符）零写库或原子收敛；`confirmed_not_sent` 残留草稿续发；`unknown_send` 零/唯一/多匹配只读核对；
   - **匹配岗位附件/联系方式 holding 恢复**：旧 holding 待办、假确认记录修复/重开、独立作用域发送、旧审计保留、真实已回复与 unknown 不越过；
   - **采集同键出站**：已有 `new_outbound_verified`/`unread_capture_outbound_v1` 同键复用原分类/时间，不重复写入，冲突时报稳定错误；
   - **披露去重**：历史已有完整披露/项目链接、当前草稿含重复披露、仅首页招呼、自定义披露、多轮回复各自只追加一次；
   - **筛选/草稿状态**：活动筛选清除与条件恢复、已有草稿哈希匹配/变化/未知，发送前 freshness 不导航不点击；
   - **审计/幂等不变量**：重复运行同场景结果一致；旧记录不被覆盖；失败/未知场景不写消息/待办/决定之外的部分更新。
3. 抽取共享断言辅助（放在 `workflow_test_helpers.py` 或 `tests/support/` 的轻量辅助中）：例如 `assert_single_send`、`assert_no_replay`、`assert_old_decision_preserved`、`assert_audit_contains`；只封装重复断言，不替代具体业务断言。
4. 所有场景优先进程内调用真实工作流/CLI 入口，避免无意义子进程；真实 CLI 子进程仍由既有 `test_cli` 集成合同测试覆盖。

**验收**：

- 至少覆盖上述 9 类场景；每个场景有正向、拒绝/unknown 侧和数据库/调用次数断言，而非只断言返回码。
- 新增用例在修复前/缺夹具时可复现失败（对已有修复做回溯验证）；不改变生产代码。
- 场景运行使用 `initialized_db`/`ClockTestCase`/共享模板，测试隔离且临时目录清理；无本机语料/无手机/无网络可运行。
- 根 discover 全绿且计数/索引同步；无 skip 增加。

**估算**：3–4 人日；**依赖**：W2 共享夹具 API、W1 回溯清单。

---

### W4 业务规则决策表与高风险矩阵测试

**目标**：让规则交叉条件和例外分支可枚举、可追踪、可回归，防止护栏误伤或漏放行。

**范围**：相关 `docs/`/`workflows/AGENTS.md`/`tests/test_workflows/AGENTS.md` 规则表；`tests/test_boss_navigation.py`、`tests/test_workflows/test_semantic_decision.py`、`test_top_actions.py`、`test_new_jobs.py`、`test_conversation_identity.py`、`test_inbox_reply_flow.py`、`test_inbox_verify_and_records.py`、`test_unread_capture_reply.py` 等。

**实施步骤**：

1. 在相关文档/模块指南固定决策表（以代码当前已实现且经确认的规则为准，不新增未定义行为）：
   - **role_fit × 决策/原因 × 授权 × 顶部动作**：`matched/uncertain/mismatch` × `interested/needs_human/declined` × 人工原因（仅附件/联系方式、混合、其他） × 顶部动作授权/跳过；写明允许执行、禁止执行、固定确认句、`role_mismatch` 原因码；
   - **新职位生命周期**：职位状态（completed/needs_reconciliation/not_contacted/duplicate/role_filter/mismatch suggestion/unknown start）× 阶段（列表/打开/详情后/开聊后/发送前）× 预期跳过/写库/继续批次；
   - **披露与招呼**：历史出站类型（`new_outbound_verified`、`unread_capture_outbound_v1`、顶部动作卡片、当前草稿、仅个人主页招呼）× 披露状态 → 追加/去重/移除/不重复；自定义披露原样保留；
   - **Inbox/unknown 收敛**：pending 类型 × 设备证据（零/唯一/多匹配、尾部证明、裁切/缺口/哈希不符） × 显式确认 → 收敛/拒绝/保持 unknown/不重放。
2. 用参数化 `subTest` 在主题测试中实现高风险组合矩阵：优先覆盖每一行规则的决定边界和相邻组合（采用风险优先的等价类/成对组合，不强制全笛卡尔积爆炸）。
3. 在测试/文档中维护简短映射：规则表行 → 测试方法/场景编号；新增规则必须同步某一行和至少一个拒绝边界。
4. 所有矩阵用例只断言业务结果、稳定原因码、数据库/审计和动作次数；禁止使用固定时间/随机无种子数据。

**验收**：

- 四张决策表完成并链接到对应测试；每行至少一个用例覆盖，关键行同时覆盖允许/拒绝/unknown 边界。
- 组合矩阵在现有 `test_*` 文件内参数化，不复制大量重复代码；根 discover 方法数与参数场景数分别报告。
- 原有授权/unknown/披露/单次动作断言保留；无不必要放宽。

**估算**：2 人日；**依赖**：W2/W3 辅助能力。

---

### W5 真实语料与可提交结构夹具闭环 / 回放增强

**目标**：保持真实语料隐私边界，同时让真机发现的关键结构在 CI（无本机语料）也可通过纯合成帧回归；本机真实回放门禁继续运行。

**范围**：`tests/replay/sequence_fixtures.py`、`tests/replay/test_*.py`、`tests/replay/AGENTS.md`、`docs/job-agent_回放语料库_实施计划.md`、`tests/replay/device.py`（如需要扩展虚拟设备能力），必要时 `tests/testdata/`。

**实施步骤**：

1. 在 `tests/replay/sequence_fixtures.py` 或新的 replay 合成 helper 中补充由真实问题抽象的结构合成帧/序列（全部虚构文本/ID/包名/页面内容）：
   - 严格 dialog、筛选面板、清理菜单/确认框已有；补充多屏聊天历史、边界裁切、空卡片残片、系统行/日期分隔/卡片、内嵌附件同意、顶部动作卡片、通用字段页面冲突、瞬态 unknown→目标页等合成帧与可校验临时 catalog；
   - 为虚拟设备扩展可配置滚动窗口/惯性推进/无进展/重叠缺口，验证 `allow_virtual_transitions` 下无真实设备/网络/模型调用。
2. 扩展 `test_device_replay.py`、`test_unread_graph_replay.py`、`test_page_replay.py` 等，用合成序列覆盖多步写入签名、视口重叠/缺口、恢复/重放边界；这些用例不得依赖本机 `data/`、不得 skip。
3. 在 `docs/job-agent_回放语料库_实施计划.md` 增加“真机问题→真实语料更新→抽象结构合成帧”操作说明：真实帧和 catalog 只留本机 `data/`，脱敏合成夹具才可提交；每次新增 skip 必须说明原因并进 skip 清单（W6）。
4. 保持本机有语料时 `python scripts/replay_gate.py --full` 为 skipped=0、failed=0、coverage=complete；无本机语料环境只保留既有 47 个 corpus skip 并经 W6 清单守卫确认无新增。

**验收**：

- 合成字形/结构帧全部自包含通过；无本机语料环境新增结构用例不 skip。
- 本地带语料 `replay_gate --full` 通过且 skip=0；无本机语料环境除清单内 47 个外无新增 skip。
- 提交差异中无真实页面文本、序列号、真实身份或 `data/` 文件；隐私扫描通过。

**估算**：2 人日；**依赖**：W2/W3 结构模型；与 W4 可部分并行（注意 `tests/replay/AGENTS.md` 索引）。

---

### W6 门禁治理、skip 清单、性能预算与覆盖报告

**目标**：让新增/意外 skip 可见且可阻断，让覆盖类型和改动效果可报告，防止测试体系再次长出“隐性盲区”。

**范围**：`.github/workflows/ci.yml`、`scripts/replay_gate.py` 或新增最小 `scripts/test_gate.py`、`tests/testdata/expected_skips.json`（新）、`CONTRIBUTING.md`、`docs/job-agent_测试验收体系_说明.md`、`README.md`、各 AGENTS 索引。

**实施步骤**：

1. **Skip 清单守卫**：
   - 建立固定清单（纯合成、只含测试 ID + 稳定原因枚举，如 `corpus_unavailable`/`local_corpus_empty`/`zero_strict_fixture`，不含路径或业务数据）；
   - 用一次 unittest 运行收集跳过测试 ID/原因并与清单比较；优先扩展现有 `scripts/replay_gate.py` 或新增最小脚本（仅标准库，不重复运行第二遍测试），CI 调用该入口；
   - 新增未登记 skip、清单中已消失/原因变化均失败；本机带语料时 0 skip 按本地门禁记录，不要求 CI 有语料。
2. **CI 门禁**：保持 Ruff 0.17.7、`sync_skills.py --check`、gitleaks、根 unittest（经清单守卫入口）、显式 hardening、三条离线黄金集校验；不引入真实语料、`.env`、手机或网络。跨平台 Windows/Linux 均跑同一入口。
3. **性能基线**：实施前后记录无本机语料/带语料根测试墙钟与测试数；新增场景采用参数化并检查新增耗时，目标增幅 ≤30 秒；超出时优化夹具/合并场景并记录原因，不删除断言。
4. **覆盖与报告**：在 `docs/job-agent_测试验收体系_说明.md` 增补近期测试缺口与整改映射、skip 口径、覆盖类型（合成合同/脏状态场景/结构回放/本机真机语料/真机现场观察分开报告）；不把 skip 计入通过、不把合成/回放称为真机通过。
5. **文档同步**：更新根 `AGENTS.md`、`docs/AGENTS.md`、`tests/AGENTS.md` 及相关子目录索引中的文件/基线/验证命令；按规则同步 `skills` 若涉及用户可读说明（本计划预计不改 skill，如改则 `scripts/sync_skills.py sync` + `--check`）。

**验收**：

- CI 在无本机语料环境通过，且跳过清单恰好匹配登记项；新增未登记 skip 能失败。
- 门禁命令完整输出 executed/skipped/failed 与清单差异，不含真实内容；本地带语料回放仍可单独 0 skip 通过。
- Ruff、skill 同步检查、gitleaks、根 unittest、hardening、三条离线校验全通过；Windows/Linux CI 结果记录。
- 文档索引与基线同步，无文档指向已删除/改名文件。

**估算**：1–2 人日；**依赖**：W1–W5 的清单与测试稳定后合入。

## 6. 里程碑与排期（建议顺序，估算非承诺）

| 阶段 | 内容 | 并行关系 | 预估 |
|---|---|---|---:|
| P0 基线冻结 | 实测当前根测试/无本机语料耗时与计数；确定 W2/W3 共享构造器 API 边界；完成 W1 回溯清单 | 单独先做 | 0.5 人日 |
| P1 夹具与闭环 | W1 贡献/回归流程 + W2 页面/设备夹具 + 第一批页面形态回归 | W1 与 W2 可并行 | 2–3 人日 |
| P2 脏状态场景 | W3 `state.py` + 跨 operation/跨 job 场景与不变量 | 依赖 P1 API 冻结 | 3–4 人日 |
| P3 规则与回放 | W4 决策表/矩阵 + W5 合成结构回放与 local corpus 说明 | 可并行（索引文件避免同改冲突） | 2–3 人日 |
| P4 门禁与收口 | W6 skip 清单/CI/性能/文档/全量验收 | 依赖 P1–P3 | 1–2 人日 |

总估算约 **9–13 人日**（离线、无手机依赖）；实际按 review 和发现的生产缺陷另计。

## 7. 任务间依赖与文件冲突控制

- W2 与 W3 都要扩展 `tests/support/`：先由 P0 定义最小 API/文件边界（建议 `xml.py`/`fakes.py` 管页面与设备，`state.py` 管数据库状态，`database.py` 保持当前快速模板职责），避免同时大改同一文件。
- W4 与 W5 都可能触碰 `tests/test_workflows/AGENTS.md`、`tests/replay/AGENTS.md`、`tests/AGENTS.md`：先做小范围索引同步或由最后一个整合提交统一更新，避免语义冲突。
- W6 依赖 W1–W5 稳定后的 skip 清单和命令入口；在 P4 前不做强制 skip 清单合入，避免频繁改基线。
- 生产代码修复不混入测试基础设施提交；发现生产缺陷时单独提交“修复+回归测试”，不借测试计划改行为。

## 8. 风险与应对

| 风险 | 影响 | 应对 |
|---|---|---|
| 合成夹具越做越复杂、维护困难 | 测试难理解、改一处坏多处 | 构造器参数化 + 默认向后兼容；只抽象有 ≥2 使用方的能力；测试包 helper 转调共享构造器，不复制生成器 |
| 过度拟合历史 bug | 只修单样例，同类边界再漏 | W1 要求同类允许/拒绝边界；W4 决策表/矩阵；W3 不变量断言 |
| 测试变慢或出现真实等待 | 本地/CI 超时、开发体验下降 | 统一 `ClockTestCase`/`initialized_db`/只读缓存；禁止新增真实 sleep/子进程；实施前后测耗时，预算 ≤+30s |
| 夹具与真实页面漂移 | 测试全绿但真机仍出错 | W5 真机问题→本机真实语料→脱敏结构合成帧闭环；真实设备只用于发现/冒烟，不宣称覆盖 |
| 隐私/凭据泄漏进公开仓库 | 违反公开仓库规范 | 合成占位；禁止 `data/`、`.env`、真实画像/聊天/截图；提交前 grep/隐私检查；`gitleaks` 仍需 CI 最终确认 |
| Skip 被当通过或被意外增加 | 覆盖假象 | W6 skip 清单守卫；未登记 skip 失败；报告区分通过/跳过/未覆盖 |
| 规则表与代码/文档失配 | 测试和真实合同背离 | 规则表变更与测试/文档同提交；docs/AGENTS 索引同步；review 检查映射行 |

## 9. 全局验收标准（完成定义）

本计划完成需同时满足：

1. **功能与回归**：根 `python -m unittest discover -s tests -q` 全部通过；无本机语料环境只允许清单内既有 skip，带本机语料环境本地回放 `failed=0`、`skipped=0`、`coverage=complete`；无失败/错误。
2. **新增覆盖有效性**：W1 回溯清单中的近期可复现问题均有确定性回归；抽查修复前失败/修复后通过；W3 九类场景和 W4 规则矩阵均落地并有文档映射。
3. **夹具与结构**：W2 共享构造器被复用且默认保持旧测试兼容；W5 新增结构合成回放自包含、无本机语料不 skip；无真实数据进入 Git。
4. **门禁与一致性**：Ruff 0.17.7、`sync_skills.py --check`、三条离线黄金集、显式 hardening 层通过；W6 skip 清单守卫能拦截新增未登记 skip；Windows/Linux CI 记录通过。
5. **性能**：实施前后基线记录完整；增量墙钟符合预算或已记录批准理由；未用删断言/增 skip 换速度。
6. **文档与索引**：`docs/AGENTS.md`、根 `AGENTS.md`、`tests/AGENTS.md`、相关子目录 `AGENTS.md`、测试验收体系说明和回放实施计划均同步更新；状态/基线计数与实际一致，不把计划/回放/离线结果冒称为真机通过。
7. **安全边界不变**：授权、unknown 不重放、单次发送/点击、草稿/哈希/Freshness、审计/幂等/旧记录保留断言不弱化；生产行为无未经评审变更。

## 10. 发布与回滚

- 按 W1–W6 分小提交/分支推进，每个工作流独立验证并更新索引；避免把全部测试基础设施与生产修复合成一个不可回滚的大提交。
- 新增测试/夹具默认先合入，skip 清单在 W6 完成后再切换为强制门禁；如门禁误报，在清单中显式登记原因并单独 review，不放宽或删除原断言。
- 若某类夹具/场景导致不稳定或性能超预算，回退该夹具/场景改动并保留问题记录，用更小参数化场景替代；不得回退安全断言或增加未登记 skip。
- 回滚后仍保留本机不提交的真实证据路径与后续处理任务，按确定性方式进行下一次回归。

## 11. 立即执行清单（P0）

1. 在干净主工作树和无本机语料 worktree 各记录一次根测试基线（收集/通过/跳过/失败、耗时、Ruff/离线校验结果）。
2. 对 2026-12-23–12-27 修复提交逐项列出“已有测试/缺少夹具/规则新增/环境边界”，生成 W1 回溯待补清单。
3. 定义并评审共享构造器 API：`tests/support/xml.py`/`fakes.py` 的页面/设备形态参数、`tests/support/state.py` 的脏状态种子 API；先实现 P1 需要的 W2 与 W3 最小可用部分。
4. 先补最高风险三类回归：历史扫描视口/惯性/重叠、`unknown conversation_start`/重复会话、匹配岗位附件/联系方式/披露去重；验证修复前失败、修复后通过。
5. 完成 P1/P2 后进入 W4/W5，最后在 W6 接入 skip 清单、CI、性能与文档收口。

## 12. 执行状态（2026-12-28）

W1–W6 已按计划完成并合入 main，全部为离线合成夹具/测试/脚本/文档改动，未改生产行为、未访问真实手机/语料/网络/模型：

- **W1/W2**：`CONTRIBUTING.md` 增加真机问题到确定性回归检查清单；`tests/support/xml.py` 新增 `chat_message`/`chat_viewport`/`generic_overlay_fields`/`job_match_suggestion_sheet`/`inline_attachment_consent_card`，`tests/support/fakes.py` 的 `SnapshotDevice` 增加 `advance_on_dump`、`swipes` 记录与最小 IME 合成命令/收起回调；补充通用字段误判、建议层独占容器、边界/内部裁切、空残片/未知方向/重复 ID/缺 bounds、消息视口内手势、瞬态 unknown 变体回归。
- **W3**：新增 `tests/support/state.py` 与 `tests/test_workflows/test_stateful_scenarios.py`（11 方法 / 16 参数子场景），覆盖旧库时间戳默认值、遗留 unknown 恢复/阻塞、重复会话打开前/开聊前/发送前跳过、同键已记录出站复用与冲突、披露历史/草稿去重与自定义披露。
- **W4**：`tests/test_workflows/AGENTS.md` 固定四张业务规则决策表（42 条规则行与逐行测试映射），`workflows/AGENTS.md` 增加摘要；在现有主题测试新增/扩展参数化高风险矩阵（新增 4 方法、27 子场景，扩展 5 方法、44 子场景）。
- **W5**：`tests/replay/sequence_fixtures.py` 新增纯合成结构帧/catalog/序列构造器，`tests/replay/device.py` 增加显式 opt-in `read_transitions`，扩展合成回放覆盖裁切/残片/通用字段/建议层/内嵌附件/瞬态页/多屏重叠缺口无进展；新增不 skip 的合成回放用例。
- **W6**：新增 `scripts/test_gate.py`、`tests/testdata/expected_skips.json`（47 项纯合成 skip 清单）与 `tests/test_scripts/test_test_gate.py`（10 方法）；CI 根测试步骤改用一次运行的 strict skip 清单门禁，本地带语料使用非 strict；更新 CI/脚本/测试目录与使用说明文档。
- **最终门禁（2026-12-28 本机验证）**：带本机语料主工作树 `python scripts/test_gate.py --manifest tests/testdata/expected_skips.json -q`：1285 收集、1285 通过、0 skip、0 失败；干净无本机语料 worktree `--strict-manifest`：1285 收集、1238 通过、47 个清单内 skip、0 失败，清单差异全部为 0；`ruff 0.17.7`、`scripts/sync_skills.py --check`、三条离线黄金集校验通过。仅在无本机语料的真实 worktree 上验证 strict skip 清单，带语料主工作树 0 skip 属预期更完整覆盖；未在真实模型上执行。
- **短列表无筛选按钮边界补充（2026-12-28）**：按用户授权在真机（当前 BOSS 消息列表 9 行）只读确认 `filter_control_absent=true`，3 个 HR 行由 `visible_badge_count` 识别 `unread=true` 并成为 `manual_scan` 候选，4 个 HR 行因 `badge_subcontrol_unavailable` 保持 unknown；未点击筛选、未打开会话、未发送/删除、未改真实状态，原始 XML/截图与脱敏汇总仅留本机忽略目录 `data/acceptance/2026-12-28-short-list-filter/`。旧解析在缺控件时输出 `filter_active=null`/`filter_source=filter_state_unknown` 并阻断 `inbox reply`/收尾恢复/拒绝删除；后续修复将消息列表存在 RecyclerView 且 XML 明确无筛选控件/容器的短列表判为未筛选（`filter_active=False`、`filter_source="unfiltered"`、保留 `filter_control_absent`），控件存在但选中态不明仍保持 `filter_state_unknown` 阻断。同步补充确定性回归（`test_badge_evidence` 短列表缺控件 XML/截图红点候选；`test_contract_filter` manual_scan 红点候选、未知 HR 不当候选与缺控件解析；`test_filter_restore`/`test_inbox_reply_flow`/`test_inbox_verify_and_records`/`test_inbox_reconcile`/`test_unread_recovery`/`test_cleanup_delete` 覆盖短列表恢复、发送、拒绝删除与清理及控件状态未知阻断）。
- **短列表顶部搜索框边界证据修复（2026-12-28，离线合成，item44 后修正）**：实机确认 BOSS 消息列表顶部没有“顶部”文字标签，列表滚回顶部时 XML 才可见 `EditText et_input '搜索联系人、公司、聊天记录'`，列表滚离顶部后该搜索框消失；旧 `_boundary_evidence` 仅识别“顶部”/top 与 `tv_foot` 导致 `top_evidence=None`/`top_reached=None`，`auto run` 仍以 `list_scroll_no_progress` 重试 3 次后 `review:1879 retry_exhausted` 停机。现 `actions/boss/messages/list_parser.py::_boundary_evidence` 在 `MESSAGES` 页面把行子树外、屏幕内、位于 RecyclerView 视口上方且仍显示占位符的唯一可见 `et_input`（EditText）搜索框识别为 `top_evidence="top_visible"`/`top_reached=True`，隐藏节点/祖先、离屏、行内、已输入其它文本的搜索态与非消息列表页面不误判，聚焦但保持占位符仍可作顶部证据，滚离顶部搜索框消失后不再报顶部；`tv_foot`/底部与“顶部”/top 标签证据保持。`test_conversation_list` 扩展现有边界用例覆盖可见/隐藏/滚离/离屏/行内/聚焦/输入态/非消息列表搜索框；`test_list_scroll` 覆盖顶部搜索框滚动无变化 `top_reached=True` 与滚离顶部后 `top_reached=None`；`test_contract_filter` 覆盖搜索框解析后 `scroll_list`（`changed=False`、`scan_direction=up`）返回 `list_exhausted`/`coverage_unproven=False`，长列表无边界证据仍 `list_scroll_no_progress`。仅合成 XML/临时库/替身验证，未读取/修改真实 `.env`、`data/`、画像、数据库或设备，待协调端合并后实机复验。
- **短列表滚动方向边界修复（2026-12-28，离线合成；实机复验 item43 后修正）**：实机短列表无筛选控件、约 10 条（首屏约 8 行），滚到底后再向上可滚回顶部；在顶部继续向上滑动页面不变（`changed=False`）且 `top_reached=True`/`bottom_reached=False`。旧修复在 `scan_direction=up` 时错查 `bottom_reached=True`，导致顶部仍被判 `partial/list_scroll_no_progress`，`auto run` 重试 3 次以 `retry_exhausted`/`review:1875` 停机，剩余未读（陈刚等）无法消费。现 `scroll_list` 在 `filter_control_absent=True`、`changed is not True` 时按方向检查同侧边界：`direction=up` 需 `top_reached=True`，`direction=down` 需 `bottom_reached=True` 才判 `list_exhausted`（带 `coverage_unproven=False`/`scan_direction`）；`down` 未到底仍反向切 `up`；仅对侧边界、边界 unknown、长列表或非 `filter_control_absent` 的无进展仍保留 `partial/list_scroll_no_progress` 保护；`scan_list`/`scroll_list` 的 `list_exhausted` 与 `restore_filter` 收尾路由合同一致。`test_contract_filter` 更新短列表扫描→滚动→`list_exhausted`→`restore_filter` 集成路径（含未读候选先处理、只读行、空列表）、补充方向边界表（up/down 同侧边界、down 反向切 up、无同侧边界与长列表保护）及 `scan_list` 状态字段断言；`test_list_scroll` 保留短列表无筛选控件滚动无变化返回证据回归。仅合成 XML/临时库/替身验证，未读取/修改真实 `.env`、`data/`、画像、数据库或设备，待协调端合并后实机复验。
