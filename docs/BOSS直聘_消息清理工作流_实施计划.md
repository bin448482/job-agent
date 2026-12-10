# BOSS直聘 消息清理工作流 实施计划

> 日期：2026-12-09。当前状态：安全 dry-run 阶段（只读扫描、脱敏计数）与有删除副作用的正式删除批次均已离线实现并通过全量 unittest；默认保留 7 天。CLI 显式 `--dry-run` 只读取/滚动消息列表并输出脱敏候选计数；显式 `--delete` 清除运行前已有筛选后**快速归位最旧端、再单遍向较新方向逐屏定位删除**严格超期的 HR 会话：至多 4 次手势一批上滑到显式底部标记（未证明零删除），删除一条后重读当前视口继续，本屏无候选才向新方向滚一屏，先审计再删除、unknown 立即停止、结束保持未筛选。`--dry-run` 与 `--delete` 互斥，缺省为参数错误（不再隐式删除或隐式降级）。B4 删除动作已合入 main（长按、菜单、确认框、删除后核验）；真机删除仍未实机验收，仅验证到动作层校准。2026-12-09 实机首跑暴露“先全量扫描再逐个重定位”在 600 秒预算内 deleted=0、relocated_skipped=24、budget_exhausted，已据此改为逐屏定位删除（见 2.4c）。清理批次现已接入运行监控事件与停止哨兵，可用 `doctor monitor --follow` 观察删除过程、`--stop-request` 在两条删除之间安全停止（见 2.4d）。本阶段未操作真实手机、未运行 ADB 业务动作、未写入正式 SQLite、未读取 `data/` 的真实内容、未调用 LLM 或网络；真实设备上的逐屏删除未验证，列表底部 30 天历史边界仍未证明完整覆盖。2026-12-10 实机删除批次完成 9 次尝试、8 条可证明删除，第 9 条因目标位于视口边缘且唯一相邻行身份不完整被误判 `unknown`（实际已删除），据此修正删除锚点扫描（见第十八节），修正后尚未重跑实机。
>
> 已确认的删除对象是：**删除 BOSS 手机端消息列表中的整个会话**，不是撤回或删除会话里的单条消息，也不删除本机 `hr_conversations` / `hr_messages` 历史。删除只作用于消息列表中最后活动严格早于 `MESSAGE_CLEANUP_DAYS` 天的 HR 会话；用户已明确覆盖此前“未读保留”决定，超期 HR 不论 `unread` 为 True、False 或 None 都删除（系统/未知类型、时间未知、身份不完整或歧义仍不删）。

## 一、目标与范围

### 1.1 目标

当前安全阶段已在现有设备原语、BOSS 会话列表读取/滚动和 CLI 基础上实现只读 dry-run：从 `.env` 读取保留天数，导航消息列表，按现有 B3 读取与向下滚动，跨屏去重并按保守时间、类型、身份和未读事实分类，输出单行脱敏计数；全程不删除。

后续有删除副作用的阶段仍以以下目标为设计边界：

1. 从 `.env` 读取保留天数，例如 `MESSAGE_CLEANUP_DAYS=3` 或 `MESSAGE_CLEANUP_DAYS=7`。
2. 导航到 BOSS 消息列表，读取当前可遍历的会话。
3. 根据会话最新可见活动时间判断是否严格超过保留期。
4. 只对身份唯一、时间可证明、当前页面可重新定位的会话执行删除。
5. 每次删除前写审计记录，删除后重新读取列表核验目标消失。
6. 结果输出单行 JSON；原始证据写入本机忽略目录，不进入版本库。
7. 删除手机端会话后，本机 SQLite 中的会话和消息历史保持不变，供后续查询、审计和重新采集。

### 1.2 首版不做

- 不删除会话中的某一条聊天消息。
- 不撤回已发送消息。
- 不删除联系人、不拉黑、不举报。
- 不删除本机数据库、trace、验收证据或 LLM 评估数据。
- 不调用 LLM。
- 不引入定时器、后台服务、LangGraph、新业务表或新调度系统。
- 不承诺覆盖 BOSS 的完整历史；当前消息列表只证明当前可遍历范围。
- 不把“列表中暂时不可见”当作“手机端已删除”。
- 不在实机菜单、确认框和删除后页面尚未校准时猜测控件。
- 删除批次确定性使用 B4 删除动作；运行前已有筛选先清除并核验未筛选，不再应用“已读”筛选；不做猜测控件、不重试未知、不新增数据库表。

## 二、当前实现依据与缺口

### 2.1 已有能力

- `actions/boss/messages.py` 已有会话列表读取：
  - `read_conversation_list`
  - `scroll_conversations`
  - `set_conversation_filter`
  - `restore_conversation_filter`
  - `open_conversation`
- `ConversationSummary` 已提供：
  - `ConversationRef`
  - `preview`
  - `timestamp_text` / `timestamp`（当前都是列表显示文本）
  - `unread` / `unread_count`
  - `kind`（HR / SYSTEM / UNKNOWN）
  - `bounds`
  - `raw_labels`、未读证据、类型证据、行证据
  - 当前视口筛选来源
- 列表滚动已经支持：
  - 内容变化 `changed`
  - 视口重叠 `overlap_refs` / `overlap_complete`
  - 顶部证据 `top_reached` / `top_evidence`
  - 底部证据 `bottom_reached` / `bottom_evidence`
- 历史验收证据曾记录列表底部标记“以上是30天的联系人”，但本轮连续多屏只读滚动并保存至 `scroll-17`，仍未观察到 `tv_foot` 或“30天”边界；首版最多声明处理当前已遍历范围，不能把结果描述为清空全部 BOSS 历史。
- `workflow_decisions.subject_type` 已允许 `conversation`，`operation_records` 可用于记录本次清理 operation。
- `chat_shortcut` 工作流已有截图、XML、前台状态和配对证据的本地写法，可复用目录与脱敏摘要约定。

### 2.2 2026-12-08 当前只读观察

- `adb devices -l` 已枚举到设备，序列号不在本文记录；`python -m cli doctor check --format json` 的 ADB、设备、BOSS App 和输入法检查通过；正式数据库 schema 仍报错，本轮未打开或修改正式库。
- 当前前台为 BOSS 主界面 `MainActivity`；消息页处于 `聊天` 页签，当前分类为 `全部`，未切换筛选，未长按行，未打开会话，未发送，未删除。
- 当前列表唯一业务 `RecyclerView` 的约界为 `[0,370][1080,2218]`；页面同时存在父级 `ViewPager` 和列表 `RecyclerView`，实现时应取 `resource-id` 后缀 `recyclerView` 的列表节点，不能把外层 ViewPager 当成独立会话列表。
- 共保存 17 个只读快照（`boss-launch2`、`after-scroll`、`scroll-3` 至 `scroll-17`）。每屏解析到 9-10 个 `long-clickable=true` 的列表节点；首行或末行可能被视口裁切，不能把节点数直接当作完整会话数。
- 当前完整行同时支持 `clickable=true`、`long-clickable=true`。长按语义只证明可能用于选择或管理，**尚不能证明长按菜单中存在删除入口**；本轮没有执行长按。
- 行内已确认资源 ID：`tv_name`、`tv_position`、`tv_time`、`tv_time_v2`、`tv_msg`、`tv_contact_info_container`、`badge_view`、`iv_avatar`、`iv_msg_status`。其中 `tv_time` 在当前版本显示薪资（例如 `25-50K`, `25-50K·15薪`），`tv_time_v2` 才显示会话时间；实现不得继续按旧假设把 `tv_time` 当时间。
- 当前页面同时存在 `tv_title`（全部、新招呼、仅沟通、有交换）和 `tv_filter`（筛选）控件。首版只有在用户明确要求时才能切换筛选；扫描结束必须恢复到运行前的分类和筛选状态。
- 当前观察到会话行和系统通知行都可能带 `long-clickable=true`。系统通知行可能没有 `tv_name`，例如“某企业发布了新职位”；首版必须把无法确认 HR 身份的行归为 `SYSTEM`/`UNKNOWN` 并跳过，不能按行可点击直接删除。
- 17 个快照中观察到的时间显示形状包括 `HH:mm`、`昨天 HH:mm`、`星期一` 至 `星期日`、`M月D日`；未观察到 `今天`、`前天`、`YYYY-MM-DD` 或明确的年-月-日样本。格式集合是当前版本样本，不是平台完整合同。
- 列表时间存在混排现象：在凌晨快照中，`HH:mm` 出现在多条 `昨天 HH:mm` 之间，因此不能把 `HH:mm` 无条件解释为“运行当天”。首版对无法确定日期的 `HH:mm` 采用保守不删除。
- 连续滚动 17 个只读快照并看到 `M月D日` 历史行后，仍未出现 `tv_foot` 或“以上是30天”文本。因此本轮不能声称已到列表底部，也不能把“已遍历范围”扩大为平台全部历史。
- 本轮只读证据保存在本机忽略目录 `data/acceptance/20261208-030601-message-list-readonly/`，包含截图、XML 和 `scroll-*` 快照；这些证据含真实联系人、公司、职位及消息，不进入版本库。

### 2.3 本轮观察对既有设计的影响

