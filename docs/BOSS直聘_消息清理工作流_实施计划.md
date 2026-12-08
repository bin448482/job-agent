# BOSS直聘 消息清理工作流 实施计划

> 日期：2026-12-08。当前状态：安全 dry-run 阶段已离线实现并通过全量 unittest；默认保留 7 天，CLI 显式 `--dry-run` 只读取/滚动消息列表并输出脱敏候选计数。B4 删除动作、菜单、长按、确认框和删除后核验仍未实现或校准；非 dry-run 在任何设备副作用前返回 `deletion_not_calibrated`。本阶段未操作真实手机、未运行 ADB 业务动作、未写入正式 SQLite、未读取 `data/`、未调用 LLM 或网络；真实设备清理未验证，列表重复遍历与底部 30 天历史边界仍未证明完整覆盖。
>
> 已确认的删除对象是：**删除 BOSS 手机端消息列表中的整个会话**，不是撤回或删除会话里的单条消息，也不删除本机 `hr_conversations` / `hr_messages` 历史。当前安全阶段只扫描候选，不执行删除。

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
- 本阶段不新增 B4 删除动作、长按、菜单、确认控件、删除、筛选切换或筛选恢复；非 dry-run 固定安全失败。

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

- 没有 B4 `delete_conversation` 动作。
- `ConversationSummary.timestamp` 尚未归一化为 `datetime`，目前只是显示文本。
- 现有设备接口只有 `tap`、`swipe`、按键和输入能力，没有明确的 `long_press`；不得用零距离 `swipe` 冒充长按。
- 删除菜单、确认框、确认按钮、删除完成反馈和删除后页面尚未在目标 BOSS 版本校准；本轮没有长按或删除。
- 当前消息列表是否支持直接管理按钮、只能长按，或其他删除入口尚不能确认；必须以只读页面观察后再校准。
- 当前尚未确认列表底部“30天”边界，因此工作流只能声明本轮已遍历范围，不能声明全量清理。
- 当前已有配置键、清理 CLI dry-run 和只读扫描工作流；B4 删除动作、删除审计和实机删除仍不存在。

### 2.5 2026-12-08 安全 dry-run 实施状态

- `MESSAGE_CLEANUP_DAYS` 已加入 `.env.example`、`Settings` 和配置校验，默认 `7`，只接受正整数且只读取 `.env`。
- B3 列表时间解析已识别 `星期X` 文本；`ConversationSummary.timestamp_text` 仍保留平台显示原文，由 `workflows/boss/message_cleanup.py` 的纯函数转换为保守上界，不把显示文本伪造成已确认的 `datetime`。
- 已实现 `parse_conversation_time`、`cleanup_cutoff`、`is_cleanup_eligible`、`cleanup_identity`、`classify_cleanup_candidate` 和 `run_message_cleanup`。单次运行只采样一次上海时间 `now` 和 cutoff，保留期为严格 N 个 24 小时；日期精度使用当天 `23:59:59` 上界，裸 `HH:mm` 为 `timestamp_unknown`。
- dry-run 分页只调用现有 `open_messages`、`read_conversation_list` 和 `scroll_conversations`；按稳定 ID 或完整类型/联系人/公司/职位身份跨屏去重，重复或无重叠证据的身份冲突保守归为 `identity_ambiguous`。不打开会话、不切换筛选、不执行筛选恢复。
- 候选状态区分 `unsupported_kind`、`timestamp_unknown`、`too_recent`、`identity_incomplete`、`identity_ambiguous`、`unread_unknown`、`pending_unread` 和 `eligible`；只有明确已读 HR 且其他证据完整时才为 `eligible`，dry-run 中仍不删除。
- CLI `python -m cli workflow cleanup --serial SERIAL --dry-run` 输出单行脱敏 JSON。非 dry-run 在加载配置、创建设备或调用动作前返回 `deletion_not_calibrated`。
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

1. 平台提供稳定会话 ID 时，优先使用稳定 ID。
2. 没有稳定 ID 时，至少使用会话类型、联系人、公司、职位的完整可用组合。
3. 两个以上行匹配相同身份，或任一匹配行标记为身份歧义时，不删除。
4. 只有联系人姓名、只有相同头像、只有旧行号或旧坐标，不足以作为删除身份。
5. 删除前重新读取最新 XML，不复用扫描阶段的旧 bounds。

候选审计键由稳定 ID 或完整身份组合生成，不把预览正文纳入身份键，也不把内容哈希伪称为平台稳定 ID。

### 3.5 会话类型和未读状态

