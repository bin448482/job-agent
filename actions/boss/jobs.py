"""读取 BOSS 当前可见职位卡片与详情，并保留采集范围证据。"""

from __future__ import annotations

import hashlib
import json
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from actions.device.interface import DeviceError

from . import navigation
from .types import BossActionError, JobsSource, ListPage, PageKind, PageState

if TYPE_CHECKING:
    from .actions import BossActions


@dataclass(frozen=True)
class JobRef:
    """保存可见职位身份线索；无平台 ID 时不把线索提升为永久 ID。"""

    platform: str = "boss"
    stable_id: str | None = None
    title: str | None = None
    company: str | None = None
    recruiter: str | None = None
    source: JobsSource | None = None

    def __post_init__(self) -> None:
        """校验 BOSS 引用的平台标记及可见身份字段类型。"""

        if self.platform != "boss":
            raise ValueError("platform must be boss")
        for name, value in (
            ("stable_id", self.stable_id), ("title", self.title),
            ("company", self.company), ("recruiter", self.recruiter),
        ):
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError(f"{name} must be a non-empty string or None")


@dataclass(frozen=True)
class JobSummary:
    """记录职位列表当前可见字段，未能语义识别的要求原样保留。"""

    ref: JobRef
    salary: str | None
    location: str | None
    experience: str | None
    education: str | None
    visible_attributes: tuple[str, ...]
    missing_fields: tuple[str, ...]
    unresolved_fields: tuple[str, ...]


@dataclass(frozen=True)
class JobMatchSuggestionRecoveryResult:
    """记录只读核对并关闭“与职位要求不匹配”建议层后的稳定证据。"""

    status: str
    reason: str | None
    page: PageState | None
    close_clicks: int
    identity_matched: bool
    dialog_present: bool
    returned_to_detail: bool


@dataclass(frozen=True)
class JobDetail:
    """返回详情页已读字段、一次滚动观察及保守的完整度结论。"""

    ref: JobRef
    salary: str | None
    location: str | None
    experience: str | None
    education: str | None
    description: str | None
    communication_action: str | None
    visible_text: tuple[str, ...]
    missing_fields: tuple[str, ...]
    field_conflicts: tuple[str, ...]
    completeness: Literal["partial"]
    completeness_evidence: tuple[str, ...]
    scroll_attempted: bool
    scroll_changed: bool | None
    expanded: bool | None


@dataclass(frozen=True)
class _Card:
    """保留当前 XML 中卡片的临时点击矩形，不把矩形放进职位身份。"""

    summary: JobSummary
    bounds: tuple[int, int, int, int] | None
    target_bounds: tuple[int, int, int, int] | None = None


@dataclass(frozen=True)
class _ListSnapshot:
    """保存列表读取结果及仅用于本次视口操作的容器矩形。"""

    page: ListPage[JobSummary]
    state: PageState
    container: tuple[int, int, int, int]
    cards: tuple[_Card, ...]
    root: ET.Element | None = None


_CARD_IDS = {"view_job_card", "tv_position_name"}
_DETAIL_IDS = {
    "tv_job_name": "title",
    "tv_job_salary": "salary",
    "tv_com_name": "company",
    "tv_required_location": "location",
    "tv_required_work_exp": "experience",
    "tv_required_degree": "education",
    "tv_boss_name": "recruiter",
    "tv_description": "description",
    "btn_chat": "communication_action",
}


def _resource(node: ET.Element) -> str:
    """提取 UI 节点资源 ID 的末段，供页面结构匹配。"""

    return node.attrib.get("resource-id", "").rsplit("/", 1)[-1]


def _text(node: ET.Element) -> str | None:
    """返回 UI 节点当前显示的文本或无障碍描述，空白保持缺失。"""

    value = node.attrib.get("text", "").strip() or node.attrib.get("content-desc", "").strip()
    return value or None


def _field(root: ET.Element, resource_id: str) -> str | None:
    """按现场结构中已观察到的资源 ID 读取一个显示字段。"""

    return next(
        (_text(node) for node in root.iter() if _resource(node) == resource_id and _text(node)),
        None,
    )


def _bounds(node: ET.Element) -> tuple[int, int, int, int] | None:
    """解析 UI XML 边界；缺失、损坏或零面积矩形均不作为动作目标。"""

    value = node.attrib.get("bounds", "")
    try:
        left_top, right_bottom = value.split("][")
        left, top = (int(part) for part in left_top.removeprefix("[").split(","))
        right, bottom = (int(part) for part in right_bottom.removesuffix("]").split(","))
    except (ValueError, TypeError):
        return None
    if left < 0 or top < 0 or left >= right or top >= bottom:
        return None
    return left, top, right, bottom


def _selected_source(root: ET.Element, page: PageState) -> JobsSource | None:
    """只报告当前 XML 明确选中的已知职位来源。"""

    tabs = [node for node in root.iter() if _resource(node) == "tv_tab_label"]
    selected = [
        node for node in tabs if node.attrib.get("selected", "").casefold() == "true"
    ]
    if tabs:
        if len(selected) != 1:
            return page.source
        if _text(selected[0]) == "推荐":
            return JobsSource.RECOMMENDED
        return None
    return page.source


def _detail_page(
    state: PageState,
    root: ET.Element,
    *,
    boss_package: str = navigation.BOSS_PACKAGE,
) -> bool:
    """用详情 Activity 或已观察的详情字段组合识别职位详情页。"""

    ids = {_resource(node) for node in root.iter()}
    if state.package != boss_package:
        return False
    if state.activity and state.activity.endswith("BossJobPagerActivity") and "rv_list" in ids:
        return True
    return {"rv_list", "tv_description", "btn_chat"}.issubset(ids)


def _error(
    actions: BossActions,
    reason: str,
    operation_id: str,
    page: PageState | None,
    *,
    effect_may_have_occurred: bool = False,
    device_error: DeviceError | None = None,
) -> BossActionError:
    """构造不含 UI 正文、但保留业务与设备操作关联的错误。"""

    return navigation._action_error(
        actions, reason, operation_id, page,
        effect_may_have_occurred=effect_may_have_occurred,
        device_error=device_error,
    )