- 会话列表解析必须同时支持 `tv_time`（薪资）和 `tv_time_v2`（时间），并以 `tv_time_v2` 为时间候选来源。
- `星期X` 必须先加入时间解析合同；不能把未校验的 `星期X` 直接当 `M月D日`，也不能用当前周序数在无证据时猜测一个可删除日期。
- `HH:mm` 的日期精度不足，首版不用于删除候选；只有带可证明日期的 `昨天 HH:mm`、`星期X`、`M月D日` 等格式才进入保守时间比较。
- 列表可能同时包含 HR、系统通知和未知行；只有身份、类型和时间三者都能重新核验时才进入删除候选。

### 2.4 当前缺口

- B4 `delete_conversation` 动作已合入 main（长按→删除消息→确认框→单击删除→核验），并已由删除批次工作流复用；动作层只经合成回归验证，真实删除未实机验证。
- `ConversationSummary.timestamp` 尚未归一化为 `datetime`，目前只是显示文本。
- 删除菜单、确认框、确认按钮、删除完成反馈和删除后页面已在动作层合成校准，但尚未在真实 BOSS 版本实机删除复核。
- 删除批次工作流与 CLI `--delete` 已离线实现，但真实设备上的筛选应用/恢复、重定位与删除后页面行为尚未观察。
- 当前尚未确认列表底部“30天”边界，因此工作流只能声明本轮已遍历范围，不能声明全量清理。

### 2.4b 2026-12-08 删除批次实施状态

- 已新增 `run_message_cleanup_delete(ctx, actions, *, cleanup_days, operation_id, timeout_s, evidence_root=None, now=None)`：单次采样 now/cutoff；清除运行前已有筛选并核验未筛选（后续流程见 2.4f，已取代本条的已读筛选做法）；批量归位最旧端后单遍向较新方向逐屏遍历（超期 HR 不论 unread 都可删，系统/未知/时间未知/身份不完整或歧义仍跳过）；逐候选唯一重定位并再次确认超期；先 `records.reserve_message_cleanup` 再 `actions.delete_conversation`；`deleted`→`performed` 继续、`not_performed` 停止、`unknown` 停止且不重试、审计失败不派发并停止；结束保持未筛选；证据写 `data/acceptance/<run-id>/`。
- CLI 新增 `--delete`（与 `--dry-run` 互斥、缺省 `mode_required`）：打开既有业务库（`create=False`，`quick_check` + 九表校验），登记 `operation_records`，构建设备运行删除批次，结束后写 `final_status`/`final_reason`；失败分支返回 `database_unavailable`/`audit_failed`/`workflow_setup_failed`/`workflow_failed`。
- 离线合成回归覆盖参数互斥与缺省、已读筛选应用与失败、候选复用、先审计后删除、`not_performed` 停止、`unknown` 停止且不删第二条、重定位跳过、筛选恢复失败、证据相对引用、脱敏输出与退出码；未打开真实设备/库、未读真实 `data/`、未调用 LLM 或网络。
- 真实删除仍未实机验收；列表底部 30 天历史边界仍未证明。

### 2.4c 2026-12-09 实机首跑问题与逐屏定位删除改造

- 实机首跑（用户已授权批量删除全部已读超期 HR 会话）：`cleanup --delete` 在 600 秒预算内扫描到 97 条已读会话、其中 57 条超期；进入删除阶段后，旧实现“先全量扫描、再逐个按扫描身份重新定位”的重定位步骤只读当前视口、不滚动查找，24 个候选全部 `relocated_skipped`，最终 `budget_exhausted`，`deleted=0`，未调用任何删除动作。
- 根因：候选是在跨屏扫描时记录的，删除阶段却只核对当前视口；列表在扫描结束时停在底部或中途，绝大多数候选已不在当前视口，且每个候选还额外做一次全量读取，预算被扫描与无效重定位耗尽。
- 改造为逐屏定位删除：应用并核验“已读”筛选后直接从该视口逐屏向下（不再先上滑到顶，原因见 2.4e）；每屏对“HR + 时间严格早于 cutoff + 身份唯一完整”的行按行顺序执行一次删除（最新 XML 唯一重定位就在当前视口，B4 动作自身再次核验），删除成功后重读当前视口继续（列表位移会把下方行带入视口），本屏没有候选才向下滚一屏；到列表边界或预算耗尽停止。已处理身份集合保证同次运行不重复派发，旧 bounds/行号/XML 一律不复用。
- 预算与耗时：单条删除与单屏读取都只使用剩余预算；不再为每个候选单独全量扫描。按设备每次 XML/截图读取约 1–2 秒、单条删除约 5–7 次读取和 2 次点击估算，单条删除约 10–20 秒。600 秒预算下预计可实际删除约 20–40 条；候选更多时应分批运行，而不是等待单次预算覆盖全部历史。
- 修正 `filter_restore_failed` 误报：恢复后以动作层核验页为准，只有明确仍处于“已读”筛选或筛选状态无法读取时才标记失败；恢复后列表已无筛选即视为成功，即使运行前筛选状态未知也不再误报。
- 离线合成回归改覆盖逐屏主循环：视口内删除后位移继续、跨屏继续、无候选滚屏、边界/无进展停止、unknown 停止且不删第二条、预算耗尽保留已删计数、筛选丢失停止、筛选恢复成功/失败与脱敏输出。真实删除仍未实机验收。

### 2.4d 2026-12-09 监控事件与停止哨兵接入（离线完成）

- dry-run 扫描与正式删除批次均接入 `workflows.monitor`：通过 `monitor.journal_for(operation_id)` 取得运行日志（CLI 分派已由 `dispatch_run` 建立时复用同一日志，避免重复 `run.start/run.end`）。
- 事件：`open_messages`、`filter_apply`、`scan.screen`（`count` 为页序号、`status` 为 `bottom`/`continue`）、`candidate`（`action` 为候选身份短哈希、`status` 为 `expired`/`not_eligible`、`reason` 为候选类别，不含姓名/公司/职位/预览/正文）、`reserve`（`reserved`/`not_authorized`/`failed`）、`delete.start`、`delete.result`（`deleted`/`not_performed`/`unknown`）、`restore_filter`、`summary`，以及独立运行时的 `run.start`/`run.end`。事件字段走 `Journal` 白名单，不含路径或正文。
- 停止哨兵：每条删除派发前检查 `journal.stop_requested()`；命中时不再预留或派发下一条，发 `guard.stop`，批次返回 `status=stopped`、`reason=stop_requested`，已发生删除保留计数且不重试。用户可用 `python -m cli doctor monitor --follow` 观察删除过程，并用 `doctor monitor --stop-request` 在两条删除之间安全停止。
- 事件写入失败被 `_emit` 吞掉，绝不改变删除判定、审计或计数（复用 monitor 的吞错语义）。
- 离线回归新增 4 个用例：候选级事件 `candidate`→`reserve`→`delete.start`→`delete.result` 顺序与脱敏、`unknown` 停止仍写 `delete.result`、停止哨兵在两条删除之间命中后第二条不派发且发 `guard.stop`、`Journal.emit` 抛错不改变删除结果；测试把 `default_monitor_root` 隔离到临时目录。全量 `python -m unittest discover -s tests -v` 347 项通过。本轮未操作真实手机、未连接真实库、未使用真实素材；真实删除仍未实机验收。

### 2.4e 2026-12-09 取消删除批次上滑到顶（平台行为校准，已被 2.4f 取代）

- 实机确认“已读”筛选的两条平台行为：应用“已读”后列表位于顶部且顶部筛选按钮显示 `tv_filter=取消筛选`；向下滚动保持筛选，但向上滚动会清除筛选（`tv_filter` 变回“筛选”）。
- 旧删除批次在应用筛选后先 `_scroll_to_top` 上滑，必然清除筛选并报 `filter_lost`，导致 0 删除。现改为应用并核验“已读”筛选后不再上滑，直接以该视口为唯一起点逐屏向下删除；每屏仍校验 `_read_filter_active`（`filter_active is True` 且 `filter_source=read`），下滑后筛选丢失立即 `filter_lost` 停止。
- 顶部证据：删除批次不再有上行阶段，`top_proven` 只在起始页自带 B3 显式 `top_reached is True` 时成立；否则 `scan_complete=False`、`scan_reason=top_not_verified`（新值，与 dry-run 上滑未到顶的 `top_not_reached` 区分），不得把 `top_not_verified` 报告为 `complete`。
- 预算/停止/审计/哨兵/恢复筛选合同不变；selector 仍按唯一身份重新定位。离线回归新增“删除模式不调用向上滚动、起始页即 `read`、向下继续删除、下滑筛选丢失停止、无顶部标记 `top_not_verified`、显式顶部标记仍 `complete`”用例。真实删除仍未实机验收。

### 2.4f 2026-12-09 改为清除既有筛选、快速归位最旧端、单遍删除（离线完成，未实机）

