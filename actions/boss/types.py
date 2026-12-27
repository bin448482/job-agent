"""定义 BOSS 导航、职位与会话动作共享的页面、列表和错误合同。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Generic, TypeVar

if TYPE_CHECKING:
    from .messages import ConversationSummary, Message


class PageKind(str, Enum):
    """表示导航层能够确认的 BOSS 页面类别。"""

    HOME = "home"
    JOBS = "jobs"
    JOB_DETAIL = "job_detail"
    MESSAGES = "messages"
    CHAT = "chat"
    DIALOG = "dialog"
    LOGIN = "login"
    UNKNOWN = "unknown"


class JobsSource(str, Enum):
    """列出职位入口的实际来源，来源未知时不相互替代。"""

    NEW_NOTICE = "new_notice"
    NEW_TAB = "new_tab"
    RECOMMENDED = "recommended"


class NavigationTarget(str, Enum):
    """限定当前 B0 支持的可返回列表目标。"""

    JOBS = "jobs"
    MESSAGES = "messages"


@dataclass(frozen=True)
class PageState:
    """记录页面识别结果及不含页面正文的结构化依据。"""

    kind: PageKind
    package: str | None = None
    activity: str | None = None
    markers: tuple[str, ...] = ()
    source: JobsSource | None = None


@dataclass(frozen=True)
class ClickableCandidate:
    """描述一次 UI 采集中仅由 XML 推导的可点击候选及其可复现 ID。"""

    candidate_id: str
    label: str | None
    bounds: tuple[int, int, int, int]
    resource_id: str | None = None
    class_name: str | None = None
    ambiguous: bool = False


@dataclass(frozen=True)
class RecoveryEvidence:
    """组合一次新鲜采样的页面、原始层级、截图和有限点击候选。"""

    page: PageState
    ui_xml: str
    screenshot: bytes
    candidates: tuple[ClickableCandidate, ...]


@dataclass(frozen=True)
class DialogAcknowledgmentResult:
    """记录按候选 ID 确认“知道了”弹窗后重读到的实际页面。"""

    candidate_id: str
    page: PageState


@dataclass(frozen=True)
class ChatShortcutResult:
    """记录聊天顶部入口单次点击、确认或取消预览后的实际页面与配对证据。"""

    action: str
    status: str
    reason: str | None
    clicks: int
    page_before: PageState
    page_after: PageState | None
    before: RecoveryEvidence | None
    after: RecoveryEvidence | None
    conversation_key: str | None = None
    identity: str | None = None
    surface: str | None = None


@dataclass(frozen=True)
class DeleteConversationResult:
    """记录一次 BOSS 会话删除的结论、证据、确认点击次数和可能已生效标记。

    status 只有 `deleted`（对话框消失、目标行消失且邻近锚点仍在）、
    `not_performed`（确认点击前已零点放弃）或 `unknown`（结果无法解释）三态。
    `effect_may_have_occurred` 仅在已点击“删除”但仍未证明成功时为真；任何
    `not_performed` 都必须是零点，绝不自动重试或二次点击。
    """

    status: str
    reason: str | None
    target_key: str | None
    page_before: PageState | None
    page_after: PageState | None
    before: RecoveryEvidence | None
    menu: RecoveryEvidence | None
    confirmation: RecoveryEvidence | None
    after: RecoveryEvidence | None
    confirm_clicks: int
    effect_may_have_occurred: bool


@dataclass(frozen=True)
class MessageLocation:
    """记录一次只读“定位消息”的结论与脱敏证据。

    `status` 取值 `found`、`not_found`、`ambiguous`、`unsupported_page`、
    `identity_mismatch` 或 `identity_unavailable`。`message` 仅在唯一命中时为
    当前视口内的该条消息，其余为 `None`；`matched_count` 为命中条数；空条件
    只证明页面/身份（`status="found"` 且 `message=None`）时为 0。`target_key`
    是查找目标的脱敏短哈希，空条件或无法唯一命中时为 `None`。正文只随
    `message.content` 返回，不含其它隐私字段。
    """

    status: str
    page: PageState | None
    message: Message | None
    matched_count: int = 0
    target_key: str | None = None


@dataclass(frozen=True)
class ConversationLocation:
    """记录一次只读“列表定位会话”的结论与脱敏证据。

    `status` 取值 `found`、`ambiguous`、`not_found` 或 `unsupported_page`。
    `summary` 仅在消息列表当前视口唯一命中时为该行 `ConversationSummary`，其余为
    `None`；`matched_count` 为当前视口命中行数；`scans` 为本次实际滚动次数；
    `budget_exhausted` 为真表示因剩余预算不足而停止查找，结论仍是 `not_found`。
    本类型不包含聊天正文；`summary` 仅携带消息列表行已解析的会话身份与摘要字段。
    """

    status: str
    page: PageState | None
    summary: ConversationSummary | None = None
    matched_count: int = 0
    scans: int = 0
    budget_exhausted: bool = False


_Item = TypeVar("_Item")


@dataclass(frozen=True)
class ListPage(Generic[_Item]):
    """描述职位或会话列表当前视口，不声称取得全量数据。"""

    items: tuple[_Item, ...]
    status: str | None = None
    source: JobsSource | None = None
    viewport_id: str | None = None
    scope: str = "current_viewport"
    changed: bool | None = None
    overlap_refs: tuple[object, ...] = ()
    overlap_complete: bool | None = None
    top_reached: bool | None = None
    bottom_reached: bool | None = None
    status_evidence: tuple[str, ...] = ()
    viewport: str | None = None
    top_evidence: str | None = None
    bottom_evidence: str | None = None
    filter_mode: str | None = None
    filter_active: bool | None = None
    filter_source: str | None = None
    page: PageState | None = None
    # 原始读取证据，供调用方在无新设备动作时重建同一视口；不参与相等比较和日志输出。
    ui_xml: str | None = field(default=None, compare=False, repr=False)
    screenshot: bytes | None = field(default=None, compare=False, repr=False)


class BossActionError(Exception):
    """保存 BOSS 动作失败原因、现场页面、trace 和副作用状态。"""

    def __init__(
        self,
        *,
        reason: str,
        page: PageState | None,
        trace_id: str | None,
        operation_id: str | None,
        effect_may_have_occurred: bool = False,
        device_operation_id: str | None = None,
        trace_available: bool = True,
        trace_error: str | None = None,
    ) -> None:
        """创建可关联的业务动作错误，不携带 UI 文本或设备输出正文。

        ``trace_available``/``trace_error`` 向后兼容：缺省为可用且无原因，由设备
        错误映射处填入，供工作流记录 trace 不可用标记。
        """

        self.reason = reason
        self.page = page
        self.trace_id = trace_id
        self.operation_id = operation_id
        self.effect_may_have_occurred = effect_may_have_occurred
        self.device_operation_id = device_operation_id
        self.trace_available = bool(trace_available)
        self.trace_error = trace_error
        super().__init__(f"BOSS action failed: {reason}")


def validate_swipe_direction(direction: str) -> None:
    """校验列表滚动方向只允许 up 或 down。"""

    if direction not in {"up", "down"}:
        raise ValueError("direction must be up or down")


def validate_swipe_count(swipe_count: int) -> None:
    """校验有界批量滚动手势次数为 1 到 4 的整数。"""

    if type(swipe_count) is not int or not 1 <= swipe_count <= 4:
        raise ValueError("swipe_count must be an integer between 1 and 4")


def validate_swipe_fraction(swipe_fraction: float | None) -> None:
    """校验可选手势跨度比例为 0.1 到 0.5 的非布尔数值。"""

    if swipe_fraction is not None and (
        isinstance(swipe_fraction, bool)
        or not isinstance(swipe_fraction, (int, float))
        or not 0.1 <= swipe_fraction <= 0.5
    ):
        raise ValueError("swipe_fraction must be between 0.1 and 0.5")


def validate_swipe_duration_ms(swipe_duration_ms: int | None) -> None:
    """校验可选手势时长为 100 到 2000 毫秒的整数，拒绝 bool 与小数。"""

    if swipe_duration_ms is not None and (
        isinstance(swipe_duration_ms, bool)
        or not isinstance(swipe_duration_ms, int)
        or not 100 <= swipe_duration_ms <= 2000
    ):
        raise ValueError("swipe_duration_ms must be an integer between 100 and 2000")