已确认首版只处理能够明确识别为 `HR` 的会话；`SYSTEM` 和 `UNKNOWN` 一律记为 `unsupported_kind` 并跳过。

最后活动时间严格超过 7 天的已读 HR 会话属于清理范围。未读指求职者自己尚未阅读的消息；无论经过多久，都保留该会话。列表预览中的「送达」「已读」反映对方对我方消息的接收或阅读状态。

- `unread is True` 记为 `pending_unread`，表示本次跳过。
- `unread is None` 记为 `unread_unknown`。
- `unread is False` 才可能进入 `eligible`。
- dry-run 只统计候选；删除阶段按最新列表再次核对时间、身份和我方未读状态。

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
    """优先返回平台稳定 ID；否则要求类型、联系人、公司、职位完整组合。"""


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
6. 用获批的超期已读 HR 会话校准删除入口；未读会话仅验证跳过。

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

当前已实现的是本节的只读 dry-run 子集：`run_message_cleanup(actions, *, deletion_days, dry_run, operation_id, timeout_s, now=None)` 只使用 B3 列表读取/滚动，单次采样 `now`，按保守候选规则输出脱敏计数，不写数据库、不保存证据、不执行删除或筛选恢复。以下 7.1–7.5 是未来删除阶段的完整设计，尚未实现，不得据此宣称删除合同已通过。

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
    B --> C[导航到消息列表]
    C --> D[记录并切换到明确筛选]
    D --> E[遍历当前可读会话]
    E --> F{时间、身份和类型可证明超期?}
    F -- 否 --> E
    F -- 是 --> G[加入候选清单]
    G --> E
    E --> H{到达底部或预算结束?}
    H -- 否 --> E
    H -- 是 --> I[逐个候选重新定位]
    I --> J{最新行仍唯一且仍超期?}
    J -- 否 --> K[记录跳过，继续下一候选]
    J -- 是 --> L[先写审计预留]
    L --> M[调用 delete_conversation]
    M --> N{结果}
    N -- deleted --> O[记录结果，继续下一候选]
    N -- not_performed --> P[记录并停止本次批次]
    N -- unknown --> Q[保留现场，记录 unknown，停止]
    O --> I
    K --> I
    P --> R[恢复筛选并收尾]
    Q --> R
    I --> R
