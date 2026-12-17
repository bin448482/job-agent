# job-agent 回放语料库实施计划

- 日期：2026-12-11
- 来源：`docs/job-agent_开发效率_复盘.md` 第 1 条建议（2026-12-11 讨论确认三档拆分），及四份只读调研（本机忽略目录 `data/analysis/replay/`）：
  - `w1-device-surface.md`：Device 接口面与注入链
  - `w2-corpus.md`：真机语料盘点与 catalog 格式
  - `w3-test-harness.md`：测试替身清算与迁移方案
  - `w4-pure-functions.md`：可离线回放逻辑与覆盖边界
- 性质：实施计划。本文不改任何生产代码、不新增运行逻辑或安全门槛；回放通过不构成任何工作流实机验收结论。

## 当前状态摘要（截至 2026-12-17）

- 阶段 0–2 已按本计划所述离线实施；阶段 3 因缺少连续真机帧序列仍未实施。阶段 4 已有部分合成 workflow 预演，不再是“尚未开始”：target 单会话、批量筛选/扫描/回复、顶部动作与拒绝删除场景均有覆盖，但多会话连续处理、已答去重等范围仍未覆盖，不能据此宣称阶段 4 全面完成。
- 2026-12-14 的 `25076de` 实现顶部三动作均已 `performed` 时跳过顶部动作分支，`62be4ce` 增加对应纯合成回放：五种动作记录预置在已关闭 seed operation，断言零顶部审核帧、零顶部点击、无新增会话级 `graph_action`，并继续正常回复输入/发送序列。该次回放门禁记录为 executed=73、skipped=1、failed=0；用例仅用合成帧和临时库，不读取真实语料或设备。
- 下文记录的 catalog 帧数、标签分布及真实帧覆盖是 2026-12-11 本机测量快照，不是当前工作树可验证数据。本次按任务限制未访问 `data/`、真实语料或 catalog，也未重跑依赖本机语料的门禁；语料缺失时的 skip 不等于覆盖通过。
- 2026-12-12 的阶段 4 暂缓决策是当时状态记录；之后的合成 workflow 预演已按上文逐步补入。阶段 3 的门槛及“回放不构成实机验收”边界仍有效。

## 一、决策摘要

1. **注入点在 `Device` 一侧，不在 workflow→业务动作一侧。** workflow 抽象动作、`BossActions(device)` 抽象设备、测试 `_FakeDevice` 快照序列均已存在，缺的是真实数据保真。注入到动作层输出会绕过 `actions/boss/` 内的解析/身份代码（历史上 `identity_mismatch` 等问题所在层），没有价值。
2. **三档分工，按序实施**：档 1 单帧静态语料（主价值，先做）→ 档 2 只读 `ReplayDevice`（次价值）→ 档 3 虚拟状态转移的完整动作回放（有门槛的可选项）。真机兜底不可替代：tap 到达、动画时序、输入法、发送/删除真实副作用只能真机验证（W4 第 6 节清单）。
3. **第一版 `ReplayDevice` 只读**：实现全部 13 个 `Device` Protocol 成员，5 个读方法正常返回配对帧数据，8 个写方法明确抛结构化错误 `replay_write_unsupported`（`effect_may_have_occurred=False`），不静默成功、不抛 `NotImplementedError`、不继承真实 ADB 类（W1 第 5.1 节）。
4. **不新增正式 CLI 入口**：CLI 五处构造点均直接使用 `AndroidAdbDevice`，无 device 注入参数（W1 第 2 节）。第一版由离线调用端自构 `BossActions(replay_device)`；正式 `cli --replay` 另行设计，不在本计划 scope。
5. **语料与期望只留本机**：真实 XML/截图留在已被忽略的 `data/acceptance/`，catalog 只存相对路径与结构化标签，仓库只提交测试代码（断言结构与相对关系，不写真实姓名、公司、聊天正文）。

## 二、基线与口径更正

复盘统计与本次四份调研的实测存在三处出入，本计划以调研实测为准，复盘文档同步更正替身计数：

| 项 | 复盘原记 | 调研实测（2026-12-11） | 本计划采用 |
|---|---|---|---|
| `_FakeDevice` 类数 | 6 | **5**（jobs、navigation、messages、cleanup、evidence）；`tests/test_workflows/test_workflows.py` 只有 fake actions/context，非设备类 | 5 |
| 验收目录 / XML | 90 个 / 658 份 | **91 个目录、2,219 文件、665 XML / 690 PNG**（W2；W3 文件元数据计数一致）。差额为统计时点新增运行 | 665，注明时点 |
| XML 可用性 | 未拆分 | 665 中 **29 份解析失败**，636 份可按结构分类：列表 269、聊天 71、详情 32、弹窗 23、筛选面板 6、其它/未识别 235（W2 第 3 节，互斥优先级近似分类） | 按此拆分使用 |
| 全量测试基线 | 未记录耗时 | 根目录 discovery 实测 **449 tests、36.512 秒通过**；`tests/test_workflows`（14）与 `tests/test_database`（6）因所在子目录无 `__init__.py` 未被根 discovery 递归发现，文件内合计 469（W3 第 2 节） | 449 为基线；发现规则缺口不在本计划 scope，单列观察项 |

另两项结构性实测决定方案形态：

- **配对命名不唯一**，三种取证生产者模板不同（W2 第 2、4 节）：B1 为 `<operation_id>-attempt<N>-before/after.xml/.png`；清理删除为 `<phase>-ui.xml` + `<phase>-screen.png` + `foreground.json`；未读为序号-阶段子目录内的 `ui.xml` / `screen.png` / `foreground.json`。精确同 stem 配对仅 182 对，按 `-ui/-screen` 尾缀归一后同一目录可配对 613 份；至少 52 份 XML 无配对 PNG、PNG 多 77 份。目录内 61 个双格式目录中 39 个 XML/PNG 数量相等且可一对一匹配，其余不得由"同目录"推断同时刻配对。
- **读动作存在条件写分支**：`read_job_detail` 在可滚动容器时会调用滑动手势（`actions/boss/jobs.py:708` 的 `_gesture`），不是保证只读（W1 第 5.1 节）。第一版详情字段验证走非滚动帧的 `_detail_values` / `_make_detail` 解析路径，不改 XML 掩盖滚动分支。

