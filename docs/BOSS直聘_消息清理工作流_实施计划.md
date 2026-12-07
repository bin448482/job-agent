# BOSS直聘 消息清理工作流 实施计划

> 日期：2026-12-08。当前状态：实施文档，尚未编码；已连接 Android 设备并完成 BOSS 消息列表只读观察，未打开会话、未长按、未发送、未删除；doctor 仍报告正式数据库 schema 不匹配，本任务未修改数据库。
>
> 本文把“删除消息列表的消息”暂解释为：**删除 BOSS 手机端消息列表中的整个会话**，不是撤回或删除会话里的单条消息，也不删除本机 `hr_conversations` / `hr_messages` 历史。该解释是首版实施假设，不是已确认的平台合同；如果用户实际要删除单条聊天消息，应先停止实施并重新设计。

## 一、目标与范围

### 1.1 目标

在现有设备原语、BOSS 会话列表读取/滚动、SQLite 九表和 CLI 基础上，新增一个可重复执行、单次有界的消息清理工作流：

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
- 现有没有清理配置键、清理 CLI 和清理工作流入口；本轮不编码。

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
- 默认建议值：`7`。
- 必须为正整数；`0`、负数、小数、布尔文本、空值、带单位的文本均报配置错误。
- 首版不增加 `MESSAGE_CLEANUP_ENABLED`、额外确认令牌或隐藏开关。用户显式运行清理 CLI 即表示请求本次清理；如后续需要 dry-run 或逐条确认，应作为明确的新需求申报，不能在实现中私自加入。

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

首版建议只处理能够明确识别为 `HR` 的会话；`SYSTEM` 和 `UNKNOWN` 一律跳过并分别计数。若用户希望清理系统通知或其他类型，应先定义这些对象是否真的能按“删除会话”处理。

未读会话是否参与删除尚未决定：

- 不继承旧项目的“满七天未读也删除”。
- 不自行加入“未读永不删除”的隐藏门禁。
- 本文建议首版把未读超期会话列为 `pending_unread`，只计数不删除，待用户明确选择后再实现。
- 在用户确认前，不得用一个默认值同时宣称“按天数清理全部会话”和“跳过未读”。

## 四、配置设计

拟新增：

```env
# 消息清理保留天数；正整数。只删除严格早于该天数的可确认 HR 会话。
MESSAGE_CLEANUP_DAYS=7
```

实现时需要同步修改：

- `config/settings.py`
  - `DEFAULTS["MESSAGE_CLEANUP_DAYS"] = "7"`
  - `Settings.message_cleanup_days: int`
  - `load_settings()` 使用现有 `_positive_int` 校验
- `.env.example`
- `config/AGENTS.md`
- 根 `AGENTS.md` 的配置/能力状态
- `tests/test_config.py`

不读取系统环境变量，不接受 CLI 覆盖天数；首版只使用 `.env`，避免同一次运行出现两个事实来源。若将来需要临时覆盖，应单独定义优先级。

## 五、时间解析与候选判定合同

建议把纯函数放在 `workflows/boss/message_cleanup.py`，便于离线测试：

```python
@dataclass(frozen=True)
class ConversationTime:
    """保存从列表显示文本推导出的时间范围和精度。"""
    normalized: datetime
    precision: str                  # minute | day
    evidence: str


def parse_conversation_time(text: str | None, *, now: datetime) -> ConversationTime | None:
    """把 BOSS 会话列表时间文本转换为可审计的本地时间；歧义时返回 None。"""


def is_cleanup_eligible(
    time_value: ConversationTime,
    *,
    cutoff: datetime,
) -> bool:
    """仅在会话时间的保守上界严格早于截止时间时返回 True。"""
```

候选状态至少区分：

- `eligible`
- `too_recent`
- `timestamp_unknown`
- `identity_ambiguous`
- `unsupported_kind`
- `pending_unread`（仅在用户确认跳过未读后使用）
- `target_changed`
- `not_performed`
- `unknown`

不要把预览正文、联系人姓名或公司写进 CLI 日志。数据库审计可保存身份键和必要摘要，但正式仓库测试与文档只使用虚构数据。

## 六、第二层 B4 删除动作合同

### 6.1 实施前置校准

正式编码前，需要对用户批准的测试会话做一次只读或最小副作用校准，确认：

