"""读取 BOSS 会话列表和当前聊天视口，不生成、发送或持久化业务消息。"""

from __future__ import annotations

import re
import struct
import time
import xml.etree.ElementTree as ET
import zlib
from dataclasses import dataclass, field, replace
from enum import Enum
from hashlib import sha256
from io import BytesIO
from typing import TYPE_CHECKING, Any, Callable

from actions.device.interface import DeviceError, DeviceKey

from . import navigation
from ._xml import (
    _all_labels, _field_by_marker, _has_system_marker, _parse_bounds,
    _resource_suffix, _row_bounds, _row_candidates, _system_marker_labels,
    _tree,
)
from .types import (
    BossActionError, ConversationLocation, ListPage, MessageLocation, PageKind, PageState,
)

if TYPE_CHECKING:
    from .actions import BossActions


# 点击“继续沟通”后客户端可能先切到旧会话，再异步弹出新职位确认框；只复查一次。
_CONVERSATION_DIALOG_SETTLE_S = 0.8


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
    """区分新沟通与进入已有会话，并保留本轮发送前可见的消息。"""

    ref: ConversationRef
    mode: str
    initial_messages: tuple[Message, ...]
    page: PageState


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


class _PngFrame:
    """保存截图头信息与 PNG 字节，首次访问像素时才解码并缓存。"""

    def __init__(self, width: int, height: int, channels: int, png: bytes) -> None:
        """记录尺寸、通道与已校验的 PNG 字节，暂不还原像素行。"""

        self.width = width
        self.height = height
        self.channels = channels
        self._png = png
        self._rows: tuple[bytearray, ...] | None = None

    @property
    def rows(self) -> tuple[bytearray, ...]:
        """首次访问像素时用 Pillow 解码并缓存；无像素需求时永不触发。"""

        if self._rows is None:
            self._rows = _decode_png_rows(self._png, self.width, self.height, self.channels)
        return self._rows


_TIME_RE = re.compile(
    r"(?:\d{1,2}:\d{2}|昨天|前天|今天|刚刚|(?:星期|周)[一二三四五六日天]|"
    r"\d{1,2}月\d{1,2}日|\d{4}[-/]\d{1,2}[-/]\d{1,2})"
)
_COUNT_RE = re.compile(r"^\s*(\d{1,4})\s*$")
_FILTER_LABELS = {
    ConversationFilterMode.ALL: ("全部", "all"),
    ConversationFilterMode.UNREAD: ("未读", "unread"),
    ConversationFilterMode.READ: ("已读", "read"),
}

# 真机每轮 _read_page 读取约 3 秒；筛选面板展开后目标选项可能仍未渲染。
# 等待上限放大到约 10 秒，确保共享预算内至少能完成 2–3 次读取，而不是第一次读完就误判。
_FILTER_PANEL_WAIT_SECONDS = 10.0
_FILTER_PANEL_POLL_INTERVAL = 0.25
# 真机偶发“点击筛选后窗口内既无面板也无目标选项”，允许补点一次，最多两次点击打开。
_FILTER_OPEN_MAX_ATTEMPTS = 2
# 失败/恢复时用于关闭筛选面板的单次 BACK 超时：有界、best-effort，不占用后续轮询预算。
_FILTER_CLOSE_BACK_TIMEOUT_S = 5.0
# 点“确定”后列表可能仍停留在旧“全部”视口；最多补读两次确认应用后的内容，
# 仍矛盾时附带 filter_content_unconfirmed，由工作流保守标记覆盖未证明。
_FILTER_APPLY_MAX_READS = 3
_FILTER_APPLY_POLL_INTERVAL = 0.25


def _remaining(actions: BossActions, deadline: float, operation_id: str, page: PageState | None) -> float:
    """返回共享操作预算的剩余时间，耗尽时不再派发设备动作。"""

    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise BossActionError(
            reason="timeout",
            page=page,
            trace_id=actions.device.trace.trace_id,
            operation_id=operation_id,
        )
    return remaining


def _error(
    actions: BossActions,
    reason: str,
    operation_id: str,
    page: PageState | None,
    *,
    effect: bool = False,
    device_error: DeviceError | None = None,
) -> BossActionError:
    """把消息动作失败关联到当前 BOSS trace 和最近页面。"""

    return BossActionError(
        reason=reason,
        page=page,
        trace_id=actions.device.trace.trace_id,
        operation_id=operation_id,
        effect_may_have_occurred=effect or bool(
            device_error and device_error.effect_may_have_occurred
        ),
        device_operation_id=device_error.operation_id if device_error else None,
    )


def _read_page(
    actions: BossActions, deadline: float, operation_id: str
) -> tuple[PageState, str | None]:
    """通过既有 navigation helper 读取当前页面和 XML。"""

    try:
        return navigation._read_page(actions, deadline=deadline, operation_id=operation_id)
    except DeviceError as error:
        raise _error(actions, error.reason, operation_id, None, device_error=error) from error


def _first_bounds(element: ET.Element) -> tuple[int, int, int, int] | None:
    """返回行或其第一个带边界后代的可点击区域。"""

    for node in element.iter():
        bounds = _parse_bounds(node.attrib.get("bounds"))
        if bounds is not None:
            return bounds
    return None


def _decode_png(data: bytes) -> _PngFrame:
    """校验 PNG 头并解压 IDAT；像素行延迟到首次访问时才解码。

    头/长度或 zlib 解压失败仍在此立即抛错，由 `_list_page` 收敛为
    `screenshot_invalid`；逐像素解码（含非法过滤器）延后到真正访问像素时。
    """

    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("invalid_png")
    pos = 8
    width = height = bit_depth = color_type = interlace = None
    compressed = bytearray()
    while pos + 12 <= len(data):
        length = struct.unpack_from(">I", data, pos)[0]
        kind = data[pos + 4 : pos + 8]
        end = pos + 12 + length
        if end > len(data):
            raise ValueError("truncated_png")
        chunk = data[pos + 8 : pos + 8 + length]
        if kind == b"IHDR" and length == 13:
            width, height, bit_depth, color_type = struct.unpack_from(">IIBB", chunk)
            interlace = chunk[12]
        elif kind == b"IDAT":
            compressed.extend(chunk)
        elif kind == b"IEND":
            break
        pos = end
    channels = {2: 3, 6: 4}.get(color_type)
    if (
        width is None or height is None or bit_depth != 8 or channels is None
        or interlace != 0 or width <= 0 or height <= 0
    ):
        raise ValueError("unsupported_png")
    stride = width * channels
    raw = zlib.decompress(compressed)
    if len(raw) != height * (stride + 1):
        raise ValueError("invalid_png_size")
    return _PngFrame(width, height, channels, data)


def _decode_png_rows(
    png: bytes, width: int, height: int, channels: int
) -> tuple[bytearray, ...]:
    """用 Pillow 惰性解码已校验 PNG，并切成逐行字节；失败统一抛 ValueError。"""

    expected_mode = "RGBA" if channels == 4 else "RGB"
    try:
        from PIL import Image
        with Image.open(BytesIO(png)) as image:
            image.load()
            if image.size != (width, height) or image.mode != expected_mode:
                raise ValueError("png_pixel_format_mismatch")
            pixels = image.tobytes()
    except ValueError:
        raise
    except Exception as error:  # noqa: BLE001 - Pillow 解析异常归一化为截图无效
        raise ValueError("invalid_png_pixels") from error
    stride = width * channels
    if len(pixels) != height * stride:
        raise ValueError("invalid_png_pixels_size")
    return tuple(bytearray(pixels[offset : offset + stride]) for offset in range(0, len(pixels), stride))


def _red_pixels(frame: _PngFrame, bounds: tuple[int, int, int, int]) -> tuple[int, int] | None:
    """统计小角标控件区域内高饱和红像素及总像素数。"""

    left, top, right, bottom = bounds
    if left < 0 or top < 0 or right > frame.width or bottom > frame.height:
        return None
    area = (right - left) * (bottom - top)
    if area <= 0 or area > 4096:
        return None
    red = 0
    for y in range(top, bottom):
        row = frame.rows[y]
        for x in range(left, right):
            pixel = x * frame.channels
            r, g, b = row[pixel], row[pixel + 1], row[pixel + 2]
            alpha = row[pixel + 3] if frame.channels == 4 else 255
            if alpha >= 200 and r >= 150 and g < 150 and r * 100 > g * 145 and r * 100 > b * 135:
                red += 1
    return red, area


def _filter_active(root: ET.Element) -> bool | None:
    """从唯一的列表过滤控件判断当前是否存在已应用筛选。"""

    controls = [
        node for node in root.iter()
        if node.attrib.get("resource-id", "").rsplit("/", 1)[-1] == "tv_filter"
        and node.attrib.get("visible-to-user", "true").casefold() != "false"
    ]
    if len(controls) != 1:
        return None
    label = controls[0].attrib.get("text", "").strip()
    return False if label == "筛选" else True if label == "取消筛选" else None


def _first_time(labels: tuple[str, ...]) -> str | None:
    """返回行内第一个时间原文，不把无法解析的文案改写成时间。"""

    return next((label for label in labels if _TIME_RE.search(label)), None)


def _list_time(row: ET.Element) -> str | None:
    """只从已校准的时间字段读取会话时间，避免把预览或薪资当成时间。"""

    values = [
        node.attrib.get("text", "").strip()
        for node in row.iter()
        if node.attrib.get("visible-to-user", "true").casefold() != "false"
        and _resource_suffix(node) == "tv_time_v2"
    ]
    values = [value for value in values if value]
    return values[0] if len(values) == 1 else None


def _marker_in_viewport(
    node: ET.Element, viewport_bounds: tuple[int, int, int, int] | None,
) -> bool:
    """边界标记给出 bounds 时只承认与列表视口有交集的节点，排除离屏页脚。"""

    bounds = _parse_bounds(node.attrib.get("bounds"))
    if bounds is None or viewport_bounds is None:
        return True
    return (
        bounds[2] > viewport_bounds[0] and bounds[0] < viewport_bounds[2]
        and bounds[3] > viewport_bounds[1] and bounds[1] < viewport_bounds[3]
    )


def _boundary_evidence(
    root: ET.Element,
    rows: tuple[ET.Element, ...],
    viewport_bounds: tuple[int, int, int, int] | None = None,
) -> tuple[str | None, str | None]:
    """读取行以外明确显示且位于视口内的列表边界标签，避免离屏页脚误判到底。"""

    row_descendants = {node for row in rows for node in row.iter()}
    visible_nodes = tuple(
        node for node in root.iter()
        if node not in row_descendants
        and node.attrib.get("visible-to-user", "true").casefold() != "false"
        and _marker_in_viewport(node, viewport_bounds)
    )
    labels = tuple(
        value
        for node in visible_nodes
        for name in ("text", "content-desc", "content_description")
        if (value := node.attrib.get(name, "").strip())
    )
    folded = tuple(label.casefold() for label in labels)
    top = "top_visible" if any(
        "顶部" in label or label in {"top", "top_visible"} for label in folded
    ) else None
    bottom = "bottom_visible" if any(
        "没有更多" in label or "底部" in label or label in {"bottom", "bottom_visible"}
        for label in folded
    ) or any(
        _resource_suffix(node) == "tv_foot" and node.get("text") == "以上是30天内的联系人"
        and node.get("visible-to-user", "true") != "false"
        and _marker_in_viewport(node, viewport_bounds)
        for node in visible_nodes
    ) else None
    return top, bottom


def _badge(node: ET.Element) -> tuple[bool | None, int | None, str]:
    """读取语义明确的 XML 未读属性；通用 badge_view 或数字不作为标记。"""

    signals: list[tuple[bool, int | None, str]] = []
    for name in ("unread", "has-unread", "has_unread"):
        value = node.attrib.get(name, "").casefold()
        if value in {"true", "yes", "1"}:
            signals.append((True, None, f"row_attribute:{name}"))
        elif value in {"false", "no", "0"}:
            signals.append((False, 0, f"row_attribute:{name}"))
    for name in ("unread-count", "unread_count", "badge-count", "badge_count"):
        raw_count = node.attrib.get(name, "").strip()
        if raw_count.isdigit():
            count = int(raw_count)
            signals.append((count > 0, count, f"row_attribute:{name}"))
    for child in node.iter():
        if child.attrib.get("visible-to-user", "true").casefold() == "false":
            continue
        resource = _resource_suffix(child)
        labels = _all_labels(child)
        if resource == "badge_view":
            # 部分真机行把未读计数直接写在角标容器文本上；只接受纯数字计数，
            # 空容器或任意非角标数字仍不作为未读证据。
            value = next((label for label in labels if _COUNT_RE.fullmatch(label)), None)
            if value is not None:
                count = int(value)
                signals.append((count > 0, count, "visible_badge_count"))
            continue
        if resource not in {"unread_badge", "tv_unread_badge", "unread_count", "tv_unread_count"}:
            continue
        value = next((label for label in labels if _COUNT_RE.fullmatch(label)), None)
        if value is not None:
            count = int(value)
            signals.append((count > 0, count, "visible_badge_count"))
        else:
            signals.append((True, None, "explicit_unread_badge_marker"))
    if not signals:
        return None, None, "no_visible_unread_marker"
    if len({state for state, _, _ in signals}) > 1:
        return None, None, "conflicting_unread_markers"
    state = signals[0][0]
    count = next((value for _, value, _ in signals if value is not None), 0 if not state else None)
    evidence = "+".join(dict.fromkeys(source for _, _, source in signals))
    return state, count, evidence