## 三、目标架构

```mermaid
flowchart TD
    A["data/acceptance 真实证据帧<br/>三生产者模板，配对状态显式标注"] --> B["catalog.json 本地清单<br/>相对路径 + 结构化标签 + 配对状态"]
    B --> C["tests/replay loader 校验<br/>帧完整性 / 配对 / 标签置信度"]
    C --> D1["档1 单帧静态解析<br/>_classify_ui / parse_conversation_list<br/>_view_from_xml / 身份与候选判定"]
    C --> D2["档2 只读 ReplayDevice<br/>BossActions 读动作<br/>inspect_page / read_job_list<br/>read_conversation_list / read_conversation"]
    D1 --> E["离线断言：页面类 / 字段存在性<br/>身份三态 / unread 三态 / 筛选来源"]
    D2 --> E
    E --> F{"全绿?"}
    F -- "否" --> G["离线改解析或判定<br/>重跑全库"]
    G --> D1
    F -- "是" --> H["可选档3：虚拟状态转移<br/>仅对已有完整帧序列的 1-2 个动作"]
    H --> I["真机<br/>仅验证时序与真实副作用"]
```

要点：

- 新增代码全部位于测试侧 `tests/replay/`，不进入 `actions/device/` 生产包，避免把替身 shipped 进运行时，也避免触发设备层扩展的四步流程。将来若要正式 CLI 回放，按设备层扩展规范另行申请，不预留参数。
- `ReplayDevice` 与现有 5 个 `_FakeDevice` 并存：旧替身继续覆盖动作时序、错误注入与编排分支；回放只替换"真实 XML 结构导致的解析结果"这一类断言（W3 第 4 节迁移原则）。

## 四、Catalog 设计

在 W2 第 6 节提案基础上增加帧完整性与标签置信度字段。catalog 文件放本机忽略目录 `data/analysis/replay/catalog.json`，由离线构建脚本扫描 `data/acceptance/` 生成，禁止手工把真实内容写进任何字段：

- `run` 层：`run_id`（随机/合成标识）、`scenario`（业务场景枚举）、`source_dir`（相对路径）、`producer`（`b1_open | cleanup_delete | unread_visual`）、`device_profile`（屏幕尺寸数组）。
- `frame` 层：`frame_id`、`seq`、`files.xml/png`（相对路径，缺失为 `null` 并填 `missing_reason`）、`foreground`（package/activity，来自同阶段 `foreground.json`，无则 `null`）、`pair_status`（`paired | xml_only | png_only | parse_failed`）、`page_type`（`messages | detail | chat | filter | dialog | other`）、`label_confidence`（`confirmed | llm_screened | inferred`，见下）、`boundary`（`step_id / phase / is_step_start / is_step_end`）、`next_transition`。
- **配对规则按 producer 分别实现**（B1 的 before/after stem、cleanup 的 `-ui/-screen` 阶段名、unread 的序号子目录），无法确证同时刻的一律标 `xml_only`/`png_only` 单帧可用、不参与配对断言；29 份解析失败帧标 `parse_failed`，只作负例统计，不进入正例断言。
- `tests/replay/catalog.py` 负责模型、加载与结构校验；`tests/replay/build_catalog.py` 负责只读扫描三类 producer 并生成本机 catalog。缺 foreground 的帧可用于不依赖前台的单帧解析，但不得进入要求前台的读动作严格集；截图尺寸与记录的 `ScreenSize` 不一致、或来源不明时标为不可回放并记录 `unusable_reason=dimension_mismatch|metadata_missing`，不得猜测尺寸或强行配对。尺寸/前台缺失计数须进入本机报告。
- **标签置信度分级**：`inferred` 标签由结构标记自动生成（W2 第 3 节的 resource-id/class 规则），仅要求解析不崩、返回 `PageState`；`llm_screened` 标签经视觉模型预筛且通过抽检后可进入严格集（规则见下）；`confirmed` 标签经人工看图确认后做严格字段断言。禁止把 `inferred` 或未经抽检的模型标签直接当严格期望——"其它/未识别"235 份不得默认归类为某个页面。
- **LLM 预筛分工（2026-12-11 确认）**：人工逐帧看图是主要成本项，视觉模型可代劳初标，但其标签不得自称为 `confirmed`，也不得单独充当严格期望。流程：结构标记先打 `inferred`；视觉模型仅对严格候选子集和 `other` 中有配对 PNG 的帧做离线初标，输出仅限页面类别枚举、置信度和固定原因码（不输出 OCR 文本、姓名、公司或聊天正文），且不用于未读角标细节、筛选选中态和身份标签（这三类分别由 XML/像素代码与相对关系判定，见第七节）。结构标签、模型标签与代码分类器 `_classify_ui` 三者一致的帧进入 `llm_screened` 候选；任意不一致的帧全部进人工队列逐帧确认。人工另对自动通过帧随机抽样（样本量不低于自动通过数的 10% 且不少于 10 帧），抽样错误率超过 2% 则整批不予升格、退回人工全量确认；抽检通过的 `llm_screened` 帧方可进入严格断言集，报告中须单独给出模型标签数、抽样数和错误数。批量把真实截图发给外部视觉模型是新的数据流（与运行时单张截图不同），须项目维护者在阶段 0 先确认所选模型配置与服务商数据留存方式；未批准时跳过本层，按原人工流程执行，不视为缺口。
- 阶段 0 由项目维护者指定人工审核人，并在阶段 1 开始前冻结严格断言候选清单；报告候选总数、已确认数、经抽检升格的 `llm_screened` 数、待确认数。仅候选清单内全部完成 `confirmed`、经抽检升格的 `llm_screened` 或明确排除并记录原因，才算标签审核完成；不要求把整个语料库升 `confirmed`。235 个 `other` 保持未知类别，除通用解析结果类型外不做页面语义断言；进入严格集须逐帧人工确认，或完成上述模型初标且三方一致并通过该帧所属批次的抽检。
- 同一会话的相对关系（两帧身份相等、角色后缀剥离后相等）用匿名 `session_group_id` 关联，不存身份原文。