```

### 7.3 扫描规则

- 先确认当前页是 BOSS 消息列表，并设置明确的筛选模式。首版建议使用“全部”筛选；如果平台没有可核验的“全部”模式，停止并报告，不能在筛选未知时删除。
- 每屏读取当前可见会话，使用内容签名、重叠身份和边界证据跨屏遍历。
- 只处理实际读取到的行；不能把数据库记录补成“列表中存在”。
- 到达底部标记时记录 `scan_complete=True`。没有明确底部证据时，仍可处理已确认候选，但结果必须报告 `scan_complete=False`，不能宣称“所有超期会话已清理”。
- 扫描阶段只读；不得边扫描边删除，避免列表位移掩盖未扫描行。
- 候选按“最旧优先”或稳定的身份键排序后执行。排序不是删除授权，删除前必须再次读取时间与身份。
- 删除一个会话后，重新从当前消息列表核验候选；必要时重新扫描，不复用旧 bounds、旧行号或旧 XML。
- 任何 `unknown` 立即结束整批删除；不得继续删除下一会话。

### 7.4 删除前复核

对每个候选执行：

1. 重新读取最新列表/XML/截图。
2. 重新定位唯一目标。
3. 读取该行最新可见时间，确认仍然可证明早于同一运行快照的 cutoff。
4. 再次确认类型、未读策略和身份唯一性。
5. 先将待执行决定持久化；数据库写入失败时不得派发删除。
6. 调用 B4 动作并只记录一次确认点击。
7. 将结果回写决定；成功后保留本机历史，只更新清理审计。

### 7.5 筛选恢复

- 记录运行前筛选状态。
- 为扫描设置明确的筛选后，结束时尽力恢复原筛选。
- 恢复失败不改变已经发生的删除事实，但最终状态必须标为 `filter_restore_failed`，并保留现场证据。
- 不把筛选恢复失败误报为删除失败，也不重复删除。

## 八、CLI 合同

当前入口：

```powershell
python -m cli workflow cleanup --serial SERIAL --dry-run [--max-seconds N]
```

`--dry-run` 是当前唯一会构建设备并执行只读扫描的模式。省略 `--dry-run` 时，命令在加载 `Settings`、创建 trace/设备或调用任何动作前返回 `status=failed`、`reason=deletion_not_calibrated`。`serial` 必须非空，`--max-seconds` 必须为正整数；`--db`、`--manual`、`--action`、其他工作流的授权参数和 `--evidence-dir` 明确拒绝。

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

约束：

- 输出始终为单行 JSON，不输出聊天正文、联系人姓名、公司、职位、控件标签、截图/XML、证据绝对路径或数据库真实路径。
- 当前 dry-run 不保存证据目录，因此不返回 `evidence_ref`。
- `deleted` 固定为 0；`not_performed` 表示 dry-run 中满足候选条件但未删除的数量。
- `scan_complete=False` 表示预算耗尽、列表不再变化、筛选无法证明未启用或底部边界不足；不能把 `eligible_conversations` 描述为完整历史中的全部超期会话。
- 退出码：`0` 表示只读扫描按合同完成；`2` 表示参数或配置错误；`1` 表示导航、读取、工作流失败或 `deletion_not_calibrated`。
- 不提供隐藏删除开关、额外确认令牌或默认删除。未来 B4 校准和用户授权后，才可另行设计有删除副作用的模式。

## 九、持久化与审计（未来删除阶段，尚未实现）

当前 dry-run 不打开数据库、不写审计、不创建证据目录。以下内容只适用于未来删除阶段。

### 9.1 使用的九表

- `operation_records`
  - `workflow_id`: `message_cleanup`
  - `platform`: `boss`
  - 记录开始、结束、最终状态、原因和动作计数。
- `workflow_decisions`
  - `decision_type`: `message_cleanup`
  - `subject_type`: `conversation`
  - `subject_key`: 稳定 ID 或完整身份键
  - `decision_value`: 不含正文的 JSON，建议包含：
    - `cleanup_days`
    - `cutoff`
    - `timezone`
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

## 十、证据、隐私和失败停止（未来删除阶段）

当前 dry-run 不保存截图、XML 或证据目录；正常 stdout 仍只含脱敏计数。未来实际进入删除流程时，每个候选（至少是实际进入删除流程的候选）在忽略目录保存：

```text
data/acceptance/<run-id>/
  manifest.json
  <target-key>/
    before-ui.xml
    before-screen.png
    before-foreground.json
    menu-ui.xml
    menu-screen.png
    confirm-ui.xml
    confirm-screen.png
    after-ui.xml
    after-screen.png
    after-foreground.json