1. 消息列表行是长按出现菜单，还是有明确的“管理/更多/删除”入口。
2. 删除菜单中目标身份如何显示。
3. 确认弹窗的标题、说明、取消和确认控件资源 ID/标签。
4. 确认后是否直接回到列表、出现进度提示或跳转其他页面。
5. 删除后同筛选、同附近范围的列表如何变化。
6. 删除未读会话、系统通知和普通 HR 会话是否使用相同入口。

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

首版建议入口：

```powershell
python -m cli workflow cleanup --serial SERIAL
```

备选名称是 `cleanup-messages`；无论最终采用哪个，必须与 `new-jobs`、`unread-messages`、`chat-shortcut` 的路由风格保持一致，并同步更新帮助、测试和目录文档。

输出始终为单行 JSON，建议字段：

```json
{
  "workflow": "message_cleanup",
  "operation_id": "message_cleanup-...",
  "status": "completed",
  "reason": null,
  "cleanup_days": 7,
  "scan_complete": true,
  "scanned_conversations": 12,
  "eligible_conversations": 2,
  "deleted": 2,
  "skipped_recent": 9,
  "skipped_timestamp_unknown": 0,
  "skipped_identity_ambiguous": 0,
  "skipped_unsupported_kind": 1,
  "pending_unread": 0,
  "not_performed": 0,
  "unknown": 0,
  "final_page": "messages",
  "evidence_ref": "acceptance/20261207-.../manifest.json"
}
```

约束：

- 不输出聊天正文、联系人姓名、公司、职位、控件标签、截图绝对路径或数据库真实路径。
- `evidence_ref` 只使用忽略目录内的相对引用。
- 正常完成、部分跳过、配置错误、动作 unknown、页面恢复失败要有明确状态和原因码。
- 退出码建议：`0` 表示扫描和删除流程按合同完成；`2` 表示配置/参数错误；`1` 表示动作、导航、审计或 unknown 需要人工核对。
- 不默认增加 `--dry-run`、隐藏确认或额外授权令牌。若用户需要仅列出候选的模式，应作为单独需求确认后增加。

## 九、持久化与审计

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

## 十、证据、隐私和失败停止

每个候选（至少是实际进入删除流程的候选）在忽略目录保存：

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

## 十一、离线测试计划

优先复用和扩展现有测试体系，只为独立风险新增方法。工作流执行检查按项目阶段约定作为临时本地文件，不提交；配置、时间纯函数和动作结构等稳定合同可在现有测试文件中补充。

至少覆盖：

### 11.1 配置

- 默认值 `7`。
- `3`、`7` 正常读取。
- `0`、负数、小数、布尔文本、空值和 `7天` 报错。
- 系统环境变量不参与读取。

### 11.2 时间

- `HH:mm` 在日期不明确时始终不删除，并与 `昨天 HH:mm` 混排。
- `今天`、`昨天`、`前天`、`刚刚`。
- `星期X` 映射到不晚于运行日的最近日期，同星期时采用运行日日期上界。
- `M月D日` 当年、跨年，以及运行日之前最近日期的推断。
- `YYYY-MM-DD`。
- 截止时间同一天时日期精度不删除。
- 无法解析和时间冲突返回未知。
- 在不同机器时区设置下仍按 `Asia/Shanghai` 计算。

### 11.3 候选选择

- 超期唯一 HR：`eligible`。
- 未超期：`too_recent`。
- 未读策略按用户最终决定分别覆盖。
- 系统、未知类型跳过。
- 同名联系人、缺公司/职位、身份冲突跳过。
- 列表缺少底部边界时报告 `scan_complete=False`，不宣称全量。

### 11.4 B4 动作

- 目标唯一时成功菜单和确认。
- 目标消失、重复、身份不符时零确认。
- 确认框取消/关闭不清空目标。
- 确认控件重复时不点击。
- 确认只点击一次。
- 确认后页面未知、断连、没有重叠锚点时返回 `unknown`。
- 删除后目标消失且有邻近锚点时返回 `deleted`。
- 不把筛选变化或列表跳变当作删除成功。

### 11.5 工作流

- 一个超期、一个未超期、一个时间未知时的计数正确。
- 删除前审计失败时不调用动作。
- 第一个动作 `unknown` 后不再删第二个。
- 连续删除两个成功候选时每个都重新读取和审计。
- 候选在重新定位前变成近期时跳过。
- CLI 非法配置输出单行 JSON，且不泄露敏感字段。