## 五、分阶段实施

每阶段给出交付文件、验收命令与完成判据。离线测试运行不运行设备、ADB、LLM，不写正式业务库；唯一的例外是第四节的标签预筛——它发生在测试运行之外、由维护者确认数据流后离线执行，结果只以枚举标签形式回落本机 catalog。

### 阶段 0：目录骨架与 catalog 构建器（前置）

- 新增 `tests/replay/__init__.py`（根 discovery 递归发现子目录的必要条件，W3 第 4 节实测）、`tests/replay/catalog.py`（catalog 数据结构、加载校验、按标准跳过逻辑）。
- `tests/replay/build_catalog.py` 离线扫描语料生成 `catalog.json`，输出计数报告：总帧数、各 `pair_status` 计数、各 `page_type` 计数、`parse_failed`、前台缺失、尺寸缺失/冲突数；报告只含计数和固定类别，不输出原始相对路径或正文。loader 校验 catalog 版本、相对路径不越出语料根目录、文件存在性和配对元数据；loader 不负责从不明确文件名推断配对。
- 验收：`python -m unittest tests.replay.test_catalog` 通过；语料存在时构建成功，语料缺失时测试显式 `skip` 并报告 skipped（不静默零测试算绿）。

### 阶段 1：单帧静态语料（档 1，主价值）

按 W3 迁移顺序逐域新增回放断言，只调用纯解析/判定函数，不经设备：

1. **识页**（`test_page_replay.py`）：对 `confirmed` 或经抽检升格的 `llm_screened` 标签帧断言 `_classify_ui(foreground_package, foreground_activity, ui_xml).kind`；对 `inferred`/`other` 帧只断言返回 `PageState`，不对 `other` 强加页面期望。`parse_failed` 在提供 BOSS 前台包的负例中应断言 `_classify_ui` 抛 `ValueError("invalid UI hierarchy")`，不能期待其降级为 `PageState`。弹窗 vs 内嵌卡帧做正反例配对。
2. **职位列表/详情**：对列表帧断言 `parse` 路径的结构（卡片计数、字段存在性、身份三态）；详情帧走非滚动帧解析路径（`_detail_values` / `_make_detail`），不覆盖滚动分支。
3. **会话列表与聊天正文**：列表帧断言行结构、身份唯一/歧义、未读三态（XML 角标证据；像素角标只在真实配对 PNG 时断言，合成空白图路径继续由旧 fake 覆盖）；聊天帧断言 `_view_from_xml` 的方向/类型/节点顺序结构，不复述正文。
4. **筛选/恢复/清理候选**：只做候选与状态解析断言（含筛选面板 6 帧、弹窗候选、清理目标行候选与确认框结构判定），**不执行删除、不点击**。

完成判据：冻结严格候选集全部人工确认、经抽检升格的 `llm_screened` 或逐项排除；每域已确认/已升格帧严格断言全绿；`inferred`、`other`、`parse_failed` 与不可回放帧计数分别和 catalog 报告一致，`parse_failed` 负例异常合同通过；阶段报告同时给出候选、confirmed、llm_screened（含抽样数与错误数）、排除、pending、strict 通过及 skip 数。断言输出只含 fixture ID、类别与原因码。

### 阶段 2：只读 `ReplayDevice`（档 2）

- 新增 `tests/replay/device.py`：实现 13 个协议成员。读方法从当前帧返回 XML、配对 PNG、 `ForegroundApp`、`ScreenSize`、`get_state`；实例携带 `trace` 与 `device_alias` 等 `BossActions` 所需属性（基线见现有 fake 的构造约定）。**不继承 `AndroidAdbDevice`**（W1 第 5.1 节：继承后遗漏写方法可能穿透到真实 transport）。
- 写方法（`launch_app/tap/swipe/long_press/input_text/prepare_text_input/restore_text_input/press_key`）抛 `DeviceOperationError(reason="replay_write_unsupported", effect_may_have_occurred=False)`，并记录调用供断言"零真实派发"。
- 帧选择语义（W1 第 6 节）：第一版为**固定帧模式**——调用端显式选定帧，重复读取返回同一帧，避免 foreground 预读、重复 dump、尺寸缓存产生游标错位。帧绑定按"一次观测"的原子单位（XML+PNG+前台+尺寸同出自一帧），任何 getter 都不擅自推进。固定帧只适用于不要求页面变化的静态读取；任何内部轮询若持续读同一帧，必须以既有 deadline/错误返回结束，不得无界重复或把未变化帧伪装成成功。
- 可离线覆盖的动作面：`inspect_page`、`read_job_list`、`read_conversation_list`、`read_conversation`、`capture_recovery_evidence` 及直接解析函数（facade 位置见 W1 第 5.1 节）。涉及条件写分支或页面变化等待的完整动作（如可滚动帧的 `read_job_detail`、`scroll_conversations`、`scroll_conversation`）不计入固定帧成功覆盖；只验证其明确拒绝写操作后的公开结果、`effect_may_have_occurred`、已记录调用及可能的收尾读取/恢复调用。不得断言拒绝后所有方法调用必然立即停止；例如输入法 session 已建立时仍会尝试恢复，部分菜单失败路径会尝试 BACK。
- 完成判据：上述静态读动作在 `confirmed` 或经抽检升格的 `llm_screened`、且元数据完整的配对帧上离线跑通；不可回放帧有明确原因且不会进入严格动作集；写调用全部以结构化错误拒绝且 `effect_may_have_occurred=False`；失败分支的状态、effect 和允许的收尾调用与现有合同一致；无 ADB 子进程、无网络。