def _read_view(
    actions: BossActions, *, deadline: float, operation_id: str
) -> tuple[PageState, ET.Element]:
    """读取当前页面及 UI 树，并用导航 helper 共享总预算和 trace 父 ID。"""

    state, ui_xml = navigation._read_page(
        actions, deadline=deadline, operation_id=operation_id
    )
    if ui_xml is None:
        raise _error(actions, "unsupported_page", operation_id, state)
    try:
        return state, ET.fromstring(ui_xml)
    except ET.ParseError as error:
        raise _error(actions, "invalid_page", operation_id, state) from error


def _list_snapshot(
    actions: BossActions, *, deadline: float, operation_id: str
) -> _ListSnapshot:
    """读取当前可见职位卡片，空/加载标记不明确时返回 unclassified。"""

    state, root = _read_view(actions, deadline=deadline, operation_id=operation_id)
    container_node = next(
        (node for node in root.iter() if _resource(node) in {"rv_list", "recycler_view"}), None
    )
    tabs = [node for node in root.iter() if _resource(node) == "tv_tab_label"]
    is_list = container_node is not None and (
        bool(tabs) or state.kind == PageKind.JOBS
    ) and not _detail_page(state, root, boss_package=actions.boss_package)
    if state.package != actions.boss_package or not is_list:
        raise _error(actions, "unsupported_page", operation_id, state)
    container = _bounds(container_node)
    if container is None:
        raise _error(actions, "invalid_bounds", operation_id, state)

    source = _selected_source(root, state)
    cards: list[_Card] = []
    for row in list(container_node):
        row_nodes = list(row.iter())
        observed_interact_card = {"cl_card_container", "boss_job_card_view"}.issubset(
            {_resource(node) for node in row_nodes}
        )
        if row.attrib.get("clickable", "").casefold() != "true" and not observed_interact_card:
            continue
        row_bounds = _bounds(row)
        if row.attrib.get("visible-to-user", "").casefold() == "false" or row_bounds is None:
            continue
        if (row_bounds[2] <= container[0] or row_bounds[0] >= container[2]
                or row_bounds[3] <= container[1] or row_bounds[1] >= container[3]):
            continue
        if not any(_resource(node) in _CARD_IDS for node in row_nodes):
            continue
        title = _normalize_title(_field(row, "tv_position_name"))
        if observed_interact_card and not any(
            _resource(node) == "tv_company_name" and _bounds(node) is not None for node in row_nodes
        ):
            continue
        company = _normalize_company(_field(row, "tv_company_name"))
        recruiter = _normalize_recruiter(_field(row, "tv_employer"))
        salary = _field(row, "tv_salary_statue")
        requirement = next(
            (node for node in row_nodes if _resource(node) == "fl_require_info"), None
        )
        visible_attributes = tuple(
            value for node in requirement.iter() for value in [_text(node)] if value
        ) if requirement is not None else ()
        missing = tuple(
            name for name, value in (
                ("title", title), ("company", company), ("recruiter", recruiter),
                ("salary", salary),
            ) if value is None
        )
        ref = JobRef(
            title=title, company=company, recruiter=recruiter, source=source
        )
        cards.append(_Card(
            JobSummary(
                ref, salary, None, None, None, visible_attributes, missing,
                ("location", "experience", "education"),
            ),
            row_bounds,
            next((_bounds(node) for node in row_nodes
                  if _resource(node) == "tv_company_name"), None) if observed_interact_card else None,
        ))

    evidence: list[str] = []
    has_readable_card = any(
        card.summary.ref.title or card.summary.ref.company or card.summary.ref.recruiter
        or card.summary.salary for card in cards
    )
    status = "ready" if has_readable_card else "unclassified"
    if not has_readable_card:
        list_nodes = list(container_node.iter())
        ids = {_resource(node).casefold() for node in list_nodes}
        classes = {node.attrib.get("class", "").casefold() for node in list_nodes}
        loading = any(
            "progressbar" in class_name or any(
                marker in class_name for marker in ("loading", "skeleton", "shimmer")
            ) for class_name in classes
        ) or any(
            any(marker in resource for marker in ("loading", "skeleton", "shimmer"))
            for resource in ids
        )
        empty = any(
            any(marker in resource for marker in ("empty", "no_data", "no_result"))
            for resource in ids
        ) or any(
            any(marker in class_name for marker in ("empty", "no_data", "no_result"))
            for class_name in classes
        )
        if loading and not empty:
            status = "loading"
            evidence.append("visible_loading_structure")
        elif empty and not loading:
            status = "empty"
            evidence.append("visible_empty_structure")
        elif empty and loading:
            evidence.append("conflicting_empty_and_loading_structure")
        if cards and not evidence:
            evidence.append("card_structure_without_readable_identity_fields")

    signature = repr((
        source.value if source else None,
        tuple((card.summary, card.bounds) for card in cards),
        status,
    )).encode("utf-8")
    viewport_id = hashlib.sha256(signature).hexdigest()
    page = ListPage(
        items=tuple(card.summary for card in cards),
        status=status,
        source=source,
        viewport_id=viewport_id,
        status_evidence=tuple(evidence),
    )
    return _ListSnapshot(page, state, container, tuple(cards), root)