def _visual_badge(
    row: ET.Element,
    frame: _PngFrame | None,
    viewport_bounds: tuple[int, int, int, int] | None,
    screenshot_issue: str | None,
) -> tuple[bool | None, str]:
    """核对姓名行右上角 badge overlay 与配对截图中的红色面积。"""

    if frame is None:
        return None, screenshot_issue or "screenshot_unavailable"
    badges = [node for node in row.iter() if _resource_suffix(node) == "badge_view"]
    if len(badges) != 1:
        return None, "badge_container_ambiguous"
    badge_bounds = _parse_bounds(badges[0].attrib.get("bounds"))
    row_bounds = _parse_bounds(row.attrib.get("bounds"))
    if badge_bounds is None or row_bounds is None:
        return None, "badge_bounds_unavailable"
    if (
        badge_bounds[0] < row_bounds[0] or badge_bounds[1] < row_bounds[1]
        or badge_bounds[2] > row_bounds[2] or badge_bounds[3] > row_bounds[3]
        or (viewport_bounds is not None and (
            badge_bounds[0] < viewport_bounds[0] or badge_bounds[1] < viewport_bounds[1]
            or badge_bounds[2] > viewport_bounds[2] or badge_bounds[3] > viewport_bounds[3]
        ))
    ):
        return None, "badge_clipped_or_misaligned"
    overlays = []
    for child in row.iter():
        if child is row or child is badges[0]:
            continue
        class_name = child.attrib.get("class", "").rsplit(".", 1)[-1]
        bounds = _parse_bounds(child.attrib.get("bounds"))
        if (
            class_name == "TextView" and bounds is not None
            and child.attrib.get("visible-to-user", "true").casefold() != "false"
            and badge_bounds[2] - bounds[2] <= 3
            and abs(bounds[1] - badge_bounds[1]) <= 3
            and bounds[0] >= badge_bounds[0] and bounds[3] <= badge_bounds[3]
            and 14 <= bounds[2] - bounds[0] <= 60
            and 14 <= bounds[3] - bounds[1] <= 60
        ):
            overlays.append(bounds)
    if len(overlays) > 1:
        return None, "badge_overlay_ambiguous"
    if len(overlays) == 1:
        region = overlays[0]
    else:
        # 精确的小角标容器（非包住头像的大空容器）可直接作为红点/计数区域；
        # 大容器或空容器仍无法定位，既不能判未读，也不能据空白判已读。
        area = (badge_bounds[2] - badge_bounds[0]) * (badge_bounds[3] - badge_bounds[1])
        if area <= 0 or area > 4096:
            return None, "badge_subcontrol_unavailable"
        region = badge_bounds
    try:
        pixels = _red_pixels(frame, region)
    except ValueError:
        # 非法行过滤器等惰性解码错误收敛为截图级证据，不冒出列表解析。
        return None, "screenshot_invalid"
    if pixels is None:
        return None, "badge_image_region_invalid"
    red, area = pixels
    # 标注正例约 1.4k 红像素，未标注顶行约 0.28k；30% 且至少 500 像素只确认完整角标。
    if red >= 500 and red * 100 >= area * 30:
        return True, "screenshot_red_badge"
    return None, "no_visible_unread_marker" if red == 0 else "badge_image_not_conclusive"


def _summary_from_row(
    row: ET.Element,
    index: int,
    *,
    frame: _PngFrame | None,
    viewport_bounds: tuple[int, int, int, int] | None,
    screenshot_issue: str | None,
    filter_source: str | None,
) -> ConversationSummary:
    """把一个 XML 行转换为会话事实，重复文本仍保留为不同顺序项。"""

    labels = _all_labels(row)
    explicit_contact = _field_by_marker(row, ("contact_name", "boss_name", "recruiter_name"))
    company = _field_by_marker(row, ("company", "公司"))
    job = _field_by_marker(row, ("job", "position", "职位", "岗位"))
    if company is None and job and job.count(" | ") == 1 and any(
        _resource_suffix(node) == "tv_position" and node.get("text") == job
        for node in row.iter()
    ):
        employer, position = (part.strip() for part in job.split(" | "))
        if employer and position:
            company, job = employer, position
    row_kind = " ".join(
        value for name in ("kind", "category", "conversation-type")
        if (value := row.attrib.get(name, "").strip().casefold())
    )
    if explicit_contact is None and (company or job or row_kind in {"hr", "recruiter"}):
        explicit_contact = _field_by_marker(row, ("tv_name",))
    contact = explicit_contact or _field_by_marker(row, ("tv_name",)) or (
        labels[0] if labels and (company or job or row_kind in {"hr", "recruiter"}) else None
    )
    timestamp_text = _list_time(row)
    preview = _field_by_marker(row, ("tv_msg",))
    message_id = sha256(preview.encode("utf-8")).hexdigest() if preview else None
    # 系统标记只看非预览标题字段；明确 HR 结构字段优先于可见标记，只有显式
    # system/notification 行类型始终优先判为 SYSTEM。
    visible_system_marker = _has_system_marker(_system_marker_labels(row))
    hr_structure = bool(explicit_contact or company or job or row_kind in {"hr", "recruiter"})
    kind_evidence: list[str] = []
    if row_kind in {"system", "notification"}:
        kind_evidence.append("explicit_system_type")
        kind = ConversationKind.SYSTEM
    elif hr_structure:
        kind = ConversationKind.HR
        if explicit_contact:
            kind_evidence.append("explicit_contact_field")
        if company:
            kind_evidence.append("explicit_company_field")
        if job:
            kind_evidence.append("explicit_job_field")
        if row_kind in {"hr", "recruiter"}:
            kind_evidence.append("explicit_hr_type")
    elif visible_system_marker:
        kind_evidence.append("visible_system_marker")
        kind = ConversationKind.SYSTEM
    else:
        kind = ConversationKind.UNKNOWN
        kind_evidence.append("no_explicit_hr_or_system_evidence")
    xml_unread, unread_count, xml_evidence = _badge(row)
    visual_unread, visual_evidence = _visual_badge(
        row, frame, viewport_bounds, screenshot_issue,
    )
    if xml_unread is False and visual_unread is True:
        unread, unread_evidence = None, "conflicting_xml_and_screenshot_evidence"
    elif xml_evidence == "conflicting_unread_markers":
        unread, unread_evidence = None, xml_evidence
    elif xml_unread is not None:
        unread, unread_evidence = xml_unread, xml_evidence
    else:
        unread, unread_evidence = visual_unread, visual_evidence
    bounds = _row_bounds(row, viewport_bounds)
    row_fields = {_resource_suffix(node) for node in row.iter()}
    complete_row = (
        sum(_resource_suffix(node) == "tv_name" for node in row.iter()) == 1
        and "tv_msg" in row_fields
        and bool({"tv_time", "tv_time_v2"} & row_fields)
    )
    if bounds is not None and viewport_bounds is not None:
        complete_row = complete_row and (
            bounds[0] >= viewport_bounds[0] and bounds[1] >= viewport_bounds[1]
            and bounds[2] <= viewport_bounds[2] and bounds[3] <= viewport_bounds[3]
            and bounds[3] - bounds[1] >= 100
        )
    if not complete_row:
        unread, unread_evidence = None, "row_incomplete_or_clipped"
    locator = f"bounds:{','.join(str(value) for value in bounds)}" if bounds else f"row:{index}"
    row_evidence = []
    resource = row.attrib.get("resource-id", "").strip()
    if resource:
        row_evidence.append(f"container_resource_id:{resource}")
    if message_id:
        row_evidence.append("preview_message_hash")
    if bounds:
        row_evidence.append("visible_bounds")
    if not bounds:
        row_evidence.append("viewport_row_order_only")
    if not complete_row:
        row_evidence.append("row_incomplete_or_clipped")
    row_evidence.append("screenshot_xml_paired" if frame is not None else "screenshot_unavailable")
    ref = ConversationRef(
        message_id=message_id,
        contact=contact,
        company=company,
        job=job,
        locator=locator,
    )
    return ConversationSummary(
        ref=ref,
        preview=preview,
        timestamp_text=timestamp_text,
        timestamp=timestamp_text,
        unread=unread,
        unread_count=unread_count,
        kind=kind,
        bounds=bounds,
        raw_labels=labels,
        unread_evidence=unread_evidence,
        kind_evidence=tuple(kind_evidence),
        row_evidence=tuple(row_evidence),
        filter_source=filter_source,
    )


def _mark_ambiguity(items: tuple[ConversationSummary, ...]) -> tuple[ConversationSummary, ...]:
    """标记相同可见身份的重复行，不折叠其出现次数和顺序。"""

    identities: dict[tuple[str, ...], int] = {}
    for item in items:
        identity = conversation_identity(item.ref)
        if identity is not None:
            identities[identity] = identities.get(identity, 0) + 1
    return tuple(
        replace(item, ref=replace(item.ref, identity_ambiguous=True))
        if identities.get(conversation_identity(item.ref), 0) > 1
        else item
        for item in items
    )


def _list_page(
    page: PageState,
    xml: str,
    *,
    screenshot: bytes | None = None,
    screenshot_issue: str | None = None,
    filter_source: str | None = None,
) -> ListPage[ConversationSummary]:
    """解析配对的列表 XML/截图，保留筛选来源与不确定角标状态。"""

    root, _, parents = _tree(xml)
    rows = _row_candidates(root, parents)
    frame = None
    if screenshot is not None:
        try:
            frame = _decode_png(screenshot)
        except (ValueError, zlib.error, struct.error):
            screenshot_issue = "screenshot_invalid"
    listing = next((node for node in root.iter() if (
        node.attrib.get("class", "").rsplit(".", 1)[-1] == "RecyclerView"
        or _resource_suffix(node) == "recyclerview"
    )), None)
    viewport_bounds = _parse_bounds(listing.attrib.get("bounds")) if listing is not None else None
    if frame is not None:
        root_bounds = _parse_bounds(root.attrib.get("bounds"))
        if root_bounds is None:
            root_bounds = next((_parse_bounds(node.attrib.get("bounds")) for node in root.iter()
                                if _parse_bounds(node.attrib.get("bounds")) == (0, 0, frame.width, frame.height)), None)
        if root_bounds is not None and root_bounds != (0, 0, frame.width, frame.height):
            frame = None
            screenshot_issue = "screenshot_xml_size_mismatch"
    active = _filter_active(root)
    filter_absent = listing is not None and not any(
        _resource_suffix(node) == "tv_filter" and node.get("visible-to-user") != "false"
        for node in root.iter()
    ) and not any(_resource_suffix(node) == "ll_filter_container" for node in root.iter())
    if filter_source is not None:
        source = filter_source
    elif active is True:
        source = "existing_filter"
    elif active is False:
        source = "unfiltered"
    else:
        source = "filter_state_unknown"
    filter_mode = source if source in {"all", "unread", "read"} else (
        ConversationFilterMode.ALL.value if active is False else None
    )
    items = _mark_ambiguity(tuple(
        _summary_from_row(
            row, index, frame=frame, viewport_bounds=viewport_bounds,
            screenshot_issue=screenshot_issue, filter_source=source,
        )
        for index, row in enumerate(rows)
    ))
    viewport = listing.attrib.get("resource-id") if listing is not None else None
    if viewport is None and listing is not None:
        viewport = listing.attrib.get("bounds")
    top_evidence, bottom_evidence = _boundary_evidence(root, rows, viewport_bounds)
    signature = repr(tuple(
        (
            item.ref.message_id,
            item.ref.contact,
            item.ref.company,
            item.ref.job,
            item.preview,
            item.timestamp_text,
            item.unread,
            item.unread_count,
            item.kind,
            item.raw_labels,
        )
        for item in items
    )).encode("utf-8")
    return ListPage(
        items=items,
        viewport_id=sha256(signature).hexdigest(),
        viewport=viewport,
        top_evidence=top_evidence,
        bottom_evidence=bottom_evidence,
        top_reached=None if top_evidence is None else top_evidence == "top_visible",
        bottom_reached=None if bottom_evidence is None else bottom_evidence == "bottom_visible",
        filter_mode=filter_mode,
        filter_active=active,
        filter_source=source,
        status_evidence=("filter_control_absent",) if filter_absent else (),
        page=page,
        ui_xml=xml,
        screenshot=screenshot if frame is not None else None,
    )


def parse_conversation_list(
    page: PageState,
    xml: str,
    *,
    screenshot: bytes | None = None,
    screenshot_issue: str | None = None,
    filter_source: str | None = None,
) -> ListPage[ConversationSummary]:
    """解析调用方已取得的列表页面证据，不访问设备，也不声称页面仍然新鲜。

    供工作流在同一动作返回的 ``after`` 截图上重建视口，避免为同一页面重复读取
    设备。``page`` 必须是 ``PageState``，``xml`` 必须是非空 ``str``；截图按
    ``_list_page`` 既有规则做配对校验。解析结果与直接读取该页面一致，但本函数
    不重新采集，也不证明距上次读取的页面变化。
    """

    if not isinstance(page, PageState):
        raise ValueError("page must be a PageState")
    if not isinstance(xml, str) or not xml.strip():
        raise ValueError("xml must be a non-empty str")
    return _list_page(
        page, xml, screenshot=screenshot, screenshot_issue=screenshot_issue,
        filter_source=filter_source,
    )


def _require_messages(
    actions: BossActions, page: PageState, operation_id: str
) -> None:
    """要求当前页面是已识别的消息列表。"""

    if page.kind != PageKind.MESSAGES:
        raise _error(actions, "unsupported_page", operation_id, page)