- 用户最新明确决定：若 `tv_filter=取消筛选` 表示现有筛选已激活，先单击一次并核验恢复为无筛选的 `tv_filter=筛选`；不再应用“已读”筛选，也不恢复运行前筛选（批次结束保持未筛选）。`filter_active=False` 时零过滤点击；`None`/歧义/取消后无法核验时停止、零删除。`filter_applied` 固定 False，monitor `filter_apply` 发 `status=not_required, reason=clear_existing_only`。
- 快速归位：B3 `scroll_conversations` 新增有界 `swipe_count`（默认 1，只接受 1–4 整数），工作流每批 4 次 `down` 手势后只读一个最终视口；只有显式 `bottom_reached=True`（如列表底部“以上是30天内的联系人”页脚）才证明到达 BOSS 当前可加载列表最旧端，视口无进展又无底部标记时报 `oldest_boundary_unverified`、零删除。该页脚只证明约 30 天可见历史边界，不证明更早历史已扫描。实机校准（2026-12-09）：BOSS 会话列表 `down` 手势向较旧内容滚动、`up` 向较新内容滚动，故归位最旧端用 `down`、单遍向新用 `up`；此前实现把两者写反，2026-12-09 实机 `oldest_boundary_unverified`（deleted=0）即由此触发，已修正并改写合成方向断言。
- 单遍删除：从已证明最旧端按行顺序分类，删除后重读当前视口继续本屏；本屏无候选才 `up` 一屏向较新方向，要求相邻视口重叠（断档 `viewport_gap` 即停，不跳屏）；显式 `top_reached=True` 才算完整，无显式最新端标记报 `top_not_verified`（已删计数保留、结果 partial）。
- 未读策略：用户明确覆盖此前决定，严格超期且身份完整的 HR 会话不论 `unread=True/False/None` 都可删；实现只在正式删除路径忽略 unread 标志（`_classify_delete_candidate`），dry-run 仍按 `pending_unread`/`unread_unknown` 统计，不改写原始 unread 事实。
- 离线合成回归覆盖：无筛选零点击、一次取消并核验、READ 应用次数 0、未知/取消失败零删除、批量归位直达底部后单遍向新、未证底部零删除、逐条删除重读不跳屏、未读超期删除、近期/未知时间/系统/身份不完整或歧义保留、gap/顶部未证/预算/stop/unknown/审计合同。`tests.test_boss_messages` 68 方法、全量 412 项通过。真实删除仍未实机验收，须由协调端另行安排实机操作。

### 2.4g 2026-12-09 实机方向校准与长按重投（实机进行中）

- 实机 `cleanup --delete`（live7）在归位阶段即 `oldest_boundary_unverified`、deleted=0：排查确认 BOSS 会话列表 `down` 手势向较旧、`up` 向较新（与 dry-run 的 `_scroll_to_bottom` 一致），而正式删除此前把“归位最旧端”写成 `up`、“向新删除”写成 `down`，两者方向写反。已改为 `seek_oldest` 用 `down`、`_delete_by_screen` 用 `up`，同步改正合成方向断言与 AGENTS/docs；全量 412 项通过，提交 `b94f62d`。
- 修正后实机（live8）成功归位到列表底部页脚“以上是30天内的联系人”，识别到 6 条超期 HR 候选并进入 `reserve → delete.start`，但 `delete.result=not_performed/menu_unavailable`：长按后页面 XML 与长按前完全一致，菜单未弹出。手动在同一行（540,507）长按约 850ms 后菜单正常显示“置顶消息/删除消息”，证明目标行与坐标正确，失败是 MIUI 偶发丢弃注入的长按。
- 最小修正：B4 `delete_conversation` 在“页面仍为 `MESSAGES` 且当前 XML 完全没有置顶/删除项（无副作用）”时，按同一行矩形重按一次，最多两次（`MENU_OPEN_ATTEMPTS=2`）；菜单已出现但缺项/几何不符/歧义或页面已变化时不重按。删除点击与确认点击仍各至多一次。新增合成回归 `test_long_press_dropped_retries_once_then_deletes`；`tests.test_boss_cleanup` 32 方法、全量 413 项通过。
- 实机 live9：长按重试后菜单正常弹出、点击“删除消息”进入“温馨提示”确认框，但返回 `buttons_mismatch`、deleted=0。现场 XML 显示 `cl_container`（[96,964][984,1161]）只包标题+正文，取消/删除在下方独立的 `btn_container_view`/`ll_buttons`（[96,1227][984,1392]），而旧判据要求按钮必须在 `cl_container` 内。已把确认框解析改为：全页取唯一 `ll_buttons`，要求唯一取消/删除都在其内且整页无第二组候选；标题/正文在 `cl_container` 内；按钮栏在容器内或紧邻其下方（水平投影相交、纵向间距 0–300px）；外框取容器与按钮栏并集并禁止全屏。原“按钮在容器内”的旧布局仍兼容。新增实机布局回归 `test_proprietary_confirmation_buttons_below_container_deletes`；`tests.test_boss_cleanup` 33 方法、全量 414 项通过。
- 上述方向与长按均为实机校准驱动；真实删除是否最终成功（整会话消失、邻近锚点仍在、业务库审计）仍以随后的实机批次结果为准，未成功前不宣称清理工作流实机通过。
- 实机 live10（`message-cleanup-4c49da9545ad43d4a4d8f14f89cf2fbe`，`--max-seconds 1200`）：上述方向、长按重试、按钮栏兼容三处修正生效后，从列表最旧端起逐屏真实删除，**成功 `deleted=52`**（每条 `delete.result=deleted`，目标行消失且邻近锚点仍在，逐条先 `reserve` 后删除并落 `performed`），中途 1 条系统订阅账号 `unsupported_kind` 跳过；第 53 条删除后核验时 20 分钟总预算耗尽，返回 `unknown`（`timeout`，已点删除一次、未重试），整批随之停止，`reason=timeout`、`scan_complete=false`。业务库 `workflow_decisions` 对账：`performed=52`+`unknown=1`，`integrity_check=ok`，operation 终态 `stopped/timeout`；筛选全程未应用、结束保持未筛选；设备现场无残留对话框/菜单。结论：B4 删除动作与逐屏删除链路已实机走通并完成 52 条真实删除；单批因预算未完成全量扫描、仍有 1 条 unknown 待下次新批次重新评估，30 天页脚之外的历史仍不可证。

### 2.5 2026-12-08 安全 dry-run 实施状态

- `MESSAGE_CLEANUP_DAYS` 已加入 `.env.example`、`Settings` 和配置校验，默认 `7`，只接受正整数且只读取 `.env`。
- B3 列表时间解析已识别 `星期X` 文本；`ConversationSummary.timestamp_text` 仍保留平台显示原文，由 `workflows/boss/message_cleanup.py` 的纯函数转换为保守上界，不把显示文本伪造成已确认的 `datetime`。
- 已实现 `parse_conversation_time`、`cleanup_cutoff`、`is_cleanup_eligible`、`cleanup_identity`、`classify_cleanup_candidate` 和 `run_message_cleanup`。单次运行只采样一次上海时间 `now` 和 cutoff，保留期为严格 N 个 24 小时；日期精度使用当天 `23:59:59` 上界，裸 `HH:mm` 为 `timestamp_unknown`。
- dry-run 分页只调用现有 `open_messages`、`read_conversation_list` 和 `scroll_conversations`；按公司+联系人或联系人+列表预览哈希跨屏去重，重复或无重叠证据的身份冲突保守归为 `identity_ambiguous`。不打开会话、不切换筛选、不执行筛选恢复。
- 候选状态区分 `unsupported_kind`、`timestamp_unknown`、`too_recent`、`identity_incomplete`、`identity_ambiguous`、`unread_unknown`、`pending_unread` 和 `eligible`；只有明确已读 HR 且其他证据完整时才为 `eligible`，dry-run 中仍不删除。
- CLI `python -m cli workflow cleanup --serial SERIAL --dry-run` 输出单行脱敏 JSON；`--delete` 另行执行删除批次（见 2.4b），二者互斥、缺省 `mode_required`。
- 当前 `scan_complete=True` 要求向下遍历得到明确底部证据且筛选保持未启用；预算耗尽、内容不再变化或筛选状态无法证明时为 `False`。重复视口和未观察到的底部 30 天边界仍使全量历史覆盖不可宣称。
- 离线回归覆盖配置、时间、身份、候选优先级、分页去重、脱敏结果、CLI 参数/路由及非 dry-run 零动作；本阶段未操作手机、未读取真实 `data/`、未写正式数据库、未调用 LLM 或网络。

## 三、候选语义与身份稳定规则

### 3.1 时间基准

首版建议使用**会话列表行显示的最新活动时间**作为时间基准，不使用以下替代事实：

- 不使用本机数据库 `last_inbound_at` / `last_outbound_at` 代替平台列表时间。
- 不使用会话创建时间代替最后活动时间。
- 不使用预览正文中的日期、面试日期或职位日期。
- 不使用旧列表行号、旧坐标或当前视口中的相对顺序。

理由：用户要清理的是消息列表中的会话，列表显示时间最接近用户看到的“最后活动时间”；本机库可能缺采、延迟或只保存部分消息。

### 3.2 保留期

配置值 `MESSAGE_CLEANUP_DAYS=N` 表示“只删除最新可见活动时间严格早于 N 天前”的会话。

- `3`：保留最近 3 天。
- `7`：保留最近 7 天。
- 默认值：`7`。
- 必须为正整数；`0`、负数、小数、布尔文本、空值、带单位的文本均报配置错误。
- 不增加 `MESSAGE_CLEANUP_ENABLED`、额外确认令牌或隐藏开关。当前 CLI 明确要求 `--dry-run` 才执行只读扫描；省略时在设备副作用前返回 `deletion_not_calibrated`，而不是隐式删除或隐式降级。