### 阶段 3：虚拟状态转移（档 3，有门槛可选项）

仅当某动作已有完整帧序列（含中间的未变化帧）且确需验证其内部轮询/重试分支时才做，逐动作单独设计，第一批候选不超过两个（筛选面板轮询、`open_conversation` 有界重试）：

- 在离线包装层维护 `(当前帧, 写操作归一化签名) → 下一帧` 转移表，签名只用操作类别与目标区域类别，不含真实输入正文；转移不匹配报回放序列错误。
- 虚拟写成功只允许在显式开关 `allow_virtual_transitions=True` 的测试实例上开启，默认关闭；所有虚拟调用仍记日志。
- 不改 `Device` Protocol（不加 begin/end action 成员），不改 workflow 与业务合同。

### 阶段 4：workflow 离线预演（试点）

- 选一条路径最短的链路试点（建议 `unread-reply` 单条只读段，或清理的只读扫描段）：`ReplayDevice` + 临时 SQLite 库 + 假 LLM transport，离线检查路由、授权门、审计顺序与点击上限计数。
- 阶段 2–3 未完成前不做此阶段；不使用正式 CLI（无注入点），由测试调用端构造依赖。
- 完成判据：预演只断言编排与计数结论；发送/删除等副作用步骤只核对"应派发参数"，不宣称真实效果。W4 的 6/8 是建成 harness 后的可离线执行潜力，不是当前覆盖率，试点报告须按此口径表述。

## 六、测试接入与迁移顺序

- 发现规则：`tests/replay/` 必须含 `__init__.py`，否则根 discovery 不递归。已知 `tests/test_workflows/`、`tests/test_database/` 缺 `__init__.py` 因此 20 个方法未被根 discovery 发现——这是既有问题，本计划只记录、不顺带修复，避免扩大变更面。
- 缺语料策略：类级 `@unittest.skipUnless` 检查仓库根下 `data/acceptance` 存在且含 XML；缺失时报告 skipped。catalog 为空、目标页面类别零帧、strict 候选零帧也须报告明确的 `zero_fixture`/`zero_strict_fixture`，不能作为该域通过；skip 或零测试不算覆盖通过（W3 第 5 节）。
- 迁移顺序（W3 第 4 节）：先只留骨架跑通识页 → 职位解析 → 会话列表/未读筛选解析 → 页面/筛选/删除候选解析 → 逐文件把"真 XML 结构导致的解析结果"断言换成回放 fixture。旧 fake 保留时序与注错覆盖；CLI evidence 的合成设备、workflow 层 fake actions、doctor 的 ADB 子进程 stub 各自留在原层，不并入回放。
- 每步验证：对应 replay 子集测试、原测试文件、根 discovery 全量；并更新 `tests/AGENTS.md` 索引一一对应。
- **文档与索引同步（每阶段同批完成，不留到收尾）**：
  - 阶段 0 创建 `tests/replay/` 时同批创建 `tests/replay/AGENTS.md`（目录用途、catalog 位置、目标测试命令、缺语料 skip 语义、已知限制），并在 `tests/AGENTS.md` 增加对应条目，根 `AGENTS.md` 的 `tests/：` 索引行同时补“回放语料回放”。
  - 每个迁移步完成后更新 `tests/AGENTS.md` 对应条目；`docs/AGENTS.md` 的回放计划条目与本计划状态行只在对应阶段实际完成后才改，不得提前把“仅计划”写成已实施。
  - 索引只写入口、命令与边界，不写语料内容、相对路径或原始目录名（见第七节）。
- **三条必须写进索引的边界**：
  1. 回放全绿不构成任何工作流实机验收结论（第九节），索引须显式声明，防止把回放通过当作实机通过。
  2. `tests/replay/` 是**长期提交**的测试代码，不适用 `tests/AGENTS.md` 中“工作流开发期单元测试为临时本地文件、不提交”的约定；两者须在同一索引里区分清楚。
  3. 语料缺失时按 skip 报告；`skip`、`zero_fixture`、`zero_strict_fixture` 均不算该域通过。
- **worktree 与语料可达性（派发/执行前必须说明）**：`data/acceptance/` 与 `data/analysis/replay/` 均为 gitignored，新建 worktree 只含 Git 跟踪文件，不含语料；在独立 worktree 内直接运行会全部 skip。需要真实语料验证时，由执行方在本机以目录联接或复制把语料暴露到该 worktree（不提交、不写进索引），或在主工作区就地验证，并在报告中写明语料来源与 skip 数量。编排配置中的 `SNAPSHOT_DIR=tests/testdata/snapshots` 与本计划“不复制真实语料进 `tests/testdata/`”的约束不能直接对接，截图类参考仍传绝对路径。

## 七、断言与隐私规则

| 类别 | 应断言 | 不应断言 |
|---|---|---|
| 解析（识页/字段） | manifest 页面类、字段存在性、结构归属、保守缺项/重复状态 | 真实姓名、公司、职位、预览、号码、时间原文 |
| 身份（会话/职位） | same/mismatch/ambiguous/unavailable、唯一性、稳定键优先、证据来源 | 把姓名/公司字符串写进期望、黄金数据或失败消息 |
| 决策（未读/筛选/路由） | unread 三态、filter active/source、route/hold/skip 类别与原因码、写调用数为 0 | 真实 HR 意图、由头像颜色或外发回执推断已读、对真实语料执行点击/输入/发送/删除 |

流程约束：