def _gesture(
    actions: BossActions,
    container: tuple[int, int, int, int],
    direction: str,
    *,
    deadline: float,
    operation_id: str,
    page: PageState,
    after_effect: bool = False,
) -> None:
    """在最新滚动容器内按内容方向滑动，并关联第一层设备操作。"""

    left, top, right, bottom = container
    width, height = right - left, bottom - top
    margin = max(1, int(height * 0.1))
    distance = int(height * 0.35)
    if width <= 0 or height <= 2 * margin or distance <= 0:
        raise _error(actions, "invalid_bounds", operation_id, page,
                     effect_may_have_occurred=after_effect)
    center_x = (left + right) // 2
    if direction == "down":
        y1, y2 = bottom - margin, max(top + margin, bottom - margin - distance)
    else:
        y1, y2 = top + margin, min(bottom - margin, top + margin + distance)
    remaining = navigation._remaining_timeout(actions, deadline, operation_id, page)
    try:
        size = actions.device.get_screen_size(
            timeout_s=remaining, parent_operation_id=operation_id
        )
    except DeviceError as error:
        raise _error(actions, error.reason, operation_id, page,
                     effect_may_have_occurred=after_effect, device_error=error) from error
    if not (0 <= left < right <= size.width and 0 <= top < bottom <= size.height):
        raise _error(actions, "target_out_of_bounds", operation_id, page,
                     effect_may_have_occurred=after_effect)
    remaining = navigation._remaining_timeout(actions, deadline, operation_id, page)
    try:
        actions.device.swipe(
            center_x, y1, center_x, y2, 300,
            timeout_s=remaining, parent_operation_id=operation_id,
        )
    except DeviceError as error:
        raise _error(actions, error.reason, operation_id, page,
                     effect_may_have_occurred=after_effect, device_error=error) from error


def _identity_fields(ref: JobRef) -> tuple[tuple[str, str], ...]:
    """返回引用中实际存在的身份字段，不制造职位编号或索引。"""

    return tuple(
        (name, value) for name, value in (
            ("title", ref.title), ("company", ref.company), ("recruiter", ref.recruiter)
        ) if value
    )


def _identity_match(expected: JobRef, observed: JobRef) -> bool | None:
    """比较身份字段；True/False 可判定，None 表示现场证据不足。"""

    if expected.stable_id is not None:
        if observed.stable_id is None:
            return None
        return expected.stable_id == observed.stable_id
    fields = _identity_fields(expected)
    if not fields:
        return None
    if expected.source and observed.source and expected.source != observed.source:
        return False
    observed_values = dict(_identity_fields(observed))
    # 已可见字段与期望值明确不同即可判定不是同一职位；其他字段缺失不得掩盖这一事实。
    if any(name in observed_values and observed_values[name] != value for name, value in fields):
        return False
    if any(name not in observed_values for name, _ in fields):
        return None
    return True


def _overlap(before: tuple[JobSummary, ...], after: tuple[JobSummary, ...]) -> tuple[tuple[JobRef, ...], bool]:
    """保留两视口间唯一匹配的可见身份，并标记身份不完整造成的覆盖缺口。"""

    before_keys = [_identity_fields(item.ref) for item in before]
    after_keys = [_identity_fields(item.ref) for item in after]
    complete = (
        all(len(key) == 3 and before_keys.count(key) == 1 for key in before_keys)
        and all(len(key) == 3 and after_keys.count(key) == 1 for key in after_keys)
    )
    matches: list[JobRef] = []
    for item, key in zip(before, before_keys):
        if len(key) != 3:
            continue
        candidates = [other for other, other_key in zip(after, after_keys) if other_key == key]
        if len(candidates) == 1 and sum(other_key == key for other_key in before_keys) == 1:
            matches.append(item.ref)
    return tuple(matches), complete


def read_job_list(actions: BossActions, *, deadline: float, operation_id: str) -> ListPage[JobSummary]:
    """读取职位列表当前视口；不声称遍历完成，未知空态返回 unclassified。"""

    return _list_snapshot(actions, deadline=deadline, operation_id=operation_id).page


def scroll_jobs(
    actions: BossActions,
    direction: str,
    *,
    deadline: float,
    operation_id: str,
) -> ListPage[JobSummary]:
    """按内容方向滚动重读；down 浏览后续并手指由下向上滑，up 浏览之前并由上向下滑。"""

    if direction not in {"up", "down"}:
        raise ValueError("direction must be up or down")
    before = _list_snapshot(actions, deadline=deadline, operation_id=operation_id)
    if before.page.status != "ready":
        return before.page
    _gesture(
        actions, before.container, direction,
        deadline=deadline, operation_id=operation_id, page=before.state,
    )
    try:
        after = _list_snapshot(actions, deadline=deadline, operation_id=operation_id)
    except BossActionError as error:
        error.effect_may_have_occurred = True
        raise
    except DeviceError as error:
        raise _error(actions, error.reason, operation_id, before.state,
                     effect_may_have_occurred=True, device_error=error) from error
    overlap, overlap_complete = _overlap(before.page.items, after.page.items)
    return replace(
        after.page,
        changed=before.page.viewport_id != after.page.viewport_id,
        overlap_refs=overlap,
        overlap_complete=overlap_complete,
    )


_ROLE_WORDS = ("招聘者", "招聘", "HR", "人事", "经理", "总监", "主管", "猎头",
               "顾问", "负责人", "创始人", "CEO", "CTO", "人才经纪人")
# 详情招聘者标题可能展示中介/猎头方；其前缀不是客户公司，不能作为公司身份。
_AGENCY_MARKERS = ("代理机构", "人才经纪人", "猎头")
_CLIENT_COMPANY_LABEL = re.compile(r"^客户公司\s*[:：]\s*(?P<company>.+)$")


def _normalize_title(value: str | None) -> str | None:
    """去掉列表卡片标题两侧的徽标字符，避免与详情标题不相等。"""

    if value is None:
        return None
    normalized = value.strip().lstrip("@% ").rstrip("@% &")
    return normalized or None


def _normalize_recruiter(value: str | None) -> str | None:
    """去掉列表卡片中“姓名 · 角色”的角色段；无法确认是角色时保留原名。"""

    if value is None:
        return None
    normalized = value.strip()
    for separator in ("·", "•"):
        if separator in normalized:
            name, role = normalized.split(separator, 1)
            if any(word.casefold() in role.casefold() for word in _ROLE_WORDS):
                normalized = name.strip()
            break
    return normalized or None


def _normalize_company(value: str | None) -> str | None:
    """去掉详情“客户公司：”标签，返回实际客户公司名；其它值保持原样。"""

    if value is None:
        return None
    text = value.strip()
    match = _CLIENT_COMPANY_LABEL.match(text)
    if match:
        text = match.group("company").strip()
    return text or None