实际比较使用 `Asia/Shanghai` 时区的一次运行快照 `now`。为避免午夜跨越和重复运行差异，整次运行只采样一次 `now`，不逐条重新取当前时间。

### 3.3 严格早于截止时间

定义：

```text
cutoff = now - timedelta(days=MESSAGE_CLEANUP_DAYS)
```

只有能证明会话时间 `t < cutoff` 时才进入候选。时间精度不足时采用保守判断：

| 显示文本 | 解释 | 删除判断 |
|---|---|---|
| `HH:mm` | 日期不明确；当前实机可见其与 `昨天 HH:mm` 混排 | 不删除，计入 `timestamp_unknown` |
| `刚刚` | 运行当天当前时间附近 | 不删除 |
| `今天` | 运行当天，日期精度 | 不删除；不能证明早于 cutoff |
| `昨天 HH:mm` | 运行日前一天的具体时分 | 以该具体时间判断，只有严格早于 cutoff 才删除 |
| `星期X` | 运行日前最近一个该星期日期；若与运行日同星期，则按运行日该日期的末尾上界 | 使用该日 23:59:59 作为最晚可能时间上界，只有上界仍早于 cutoff 才删除 |
| `昨天` | 运行日前一天，日期精度 | 使用该日 23:59:59 作为最晚可能时间上界，只有上界仍早于 cutoff 才删除 |
| `前天` | 运行日前两天，日期精度 | 同上 |
| `M月D日` | 最近一个不晚于运行日的该月日 | 使用该日 23:59:59 作为最晚可能时间上界 |
| `YYYY-MM-DD` | 明确日期，日期精度 | 使用该日 23:59:59 作为最晚可能时间上界 |
| 无法解析、冲突或多义 | 未知 | 不删除，计入 `timestamp_unknown` |

“日期精度时使用当天最晚时间上界”意味着截止日与显示日期落在同一天时不会删除。例如运行日为 12 月 7 日 14:00、保留 7 天，cutoff 为 11 月 30 日 14:00：

- 显示 `11月30日`：只能证明时间在 11 月 30 日，无法证明早于 cutoff，不删除。
- 显示 `11月29日`：当天 23:59:59 已早于 cutoff，可删除。
- 显示 `12月1日`：不删除。

如果以后 BOSS 新增 `YYYY年M月D日`、其他相对周或月份文本，必须新增解析分支和测试，不能按旧正则静默降级。

### 3.4 身份条件

删除目标必须通过当前最新列表重新定位并满足：

1. 有公司时使用公司+联系人，裁剪并合并身份字段的连续空白。
2. 没有公司时使用联系人+`message_id`；`message_id` 为列表 `tv_msg` 预览原文的 SHA-256（UTF-8），缺预览时不生成替代身份。
3. 两个以上行匹配相同身份，或任一匹配行标记为身份歧义时，不删除。
4. 只有联系人姓名、只有相同头像、只有旧行号或旧坐标，不足以作为删除身份。
5. 删除前重新读取最新 XML，不复用扫描阶段的旧 bounds。

候选审计键由上述统一身份派生；职位不参与身份，预览仅以哈希参与无公司身份，不将正文写入审计或监控。

### 3.5 会话类型和未读状态

已确认首版只处理能够明确识别为 `HR` 的会话；`SYSTEM` 和 `UNKNOWN` 一律记为 `unsupported_kind` 并跳过。

最后活动时间严格超过保留期的 HR 会话属于清理范围。用户已于 2026-12-09 明确覆盖此前决定：严格超期 HR 不论 unread 标志如何都删除；未读指求职者自己尚未阅读的消息，但不再因此保留超期会话。列表预览中的「送达」「已读」反映对方对我方消息的接收或阅读状态。

- dry-run 仍保留原始 unread-aware 分类：`unread is True` 记为 `pending_unread`，`unread is None` 记为 `unread_unknown`，`unread is False` 才可能进入 `eligible`。
- 正式删除只走删除分类：时间、类型、身份均可证明时，`unread` 的 True、False、None 都进入 `eligible`；原始 unread 事实不被改写存档。
- 删除阶段按最新列表再次核对时间、类型与身份唯一性。

## 四、配置设计

已实现：

```env
# 消息清理保留天数；正整数。只删除严格早于该天数的可确认 HR 会话。
MESSAGE_CLEANUP_DAYS=7
```

已同步修改 `config/settings.py`、`.env.example`、`config/AGENTS.md`、根 `AGENTS.md`、相关模块索引和 `tests/test_config.py`。`DEFAULTS["MESSAGE_CLEANUP_DAYS"] = "7"`，`Settings.message_cleanup_days` 为整数，`load_settings()` 使用正整数校验。

不读取系统环境变量，不接受 CLI 覆盖天数；首版只使用 `.env`，避免同一次运行出现两个事实来源。若将来需要临时覆盖，应单独定义优先级。

## 五、时间解析与候选判定合同

纯函数和工作流入口位于 `workflows/boss/message_cleanup.py`，可完全离线测试：

```python
@dataclass(frozen=True)
class ConversationTime:
    """保存从列表显示文本推导出的保守上界和可审计精度。"""
    upper_bound: datetime | None
    precision: str
    evidence: str


def parse_conversation_time(
    text: str | None, *, now: datetime | None = None
) -> ConversationTime:
    """把 BOSS 会话列表时间文本转换为保守上界；无法证明时上界为 None。"""


def cleanup_cutoff(now: datetime, days: int) -> datetime:
    """按 Asia/Shanghai 的严格 N 个 24 小时计算截止时间。"""


def cleanup_identity(summary: ConversationSummary) -> tuple[str, ...] | None:
    """按公司+联系人返回身份；无公司时使用联系人+列表预览哈希。"""


def classify_cleanup_candidate(
    summary: ConversationSummary,
    *,
    now: datetime,
    cutoff: datetime,
    identity_ambiguous: bool = False,
) -> str:
    """按固定优先级返回候选状态；任何证据缺口都不落入 eligible。"""
```

候选状态为：

- `eligible`
- `too_recent`
- `timestamp_unknown`
- `identity_incomplete`
- `identity_ambiguous`
- `unsupported_kind`
- `pending_unread`
- `unread_unknown`

dry-run 结果中的 `not_performed` 等于 `eligible`，表示这些会话本阶段只会被报告为候选，不会派发删除；`deleted` 与 `unknown` 固定为 0。不要把预览正文、联系人姓名或公司写进 CLI 日志。数据库审计和 B4 动作结果中的 `target_changed` / `not_performed` / `unknown` 属于未来删除阶段，当前尚未实现。

## 六、第二层 B4 删除动作合同（未来阶段，尚未实现）

### 6.1 实施前置校准

B4 正式编码前，需要对用户批准的测试会话做一次只读或最小副作用校准，确认：

1. 消息列表行是长按出现菜单，还是有明确的“管理/更多/删除”入口。
2. 删除菜单中目标身份如何显示。
3. 确认弹窗的标题、说明、取消和确认控件资源 ID/标签。
4. 确认后是否直接回到列表、出现进度提示或跳转其他页面。
5. 删除后同筛选、同附近范围的列表如何变化。
6. 用获批的超期 HR 会话校准删除入口；不合格候选仅验证跳过。

校准前不得在业务层用零距离 `swipe` 冒充长按，也不得直接拼接 ADB 命令。如果确实需要长按，先按设备层扩展流程增加明确的 `long_press(x, y, duration_ms)`，补齐其副作用语义、trace、超时和实机验证。

### 6.2 模块和接口

建议新增：

```text
actions/boss/cleanup.py
```

动作接口：

```python
def delete_conversation(
    actions: BossActions,
    ref: ConversationRef,
    *,
    deadline: float,
    operation_id: str,
) -> DeleteConversationResult:
    """在当前消息列表按最新 XML 唯一重定位目标并执行一次删除。"""
```

Facade：

```python
BossActions.delete_conversation(ref, *, timeout_s) -> DeleteConversationResult
```

结果至少包含：

```python
@dataclass(frozen=True)
class DeleteConversationResult:
    """记录一次会话删除的确认次数、页面状态和配对证据。"""
    status: str                       # deleted | not_performed | unknown
    reason: str | None
    target_key: str
    page_before: PageState
    page_after: PageState | None
    before: RecoveryEvidence | None
    menu: RecoveryEvidence | None
    confirmation: RecoveryEvidence | None
    after: RecoveryEvidence | None
    confirm_clicks: int               # 只允许 0 或 1
    effect_may_have_occurred: bool
```

### 6.3 动作步骤