- 真实帧与 catalog 只留本机忽略目录；提交进仓库的只有测试代码与结构化期望逻辑，提交前按项目第六节做暂存区隐私检查。
- 失败输出限 fixture ID、类别、原因码；不打印 XML、截图路径正文、身份字段。
- catalog 可在忽略的本机文件中保存相对路径供 loader 读取，但测试报告、异常和 CI 日志不得打印这些路径或原始目录名；对日志只用随机 fixture ID 和固定原因码。构建报告也只输出计数/固定类别，不把“相对路径类别”展开成可能包含原始目录名的值。
- "只读"指不对设备执行业务写操作；`BossActions` 仍可能写本机 trace，真实 ADB 的 `dump_ui` 也会创建/删除设备临时 XML（W1 第 1、5.3 节）。回放测试的 trace 必须落入临时目录并在结束后清理；测试输出不得序列化 trace 事件正文或本机证据路径。
- 每次授权真机校准结束时，问题帧按第三节模板补入语料并先标 `inferred`，人工确认后升 `confirmed`（或经第四节模型初标加抽检流程升 `llm_screened`）。
- LLM 预筛的输入只有配对 PNG，输出仅限页面类别枚举、置信度和固定原因码，提示词与结果解析都禁止转录或回显姓名、公司、聊天正文等原文；预筛调用的模型、帧数、费用与失败数须记入阶段报告，调用失败或数据流未获批准时整层跳过并退回人工，不影响其余阶段推进。

## 八、补录清单（按 W2 第 5 节优先级）

| 优先级 | 补录内容 | 说明 |
|---|---|---|
| P0 | 输入框聚焦、IME 切换前后、输入后核验、IME 恢复 | 缺稳定阶段边界，影响"只输入一次"验证 |
| P0 | 发送点击前后、发送结果核验、unknown 现场 | 须区分未点击/已点击未核验/已核验 |
| P0 | 返回列表、筛选应用/扫描/恢复前后 | 明确页面转换与筛选恢复边界 |
| P1 | 清理删除 before/menu/confirmation/after 四阶段全套（含 unknown） | 现有多个 run 只有截图/JSON 无成套 XML |
| P1 | 顶部三入口完整序列（入口/弹窗/取消或确认/动作后） | 现有仅少量人工样本 |
| P1 | 筛选展开/选项/应用/关闭/恢复视口 | 筛选结构帧仅 6 份，场景稀少 |
| P2 | 新职位从列表到沟通的完整业务边界 | B1 点击帧多但未串成一个 run |
| P2 | loading、未知弹窗、导航 timeout、权限阻断等失败态 | 避免只回放理想路径 |

补录在用户授权的实机运行时按现有取证模板同阶段保存 XML+PNG+前台信息，离线入库，不改生产取证代码。

## 九、验证与验收标准

- 阶段 0–2 的每一步：定向测试（`python -m unittest tests.replay.<module>`）+ 根 discovery 全量；以 W3 基线 449 tests / 36.5 秒为参照，新增用例耗时应保持同量级（单帧解析为毫秒级，全库扫描在秒级）。
- 离线测试环境断言：无 ADB 子进程、无设备连接、测试运行期无 LLM 网络调用（第四节的离线标签预筛是测试外步骤，不在测试运行期发生）、无正式业务库写入（临时库除外）。
- 阶段完成判据按第五节逐阶段定义；"语料缺失 skip 数"与"strict 全绿帧数"须在阶段报告中分别给出，不得用 skip 冒充通过。
- 本计划全部完成也只证明解析/决策逻辑对历史真实页面的回归能力；任何工作流是否通过仍以实机验证为准。

## 十、工作量、风险与非目标

### 工作量估算（W3 第 6 节口径，含本计划补充项）

| 项 | 估时 |
|---|---|
| 阶段 0：catalog 构建器、配对规则、跳过策略 | 0.5–1 天 |
| 阶段 1：单帧语料四域断言（不含人工看图确认，见下） | 1–2 天 |
| 阶段 2：只读 ReplayDevice 与读动作覆盖 | 0.5–1 天 |
| 迁移收尾、全量验证、索引同步 | 1–2 天 |
| 阶段 3（可选，有门槛）：虚拟状态转移逐动作设计 | 每动作 0.5–1 天 |
| 阶段 4（可选）：workflow 预演试点 | 1 天 |

阶段 0–2 的实现估算约 3–6 个工作日，不含未定量的人工看图确认时间；严格候选集大小须在阶段 0 清点后再核准排期。启用第四节的 LLM 预筛且抽检通过时，人工工作量只剩三方不一致帧加自动通过帧抽样，不再是候选集全量；但预筛的模型调用耗时、费用和数据流确认不在这 3–6 天内。数据流未获批准或抽检不通过时退回人工全量确认，工期按候选数另计。标签审核量与结构变体整理是主要不确定项，不得在候选数尚未确定时将 3–6 天视为含不限量人工审核的承诺。阶段 3–4 不在首批承诺内，达成里程碑门槛后再排期。

### 三项最大风险（W3 第 6 节）与缓解

1. **语料隐私外泄**：gitignore 不保护测试日志与失败输出。缓解：catalog 只存路径与结构标签，断言与日志格式按第七节，提交前暂存区检查。
2. **语料缺失假绿**：新克隆/worktree 无语料时测试 skip。缓解：显式 skip 并单独报告覆盖计数；本机完整验证与缺语料的 CI 行为分别表述。
3. **回放与真机漂移**：静态帧不含动画、时序与转场。缓解：档 1–2 只验解析与只读分支；时序/副作用继续由旧 fake 与真机覆盖；帧序列不完整时不强行进档 3。
4. **模型标签被当金标准**：视觉模型判错会污染严格期望。缓解：模型标签只能进 `llm_screened` 层，须结构标签、模型标签与代码分类器三方一致并通过人工抽样（错误率阈值 2%）才可升格；不一致帧全部人工处理，模型不得转录原文，也不得给未读角标、筛选选中态和身份标签定案。