def _detail_values(root: ET.Element) -> dict[str, str | None]:
    """按详情中实测过的资源 ID 读取职位字段及采集范围文本。"""

    values = {
        field: _field(root, resource_id)
        for resource_id, field in _DETAIL_IDS.items()
    }
    values["title"] = _normalize_title(values.get("title"))
    values["recruiter"] = _normalize_recruiter(values.get("recruiter"))
    values["company"] = _normalize_company(values.get("company"))
    if not values.get("company"):
        # 真机详情页没有 tv_com_name，公司名位于 tv_boss_title 的“公司 • 角色”前段；
        # 角色明确是代理机构/人才经纪人/猎头时，前缀是中介方而非客户公司，保持未知。
        header = _field(root, "tv_boss_title") or ""
        prefix, role = header, ""
        for separator in ("•", "·"):
            if separator in header:
                prefix, role = header.split(separator, 1)
                break
        company = prefix.strip()
        if company and not any(marker in role or marker in header for marker in _AGENCY_MARKERS):
            values["company"] = _normalize_company(company)
    return values


def _merge_text(first: str | None, second: str | None) -> str | None:
    """合并两次详情视口的文本节点，消除完全重复和首尾重叠。"""

    if not first:
        return second
    if not second or second in first:
        return first
    if first in second:
        return second
    overlap = min(len(first), len(second))
    while overlap and first[-overlap:] != second[:overlap]:
        overlap -= 1
    return first + ("" if overlap else "\n") + second[overlap:]


def _company_compatible(first: str, second: str) -> bool:
    """判定公司简称与全称是否指向同一家公司；互不包含时视为不同。"""

    left, right = first.strip(), second.strip()
    return bool(left) and bool(right) and (left == right or left in right or right in left)


def _restore_detail_fields(
    actions: BossActions, state: PageState, root: ET.Element,
    *, deadline: float, operation_id: str,
) -> tuple[PageState, ET.Element, dict[str, str | None]]:
    """在详情容器内向顶部滚动直至身份字段可见或视口不变，返回详情实读字段。

    不再与列表字段比对：展示文本在列表与详情两页并不等价，点击能够进入
    当前详情页即以该详情为准读取字段，字段仍不可见时原样返回由调用方处理。
    """

    fields = _detail_values(root)
    for attempt in range(6):
        if state.package != actions.boss_package or state.kind != PageKind.JOB_DETAIL:
            raise _error(actions, "detail_not_confirmed", operation_id, state)
        fields = _detail_values(root)
        if fields.get("title") and fields.get("company") and fields.get("recruiter"):
            return state, root, fields
        if attempt == 5:
            break
        scroll_node = next((node for node in root.iter()
                            if _resource(node) == "rv_list"
                            and node.get("scrollable", "").casefold() == "true"), None)
        bounds = _bounds(scroll_node) if scroll_node is not None else None
        if bounds is None:
            break
        previous = ET.tostring(root)
        _gesture(actions, bounds, "up", deadline=deadline, operation_id=operation_id, page=state)
        state, root = _read_view(actions, deadline=deadline, operation_id=operation_id)
        if ET.tostring(root) == previous:
            fields = _detail_values(root)
            break
    return state, root, fields


def _make_detail(
    before: dict[str, str | None],
    after: dict[str, str | None],
    expected_ref: JobRef | None,
    *,
    scroll_attempted: bool,
    scroll_changed: bool | None,
) -> JobDetail:
    """组装详情字段并始终保留未能证明全文时的 partial 状态。"""

    values = dict(before)
    for name, value in after.items():
        if name == "description":
            values[name] = _merge_text(values.get(name), value)
        elif not values.get(name):
            values[name] = value
    ref = JobRef(
        title=values.get("title"), company=values.get("company"),
        recruiter=values.get("recruiter"),
        source=expected_ref.source if expected_ref else None,
    )
    missing = tuple(
        name for name in (
            "title", "company", "recruiter", "salary", "location", "experience",
            "education", "description", "communication_action",
        ) if values.get(name) is None
    )
    visible_text = tuple(dict.fromkeys(
        value for name, value in values.items() if name != "description" and value
    ))
    conflicts = tuple(sorted(
        name for name, first in before.items()
        if name != "description" and first and after.get(name)
        and first != after[name]
        # 列表用公司简称、详情用全称属于同一公司，不记为身份冲突。
        and not (name == "company" and _company_compatible(first, after[name]))
    ))
    return JobDetail(
        ref=ref,
        salary=values.get("salary"), location=values.get("location"),
        experience=values.get("experience"), education=values.get("education"),
        description=values.get("description"),
        communication_action=values.get("communication_action"),
        visible_text=visible_text,
        missing_fields=missing,
        field_conflicts=conflicts,
        completeness="partial",
        completeness_evidence=("current_viewports_only", "no_end_of_content_evidence"),
        scroll_attempted=scroll_attempted,
        scroll_changed=scroll_changed,
        expanded=None,
    )


def _detail_description_texts(root: ET.Element) -> set[str]:
    """收集详情页全部非空描述文本，供滚动前后匹配同一职位的内容锚点。

    真实页面可能同时包含“薪资详情”和“职位详情”两个 tv_description 节点，
    滚动后前一个节点可能移出当前视口；不能只比较首个节点。
    """

    return {
        text for node in root.iter()
        if _resource(node) == "tv_description" and (text := _text(node))
    }


