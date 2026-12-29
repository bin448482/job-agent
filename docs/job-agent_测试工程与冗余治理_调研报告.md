# job-agent 测试工程与冗余治理调研报告

调研日期：2026-12-29 · 代码基线：`6435d72` · 环境：Windows、Python 3.13、标准库 unittest、本机回放语料可用。

本文供维护者决定先优化哪些测试、哪些场景必须保留，以及后续如何审查 AI 新增测试。第 1–6 节记录调研证据，第 7–10 节给出选型、实施建议和复验办法。W7–W12 为提案，现有门禁和验收结论保持不变。

## 1. 决策摘要

**先优化未读回放，再提取 Inbox 共同断言，最后逐组判断业务场景能否合并。** 目前没有足够证据给出可安全删除的测试数量或比例。建议保留 unittest 和现有分层，第一批改进可直接使用仓库已有夹具与 Python 标准库。

| 优先决策 | 支持证据 | 建议行动 | 仍需确认 |
|---|---|---|---|
| 优化未读回放 | 12 个方法占根测试时间的 27.2%；一个方法实际等待 5.603 秒 | 分开验证确定性时钟和临时库模板 | 两项各自收益、线程与超时语义 |
| 精简 Inbox 重复维护 | 3 个长历史用例反复查询同一组状态、出站及审计字段 | 在测试类内提取共同结果检查 | 每个场景特有的消息顺序、裁切和滚动证据 |
| 缩减画像测试中的重复 Git 调用 | 独立剖析记录 39 次路径忽略判断，累计 7.297 秒 | 按测试职责区分真实 Git 集成和内容处理 | 真实路径保护及检查失败行为能否完整保留 |
| 审核新职位恢复测试 | 两个文件都验证跨批次恢复，旧记录断言强度不同 | 逐项比对数据种子、执行轨迹、持久化结果 | 是否有一个用例能承接另一个的全部风险 |
| 控制新增测试成本 | 42 条规则已有 205 条方法名引用关系；327 个方法使用子测试 | 复用决策表，增量报告方法、场景、断言和耗时 | 参数行与具体断言尚未逐条核对 |

**首轮实验的决策含义：** 未读回放原测 38.84 秒，临时替换时钟与数据库初始化后独立运行 20.524 秒，两次均为 12 个方法通过。观察差值约 18.3 秒，足以支持安排对照试验。两次运行条件不同，暂不能承诺稳定提速 47.2%，也不能据此推算全量新耗时。

## 2. 现有体系与调研范围

### 2.1 依据与职责