另需注意的已知边界：`read_job_detail` 等读动作的条件写分支、筛选失败收尾路径中的 BACK、删除路径中再次读页等都包含写操作，只读回放会按真实错误路径失败，需在断言中如实按期望失败路径处理，不得为求绿放宽业务合同（W1 第 5.2 节全表）。

### 非目标（本计划明确不做）

- 不改生产代码（`actions/`、`workflows/`、`cli/`、`doctor/`、`llm/`）与业务合同、授权与 unknown 语义。
- 不新增正式 CLI 的 `--replay` 或任何设备注入参数；不给 `Device` Protocol 加动作级成员。
- 不做动作层录制结果替换（绕过解析）、不追求以 fake 数量减少为目标、不顺带修复 discovery 缺口。
- 不复制真实语料进 `tests/testdata/`（该目录只允许纯合成黄金数据），不设置"语料缺失即 CI 失败"的门槛。

## 十一、里程碑顺序

1. M0 阶段 0：`tests/replay/` 骨架 + catalog 构建器 + 缺语料 skip 验证；同阶段确定人工审核人、冻结严格候选集清点口径，并确认是否批准视觉模型批量预筛的数据流（不批准则走全人工标签路径）。
2. M1 阶段 1 前两域：识页 + 职位列表/详情单帧断言（含详情非滚动路径）。
3. M2 阶段 1 后两域：会话列表/聊天正文 + 筛选/恢复/清理候选解析断言。
4. M3 阶段 2：只读 `ReplayDevice` + 五个读动作面离线跑通，写拒绝合同验证。
5. M4 迁移收尾：逐文件迁移纯解析断言、全量回归、索引同步；补录 P0 帧（需另行授权实机）。
6. M5（门槛后）：阶段 3 虚拟状态转移（≤2 个动作）与阶段 4 workflow 预演试点，单独排期评审。

## 十二、阶段 0 实测记录（2026-12-11）

阶段 0 已合入 main：`tests/replay/__init__.py`、`catalog.py`、`build_catalog.py`、`test_catalog.py`；根 discovery 523 tests 通过，定向测试 8 项通过，语料存在时构建实际执行而非 skip。

真实语料与本计划假设的三处差异（以实测为准）：

- 前台文件名不是 `foreground.json`。cleanup producer 为 `<phase>-foreground.json`，含 `package`、`activity`、`page_kind`；unread producer 为 `foreground.txt`，是 dumpsys 文本（`topResumedActivity=ActivityRecord{...}`）；b1 producer 没有前台文件。全库 `foreground.json` 数量为 0。
- 尺寸只有 b1 的 `op-*-attemptN.json` 提供（`screen_size`，形如 `[1080,2400]`）；cleanup 与 unread 没有尺寸记录，按第四节记 `metadata_missing`，不猜、不强配。
- 目录内存在大量临时调试命名（如 `scroll-7.xml`、`02-panel.xml`），不属于三类 producer 模板。

本机计数（可复跑 `python -m tests.replay.build_catalog`）：

- 668 份 XML = 499 帧 + 169 未匹配（`no_producer_template` 112、`ambiguous_capture_stem` 53、`attempt_name_variant` 4）；未匹配只有计数，不生成帧。
- 解析失败 30（帧内 2、未匹配 28），与 W2 的 29 份同量级。
- `pair_status`：paired 497、parse_failed 2；`page_type`：messages 215、other 284，chat/detail/dialog/filter 均为 0；标签全部为 `inferred`。
- 前台覆盖：cleanup 431/431、unread 3/4、b1 0/64；尺寸可用：b1 64/64，其余 435 帧 `metadata_missing`。

由此得出两条排期事实：

1. 阶段 1 的严格断言集仍为 0，需要第四节的人工确认（或经批准并抽检通过的模型预筛）才能升格；在此之前只能做 `inferred` 级断言与候选清单。
2. 阶段 2 的严格读动作集当前也为 0："前台 + 尺寸 + 明确配对"三项齐全的帧不存在（cleanup/unread 缺尺寸，b1 缺前台）。可选路径只有补录（第八节 P1）或由维护者决定是否允许从 XML 根 bounds 推导尺寸；在决定前不降低门槛，也不把仅合成的帧当作严格证据。

阶段 1 四域随后合并：`test_page_replay.py`、`test_jobs_replay.py`、`jobs_fixtures.py`、`test_conversations_replay.py`、`test_candidates_replay.py`、`conversation_fixtures.py`；根 discovery 537 tests 通过，其中 5 项以 `zero_strict_fixture` skip（chat、filter、dialog 等域无严格帧）。列表解析覆盖 33 帧/122 卡片、详情非滚动 23 帧、cleanup 候选 215 帧、`parse_failed` 负例 2 帧。严格断言集仍为 0，等待第四节的人工确认或经批准并抽检通过的模型预筛。

阶段 4 迁移（M4）已合并：17 个既有 BOSS 测试方法改为读取 catalog 真实帧（消息列表行结构与未读三态、职位列表/详情字段、清理菜单与确认框四阶段、导航页面识别），仍承担时序、注错、预算、unknown 与像素角标的合成用例保留；根 discovery 555 tests、5 项 skip。

**标签丢失事故（2026-12-11）**：一次 `python -m tests.replay.build_catalog` 重建把 214 帧 `llm_screened` 与审计标记全部冲回 `inferred`；构建器当时按设计把标签重置为 inferred，模型判定未单独存档，无法回填。已改为重建时按 `frame_id` 保留标签白名单字段，并新增 `carried_over_labels`/`previous_catalog_ignored` 报告字段与合成回归；此后重建不再丢标签。