1. 读取最新前台和 UI，要求当前页为消息列表且筛选模式符合工作流预期。
2. 在最新 XML 中按 `ConversationRef` 重新定位目标；目标不存在、多个匹配或身份字段不足时零点击返回 `not_performed`。
3. 保存删除前列表截图/XML/前台状态和脱敏身份摘要。
4. 按校准后的入口打开删除菜单；每步重新读取页面，不盲目重试。
5. 核对菜单确实对应当前目标；菜单目标是其他会话时零确认返回。
6. 保存菜单和确认框证据。
7. 确认框只允许点击一次明确删除/确认控件；取消、关闭、返回或语义不明时零确认返回。
8. 确认点击后重新读取页面、XML、截图和前台。
9. 在相同筛选、有足够重叠锚点的列表视口中证明目标已消失；同时至少保留一个删除前邻近会话作为锚点。若列表回到顶部、筛选变化、滚动跳变或没有重叠锚点，不能仅凭“当前屏幕看不到”判定成功。
10. 结果：
    - 证明目标移除且页面稳定：`deleted`
    - 确认点击前终止或确认控件没有派发：`not_performed`
    - 确认点击后 timeout、断连、页面变化无法解释、目标仍然存在但状态异常、没有重叠锚点：`unknown`，`effect_may_have_occurred=True`

动作层不判断“是否超过天数”，不查数据库，不调用 LLM，不写业务记录。时间候选由工作流决定，身份和副作用由动作层再次核验。

## 七、第三层工作流合同

只读 dry-run 子集 `run_message_cleanup(actions, *, deletion_days, dry_run, operation_id, timeout_s, now=None)` 只使用 B3 列表读取/滚动，单次采样 `now`，按保守候选规则输出脱敏计数，不写数据库、不保存证据、不执行删除或筛选恢复。

正式删除批次 `run_message_cleanup_delete(ctx, actions, *, cleanup_days, operation_id, timeout_s, evidence_root=None, now=None)` 已按 7.2–7.5 的流程离线实现（清除既有筛选、快速归位最旧端、单遍向新逐屏定位、先审计后删除、unknown 停止、删除后核验、结束保持未筛选、证据落盘）；真实删除仍未实机验收，不得据此宣称删除合同已通过。以下 7.1–7.5 为设计合同，删除批次实现与之对应；扫描只读的 dry-run 与删除批次采用不同的遍历方式（见 7.3）。

### 7.1 模块和入口

建议新增：

```text
workflows/boss/message_cleanup.py
```

入口：

```python
def run_message_cleanup(
    connection: sqlite3.Connection,
    *,
    ctx: RunContext,
    actions: BossActions,
    settings: Settings,
    evidence_dir: str | Path,
    max_seconds: float = 600,
) -> dict[str, Any]:
    """按配置保留天数扫描并删除可确认超期的 BOSS 会话。"""
```

首版使用普通同步 Python 顺序编排，不引入 LangGraph。清理是单线程、有限步骤、破坏性动作，简单控制流比图运行时更便于审计。

### 7.2 主流程

```mermaid
flowchart TD
    A([开始]) --> B[读取配置并绑定设备]
    B --> C[导航到消息列表并读取筛选状态]
    C --> D[清除已有筛选并核验未筛选]
    D --> S{批量上滑归位最旧端}
    S -- 显式底部标记 --> E[以最旧端视口为起点]
    S -- 未证明/无进展/预算耗尽 --> R[零删除停止]
    E --> F[分类当前视口行]
    F --> G{本屏仍有未处理候选?}
    G -- 是 --> H[审计预留]
    H --> I[调用 delete_conversation]
    I --> J{结果}
    J -- deleted --> K[重读当前视口，继续本屏]
    K --> F
    J -- not_performed/unknown/audit_failed --> R2[停止整批]
    G -- 否 --> L{显式顶部标记?}
    L -- 是 --> M[按边界证据收尾，保持未筛选]
    L -- 否 --> N{预算耗尽或断档?}
    N -- 是 --> M
    N -- 否 --> O[向较新方向滚一屏，要求重叠]
    O --> F
```

dry-run 仍按原有只读分页规则遍历并在结束时输出计数；删除批次按下面的逐屏定位规则执行。

### 7.3 扫描与逐屏定位规则

- 先确认当前页是 BOSS 消息列表，并处理运行前筛选：已激活筛选时单击唯一“取消筛选”并核验 `filter_active is False`，未激活不点击、状态未知停止；此后不应用任何读/未读筛选，`filter_applied` 固定 False。
- dry-run 每屏读取当前可见会话，使用内容签名、重叠身份和边界证据跨屏遍历；只处理实际读取到的行，不能把数据库记录补成“列表中存在”。
- 删除批次不先做全量扫描再回头找：每批至多 4 次 `down` 手势批量归位（BOSS 列表 `down` 向较旧），只读最终视口，只有显式底部标记证明最旧端（归位页不分类）；随后从最旧端单遍向较新方向逐屏处理，每屏对“HR + 时间严格早于 cutoff + 身份唯一完整”的行按行顺序执行一次删除（unread 不阻断；最新 XML 唯一重定位就在当前视口，B4 动作自身再次核验唯一性和身份）。相邻视口必须重叠，断档即停。
- 删除成功后重读当前视口继续处理本屏：列表位移会把下方行带入视口，因此不得复用删除前的 bounds、行号或 XML；只有本屏已无未处理候选时才向下滚一屏。
- 使用已处理身份集合避免同次运行重复派发；同一屏内同一身份出现两行时记 `identity_ambiguous` 并跳过，不猜测目标。
- 到达显式顶部标记且无断档时才记录 `scan_complete=True`（仍只限 BOSS 当前约 30 天可见范围）；归位未证明、无显式顶部标记、预算耗尽、断档或筛选状态异常时不宣称完整覆盖，结果必须报告 `scan_complete=False` 与对应 `scan_reason`。
- 任何 `unknown` 立即结束整批删除；不得继续删除下一会话。`not_performed` 与审计失败同样停止。

### 7.4 删除前复核

对每个候选执行：

1. 重新读取最新列表/XML/截图。
2. 重新定位唯一目标。
3. 读取该行最新可见时间，确认仍然可证明早于同一运行快照的 cutoff。
4. 再次确认类型与身份唯一性（unread 标志不再阻断删除）。
5. 先将待执行决定持久化；数据库写入失败时不得派发删除。
6. 调用 B4 动作并只记录一次确认点击。
7. 将结果回写决定；成功后保留本机历史，只更新清理审计。

### 7.5 筛选清除与保持未筛选

- 记录运行前筛选状态：未激活不点击；已激活单击唯一“取消筛选”并核验恢复未筛选；未知/歧义或取消失败停止、零删除。
- 批次运行中不应用任何读/未读筛选，`filter_applied` 固定 False；monitor `filter_apply` 成功时发 `status=not_required, reason=clear_existing_only`，不谎报已应用。
- 批次结束保持未筛选，不恢复运行前被清除的筛选；清除失败才标记 `filter_restore_failed`。
- 运行中任一视口筛选被重新激活（`filter_active`）或状态未知（`filter_unknown`）立即停止，已发生的删除事实保留在计数中。

## 八、CLI 合同

当前入口：

```powershell
python -m cli workflow cleanup --serial SERIAL --dry-run [--max-seconds N]
python -m cli workflow cleanup --serial SERIAL --delete [--max-seconds N]
```

`--dry-run` 与 `--delete` 必须显式且互斥：两者同时给出返回 `reason=dry_run_delete_conflict`；都不给返回 `reason=mode_required`。二者都在加载 `Settings`、创建 trace/设备或调用任何动作前完成参数校验。`serial` 必须非空，`--max-seconds` 必须为正整数；`--db`、`--manual`、`--action`、其他工作流的授权参数和 `--evidence-dir` 明确拒绝。`--delete` 是唯一会产生删除副作用的模式；`--delete` 用于其他工作流时返回 `delete_unsupported`。

成功 dry-run 输出示例（全部为合成计数）：

```json
{
  "workflow": "message_cleanup",
  "operation_id": "message-cleanup-...",
  "status": "completed",
  "reason": null,
  "dry_run": true,
  "cleanup_days": 7,
  "scan_complete": false,
  "scanned_conversations": 12,
  "eligible_conversations": 2,
  "deleted": 0,
  "skipped_recent": 9,
  "skipped_timestamp_unknown": 0,
  "skipped_identity_incomplete": 0,
  "skipped_identity_ambiguous": 0,
  "skipped_unsupported_kind": 1,
  "pending_unread": 0,
  "unread_unknown": 0,
  "not_performed": 2,
  "unknown": 0,
  "filter_active": false,
  "final_page": "messages"
}
```

成功删除批次输出示例（全部为合成计数）：

```json
{
  "workflow": "message_cleanup",
  "operation_id": "message-cleanup-...",
  "status": "completed",
  "reason": null,
  "dry_run": false,
  "cleanup_days": 7,
  "filter_applied": false,
  "scan_complete": true,
  "scan_reason": "complete",
  "scanned_conversations": 9,
  "eligible_conversations": 2,
  "deleted": 2,
  "skipped_recent": 5,
  "skipped_timestamp_unknown": 0,
  "skipped_identity_incomplete": 0,
  "skipped_identity_ambiguous": 0,
  "skipped_unsupported_kind": 2,
  "pending_unread": 0,
  "unread_unknown": 0,
  "relocated_skipped": 0,
  "not_performed": 0,
  "unknown": 0,
  "audit_failed": 0,
  "filter_restore_failed": false,
  "final_page": "messages",
  "evidence_ref": "20261208-120000-1234abcd/0123456789abcdef"
}
```

约束：

