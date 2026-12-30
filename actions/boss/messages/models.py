"""定义 BOSS 会话列表与聊天的数据模型、枚举会话类型和动作结果。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from ..types import PageState


class ConversationFilterMode(str, Enum):
    """表示会话列表实际选择的筛选项。"""

    ALL = "all"
    UNREAD = "unread"
    READ = "read"


# 集成层可使用更短的合同名称；两者保持同一枚举值。
ConversationFilter = ConversationFilterMode


class ConversationKind(str, Enum):
    """表示会话行是 HR、系统通知或无法确认的对象。"""

    HR = "hr"
    SYSTEM = "system"
    UNKNOWN = "unknown"


class MessageDirection(str, Enum):
    """表示消息的可观察方向；没有足够证据时保持 unknown。"""

    INBOUND = "inbound"
    OUTBOUND = "outbound"
    SYSTEM = "system"
    UNKNOWN = "unknown"


class MessageType(str, Enum):
    """表示消息内容的可观察载体。"""

    TEXT = "text"
    CARD = "card"
    IMAGE = "image"
    VOICE = "voice"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class ConversationRef:
    """保存公司、联系人、职位及列表预览哈希；缺公司时依次由联系人+职位、联系人+预览哈希定位。"""

    message_id: str | None = None
    contact: str | None = None
    company: str | None = None
    job: str | None = None
    locator: str | None = None
    identity_ambiguous: bool = False

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> ConversationRef:
        """读取已保存的会话引用，忽略历史记录中已淘汰的会话平台 ID。"""

        values = dict(payload)
        values.pop("stable_id", None)
        return cls(**values)


@dataclass(frozen=True)
class ConversationSummary:
    """保存当前会话行在视口内能观察到的字段和未读证据。"""

    ref: ConversationRef
    preview: str | None = None
    timestamp_text: str | None = None
    timestamp: str | None = None
    unread: bool | None = None
    unread_count: int | None = None
    kind: ConversationKind = ConversationKind.UNKNOWN
    bounds: tuple[int, int, int, int] | None = None
    raw_labels: tuple[str, ...] = ()
    unread_evidence: str = "no_visible_unread_marker"
    kind_evidence: tuple[str, ...] = ()
    row_evidence: tuple[str, ...] = ()
    filter_source: str | None = None

    @property
    def category(self) -> ConversationKind:
        """返回兼容字段名，语义与 kind 相同。"""

        return self.kind


@dataclass(frozen=True)
class Message:
    """保存当前视口内一条消息的方向、类型、时间和顺序。"""

    message_id: str | None = None
    direction: MessageDirection = MessageDirection.UNKNOWN
    type: MessageType = MessageType.UNKNOWN
    content: str | None = None
    timestamp_text: str | None = None
    order: int = 0
    bounds: tuple[int, int, int, int] | None = None
    # 仅表示该消息节点位于当前视口首/尾且几何边界被视口裁切；默认不标记。
    boundary_clipped: bool = False
    # 表示该节点（含视口内部节点）存在明确几何越界裁切；默认不标记。
    geometry_clipped: bool = False


@dataclass(frozen=True)
class ConversationView:
    """表示当前聊天视口及可用于后续核对的上下文引用。"""

    ref: ConversationRef | None
    messages: tuple[Message, ...]
    read_scope: str
    latest_tail_visible: bool | None = None
    missing_or_truncated: tuple[str, ...] = ()
    context_ref: str | None = None
    unread_effect: str | None = None
    overlap_evidence: tuple[str, ...] = ()
    page: PageState | None = None

    history_start_visible: bool = False
    # 同次读取的原始 XML，仅供紧邻的结构判定复用；不参与比较、repr 或持久化。
    ui_xml: str | None = field(default=None, compare=False, repr=False)

    @property
    def scope(self) -> str:
        """返回兼容字段名，明确读取范围仍是当前视口。"""

        return self.read_scope

    @property
    def context_reference(self) -> str | None:
        """返回供未来发送动作核对的上下文引用。"""

        return self.context_ref


@dataclass(frozen=True)
class ConversationStartResult:
    """区分新沟通、进入已有会话与已核验跳过的职位建议层。

    ``status`` 缺省 ``started``（既有行为）；``skipped`` 且 ``reason`` 为
    ``job_match_suggestion`` 表示唯一不匹配建议层已关闭并核验回到职位详情，
    未开始沟通、不得登记会话或发送招呼。``evidence`` 仅保存脱敏结构结论。
    """

    ref: ConversationRef
    mode: str
    initial_messages: tuple[Message, ...]
    page: PageState
    status: str = "started"
    reason: str | None = None
    evidence: dict[str, object] = field(default_factory=dict, compare=False, repr=False)


@dataclass(frozen=True)
class SendTextResult:
    """分别报告本轮消息发送核验和输入法恢复结果，不包含消息正文。"""

    status: str
    reason: str | None
    new_outbound_messages: int
    input_method_prepare: str
    input_method_restore: str
    page: PageState | None
    # 发送结束时的同次聊天 XML，仅供紧邻返回导航复用；不参与比较、repr 或持久化。
    ui_xml: str | None = field(default=None, compare=False, repr=False)