阶段 2 判据在 P1 真机补录后达成：维护者授权在真机（1080×2400）按阶段逐步点击取证，新增 run `p1-capture-20261211` 共 18 帧（消息列表 10、聊天 3、职位详情 1、覆盖层与列表返回 4），全部配对并在采集时记录 `wm size`；维护者分两批（12/12、6/6）逐帧确认后标为 `confirmed`。五个读动作在严格帧上全部跑通：`inspect_page` 18/18、`read_job_list` 1/1、`read_conversation_list` 10/10、`read_conversation` 3/3、`capture_recovery_evidence` 18/18；结构断言覆盖筛选面板 2 帧、长按菜单 1 帧、删除确认框 1 帧。根 discovery 593 tests、1 项 skip（缺通用 `page_type=dialog` 严格帧）。筛选面板与菜单/确认框是覆盖层，分类器只能给出 messages/unknown，严格断言按 XML 结构选帧。第二批补录同时修正 `page_kind` 映射：`job_detail→detail`、其余显式值→`other`，修复前职位详情帧被判成 `other`。

预筛全量重跑（2026-12-11）：候选扩展到全部页面类别，抽样覆盖全部类别；无前台文件的 b1 详情帧按受控规则用 BOSS 包名 + `activity=None` 参与三方一致，来源记 `package_only`。候选 496 跑至 0，三方一致 233 帧（messages 210、detail 22、other 1），维护者抽检 24 帧（含 3 帧 detail 与唯一 other）全部一致、0 错后升为审计通过。当前严格帧 251（messages 220、detail 23、chat 3、other 5），其中 22 帧为 `package_only`；`inferred` 仍有 266 帧（三方不一致或模型失败）。根 discovery 606 tests、1 项 skip。

视觉预筛（维护者已批准数据流）首批实测：60 次调用，58 成功、2 失败、格式拒绝 0；三方一致 29 帧（全为 messages），模型与"结构标签 + 分类器"不一致 29 帧。维护者抽检 10 帧（占自动通过数 34%，0 错）后，这 29 帧升为 `llm_screened_audit_passed=True`；识页严格断言（`_classify_ui`）首次在真实帧上生效且全部判为消息列表。

预筛扩展到全部候选：先后补上"只处理 inferred 帧"与"记录已尝试帧"两次改造（原抽样固定种子会重复重测不一致帧），候选从 403 清到 0。累计 214 帧三方一致升为 `llm_screened`（messages 213、other 1），维护者抽检 19 帧（10% 且不少于 10 帧）全部一致、0 错后标为审计通过；其余 285 帧保持 inferred，其中 313 帧带 `prescreen_attempted` 标记（不一致与模型失败帧不再自动重测）。识页严格断言现覆盖 214 帧真实页面，根 discovery 567 tests、5 项 skip。严格**读动作**帧仍为 0（缺 `screen_size`）。

阶段 3/4 决策记录（2026-12-11，维护者确认；阶段 4 暂缓结论已由后续合成预演部分取代）：

- **阶段 3 记为门槛不满足、不实施**：现有语料是每阶段单帧，没有"含中间未变化帧"的连续序列；计划锁定的两个候选动作（筛选面板轮询、`open_conversation` 有界重试）都没有可用转移序列。不为此强行补采，也不放宽门槛。
- **阶段 4 保持暂缓**：计划规定"阶段 2–3 未完成前不做此阶段"，阶段 3 未实施，故本轮不做 workflow 预演试点。若维护者以后同意"阶段 3 按不适用跳过"，阶段 4 可用现有回放帧 + 临时 SQLite + 假模型离线试点，不需要实机。

自动化配套（2026-12-11）：

- `scripts/replay_gate.py`：跑回放子集（或 `--full` 全量），解析 unittest 输出并给出一行摘要（执行/skip/失败/覆盖是否完整）；`--staged` 供提交前使用，只在暂存内容涉及 `actions/boss/` 或 `tests/replay/` 时执行。
- `scripts/install_git_hooks.py`：安装/卸载本地 `pre-commit`（支持 `--hooks-dir`），钩子内容为绝对路径调用门禁；已实测无相关暂存时跳过、相关暂存时跑门禁。
- `tests/replay/prescreen.py` 增加两个离线子命令：`--write-audit-sheet`（中文抽检清单）与 `--promote-audited --sample-size N --errors M`（按 10% 且不少于 10 帧、错误率 ≤2% 的规则升格，不满足则拒绝且不改 catalog）。
- 规模实测（本机 515 帧）：识页 p50 0.74ms、列表解析 p50 2.64ms、详情 0.57ms，全量解析约 1 秒；解析不是真实耗时瓶颈，性能优化应针对读屏与模型调用，回放只做行为回归。

序列回放机制骨架（2026-12-12）：已离线实现独立 `SEQUENCE_VERSION=1` 的有序帧引用与分类写签名转移表，旧 catalog v1 无需迁移；`ReplayDevice` 默认仍拒绝全部八种写操作，仅显式 `allow_virtual_transitions=True` 时按表推进内存帧并记录虚拟调用，未命中明确报错且不推进。新增 3 个序列加载测试方法、6 个虚拟设备测试方法全部使用临时目录中的纯合成 XML/最小 PNG，覆盖默认拒绝、转移后读取、未命中不推进、调用分类记录、零子进程/网络。当前新工作树无本机语料：`python -m unittest tests.replay.test_catalog -v` 为 13 passed / 1 skipped / 0 failed，虚拟设备专项为 6 passed / 0 skipped / 0 failed；`python scripts/replay_gate.py` 为 34 passed / 28 skipped / 0 failed（62 项，既有缺语料 skip，新增检查无 skip），不能视作满足“仅通用 dialog 缺帧 skip”的完整语料验收。未读取或复制真实语料，未操作设备、真实 LLM 或正式业务库；阶段 3 门槛仍未满足（缺连续真机序列），阶段 4 未读图/工作流离线预演未实施。