def _read_detail(
    actions: BossActions,
    *,
    deadline: float,
    operation_id: str,
    expected_ref: JobRef | None = None,
    initial_state: PageState | None = None,
    initial_root: ET.Element | None = None,
    earlier_effect: bool = False,
) -> JobDetail:
    """读取详情当前视口并最多执行一次证据支持的详情容器滚动。"""

    if initial_root is None or initial_state is None:
        try:
            state, root = _read_view(actions, deadline=deadline, operation_id=operation_id)
        except BossActionError as error:
            error.effect_may_have_occurred |= earlier_effect
            raise
        except DeviceError as error:
            raise _error(actions, error.reason, operation_id, None,
                         effect_may_have_occurred=earlier_effect,
                         device_error=error) from error
    else:
        state, root = initial_state, initial_root
    if not _detail_page(state, root, boss_package=actions.boss_package):
        raise _error(actions, "unsupported_page", operation_id, state,
                     effect_may_have_occurred=earlier_effect)
    before = _detail_values(root)
    # 不再将详情展示字段与列表字段逐项比对：客户端内部以职位 ID 打开详情，
    # 展示文本在两页的排版与归一化并不等价；点击前唯一重定位与详情页确认
    # 已在 open_job 中完成，expected_ref 仅保留来源标记供组装结果。
    scroll_node = next(
        (node for node in root.iter()
         if _resource(node) == "rv_list" and node.attrib.get("scrollable", "").casefold() == "true"),
        None,
    )
    scroll_bounds = _bounds(scroll_node) if scroll_node is not None else None
    if scroll_bounds is None:
        return _make_detail(before, {}, expected_ref,
                            scroll_attempted=False, scroll_changed=None)
    try:
        _gesture(
            actions, scroll_bounds, "down", deadline=deadline, operation_id=operation_id,
            page=state, after_effect=earlier_effect,
        )
    except BossActionError as error:
        error.effect_may_have_occurred |= earlier_effect
        raise
    try:
        next_state, next_root = _read_view(actions, deadline=deadline, operation_id=operation_id)
    except BossActionError as error:
        error.effect_may_have_occurred = True
        raise
    except DeviceError as error:
        raise _error(actions, error.reason, operation_id, state,
                     effect_may_have_occurred=True, device_error=error) from error
    if not _detail_page(next_state, next_root, boss_package=actions.boss_package):
        raise _error(actions, "detail_not_confirmed", operation_id, next_state,
                     effect_may_have_occurred=True)
    after = _detail_values(next_root)
    # 招聘者标题中的雇主品牌与下方工商公司名是不同字段，不能因不互含而判为换职位。
    # 仅在同一详情滚动前后共享完全相同的非空 JD 文本锚点时保留已核验品牌；不推导品牌/法人别名。
    if (not _field(root, "tv_com_name") and _field(root, "tv_boss_title")
            and _field(next_root, "tv_com_name") and before.get("company")
            and _detail_description_texts(root) & _detail_description_texts(next_root)):
        after["company"] = before.get("company")
    after_detail = _make_detail(before, after, expected_ref,
                                scroll_attempted=True, scroll_changed=True)
    changed = ET.tostring(root) != ET.tostring(next_root)
    return replace(after_detail, scroll_changed=changed)


def read_job_detail(actions: BossActions, *, deadline: float, operation_id: str) -> JobDetail:
    """读取当前职位详情并保留可见范围；无法证明全文时始终标为 partial。"""

    return _read_detail(actions, deadline=deadline, operation_id=operation_id)


def _evidence_screenshot(
    actions: BossActions,
    *,
    deadline: float,
    operation_id: str,
    page: PageState,
) -> bytes | None:
    """尝试保存当前屏幕；取证失败不得影响卡片定位或点击。"""

    try:
        remaining = navigation._remaining_timeout(actions, deadline, operation_id, page)
        return actions.device.screenshot(
            timeout_s=remaining, parent_operation_id=operation_id
        )
    except (DeviceError, BossActionError):
        return None


def _evidence_html(
    png_name: str,
    *,
    card_bounds: tuple[int, int, int, int] | None,
    target_bounds: tuple[int, int, int, int] | None,
    tap: tuple[int, int],
    width: int,
    height: int,
) -> str:
    """生成叠加卡片、点击区域和实际点击点的本机 HTML 取证标注。"""

    def box(bounds: tuple[int, int, int, int] | None, color: str) -> str:
        if bounds is None:
            return ""
        left, top, right, bottom = bounds
        return (
            f'<div style="position:absolute;left:{left}px;top:{top}px;'
            f'width:{right - left}px;height:{bottom - top}px;'
            f'border:3px solid {color};box-sizing:border-box;"></div>'
        )

    x, y = tap
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<title>open_job evidence</title></head>"
        f"<body style='margin:0;background:#000;'>"
        f"<div style='position:relative;width:{width}px;height:{height}px;'>"
        f"<img src='{png_name}' style='position:absolute;left:0;top:0;'>"
        f"{box(card_bounds, '#1a73e8')}{box(target_bounds, '#34a853')}"
        f"<div style='position:absolute;left:{x - 12}px;top:{y}px;width:24px;height:2px;background:#ea4335;'></div>"
        f"<div style='position:absolute;left:{x}px;top:{y - 12}px;width:2px;height:24px;background:#ea4335;'></div>"
        "</div></body></html>"
    )