- 输出始终为单行 JSON，不输出聊天正文、联系人姓名、公司、职位、控件标签、截图/XML、证据绝对路径或数据库真实路径；`evidence_ref` 只给相对引用。
- dry-run 不保存证据目录，因此不返回 `evidence_ref`；`deleted` 固定为 0，`not_performed` 表示 dry-run 中满足候选条件但未删除的数量。
- 删除批次：`deleted` 为回写 `performed` 的唯一成功数；`not_performed`/`unknown` 为触发停止的对应结果（各最多 1，随即停止整批）；`audit_failed>0` 表示审计失败后未继续派发；`filter_applied` 固定 False（只清除筛选、从不应用），`filter_restore_failed=True` 表示运行前筛选清除失败、列表未能核验为未筛选；`relocated_skipped` 在逐屏定位删除下保留为固定 `0`（不再有“扫描后重定位失败”阶段）。
- `scan_complete=False` 表示预算耗尽、列表不再变化、筛选无法证明或底部边界不足；不能把 `eligible_conversations` 描述为完整历史中的全部超期会话。
- 退出码：`0` 表示按合同完成（dry-run 扫描完成，或删除批次 `status=completed`）；`2` 表示参数或配置错误；`1` 表示动作 `unknown`、审计失败、导航异常或删除批次非 `completed`（如 `stopped`/`partial`/`failed`）。

## 八之二、有删除副作用的工作流（已离线实现，未实机验收）

`run_message_cleanup_delete(ctx, actions, *, cleanup_days, operation_id, timeout_s, evidence_root=None, now=None)` 与 `run_message_cleanup` 并列，流程：

1. 单次采样上海时间 `now` 与 `cutoff=now-N天`。
2. `open_messages` 打开消息列表，读取并记录运行前筛选状态（`filter_active`）。
3. 清除已有筛选：已激活时以 B3 `restore_conversation_filter(original_active=False)` 单击唯一“取消筛选”并核验 `filter_active is False`，未激活零点击，`None` 停止并报告 `filter_unknown`；取消失败零删除。`filter_applied` 固定 False，不调用 `set_conversation_filter`。
4. 每批至多 4 次 `down` 手势批量归位（B3 `swipe_count=4`，批次间只读最终视口，不分类），只有显式 `bottom_reached=True` 才证明到达最旧端；视口无进展又无底部标记报 `oldest_boundary_unverified`、零删除。底部页脚只证明约 30 天可见边界。
5. 从最旧端单遍向较新方向逐屏遍历；每屏用删除分类判定（`ignore_unread`，不改写原始 unread 事实），SYSTEM/UNKNOWN/时间未知/身份不完整或歧义仍跳过并计数，同一屏同一身份两行记 `identity_ambiguous`。每屏按行顺序取第一个未处理的 `eligible` 候选：当前视口就是最新 XML，唯一重定位与严格超期在这里再次确认；已处理身份集合防止同次运行重复派发，旧 bounds/行号/XML 不复用。
6. 先 `records.reserve_message_cleanup` 按本次运行去重预留并落库，成功取得执行权后才调用一次 `actions.delete_conversation`；预留/回写异常视为 `audit_failed`，不派发删除并停止。
7. 结果：`deleted`→`record_message_cleanup_result("performed")`、计数 +1，并重读当前视口继续本屏（不滚动，避免跳过被位移带入的行）；`not_performed`→记录并停止整批；`unknown`→记录 unknown、保存现场、立即停止整批且不重试。本屏无候选才向新方向滚一屏并要求相邻视口重叠（断档即停）；显式顶部标记才完整，无标记报 `top_not_verified`，预算耗尽按阶段保留计数。
8. 批次结束保持未筛选，不恢复运行前筛选；清除失败才标 `filter_restore_failed`。
9. 证据写入忽略目录 `data/acceptance/<run-id>/<target-key>/`：对每个实际进入删除的候选保存 `before/menu/confirmation/after` 截图、XML 与前台，另写 `manifest.json`；stdout 只给脱敏计数与相对 `evidence_ref`。
10. 预算：单屏读取、向下滚动和单条删除都只使用剩余预算；不再为每个候选单独做一次全列表扫描。单条删除预计约 10–20 秒，600 秒预算通常可删除约 20–40 条，超过时应分批运行。

`subject_key` 为扫描身份键的 `|` 连接串（公司+联系人或联系人+列表预览哈希）；去重范围限定单次 operation。删除批次打开既有业务库（`create=False`）并登记 `operation_records`，结束后写 `final_status`/`final_reason`。

## 九、持久化与审计

删除批次使用现有九表，不新增表：

- `operation_records`：`workflow_id='message_cleanup'`、`platform='boss'`，记录开始与结束终态；写入失败视为审计失败，不派发删除。
- `workflow_decisions`：`decision_type='message_cleanup'`、`subject_type='conversation'`、`subject_key` 为扫描身份键；`decision_value` 只含天数、cutoff、时区、身份类别等脱敏字段；`action_result` 取 `performed`/`not_performed`/`unknown`，`action_taken` 在非 `not_performed` 时为 1。
- 不写入 `hr_conversations`/`hr_messages`，不把手机端删除伪造成本机消息删除；原始截图/XML 只留 `data/acceptance/` 忽略目录。
    - `timestamp_text_kind`（不要保存原始聊天正文）
    - `precision`
    - `target_fingerprint`
    - `scan_complete`
    - `action_status`
    - `evidence_ref`
- 可选使用 `page_snapshots` 仅记录本地证据引用；原始截图/XML留在 `data/acceptance/` 忽略目录。
- 不新增清理业务表。
- 不写入 `hr_messages` 的删除标记来假装手机端删除；本机历史保持原样，另用 `workflow_decisions` 记录手机端清理结果。

### 9.2 幂等和重放

现有 `graph_action` 的长期同主体去重不适合清理：一个会话以后可能因新消息重新出现，同一个主体未来可能需要新的删除操作。

因此：

- 每次显式 CLI 运行创建新的根 operation。
- 本次运行内按 `operation_id + subject_key` 防止同一候选重复派发。
- 不把 `graph_action` 的“永久已执行”状态当作清理授权。
- 删除结果 `unknown` 后不得自动重放同一确认点击，也不得在同次运行继续删下一条。
- 用户下一次显式运行时会重新读取手机现状；不得仅凭历史决定记录直接删除。

## 十、证据、隐私和失败停止

dry-run 不保存截图、XML 或证据目录；删除批次对每个实际进入删除的候选（`evidence_root` 非空时）在忽略目录保存：

```text
data/acceptance/<run-id>/
  manifest.json
  <target-key>/
    before-ui.xml
    before-screen.png
    before-foreground.json
    menu-ui.xml
    menu-screen.png
    menu-foreground.json
    confirmation-ui.xml
    confirmation-screen.png
    confirmation-foreground.json
    after-ui.xml
    after-screen.png
    after-foreground.json
```

只保存本机，不提交真实会话、联系人、公司、截图或 XML。证据摘要不包含正文；正常 stdout 不返回姓名和绝对路径，只给相对 `evidence_ref=<run-id>/<target-key>`。

立即停止整批删除的条件（均已实现）：

- 页面不再是消息列表或聊天页意外被打开。
- 目标身份不唯一或确认框目标与候选不匹配（B4 动作返回 `not_performed`）。
- 筛选状态异常：运行中任一视口筛选被重新激活（`filter_active`）或状态未知（`filter_unknown`），则停止整批、不再删除后续会话（已删除的保留计数）；归位阶段未显式证明底部（`oldest_boundary_unverified`）则零删除。
- 滚动没有重叠锚点，无法证明当前列表是同一范围（`scan_complete=False`，仍按逐屏规则处理当前视口）。
- 确认框出现多个删除候选或多个确认控件（B4 动作 `not_performed`）。
- 确认点击后 timeout、断连、页面未知或目标仍然存在但状态无法解释（B4 动作 `unknown`）。
- 审计写入失败（`audit_failed`，不派发后续删除）。
- 任何 `unknown` 结果。

## 十一、离线测试与当前验证结果

离线测试使用合成会话、合成 XML/mock 动作和临时配置，不访问真实手机、正式数据库或 `data/` 的真实内容。当前已覆盖：

- 配置：默认 `7`、合法正整数、`0`/负数/小数/布尔文本/空值/带单位文本拒绝、系统环境变量被忽略。
- 时间：`刚刚`、`今天`、`昨天`、`前天`、`HH:mm` 未知、带时分相对日期、`星期X`/`周X`、`M月D日`、跨年推断、`YYYY-MM-DD`、未来/非法日期、固定 `Asia/Shanghai`。
- 截止时间：严格 N 个 24 小时，日期精度 `23:59:59` 上界，截止日同日不提前删除。
- 身份：稳定 ID 优先；无稳定 ID 时要求类型/联系人/公司/职位完整组合；重复或无重叠证据的身份冲突不进入 `eligible`。
- 候选：系统/未知类型、时间未知、过近、身份不完整/歧义、未读未知/待处理、明确已读超期 HR 的完整优先级。
- dry-run：只调用 B3 打开/读取/滚动；跨屏去重、保守合并、预算/无进展停止、`scan_complete` 判定和脱敏单行结果。
- CLI：参数校验、路由、只读依赖装配、拒绝其他工作流选项；`--dry-run`/`--delete` 互斥与缺省 `mode_required`；`--delete` 用于其他工作流返回 `delete_unsupported`。
- 删除批次（合成 + 内存 SQLite）：清除既有筛选（无筛选零点击、一次取消核验、未知/取消失败零删除、READ 恒不应用）、批量归位最旧端（`swipe_count` 有界、显式底部才证明、无进展/预算零删除）、单遍向新逐屏定位主循环（视口内删除后位移继续、跨屏继续、无候选滚屏、显式顶部才完整、顶部未证/断档停止）、先审计后删除（决定行先于 delete 调用）、`not_performed` 停止、`unknown` 停止且不删第二条、筛选异常停止、预算耗尽保留已删计数、审计失败不派发、证据相对引用与脱敏输出、退出码映射。