未读图 target 单会话预演（2026-12-12）：新增 `tests.replay.test_unread_graph_replay`，用临时 SQLite（按 `database/schema.sql` 初始化）、临时 checkpoint、显式 Settings/Profile、合法固定 draft 决策适配器和合成聊天帧直接运行 `run_unread_graph(target_conversation=...)`。3 个测试场景覆盖未授权决定审计且零发送、授权时决定→回复预留→输入/发送 inflight→点击的持久化顺序与一次输入/一次发送、以及发送点击结果 unknown 后不重放；同时检查没有 filter/scan 调用，子进程/网络被拦截。定向测试为 3 passed / 0 skipped / 0 failed；日志出现图动作文件锁句柄 `ResourceWarning`，不影响断言结果。已将模块加入 `scripts/replay_gate.py` 回放子集。未覆盖真实连续序列、真实发送/删除、顶部三动作真实效果和批量筛选扫描；离线通过不构成实机验收。

未读图批量预演扩展（2026-12-12）：复用上述模块、`sequence.py` 与显式虚拟 `ReplayDevice`，扩展既有合成帧构建器的帧数；不传 `target_conversation`，直接运行真实 `run_unread_graph(max_conversations=1)`。新增一个参数化测试方法、四个批量场景（入口未筛选/已有筛选 × 回复授权开/关），原有三个 target 方法及其断言保留，无新增文件或生产代码改动，无新增 skip。

- 合成列表含已读 HR、目标未读 HR、另一条未读 HR；既有 BOSS 解析器读取原始 resource-id/class/XML，真实筛选动作依次打开面板、选择未读、核实 selected 并点击确定，明确断言返回 `filter_active=True`、`filter_mode=unread` 和确认点击证据。扫描跳过已读行，只打开目标一次，另一条未读保留在列表中；采集、决定、发送和筛选计数按原合同断言。
- 授权路径单次输入/发送且发送前决定和两条 graph_action 已持久化；未授权路径零输入/发送并记录未授权决定。到一条上限后先 BACK 返回消息列表，再取消筛选或保留原筛选；明确断言 `partial + conversation_limit_reached`、`final_page=messages`、恢复动作结果及最终帧。所有设备写尝试与成功转移逐项比较，未定义的调用即使被生产逻辑捕获仍会导致断言失败。
- 运行时拦截 `subprocess.Popen`/`subprocess.run`/`socket.socket` 并断言零调用，固定决策与拒绝网络 transport 不调用真实模型。业务库和 checkpoint 路径都断言在用例临时目录；未读取或复制 `data/` 真实语料、画像或 `.env`，未启动 ADB 或写正式库。
- 实际命令：`python -m unittest tests.replay.test_unread_graph_replay -v` 为 **4 个方法通过（3 个 target 场景 + 4 个批量参数场景），0 skipped / 0 failed**；`python scripts/replay_gate.py` 为 **66 executed / 38 passed / 28 skipped / 0 failed**，退出码 0；`git diff --check` 无输出。既有图动作文件锁句柄 `ResourceWarning` 仍出现，不在本任务允许修改的生产代码范围。
- 当前新工作树缺 catalog，28 项为既有缺语料检查的 skip，新增方法及四个参数场景无 skip；因此本次门禁覆盖仍不完整，**未满足“仅既有 1 项 dialog skip”的完整语料验收条件**。不为减少 skip 复制真实语料或修改既有跳过合同。仍未覆盖同批连续处理多个会话、已答去重、真实连续取证序列、实机、顶部三动作与拒绝删除；九宫格签名无法验证同区域内不同控件，合成筛选帧不代表真实应用筛选结果，离线通过不构成真实发送/删除或工作流实机通过。

未读图顶部动作与拒绝删除预演（2026-12-12）：在同一测试模块新增 5 个方法，使用合成 XML 与虚拟序列运行正式未读图及 B4 动作 facade。覆盖简历→微信→电话→回复顺序、每项点击/确认一次与授权关闭零动作、顶部点击 unknown 后换 operation 续跑不重放；拒绝删除覆盖未授权仅审计、唯一行 performed（长按/菜单/确认各一次且本地会话和消息仍在）、行坐标缺失的 not_performed、unknown 后续跑不再次长按/确认，以及重复身份行 `skipped_identity_unresolved` 零删除。虚拟设备逐项记录全部写尝试并断言完整写签名序列；子进程、网络被拦截，数据库和 checkpoint 均位于临时目录。

- 实际命令：`python -m unittest tests.replay.test_unread_graph_replay -v` 为 **9 passed / 0 skipped / 0 failed**；`python scripts/replay_gate.py` 为 **71 executed / 28 skipped / 0 failed**，退出码 0；`git diff --check` 无输出。门禁的 28 项是缺少本机 catalog/真实语料导致的既有 skip，因此仍不满足“仅 1 项 dialog skip”的完整数据验收口径；未读取、复制或增加真实语料。
- 新增预演不构成真实发送、真实删除或实机验收。未覆盖真实语料、真实模型或设备；图动作文件锁句柄 `ResourceWarning` 仍由既有生产代码发出，本任务未改生产目录。

顶部动作稳定跳过分支回放（2026-12-14，提交 `62be4ce`）：在上述合成预演中增加一场景，预置同一会话的 `unread_resume`、`unread_wechat_entry`、`unread_wechat_confirm`、`unread_phone_entry`、`unread_phone_confirm` 五项记录均为 `performed`，且 seed operation 已关闭。用例验证新 operation 不再运行顶部联合审核或点击、不新建 conversation 级 `graph_action`，本轮 resume/wechat/phone 计数为 0，并继续正常回复输入与发送；回放门禁 recorded executed=73 / skipped=1 / failed=0。仅合成帧与临时库；不读取真实 catalog，不构成实机或真实发送验收。