```

只保存本机，不提交真实会话、联系人、公司、截图或 XML。证据摘要不包含正文；正常 stdout 不返回姓名和路径。

立即停止整批删除的条件：

- 页面不再是消息列表或聊天页意外被打开。
- 目标身份不唯一或确认框目标与候选不匹配。
- 筛选在运行中变化。
- 滚动没有重叠锚点，无法证明当前列表是同一范围。
- 确认框出现多个删除候选或多个确认控件。
- 确认点击后 timeout、断连、页面未知或目标仍然存在但状态无法解释。
- 审计写入失败。
- 任何 `unknown` 结果。

## 十一、离线测试与当前验证结果

离线测试使用合成会话、合成 XML/mock 动作和临时配置，不访问真实手机、正式数据库或 `data/`。当前已覆盖：

- 配置：默认 `7`、合法正整数、`0`/负数/小数/布尔文本/空值/带单位文本拒绝、系统环境变量被忽略。
- 时间：`刚刚`、`今天`、`昨天`、`前天`、`HH:mm` 未知、带时分相对日期、`星期X`/`周X`、`M月D日`、跨年推断、`YYYY-MM-DD`、未来/非法日期、固定 `Asia/Shanghai`。
- 截止时间：严格 N 个 24 小时，日期精度 `23:59:59` 上界，截止日同日不提前删除。
- 身份：稳定 ID 优先；无稳定 ID 时要求类型/联系人/公司/职位完整组合；重复或无重叠证据的身份冲突不进入 `eligible`。
- 候选：系统/未知类型、时间未知、过近、身份不完整/歧义、未读未知/待处理、明确已读超期 HR 的完整优先级。
- dry-run：只调用 B3 打开/读取/滚动；跨屏去重、保守合并、预算/无进展停止、`scan_complete` 判定和脱敏单行结果。
- CLI：参数校验、路由、只读依赖装配、拒绝其他工作流选项，以及非 dry-run 在动作调用前返回 `deletion_not_calibrated`。
- B4 删除、菜单、确认框、删除后核验、审计和筛选恢复没有实现，也没有对应通过结论。

验证命令：`python -m unittest discover -s tests -v`。全量结果以最终执行记录为准；离线通过不代表真实设备清理通过。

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

已确认删除对象为手机端整个会话；时间基准为列表显示最后活动时间；固定 `Asia/Shanghai` 和严格 N 个 24 小时；默认保留 7 天；超期未读跳过；首版只处理明确 HR；CLI 名称为 `cleanup` 且当前要求显式 `--dry-run`；身份键优先稳定 ID，否则要求类型/联系人/公司/职位完整组合。

### 阶段 1：配置与时间纯函数（离线完成）

已新增 `MESSAGE_CLEANUP_DAYS`、默认值、`.env.example`、校验和测试；已实现保守时间解析、cutoff、身份键和候选状态。

### 阶段 2：安全 dry-run 工作流（离线完成）

已新增 `workflows/boss/message_cleanup.py`，只复用 B3 打开/读取/滚动完成分页、去重、候选分类和脱敏结果；不写数据库、不保存证据、不删除。

### 阶段 3：CLI（离线完成）

已新增 `cli/commands/cleanup.py` 并接入 `cli/main.py` / `cli/commands/workflow.py`。`--dry-run` 执行只读扫描；非 dry-run 在设置和设备初始化前返回 `deletion_not_calibrated`。

### 阶段 4：离线验证（完成）

配置、时间、身份、候选、分页、脱敏和 CLI 合同已加入现有 unittest；最终全量结果和隐私检查记录在本任务交付中。未增加工作流临时提交文件。

### 阶段 5：B4 删除动作（未开始）

仍需在用户批准的测试会话上校准入口/菜单、确认框、按钮语义和删除后页面；如确需长按，先扩展并验证设备原语。实现后才有条件设计审计、删除和筛选恢复。

### 阶段 6：实机验收（未开始）

真实设备 dry-run 和任何删除都尚未执行；删除工作流不得标记通过，直到按第十二节完成获批测试并记录成功、跳过和未测项。

## 十四、风险与已知限制

- BOSS 不同版本的菜单、确认框和资源 ID 可能变化；动作必须每次用最新 XML 重新核对。
- 当前尚未确认列表底部 30 天边界，无法保证清理更早的平台历史。
- `M月D日` 无年份，只能按最近过去日期推断；遇到歧义不删除。
- 只显示日期时无法证明具体时刻，采用保守上界可以避免提前删除。
- 会话删除后可能因 HR 新消息重新出现在列表；本工作流不建立永久拉黑或永久去重。
- 删除手机端会话不等同于对方撤回、对方删除或平台服务器永久删除。
- 本机历史会继续保留，重复运行可能看到已被手机删除但仍在本地数据库中的旧会话；不得用本机记录强行恢复手机端。
- 未读会话一律保留，系统通知按首版类型范围跳过。跨筛选处理仍待确认。
- 当前 dry-run 只声明本次实际遍历且能证明的范围；重复视口、无进展停止或缺少底部 30 天边界时，不能宣称覆盖完整历史。
- 当前 `scan_complete=True` 仍只表示本次可读列表到明确底部且未启用筛选，不等于证明平台 30 天以外历史不存在。

## 十五、已确认决策与剩余校准项

已确认：删除手机端整个会话；使用列表显示的最后活动时间；固定上海时区和严格 N 个 24 小时；默认 7 天且只读 `.env`；未读跳过并计数；首版只处理明确 HR；身份优先稳定 ID，否则要求完整字段；CLI 名称 `cleanup`；当前仅开放显式 dry-run。

仍未确认或未校准：B4 删除入口是长按还是可见菜单；删除菜单如何显示目标身份；确认框标题、说明、取消和确认控件；确认后的页面变化和删除后核验锚点；是否需要在设备层新增 `long_press`。这些问题只阻断有删除副作用的阶段，不阻断当前只读 dry-run。

## 十六、完成定义

当前“安全 dry-run 阶段”的完成条件是：配置与校验可运行；保守时间、截止时间、身份和候选纯函数有离线回归；分页 dry-run 只使用 B3 只读/滚动能力；CLI 输出单行脱敏 JSON；非 dry-run 在任何设备副作用前返回 `deletion_not_calibrated`；文档与模块索引同步；全量 unittest 和 `git diff --check` 通过。该阶段完成不构成真实设备清理验收。

未来“有删除副作用的首版”还必须满足：B4 动作只在唯一目标和明确确认框下点击一次；工作流先写审计再删除；unknown 后停止且不连续盲删；筛选恢复和删除后核验有实机证据；本机 `hr_conversations` / `hr_messages` 保持不变；并经用户指定真实测试会话验收。