验证命令：`python -m unittest discover -s tests -v`。2026-12-09 逐屏定位改造后全量 324 项通过，逐屏删除临时检查（工作树外 `D:/Temp/opencode/check_message_cleanup_per_screen.py`）通过；同日接入监控事件与停止哨兵后全量 347 项通过，覆盖候选级事件顺序与脱敏、unknown 仍写 `delete.result`、哨兵在两条删除之间停止、事件失败不影响删除。离线通过不代表真实设备清理通过。B4 删除动作已合入 main 并有独立合成回归，但真实删除仍未实机验收，仅验证到动作层校准；列表底部 30 天历史边界仍未证明。2026-12-09 改为清除筛选、快速归位最旧端、单遍删除后：`python -m unittest tests.test_boss_messages -v`（68 方法）与全量 `python -m unittest discover -s tests -v`（412 项）通过；本轮未操作手机、未执行真实删除。

## 十二、实机验收计划（尚未执行）

当前只完成过消息列表只读观察，尚未通过正式 cleanup CLI 在真实设备执行 dry-run，更没有删除。以下删除验收步骤仅用于未来 B4 校准后的获批测试。

实机验收不由本轮文档自动授权。开始前必须由用户确认手机可用，并指定可删除的测试对象；删除动作不可逆，不能拿重要 HR 会话做试验。

建议按以下顺序：

1. 只读识别消息列表、筛选和底部 30 天边界。
2. 用户指定一个明确可删除的旧会话，记录删除前列表、菜单、确认框和确认后列表。
3. 验证一个未超期会话被跳过，手机端目标仍在。
4. 验证筛选变化或无法核验重叠时不误报删除成功。
5. 验证成功后本机 `hr_conversations` / `hr_messages` 仍存在，手机端目标从列表消失。
6. 验证一个 `unknown` 停止场景时不继续删除下一条。
7. 最终以截图、XML、前台状态、trace 和程序计数交叉验收。

未完成上述实机验证前，只能声明“离线实现/临时检查完成”，不能声明清理工作流通过。

## 十三、分阶段实施状态

### 阶段 0：用户决策（已完成）

已确认删除对象为手机端整个会话；时间基准为列表显示最后活动时间；固定 `Asia/Shanghai` 和严格 N 个 24 小时；默认保留 7 天；超期未读是否保留后由用户 2026-12-09 明确覆盖为删除；首版只处理明确 HR；CLI 名称为 `cleanup` 且当前要求显式 `--dry-run`；身份键优先稳定 ID，否则要求类型/联系人/公司/职位完整组合。

### 阶段 1：配置与时间纯函数（离线完成）

已新增 `MESSAGE_CLEANUP_DAYS`、默认值、`.env.example`、校验和测试；已实现保守时间解析、cutoff、身份键和候选状态。

### 阶段 2：安全 dry-run 工作流（离线完成）

已新增 `workflows/boss/message_cleanup.py`，只复用 B3 打开/读取/滚动完成分页、去重、候选分类和脱敏结果；不写数据库、不保存证据、不删除。

### 阶段 3：CLI（离线完成）

已新增 `cli/commands/cleanup.py` 并接入 `cli/main.py` / `cli/commands/workflow.py`。`--dry-run` 执行只读扫描；`--delete` 执行正式删除批次。二者互斥，缺省返回 `mode_required`；`--delete` 用于其他工作流返回 `delete_unsupported`。

### 阶段 4：离线验证（完成）

配置、时间、身份、候选、分页、脱敏和 CLI 合同已加入现有 unittest；最终全量结果和隐私检查记录在本任务交付中。未增加工作流临时提交文件。

### 阶段 5：B4 删除动作（已合入 main，动作层已合成验证，未实机删除）

`actions/boss/cleanup.py` 实现 `delete_conversation`：唯一重定位目标、850ms 长按、点击唯一锚定该行的“删除消息”、在“温馨提示”确认框核对联系人后单击一次“删除”，再核验对话框消失、目标行消失且邻近锚点仍在；任一步不确定返回 `unknown`，零重试、确认点击≤1。`tests/test_boss_cleanup.py` 覆盖成功与各类零点/可能已生效的 unknown。真实手机删除仍未实机验证。

### 阶段 5b：删除批次工作流与 CLI（离线完成，2026-12-09 改为逐屏定位）

清理批次 `run_message_cleanup_delete`：单次采样 now/cutoff；清除运行前已有筛选并核验未筛选（不应用 READ 筛选、结束保持未筛选）；批量 `down` 手势快速归位显式底部标记，再从最旧端单遍向较新方向逐屏删除，删除一条即重读当前视口继续，本屏无候选才滚一屏并要求重叠（超期 HR 不论 unread 都删）；显式 `top_reached=True` 才证明完整，否则 `scan_reason=top_not_verified`；每条先 `reserve_message_cleanup` 再 `delete_conversation`；`deleted` 继续、`not_performed`/`unknown` 停止、审计失败不派发；证据写忽略目录。CLI `--delete` 装配既有库、登记 operation、运行并落终态。离线合成回归覆盖逐屏主循环、停止/预算/恢复/审计/脱敏/退出码路径。dry-run 与删除批次均接入 `workflows.monitor` 阶段事件与 `stop_requested()` 哨兵（见 2.4d）。

### 阶段 6：实机验收（未通过）

2026-12-09 已在真实设备执行过一次 `cleanup --delete` 首跑（用户已授权批量删除全部已读超期 HR 会话）：扫描到 97 条已读会话、57 条超期，但旧的重定位逻辑使 24 个候选全部 `relocated_skipped`、最终 `budget_exhausted`，`deleted=0`；本次不视为删除通过。已按 2.4c 改为逐屏定位删除，并于 2.4f 改为清除筛选、归位最旧端单遍删除，改造后尚未再次实机运行。删除工作流不得标记通过，直到按第十二节完成获批测试并记录成功、跳过和未测项；列表底部 30 天历史边界仍未证明。

## 十四、风险与已知限制

- BOSS 不同版本的菜单、确认框和资源 ID 可能变化；动作必须每次用最新 XML 重新核对。
- 当前尚未确认列表底部 30 天边界，无法保证清理更早的平台历史。
- `M月D日` 无年份，只能按最近过去日期推断；遇到歧义不删除。
- 只显示日期时无法证明具体时刻，采用保守上界可以避免提前删除。
- 会话删除后可能因 HR 新消息重新出现在列表；本工作流不建立永久拉黑或永久去重。
- 删除手机端会话不等同于对方撤回、对方删除或平台服务器永久删除。
- 本机历史会继续保留，重复运行可能看到已被手机删除但仍在本地数据库中的旧会话；不得用本机记录强行恢复手机端。
- 超期 HR 不论 unread 标志都删除（用户明确覆盖此前未读保留决定）；系统/未知通知按首版类型范围跳过。删除批次须先清除运行前筛选并核验未筛选，状态异常即停。
- 当前删除批次只声明本次实际遍历且能证明的范围；归位未证明、无进展、断档或缺少显式顶部标记时，不能宣称覆盖完整历史。
- 当前 `scan_complete=True` 只表示已证明最旧端到显式最新端且无断档，范围仍限于 BOSS 当前约 30 天可见历史，不等于证明平台 30 天以外历史不存在。
- 删除批次要求既有业务库存在且 `quick_check` 通过、含完整九表；否则返回 `database_unavailable` 且不派发删除。
- 真机删除只验证到动作层校准（合成回归）；清除筛选、归位最旧端与单遍删除的实机行为尚未观察。

## 十五、已确认决策与剩余校准项

已确认：删除手机端整个会话；使用列表显示的最后活动时间；固定上海时区和严格 N 个 24 小时；默认 7 天且只读 `.env`；dry-run 未读跳过并计数，正式删除超期 HR 不论 unread 都删（2026-12-09 覆盖此前决定）；首版只处理明确 HR；身份优先稳定 ID，否则要求完整字段；CLI 名称 `cleanup`；`--dry-run` 与 `--delete` 显式互斥、缺省参数错误。

B4 入口已按 850ms 长按→“删除消息”→“温馨提示”确认框→单击“删除”→核验目标消失且邻近锚点仍在实现，并有合成回归；仍需在获批的真实测试会话上实机复核菜单/确认框/删除后页面与筛选恢复。

## 十六、完成定义

“安全 dry-run 阶段”的完成条件：配置与校验可运行；保守时间、截止时间、身份和候选纯函数有离线回归；分页 dry-run 只使用 B3 只读/滚动能力；CLI 输出单行脱敏 JSON；文档与模块索引同步；全量 unittest 和 `git diff --check` 通过。该阶段完成不构成真实设备清理验收。