class _OpenEvidence:
    """把一次 open_job 点击前后的本机图像、XML、矩形与点击点写到同一目录。"""

    def __init__(self, directory: str | Path) -> None:
        """记录取证目录；实际创建和写入失败均只登记，不中止职位动作。"""

        self.directory = Path(directory)
        self._payloads: dict[str, dict[str, object]] = {}

    def _write(self, name: str, data: str | bytes) -> bool:
        """写入一个取证文件；目录或权限错误返回 False 而不抛给业务动作。"""

        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            target = self.directory / name
            if isinstance(data, bytes):
                target.write_bytes(data)
            else:
                target.write_text(data, encoding="utf-8")
            return True
        except OSError:
            return False

    def before(
        self,
        *,
        operation_id: str,
        attempt: int,
        listing: _ListSnapshot,
        card: _Card,
        tap: tuple[int, int],
        screen_size: tuple[int, int],
        screenshot: bytes | None,
    ) -> str:
        """保存点击前列表 XML、截图、目标矩形和实际点击点，并返回本轮文件前缀。"""

        prefix = f"{operation_id}-attempt{attempt}"
        errors: list[str] = []
        if listing.root is not None and not self._write(
            f"{prefix}-before.xml", ET.tostring(listing.root, encoding="utf-8")
        ):
            errors.append("before_xml")
        payload: dict[str, object] = {
            "operation_id": operation_id,
            "attempt": attempt,
            "phase": "before",
            "identity": {
                "title": card.summary.ref.title,
                "company": card.summary.ref.company,
                "recruiter": card.summary.ref.recruiter,
            },
            "card_bounds": list(card.bounds) if card.bounds is not None else None,
            "target_bounds": list(card.target_bounds) if card.target_bounds is not None else None,
            "container_bounds": list(listing.container),
            "tap": list(tap),
            "screen_size": [screen_size[0], screen_size[1]],
            "xml": f"{prefix}-before.xml",
            "screenshot": None,
            "annotation": None,
            "outcome": None,
            "errors": errors,
        }
        if screenshot is not None and self._write(f"{prefix}-before.png", screenshot):
            payload["screenshot"] = f"{prefix}-before.png"
            annotation = _evidence_html(
                f"{prefix}-before.png",
                card_bounds=card.bounds,
                target_bounds=card.target_bounds,
                tap=tap,
                width=screen_size[0],
                height=screen_size[1],
            )
            if self._write(f"{prefix}-before.html", annotation):
                payload["annotation"] = f"{prefix}-before.html"
        self._payloads[prefix] = payload
        self._save(prefix)
        return prefix

    def after(
        self,
        *,
        prefix: str,
        page: PageState,
        root: ET.Element | None,
        outcome: str,
        screenshot: bytes | None,
    ) -> None:
        """保存点击后详情 XML/截图并记录结论；未成功打开详情时仍保留现场。"""

        payload = self._payloads.get(prefix)
        if payload is None:
            return
        payload["phase"] = "after"
        payload["outcome"] = outcome
        payload["page_kind"] = page.kind.value
        payload["activity"] = page.activity
        if root is not None:
            if self._write(f"{prefix}-after.xml", ET.tostring(root, encoding="utf-8")):
                payload["after_xml"] = f"{prefix}-after.xml"
            else:
                payload["errors"].append("after_xml")  # type: ignore[union-attr]
        if screenshot is not None and self._write(f"{prefix}-after.png", screenshot):
            payload["after_screenshot"] = f"{prefix}-after.png"
        self._save(prefix)

    def _save(self, prefix: str) -> None:
        """把仍在内存中的同一轮取证汇总写回 JSON。"""

        payload = self._payloads[prefix]
        if not self._write(
            f"{prefix}.json", json.dumps(payload, ensure_ascii=False, indent=2)
        ):
            payload["errors"].append("json")  # type: ignore[union-attr]


def _fully_visible_card(
    actions: BossActions, ref: JobRef, *, deadline: float, operation_id: str,
) -> tuple[_ListSnapshot, _Card]:
    """按身份重定位卡片；优先保证实际点击区域完整可见，必要时最多滚动三次。"""

    for attempt in range(4):
        before = _list_snapshot(actions, deadline=deadline, operation_id=operation_id)
        comparisons = [(_identity_match(ref, card.summary.ref), card) for card in before.cards]
        matches = [card for matched, card in comparisons if matched is True]
        if not matches:
            reason = "identity_unavailable" if (
                any(matched is None for matched, _ in comparisons) or not _identity_fields(ref)
            ) else "job_not_visible"
            raise _error(actions, reason, operation_id, before.state)
        if len(matches) != 1:
            raise _error(actions, "target_ambiguous", operation_id, before.state)
        card = matches[0]
        if card.bounds is None:
            raise _error(actions, "target_unavailable", operation_id, before.state)
        box_left, box_top, box_right, box_bottom = before.container
        # 有明确公司控件时，只要实际点击区域完整位于视口内即可点击；
        # 整卡被视口边缘截断但点击区域仍可见，不应再触发多余滚动。
        left, top, right, bottom = card.target_bounds or card.bounds
        if box_left <= left and right <= box_right and box_top + 4 < top and bottom < box_bottom - 4:
            return before, card
        if attempt == 3 or left < box_left or right > box_right:
            raise _error(actions, "target_not_fully_visible", operation_id, before.state)
        _gesture(actions, before.container, "down" if bottom >= box_bottom - 4 else "up",
                 deadline=deadline, operation_id=operation_id, page=before.state)
        time.sleep(min(0.3, navigation._remaining_timeout(actions, deadline, operation_id, before.state)))
    raise AssertionError("unreachable")