- [测试体系增强实施计划](job-agent_测试体系增强_实施计划.md)：第 3–4 节给出性能、隐私与分层约束，第 12 节记录 W1–W6 和后续短列表回归。
- [测试验收体系说明](job-agent_测试验收体系_说明.md)：区分工作流合同、固定页回放、直连设备层、离线黄金集、正式模型评估与真实 BOSS 现场观察。
- [项目维护规则](../AGENTS.md)、[测试索引](../tests/AGENTS.md)、[工作流决策表](../tests/test_workflows/AGENTS.md#L44)：规定测试新增、淘汰、关键断言、夹具复用和同步维护要求。
- [根门禁](../scripts/test_gate.py)、[回放门禁](../scripts/replay_gate.py)、[CI](../.github/workflows/ci.yml#L63)：核实实际收集、跳过和重复执行范围。

### 2.2 六层测试分别保护什么

| 层级 | 项目中的验证对象 | 允许共享的部分 | 精简时必须保留的证据 |
|---|---|---|---|
| L1 合同与单元 | CLI 装配、授权、动作、记录层、业务规则 | 同一规则的输入表、配置和通用断言 | 参数默认值、退出码、错误原因、操作次数、写入结果 |
| L2 合成页面 | XML 几何关系、裁切、重复控件、暂态页面 | `tests/support/xml.py`、`fakes.py` | 可见性、唯一定位、不可判定时零误点、手势轨迹 |
| L3 脏状态与跨操作 | 旧库、未决发送、重复会话、恢复与重启 | `tests/support/state.py` 和临时数据种子 | 旧记录原样保留、事务、幂等、冲突零写入 |
| L4 业务决策表 | 岗位方向、披露、附件与联系方式、重复和例外 | 规则编号、参数场景、场景到方法的映射 | 不同原因组合对应的路由、授权和禁止动作 |
| L5 回放 | 本机固定帧、可提交合成帧与多屏序列 | 只读缓存、序列构造器及设备替身 | 帧顺序、证据配对、无进展、重叠缺口与严格帧断言 |
| L6 现场观察 | 真实页面变化、设备差异、发布冒烟 | 将发现的问题转为合成夹具 | 现场证据单独保管；真实 BOSS 行为仅用于观察和发现问题 |

W1 已建立现场问题回归清单；W2 提供页面构造和设备替身；W3 提供脏状态场景；W4 固化四张决策表；W5 扩展合成序列和回放；W6 将 skip 清单纳入一次根运行。后续工作可在这些资产上追加统计与审查。

### 2.3 示例：短列表回归为什么需要跨层保留

消息列表缺筛选控件、滚到顶部出现搜索框、向上滚动无变化，是三个相互关联的条件。解析层要区分“确实没有控件”和“有控件但状态未知”；滚动动作要返回同侧边界证据；工作流要根据方向决定结束、反向或报告覆盖不足；Inbox 和清理还要验证收尾恢复及副作用限制。

如果只保留一个“短列表能够处理”的成功场景，搜索框位于行内、输入态、滚离顶部、仅有反方向边界等错误会失去明确诊断。可以共享短列表构造器，分别保留各层能独立发现的错误。

## 3. 基线、统计口径与验收边界

### 3.1 测试资产与实际执行结果

| 指标 | 结果 | 口径 |
|---|---:|---|
| Python 测试文件 | 80 | 递归匹配 `tests/**/test*.py`，不包含全部辅助文件、文档和数据 |
| 测试文件物理行 | 50,523 | 包含注释、空行、夹具、类和辅助函数 |
| 方法定义 / 根 discovery | 1,303 / 1,303 | AST 与 unittest 收集数量一致；收集错误 0 |
| 通过 / 跳过 / 失败 / 错误 | 1,303 / 0 / 0 / 0 | 本机带语料，非严格清单模式 |
| unittest 报告耗时 | 142.753 秒 | 一轮带临时计时的测试运行；不含完整解释器启动和收集耗时 |
| 逐方法耗时合计 | 142.652 秒 | `startTest` 至 `stopTest`，使用 `perf_counter_ns`；类级准备等可能落在区间外 |
| 触发子测试记录的方法 | 327 | 按测试 ID 去重 |
| `addSubTest` 记录 | 2,103 | 可能含嵌套或重复执行，不能与方法数相加推算业务场景总量 |
| 本机审核/预筛标签帧 | 251 | 帧数、方法数和场景数分开统计 |

历史文档分别记录 1,192、1,241、1,285 个方法；本次为 1,303 个。与最早快照相差 111 个，约 9.31%。期间需求和夹具均有变化，增长率无法说明哪些测试由 AI 生成，也无法推断冗余率。

### 3.2 清单、回放与黄金集

本次 `manifest_mode=subset`、`manifest_result=passed`，未登记跳过、原因不匹配和重复实际跳过均为 0。`missing=47` 表示[清单](../tests/testdata/expected_skips.json)中的 47 项本次均未跳过；本机具备所需语料。无语料环境的严格模式要求跳过 ID 和原因精确一致。此次没有在独立无语料工作树重跑严格模式。

| 回放检查 | 本次输出 |
|---|---:|
| 页面识别 `inspect_page` | 18/18 |
| 职位列表 `read_job_list` | 2/2 |
| 会话列表 `read_conversation_list` | 10/10 |
| 会话读取 `read_conversation` | 3/3 |
| 恢复证据 `capture_recovery_evidence` | 18/18 |
| 删除确认 / 删除菜单 / 筛选面板结构帧 | 1 / 1 / 2 |

同一帧可能支持多种读动作，各项分母不可累加为唯一帧数。覆盖层识别、缺少屏幕尺寸或前台信息的真实语料仍有断言限制，严格 dialog 场景另有合成夹具。

| 离线入口 | 输入规模 | 本次能证明的内容 |
|---|---|---|
| [HR](../evals/promptfoo/validate_offline.py) | 27 例 | 合成投影、运行器、评分分母、诊断门禁和评分配置通过 |
| [市场](../evals/market/validate_offline.py) | 20 个抽取案例、6 个画像案例 | 离线抽取、映射与聚合管线校验通过 |
| [Skill](../evals/skills/validate_offline.py) | onboarding 20、quick-reference 23、job-supervisor 12、resume-interview 18 | 合成投影和本机 provider 冒烟通过 |

正式模型评估 R3 的历史结果未达门槛，按 2026-12-25 的决定记录豁免，仍保留未通过事实。R4 直连手机设备层沿用已有完成记录。本次未重跑 R3、未操作真实手机、未核查云端 Actions。以上数据不能作为真机通过或整体验收完成的声明。

## 4. 性能调查

### 4.1 耗时集中在哪里

| 模块 | 方法数 | 方法合计（秒） | 占根运行约 |
|---|---:|---:|---:|
| [未读图回放](../tests/replay/test_unread_graph_replay.py) | 12 | 38.84 | 27.2% |
| [回放目录](../tests/replay/test_catalog.py) | 17 | 11.19 | 7.8% |
| [画像 CLI](../tests/test_cli/test_profile.py) | 13 | 10.84 | 7.6% |
| [Inbox 回复](../tests/test_workflows/test_inbox_reply_flow.py) | 47 | 8.08 | 5.7% |
| [自动调度](../tests/test_cli/test_auto.py) | 54 | 5.05 | 3.5% |
| [职位回放](../tests/replay/test_jobs_replay.py) | 2 | 4.38 | 3.1% |
| [Doctor CLI](../tests/test_cli/test_doctor.py) | 17 | 3.98 | 2.8% |
| [设备回放](../tests/replay/test_device_replay.py) | 21 | 3.92 | 2.7% |
| [候选回放](../tests/replay/test_candidates_replay.py) | 6 | 3.88 | 2.7% |

九个模块合计约 90.16 秒，占 63.2%。本轮按测试 ID 中的模块短名聚合，后续持久报告宜保留完整模块路径，避免同名文件合并。单轮计时受 CPU、磁盘、并发任务和缓存影响，排名用于决定调查顺序。

| 最慢的单方法 | 秒 | 下一步排查 |
|---|---:|---|
| `test_batch_filters_scans_one_conversation_and_restores_entry_state` | 11.036 | 检查四次场景运行中的等待及建库 |
| `test_local_corpus_builds` | 10.097 | 独立测量全量构建、读取与校验；保留真实构建覆盖 |
| `test_batch_processes_same_name_contacts_at_two_companies_independently` | 5.466 | 保留同名异公司隔离，查等待和临时库 |
| `test_rejected_delete_unknown_is_not_replayed_and_ambiguous_identity_skips` | 4.141 | 保留未知删除不重放及身份歧义分支 |
| `test_top_actions_follow_resume_wechat_phone_order_once` | 3.620 | 区分动作顺序与实际等待时间 |
| `test_strict_message_lists_have_reviewed_expectations` | 3.120 | 检查只读解析复用条件，保留逐帧期待 |

### 4.2 未读图回放：从等待和建库入手

入口：[测试类](../tests/replay/test_unread_graph_replay.py#L254)、[临时库初始化](../tests/replay/test_unread_graph_replay.py#L404)、[最慢方法](../tests/replay/test_unread_graph_replay.py#L1021)。该方法在独立 `cProfile` 运行中调用 `_run` 四次，测试运行器报告 14.016 秒。分析器引入额外开销，不能直接与上一表作速度比较。

| 操作 | 调用 | 本次剖析读数 | 解读 |
|---|---:|---:|---|
| `time.sleep` | 6 | 5.603 秒 | 真实等待占据明显时间，先定位对应动作 |
| SQLite `executescript` | 8 | 1.193 秒 | 检查哪些只需要当前空库结构 |
| SQLite `commit` | 多次 | 内部约 0.798 秒 | 保留提交可见性、事务边界和回滚行为 |
| `dump_ui` | 44 | 累计 0.093 秒 | 本样本中读取设备帧开销较小 |
| `_read_path` | 52 | 累计 0.092 秒 | 与上层调用有包含关系，不能相加 |

**已做实验。** 在独立进程中将回放模块引用的 `open_db` 临时替换为 [initialized_db](../tests/support/database.py)，同时使用 [deterministic_clock](../tests/support/clock.py) 包围模块测试。没有修改测试源码或断言。12 个方法全部通过，0 跳过、0 失败、0 错误，20.524 秒。原始 38.84 秒取自整套运行中的方法合计；此次实验使用单模块运行器计时，另有画像剖析并行执行。环境和计时范围均有差别。

**正式复验设计。** 以下四组全部使用相同的独立进程启动方式、同一提交、同一语料与相同测试顺序。先逐方法检查是否用到线程、锁、真实超时或调度；存在这些依赖时保留真实时钟。避开其他重负载任务，轮换运行顺序，每组至少三轮，记录每次耗时、中位数和范围。

| 组别 | 时钟 | 数据库初始化 | 要回答的问题 |
|---|---|---|---|
| A | 原始 | 原始 | 单模块可重复基线是多少？ |
| B | 符合条件的方法使用确定性时钟 | 原始 | 等待能减少多少？是否仍走原定重试和超时分支？ |
| C | 原始 | 符合条件的临时库使用模板 | 建库能减少多少？事务与初始状态是否一致？ |
| D | 同 B | 同 C | 两项合用是否存在干扰？是否值得合入？ |

比较 A/B、A/C 和 A/D。除通过数外，应逐场景核查发送与删除次数、输入法恢复、筛选恢复、动作次序、未决记录及最终状态。时钟补丁限于适用的单线程场景并确保退出恢复；缺库、旧库、损坏库、迁移、已有库及要求真实初始化的用例保留原路径。若耗时收益不稳定，优先保留简单且行为清晰的方案。

### 4.3 画像 CLI：Git 路径检查的成本与隐私边界

[画像 CLI 测试](../tests/test_cli/test_profile.py#L25)通过进程内 `main()` 运行多步操作。独立剖析 13 个方法全部通过，耗时 14.734 秒。`is_git_ignored` 调用 39 次累计 7.297 秒，其中 `subprocess.run` 39 次累计 7.189 秒；Windows 创建进程本身约 0.519 秒。前两项嵌套，不能把 7.297 和 7.189 相加，也不能把子进程全部耗时归因为进程创建。

1. 先按方法记录 Git 调用次数，区分每步必要的读写保护与重复准备。
2. 仓库外路径、未忽略路径、正确忽略路径、Git 失败、写入拒绝和真实 CLI 端到端链路保留真实检查。
3. 只验证内容变换的场景可先复用合成输入；确需替身时只处理预先指定的临时路径，未知路径拒绝。不得全局伪造“所有文件都已忽略”。
4. 不改生产环境隐私校验，不跨仓库或跨运行缓存授权结论。比较前后每种拒绝原因、文件是否落盘、退出码与调用数。

### 4.4 重复运行的成本

[CI 第 63–65 行](../.github/workflows/ci.yml#L63)先执行根严格清单门禁，又单独执行 `test_hardening`。根运行中的 23 个加固测试方法累计约 0.13 秒，未计单独进程启动成本。独立入口可以暴露导入顺序和初始化依赖，建议保留，优先级低于回放优化。

根 discovery、`test_gate.py` 和 `replay_gate.py --full` 涉及相同根测试集合，但附加检查不同。一次开发任务中，完整验收优先用适用的清单门禁；需要验证回放脚本本身、独立运行或隔离行为时，再运行相应入口。回放子集遇到跳过应单独报告覆盖不完整。

## 5. 重复代码与业务重叠

### 5.1 检测方法与局限

1. **精确结构比较。** 解析 `test*.py` 中以 `test` 开头的同步函数，统一方法名、去掉首个文档字符串，以 AST 结构分组。保留变量名、装饰器、调用、常量与断言。得到 0 组完全相同的方法。
2. **忽略常量值。** 将字面量按类型归一化后再分组，得到 11 组、24 个方法，占方法数约 1.84%。这会抹掉输入和预期结果差异；该比例只表示算法命中率。
3. **重复片段。** 去掉空行、整行注释和首尾空白，在测试文件上比较连续 12 行窗口。多个窗口可能覆盖相同源码，不能将命中次数直接折算成可删除行数。
4. **语义抽查。** 对高频片段、相邻规则和跨模块同类恢复流程查看输入、动作与数据库断言。尚未逐个审计 1,303 个方法的独立业务价值。

静态扫描无法自动理解继承夹具、不同的 `setUp` 环境、Mock 注入、循环参数和历史缺陷背景。对同一生产路径的两个测试也可能分别检查“状态正确”和“发送次数最多一次”。

### 5.2 11 组结构相似候选清单

行号锚定 `6435d72`，文件变化后按场景或方法名复查。表中建议均未执行。每组合并前都要比较可读性、失败定位和独立执行需求。

| 编号 | 文件与起始行 | 结构相似的场景 | 初步处置 |
|---|---|---|---|
| 01 | `test_boss_navigation.py` 1842、1919 | 交换确认框、继续沟通确认框 | 保留两类控件及按钮唯一性，可共用页面验证步骤 |
| 02 | `test_llm_visual_review.py` 605、621 | 微信钟点不能归给电话，电话钟点不能归给微信 | 可参数化，双向错误均须可定位 |
| 03 | 同文件 801、811 | 帧顺序颠倒、伪造帧引用 | 分别保留拒绝原因和异常输入 |
| 04 | 同文件 1017、1054 | 采集、回复任务拒绝多余身份判定 | 核实两条任务入口后考虑共享检查 |
| 05 | `test_replay_gate.py` 24、31、38 | 成功含跳过、成功无跳过、失败含跳过 | 可用输入摘要与计数表驱动 |
| 06 | `tests/replay/test_catalog.py` 92、99 | 路径越界、文件缺失 | 保留路径安全与文件存在性两个独立负例 |
| 07 | `tests/test_cli/test_auto.py` 180、193 | 未读数量非法、缺设备序列号 | 参数合同不同，方法很短，优先保留 |
| 08 | 同文件 820、829、838 | 日限跳过、设备忙、设备断开 | 可参数化，逐行保留结果状态与副作用判定 |
| 09 | `tests/test_cli/test_main.py` 44、49 | doctor 数据库、工作流命令解析 | 同一解析步骤可表驱动 |
| 10 | 同文件 284、292 | query、workflow 处理器调用 | 保留各自路由目标和参数透传 |
| 11 | `test_runtime.py` 26、38 | 已有副作用阻断恢复、尝试预算仅可消费一次 | 风险不同，保留两项独立验证 |

即使全部按每组一个方法重排，方法数最多减少 13 个，原 24 个场景仍需执行。若参数表更难阅读或单独重跑变困难，保留原方法即可。

### 5.3 代码量较大的模块

| 文件 | 物理行 | 方法 | 优先检查 |
|---|---:|---:|---|
| `test_inbox_reply_flow.py` | 3,711 | 47 | 历史构造、SQL 和核对后状态 |
| `test_top_actions.py` | 2,642 | 60 | 授权组合、动作顺序、禁止动作 |
| `test_boss_navigation.py` | 2,420 | 73 | 页面变体、重复控件、唯一点击 |
| `test_new_jobs.py` | 2,001 | 26 | 旧 operation、重复职位、继续批次 |
| `test_inbox_verify_and_records.py` | 1,947 | 38 | 页面工厂、核对证据、幂等与记录 |
| `test_semantic_decision.py` | 1,640 | 40 | 决策矩阵的交叉条件与期望 |

六个文件合计 14,361 行，占约 28.4%。文件长度用于安排阅读顺序，不能推算实际节省量。

### 5.4 Inbox 长历史核对：优先共享结果检查

三个方法分别覆盖[普通长历史](../tests/test_workflows/test_inbox_reply_flow.py#L2611)、[边界裁切](../tests/test_workflows/test_inbox_reply_flow.py#L2726)、[空残片及未知卡片](../tests/test_workflows/test_inbox_reply_flow.py#L2859)。重复窗口集中于约 2670、2804 和 2943 行。已有 `_history_view`、`_history_actions`、`_assert_history_scroll`、`_run_confirmed_sent`，可以沿用类内组织方式。

**可提取：** 读取指定决定行，校验 `performed`、`sent`、`confirmed_sent`、目标入站可见、预期出站键、唯一新增出站、正文一致和 `new_outbound_verified` 分类。仅提取各方法完全一致的部分，直接传入独立预期值。

**继续就地验证：** 各屏输入、完整历史拼接预期、重叠与裁切、滚动次数和参数、出站总数差异、重复核对幂等、零输入零发送。辅助方法不得从实际数据库结果反推预期值。抽取后故意让合成预期键不匹配，确认每个相关场景仍能指出错误，再恢复正确输入。

### 5.5 新职位与 W3：先建立断言承接表

- A：[test_unknown_conversation_start_recovery_converges_and_continues_batch](../tests/test_workflows/test_new_jobs.py#L1024)
- B：[test_recoverable_unknown_converges_and_continues_batch](../tests/test_workflows/test_stateful_scenarios.py#L674)

| 观察维度 | 两者共有或存在差异 | 处置建议 |
|---|---|---|
| 恢复原因与结果 | 都检查 `job_match_suggestion`、`recovered_from_unknown` | 共同字段可共享校验 |
| 恢复证据与状态迁移 | 都检查恢复操作 ID、证据和 `unknown → not_performed` | 保留完整字段和方向，禁止将未知结果伪造为已发送 |
| 历史操作 | B 比较旧 operation 原始记录；A 有单独字段检查 | 先确认两套种子及所有历史字段是否可对齐 |
| 批次推进 | 都涉及跳过不匹配职位并继续 | 逐项比对动作调用顺序、后续职位、计数和发送证据 |
| 数据保全 | 需要核实旧决定、出站行、重复恢复后的行为 | 保留各自独有断言及冲突负例 |

当前建议保留 A、B。由 A 维护批次顺序、跳过和继续行为，由 B 维护旧状态、原子性与历史保全。若后续发现两者在某一场景完全等价，应先把独立断言迁到承接用例并验证，再删除重复场景。

### 5.6 小型共享夹具候选

| 辅助代码 | 位置 | 建议 |
|---|---|---|
| `_top_level_names`，15 行 | `test_cleanup_helpers_split.py:118`、`test_records_package_compat.py:107` | 同为拆包合同，检查导入环境和定义唯一性语义后复用 |
| `_page`，13 行 | `test_inbox_reconcile.py:165`、`test_inbox_verify_and_records.py:682` | 先核实不同测试层的页面默认值、状态隔离和未来变化方向 |
| `_settings`，9 行 | `test_llm_recovery.py:25`、`test_llm_visual_review.py:55` | 配置简单，只有发生共同维护需求时才提取 |
| 局部 `transport` | `test_conversation_identity.py`、`test_semantic_decision.py`、`test_stateful_scenarios.py` | 检查闭包捕获和每次调用的副作用记录，避免共享可变状态 |

优先复用现有函数；单类重复留在类内，跨领域确有长期共同语义时再使用 `tests/support/`。重复很短且各自承担不同业务说明的代码可以原样保留。

## 6. 如何证明一个测试可以淘汰

### 6.1 利用决策表定位风险

静态解析[工作流规则表](../tests/test_workflows/AGENTS.md#L44)最后一列，在每行内对 `test_` 方法名去重，再与 `tests/` 中方法定义名称集合交叉检查：42 行、205 条行与名称关系、156 个不同方法名。平均每行约 4.88 个名称，5 行仅匹配一个名称，0 行完全未匹配，未找到同名定义的引用为 0。

同名方法可能来自不同文件或类，表内还可能只引用某个参数行。下一步用“表名 + 规则行 + 文件 + 类 + 方法 + 场景标签”核实映射，优先保护只有一个名称的 5 行。每项标记其验证职责：规则判断、动作授权、状态持久化、回放适配或 CLI 装配。多条引用本身无法证明重复。

### 6.2 每组候选的判断步骤

1. 描述要防止的具体错误，查当前需求、规则表与历史修复。需求确已移除时记录依据，并检查是否仍有兼容或数据保全义务。
2. 对齐前置条件：旧库、新库、授权、身份、页面证据、历史动作和模型替身。记录是否跨操作、跨线程或跨层。
3. 列出输入、可观察结果、禁止行为、动作次数、顺序、事务和审计；对每项填写承接方法和参数行。
4. 对相同流程的不同输入，先尝试扩展 `subTest`，给每行可定位的标签。对相同检查但独立流程，优先共享断言。
5. 对拟移除的场景，在隔离环境使用历史缺陷样本或受控错误验证承接测试仍会失败。恢复正常实现后重跑相关模块和完整门禁。
6. 存在未承接的关键断言、无法解释的历史边界、或证据不足时保留原场景。全绿、覆盖率、重合度和方法数量均不能单独决定淘汰。

**必须逐项核对的高风险行为：** 身份不匹配与未授权时零动作、未知草稿保护、发送和删除最多一次、先审计再执行、`unknown` 不重放、冲突零写入、旧记录保全、事务回滚、重启幂等、设备断开停机、输出脱敏。测试不得靠修改生产行为、弱化断言或增加 skip 获得通过。

### 6.3 可复用的审查记录

```text
候选组 / 规则编号 / 历史缺陷依据：
原测试完整 ID 与参数标签：
输入、前置状态、测试层级的差异：
独立风险 → 关键断言 → 承接测试 ID 与场景：
处置：保留 / 共享夹具 / 参数化 / 合并 / 淘汰 / 待核实
证据：定向回归、错误注入或历史样本、根门禁、清单差异：
成本变化：方法、参数场景、代码行、耗时分别记录：
未验证边界与回退办法：
```

## 7. 工具选型

本次实际使用标准库 AST、unittest、`cProfile` 及仓库自带夹具。下列第三方工具仅调研公开说明或部分源码，尚未安装到本项目，未验证本仓库兼容性。

| 工具 | 用途与候选阶段 | 适配限制与决策 |
|---|---|---|
| [unittest](https://docs.python.org/3/library/unittest.html#unittest.TestCase.subTest)、[cProfile](https://docs.python.org/3/library/profile.html) | P0：收集耗时、子测试、失败位置和调用成本 | 复用现有运行器；分析器仅用于定位，常规计时不启用剖析 |
| [jscpd](https://github.com/kucherenko/jscpd) | P1：跨文件复制片段、XML/SQL 与夹具重复 | 先限定 `tests/` 下源码，排除语料；窗口命中需人工合并 |
| [Coverage.py](https://coverage.readthedocs.io/en/latest/contexts.html) | P1：逐测试上下文和分支覆盖 | 先小范围校验 unittest 上下文、线程和子进程归属；方法上下文不能天然区分每个 `subTest` |
| [TestIQ](https://github.com/pydevtools/TestIQ) | P2：参考 AI 生成测试的覆盖相似度分析 | 主要采集路线为 pytest 插件，先验证覆盖数据是否可复用，不为此迁移框架 |
| [Mutmut](https://github.com/boxed/mutmut)、[Cosmic Ray](https://github.com/sixty-north/cosmic-ray) | P2：验证关键逻辑改错后是否仍有测试发现 | 在隔离副本试验；关注 Windows 启动开销、测试命令适配、等价变异和超时 |
| [PyMinimize](https://github.com/clasick/PyMinimize) | P3：了解按覆盖和时间选取子集的方法 | 官方示例依赖 pytest，公开验证范围有限；暂不作为门禁依据 |

覆盖分析可先试 `auto_scheduler.py`、`unread_classification.py` 和 `workflows/boss/role_fit.py`。记录每个测试触达的生产分支，再检查独有断言。变异试验优先选择阈值边界、授权条件和身份匹配。清理前后固定生产版本、变异集合和运行配置，逐个比较原来能发现、后来漏掉的错误；单列等价、超时及工具错误。方法参考：[Google Testing Blog：Code Coverage Best Practices](https://testing.googleblog.com/2020/08/code-coverage-best-practices.html)。

## 8. W7–W12 实施建议

以下建议沿用 W1–W6 的命名。当前没有新增脚本、命令参数、Skill 或 CI 限制。

| 工作项 | 优先级 | 最小交付 | 验证与退出条件 |
|---|---|---|---|
| W7 测试资产与计时 | P0 | 在 `test_gate.py` 的现有结果对象上可选收集完整 ID、方法耗时、子测试次数、模块排名 | 一次运行完成；打开与关闭统计时收集范围、输出合同、退出码、skip 判定一致 |
| W8 夹具和回放性能 | P0 | 完成第 4 节四组对照；画像 Git 与 catalog 构建分开分析 | 报告中位数和波动；保持超时、真实初始化、状态隔离及路径保护 |
| W9 重复代码 | P1 | 先精简 Inbox 共同结果检查；再复核小型 helper | 独立输入、错误定位和动作次数均保留；比较净减少代码和调用复杂度 |
| W10 语义与历史淘汰 | P1 | 以新职位恢复 A/B 为首组，逐项填写承接表 | 可追踪到原始规则和承接断言；无法证明时标记保留 |
| W11 独立覆盖与变异 | P2 | 在纯逻辑模块试验逐测试分支与固定变异集合 | 记录可比范围、工具开销及新增漏检；不将试验结果推广到未测模块 |
| W12 AI 增量维护 | P1 | 在变更说明中记录现有测试缺口、复用决定、方法与场景增减、实际验收 | 先报告，保持现有 CI；反复出现的检查再考虑自动化 |

**执行次序：** W7 先固定可比口径，W8 单独提交性能改动。W9 的结构整理与 W10 的场景淘汰分开提交，便于排查断言变化。高风险淘汰候选先完成 W11 的必要验证。W12 可从第一批变更开始记录。

**后续候选队列：** `test_inbox_reply_flow` 与 `test_inbox_verify_and_records` 对比发送与只读核对；`test_semantic_decision` 与 `test_top_actions` 对比语义分类与动作门控；`test_visual_review` 与 `test_llm_visual_review` 对比工作流和模型协议；`test_unread_recovery` 与 `test_unread_graph_replay` 对比恢复状态和实际帧序列。这四组尚未完成逐项审计。

**建议观察目标：** 同机同语料根运行中位数争取 ≤120 秒，未读回放独立模块争取 ≤25 秒。先测独立基线再判断是否达标。原增强计划中无语料环境新增场景耗时增幅 ≤30 秒的预算单独计算。三项口径不可混用，不设置删除比例或强制压缩行数。

**回退：** 时钟影响并发或等待语义时，恢复相应用例真实时钟；模板改变初始状态时，恢复原建库路径；共享断言削弱失败定位时，退回场景内检查；发现未承接风险时，优先恢复被移除场景。不得通过更新跳过清单掩盖回退原因。

## 9. 复验入口与日常使用

在仓库根目录运行。以下为现有命令；正式计时须使用同一环境、同一入口和同一语料条件。前述临时计时与替换实验没有写入仓库，常规命令不会自动输出详细耗时排名或替换时钟。

### 9.1 开发中按改动选择定向命令

```powershell
python -m unittest tests.replay.test_unread_graph_replay -q
python -m unittest tests.test_cli.test_profile -q
python -m unittest tests.test_workflows.test_inbox_reply_flow -q
python -m unittest tests.test_workflows.test_new_jobs tests.test_workflows.test_stateful_scenarios -q
python scripts/replay_gate.py
```

定位最慢方法时可用标准库剖析器。仅在本机查看调用表，不上传包含本机路径或运行信息的原始输出。

```powershell
python -m cProfile -s tottime -m unittest tests.replay.test_unread_graph_replay.UnreadGraphReplayTests.test_batch_filters_scans_one_conversation_and_restores_entry_state
python -m cProfile -s cumulative -m unittest tests.test_cli.test_profile
```

### 9.2 按环境选择完整门禁

本机带语料，允许实际跳过项为清单子集：

```powershell
python scripts/test_gate.py --manifest tests/testdata/expected_skips.json -q
```

独立干净、无本机语料的工作树或 CI，执行严格清单验证：

```powershell
python scripts/test_gate.py --manifest tests/testdata/expected_skips.json --strict-manifest -v
```

不要移动或删除本机语料来制造无语料环境。分别报告执行、通过、跳过、失败、错误、清单差异和耗时。跳过项仍属于未覆盖范围。

### 9.3 离线黄金集

```powershell
python evals/promptfoo/validate_offline.py
python evals/market/validate_offline.py
python evals/skills/validate_offline.py
```

### 9.4 AI 增量开发的交付清单

- 修改前：定位业务规则和最相近用例。说明本次要防止的错误、已有测试为何不能发现，以及能否增加一行参数解决。
- 修改中：优先复用现有页面、时钟、临时库和状态夹具；同一规则的变体提供可区分的场景名。历史行为变化要同步清理失效期待。
- 修改后：分别记录方法和参数场景的新增、修改、删除及原因，列出承接断言、运行命令、结果、耗时变化与未测边界。测试增删移动同步根、测试及对应子目录索引。
- 证据管理：公开报告只列合成场景、代码位置和脱敏统计。原始 XML、截图、聊天、画像、数据库、模型输出和详细日志只留在本机忽略目录。临时检查脚本遵守仓库的本地维护约定。

## 10. 调研结论的适用范围

本次已完成根测试计时、离线校验、结构扫描、决策表方法名匹配、重点代码抽查、两个性能剖析与一次临时回放实验。尚未完成无语料严格复验、四组多轮性能对照、逐方法分支覆盖、变异测试、全部历史缺陷追溯及第三方工具适配。代码风格相似无法证明生成来源；本报告不将某个测试归因为 AI 编写。

第一批建议交付两份证据：未读回放的四组对照数据，以及 Inbox 三个历史场景的断言对照表。前者判断性能改动能否稳定获益，后者判断维护工作能否减少且不丢失错误定位。这两项都可以在保留现有场景的前提下完成。

## 11. W10 业务语义承接审查记录

本节按第 5.5、6 节（含 6.3 模板）与第 8 节 W10 要求，对首组 A/B 完成逐项承接审查。审查只读取测试与夹具、运行目标用例并追加本节，未修改生产代码、测试代码、skip 清单或其他文档。

### 11.1 候选与审查范围

- **A**：`tests.test_workflows.test_new_jobs.NewJobBudgetReserveTests.test_unknown_conversation_start_recovery_converges_and_continues_batch`（`tests/test_workflows/test_new_jobs.py:1024-1083`）
- **B**：`tests.test_workflows.test_stateful_scenarios.LegacyUnknownConversationStartScenarioTests.test_recoverable_unknown_converges_and_continues_batch`（`tests/test_workflows/test_stateful_scenarios.py:674-738`）

已实际打开：A/B 方法体及断言；A 类内夹具 `_summary`、`_detail`、`_ctx`、`_actions`、`_run`、`_seed_unknown_conversation_start`、`_raw_decision`、`_dismissed`；B 类内与共享夹具 `_summary`、`_detail`、`_dismissed_recovery`、`_PausedActions`、`_new_ctx`、`_run_batch`、`tests/support/state.py::dirty_db`/`seed_unknown_conversation_start`、`tests/support/clock.py::ClockTestCase`。审查同时登记了各自兄弟用例的覆盖方向（见 11.2 第 5 行），未对兄弟用例做承接比对。

### 11.2 逐项承接对照表

| 观察维度 | 输入、前置状态与测试层级差异 | 独立风险 | 关键断言与证据 | A 覆盖 | B 覆盖 | 处置 | 未验证边界 |
|---|---|---|---|---|---|---|---|
| 恢复原因与结果 | 同一遗留 unknown `conversation_start`（job_id=42、旧 operation `op-old-paused`、同一 `decision_value`）；`batch_size=1`；两个职位 job-42/job-2；恢复结果均为 `dismissed`/`job_match_suggestion`。差异：A 为内存 SQLite + 脚本化剩余预算上下文（`remaining=reserve+60`、`max_seconds=600`、`NewJobBudgetReserveTests`）；B 为临时文件 SQLite `dirty_db()` + `ClockTestCase` 固定起点确定性时钟（`max_seconds=reserve+60`），使用共享 seed；B 第二职位公司/招聘者与首职位不同，A 第二职位沿用默认公司与招聘者。 | 成功恢复后的批次结果、跳过与继续计数、不得把 unknown 伪造为已发送。 | A：`status==completed`、`reason==batch_size_reached`、`recovered_conversation_start==1`、`skipped_mismatch==1`、`greetings_sent==1`（L1042-1046）。B：同上并断言 `errors==()`（L701-706）。 | 覆盖 | 覆盖（多 `errors==()`） | 保留 | 未做错误注入/变异验证 |
| 恢复证据与状态迁移 | 恢复结果 `close_clicks=1`、`identity_matched=True`、`dialog_present=True`、`returned_to_detail=True`；恢复后决定行应由 unknown 收敛为 not_performed。 | 证据字段完整写入；状态迁移方向正确；保留 `version`、`original`、`device_operation_id`；`recovery_operation_id` 绑定本次 operation。 | 两者均断言 `operation_id`、`action_result=not_performed`、`action_taken=0`、payload 的 `version`/`original`/`device_operation_id`/`reason`/`resolution`/`recovered_from_unknown`/`recovery_operation_id`/`recovery_evidence` 全字段及 `transitions[-1]` 由 `unknown` 到 `not_performed`（A L1053-1070，B L714-732）；B 另有 `row != before`（L715）；A 另有 `recovered_refs[0].company`（L1049）。 | 覆盖（含 ref.company） | 覆盖（含 `row != before`） | 保留 | 目标用例不含证据不完整负例 |
| 历史操作/旧 operation 字段 | 旧 operation `op-old-paused` 已以 `paused`/`timeout` 落库并带 `ended_at`；恢复创建新 operation（A 为 `op-budget-reserve`，B 为 `op-recoverable-run`）。 | 旧 operation 行不被改写；旧终态、时间与计数保持原样，不被新 operation 串写。 | A：查询 `final_status`、`final_reason`、`ended_at`、`action_count`、`decisions_count`，断言 `("paused","timeout",0,0)` 且 `ended_at is not None`（L1071-1079）。B：恢复前保存 `_raw_operation(conn,"op-old-paused")`，恢复后整行 dict 完全相等（L688、L733）。 | 覆盖（显式值） | 覆盖（整行前后相等） | 保留 | 未演绎旧行未来新增列的行为 |
| 批次推进/跳过/继续/计数/发送证据 | 恢复成功后应跳过 job-42、继续处理下一职位 job-2 并发送首页版合成招呼；A 第二职位与首职位同公司/招聘者，B 第二职位为公司/招聘者不同的独立身份。 | 动作顺序与次数；打开的下一职位目标正确；发送文本正确；下一职位终态正确；不重复操作。 | A：`calls[0]=="recover_job_match_suggestion"`、`recovered_refs[0].title/company`、`open_job/start_conversation/send_text` 各 1 次（L1047-1052）。B：`calls[0]` 相同、`recovered_refs[0].title`、`opened_stable_ids==["job-2"]`、`started_stable_ids==["job-2"]`、两动作各 1 次、`sent_texts==["您好，这是合成招呼。"]`、`job_decision_state(42)=="skipped_mismatch"`、第二职位 `completed`（L707-713、L734-737）。 | 覆盖（含 ref.company） | 覆盖（含精确目标 ID、文本、次职位 completed、次职位区分身份） | 保留 | 未覆盖 batch_size>1、日限与冷却变体 |
| 数据保全（旧决定、出站行、重复恢复、冲突负例） | 目标 A/B 仅覆盖“成功恢复后旧决定保留 + 零出站消息”；重复恢复与冲突负例在各自兄弟用例中。 | 旧决定审计不丢；不产生出站消息行；重复收敛幂等；冲突零写库且不调用恢复/不重放。 | 目标用例：A/B 均保留 `operation_id`、`not_performed`、`action_taken=0` 与完整 payload，并断言 `hr_messages` 计数为 0（A L1081-1083，B L735-738）。重复恢复：A 兄弟 `test_recovery_is_idempotent_and_skips_job_on_later_batches`（L1085-1134）；冲突负例：A 兄弟 `test_recovery_rejects_conflicts_invalid_evidence_and_bad_identity_zero_write`（L1485），B 兄弟 `test_unknown_record_conflict_skips_device_recovery_and_keeps_unknown`（L808-857）与身份/现场失败用例（L740）。 | 目标仅覆盖旧决定保留与零出站；重复/冲突由 A 兄弟覆盖 | 目标仅覆盖旧决定保留与零出站；冲突由 B 兄弟覆盖 | 保留 | 两文件承担重复/冲突的兄弟用例集合不对称，本轮不互相抵消 |

### 11.3 结论与最终决定

- **最终决定：保留 A、B；不合并、不淘汰。**
- 两者共享同一成功恢复主链路，但各有对方未覆盖的独立断言，且测试层级与夹具不同（内存库+脚本化预算 vs 文件脏状态库+确定性时钟+共享 seed），不能证明一方完整承接另一方的全部独立风险：
  - A 独有：`recovered_refs[0].company` 身份断言；旧 operation 具体值（`paused`/`timeout`、`action_count=0`、`decisions_count=0`）与 `ended_at is not None` 的显式断言；脚本化剩余预算上下文下的批次行为。
  - B 独有：`errors==()`；`opened_stable_ids==["job-2"]` 与 `started_stable_ids==["job-2"]` 的精确目标断言；`sent_texts` 精确文本断言；`row != before`；旧 operation 整行前后相等；下一职位 `completed` 状态；第二职位使用不同公司/招聘者的身份输入。
  - 数据保全中的重复恢复与冲突负例由各自兄弟用例承担，且 A 有重复收敛用例、B 有冲突跳过恢复用例，集合并不完全对称，不能据目标用例互相证明承接完整。
- **未执行淘汰/合并的理由**：不满足第 6.2 节第 5 步的受控错误验证前提；本任务禁止修改测试代码，无法先把独有断言迁入承接用例并验证“故意破坏时承接测试仍失败”。在无法证明完整承接的情况下，按第 5.5、6.2 与 W10 要求明确标记“保留”。

### 11.4 可抽取的共同字段与断言缺口（仅记录，不改测试）

- A/B 成功恢复路径存在大量同构断言（恢复计数、决定行字段、payload、transitions、旧 operation 保留、`job_decision_state`、`hr_messages==0`）。后续若开展 W9/W10 整理，可评估在**保持独立输入与预期值**的前提下抽取共享断言 helper；不得从实际数据库结果反推预期值，也不得因此弱化失败定位。
- A 的私有 `_seed_unknown_conversation_start`（`test_new_jobs.py:438`）与共享 `tests/support/state.py::seed_unknown_conversation_start` 语义接近但时间戳默认值不同（A 为 `2026-12-26T10:00:00+08:00`，共享默认 `DEFAULT_TIME` 为 `2026-12-27T10:00:00+08:00`），后续可评估合并为共享夹具，但须先对齐默认值并回归。
- 断言缺口记录：A 未断言 `errors==()`、未断言次职位 `completed`、未断言精确打开/开聊目标与发送文本；B 未断言 `recovered_refs[0].company`、未显式断言旧 operation 具体终态字符串。以上记录为后续补强候选，本轮不修改。
- A 的第二职位与首职位公司/招聘者相同（B 使用不同公司/招聘者），在后续扩展身份/重复会话场景时可关注该输入差异，本轮仅记录。

### 11.5 复验命令与结果

在仓库根目录运行目标用例（未跑全量）：

```powershell
python -m unittest tests.test_workflows.test_new_jobs.NewJobBudgetReserveTests.test_unknown_conversation_start_recovery_converges_and_continues_batch tests.test_workflows.test_stateful_scenarios.LegacyUnknownConversationStartScenarioTests.test_recoverable_unknown_converges_and_continues_batch -v
```

结果：`Ran 2 tests in 0.192s` / `OK`。本任务未改测试或生产代码，因此无行为变化。

### 11.6 回退说明

本节仅为报告追加记录；如需回退，删除本小节或 `git revert` 对应提交即可，不涉及测试、生产代码或 W7–W12 建议的变更。未执行淘汰/合并，无需恢复被移除场景，也未改动 skip 清单。

## 12. W11 独立覆盖与变异试验记录

本节按第 7、8 节 W11 要求，在基线 `38d84e2bf5f1dab69ee7ada3341dc7c03c805ce5` 上对两个纯逻辑模块做小范围独立覆盖与固定变异试验。试验未修改生产代码、测试代码、skip 清单或门禁，未安装第三方包，未读取真实数据、凭据、设备或模型；只追加本节记录。

### 12.1 试验范围、选择理由与未覆盖范围

- **选择模块**：`workflows/auto_scheduler.py`（176 行，7 个函数）与 `workflows/unread_classification.py`（214 行，2 个函数）。两者为纯逻辑模块，不访问设备、网络、模型或聊天正文；前者为调度优先级与阈值判断，后者为 A/B/C/unknown/device 分类规则，适合作为阈值边界、授权/优先级条件与身份原因码的试验对象。
- **相关测试集合**：`tests/test_cli/test_auto.py`（54 个测试方法）与 `tests/test_hardening/test_prompt_injection_synthetic.py::PromptInjectionSyntheticTests::test_unknown_outcome_and_authorization_follow_state_not_model_text`（1 个），合计 55 个测试方法。测试通过 `plan_next`、`halt_reason_for`、`state_from_records`、`classify_unread_reason`、`needs_review` 及 `cli.commands.auto._classify_result` 触达目标模块。
- **未覆盖范围（明确不推广）**：未测试报告第 7 节提到的 `workflows/boss/role_fit.py`、`workflows/auto_supervisor.py` 及其他任何模块；未运行全量测试门禁、回放门禁或黄金集。本节结论仅限上述两个模块与这 55 个测试方法，不代表其他模块或其他测试的覆盖或变异表现。

### 12.2 方法、工具与命令摘要

- **运行环境**：Python 3.13.5（Windows / PowerShell）；`python -c "import coverage"` 返回 `ModuleNotFoundError`，确认未安装 Coverage.py，也未安装 Mutmut/Cosmic Ray 等工具，全程只用标准库（`unittest`、`sys.settrace`、`ast`、`tarfile`、`subprocess`）。
- **基准命令**（仓库根目录）：
  ```powershell
  python -m unittest tests.test_cli.test_auto tests.test_hardening.test_prompt_injection_synthetic.PromptInjectionSyntheticTests.test_unknown_outcome_and_authorization_follow_state_not_model_text -q
  ```
  基线结果：`Ran 55 tests in 6.271s` / `OK`，进程墙钟约 8.35 秒。
- **逐测试/逐分支覆盖方法**：仓库外临时脚本（标准库 `sys.settrace` + 逐方法 `unittest.TestResult`）逐个运行 55 个测试方法：记录目标文件被执行的唯一行号（含 setUp/tearDown，不含子进程），并在 `plan_next`、`halt_reason_for`、`classify_unread_reason` 的返回点记录返回的 `action`/`reason`/分类值，用于区分分支结果；函数体语句分母由 `ast` 提取（排除模块级 import/常量/函数定义与 docstring）。未使用 `trace` 模块的 `--count` 文案或第三方分支覆盖。
- **固定变异方法**：用 `git archive HEAD` 在不含 `.git`、未跟踪文件与 `.env` 的仓库外临时副本中解包（副本基线同命令：`Ran 55 tests in 6.392s` / `OK`）。对每个固定变异在副本内做一次唯一匹配字符串替换，运行同一 55 个测试命令（单次超时 120 秒），记录返回码、耗时与失败测试名，随后从原始字节恢复该文件；全程不触碰仓库生产/测试文件。15 个变异全部成功注入，无超时、无工具错误、无 `apply_error`。
- **测试资产变更**：新增 0、修改 0、删除 0；未改 skip 清单或门禁。`git diff --check` 通过。

### 12.3 逐测试与逐分支覆盖结果

模块级（55 个测试的并集；行覆盖为唯一执行行 / 函数体语句，非严格分支工具口径）：

| 模块 | 函数体语句数 | 已执行 | 未覆盖位置与含义 |
|---|---:|---:|---|
| `workflows/auto_scheduler.py` | 55 | 45（81.8%） | L29/L50/L57/L59：`SchedulerState` 非法计数/布尔/停机原因的 `ValueError` 分支；L133–L137：`_last_cleanup_at` 查到清理记录行的解析/异常/无时区分支（仅“无记录返回 None”被执行）；L155：`state_from_records` 无时区 `now` 补时区；L176：`state_dict` 返回 |
| `workflows/unread_classification.py` | 17 | 15（88.2%） | L194：`device` 返回（L193 的 `device_disconnected`/原因码条件仅执行假分支）；L205：`status="failed"` 的默认 unknown 返回（L203 仅执行假分支）；`needs_review` 仅观测到真值调用，未断言假值 |

关键分支结果（由返回点观测）：`plan_next` 的 10 个 `action/reason` 出口（`halted`、`device_unavailable`、`read_only_cleanup`、`read_only_idle`、`review_pending`、`unread_pending`、`new_jobs_eligible`、`cleanup_due`、`new_jobs_cooldown`、`no_eligible_work`）在本集合中均被触达；`halt_reason_for` 的停机/不停机两支均被触达；`classify_unread_reason` 的 `completed`、`status_unknown`、`retryable_or_blocked`、`review`、`user_confirm_set`、`default_user_confirm` 出口被触达，`device` 与 `failed_default_unknown` 未触达。

55 个测试中 30 个在进程内触达目标模块（25 个未触达，其中包括通过子进程运行 CLI 的测试——`sys.settrace` 不跨子进程；子进程内的覆盖未计入本表）。逐测试触达表（`AS/UC` 列为跟踪到的唯一执行行数；`classify` 结果同时给出返回分类）：

| 相关测试方法（短名） | 触达的生产分支 / 关键判断（返回值） | AS/UC 行数 |
|---|---|---:|
| `test_clean_paused_results_are_partial_not_unknown` | `classify:review=B` | 0/7 |
| `test_cli_executor_unread_has_no_hard_timeout` | `classify:completed=completed` | 0/3 |
| `test_night_only_disables_new_jobs` | 仅辅助代码行（构造/读取调度状态，未调用 `plan_next`） | 10/0 |
| `test_unread_budget_pause_is_resumable_partial` | `classify:retryable_or_blocked=A` | 0/6 |
| `test_unread_classification_boundaries` | `classify:retryable_or_blocked=A`、`review=B`、`user_confirm_set=C`、`default_user_confirm=C` | 0/12 |
| `test_unread_coverage_unproven_partial_is_non_effect_partial` | `classify:retryable_or_blocked=A` | 0/6 |
| `test_unread_device_execution_errors_are_retryable` | `classify:retryable_or_blocked=A` | 0/6 |
| `test_unread_persistent_unsupported_page_keeps_category_c_review` | `classify:user_confirm_set=C`、`plan_next:unread_pending`、`halt_reason_for:none` | 21/8 |
| `test_cleanup_fills_after_quota_exhausted` | `plan_next:cleanup_due`（仅无清理记录路径） | 40/0 |
| `test_cooldown_waits_window` | `plan_next:new_jobs_cooldown` | 23/0 |
| `test_halted_state_blocks_all_actions` | `plan_next:halted` | 12/0 |
| `test_unknown_result_halts_without_retry` | `halt_reason_for:halt`、`halt_reason_for:none` | 3/0 |
| `test_cooldown_waits_and_then_idle_limit` | `plan_next:new_jobs_cooldown` | 23/0 |
| `test_device_disconnected_result_stops` | `plan_next:unread_pending`、`halt_reason_for:none` | 21/0 |
| `test_device_disconnected_sets_needs_user` | `plan_next:unread_pending`、`halt_reason_for:none` | 21/0 |
| `test_device_unavailable_stops_without_execution` | `plan_next:device_unavailable` | 13/0 |
| `test_new_jobs_partial_not_retried_same_run` | `plan_next:new_jobs_eligible`、`halt_reason_for:none`、`plan_next:no_eligible_work` | 25/0 |
| `test_plan_next_read_only_only_selects_cleanup` | `plan_next:read_only_cleanup`、`read_only_idle` | 19/0 |
| `test_plan_next_review_pending_holds_all_priorities` | `plan_next:review_pending`、`read_only_cleanup` | 20/0 |
| `test_plan_next_skip_quarantined_actions` | `plan_next:new_jobs_eligible`、`no_eligible_work` | 23/0 |
| `test_review_pending_state_stops_before_lower_priority` | `plan_next:review_pending` | 18/0 |
| `test_unknown_quarantines_and_continues_read_only` | `plan_next:unread_pending`、`halt_reason_for:halt`、`cleanup_due_read_only`、`halt_reason_for:none` | 24/0 |
| `test_unread_budget_exhausted_continues_in_same_run` | `plan_next:unread_pending`、`halt_reason_for:none`、`classify:retryable_or_blocked=A`、`completed=completed` | 21/7 |
| `test_unread_list_coverage_unproven_keeps_priority_until_completed` | `plan_next:unread_pending`、`halt_reason_for:none`、`classify:retryable_or_blocked=A`、`completed=completed`、`plan_next:cleanup_due` | 24/7 |
| `test_unread_non_completed_results_keep_priority_and_stop_bounded` | `plan_next:unread_pending`、`halt_reason_for:none`、`classify:retryable_or_blocked=A` | 21/6 |
| `test_unread_repeated_partial_halts_before_lower_priority` | `plan_next:unread_pending`、`halt_reason_for:none`、`classify:retryable_or_blocked=A` | 21/6 |
| `test_unread_review_category_not_retried_and_stops_non_silent` | `plan_next:unread_pending`、`halt_reason_for:none` | 21/0 |
| `test_unread_success_then_new_jobs` | `plan_next:unread_pending`、`halt_reason_for:none`、`classify:completed=completed`、`plan_next:new_jobs_eligible` | 23/3 |
| `test_unread_user_confirm_category_not_retried` | `plan_next:unread_pending`、`halt_reason_for:none` | 21/0 |
| `test_unknown_outcome_and_authorization_follow_state_not_model_text` | `classify:status_unknown=unknown`、`classify:user_confirm_set=C` | 0/11 |

### 12.4 固定变异集合结果

在下表 15 个固定变异中：**杀死 6 个、存活 9 个（其中 1 个为分析判定的等价变异）**；无超时、无工具错误、无其它未判定错误。每个变异的失败定位仅记录相关测试短名。

| 变异 ID | 文件/位置与注入改错 | 类别 | 结果 | 耗时(s) | 捕获测试（失败/错误） |
|---|---|---|---|---:|---|
| AS-M1 | `plan_next` L91：移除 `skip` 对 `unread_messages` 的屏蔽 | 条件 | 杀死 | 7.809 | `test_plan_next_skip_quarantined_actions` |
| AS-M2 | `plan_next` L98：`review_pending > 0` → `> 1` | 阈值边界 | 杀死 | 7.992 | `test_review_pending_state_stops_before_lower_priority`、`test_plan_next_review_pending_holds_all_priorities` |
| AS-M3 | `plan_next` L103：冷却 `<= 0` → `< 0` | 阈值边界 | 杀死 | 7.563 | `test_new_jobs_when_unread_empty`、`test_new_jobs_partial_not_retried_same_run`、`test_plan_next_skip_quarantined_actions`、`test_unread_success_then_new_jobs` |
| AS-M4 | `state_from_records` L166：去掉额度 `max(0, ...)` 钳制 | 边界/饱和 | 存活 | 7.877 | —（无超出日限的额度输入） |
| AS-M5 | `state_from_records` L161：清理间隔 `>=` → `>` | 阈值边界 | 存活 | 8.104 | —（无已存在清理记录的路径，也无恰好 24h 边界用例） |
| AS-M6 | `plan_next` L108：去掉 `MAX_IDLE_WAIT_SECONDS` 上限 | 上限 | 杀死 | 7.575 | `test_cooldown_waits_window`、`test_cooldown_waits_and_then_idle_limit` |
| AS-M7 | `halt_reason_for` L118：`or` → `and` | 布尔组合 | 杀死 | 7.396 | `test_unknown_result_halts_without_retry` |
| AS-M8 | `plan_next` L109：`max(1, wait)` → `wait` | 等价 | 存活 | 7.820 | —（分析见下） |
| UC-M1 | `classify_unread_reason` L197：移除 `or status == "blocked"` | 条件 | 存活 | 8.221 | —（`blocked` 用例原因码本身已在可重试集合；无 blocked+非可重试原因组合） |
| UC-M2 | L201–202：`USER_CONFIRM_REASONS` 误返回 `B` | 分类 | 杀死 | 5.988 | `test_unread_classification_boundaries`（C 子用例）、`test_unread_persistent_unsupported_page_keeps_category_c_review`、`test_unknown_outcome_and_authorization_follow_state_not_model_text` |
| UC-M3 | L195：`status == "unknown"` 增加 `and code not in RETRYABLE_REASONS` | 优先级 | 存活 | 7.853 | —（无 unknown 状态 + 可重试原因组合） |
| UC-M4 | L193：移除 `code in DEVICE_DISCONNECT_REASONS` | 条件 | 存活 | 7.656 | —（L194 分支未触达） |
| UC-M5 | L212–214：`needs_review` 去掉 `CATEGORY_DEVICE` | 分类 | 存活 | 7.333 | —（只断言 true 的 C/unknown，无 device/false 断言） |
| UC-M6 | L191：`status == "completed"` 拼成 `"complete"` | 条件 | 存活 | 7.359 | —（触达 `completed` 返回的测试未断言该分类结果） |
| UC-M7 | L203–205：`status == "failed"` 默认 unknown 改返回 C | 分类 | 存活 | 7.639 | —（L205 分支未触达；`_classify_result` 的 failed 处理先于该方法） |

- **等价变异分析（AS-M8）**：`new_jobs_cooldown` 出口只可能在 `quota_remaining > 0` 且 L103 冷却条件为假时到达；`SchedulerState` 已校验冷却为非负整数，因此该分支上 `wait = min(cooldown, 300) >= 1`，`max(1, wait)` 与 `wait` 对全部可达输入等价。该变异存活不构成漏检。
- **存活变异对应的现有测试缺口（仅记录，不改测试）**：①清理到期边界 `>=` 及 `_last_cleanup_at` 查到记录行的路径未被覆盖（AS-M5 与覆盖缺失 L133–L137）；②日限超额时额度负值的钳制未被覆盖（AS-M4）；③`classify_unread_reason` 的 `device` 原因码、`failed` 默认 unknown、`completed` 分类断言、`needs_review(device)` 与 false 路径、`unknown + 可重试原因` 组合、`blocked + 非可重试原因` 组合未被覆盖或未被断言（UC-M1/UC-M3/UC-M4/UC-M5/UC-M6/UC-M7）；④既有测试 `test_cli_executor_unread_has_no_hard_timeout` 虽触达 `completed` 返回但未断言分类结果。
- **发现/漏检口径**：本试验中“原有测试能发现”指上述 6 个杀死变异；“原有测试漏检”指 8 个非等价存活变异；1 个等价变异单列，不计入漏检比例。该比例仅描述本固定集合，不代表两模块的整体变异分数或测试充分性结论。

### 12.5 工具开销与不可比因素

- **覆盖工具开销**：同一环境 55 个测试，普通运行 6.271 秒，`sys.settrace` 逐测试运行 7.746 秒（脚本口径，进程墙钟约 8.45 秒；单次运行，仅作量级参考）。
- **变异工具开销**：在隔离副本内基线 `Ran 55 tests in 6.392s`（进程 8.821 秒）；15 个变异逐个运行命令耗时合计 114.185 秒（每个 5.99–8.22 秒，含 Python 启动与测试运行），120 秒超时均未触发；解包副本与逐次文件恢复的额外开销未单独计时。
- **不可比/局限因素**：`sys.settrace` 只覆盖当前进程与当前线程，子进程 CLI（如 `auto plan`）与测试运行器调用不可见；unittest 的 `subTest` 归属同一测试方法，不能天然拆成独立测试上下文；setUp/tearDown 与辅助代码行计入行号集合；行覆盖分母为 AST 函数体语句，排除模块级 import/常量与 docstring，且没有自动分支覆盖工具校验；两次计时受机器负载、PowerShell 启动与测试顺序影响，不可当作严格性能对比；变异在仓库外 `git archive` 副本中运行，与工作树未跟踪文件（含本机 `.env`/`data/`）隔离，因此该环境不等同于本机带真实配置或全量语料门禁；固定变异集合是人工挑选的小集合，不等同随机或全量变异。

### 12.6 结论与后续建议（仅限本次试验范围）

- 两个纯逻辑模块中，`plan_next` 主要优先级出口与 `classify_unread_reason` 大部分 A/B/C/unknown 分支已被现有 55 个测试触达，但仍有明确的未覆盖分支：`auto_scheduler.py` 的输入校验异常、清理记录存在路径/24h 边界、超额额度、无时区 `now` 与 `state_dict`；`unread_classification.py` 的 `device` 原因码分支、`failed` 默认 unknown 分支、`completed` 结果断言与 `needs_review` 的 device/false 断言。
- 固定变异集合显示：原有测试能发现优先级隔离、阈值 1、冷却 0、等待上限、布尔组合与 C/B 误分类等 6 类改错；对边界/异常路径、无断言触达、原因码组合与冗余兜底存在 8 个非等价漏检，另 1 个为等价变异。后续可按上述位置补充边界与负例断言，并在变更记录中按 W12 说明新增场景和验证证据；本轮不修改任何测试或生产代码。
- **不推广声明**：以上覆盖率、变异结果、工具开销与漏检判断只适用于 `workflows/auto_scheduler.py`、`workflows/unread_classification.py` 与上述 55 个测试。未测试 `workflows/boss/role_fit.py`、`workflows/auto_supervisor.py`、其他工作流、CLI、doctor、数据库或 LLM 模块，不将本试验结论外推为全仓质量结论或验收通过依据。
- **临时文件与回退**：试验使用的临时脚本、原始跟踪 JSON、隔离副本与日志均位于仓库外会话临时目录，已清理；仓库内无临时脚本或原始剖析输出。脱敏统计与命令摘要已写入本节。回退时删除本节或 `git revert` 对应提交即可，不涉及生产代码、测试代码、skip 清单或门禁。

## 13. W8/W9 证据附录（收尾对齐）

本节仅追加记录 W8（回放性能，提交 `4cb9649`）与 W9（Inbox 长历史核对共享，提交 `5c1a813`）的已完成实测与收尾边界。未修改任何生产代码、测试代码、skip 清单、CI 或索引；未操作真实设备、网络、真实数据或模型。

### 13.1 W8 未读图回放性能（组合改动实测）

- **环境与入口**：Windows 11（10.0.26300）、Python 3.13.5、标准库 unittest；同机同入口 `python -m unittest tests.replay.test_unread_graph_replay -v`。
- **改动内容**：`UnreadGraphReplayTests` 继承 `ClockTestCase`（逐例确定性时钟并经 cleanup 恢复），新建临时业务库改用 `initialized_db`（按当前 schema 模板初始化）；保留真实事务、提交可见性与临时目录隔离，测试方法与场景仍为 12 个。
- **三轮实测**：

| 阶段 | 第 1 轮（秒） | 第 2 轮（秒） | 第 3 轮（秒） | 中位数（秒） | 范围（秒） |
|---|---:|---:|---:|---:|---:|
| 改动前 | 37.965 | 38.354 | 38.323 | 38.323 | 37.965–38.354 |
| 改动后 | 19.232 | 19.642 | 20.153 | 19.642 | 19.232–20.153 |

- **结果**：改动前后两次均为 12 通过 / 0 skip / 0 失败 / 0 错误；逐方法耗时均下降（已核对样例：`test_batch_filters_scans_one_conversation_and_restores_entry_state` 10.686→3.959、`test_batch_processes_same_name_contacts_at_two_companies_independently` 5.447→1.593、`test_rejected_delete_unknown_is_not_replayed_and_ambiguous_identity_skips` 3.371→1.440、`test_top_actions_follow_resume_wechat_phone_order_once` 3.647→2.223；其余方法同样全部通过且下降）。
- **未做对照**：未执行第 4.2/第 8 节要求的「原始 / 仅确定性时钟 / 仅临时库模板 / 两者合用」四组独立对照，因此只能证明本次组合改动的整体收益，不能拆分确定性时钟与临时库模板各自的单项贡献，也不宣称报告 §4.2/§8 的 W8 已全部完成。
- **时钟边界**：`ClockTestCase` 在每个用例 cleanup 中恢复进程级 `time.monotonic`/`time.sleep`；该替换不可用于证明真实线程调度或真实超时行为，同进程内不要并跑依赖真实时钟的用例。

### 13.2 W9 Inbox 长历史核对共享

提交 `5c1a813` 将三个 confirmed-sent 长历史测试中完全一致的结果核对提取为共享 helper `_assert_confirmed_sent_history_converged`（`tests/test_workflows/test_inbox_reply_flow.py`，从 2611 行起），直接接收各测试独立构造的 `expected_key`、`reply_text`、`expected_outbound_total`、`expected_scroll_calls` 等预期值，不从实际数据库结果反推预期。改动为 +68/−122 行，净减 54 行；`InboxReplyFlowTests` 的测试方法数保持 47。

| 场景 / 测试方法 | 独有输入（历史条数 / 视图 / 裁切或残片 / 目标索引） | 独立预期键来源 | 滚动次数 | 唯一新增出站 / 出站总数 | 就地保留断言 |
|---|---|---:|---:|---:|---|
| 普通长历史 `test_confirmed_sent_scans_long_history_and_converges_without_sending` | 完整历史 6 条；视图 4 个（1 尾部 + 3 滚动）；无边界裁切；目标索引 5；含既有已知出站 | 测试内自行构造 `full_history` 后调用 `outbound_message_key_for_view(ref, _, full_history, 5)` | 3 | 1 / 2 | 重复调用返回 `confirmed_sent`/`already_closed`、`changed=False`、`repeat_send` 未调用、`read_conversation`/`inspect_page`/`scroll_conversation` 未调用；输入与历史构造保留在测试内 |
| 边界裁切 `test_confirmed_sent_scans_clipped_boundary_history_and_converges_without_sending` | 完整历史 7 条；视图 3 个（1 尾部 + 2 滚动）；视图含 `boundary_clipped=True` 的局部/空残片与 `missing=("message_type_unresolved",)`；目标索引 6；含既有已知出站 | 测试内自行构造 `full_history` 后调用 `outbound_message_key_for_view(ref, _, full_history, 6)` | 2 | 1 / 2 | 重复调用 `already_closed`、`changed=False`、`repeat_send`/`read_conversation`/`scroll_conversation` 未调用；裁切标记与缺失原因保留在测试内 |
| 真机式空残片/未知方向卡片 `test_confirmed_sent_tolerates_real_clipped_empty_card_and_unknown_card_history` | 完整历史 8 条；视图 3 个（1 尾部 + 2 滚动）；含无 `boundary_clipped` 标记的空卡片 `boundary_empty_card()` 与 UNKNOWN 方向的 `CARD`（带 bounds）；目标索引 7；本场景无既有已知出站 | 测试内自行构造 `full_history` 后调用 `outbound_message_key_for_view(ref, _, full_history, 7)` | 2 | 1 / 1 | 重复调用 `already_closed`、`changed=False`、`repeat_send`/`read_conversation`/`scroll_conversation` 未调用；空卡片、未知方向卡片与 bounds 构造保留在测试内 |

**注错验证**：临时注入错误的 `expected_key` 后，三个相关测试 3/3 FAIL，失败标题分别定位到 `long_history`、`clipped_boundary`、`real_clipped_empty_card`；恢复正确输入后 `tests.test_workflows.test_inbox_reply_flow` 47/47 OK。helper 仍核对 `send_text` 零调用、`performed`/`sent`/`confirmed_sent`、目标入站可见、唯一新增出站（正文一致、`new_outbound_verified`）、待办 `answered` 及无未决发送，动作次数与滚动参数由各测试的独立预期值约束。

### 13.3 门禁与保护边界

- **门禁口径**：带语料 subset 根门禁与无语料 strict 是两套独立验收口径。本次在当前工作树仅运行 non-strict subset 根门禁 `python scripts/test_gate.py --manifest tests/testdata/expected_skips.json -q`，当前 HEAD 实测 `executed=1308 passed=1261 skipped=47 failed=0 errors=0 manifest_mode=subset manifest_result=passed unregistered=0 reason_mismatch=0 missing=0 duplicate_actual=0`（工作树 `data/` 为空，清单 47 项均实际跳过；报告 §3.2 记录的带语料 subset 口径为 `missing=47`、0 skip）。无语料 strict 模式本次未运行。
- **未改动范围**：47 项 skip 清单、CI 门禁、生产代码、测试代码、其他文档与索引均未修改；Git 路径校验、隐私边界与索引规则保持原样；未读取或提交真实数据、凭据，未操作设备或模型。

## 14. W8 四组同基线对照实验

本节按第 4.2、第 8 节 W8 要求补齐未完成的四组独立对照，只在本报告文末追加记录；未修改生产代码、测试代码、skip 清单、CI、索引或其他文档，未安装依赖，未读取真实数据、画像、凭据或本机数据，未操作设备、网络或模型，未执行 git push。

### 14.1 基线与环境

- **基线提交**：`493e81d3e7e469676e8663b8de0cf517eb02437e`（派发时当前 worktree HEAD）。
- **环境**：Windows 11（`Windows-11-10.0.26300-SP0`）、Python 3.13.5（64 位）、标准库 unittest，同一台机器同一时段串行运行。
- **统一入口**：每组在各自副本中以独立进程执行 `python -m unittest tests.replay.test_unread_graph_replay -v`；所有组均设置 `PYTHONDONTWRITEBYTECODE=1`，避免首次运行生成字节码缓存造成轮次间差异。
- **测试范围**：`tests/replay/test_unread_graph_replay.py` 的 `UnreadGraphReplayTests` 共 12 个测试方法；四组使用相同文件内容，仅切换本任务指定的两处开关，测试方法集合与执行顺序完全一致（12 次运行提取的测试 ID 序列唯一）。

### 14.2 四组定义与临时变体构造

| 组别 | 时钟开关 | 临时库开关 | 测试文件两处开关 | 说明 |
|---|---|---|---|---|
| A | 原始 | 原始 | `unittest.TestCase` + `open_db(database_path)` | 改动前基线 |
| B | 确定性时钟 | 原始 | `ClockTestCase` + `open_db(database_path)` | 仅确定性时钟 |
| C | 原始 | 临时库模板 | `unittest.TestCase` + `initialized_db(database_path)` | 仅库模板 |
| D | 确定性时钟 | 临时库模板 | `ClockTestCase` + `initialized_db(database_path)` | 当前实现（两者合用） |

- **构造方式（不提交脚本）**：在仓库外会话临时目录用 `git archive --format=zip HEAD` 导出 `493e81d` 快照并解包，得到不含 `.git`、未跟踪文件、`.env` 或 `data/` 的基线副本；复制出 A/B/C/D 四个副本，仅对 `tests/replay/test_unread_graph_replay.py` 做两处开关替换：类基类在 `unittest.TestCase` 与 `ClockTestCase` 间切换（相应增删 `ClockTestCase` 导入），`_run` 中 `connection = ...` 在 `open_db(database_path)` 与 `initialized_db(database_path)` 间切换（A/B 恢复 `open_db` 导入并移除 `initialized_db` 导入，C/A 移除 `ClockTestCase` 导入）。逐组比对副本与基线文件，确认差异只包含上述开关行；生产代码及其余文件零差异。
- **轮换方式**：三轮按循环移位交错执行，降低机器负载漂移影响：第 1 轮 A→B→C→D，第 2 轮 B→C→D→A，第 3 轮 C→D→A→B。
- **计时口径**：每条记录同时保存 `runner`（unittest `Ran 12 tests in X.XXXs` 输出）与 `wall`（父进程 `time.perf_counter()` 包裹子进程的墙钟，含 Python 启动与结果解析之外的进程开销）；结果由 `-v` 输出逐测试解析并与 `OK`/`FAILED` 摘要交叉核对。

### 14.3 每轮原始数据

每组、每轮均返回码 0，12 项测试全部 ok，0 skip / 0 失败 / 0 错误。

| 组别 | 轮次 | runner 耗时（秒） | 墙钟耗时（秒） | 结果 |
|---|---|---:|---:|---|
| A 原始 | 第 1 轮 | 29.454 | 32.028 | 12 通过 / 0 skip / 0 失败 / 0 错误（OK） |
| A 原始 | 第 2 轮 | 28.950 | 31.212 | 12 通过 / 0 skip / 0 失败 / 0 错误（OK） |
| A 原始 | 第 3 轮 | 29.201 | 31.389 | 12 通过 / 0 skip / 0 失败 / 0 错误（OK） |
| B 仅确定性时钟 | 第 1 轮 | 14.894 | 16.996 | 12 通过 / 0 skip / 0 失败 / 0 错误（OK） |
| B 仅确定性时钟 | 第 2 轮 | 14.665 | 16.584 | 12 通过 / 0 skip / 0 失败 / 0 错误（OK） |
| B 仅确定性时钟 | 第 3 轮 | 14.617 | 16.541 | 12 通过 / 0 skip / 0 失败 / 0 错误（OK） |
| C 仅库模板 | 第 1 轮 | 25.547 | 27.652 | 12 通过 / 0 skip / 0 失败 / 0 错误（OK） |
| C 仅库模板 | 第 2 轮 | 25.355 | 27.097 | 12 通过 / 0 skip / 0 失败 / 0 错误（OK） |
| C 仅库模板 | 第 3 轮 | 26.182 | 28.296 | 12 通过 / 0 skip / 0 失败 / 0 错误（OK） |
| D 两者合用（当前实现） | 第 1 轮 | 10.945 | 13.080 | 12 通过 / 0 skip / 0 失败 / 0 错误（OK） |
| D 两者合用（当前实现） | 第 2 轮 | 11.044 | 13.068 | 12 通过 / 0 skip / 0 失败 / 0 错误（OK） |
| D 两者合用（当前实现） | 第 3 轮 | 12.093 | 14.347 | 12 通过 / 0 skip / 0 失败 / 0 错误（OK） |

### 14.4 中位数、范围与拆解

| 组别 | 时钟 | 临时库 | runner 中位数（秒） | runner 范围（秒） | 墙钟中位数（秒） | 墙钟范围（秒） |
|---|---|---|---:|---:|---:|---:|
| A | 原始 | 原始 | 29.201 | 28.950–29.454（极差 0.504） | 31.389 | 31.212–32.028（极差 0.816） |
| B | 确定性 | 原始 | 14.665 | 14.617–14.894（极差 0.277） | 16.584 | 16.541–16.996（极差 0.455） |
| C | 原始 | 模板 | 25.547 | 25.355–26.182（极差 0.827） | 27.652 | 27.097–28.296（极差 1.199） |
| D | 确定性 | 模板 | 11.044 | 10.945–12.093（极差 1.148） | 13.080 | 13.068–14.347（极差 1.279） |

按中位数相对 A 的拆解（runner / 墙钟）：

- **仅确定性时钟（A→B）**：29.201→14.665 秒，节省 14.536 秒（−49.8%）；墙钟 31.389→16.584 秒，节省 14.805 秒（−47.2%）。是该模块耗时的主要来源，贡献了组合节省的约 80%（runner 口径 14.536 / 18.190）。
- **仅临时库模板（A→C）**：29.201→25.547 秒，节省 3.654 秒（−12.5%）；墙钟 31.389→27.652 秒，节省 3.737 秒（−11.9%）。贡献组合节省的约 20%（runner 口径 3.654 / 18.190）。
- **两者合用（A→D）**：29.201→11.044 秒，节省 18.157 秒（−62.2%，约 2.64× 加速）；墙钟 31.389→13.080 秒，节省 18.309 秒（−58.3%）。
- **交互/干扰检查**：runner 口径两项单项节省之和为 14.536 + 3.654 = 18.190 秒，组合实测节省 18.157 秒，差值 0.033 秒；等价地，B→D 的库模板收益为 3.621 秒，与 A→C 的 3.654 秒仅差 0.033 秒。墙钟口径差值 0.233 秒（单项之和 18.542 秒 vs 组合 18.309 秒）。两项收益近似线性相加，未观察到明显干扰或重叠；差值小于组内极差，不能据此断言存在任何方向的小幅交互效应。
- **与 §13.1 组合优化实测的关系**：§13.1 记录改动前/后中位数 38.323 / 19.642 秒（单次工作树环境），该次只能证明组合整体收益；本次同基线四组在仓库外 `git archive` 副本上测得 A 29.201 / D 11.044 秒，绝对耗时明显更低，推测与运行时刻、机器负载和运行路径（仓库外副本、无本机 `.env`/`data/` 干扰）不同有关，两组数字不可直接作速度对比。可比的结论是方向一致（两者合用显著缩短耗时），且本次进一步拆出确定性时钟为主、库模板为次、二者近似可加。定向拆解也说明 §13.1 的“组合改动”中两项都各自有效，而不是只有其中一项在起作用。

### 14.5 12 个测试结果

每一轮每一组中，下面 12 个测试方法均为 `ok`，总计 12 次运行 × 12 个测试 = 144 次测试执行全部通过，无 skip、无失败、无错误；测试执行顺序在所有运行中一致（按方法名排序）。

| 测试方法 | A | B | C | D |
|---|---|---|---|---|
| `test_authorized_target_sends_once_after_decision_and_reservation` | 3/3 轮 ok | 3/3 轮 ok | 3/3 轮 ok | 3/3 轮 ok |
| `test_batch_filters_scans_one_conversation_and_restores_entry_state` | 3/3 轮 ok | 3/3 轮 ok | 3/3 轮 ok | 3/3 轮 ok |
| `test_batch_processes_same_name_contacts_at_two_companies_independently` | 3/3 轮 ok | 3/3 轮 ok | 3/3 轮 ok | 3/3 轮 ok |
| `test_generic_overlay_fields_on_chat_do_not_block_single_reply` | 3/3 轮 ok | 3/3 轮 ok | 3/3 轮 ok | 3/3 轮 ok |
| `test_rejected_delete_not_performed_does_not_long_press_or_confirm` | 3/3 轮 ok | 3/3 轮 ok | 3/3 轮 ok | 3/3 轮 ok |
| `test_rejected_delete_requires_authorization_and_retains_local_records` | 3/3 轮 ok | 3/3 轮 ok | 3/3 轮 ok | 3/3 轮 ok |
| `test_rejected_delete_unknown_is_not_replayed_and_ambiguous_identity_skips` | 3/3 轮 ok | 3/3 轮 ok | 3/3 轮 ok | 3/3 轮 ok |
| `test_settled_top_actions_skip_review_and_send_reply_directly` | 3/3 轮 ok | 3/3 轮 ok | 3/3 轮 ok | 3/3 轮 ok |
| `test_top_actions_follow_resume_wechat_phone_order_once` | 3/3 轮 ok | 3/3 轮 ok | 3/3 轮 ok | 3/3 轮 ok |
| `test_unauthorized_target_records_decision_without_send_click` | 3/3 轮 ok | 3/3 轮 ok | 3/3 轮 ok | 3/3 轮 ok |
| `test_unknown_send_is_not_replayed` | 3/3 轮 ok | 3/3 轮 ok | 3/3 轮 ok | 3/3 轮 ok |
| `test_unknown_top_entry_is_not_clicked_again_on_rerun` | 3/3 轮 ok | 3/3 轮 ok | 3/3 轮 ok | 3/3 轮 ok |

四组均未出现失败/异常，因此无失败后的降级或重试结果可分析；测试断言内容未改动，通过结果说明各场景在四组开关组合下均保持原有行为预期（发送/删除次数、输入法恢复、筛选恢复、动作次序、未决记录及最终状态均由原测试断言约束），但本节未另行逐场景重新核验这些断言，也未做差分断言检查。

### 14.6 波动、局限与未测边界

- **波动与噪声**：每组仅 3 轮，中位数与极差为描述性统计，未做显著性检验。runner 组内极差 0.277–1.148 秒，明显小于组间中位数差异（时钟约 14.5 秒、库模板约 3.65 秒），因此本次两项单项贡献都高于观测噪声、可区分；不过 D 组第 3 轮（12.093 秒）相对前两轮（10.945/11.044 秒）偏高，A/C 组内也有约 0.5–0.8 秒波动，提示存在机器负载漂移，极小差异（如 0.03 秒的交互差值）不可解释为真实效应。无其他重负载任务的人为控制仅通过交错轮换实现，未锁 CPU/核或清理系统缓存。
- **时钟语义边界**：`ClockTestCase` 仅把单进程 `time.monotonic`/`time.sleep` 替换为确定性与合成推进，适用于本模块单线程、无真实超时线程调度的场景；本实验不验证真实线程/并发、真实超时、调度等待、性能回归计时器或跨进程时钟行为，也不证明该夹具可用于其它测试模块。若后续用例依赖真实等待/超时语义，不应简单套用。
- **库模板边界**：`initialized_db` 快速路径仅针对不存在的新普通文件库（父目录可写且开关满足），回退到 `open_db`；本模块场景均为新建临时库，不覆盖已存在库、旧 schema 迁移、损坏库、只读目录、`:memory:`、`create=False`/`initialize=False` 等边界（这些仍依赖既有测试覆盖），也不验证真实设备或业务库行为。
- **环境与路径边界**：实验副本来自 `git archive HEAD`，不含 `.git`、未跟踪文件、本机 `.env` 或 `data/`；虽然该模块为纯合成回放、不依赖真实配置/数据，但因此不能等同于带本机配置或全量语料的完整门禁；`wall` 含 Python 启动与解释器开销，`runner` 仅 unittest 统计，两者差值约 2.5–2.7 秒，故绝对秒数只能在同机同口径下比较。§13.1 与本节的绝对数字亦受上述因素影响，不可混用。
- **未测范围**：仅运行 `tests/replay/test_unread_graph_replay.py` 一个模块，未运行全量测试门禁、回放门禁、设备层测试或黄金集；未测其它 W8 目标（画像 CLI Git 路径检查、catalog 构建）和其它测试模块；未分析逐测试耗时贡献（仅做模块级四组对照）；未检查覆盖率或变异；未操作真实手机、真实 BOSS 页面、真实 HR 对话或模型。
- **清理与回退**：仓库外临时副本、驱动脚本、原始日志与分析脚本均位于会话临时目录，已清理，仓库内未留下临时脚本或副本；本任务只追加本节，如需回退删除本节或 `git revert` 对应提交即可，不涉及代码、测试、skip 清单、CI 或索引。

## 15. 第二轮 P0/P1/P2 收尾记录

- 记录日期：2026-12-29
- 工作树：`bin448482/round2-docs-verify`（干净 worktree，`git status --short` 为空，无本机 `data/` 语料；`tests/testdata/expected_skips.json` 仍为原 47 项）
- 范围声明：本轮仅追加本节，未修改生产/测试代码、skip 清单、CI、索引或其它文档，未读取真实数据/凭据/设备/模型，未安装依赖，未 `git push`。

### 15.1 P0：W11 漏检补强

- 提交：`b69c29b`（`test: kill W11 surviving boundary mutations in auto tests`），改动 `tests/test_cli/test_auto.py` 与 `tests/test_cli/AGENTS.md` 索引。
- `tests/test_cli/test_auto.py` 在 3 个既有方法内原地扩展，测试方法数保持 54 不变；新增 14 个 `subTest` 参数场景与 9 处直接断言。
- 覆盖内容：额度超额钳制（`completed_jobs=10/12` 时剩余额度钳制为 0，仍选 cleanup）、最近清理记录/24h 精确边界（`elapsed == 24h` 到期、`24h - 1s` 未到期）；`device` 原因码（`device_offline`/`device_unauthorized`/`device_disconnected`）；`unknown` + 可重试（`device_busy`/`list_coverage_unproven`）；`blocked` + 非可重试（未知原因仍归 A）；`completed`/`failed` 默认分类（含 unknown、`graph_execution_failed`、`preflight_failed`）；`needs_review(device)` 与 false 分支（A/completed）；以及 CLI executor 结果的 `result.category == "completed"` 断言。
- 固定变异复验：15 个变异中 8 个非等价存活变异全部 killed，仅 `AS-M8` 作为等价变异存活；目标 55 项测试通过。

### 15.2 P1：画像 CLI 重复 Git 检查优化

- 提交：`af16adc`（`test: scope profile Git checks in content-only cases`），改动 `tests/test_cli/test_profile.py` 与 `tests/test_cli/AGENTS.md` 索引。
- 性能：基线 3 轮 12.443 / 11.191 / 11.460 秒，中位数 11.460 秒；优化后 3 轮 6.871 / 6.638 / 6.952 秒，中位数 6.871 秒。Git 调用次数 39 → 13。
- 做法：在内容型（不测 Git 路径保护）用例中新增 `_synthetic_root` 上下文，在 `data/` 下创建临时工作区，只对该明确指定的临时工作区根内路径按已忽略处理；根外未知路径回退真实 `is_git_ignored` 检查。
- 保留：13 个测试方法全部通过、0 skip，断言未改动；真实路径保护（仓库外路径、未忽略输出拒绝、正确忽略）、未忽略拒绝与完整 `init/import/apply/render` 端到端链路仍走真实 Git 检查（9 次真实 Git 调用）。

### 15.3 P2：四组语义冗余审计

读取仓库外只读证据 `D:\Temp\opencode\orca-w7w12-20261229\evidence\p2-semantic-audit.md`（任务 `task_b578c9740b20`，基线 `493e81d`，未修改任何仓库文件）。四组交叉候选结论均为**保留、不合并、不淘汰**；8 个目标模块 336 个测试只读运行通过（`Ran 336 tests in 26.286s` / `OK`，0 failed、0 errors）。

| 组 | 对照 | 结论 | 双方各自独立断言（摘要） |
|---|---|---|---|
| 1 | `test_inbox_reply_flow` vs `test_inbox_verify_and_records` | 保留 | Flow 承担发送入口/设备帧、unknown 不重放与草稿保护、长历史扫描与 `has_unresolved_inbox_send` 收尾；Records 承担记录层 `RecordError` 细分与幂等返回值、尾部证明/外部人工出站判定、顶部入口及 `unknown_send` 收敛、未读审核项 |
| 2 | `test_semantic_decision` vs `test_top_actions` | 保留 | Semantic 承担模型输出到 `role_fit`/`intent`/文案/`skip_top_actions` 及 `job_context`/模型错误；Top Actions 承担动作节点二次门控零副作用、legacy 状态与路由、持久化计数、固定确认句实际发送、holding 恢复/顶部交互/settled/hold |
| 3 | `test_visual_review` vs `test_llm_visual_review` | 保留 | Workflow 承担 fallback/always 模式、句柄与并发/重试/路由接线；LLM 承担审核点注册、观察/帧/身份/前台/拼制协议与调用点图像脱敏；两组仅共享领域名 |
| 4 | `test_unread_recovery` vs `test_unread_graph_replay` | 保留 | Recovery 承担假运行时分支、恢复重试与上限、审计失败、恢复筛选复用、恢复计划白名单、待接放弃与记录合同；Graph Replay 承担真实图端到端虚拟点击序列、批量筛选、同名两公司、顶部动作、临时存储与零子进程/网络 |

后续再评估（合并/淘汰/共享）需按报告 §6.2 第 5 步做受控错误注入（隔离环境注入对应生产缺陷或使用历史缺陷样本，确认承接测试失败且定位清晰）后才能改变“保留”决定；本轮仅只读审查与正常定向测试，不具备该前提。证据文件路径保留如上。

### 15.4 strict 与 subset 门禁口径

- 本任务在 clean worktree（无本机 `data/` 语料）实际执行：
  - 命令：`python scripts/test_gate.py --manifest tests/testdata/expected_skips.json --strict-manifest -q`
  - 退出码：0
  - `test gate:` 摘要：`executed=1308 passed=1261 skipped=47 failed=0 errors=0 result=passed manifest_mode=strict manifest_result=passed unregistered=0 reason_mismatch=0 missing=0 duplicate_actual=0`
  - unittest 摘要：`Ran 1308 tests in 84.713s` / `OK (skipped=47)`
  - 说明：47 个 skip 均为清单登记项，按口径不计入 passed；`tests/testdata/expected_skips.json` 保持原 47 项未改动。
- 主工作树带本地语料 subset 此前已实测记录：`executed=1308 passed=1308 skipped=0 failed=0 errors=0 result=passed manifest_mode=subset manifest_result=passed missing=47`。
- 两种口径分开记录、不互相替代、不混淆：strict 在无本机语料副本上验证原 47 项 skip 清单登记一致性；subset 在主工作树带本地语料运行，二者结果不据此调整 47 项清单。

### 15.5 剩余项与阻塞

- **catalog 构建优化（已由 §16 完成/解除阻塞）**：该任务曾因本地后端 OOM 中断，worker 未交付 `worker_done`，worktree `catalog-perf` 当时保留未提交改动（`tests/replay/build_catalog.py`、`tests/replay/catalog.py`），尚未验收/合并。上述阻塞已在 §16 重试完成并经 `ceaa37d` 合并解除，本轮记录保留为历史上下文，不再作为剩余阻塞项。
- **W8 四组对照**：已在 §14 记录，本节不重复展开。
- 本轮未执行其它代码修改、依赖安装或真实设备/模型/真实数据操作。

### 15.6 脱敏自检

- 本节只包含提交哈希、仓库相对路径、测试/门禁计数、性能指标与仓库外证据文件路径；不含真实姓名、公司、联系方式、聊天正文、画像、凭据、API key、数据库连接串或真实日志。
- 改动仅限本调研报告末尾追加；`git diff --check` 通过。

## 16. catalog 构建优化（重试完成）与最终门禁

### 16.1 重试提交与改动范围

- 记录日期：2026-12-29
- 重试提交：`c5cd945`（`perf(replay): reduce catalog build scans and validation overhead`）
- 合并提交：`ceaa37d`（`Merge branch 'bin448482/catalog-perf'`）
- 改动文件：`tests/replay/build_catalog.py`、`tests/replay/catalog.py`、`tests/replay/test_catalog.py`、`tests/replay/AGENTS.md`（仅测试/回放工具与索引；未改生产代码、skip 清单、CI 或其他文档）。
- 做法摘要：`build_catalog` 在既有 XML 缓存基础上增加单次目录索引（一次 `os.walk`，按平台 `os.path.normcase` 匹配文件名并保留大小写与缺失语义）与 XML/JSON 证据解析缓存；按目录前缀生成相对路径与同目录排序键，避免重复路径规范化；`catalog.py` 校验单次复用目录解析，并以 `os.lstat` 判定普通文件/符号链接类型（越界、缺失和指向根外的链接拒绝语义不变）。
- 新增回归：2 个纯合成用例（孤儿/仅 XML 帧与嵌套 `foreground.txt`、非法 `source_dir`），不依赖本机语料、不 skip；`tests/replay/` 方法数 75→77（排除 `test_prescreen.py` 的 prescreen 口径，`test_catalog.py` 17→19）。

### 16.2 性能测量（本机主工作树，只读语料）

在本机主工作树使用真实只读语料（1433 XML / 1242 帧 / 306 runs）独立进程三轮交替测量（优化前/后）：

| 测量对象 | 优化前中位数（范围，秒） | 优化后中位数（范围，秒） |
|---|---:|---:|
| `tests.replay.test_catalog` 模块（三轮） | 8.018（7.983–8.172） | 5.353（5.272–5.402） |
| 其中 `test_local_corpus_builds` | 7.265（7.147–7.354） | 4.681（4.501–4.693） |
| 独立 `build_catalog` 入口 | 7.715（7.492–8.113） | 5.467（5.307–5.552） |

- 优化前后 catalog 输出 SHA-256 完全一致；未复制或提交真实语料，未改生产/CI。
- 无本机语料 worktree 运行 `python -m unittest tests.replay.test_catalog -v`：18 通过、1 个本机语料 skip；外部只读语料下 19 个方法全部通过、0 skip。

### 16.3 最终 strict 门禁（本 clean worktree）

- 工作树：干净 new-child worktree，无本机 `data/` 语料；`tests/testdata/expected_skips.json` 仍为原 47 项（未改动）。
- 命令：`python scripts/test_gate.py --manifest tests/testdata/expected_skips.json --strict-manifest -q`
- 退出码：0
- `test gate:` 摘要：`executed=1310 passed=1263 skipped=47 failed=0 errors=0 result=passed manifest_mode=strict manifest_result=passed unregistered=0 reason_mismatch=0 missing=0 duplicate_actual=0`
- unittest 摘要：`Ran 1310 tests in 77.360s` / `OK (skipped=47)`
- 说明：47 个 skip 均为清单登记项（缺本机回放语料），按口径不计入 passed；总方法数 1310、新增 2 个 catalog 回归。主工作树带语料 subset 口径另行记录（§15.4 历史记录为 `executed=1308`，与当前 1310 的差异为本次新增 2 个纯合成 catalog 回归；本任务未在带语料主工作树重跑 subset，不臆造未跑数字）。
- `tests/AGENTS.md` 同步：`replay/` 方法数 75→77；验证章节当前基线更新为 1310 收集 / 1263 通过 / 47 skip / 0 失败；`tests/replay/AGENTS.md` 已准确，未改动。

### 16.4 未测边界与脱敏

- 单轮/三轮计时受磁盘缓存、CPU 与机器负载影响，中位数和范围仅为描述性统计，不构成稳定提速承诺；仅在本机主工作树只读语料测量，未在外部或 CI 环境复测性能。
- 未修改真实语料，未复制/提交任何真实数据；本次未操作真实设备、模型、网络或凭据，非真机验收。
- 本任务仅改允许文档（本报告与 `tests/AGENTS.md`），未改代码、测试、skip 清单、CI 或其他索引；`git diff --check` 通过。