“有删除副作用的首版”离线完成条件：B4 动作只在唯一目标和明确确认框下点击一次；工作流先写审计再删除；unknown 后停止且不连续盲删；筛选清除、归位最旧端、单遍删除与删除后核验有离线回归；本机 `hr_conversations` / `hr_messages` 保持不变。这些已在离线合成测试中满足，但**仍须经用户指定真实测试会话实机验收**，并记录成功、跳过和未测项。

## 十七、2026-12-10 删除批次复用页面快照（离线完成，未实机）

本轮只消除删除批次中的重复整页读取与重复屏幕尺寸读取，不改变删除的可证明成功判定、unknown 即停合同、删除/确认点击次数与证据结构。

改动：

- B3 `ListPage` 新增 `ui_xml`/`screenshot` 证据字段（`compare=False`/`repr=False`），`_list_page` 在列表读取时携带原始 XML，仅当截图成功解码且与 XML 根尺寸配对时才携带截图字节；新增 `messages.parse_conversation_list(page, xml, *, screenshot=None, screenshot_issue=None, filter_source=None)`，从已取得证据重建视口，不访问设备。
- B4 `delete_conversation` 与 facade `BossActions.delete_conversation` 新增可选 `before` 视口：可用时只用一次 `get_foreground_app` 守卫仍在同一 BOSS 消息页，复用其 XML/截图作为动作前证据，跳过阶段 1 的 `_read_page` 与 `_capture`；不符报 `not_performed/unsupported_page` 零点，缺失/不可用回退原完整读取。
- 工作流 `_delete_by_screen` 在 `performed` 时优先用 `action.after` 证据重建当前视口，不再调用 `read_conversation_list`；`after` 缺失或页面不是消息列表时回退原读取。`_reserve_and_delete` 把刚消费的 `current` 作为 `before` 传入；首个删除使用 `_seek_oldest` 返回的带 XML 视口，同样走复用路径。
- `BossActions` 增加单实例屏幕尺寸缓存，`messages._tap_node` 与 `cleanup._long_press` 首次读取后复用；读取失败不缓存。缓存不跨实例、不处理旋转，旋转后只会因越界报 `target_out_of_bounds` 零点失败。

单条删除设备调用（以合成 fake device 计数器为准，含删除后重建视口）：`dump_ui` 5→3、`screenshot` 5→3、`get_foreground_app` 5→4、`long_press` 1→1、`tap` 2→2、`get_screen_size` 3→1（旧实现每次长按/点击各读一次，新实现单实例缓存一次）。其中动作层单独观察为 `dump_ui`/`screenshot` 各 4→3、`get_foreground_app` 4→4；工作流删除后重读由 `read_conversation_list`（+1 次读页/截图/前台）改为解析 `after` 证据（+0）。预计单条约 20 秒降到约 12 秒，未实机计时。

验证：`tests.test_boss_cleanup` 36 方法、`tests.test_boss_messages` 70 方法、`tests.test_cli.test_workflow` 58 方法、`python -m unittest discover -s tests` 436 项全绿，`git diff --check` 无输出。未操作手机、未连接真实库、未执行真实删除，真实耗时与实机删除仍未验收。

## 十八、2026-12-10 实机删除批次与视口边缘锚点修正（修正离线完成，未重跑实机）

本轮实机删除由协调端执行，仓库侧只做离线修正与回归，未操作真实手机、未连接真实库、未调用 LLM 或网络。

实机结果（脱敏）：

- 本批次共 9 次删除尝试，其中 8 条被证明删除：确认后回到消息列表、目标行消失且至少一个删除前邻近锚点仍在，逐条先审计后记为 `performed/deleted`。
- 第 9 条目标位于当前消息列表视口第 0 行，唯一相邻行缺公司字段、`conversation_identity` 返回 None。旧 `_neighbor_keys` 只检查紧邻行，锚点集合为空；确认点击后目标行消失、上方补入新行说明删除实际成功，但删除后 `any(key in after_keys for key in neighbors)` 对空集合恒为 False，被记为 `unknown/anchor_missing`，整个批次随 unknown 立即停止。
- 单条删除实测耗时 13.8–14.4 秒；复用页面快照与屏幕尺寸缓存后，较此前同流程 trace 推算约 25% 提速。该比例来自本次 trace 的耗时推算，不是同机 A/B 对照。
- 未实机验证：修正后的锚点扫描、批次重跑、列表底部 30 天历史边界。

修正原因与范围：

- `actions/boss/cleanup.py::_neighbor_keys` 改为从目标行向两侧逐行向外扫描，各取最近一个身份完整的会话，最多返回上侧、下侧各一个键。扫描仍只在该视口 `items` 内查找，不跨屏、不访问设备；任一侧找不到完整身份行就不产生该侧锚点，两侧都没有时仍返回空元组，由调用方继续按 `unknown/anchor_missing` 处理，不把空锚点当成功。
- `delete_conversation` 阶段 5 的判定顺序与错误码不变（先判目标是否仍存在，再判锚点），页面类型 gate、确认点击次数、unknown 停止和先审计后删除均未放宽。
- 离线回归在 `tests/test_boss_cleanup.py` 内扩展：目标在视口第一行或最后一行、紧邻行身份不完整、更远一行身份完整且删除后仍在时返回 `deleted` 且 `confirm_clicks=1`；视口内其它行身份全部不完整时仍为 `unknown/anchor_missing`；更远锚点在删除后也消失时仍为 `unknown`。把 `_neighbor_keys` 临时还原为只看紧邻行时，视口首行与末行两个子场景均失败（`unknown != deleted`），恢复修正后全绿。

验证：`python -m unittest tests.test_boss_cleanup -v` 39 方法通过；`git diff --check` 无输出。未重跑实机，实机复验由协调端执行。

## 十九、2026-12-10 第二轮实机验收（dry-run + 有界删除）

本轮是第十八节锚点扫描修正（commit `348ff32`）之后的实机复验，由协调端执行；仓库侧只追加本记录，未修改代码、未操作真实手机、未连接业务库、未调用 LLM。上一轮记录为 operation `message-cleanup-4e3b817584a944d08be5f1331621aa52`：9 次尝试、8 条可证明删除、1 条 `anchor_missing` 误判（实际已删除）。

只读 dry-run（operation `message-cleanup-c6b4749c24334955bac37d6c03f7108d`）：`status=completed`，`scanned=8`、`eligible=0`、`unread_unknown=6`、`skipped_identity_incomplete=1`、`skipped_unsupported_kind=1`，`scan_complete=false`、`scan_reason=top_not_reached`。本次只读扫描保留“未读未知不放行”，故 `eligible=0`。

正式有界删除（operation `message-cleanup-19387cb710d64a18bf5ba0679882bf5c`）：`status=stopped`、`reason=stop_requested`，`scanned=12`、`eligible=10`、`deleted=4`、`not_performed=0`、`unknown=0`、`audit_failed=0`，`scan_complete=false`、`filter_applied=false`、`final_page=messages`；证据目录 `data/acceptance/20261210-094036-9882bf5c/`。

- 口径差异：dry-run 因“未读未知不放行”得 `eligible=0`；删除路径按 2026-12-09 既有决定忽略 unread 标志，故 `eligible=10`。两侧数字不同属于设计口径差异，不是 monitor 归约错误。
- 停止边界：第 3 条 `delete.result` 之后写入 stop-request，第 4 条删除已在途并完成，第 5 条起未派发（`not_dispatched=6` = `eligible 10` − 已派发 4）；业务库 4 条 `performed`，operation 终态 `stopped/stop_requested`。这是“只在两条删除之间停止、已发生删除保留”的预期边界，不是缺陷。
- 单条删除实测耗时：14.3 / 14.1 / 14.0 / 14.1 秒。
- 审计与收尾：4 条删除均先审计、后记 `performed`，`audit_failed=0`、`unknown=0`；结束时 `final_page=messages`、`filter_applied=false`。
- 只读旁观察交叉核对：另一条 Run（`doctor monitor`）与本轮读数一致（4 删除、0 unknown、0 unconfirmed、0 audit_failed、guard.stop、计数保留）；对方另用上一轮 journal `message-cleanup-4e3b817584a944d08be5f1331621aa52` 验证 unknown 归约，读数 dispatched=9、deleted=8、unknown=1、primary_issue=delete_result_unknown。

仍未证明：

- 锚点修复在本轮未触发“视口边缘 + 邻行身份不完整”场景，只有合成回归证据，尚无该场景的实机直接证据。
- 列表底部约 30 天历史边界、大批量连续删除、跨屏断档判定均未验证。
- 剩余约 6 条超期会话未删除。

结论：有界删除流程本轮通过；锚点修复的实机直证与列表底部 30 天历史边界仍未取得，不得据此宣称整体清理工作流或完整历史覆盖已验收。

## 2026-12-10 会话身份规则覆盖

当前删除、定位与扫描身份统一为：有公司用公司+联系人；无公司用联系人+列表预览 SHA-256。已删除 `ConversationRef.stable_id`，不再要求职位参与身份。本文此前实施记录中的“稳定 ID 优先/完整四字段”均为历史口径，由本节及 3.4 节覆盖。原始预览不进入 journal。既有合成测试定义已同步，尚未运行测试或实机验收。