def _tap_bounds(
    actions: BossActions,
    bounds: tuple[int, int, int, int],
    page: PageState,
    *,
    deadline: float,
    operation_id: str,
    effect_before: bool = False,
) -> None:
    """核对屏幕范围后通过设备接口只点击一次指定控件边界中心。"""

    left, top, right, bottom = bounds
    try:
        size = actions.device.get_screen_size(
            timeout_s=navigation._remaining_timeout(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
    except DeviceError as error:
        raise _error(
            actions, error.reason, operation_id, page,
            effect_may_have_occurred=effect_before, device_error=error,
        ) from error
    except BossActionError as error:
        error.effect_may_have_occurred |= effect_before
        raise
    if not (0 <= left < right <= size.width and 0 <= top < bottom <= size.height):
        raise _error(
            actions, "target_out_of_bounds", operation_id, page,
            effect_may_have_occurred=effect_before,
        )
    try:
        remaining = navigation._remaining_timeout(actions, deadline, operation_id, page)
        actions.device.tap(
            (left + right) // 2, (top + bottom) // 2,
            timeout_s=remaining, parent_operation_id=operation_id,
        )
    except DeviceError as error:
        raise _error(
            actions, error.reason, operation_id, page,
            effect_may_have_occurred=True, device_error=error,
        ) from error
    except BossActionError as error:
        error.effect_may_have_occurred |= effect_before
        raise


def _dismiss_job_match_suggestion(
    actions: BossActions,
    page: PageState,
    root: ET.Element,
    *,
    deadline: float,
    operation_id: str,
    effect_before: bool = False,
) -> tuple[PageState, ET.Element]:
    """只点击唯一 ``iv_close`` 关闭不匹配建议层并核验回到职位详情。

    禁止点击 ``btn_go`` 或其它按钮；结构歧义/未识别直接失败且零点击；关闭后
    仍有建议层或页面不是职位详情时报 ``job_match_suggestion_close_unverified``，
    不猜测是否已开始沟通。
    """

    dialog = navigation.job_match_suggestion_dialog(root)
    if dialog.status == "absent":
        raise _error(
            actions, "job_match_suggestion_absent", operation_id, page,
            effect_may_have_occurred=effect_before,
        )
    if dialog.status == "ambiguous":
        raise _error(
            actions, "job_match_suggestion_ambiguous", operation_id, page,
            effect_may_have_occurred=effect_before,
        )
    if dialog.status != "ready" or dialog.close_bounds is None:
        raise _error(
            actions, "job_match_suggestion_unrecognized", operation_id, page,
            effect_may_have_occurred=effect_before,
        )
    _tap_bounds(
        actions, dialog.close_bounds, page, deadline=deadline,
        operation_id=operation_id, effect_before=effect_before,
    )
    remaining = max(0.0, deadline - time.monotonic())
    try:
        after_page, after_xml = navigation._read_after_effect(
            actions, deadline=deadline, operation_id=operation_id,
            previous_page=page, wait_s=min(3.0, remaining),
        )
    except BossActionError as error:
        error.effect_may_have_occurred = True
        raise
    except DeviceError as error:
        raise _error(
            actions, error.reason, operation_id, page,
            effect_may_have_occurred=True, device_error=error,
        ) from error
    if (
        after_page.package != actions.boss_package
        or after_page.kind != PageKind.JOB_DETAIL
        or after_xml is None
    ):
        raise _error(
            actions, "job_match_suggestion_close_unverified", operation_id, after_page,
            effect_may_have_occurred=True,
        )
    try:
        after_root = ET.fromstring(after_xml)
    except ET.ParseError as error:
        raise _error(
            actions, "job_match_suggestion_close_unverified", operation_id, after_page,
            effect_may_have_occurred=True,
        ) from error
    if navigation.job_match_suggestion_dialog(after_root).status != "absent":
        raise _error(
            actions, "job_match_suggestion_close_unverified", operation_id, after_page,
            effect_may_have_occurred=True,
        )
    return after_page, after_root


def _recovery_identity_status(root: ET.Element, ref: JobRef) -> str:
    """核对当前详情已读身份字段与待恢复职位记录，返回 matched/mismatch/unavailable。"""

    def normalized(value: str | None) -> str | None:
        """折叠大小写与连续空白后比较展示身份字段。"""

        if not isinstance(value, str) or not value.strip():
            return None
        return " ".join(value.casefold().split())

    observed = _detail_values(root)
    expected_title = normalized(_normalize_title(ref.title))
    expected_company = normalized(_normalize_company(ref.company))
    observed_title = normalized(observed.get("title"))
    observed_company = normalized(observed.get("company"))
    expected_recruiter = normalized(_normalize_recruiter(ref.recruiter))
    if not expected_title or not expected_company:
        return "unavailable"
    if not observed_title or not observed_company:
        return "unavailable"
    if observed_title != expected_title:
        return "mismatch"
    if not _company_compatible(observed_company, expected_company):
        return "mismatch"
    if expected_recruiter and normalized(observed.get("recruiter")) != expected_recruiter:
        return "mismatch"
    return "matched"


def recover_job_match_suggestion(
    actions: BossActions,
    ref: JobRef,
    *,
    deadline: float,
    operation_id: str,
) -> JobMatchSuggestionRecoveryResult:
    """只读核对当前职位详情与不匹配建议层，安全关闭弹层并返回现场证据。

    仅在 BOSS 职位详情页、身份与已保存职位一致、建议层结构完整且唯一可点击
    ``iv_close`` 可用时点击一次关闭并复核回到同一职位详情；任何不符、缺失、
    歧义或关闭后未证实均抛稳定错误且不猜点击。
    """

    if not isinstance(ref, JobRef):
        raise ValueError("ref must be a JobRef")
    state, root = _read_view(actions, deadline=deadline, operation_id=operation_id)
    on_job_detail_activity = bool(
        state.kind == PageKind.JOB_DETAIL
        and state.activity
        and state.activity.endswith("BossJobPagerActivity")
    )
    if state.package != actions.boss_package or not (
        _detail_page(state, root, boss_package=actions.boss_package)
        or on_job_detail_activity
    ):
        raise _error(actions, "job_match_suggestion_page_mismatch", operation_id, state)
    identity_before = _recovery_identity_status(root, ref)
    if identity_before == "mismatch":
        raise _error(actions, "job_match_suggestion_identity_mismatch", operation_id, state)
    dialog = navigation.job_match_suggestion_dialog(root)
    if dialog.status == "absent":
        raise _error(actions, "job_match_suggestion_absent", operation_id, state)
    if dialog.status == "ambiguous":
        raise _error(actions, "job_match_suggestion_ambiguous", operation_id, state)
    if dialog.status != "ready":
        raise _error(actions, "job_match_suggestion_unrecognized", operation_id, state)
    after_page, after_root = _dismiss_job_match_suggestion(
        actions, state, root, deadline=deadline, operation_id=operation_id,
        effect_before=False,
    )
    if after_page.package != actions.boss_package or not _detail_page(
        after_page, after_root, boss_package=actions.boss_package,
    ):
        raise _error(
            actions, "job_match_suggestion_close_unverified", operation_id, after_page,
            effect_may_have_occurred=True,
        )
    identity_after = _recovery_identity_status(after_root, ref)
    if identity_after != "matched":
        reason = (
            "job_match_suggestion_identity_mismatch"
            if identity_before == "unavailable" and identity_after == "mismatch"
            else "job_match_suggestion_close_unverified"
        )
        raise _error(
            actions, reason, operation_id, after_page,
            effect_may_have_occurred=True,
        )
    return JobMatchSuggestionRecoveryResult(
        status="dismissed",
        reason="job_match_suggestion",
        page=after_page,
        close_clicks=1,
        identity_matched=True,
        dialog_present=True,
        returned_to_detail=True,
    )


def open_job(
    actions: BossActions,
    ref: JobRef,
    *,
    deadline: float,
    operation_id: str,
    evidence_dir: str | Path | None = None,
) -> JobDetail:
    """从最新列表按身份重定位职位，点击后确认详情页并读取有限视口。

    传入 evidence_dir 时，按本次操作 ID 与点击次数保存点击前列表截图/XML、
    目标矩形与实际点击点以及点击后详情截图/XML，仅用于本机诊断。
    """

    if not isinstance(ref, JobRef):
        raise ValueError("ref must be a JobRef")
    evidence = _OpenEvidence(evidence_dir) if evidence_dir is not None else None
    detail_state: PageState | None = None
    detail_root: ET.Element | None = None
    evidence_prefix: str | None = None
    for click_attempt in range(2):
        try:
            before, card = _fully_visible_card(
                actions, ref, deadline=deadline, operation_id=operation_id,
            )
        except BossActionError as error:
            error.effect_may_have_occurred |= click_attempt > 0
            raise
        left, top, right, bottom = card.bounds
        remaining = navigation._remaining_timeout(actions, deadline, operation_id, before.state)
        try:
            size = actions.device.get_screen_size(
                timeout_s=remaining, parent_operation_id=operation_id
            )
        except DeviceError as error:
            raise _error(actions, error.reason, operation_id, before.state,
                         device_error=error) from error
        if card.target_bounds is not None:
            target_left, target_top, target_right, target_bottom = card.target_bounds
            if not (left <= target_left < target_right <= right and top <= target_top < target_bottom <= bottom):
                raise _error(actions, "invalid_bounds", operation_id, before.state)
            left, top, right, bottom = card.target_bounds
        if not (0 <= left < right <= size.width and 0 <= top < bottom <= size.height):
            raise _error(actions, "target_out_of_bounds", operation_id, before.state)
        tap_point = ((left + right) // 2, (top + bottom) // 2)
        if evidence is not None:
            evidence_prefix = evidence.before(
                operation_id=operation_id,
                attempt=click_attempt + 1,
                listing=before,
                card=card,
                tap=tap_point,
                screen_size=(size.width, size.height),
                screenshot=_evidence_screenshot(
                    actions, deadline=deadline, operation_id=operation_id, page=before.state,
                ),
            )
        remaining = navigation._remaining_timeout(actions, deadline, operation_id, before.state)
        try:
            actions.device.tap(
                tap_point[0], tap_point[1],
                timeout_s=remaining, parent_operation_id=operation_id,
            )
        except DeviceError as error:
            raise _error(actions, error.reason, operation_id, before.state,
                         device_error=error) from error

        landing_deadline = min(deadline, time.monotonic() + 3.0)
        while True:
            try:
                state, root = _read_view(actions, deadline=deadline, operation_id=operation_id)
            except BossActionError as error:
                error.effect_may_have_occurred = True
                raise
            if _detail_page(state, root, boss_package=actions.boss_package):
                detail_state, detail_root = state, root
                break
            if state.package != actions.boss_package or state.kind != PageKind.JOBS:
                if evidence is not None and evidence_prefix is not None:
                    evidence.after(
                        prefix=evidence_prefix, page=state, root=root,
                        outcome="detail_not_confirmed",
                        screenshot=_evidence_screenshot(
                            actions, deadline=deadline, operation_id=operation_id, page=state,
                        ),
                    )
                raise _error(actions, "detail_not_confirmed", operation_id, state,
                             effect_may_have_occurred=True)
            if time.monotonic() >= landing_deadline:
                if click_attempt == 1:
                    if evidence is not None and evidence_prefix is not None:
                        evidence.after(
                            prefix=evidence_prefix, page=state, root=root,
                            outcome="detail_not_confirmed",
                            screenshot=_evidence_screenshot(
                                actions, deadline=deadline, operation_id=operation_id, page=state,
                            ),
                        )
                    raise _error(actions, "detail_not_confirmed", operation_id, state,
                                 effect_may_have_occurred=True)
                if evidence is not None and evidence_prefix is not None:
                    evidence.after(
                        prefix=evidence_prefix, page=state, root=root,
                        outcome="detail_not_confirmed_retry",
                        screenshot=_evidence_screenshot(
                            actions, deadline=deadline, operation_id=operation_id, page=state,
                        ),
                    )
                break
            time.sleep(min(0.2, navigation._remaining_timeout(actions, deadline, operation_id, state)))
        if detail_state is not None and detail_root is not None:
            break

    if detail_state is None or detail_root is None:
        raise _error(actions, "detail_not_confirmed", operation_id, None,
                     effect_may_have_occurred=True)
    after_screenshot = (
        _evidence_screenshot(
            actions, deadline=deadline, operation_id=operation_id, page=detail_state,
        )
        if evidence is not None else None
    )
    outcome = "failed"
    try:
        detail = _read_detail(
            actions, deadline=deadline, operation_id=operation_id,
            expected_ref=ref, initial_state=detail_state, initial_root=detail_root,
            earlier_effect=True,
        )
        # 详情滚动前后同一字段读到不同值（如公司简称与全称）不作为冲突；
        # 标题或招聘者等字段在两视口间明确冲突仍会阻断保存。
        if detail.field_conflicts:
            outcome = "identity_conflict"
            raise _error(actions, "identity_conflict", operation_id, state,
                         effect_may_have_occurred=True)
        outcome = "opened"
        return detail
    except BossActionError as error:
        outcome = error.reason
        raise
    finally:
        if evidence is not None and evidence_prefix is not None:
            evidence.after(
                prefix=evidence_prefix, page=detail_state, root=detail_root,
                outcome=outcome, screenshot=after_screenshot,
            )