## 十二、实机验收计划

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

## 十三、分阶段实施任务

### 阶段 0：用户决策与实机校准

- 确认“删除整个会话”语义。
- 确认时间基准、自然日/24 小时边界。
- 确认未读会话策略。
- 确认首版是否只处理 HR，是否处理系统通知。
- 确认 CLI 名称。
- 在获批的测试会话上校准菜单和确认框，决定是否需要新增 `long_press`。

### 阶段 1：配置与时间纯函数

- 新增 `MESSAGE_CLEANUP_DAYS`。
- 实现时间解析、截止时间和保守候选判断。
- 更新配置、环境样例、文档和测试。

### 阶段 2：B4 删除动作

- 新增 `actions/boss/cleanup.py` 和 facade。
- 实现菜单、确认框、单击、删除后列表核验。
- 更新 `actions/boss/AGENTS.md` 和第二层设计说明。
- 完成离线检查和一次获批的实机动作校准。

### 阶段 3：清理工作流

- 新增 `workflows/boss/message_cleanup.py`。
- 实现扫描、候选、删除前复核、逐步审计、停止和证据。
- 不引入 LangGraph 或新表。
- 更新 `workflows/AGENTS.md` 和 `workflows/boss/AGENTS.md`。

### 阶段 4：CLI 与结果合同

- 新增 `cli/commands/cleanup.py`，接入 `cli/main.py` / `workflow.py`。
- 输出单行脱敏 JSON。
- 覆盖合法/非法参数、unknown、审计失败和筛选恢复失败。

### 阶段 5：离线验证

- 运行全量 unittest。
- 运行清理相关临时本地回归。
- 执行 `git diff --check` 和暂存隐私检查。

### 阶段 6：实机验收

- 按第十二节执行。
- 更新实施计划的实机记录。
- 只有用户验收通过后，才能把 B4 清理标记为工作流通过。

## 十四、风险与已知限制

- BOSS 不同版本的菜单、确认框和资源 ID 可能变化；动作必须每次用最新 XML 重新核对。
- 当前尚未确认列表底部 30 天边界，无法保证清理更早的平台历史。
- `M月D日` 无年份，只能按最近过去日期推断；遇到歧义不删除。
- 只显示日期时无法证明具体时刻，采用保守上界可以避免提前删除。
- 会话删除后可能因 HR 新消息重新出现在列表；本工作流不建立永久拉黑或永久去重。
- 删除手机端会话不等同于对方撤回、对方删除或平台服务器永久删除。
- 本机历史会继续保留，重复运行可能看到已被手机删除但仍在本地数据库中的旧会话；不得用本机记录强行恢复手机端。
- 删除未读、系统通知和跨筛选对象仍需用户明确策略。

## 十五、待用户确认的决策

以下事项是编码前必须明确的业务决定：

1. **删除对象**：确认是删除手机端整个会话，还是只删除会话内的某条消息。
2. **时间基准**：确认使用会话列表显示的最后活动时间；是否接受日期精度按保守上界判断。
3. **时间算法**：确认使用 `Asia/Shanghai` 的严格 N 天窗口，还是按自然日边界。
4. **未读策略**：超期未读会话删除、跳过，还是只报告不删除。
5. **类型范围**：首版是否只处理 HR，系统通知和未知类型是否跳过。
6. **CLI 名称**：`cleanup` 还是 `cleanup-messages`。
7. **是否需要只列出候选的 dry-run**：若需要，必须定义为不产生删除副作用的独立模式，不能与正式删除混淆。

在这七项确认前，不应进入有删除副作用的实现阶段。

## 十六、完成定义

首版完成需同时满足：

- `MESSAGE_CLEANUP_DAYS` 配置可校验，`.env.example` 和配置索引同步。
- 时间解析和候选判断有可运行离线验证。
- B4 动作只在唯一目标和明确确认框下点击一次，并能证明成功或返回 `unknown`。
- 工作流先写审计再删除，unknown 后停止，不连续盲删。
- CLI 输出单行脱敏 JSON，证据只写本机忽略目录。
- 本机 `hr_conversations` / `hr_messages` 不因手机端清理被删除。
- 经过用户指定的真实测试会话实机验收，并记录成功、跳过和未测项。