def _reusable_list_snapshot(
    actions: BossActions,
    before: tuple[PageState, str | None] | None,
    *,
    deadline: float,
    operation_id: str,
) -> tuple[PageState, str] | None:
    """核对前台包与 Activity 后复用调用方刚读到的列表 XML；任一不符返回 None。

    仅接受消息列表页、BOSS 包且非空 XML；通过一次前台读取核对包名与 Activity
    仍与 ``before`` 一致，并用最新 XML 重新分类确认仍是消息列表。不读取整页、
    不声称 XML 在核对后仍新鲜；不满足时由调用方回退完整读取。
    """

    if not (isinstance(before, tuple) and len(before) == 2):
        return None
    page, xml = before
    if (
        not isinstance(page, PageState)
        or page.kind != PageKind.MESSAGES
        or page.package != actions.boss_package
        or not isinstance(xml, str)
        or not xml.strip()
    ):
        return None
    try:
        foreground = actions.device.get_foreground_app(
            timeout_s=_remaining(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
    except DeviceError:
        return None
    if (
        foreground.package != actions.boss_package
        or foreground.activity != page.activity
    ):
        return None
    try:
        classified = navigation._classify_ui(
            foreground.package, foreground.activity, xml,
            boss_package=actions.boss_package,
        )
    except ValueError:
        return None
    if classified.kind != PageKind.MESSAGES:
        return None
    return page, xml


def _screenshot_pairs_with_xml(xml: str, screenshot: bytes) -> bool:
    """判断新鲜截图能否与列表 XML 配对；格式或尺寸不符时返回 False。"""

    try:
        frame = _decode_png(screenshot)
        root, _, _ = _tree(xml)
    except (ValueError, zlib.error, struct.error, ET.ParseError):
        return False
    root_bounds = _parse_bounds(root.attrib.get("bounds"))
    if root_bounds is None:
        root_bounds = next((
            _parse_bounds(node.attrib.get("bounds")) for node in root.iter()
            if _parse_bounds(node.attrib.get("bounds")) == (0, 0, frame.width, frame.height)
        ), None)
    return root_bounds is None or root_bounds == (0, 0, frame.width, frame.height)


def _read_list_snapshot(
    actions: BossActions,
    deadline: float,
    operation_id: str,
    *,
    filter_source: str | None = None,
    include_screenshot: bool = True,
    before: tuple[PageState, str | None] | None = None,
) -> ListPage[ConversationSummary]:
    """读取相邻时刻的列表 XML 与截图；截图失败只使视觉未读证据变 unknown。

    ``include_screenshot=False`` 时跳过截图读取，未读视觉证据按既有“截图不可用”
    路径降级为 ``screenshot_skipped``，仅列表结构与身份可用。``before`` 可选传入
    刚返回列表时读到的页面与 XML：核对前台包与 Activity 后复用该 XML，仍重新
    截图并按配对条件校验；缺失、类型不符、前台/页面变化、截图或配对失败一律
    回退完整读取，绝不复用陈旧截图。
    """

    reused = _reusable_list_snapshot(
        actions, before, deadline=deadline, operation_id=operation_id,
    )
    if reused is not None:
        page, xml = reused
        if include_screenshot:
            try:
                screenshot = actions.device.screenshot(
                    timeout_s=_remaining(actions, deadline, operation_id, page),
                    parent_operation_id=operation_id,
                )
            except DeviceError:
                screenshot = None
            if screenshot is not None and _screenshot_pairs_with_xml(xml, screenshot):
                return _list_page(
                    page, xml, screenshot=screenshot,
                    filter_source=filter_source,
                )
        else:
            return _list_page(
                page, xml, screenshot=None, screenshot_issue="screenshot_skipped",
                filter_source=filter_source,
            )
    page, xml = _read_page(actions, deadline, operation_id)
    _require_messages(actions, page, operation_id)
    if xml is None:
        raise _error(actions, "invalid_page", operation_id, page)
    screenshot: bytes | None = None
    screenshot_issue: str | None = None
    if include_screenshot:
        try:
            screenshot = actions.device.screenshot(
                timeout_s=_remaining(actions, deadline, operation_id, page),
                parent_operation_id=operation_id,
            )
        except DeviceError:
            screenshot_issue = "screenshot_read_failed"
    else:
        screenshot_issue = "screenshot_skipped"
    return _list_page(
        page, xml, screenshot=screenshot, screenshot_issue=screenshot_issue,
        filter_source=filter_source,
    )


def _unique_control_point(xml: str, resource_id: str, expected_text: str) -> tuple[int, int] | None:
    """按唯一 resource-id 与标签定位当前页面控件中心。"""

    root = ET.fromstring(xml)
    matches = [
        node for node in root.iter()
        if _resource_suffix(node) == resource_id.casefold()
        and node.attrib.get("visible-to-user", "true").casefold() != "false"
        and node.attrib.get("text", "").strip() == expected_text
    ]
    if len(matches) != 1:
        return None
    bounds = _parse_bounds(matches[0].attrib.get("bounds"))
    if bounds is None:
        return None
    return (bounds[0] + bounds[2]) // 2, (bounds[1] + bounds[3]) // 2


def _option_node(root: ET.Element, label: str) -> tuple[ET.Element, ET.Element] | None:
    """返回筛选面板容器内唯一的可见消息状态选项及其文案节点。"""

    containers = [
        node for node in root.iter()
        if _resource_suffix(node) == "ll_filter_container"
    ]
    scopes = containers or [root]
    options: list[tuple[ET.Element, ET.Element]] = []
    for scope in scopes:
        for option in scope.iter():
            if _resource_suffix(option) != "ll_options":
                continue
            if option.attrib.get("visible-to-user", "true").casefold() == "false":
                continue
            names = [child for child in option.iter() if (
                _resource_suffix(child) == "tv_option_name"
                and child.attrib.get("visible-to-user", "true").casefold() != "false"
                and child.attrib.get("text", "").strip() == label
            )]
            if len(names) == 1:
                options.append((option, names[0]))
    return options[0] if len(options) == 1 else None


def _is_selected(root: ET.Element, node: ET.Element) -> bool:
    """仅接受筛选项或其父选项节点显式报告的 selected/checked 状态。"""

    parents = {child: parent for parent in root.iter() for child in parent}
    current: ET.Element | None = node
    while current is not None:
        if any(current.attrib.get(name, "").strip().casefold() in {"true", "1", "selected", "checked"}
               for name in ("selected", "checked")):
            return True
        if _resource_suffix(current) == "ll_filter_container":
            break
        current = parents.get(current)
    return False


def _tap_control(
    actions: BossActions,
    point: tuple[int, int],
    page: PageState,
    deadline: float,
    operation_id: str,
    *,
    effect: bool = False,
) -> None:
    """在当前画面范围内点击一个已由 XML 唯一定位的控件。"""

    try:
        size = actions.device.get_screen_size(
            timeout_s=_remaining(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
        if not (0 <= point[0] < size.width and 0 <= point[1] < size.height):
            raise _error(actions, "target_out_of_bounds", operation_id, page, effect=effect)
        actions.device.tap(
            point[0], point[1],
            timeout_s=_remaining(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
    except DeviceError as error:
        raise _error(actions, error.reason, operation_id, page, effect=effect, device_error=error) from error


def _filter_panel_absent(root: ET.Element) -> bool:
    """判断当前 XML 里没有已展开的筛选面板容器。"""

    return all(_resource_suffix(node) != "ll_filter_container" for node in root.iter())


def _wait_for_filter_option(
    actions: BossActions,
    target: str,
    deadline: float,
    operation_id: str,
) -> tuple[PageState, str | None, bool]:
    """在一次约 10 秒窗口内轮询，直到目标选项出现或窗口耗尽。"""

    poll_deadline = min(deadline, time.monotonic() + _FILTER_PANEL_WAIT_SECONDS)
    page, xml = _read_page(actions, deadline, operation_id)
    while True:
        # 只有目标选项真正出现才算打开成功；容器出现但选项未渲染时继续轮询。
        if page.kind != PageKind.MESSAGES or not xml:
            return page, xml, False
        if _option_node(ET.fromstring(xml), target) is not None:
            return page, xml, True
        wait = poll_deadline - time.monotonic()
        if wait <= 0:
            return page, xml, False
        time.sleep(min(_FILTER_PANEL_POLL_INTERVAL, wait))
        # 睡眠后窗口已耗尽就不再派发读取，避免用总预算做一次注定超时的读取。
        if poll_deadline - time.monotonic() <= 0:
            return page, xml, False
        page, xml = _read_page(actions, deadline, operation_id)


def _filter_retry_needed(page: PageState, xml: str | None) -> bool:
    """判断首次窗口未拿到目标选项后，是否还需要重读列表尝试补点。

    只有最近一次读取仍是消息列表、没有面板容器且顶部仍为“筛选”时才可能补点；
    面板已出现、已变“取消筛选”或页面无法确认时都不重复点击，按当前状态继续判断。
    """

    if page.kind != PageKind.MESSAGES or not xml:
        return False
    root = ET.fromstring(xml)
    if not _filter_panel_absent(root):
        return False
    return _unique_control_point(xml, "tv_filter", "筛选") is not None


def _retry_filter_point(
    actions: BossActions,
    deadline: float,
    operation_id: str,
) -> tuple[tuple[int, int] | None, PageState, str | None]:
    """重读列表确认仍为“筛选”且无面板时返回补点坐标；否则沿用当前状态。"""

    page, xml = _read_page(actions, deadline, operation_id)
    if page.kind != PageKind.MESSAGES or not xml:
        return None, page, xml
    if not _filter_panel_absent(ET.fromstring(xml)):
        return None, page, xml
    return _unique_control_point(xml, "tv_filter", "筛选"), page, xml


def _filter_open_summary(xml: str | None, target: str, attempts: int) -> dict[str, object]:
    """生成不含正文的筛选面板失败摘要，供 action parameters 与 trace 定位。"""

    if not xml:
        return {"panel_container": False, "node_count": 0,
                "has_target_option": False, "attempts": attempts}
    root = ET.fromstring(xml)
    nodes = list(root.iter())
    return {
        "panel_container": any(_resource_suffix(node) == "ll_filter_container" for node in nodes),
        "node_count": len(nodes),
        "has_target_option": _option_node(root, target) is not None,
        "attempts": attempts,
    }


def _filter_failure(
    actions: BossActions,
    reason: str,
    operation_id: str,
    page: PageState | None,
    summary: dict[str, object],
) -> BossActionError:
    """构造带脱敏面板摘要的错误，并把摘要写入动作 trace。"""

    error = _error(actions, reason, operation_id, page, effect=True)
    error.parameters = dict(summary)
    actions.device.trace.record(
        level="ERROR",
        operation_id=operation_id,
        operation="boss.set_conversation_filter",
        event="filter_diagnostics",
        parameters=dict(summary),
    )
    return error


def _abandon_filter_panel(
    actions: BossActions,
    page: PageState | None,
    known_xml: str | None,
    deadline: float,
    operation_id: str,
) -> None:
    """未点“确定”前失败时按一次 BACK 关面板，并重读确认回到未应用列表。

    只在最近一次读取确认面板已展开时才按 BACK，避免在普通列表误触返回；
    BACK 失败、前台已不是 BOSS、重读不是消息列表或筛选状态变化时不做进一步
    动作，由调用方保留原错误并标记可能副作用。
    """

    if page is not None and page.package is not None and page.package != actions.boss_package:
        return
    if known_xml is None:
        return
    try:
        known_root = ET.fromstring(known_xml)
    except ET.ParseError:
        return
    if _filter_panel_absent(known_root):
        return
    try:
        actions.device.press_key(
            DeviceKey.BACK,
            timeout_s=_FILTER_CLOSE_BACK_TIMEOUT_S,
            parent_operation_id=operation_id,
        )
    except DeviceError:
        return
    try:
        # 重读只用于确认面板已关闭；即使仍被遮挡也交由调用方保留原错误。
        _read_page(actions, deadline, operation_id)
    except (BossActionError, DeviceError):
        return


def _recover_cancel_control(
    actions: BossActions,
    page: PageState,
    xml: str,
    deadline: float,
    operation_id: str,
) -> tuple[tuple[int, int] | None, PageState, str | None]:
    """``tv_filter`` 缺失可能被筛选面板遮挡：下一层 BACK 后重读一次再定位。

    只在最近读取里确实存在面板容器时按 BACK，避免误关正常列表；重读仍找不到
    取消控件时返回 ``None`` 坐标，由调用方报稳定失败。
    """

    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return None, page, xml
    if _filter_panel_absent(root):
        return None, page, xml
    if page.package is not None and page.package != actions.boss_package:
        return None, page, xml
    try:
        actions.device.press_key(
            DeviceKey.BACK,
            timeout_s=_FILTER_CLOSE_BACK_TIMEOUT_S,
            parent_operation_id=operation_id,
        )
    except DeviceError:
        return None, page, xml
    try:
        new_page, new_xml = _read_page(actions, deadline, operation_id)
    except (BossActionError, DeviceError):
        return None, page, xml
    if new_page.kind != PageKind.MESSAGES or new_xml is None:
        return None, new_page, new_xml
    return _unique_control_point(new_xml, "tv_filter", "取消筛选"), new_page, new_xml


def _filter_content_contradicts(
    mode: ConversationFilterMode,
    listing: ListPage[ConversationSummary],
    before: ListPage[ConversationSummary] | None = None,
) -> bool:
    """核对应用后的列表内容是否仍像旧“全部”视口或与目标筛选语义冲突。"""

    items = tuple(getattr(listing, "items", ()) or ())
    if mode is ConversationFilterMode.UNREAD:
        if any(item.kind == ConversationKind.HR and item.unread is False for item in items):
            return True
        if before is not None and before.filter_active is not True and before is not listing:
            read_identities = {
                conversation_identity(item.ref)
                for item in before.items
                if item.kind == ConversationKind.HR and item.unread is False
            }
            current_identities = {
                conversation_identity(item.ref) for item in items
                if item.kind == ConversationKind.HR
            }
            return bool((read_identities - {None}) & (current_identities - {None}))
    elif mode is ConversationFilterMode.READ:
        if any(item.kind == ConversationKind.HR and item.unread is True for item in items):
            return True
        if before is not None and before.filter_active is not True and before is not listing:
            unread_identities = {
                conversation_identity(item.ref)
                for item in before.items
                if item.kind == ConversationKind.HR and item.unread is True
            }
            current_identities = {
                conversation_identity(item.ref) for item in items
                if item.kind == ConversationKind.HR
            }
            return bool((unread_identities - {None}) & (current_identities - {None}))
    return False


def set_conversation_filter(
    actions: BossActions,
    mode: ConversationFilterMode | str,
    *,
    deadline: float,
    operation_id: str,
    before: ListPage[ConversationSummary] | None = None,
) -> ListPage[ConversationSummary]:
    """核对前台后可复用列表 XML；打开筛选、选择状态、有界等待刷新并确认结果。"""

    try:
        enum_mode: ConversationFilterMode | None = ConversationFilterMode(mode)
    except (TypeError, ValueError):
        enum_mode = None
    if enum_mode is None:
        raise _error(actions, "filter_unavailable", operation_id, None)
    listing = None
    if (before is not None and before.page is not None
            and before.page.kind == PageKind.MESSAGES and before.ui_xml):
        try:
            foreground = actions.device.get_foreground_app(
                timeout_s=_remaining(actions, deadline, operation_id, before.page),
                parent_operation_id=operation_id,
            )
        except DeviceError:
            foreground = None
        if (foreground is not None and foreground.package == actions.boss_package
                and foreground.activity == before.page.activity):
            listing = before
    page, xml = (listing.page, listing.ui_xml) if listing is not None else _read_page(
        actions, deadline, operation_id,
    )
    _require_messages(actions, page, operation_id)
    if xml is None:
        raise _error(actions, "invalid_page", operation_id, page)
    target = _FILTER_LABELS[enum_mode][0]
    point = _unique_control_point(xml, "tv_filter", "筛选")
    if point is None:
        raise _error(actions, "target_unavailable", operation_id, page)
    _tap_control(actions, point, page, deadline, operation_id)
    attempts = 0
    has_option = False
    panel_page, panel_xml = page, xml
    confirmed = False
    try:
        while attempts < _FILTER_OPEN_MAX_ATTEMPTS:
            attempts += 1
            panel_page, panel_xml, has_option = _wait_for_filter_option(
                actions, target, deadline, operation_id,
            )
            if has_option or attempts >= _FILTER_OPEN_MAX_ATTEMPTS:
                break
            if not _filter_retry_needed(panel_page, panel_xml):
                # 面板已出现、已变“取消筛选”或页面无法确认：不再点击，按当前状态继续判断。
                break
            # 仍为“筛选”且无面板：重读列表确认状态后补点一次。
            retry_point, fresh_page, fresh_xml = _retry_filter_point(
                actions, deadline, operation_id,
            )
            if retry_point is None:
                panel_page, panel_xml = fresh_page, fresh_xml
                break
            _tap_control(actions, retry_point, fresh_page, deadline, operation_id)
        if panel_page.kind != PageKind.MESSAGES or panel_xml is None:
            summary = _filter_open_summary(panel_xml, target, attempts)
            raise _filter_failure(
                actions, "filter_panel_unconfirmed", operation_id, panel_page, summary,
            )
        panel_root = ET.fromstring(panel_xml)
        option = _option_node(panel_root, target)
        if option is None:
            summary = _filter_open_summary(panel_xml, target, attempts)
            raise _filter_failure(
                actions, "filter_option_unavailable", operation_id, panel_page, summary,
            )
        option_node, label_node = option
        if not _is_selected(panel_root, option_node):
            option_bounds = _parse_bounds(option_node.attrib.get("bounds"))
            option_bounds = option_bounds or _parse_bounds(label_node.attrib.get("bounds"))
            if option_bounds is None:
                raise _error(actions, "filter_option_unavailable", operation_id, panel_page, effect=True)
            option_point = ((option_bounds[0] + option_bounds[2]) // 2,
                            (option_bounds[1] + option_bounds[3]) // 2)
            _tap_control(actions, option_point, panel_page, deadline, operation_id)
            panel_page, panel_xml = _read_page(actions, deadline, operation_id)
            if panel_page.kind != PageKind.MESSAGES or panel_xml is None:
                raise _error(actions, "filter_selection_unconfirmed", operation_id, panel_page, effect=True)
            panel_root = ET.fromstring(panel_xml)
            option = _option_node(panel_root, target)
            if option is None or not _is_selected(panel_root, option[0]):
                raise _error(actions, "filter_selection_unconfirmed", operation_id, panel_page, effect=True)
        confirm = _unique_control_point(panel_xml, "btn_confirm", "确定")
        if confirm is None:
            raise _error(actions, "filter_confirm_unavailable", operation_id, panel_page, effect=True)
        # 从这里开始视为已进入“确定”阶段：此后任何失败都不再按 BACK。
        confirmed = True
        _tap_control(actions, confirm, panel_page, deadline, operation_id, effect=True)
    except BossActionError as error:
        error.page = error.page or panel_page
        if not confirmed:
            # 已经点过“筛选”，失败前先尽量关掉面板；无论 BACK 是否成功都保留可能副作用。
            _abandon_filter_panel(actions, error.page, panel_xml, deadline, operation_id)
        error.effect_may_have_occurred = True
        raise
    result: ListPage[ConversationSummary] | None = None
    content_unconfirmed = False
    for attempt in range(_FILTER_APPLY_MAX_READS):
        try:
            result = _read_list_snapshot(
                actions, deadline, operation_id, filter_source=enum_mode.value,
            )
        except BossActionError as error:
            error.effect_may_have_occurred = True
            raise
        if result.filter_active is not True:
            content_unconfirmed = False
        elif _filter_content_contradicts(enum_mode, result, before):
            content_unconfirmed = True
        else:
            content_unconfirmed = False
            break
        if attempt + 1 >= _FILTER_APPLY_MAX_READS:
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(_FILTER_APPLY_POLL_INTERVAL, remaining))
    assert result is not None
    if result.filter_active is not True:
        raise _error(actions, "filter_application_unconfirmed", operation_id, result.page, effect=True)
    actions._conversation_filter_source = enum_mode.value
    evidence = [
        "filter_option_selected", "filter_confirm_clicked", "filter_applied_cancel_control",
    ]
    if content_unconfirmed:
        evidence.append("filter_content_unconfirmed")
    return replace(
        result,
        filter_mode=enum_mode.value,
        status_evidence=result.status_evidence + tuple(evidence),
        page=result.page,
    )


def read_conversation_list(
    actions: BossActions,
    *,
    deadline: float,
    operation_id: str,
    include_screenshot: bool = True,
    before: tuple[PageState, str | None] | None = None,
) -> ListPage[ConversationSummary]:
    """成对读取当前列表 XML/截图，并保留实际筛选来源。

    ``include_screenshot=False`` 时跳过截图读取，只返回列表结构与身份，未读视觉
    证据降级为 ``screenshot_skipped``；默认保持成对读取行为不变。``before`` 可选
    传入刚返回列表时读到的页面与 XML，核对前台后复用 XML 并用新鲜截图完成配对；
    任一守卫不满足即回退完整读取。
    """

    return _read_list_snapshot(
        actions, deadline, operation_id,
        filter_source=getattr(actions, "_conversation_filter_source", None),
        include_screenshot=include_screenshot,
        before=before,
    )


def restore_conversation_filter(
    actions: BossActions,
    *,
    original_active: bool,
    deadline: float,
    operation_id: str,
    before: ListPage[ConversationSummary] | None = None,
) -> ListPage[ConversationSummary]:
    """恢复原筛选状态；核对前台后复用列表证据，取消后仍新读列表验证。"""

    listing = None
    if (before is not None and before.page is not None
            and before.page.kind == PageKind.MESSAGES and before.ui_xml):
        try:
            foreground = actions.device.get_foreground_app(
                timeout_s=_remaining(actions, deadline, operation_id, before.page),
                parent_operation_id=operation_id,
            )
        except DeviceError:
            foreground = None
        if (foreground is not None and foreground.package == actions.boss_package
                and foreground.activity == before.page.activity):
            listing = before
    if listing is None:
        listing = _read_list_snapshot(actions, deadline, operation_id)
    if original_active:
        if listing.filter_active is not True:
            raise _error(actions, "filter_original_state_changed", operation_id, listing.page)
        actions._conversation_filter_source = listing.filter_source
        return replace(listing, status_evidence=listing.status_evidence + ("original_filter_preserved",))
    if listing.filter_active is False:
        actions._conversation_filter_source = "unfiltered"
        return replace(
            listing, filter_mode="all", filter_source="unfiltered",
            status_evidence=listing.status_evidence + ("original_unfiltered_state_restored",),
        )
    page, xml = listing.page, listing.ui_xml
    try:
        point = _unique_control_point(xml, "tv_filter", "取消筛选") if xml else None
    except ET.ParseError:
        point = None
    if point is None:
        page, xml = _read_page(actions, deadline, operation_id)
        _require_messages(actions, page, operation_id)
        if xml is None:
            raise _error(actions, "invalid_page", operation_id, page)
        point = _unique_control_point(xml, "tv_filter", "取消筛选")
    if point is None:
        # 取消控件可能被仍展开的筛选面板遮挡：下一层 BACK 后重读一次再定位。
        point, page, xml = _recover_cancel_control(
            actions, page, xml, deadline, operation_id,
        )
    if point is None:
        raise _error(actions, "filter_cancel_control_unavailable", operation_id, page)
    _tap_control(actions, point, page, deadline, operation_id, effect=True)
    try:
        restored = _read_list_snapshot(
            actions, deadline, operation_id, filter_source="unfiltered",
            include_screenshot=False,
        )
    except BossActionError as error:
        error.effect_may_have_occurred = True
        raise
    if restored.filter_active is not False:
        raise _error(actions, "filter_restore_unconfirmed", operation_id, restored.page, effect=True)
    actions._conversation_filter_source = "unfiltered"
    return replace(
        restored, filter_mode="all", filter_source="unfiltered",
        status_evidence=restored.status_evidence + (
            "filter_cancelled_once", "original_unfiltered_state_restored",
        ),
    )


def _swipe(
    actions: BossActions,
    page: PageState,
    *,
    direction: str,
    deadline: float,
    operation_id: str,
    swipe_fraction: float | None = None,
) -> None:
    """按内容方向滚动：down 浏览下方内容（手势上滑），up 浏览上方内容。

    ``swipe_fraction`` 为可选手势纵向跨度占屏幕高度比例（0.1–0.5），以屏幕
    中心对称缩放；未指定时保持既有 25%–75% 跨度。清理跨屏连续性遍历用更小
    跨度以保留相邻视口重叠，既有调用默认行为不变。
    """

    if direction not in {"up", "down"}:
        raise ValueError("direction must be up or down")
    if swipe_fraction is not None and (
        isinstance(swipe_fraction, bool)
        or not isinstance(swipe_fraction, (int, float))
        or not 0.1 <= swipe_fraction <= 0.5
    ):
        raise ValueError("swipe_fraction must be between 0.1 and 0.5")
    try:
        size = actions.device.get_screen_size(
            timeout_s=_remaining(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
        x = size.width // 2
        if swipe_fraction is None:
            top = max(1, int(size.height * 0.25))
            bottom = max(top + 1, int(size.height * 0.75))
        else:
            span = max(1, int(size.height * swipe_fraction))
            top = max(1, (size.height - span) // 2)
            bottom = min(size.height - 1, max(top + 1, top + span))
        # 内容向下/后续：手指上滑；内容向上/较早：手指下滑。
        y1, y2 = (bottom, top) if direction == "down" else (top, bottom)
        actions.device.swipe(
            x, y1, x, y2, 800 if page.kind == PageKind.MESSAGES else 300,
            timeout_s=_remaining(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
    except DeviceError as error:
        raise _error(actions, error.reason, operation_id, page, device_error=error) from error


def scroll_conversations(
    actions: BossActions,
    direction: str,
    *,
    deadline: float,
    operation_id: str,
    before: ListPage[ConversationSummary] | None = None,
    swipe_count: int = 1,
    swipe_fraction: float | None = None,
) -> ListPage[ConversationSummary]:
    """按内容方向滚动会话列表并读取最终视口；down 表示浏览下方（较新）内容。

    ``swipe_count`` 必须为 1 到 4 的整数（默认 1，保持既有单次滚动行为）：
    连续执行该次数的手势后只读取一个最终视口，不逐次读取中间视口，供清理
    批次快速归位最旧端时有界批量上滑。``swipe_fraction`` 为 0.1–0.5 的手势
    跨度比例，用于清理跨屏连续性遍历的小步滚动；未传保持既有 25%–75% 手势。
    传入 ``before``（刚消费的当前视口）时跳过滚动前的重新读取，直接用其计算
    changed/overlap/filter_source；调用方须保证 ``before`` 的 filter_source 与
    filter_active 仍与当前屏幕一致。未传时行为与现行完全一致（先重新读取）。
    """

    if direction not in {"up", "down"}:
        raise ValueError("direction must be up or down")
    if type(swipe_count) is not int or not 1 <= swipe_count <= 4:
        raise ValueError("swipe_count must be an integer between 1 and 4")
    if swipe_fraction is not None and (
        isinstance(swipe_fraction, bool)
        or not isinstance(swipe_fraction, (int, float))
        or not 0.1 <= swipe_fraction <= 0.5
    ):
        raise ValueError("swipe_fraction must be between 0.1 and 0.5")
    if before is None:
        before = _read_list_snapshot(
            actions, deadline, operation_id,
            filter_source=getattr(actions, "_conversation_filter_source", None),
        )
    page = before.page
    assert page is not None
    for _ in range(swipe_count):
        _swipe(
            actions, page, direction=direction, deadline=deadline,
            operation_id=operation_id, swipe_fraction=swipe_fraction,
        )
    try:
        new_page, xml = _read_page(actions, deadline, operation_id)
    except BossActionError as error:
        error.page = error.page or page
        error.effect_may_have_occurred = True
        raise
    if new_page.kind != PageKind.MESSAGES:
        raise _error(actions, "navigation_not_confirmed", operation_id, new_page, effect=True)
    if xml is None:
        raise _error(actions, "invalid_page", operation_id, new_page, effect=True)
    screenshot: bytes | None = None
    screenshot_issue: str | None = None
    try:
        screenshot = actions.device.screenshot(
            timeout_s=_remaining(actions, deadline, operation_id, new_page),
            parent_operation_id=operation_id,
        )
    except DeviceError:
        screenshot_issue = "screenshot_read_failed"
    after = _list_page(
        new_page, xml, screenshot=screenshot, screenshot_issue=screenshot_issue,
        filter_source=before.filter_source,
    )
    overlap, overlap_complete = _conversation_overlap(before.items, after.items)
    changed = before.viewport_id != after.viewport_id
    evidence = after.status_evidence + (
        "scroll_content_changed" if changed else "scroll_no_content_change",
    )
    return replace(
        after,
        changed=changed,
        overlap_refs=overlap,
        overlap_complete=overlap_complete,
        status_evidence=evidence,
    )


def conversation_identity(ref: ConversationRef) -> tuple[str, ...] | None:
    """按公司+联系人定位；缺公司但有职位时按联系人+职位定位；再缺职位时按联系人+列表预览 SHA-256 定位。"""

    contact = " ".join((ref.contact or "").split())
    company = " ".join((ref.company or "").split())
    job = " ".join((ref.job or "").split())
    if contact and company:
        return ("fields", company, contact)
    if contact and job:
        return ("job", contact, job)
    if contact and ref.message_id:
        return ("message", contact, ref.message_id)
    return None


def _conversation_overlap(
    before: tuple[ConversationSummary, ...], after: tuple[ConversationSummary, ...]
) -> tuple[tuple[ConversationRef, ...], bool]:
    """返回跨视口唯一可核对的会话身份，并标记身份覆盖是否完整。"""

    before_keys = tuple(conversation_identity(item.ref) for item in before)
    after_keys = tuple(conversation_identity(item.ref) for item in after)
    complete = bool(before_keys and after_keys) and all(
        key is not None
        and before_keys.count(key) == 1
        and after_keys.count(key) == 1
        for key in before_keys + after_keys
    )
    matches = tuple(
        item.ref
        for item, key in zip(before, before_keys)
        if key is not None
        and before_keys.count(key) == 1
        and after_keys.count(key) == 1
    )
    return matches, complete


def matches_conversation_ref(summary: ConversationSummary, ref: ConversationRef | str) -> bool:
    """复用统一会话身份匹配；字段完整度不同的新旧引用可按联系人+预览精确回退匹配，仅联系人字符串保留兼容查找。"""

    if isinstance(ref, str):
        return ref == summary.ref.contact
    identity = conversation_identity(ref)
    if identity is not None and conversation_identity(summary.ref) == identity:
        return True
    # 跨层级回退：旧引用只有预览哈希、当前行已有职位（或反之）时身份层级不同，
    # 仍可用联系人+预览精确匹配；但任一已给出的公司/职位与当前行冲突时不匹配。
    def _norm(value: str | None) -> str:
        """归一联系人、公司与职位字段后比较。"""

        return " ".join((value or "").split())

    target, current = ref, summary.ref
    if not _norm(target.contact) or _norm(target.contact) != _norm(current.contact):
        return False
    if not target.message_id or target.message_id != current.message_id:
        return False
    if _norm(target.company) and _norm(current.company) and _norm(target.company) != _norm(current.company):
        return False
    if _norm(target.job) and _norm(current.job) and _norm(target.job) != _norm(current.job):
        return False
    return True


def _message_direction(node: ET.Element) -> MessageDirection:
    """从显式方向属性、左右样式或发送者标签读取消息方向。"""

    descendants = tuple(node.iter())
    bubble = next((child for child in descendants if child.attrib.get("resource-id", "").endswith("/tv_content_text")), None)
    if bubble is None:
        bubble = next((child for child in descendants if _resource_suffix(child) == "ll_card_view"), None)
    if _resource_suffix(node) == "tv_text":
        return MessageDirection.SYSTEM
    avatar = next((child for child in descendants if child.attrib.get("resource-id", "").endswith("/iv_avatar")), None)
    if bubble is not None and avatar is not None:
        bubble_bounds = _parse_bounds(bubble.attrib.get("bounds"))
        avatar_bounds = _parse_bounds(avatar.attrib.get("bounds"))
        if bubble_bounds and avatar_bounds:
            if avatar_bounds[0] >= bubble_bounds[2]:
                return MessageDirection.OUTBOUND
            if avatar_bounds[2] <= bubble_bounds[0]:
                return MessageDirection.INBOUND
    directions = tuple(child.attrib.get("direction", "").strip().casefold() for child in descendants)
    senders = tuple(
        child.attrib.get(name, "").strip().casefold()
        for child in descendants for name in ("from", "sender")
    )
    marker = " ".join(
        child.attrib.get(name, "") for child in descendants for name in ("resource-id", "class")
    ).casefold()
    if any(any(token in value for token in ("outbound", "outgoing", "sent", "我方")) for value in directions) or any(
        any(token in value for token in ("我方", "我：", "我:", "outbound", "outgoing", "sent"))
        for value in senders
    ) or any(token in marker for token in ("outbound", "outgoing", "sent", "right")):
        return MessageDirection.OUTBOUND
    if any(any(token in value for token in ("inbound", "incoming", "received", "对方")) for value in directions) or any(
        sender in {"hr", "recruiter", "inbound", "incoming", "received", "对方"} for sender in senders
    ) or any(token in marker for token in ("inbound", "incoming", "received", "left")):
        return MessageDirection.INBOUND
    if any("system" in value or "系统" in value for value in directions) or any(
        sender in {"system", "系统"} for sender in senders
    ) or any(token in marker for token in ("system", "系统")):
        return MessageDirection.SYSTEM
    return MessageDirection.UNKNOWN


def _message_type(node: ET.Element, labels: tuple[str, ...]) -> MessageType:
    """从 UI 资源或内容类型识别文本、卡片、图片和语音消息。

    卡片容器内也可能使用 ``tv_content_text`` 承载标题/正文；先按卡片资源与
    语义标记归类，避免本系统顶部动作产生的出站卡片被误当作人工文本气泡。
    """

    marker = " ".join(
        child.attrib.get(name, "")
        for child in node.iter() for name in ("type", "resource-id", "class")
    ).casefold()
    accessibility_type = node.attrib.get("content-desc", "").strip().casefold()
    if accessibility_type in {"card", "job card", "职位卡", "职位卡片"} or any(
        token in marker for token in ("card", "职位卡", "job_card")
    ):
        return MessageType.CARD
    if any(child.attrib.get("resource-id", "").endswith("/tv_content_text") for child in node.iter()):
        return MessageType.TEXT
    if accessibility_type in {"image", "图片", "photo"} or any(
        token in marker for token in ("image", "图片", "photo")
    ):
        return MessageType.IMAGE
    if accessibility_type in {"voice", "语音", "audio"} or any(
        token in marker for token in ("voice", "语音", "audio")
    ):
        return MessageType.VOICE
    if labels:
        return MessageType.TEXT
    return MessageType.UNKNOWN


def _message_nodes(root: ET.Element) -> tuple[ET.Element, ...]:
    """收集聊天气泡或消息容器，保留重复正文的顺序。"""

    recycler = next((node for node in root.iter() if node.attrib.get("resource-id", "").endswith("/mRecycleView")), None)
    if recycler is not None:
        nodes = []
        for row in recycler:
            if row.get("visible-to-user", "true") == "false":
                continue
            fields = {_resource_suffix(child) for child in row.iter()}
            if "tv_content_text" in fields or "ll_card_view" in fields:
                nodes.append(row)
            elif fields <= {"", "tv_text"}:
                nodes.extend(child for child in row.iter() if _resource_suffix(child) == "tv_text"
                             and child.get("text", "").strip() and not _first_time((child.get("text", ""),)))
        return tuple(nodes)
    nodes: list[ET.Element] = []
    for node in root.iter():
        if node.attrib.get("visible-to-user", "true").casefold() == "false":
            continue
        marker = " ".join(
            node.attrib.get(name, "") for name in ("resource-id", "class", "type")
        ).casefold()
        labels = _all_labels(node)
        if node.attrib.get("scrollable", "").casefold() == "true":
            continue
        is_message_type = node.attrib.get("type", "").casefold() in {
            "card", "image", "voice", "audio"
        } or node.attrib.get("content-desc", "").strip().casefold() in {
            "card", "job card", "职位卡", "职位卡片", "image", "图片", "photo", "voice", "语音", "audio"
        }
        if not labels and not is_message_type and not any(
            token in marker for token in ("message_item", "msg_item", "bubble", "job_card", "message_card", "voice", "image")
        ):
            continue
        if is_message_type or any(
            token in marker for token in (
                "message_item", "msg_item", "chat_item", "bubble", "job_card", "message_card", "voice", "image"
            )
        ):
            nodes.append(node)
        elif node.attrib.get("resource-id", "").casefold().endswith(("text", "textview")) and labels:
            nodes.append(node)
    candidates = set(nodes)
    parents = {child: parent for parent in root.iter() for child in parent}
    result: list[ET.Element] = []
    for node in nodes:
        parent = parents.get(node)
        while parent is not None and parent not in candidates:
            parent = parents.get(parent)
        if parent is None:
            result.append(node)
    return tuple(result)


def _message_labels(node: ET.Element) -> tuple[str, ...]:
    """真实文字气泡正文不混入送达状态或头像描述。"""
    bubble = next((child for child in node.iter() if child.attrib.get("resource-id", "").endswith("/tv_content_text")), None)
    return _all_labels(bubble) if bubble is not None else _all_labels(node)


def _view_from_xml(page: PageState, xml: str, ref: ConversationRef | None) -> ConversationView:
    """解析当前聊天 XML，明确这是视口读取而非全历史。"""

    root, _, _ = _tree(xml)
    messages: list[Message] = []
    for order, node in enumerate(_message_nodes(root)):
        labels = _message_labels(node)
        content = "\n".join(labels) if labels else None
        timestamp = _first_time(labels)
        messages.append(
            Message(
                message_id=next((child.get(name) for child in node.iter()
                                 for name in ("message-id", "message_id", "stable-id", "stable_id", "data-id", "data_id")
                                 if child.get(name)), None),
                direction=_message_direction(node),
                type=_message_type(node, labels),
                content=content,
                timestamp_text=timestamp,
                order=order,
                bounds=_first_bounds(node),
            )
        )
    latest: bool | None = None
    for node in root.iter():
        explicit = next((
            node.attrib[name].strip().casefold()
            for name in ("latest-tail-visible", "latest_tail_visible", "at-bottom", "at_bottom")
            if name in node.attrib
        ), None)
        marker = " ".join(
            node.attrib.get(name, "") for name in ("resource-id", "class")
        ).casefold()
        if explicit in {"true", "1", "yes"} or any(
            token in marker for token in ("at_bottom", "bottom_visible")
        ):
            latest = True
            break
        if explicit in {"false", "0", "no"} or any(
            token in marker for token in ("jump_to_bottom", "scroll_to_bottom", "to_latest")
        ):
            latest = False
    missing: list[str] = []
    if not messages:
        missing.append("no_message_nodes_observed")
    if any(message.type == MessageType.UNKNOWN for message in messages):
        missing.append("message_type_unresolved")
    context_payload = "\n".join(
        "\x1f".join((
            str(message.order), message.message_id or "", message.direction.value,
            message.type.value, message.timestamp_text or "", message.content or "",
        ))
        for message in messages
    )
    context_ref = sha256(context_payload.encode("utf-8")).hexdigest() if context_payload else None
    return ConversationView(
        ref=ref,
        messages=tuple(messages),
        read_scope="current_viewport",
        latest_tail_visible=latest,
        history_start_visible=root.get("at-top", "").lower() in {"true", "1"} or any(
            node.get("at-top", "").lower() in {"true", "1"}
            and node.get("resource-id", "").endswith(("/message_list", "/chat_list")) for node in root.iter()
        ),
        missing_or_truncated=tuple(missing),
        context_ref=context_ref or None,
        page=page,
        ui_xml=xml,
    )


def _header_text(root: ET.Element, tokens: tuple[str, ...]) -> str | None:
    """从聊天页头或职位卡提取字段文本，找不到明确标记时返回 None。"""

    value = _field_by_marker(root, tokens)
    if value is None:
        return None
    cleaned = value.strip().lstrip("@% ").rstrip("@% &")
    return cleaned or None


def _company_from_subtitle(value: str | None) -> str | None:
    """提取“公司 · 角色”的公司部分，纯招聘角色不冒充公司。"""

    if value is None:
        return None
    roles = {
        "招聘者", "招聘经理", "招聘hr", "hr", "boss", "招聘专员", "猎头",
        "猎头顾问", "招聘顾问", "人才经纪人", "代理机构",
    }
    parts = [part.strip() for part in re.split(r"[·•]", value) if part.strip()]
    companies = [part for part in parts if part.casefold() not in roles]
    return companies[0] if companies else None


_AGENCY_ROLE_MARKERS = ("猎头", "人才经纪人", "代理机构")


def _is_agency_subtitle(value: str | None) -> bool:
    """判断聊天副标题是否为代理/猎头角色；此时职位卡公司是客户而非会话公司。"""

    return bool(value) and any(marker in value for marker in _AGENCY_ROLE_MARKERS)


def _verify_chat_identity(
    actions: BossActions,
    xml: str,
    ref: ConversationRef,
    page: PageState,
    operation_id: str,
    *, require_all: bool = False,
) -> None:
    """用聊天头的联系人与可见公司核对目标；列表预览哈希不冒充聊天页 ID。"""

    root, _, _ = _tree(xml)
    header_nodes = tuple(
        node for node in root.iter()
        if any(
            marker in node.attrib.get("resource-id", "").casefold()
            for marker in ("chat_header", "conversation_header", "conversation_title", "cl_title")
        )
    )
    if not header_nodes:
        # 真机聊天页没有上述容器标记，改为在整页中按已知字段 ID 提取。
        header_nodes = (root,)
    subtitle = next((
        value for header in header_nodes
        if (value := _header_text(header, ("chat_header_company", "company_name",
                                           "tv_sub_title")))
    ), None)
    observed = {
        "contact": next((
            value for header in header_nodes
            if (value := _header_text(header, ("chat_header_contact", "contact_name",
                                               "boss_name", "tv_title")))
        ), None),
        "company": _company_from_subtitle(subtitle),
    }
    if observed["company"] is None and not _is_agency_subtitle(subtitle):
        # 纯角色副标题没有公司信息；直接雇主才用明确的职位卡公司字段补齐核验。
        # 猎头/人才经纪人/代理机构的职位卡公司是客户，不能当成会话公司比对。
        observed["company"] = _header_text(root, ("tv_company_name",))
    expected = {"contact": ref.contact, "company": ref.company}
    compared = 0
    for name, value in expected.items():
        actual = observed[name]
        if value is None:
            continue
        if actual is None:
            # 真实聊天头可能只显示联系人而不显示公司；联系人缺失仍按严格
            # require_all 拒绝，公司缺失允许用已核验联系人生效。
            if require_all and name == "contact":
                raise _error(actions, "identity_unavailable", operation_id, page)
            continue
        compared += 1
        if name == "company":
            left, right = value.strip(), actual.strip()
            if left and right and (left == right or left in right or right in left):
                continue
        if value != actual:
            raise _error(actions, "identity_mismatch", operation_id, page, effect=True)
    if compared == 0:
        raise _error(actions, "identity_unavailable", operation_id, page, effect=True)


def _button_targets(
    root: ET.Element, labels: set[str]
) -> tuple[tuple[str, tuple[int, int, int, int]], ...]:
    """每个目标标签只保留最小可点击控件，避免容器被当作额外按钮。"""

    candidates: list[tuple[str, ET.Element, tuple[int, int, int, int]]] = []
    for node in root.iter():
        if node.attrib.get("visible-to-user", "true").casefold() == "false":
            continue
        if node.attrib.get("clickable", "").casefold() != "true":
            continue
        bounds = _parse_bounds(node.attrib.get("bounds"))
        if bounds is None:
            continue
        candidates.extend((label, node, bounds) for label in labels if label in _all_labels(node))

    targets: set[tuple[str, tuple[int, int, int, int]]] = set()
    for label, node, bounds in candidates:
        descendants = tuple(node.iter())
        if any(
            other_label == label and other_node is not node and other_node in descendants
            and (other_bounds[2] - other_bounds[0]) * (other_bounds[3] - other_bounds[1])
                < (bounds[2] - bounds[0]) * (bounds[3] - bounds[1])
            for other_label, other_node, other_bounds in candidates
        ):
            continue
        targets.add((label, bounds))
    return tuple(sorted(targets))


def _tap_node(
    actions: BossActions,
    bounds: tuple[int, int, int, int],
    page: PageState,
    deadline: float,
    operation_id: str,
) -> None:
    """校验控件位置并通过公共设备接口只执行一次点击。"""

    left, top, right, bottom = bounds
    try:
        size = actions._cached_screen_size(
            timeout_s=_remaining(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
        if not (0 <= left < right <= size.width and 0 <= top < bottom <= size.height):
            raise _error(actions, "target_out_of_bounds", operation_id, page)
        actions.device.tap(
            (left + right) // 2, (top + bottom) // 2,
            timeout_s=_remaining(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
    except DeviceError as error:
        raise _error(actions, error.reason, operation_id, page, device_error=error) from error


def _confirm_conversation_dialog(
    actions: BossActions,
    page: PageState,
    xml: str | None,
    mode: str,
    *,
    deadline: float,
    operation_id: str,
) -> tuple[PageState, str | None, str]:
    """识别并确认“已沟通/新职位继续沟通”提示，返回确认后的页面与沟通模式。

    非此类弹窗原样返回；提示文案不认识或确认按钮不唯一时按已点击后的
    可能副作用失败，保留现场不猜坐标。
    """

    if page.kind != PageKind.DIALOG or xml is None:
        return page, xml, mode
    dialog = ET.fromstring(xml)
    dialog_text = " ".join(_all_labels(dialog))
    normalized_dialog = "".join(dialog_text.casefold().split())
    new_job_confirmation = (
        "新职位" in normalized_dialog
        and "继续沟通" in normalized_dialog
        and "温馨提示" in normalized_dialog
    )
    legacy_confirmation = "已沟通过" in dialog_text and "继续沟通" in dialog_text
    if not (new_job_confirmation or legacy_confirmation):
        raise _error(actions, "confirmation_unrecognized", operation_id, page, effect=True)
    confirm = _button_targets(
        dialog, {"继续沟通", "确认", "继续", "沟通新职位"}
    )
    if len(confirm) != 1:
        raise _error(actions, "confirmation_target_ambiguous", operation_id, page, effect=True)
    _tap_node(actions, confirm[0][1], page, deadline, operation_id)
    page, xml = navigation._read_after_effect(
        actions, deadline=deadline, operation_id=operation_id, previous_page=page,
    )
    return page, xml, "new_job_contact" if new_job_confirmation else mode


def start_conversation(
    actions: BossActions,
    ref: object,
    *,
    deadline: float,
    operation_id: str,
) -> ConversationStartResult:
    """读取职位详情字段后进入新沟通或已有会话，不再与聊天展示字段比对。"""

    from . import jobs
    from .jobs import JobRef

    if not isinstance(ref, JobRef):
        raise ValueError("ref must be a JobRef")
    page, xml = _read_page(actions, deadline, operation_id)
    if page.kind != PageKind.JOB_DETAIL or xml is None:
        raise _error(actions, "unsupported_page", operation_id, page)
    page, detail_root, detail_fields = jobs._restore_detail_fields(
        actions, page, ET.fromstring(xml), deadline=deadline, operation_id=operation_id,
    )

    buttons = _button_targets(detail_root, {"立即沟通", "继续沟通"})
    if len(buttons) != 1:
        raise _error(actions, "communication_action_unavailable", operation_id, page)
    button_text, button_bounds = buttons[0]
    mode = "new_contact" if button_text == "立即沟通" else "existing_conversation"
    _tap_node(actions, button_bounds, page, deadline, operation_id)
    chat_page, chat_xml = navigation._read_after_effect(
        actions, deadline=deadline, operation_id=operation_id, previous_page=page,
    )
    chat_page, chat_xml, mode = _confirm_conversation_dialog(
        actions, chat_page, chat_xml, mode,
        deadline=deadline, operation_id=operation_id,
    )
    if chat_page.kind == PageKind.CHAT and mode == "existing_conversation":
        # 客户端可能先显示旧会话、再异步弹出“是否继续沟通”确认框；有界复查一次。
        settle = min(_CONVERSATION_DIALOG_SETTLE_S, max(0.0, deadline - time.monotonic()))
        if settle > 0:
            time.sleep(settle)
        late_page, late_xml = _read_page(actions, deadline, operation_id)
        chat_page, chat_xml, mode = _confirm_conversation_dialog(
            actions, late_page, late_xml, mode,
            deadline=deadline, operation_id=operation_id,
        )
    if chat_page.kind != PageKind.CHAT or chat_xml is None:
        raise _error(actions, "contact_not_confirmed", operation_id, chat_page, effect=True)

    company = detail_fields.get("company") or ref.company
    job = detail_fields.get("title") or ref.title
    # 列表卡片可能缺少招聘者字段；以详情实读招聘者作为联系人基准。
    detail_recruiter = detail_fields.get("recruiter") or ref.recruiter
    # 不再将聊天页展示字段与详情字段比对：沟通按钮来自当前详情页，客户端据此
    # 打开会话；聊天头与详情的公司/联系人展示并不等价。仅要求职位与公司可由
    # 详情或列表解析得到，缺失时仍按既有错误码保留现场。
    if not job:
        raise _error(actions, "job_identity_unavailable", operation_id, chat_page, effect=True)
    if not company:
        raise _error(actions, "company_identity_unavailable", operation_id, chat_page, effect=True)
    chat_root = ET.fromstring(chat_xml)

    header_nodes = tuple(
        node for node in chat_root.iter()
        if any(marker in node.attrib.get("resource-id", "").casefold()
               for marker in ("chat_header", "conversation_header", "conversation_title"))
    )
    contact = next((
        value for header in header_nodes
        if (value := _header_text(header, ("chat_header_contact", "contact_name", "boss_name", "tv_title")))
    ), None)
    resolved_contact = contact or detail_recruiter
    if not resolved_contact:
        # 聊天页与已核验详情都没有联系人；沟通点击已发生，不得返回无联系人“成功”对象。
        raise _error(actions, "identity_unavailable", operation_id, chat_page, effect=True)
    chat_company = next((
        _company_from_subtitle(value) for header in header_nodes
        if (value := _header_text(header, ("chat_header_company", "company_name", "tv_sub_title")))
    ), None)
    conversation_ref = ConversationRef(
        contact=resolved_contact,
        company=chat_company or company,
        job=job,
    )
    view = _view_from_xml(chat_page, chat_xml, conversation_ref)
    return ConversationStartResult(conversation_ref, mode, view.messages, chat_page)


def _edit_fields(root: ET.Element) -> list[ET.Element]:
    """返回当前页面可见的文本编辑控件，保留歧义供调用方拒绝。"""

    return [
        node for node in root.iter()
        if node.attrib.get("visible-to-user", "true").casefold() != "false"
        and ("edittext" in node.attrib.get("class", "").casefold()
             or "edit_text" in node.attrib.get("resource-id", "").casefold())
    ]


def _send_resource_bounds(root: ET.Element) -> tuple[int, int, int, int] | None:
    """从已知发送控件资源 ID 定位唯一可点击按钮。"""

    expected = {"btn_send", "iv_send", "tv_send", "send_button"}
    candidates = {
        bounds for node in root.iter()
        if node.attrib.get("visible-to-user", "true").casefold() != "false"
        and node.attrib.get("clickable", "").casefold() == "true"
        and node.attrib.get("resource-id", "").rsplit("/", 1)[-1].casefold() in expected
        if (bounds := _parse_bounds(node.attrib.get("bounds"))) is not None
    }
    if len(candidates) == 1:
        return next(iter(candidates))
    if candidates:
        return None
    # BOSS replaces the plus icon with an unlabelled paper-plane ImageView
    # when text exists. Require its calibrated input-row structure, not an
    # arbitrary right-side icon elsewhere in the page.
    fields = _edit_fields(root)
    if len(fields) != 1 or not _input_value(fields[0]):
        return None
    parents = {child: parent for parent in root.iter() for child in parent}
    row = parents.get(fields[0])
    container = parents.get(row) if row is not None else None
    if container is None or not container.attrib.get('resource-id', '').endswith('/chat_functions'):
        return None
    emotion = next((child for child in row.iter() if child.attrib.get('resource-id','').endswith('/mEmotionView')), None)
    emotion_bounds = _parse_bounds(emotion.attrib.get('bounds')) if emotion is not None else None
    if emotion_bounds is None:
        return None
    targets = [bounds for child in row
               if child.attrib.get('class') == 'android.widget.ImageView'
               and child.attrib.get('clickable') == 'true' and not child.attrib.get('resource-id')
               if (bounds := _parse_bounds(child.attrib.get('bounds'))) is not None
               and bounds[0] >= emotion_bounds[2]
               and bounds[1] < emotion_bounds[3] and bounds[3] > emotion_bounds[1]]
    return targets[0] if len(targets) == 1 else None


def _input_value(field: ET.Element) -> str | None:
    """用显式hint或已校准BOSS完整提示识别空输入；提示特征歧义不覆盖。

    “回复消息”“和Ta聊一聊~”是未读会话输入框的完整占位原文，按精确相等识别为空；
    包含该字样但另外还有内容的真实草稿仍返回原文，由草稿保护拒绝。
    """
    text = field.attrib.get("text", "")
    if not text:
        return ""
    if field.attrib.get("showing-hint-text", "").casefold() == "true":
        return ""
    hint = field.attrib.get("hint") or field.attrib.get("hint-text")
    if hint and text == hint:
        return ""
    if field.attrib.get("resource-id", "").endswith("/editText_with_scrollbar"):
        if text.strip() in {"回复消息", "和Ta聊一聊~", "和Ta聊一聊～", "介绍自己回复率更高哦~", "介绍自己回复率更高哦～", "请输入", "请输入消息", "请输入内容"}:
            return ""
        if any(token in text for token in ("介绍自己", "回复率更高", "请输入")):
            return None
    return text


def _message_signature(message: Message) -> tuple[str | None, str | None, str, str, str | None]:
    """返回有序消息比较字段，保留同文重复行而不以时间作为发送前置。"""

    return (
        message.message_id, message.timestamp_text, message.direction.value,
        message.type.value, message.content,
    )


def _added_message_indexes(
    before: tuple[Message, ...], after: tuple[Message, ...]
) -> tuple[set[int], int]:
    """用有序最长公共子序列标记新增行及发送前序列尾部锚点。"""

    left = tuple(_message_signature(message) for message in before)
    right = tuple(_message_signature(message) for message in after)
    lengths = [[0] * (len(right) + 1) for _ in range(len(left) + 1)]
    for i in range(len(left) - 1, -1, -1):
        for j in range(len(right) - 1, -1, -1):
            lengths[i][j] = (
                1 + lengths[i + 1][j + 1] if left[i] == right[j]
                else max(lengths[i + 1][j], lengths[i][j + 1])
            )
    matched_after: set[int] = set()
    baseline_tail = -1
    i = j = 0
    while i < len(left) and j < len(right):
        if left[i] == right[j]:
            matched_after.add(j)
            if i == len(left) - 1:
                baseline_tail = j
            i += 1
            j += 1
        elif lengths[i + 1][j] >= lengths[i][j + 1]:
            i += 1
        else:
            j += 1
    return set(range(len(after))) - matched_after, baseline_tail


def _target_delivery_state(root: ET.Element, text: str, new_indexes: set[int]) -> str:
    """读取本轮新增目标我方消息气泡上的发送失败或进行中状态。"""

    failed_tokens = ("发送失败", "发送未成功", "消息发送失败", "failed", "retry")
    pending_tokens = ("发送中", "正在发送", "sending", "pending", "uploading")
    for index, node in enumerate(_message_nodes(root)):
        if index not in new_indexes:
            continue
        labels = _all_labels(node)
        if not (text in labels or "\n".join(labels) == text):
            continue
        if _message_direction(node) != MessageDirection.OUTBOUND:
            continue
        state = " ".join(
            value for child in node.iter()
            for name in ("status", "state", "content-desc", "resource-id", "class")
            if (value := child.attrib.get(name, "").strip())
        ) + " " + " ".join(labels)
        normalized = "".join(state.casefold().split())
        if any("".join(token.casefold().split()) in normalized for token in failed_tokens):
            return "failed"
        if any("".join(token.casefold().split()) in normalized for token in pending_tokens):
            return "pending"
    return "clear"


def _validated_draft_hashes(values: Any) -> frozenset[str]:
    """校验调用方提供的已核实自动草稿 SHA-256 集合。"""

    if not isinstance(values, (tuple, list, set, frozenset)):
        raise ValueError("replace_verified_draft_sha256 must be a collection of sha256 strings")
    result = frozenset(values)
    if any(
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
        for value in result
    ):
        raise ValueError("replace_verified_draft_sha256 must contain lowercase sha256 strings")
    return result


def _validated_optional_draft_hash(value: Any) -> str | None:
    """校验可选的“用户确认替换的精确草稿哈希”为小写 64 位 SHA-256。"""

    if value is None:
        return None
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError("required_replace_draft_sha256 must be a lowercase sha256 string")
    return value


def _matches_known_draft(field: ET.Element, allowed: frozenset[str]) -> bool:
    """判断输入框非空草稿是否精确等同调用方已核实的自动输入草稿哈希。"""

    if not allowed:
        return False
    raw = field.attrib.get("text", "")
    candidates = tuple(dict.fromkeys(candidate for candidate in (raw, raw.strip()) if candidate))
    return any(
        sha256(candidate.encode("utf-8")).hexdigest() in allowed for candidate in candidates
    )


def chat_input_draft_sha256(xml: str | None) -> str | None:
    """只读提取唯一聊天输入框中非空草稿的 SHA-256，不返回或记录正文。

    占位提示、空输入、XML 不可解析或输入框不唯一均返回 None。
    """

    if not isinstance(xml, str) or not xml:
        return None
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return None
    fields = _edit_fields(root)
    if len(fields) != 1:
        return None
    raw = fields[0].attrib.get("text", "")
    if not raw or _input_value(fields[0]) in {None, ""}:
        return None
    return sha256(raw.encode("utf-8")).hexdigest()


def send_text(
    actions: BossActions,
    ref: ConversationRef,
    text: str,
    *,
    keyboard_package: str,
    resume_verified_draft: bool = False,
    before_send: Callable[[], bool] | None = None,
    on_input_verified: Callable[[], bool] | None = None,
    verify_identity: bool = True,
    replace_verified_draft_sha256: tuple[str, ...] = (),
    required_replace_draft_sha256: str | None = None,
    deadline: float,
    operation_id: str,
) -> SendTextResult:
    """核对目标和输入全文后单击一次发送，并独立报告输入法恢复。

    ``before_send`` 仅在 XML 全文核验歧义时调用，保留零参兼容；明确通过时跳过。
    ``on_input_verified`` 在全文核验或视觉兜底通过后、点击前无条件执行，供调用方
    记录预留或执行最后只读核对。
    任一回调返回 False 时
    不记录发送基线、不点击发送，并以 ``input_review_rejected`` 返回
    not_performed；调用方据此把输入与发送的审核预留分开。

    ``verify_identity=False`` 供未读回复使用：职位只是列表展示元数据，不参与
    聊天身份核对；同一会话由调用方以发送前上下文一致（目标消息键与有序消息
    序列未变化）保证，因此跳过 ``_verify_chat_identity``，
    只保留页面、输入框、草稿、全文与新增出站等机械核验。

    ``replace_verified_draft_sha256`` 只允许替换调用方已通过业务库证据确认属于
    本系统先前自动输入且明确未发送的草稿；哈希匹配时才清空重输（若草稿正文
    与本次 ``text`` 完全相同则按 ``resume_verified_draft`` 直接发送）；其它已有
    草稿仍按 ``draft_present`` 拒绝且不触碰。
    ``required_replace_draft_sha256`` 供用户显式确认清空当前观察到的草稿时使用：
    发送前两次读屏（准备输入法前与输入前刷新）都要求输入框仍存在且哈希精确
    等于该确认值；草稿期间改变、消失或变成其它草稿均以 ``draft_present``
    拒绝，零输入零点击、不误清空。
    """

    if not isinstance(ref, ConversationRef):
        raise ValueError("ref must be a ConversationRef")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("text must be a non-empty string")
    allowed_drafts = _validated_draft_hashes(replace_verified_draft_sha256)
    required_draft = _validated_optional_draft_hash(required_replace_draft_sha256)
    if required_draft is not None:
        allowed_drafts = allowed_drafts | {required_draft}
    page, xml = _read_page(actions, deadline, operation_id)
    if page.kind != PageKind.CHAT or xml is None:
        raise _error(actions, "unsupported_page", operation_id, page)
    if verify_identity:
        _verify_chat_identity(actions, xml, ref, page, operation_id)
    root = ET.fromstring(xml)
    fields = _edit_fields(root)
    if len(fields) != 1:
        raise _error(actions, "message_input_unavailable", operation_id, page)
    if _input_value(fields[0]) is None:
        return SendTextResult("unknown", "input_placeholder_ambiguous", 0, "not_started", "not_needed", page)
    if required_draft is not None and (
        not _input_value(fields[0])
        or not _matches_known_draft(fields[0], frozenset({required_draft}))
    ):
        raise _error(actions, "draft_present", operation_id, page)
    resume_existing = resume_verified_draft and fields[0].attrib.get('text', '') == text
    replace_existing = False
    if _input_value(fields[0]) and not resume_existing:
        if _matches_known_draft(fields[0], allowed_drafts):
            if fields[0].attrib.get('text', '') == text:
                resume_existing = True
            else:
                replace_existing = True
        else:
            raise _error(actions, "draft_present", operation_id, page)
    if _parse_bounds(fields[0].attrib.get("bounds")) is None:
        raise _error(actions, "message_input_unavailable", operation_id, page)

    session = None
    prepare_status = "failed"
    restore_status = "not_needed"
    send_status = "not_performed"
    reason: str | None = None
    new_outbound_count = 0
    result_page: PageState | None = page
    result_xml: str | None = None
    send_dispatched = False
    delivery_state = "clear"
    restore_reserve_s = 5.0
    send_deadline = deadline - restore_reserve_s
    if send_deadline <= time.monotonic():
        return SendTextResult(
            "not_performed", "send_restore_budget_unavailable", 0,
            "not_started", "not_needed", page,
        )
    try:
        try:
            session = actions.device.prepare_text_input(
                keyboard_package,
                timeout_s=_remaining(actions, send_deadline, operation_id, page),
                parent_operation_id=operation_id,
            )
            prepare_status = "prepared"
        except DeviceError as error:
            prepare_status = "unknown" if error.effect_may_have_occurred else "failed"
            restore_status = getattr(error, "input_method_restore_status", "not_available")
            send_status = "unknown" if error.effect_may_have_occurred else "not_performed"
            reason = "input_method_prepare_failed"
        if session is not None:
            try:
                refreshed_page, refreshed_xml = _read_page(actions, send_deadline, operation_id)
                if refreshed_page.kind != PageKind.CHAT or refreshed_xml is None:
                    raise _error(actions, "chat_changed", operation_id, refreshed_page)
                if verify_identity:
                    _verify_chat_identity(actions, refreshed_xml, ref, refreshed_page, operation_id)
                refreshed_root = ET.fromstring(refreshed_xml)
                refreshed_fields = _edit_fields(refreshed_root)
                if len(refreshed_fields) != 1:
                    raise _error(actions, "message_input_unavailable", operation_id, refreshed_page)
                refreshed_value = _input_value(refreshed_fields[0])
                if refreshed_value is None:
                    send_status = "unknown"
                    raise _error(actions, "input_placeholder_ambiguous", operation_id, refreshed_page)
                refreshed_text = refreshed_fields[0].attrib.get("text", "")
                if required_draft is not None and (
                    not refreshed_value
                    or not _matches_known_draft(refreshed_fields[0], frozenset({required_draft}))
                ):
                    # 用户确认清空的草稿必须仍精确存在；期间变化或消失时拒绝替换/输入。
                    raise _error(actions, "draft_present", operation_id, refreshed_page)
                if refreshed_value:
                    if (resume_verified_draft and refreshed_text == text) or (
                        refreshed_text == text
                        and _matches_known_draft(refreshed_fields[0], allowed_drafts)
                    ):
                        resume_existing = True
                        replace_existing = False
                    elif _matches_known_draft(refreshed_fields[0], allowed_drafts):
                        resume_existing = False
                        replace_existing = True
                    else:
                        raise _error(actions, "draft_present", operation_id, refreshed_page)
                else:
                    resume_existing = False
                    replace_existing = False
                field_bounds = _parse_bounds(refreshed_fields[0].attrib.get("bounds"))
                if field_bounds is None:
                    raise _error(actions, "message_input_unavailable", operation_id, refreshed_page)
                if not resume_existing:
                    _tap_node(actions, field_bounds, refreshed_page, send_deadline, operation_id)
                    time.sleep(min(0.8, _remaining(actions, send_deadline, operation_id, refreshed_page)))
                    actions.device.input_text(
                        text, method="adb_keyboard", keyboard_package=keyboard_package,
                        replace_existing=replace_existing,
                        timeout_s=_remaining(actions, send_deadline, operation_id, refreshed_page),
                        parent_operation_id=operation_id,
                    )
                input_page, input_xml = _read_page(actions, send_deadline, operation_id)
                if input_page.kind != PageKind.CHAT or input_xml is None:
                    raise _error(actions, "input_verification_unavailable", operation_id, input_page, effect=True)
                if verify_identity:
                    _verify_chat_identity(actions, input_xml, ref, input_page, operation_id)
                input_root = ET.fromstring(input_xml)
                input_fields = _edit_fields(input_root)
                if (len(input_fields) == 1 and input_fields[0].attrib.get("text", "") != text
                        and _input_value(input_fields[0]) == ""):
                    # The first broadcast may precede an editor connection. Only
                    # retry our input into an observed empty/placeholder field;
                    # never clear an unexpected draft and never retry a send.
                    retry_bounds = _parse_bounds(input_fields[0].attrib.get("bounds"))
                    if retry_bounds is not None:
                        _tap_node(actions, retry_bounds, input_page, send_deadline, operation_id)
                        time.sleep(min(0.4, _remaining(actions, send_deadline, operation_id, input_page)))
                        actions.device.input_text(
                            text, method="adb_keyboard", keyboard_package=keyboard_package,
                            replace_existing=True,
                            timeout_s=_remaining(actions, send_deadline, operation_id, input_page),
                            parent_operation_id=operation_id,
                        )
                        input_page, input_xml = _read_page(actions, send_deadline, operation_id)
                        if input_page.kind != PageKind.CHAT or input_xml is None:
                            raise _error(actions, "input_verification_unavailable", operation_id, input_page, effect=True)
                        if verify_identity:
                            _verify_chat_identity(actions, input_xml, ref, input_page, operation_id)
                        input_root = ET.fromstring(input_xml)
                        input_fields = _edit_fields(input_root)
                if len(input_fields) != 1 or input_fields[0].attrib.get("text", "") != text:
                    if before_send is None:
                        raise _error(actions, "input_text_unconfirmed", operation_id, input_page, effect=True)
                    if not before_send():
                        raise _error(actions, "input_review_rejected", operation_id, input_page)
                send_targets = _button_targets(input_root, {"发送"})
                send_bounds = send_targets[0][1] if len(send_targets) == 1 else _send_resource_bounds(input_root)
                if send_bounds is None:
                    raise _error(actions, "send_control_unavailable", operation_id, input_page)
                if on_input_verified is not None and not on_input_verified():
                    raise _error(actions, "input_review_rejected", operation_id, input_page)

                # Capture the baseline only after the exact input is visible: IME
                # changes can otherwise expose older matching messages.
                before_view = _view_from_xml(input_page, input_xml, ref)
                _tap_node(actions, send_bounds, input_page, send_deadline, operation_id)
                send_dispatched = True
                while True:
                    result_page, result_xml = _read_page(actions, send_deadline, operation_id)
                    if result_page.kind != PageKind.CHAT or result_xml is None:
                        raise _error(actions, "send_result_unknown", operation_id, result_page, effect=True)
                    if verify_identity:
                        _verify_chat_identity(actions, result_xml, ref, result_page, operation_id)
                    result_root = ET.fromstring(result_xml)
                    after_view = _view_from_xml(result_page, result_xml, ref)
                    added_indexes, baseline_tail = _added_message_indexes(
                        before_view.messages, after_view.messages,
                    )
                    additions = [
                        (index, message) for index, message in enumerate(after_view.messages)
                        if index in added_indexes
                        and message.direction == MessageDirection.OUTBOUND
                        and message.type == MessageType.TEXT
                        and (message.content or "") == text
                    ]
                    delivery_state = _target_delivery_state(result_root, text, added_indexes)
                    if delivery_state == "failed":
                        send_status = "failed"
                        reason = "send_failed"
                        break
                    if delivery_state == "pending":
                        remaining = send_deadline - time.monotonic()
                        if remaining <= 0:
                            send_status = "unknown"
                            reason = "send_pending_unconfirmed"
                            break
                        time.sleep(min(0.1, remaining))
                        continue
                    if len(additions) == 1:
                        index, message = additions[0]
                        # IDs strengthen identity when exposed, but normal BOSS
                        # text bubbles may have neither IDs nor fresh time labels.
                        before_messages = before_view.messages
                        prefix_preserved = tuple(
                            _message_signature(old) for old in before_messages
                        ) == tuple(
                            _message_signature(old) for old in after_view.messages[:index]
                        )
                        has_other_anchor = any(
                            old.direction != MessageDirection.OUTBOUND
                            or (old.content or "") != text
                            for old in before_messages
                        )
                        result_fields = _edit_fields(result_root)
                        input_consumed = (
                            len(result_fields) == 1
                            and _input_value(result_fields[0]) == ""
                        )
                        same_id_seen = message.message_id is not None and any(
                            old.message_id == message.message_id for old in before_messages
                        )
                        fresh_id = message.message_id is not None and not same_id_seen
                        retained_tail = (
                            index > 0 and before_view.latest_tail_visible is True
                            and tuple(_message_signature(old) for old in before_messages[-index:])
                            == tuple(_message_signature(old) for old in after_view.messages[:index])
                        )
                        sequence_evidence = retained_tail or prefix_preserved and (
                            not before_messages or has_other_anchor
                            or before_view.latest_tail_visible is True
                        )
                        # 用户确认口径的兜底：唯一新增出站整段正文与本次文本完全
                        # 一致、位于最新尾部、输入框已恢复空/占位且无失败/发送中
                        # 状态时，即使同屏还多出一行非出站（如回执/系统提示）或缺少
                        # 稳定 ID、前缀锚点，也确认本轮发送成功。
                        exact_tail_outbound = (
                            not same_id_seen
                            and (message.content or "") == text
                            and index == len(after_view.messages) - 1
                            and input_consumed
                            and delivery_state == "clear"
                            and after_view.latest_tail_visible is not False
                        )
                        if (
                            not same_id_seen
                            and (fresh_id or sequence_evidence)
                            and (not before_messages or baseline_tail >= 0)
                            and index > baseline_tail
                            and index == len(after_view.messages) - 1
                            and added_indexes == {index}
                            and input_consumed
                            and before_view.latest_tail_visible is not False
                            and after_view.latest_tail_visible is not False
                        ) or exact_tail_outbound:
                            send_status = "performed"
                            new_outbound_count = 1
                        else:
                            send_status = "unknown"
                            reason = "new_outbound_identity_unconfirmed"
                        break
                    if len(additions) > 1:
                        send_status = "unknown"
                        reason = "new_outbound_message_ambiguous"
                        break
                    remaining = send_deadline - time.monotonic()
                    if remaining <= 0:
                        send_status = "unknown"
                        reason = "new_outbound_message_unconfirmed"
                        break
                    time.sleep(min(0.1, remaining))
            except BossActionError as error:
                result_page = error.page or result_page
                result_xml = None
                send_status = "unknown" if send_dispatched or error.effect_may_have_occurred or error.reason == "input_placeholder_ambiguous" else "not_performed"
                reason = (
                    "send_pending_unconfirmed"
                    if send_dispatched and delivery_state == "pending" and error.reason == "timeout"
                    else error.reason
                )
            except DeviceError as error:
                result_xml = None
                send_status = "unknown" if send_dispatched or error.effect_may_have_occurred else "not_performed"
                reason = error.reason
    finally:
        if session is not None:
            try:
                restore_remaining = deadline - time.monotonic()
                if restore_remaining <= 0:
                    restore_status = "not_attempted_deadline"
                else:
                    actions.device.restore_text_input(
                        session,
                        timeout_s=min(restore_reserve_s, restore_remaining),
                        parent_operation_id=operation_id,
                    )
                    restore_status = "restored"
            except DeviceError:
                restore_status = "failed"

    return SendTextResult(
        send_status, reason, new_outbound_count,
        prepare_status, restore_status, result_page,
        ui_xml=result_xml,
    )


# 点击打开会话后最多核验两次页面：先等约 1.0 秒读一次，未变化再等约 1.5 秒读一次。
_OPEN_CONFIRM_WAITS = (1.0, 1.5)


def _reusable_listing(
    actions: BossActions,
    listing: ListPage[ConversationSummary] | None,
    *,
    deadline: float,
    operation_id: str,
) -> ListPage[ConversationSummary]:
    """用传入列表前做一次前台新鲜度核对；不通过时回退完整读取。

    通过条件：``listing.page`` 为消息列表，且当前前台仍是 BOSS 包、Activity 与
    ``listing.page.activity`` 完全一致。核对只读一次前台，不重读整页、不截图；
    未通过或未传入时回退既有完整读取。
    """

    if listing is not None and listing.page is not None and listing.page.kind == PageKind.MESSAGES:
        try:
            foreground = actions.device.get_foreground_app(
                timeout_s=_remaining(actions, deadline, operation_id, listing.page),
                parent_operation_id=operation_id,
            )
        except DeviceError as error:
            raise _error(actions, error.reason, operation_id, listing.page, device_error=error) from error
        if foreground.package == actions.boss_package and foreground.activity == listing.page.activity:
            return listing
    return _read_list_snapshot(actions, deadline, operation_id)


def _read_after_open_effect(
    actions: BossActions,
    *,
    deadline: float,
    operation_id: str,
    previous_page: PageState,
) -> tuple[PageState, str | None]:
    """点击打开会话后有界核对：最多读两次页面，页面变化立即返回。

    第一次等待约 1.0 秒后读页；若页面未变化，再等待约 1.5 秒读第二次。两次仍未
    变化时返回最后一次读到的页面，交由调用方走既有“未确认跳转”错误路径。读取或
    超时错误保留点击可能已发生的副作用；错误码与既有行为一致。
    """

    page: PageState = previous_page
    xml: str | None = None
    for wait in _OPEN_CONFIRM_WAITS:
        try:
            remaining = _remaining(actions, deadline, operation_id, previous_page)
            time.sleep(min(wait, remaining))
            page, xml = _read_page(actions, deadline, operation_id)
        except BossActionError as error:
            error.page = error.page or previous_page
            error.effect_may_have_occurred = True
            raise
        if page != previous_page:
            return page, xml
    return page, xml


def open_conversation(
    actions: BossActions,
    ref: ConversationRef | str,
    *,
    deadline: float,
    operation_id: str,
    listing: ListPage[ConversationSummary] | None = None,
) -> ConversationView:
    """从当前列表按身份重定位并打开会话，记录未读角标可能被消耗。

    可传入刚读取的 ``listing``：只做一次前台新鲜度核对（包名、Activity 与页面类型
    仍与 ``listing.page`` 一致且为消息列表）后直接用其行身份与 bounds 定位并点击，
    不再整页读取/截图；核对不通过则回退现有完整读取。点击后最多读两次页面核验跳转；
    两次均仍为原消息列表时，重新读取并唯一重定位目标行后最多再点一次。页面变化、
    弹窗或不确定结果不重试；点击后的身份核验合同不变。
    """

    if not isinstance(ref, (ConversationRef, str)):
        raise ValueError("ref must be ConversationRef or str")
    listing = _reusable_listing(actions, listing, deadline=deadline, operation_id=operation_id)
    page = listing.page
    assert page is not None
    matches = [item for item in listing.items if matches_conversation_ref(item, ref)]
    if not matches:
        raise _error(actions, "target_unavailable", operation_id, page)
    if len(matches) > 1 or matches[0].ref.identity_ambiguous or (
        isinstance(ref, ConversationRef) and ref.identity_ambiguous
    ):
        raise _error(actions, "target_ambiguous", operation_id, page)
    item = matches[0]
    if item.kind != ConversationKind.HR:
        raise _error(actions, "unsupported_target_kind", operation_id, page)

    def tap_item(target: ConversationSummary, current_page: PageState) -> None:
        """核对目标行点击区域并执行一次设备点击。"""

        if target.bounds is None:
            raise _error(actions, "target_unavailable", operation_id, current_page)
        point = (
            (target.bounds[0] + target.bounds[2]) // 2,
            (target.bounds[1] + target.bounds[3]) // 2,
        )
        try:
            size = actions.device.get_screen_size(
                timeout_s=_remaining(actions, deadline, operation_id, current_page),
                parent_operation_id=operation_id,
            )
            if not (0 <= point[0] < size.width and 0 <= point[1] < size.height):
                raise _error(actions, "target_out_of_bounds", operation_id, current_page)
            actions.device.tap(
                point[0], point[1],
                timeout_s=_remaining(actions, deadline, operation_id, current_page),
                parent_operation_id=operation_id,
            )
        except DeviceError as error:
            raise _error(
                actions, error.reason, operation_id, current_page, device_error=error,
            ) from error

    tap_item(item, page)
    new_page, new_xml = _read_after_open_effect(
        actions, deadline=deadline, operation_id=operation_id, previous_page=page,
    )
    if new_page.kind == PageKind.MESSAGES and new_page.activity == page.activity:
        # 仅在两次点击后读页都仍是原列表时，才刷新行位置并尝试一次补点。
        try:
            refreshed = _read_list_snapshot(actions, deadline, operation_id)
        except BossActionError as error:
            error.effect_may_have_occurred = True
            raise
        refreshed_page = refreshed.page
        assert refreshed_page is not None
        if refreshed_page.activity == page.activity:
            matches = [item for item in refreshed.items if matches_conversation_ref(item, ref)]
            if not matches:
                raise _error(actions, "target_unavailable", operation_id, refreshed_page)
            if len(matches) > 1 or matches[0].ref.identity_ambiguous or (
                isinstance(ref, ConversationRef) and ref.identity_ambiguous
            ):
                raise _error(actions, "target_ambiguous", operation_id, refreshed_page)
            item = matches[0]
            if item.kind != ConversationKind.HR:
                raise _error(actions, "unsupported_target_kind", operation_id, refreshed_page)
            tap_item(item, refreshed_page)
            page = refreshed_page
            new_page, new_xml = _read_after_open_effect(
                actions, deadline=deadline, operation_id=operation_id, previous_page=page,
            )
    if new_page.kind != PageKind.CHAT:
        raise _error(actions, "navigation_not_confirmed", operation_id, new_page, effect=True)
    if new_xml is None:
        raise _error(actions, "invalid_page", operation_id, new_page, effect=True)
    _verify_chat_identity(actions, new_xml, item.ref, new_page, operation_id)
    view = _view_from_xml(new_page, new_xml, item.ref)
    return replace(
        view,
        unread_effect=("may_have_been_consumed" if item.unread is not False else "not_observed_unread"),
    )


def read_conversation(
    actions: BossActions, *, deadline: float, operation_id: str, expected_ref: ConversationRef | None = None
) -> ConversationView:
    """只读取当前聊天视口，保留消息方向、类型、顺序和最新尾部证据。"""

    page, xml = _read_page(actions, deadline, operation_id)
    if page.kind != PageKind.CHAT:
        raise _error(actions, "unsupported_page", operation_id, page)
    if xml is None:
        raise _error(actions, "invalid_page", operation_id, page)
    if expected_ref is not None:
        _verify_chat_identity(actions, xml, expected_ref, page, operation_id, require_all=True)
    return _view_from_xml(page, xml, expected_ref)


def _short_key(value: str) -> str:
    """把查找目标折叠为不可逆短哈希，便于引用而不泄漏正文。"""

    return sha256(value.encode("utf-8")).hexdigest()[:16]


def locate_message(
    actions: BossActions,
    *,
    ref: ConversationRef | None = None,
    message_key: str | None = None,
    content: str | None = None,
    deadline: float,
    operation_id: str,
) -> MessageLocation:
    """在当前聊天视口只读定位一条消息，不点击、不滚动、不发送、不写库。

    先读取当前页面，必须识别为 ``PageKind.CHAT``，否则返回
    ``status="unsupported_page"`` 且零点击；``ref`` 非空时按既有
    ``_verify_chat_identity`` 核对会话身份，不符返回
    ``status="identity_mismatch"``（或 ``identity_unavailable``）。查找优先级为
    ``message_key`` 高于 ``content``：``message_key`` 按消息显式 ID 精确匹配，
    ``content`` 按裁剪后完全相等匹配（不是子串）。唯一命中返回
    ``status="found"``；多条命中返回 ``status="ambiguous"`` 并给出
    ``matched_count``，不挑一条；未命中返回 ``status="not_found"``。两者都为空时
    只按页面/身份返回 ``status="found"`` 且 ``message=None``。本函数不猜测坐标、
    不滚动重试、不重复读取。
    """

    if ref is not None and not isinstance(ref, ConversationRef):
        raise ValueError("ref must be a ConversationRef or None")
    if message_key is not None and (
        not isinstance(message_key, str) or not message_key.strip()
    ):
        raise ValueError("message_key must be a non-empty string or None")
    if content is not None and (not isinstance(content, str) or not content.strip()):
        raise ValueError("content must be a non-empty string or None")
    page, xml = _read_page(actions, deadline, operation_id)
    if page.kind != PageKind.CHAT or xml is None:
        return MessageLocation("unsupported_page", page, None)
    if ref is not None:
        try:
            _verify_chat_identity(actions, xml, ref, page, operation_id)
        except BossActionError as error:
            return MessageLocation(error.reason, page, None)
    view = _view_from_xml(page, xml, ref)
    if message_key is None and content is None:
        # 只证明当前页面与（可选）身份，不声称定位到具体消息。
        return MessageLocation("found", page, None)
    if message_key is not None:
        target = message_key.strip()
        matches = tuple(
            message for message in view.messages
            if (message.message_id or "").strip() == target
        )
        query_key = message_key
    else:
        target = content.strip()
        matches = tuple(
            message for message in view.messages
            if (message.content or "").strip() == target
        )
        query_key = content
    if not matches:
        return MessageLocation("not_found", page, None)
    if len(matches) > 1:
        return MessageLocation("ambiguous", page, None, matched_count=len(matches))
    return MessageLocation(
        "found", page, matches[0], matched_count=1, target_key=_short_key(query_key),
    )


def _match_location(
    listing: ListPage[ConversationSummary], ref: ConversationRef
) -> ConversationLocation | None:
    """在当前视口按身份判定唯一/多行命中；无命中返回 None。"""

    matches = tuple(
        item for item in listing.items if matches_conversation_ref(item, ref)
    )
    if not matches:
        return None
    if len(matches) > 1:
        return ConversationLocation(
            "ambiguous", listing.page, None, matched_count=len(matches),
        )
    return ConversationLocation("found", listing.page, matches[0], matched_count=1)


def locate_conversation(
    actions: BossActions,
    *,
    ref: ConversationRef,
    deadline: float,
    operation_id: str,
) -> ConversationLocation:
    """在消息列表按会话身份只读定位唯一一行，不点击、不打开、不发送、不写库。

    先读取一次当前列表：非消息页返回 ``status="unsupported_page"``，且不开始翻页
    （零点、零滚动）。当前页唯一命中直接返回 ``found``；同一视口命中多行返回
    ``ambiguous`` 并给出 ``matched_count``，不挑一条。否则先向 ``up``（较新）逐页
    滚动查找，命中、``top_reached``、无进展（``viewport_id`` 重复或 ``changed``
    为假）或预算耗尽即止；再向 ``down``（较旧）做同样查找，到 ``bottom_reached``、
    无进展或预算耗尽即止。全程只读，零点击/长按/输入；未命中返回 ``not_found``。
    预算不足时返回 ``not_found`` 且 ``budget_exhausted=True``，不越界派发动作。
    """

    if not isinstance(ref, ConversationRef):
        raise ValueError("ref must be a ConversationRef")
    try:
        listing = _read_list_snapshot(
            actions, deadline, operation_id,
            filter_source=getattr(actions, "_conversation_filter_source", None),
        )
    except BossActionError as error:
        if error.reason == "unsupported_page":
            return ConversationLocation("unsupported_page", error.page, None)
        if error.reason == "timeout":
            return ConversationLocation(
                "not_found", error.page, None, budget_exhausted=True,
            )
        raise

    match = _match_location(listing, ref)
    if match is not None:
        return match

    scans = 0
    for direction, boundary in (("up", "top_reached"), ("down", "bottom_reached")):
        seen: set[str] = set()
        while True:
            if getattr(listing, boundary):
                break
            if listing.viewport_id:
                if listing.viewport_id in seen:
                    break
                seen.add(listing.viewport_id)
            if time.monotonic() >= deadline:
                return ConversationLocation(
                    "not_found", listing.page, None, scans=scans, budget_exhausted=True,
                )
            try:
                listing = scroll_conversations(
                    actions, direction, deadline=deadline,
                    operation_id=operation_id, before=listing,
                )
            except BossActionError as error:
                if error.reason == "timeout":
                    return ConversationLocation(
                        "not_found", listing.page, None, scans=scans, budget_exhausted=True,
                    )
                raise
            scans += 1
            match = _match_location(listing, ref)
            if match is not None:
                return replace(match, scans=scans)
            if listing.changed is False:
                break
    return ConversationLocation("not_found", listing.page, None, scans=scans)


def _message_overlap(messages: tuple[Message, ...]) -> tuple[str, ...]:
    """生成不含正文的消息视口重叠指纹，不宣称其为稳定消息 ID。"""

    return tuple(
        sha256("\x1f".join((
            message.message_id or "", message.timestamp_text or "",
            message.direction.value, message.type.value, message.content or "",
        )).encode("utf-8")).hexdigest()
        for message in messages
    )


def scroll_conversation(
    actions: BossActions,
    direction: str,
    *,
    deadline: float,
    operation_id: str,
    expected_ref: ConversationRef | None = None,
) -> ConversationView:
    """按内容方向滚动聊天视口一次；down 浏览后续内容并保留重叠核对依据。"""

    if direction not in {"up", "down"}:
        raise ValueError("direction must be up or down")
    page, xml = _read_page(actions, deadline, operation_id)
    if page.kind != PageKind.CHAT:
        raise _error(actions, "unsupported_page", operation_id, page)
    if xml is None:
        raise _error(actions, "invalid_page", operation_id, page)
    if expected_ref is not None:
        _verify_chat_identity(actions, xml, expected_ref, page, operation_id, require_all=True)
    before = _view_from_xml(page, xml, expected_ref)
    _swipe(actions, page, direction=direction, deadline=deadline, operation_id=operation_id)
    try:
        new_page, new_xml = _read_page(actions, deadline, operation_id)
    except BossActionError as error:
        error.page = error.page or page
        error.effect_may_have_occurred = True
        raise
    if new_page.kind != PageKind.CHAT:
        raise _error(actions, "navigation_not_confirmed", operation_id, new_page, effect=True)
    if new_xml is None:
        raise _error(actions, "invalid_page", operation_id, new_page, effect=True)
    if expected_ref is not None:
        _verify_chat_identity(actions, new_xml, expected_ref, new_page, operation_id, require_all=True)
    after = _view_from_xml(new_page, new_xml, expected_ref)
    before_keys = set(_message_overlap(before.messages))
    overlap = tuple(key for key in _message_overlap(after.messages) if key in before_keys)
    return replace(after, overlap_evidence=overlap)


__all__ = [
    "ConversationFilterMode",
    "chat_input_draft_sha256",
    "ConversationFilter",
    "ConversationKind",
    "ConversationRef",
    "ConversationSummary",
    "ListPage",
    "Message",
    "MessageDirection",
    "MessageType",
    "ConversationView",
    "open_conversation",
    "read_conversation",
    "locate_message",
    "locate_conversation",
    "read_conversation_list",
    "scroll_conversation",
    "scroll_conversations",
    "set_conversation_filter",
    "restore_conversation_filter",
]
