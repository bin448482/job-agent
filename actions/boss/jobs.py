"""读取 BOSS 当前可见职位卡片与详情，并保留采集范围证据。"""

from __future__ import annotations

import hashlib
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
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
        company = _field(row, "tv_company_name")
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
    return _ListSnapshot(page, state, container, tuple(cards))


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
               "顾问", "负责人", "创始人", "CEO", "CTO")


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


def _detail_values(root: ET.Element) -> dict[str, str | None]:
    """按详情中实测过的资源 ID 读取职位字段及采集范围文本。"""

    values = {
        field: _field(root, resource_id)
        for resource_id, field in _DETAIL_IDS.items()
    }
    values["title"] = _normalize_title(values.get("title"))
    values["recruiter"] = _normalize_recruiter(values.get("recruiter"))
    if not values.get("company"):
        # 真机详情页没有 tv_com_name，公司名位于 tv_boss_title 的“公司 • 角色”前段。
        header = _field(root, "tv_boss_title") or ""
        for separator in ("•", "·"):
            if separator in header:
                header = header.split(separator, 1)[0]
                break
        company = header.strip()
        if company and "猎头" not in header:
            values["company"] = company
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


def _restore_detail_identity(
    actions: BossActions, state: PageState, root: ET.Element, expected: JobRef,
    *, deadline: float, operation_id: str,
) -> tuple[PageState, ET.Element, dict[str, str | None]]:
    """必要时在详情容器内向顶部滚动，完整复核原职位身份后才交还沟通入口。"""

    match = None
    for attempt in range(6):
        if state.package != actions.boss_package or state.kind != PageKind.JOB_DETAIL:
            raise _error(actions, "detail_not_confirmed", operation_id, state)
        fields = _detail_values(root)
        observed = JobRef(
            title=fields.get("title"), company=fields.get("company"),
            recruiter=fields.get("recruiter"), source=expected.source,
        )
        if (expected.company and observed.company
                and _company_compatible(expected.company, observed.company)):
            observed = replace(observed, company=expected.company)
        match = _identity_match(expected, observed)
        if match is True:
            return state, root, fields
        scroll_node = next((node for node in root.iter()
                            if _resource(node) == "rv_list"
                            and node.get("scrollable", "").casefold() == "true"), None)
        bounds = _bounds(scroll_node) if scroll_node is not None else None
        if attempt == 5 or bounds is None:
            break
        previous = ET.tostring(root)
        _gesture(actions, bounds, "up", deadline=deadline, operation_id=operation_id, page=state)
        state, root = _read_view(actions, deadline=deadline, operation_id=operation_id)
        if ET.tostring(root) == previous:
            break
    raise _error(actions, "identity_mismatch" if match is False else "identity_unavailable",
                 operation_id, state)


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
    if expected_ref is not None:
        observed_ref = JobRef(
            title=before.get("title"), company=before.get("company"),
            recruiter=before.get("recruiter"), source=expected_ref.source,
        )
        if (expected_ref.company and observed_ref.company
                and _company_compatible(expected_ref.company, observed_ref.company)):
            observed_ref = replace(observed_ref, company=expected_ref.company)
        match = _identity_match(expected_ref, observed_ref)
        if match is not True:
            reason = "identity_mismatch" if match is False else "identity_unavailable"
            raise _error(actions, reason, operation_id, state,
                         effect_may_have_occurred=earlier_effect)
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
    # 仅在同一详情滚动前后具有完全相同的非空JD锚点时保留已核验品牌；不推导品牌/法人别名。
    if (not _field(root, "tv_com_name") and _field(root, "tv_boss_title")
            and _field(next_root, "tv_com_name") and before.get("description")
            and before["description"] == after.get("description")):
        after["company"] = before.get("company")
    after_detail = _make_detail(before, after, expected_ref,
                                scroll_attempted=True, scroll_changed=True)
    changed = ET.tostring(root) != ET.tostring(next_root)
    return replace(after_detail, scroll_changed=changed)


def read_job_detail(actions: BossActions, *, deadline: float, operation_id: str) -> JobDetail:
    """读取当前职位详情并保留可见范围；无法证明全文时始终标为 partial。"""

    return _read_detail(actions, deadline=deadline, operation_id=operation_id)


def _fully_visible_card(
    actions: BossActions, ref: JobRef, *, deadline: float, operation_id: str,
) -> tuple[_ListSnapshot, _Card]:
    """按身份重定位卡片；触及视口上下边缘时最多滚动三次再确认。"""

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
        # 有明确公司控件时，只需该点击区域完整位于卡片与视口内。
        left, top, right, bottom = card.target_bounds or card.bounds
        if box_left <= left and right <= box_right and box_top + 4 < top and bottom < box_bottom - 4:
            return before, card
        if attempt == 3 or left < box_left or right > box_right:
            raise _error(actions, "target_not_fully_visible", operation_id, before.state)
        _gesture(actions, before.container, "down" if bottom >= box_bottom - 4 else "up",
                 deadline=deadline, operation_id=operation_id, page=before.state)
        time.sleep(min(0.3, navigation._remaining_timeout(actions, deadline, operation_id, before.state)))
    raise AssertionError("unreachable")


def open_job(
    actions: BossActions,
    ref: JobRef,
    *,
    deadline: float,
    operation_id: str,
) -> JobDetail:
    """从最新列表按身份重定位职位，点击后核对详情身份并读取有限视口。"""

    if not isinstance(ref, JobRef):
        raise ValueError("ref must be a JobRef")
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
        if not (0 <= left < right <= size.width and 0 <= top < bottom <= size.height):
            raise _error(actions, "target_out_of_bounds", operation_id, before.state)
        if card.target_bounds is not None:
            target_left, target_top, target_right, target_bottom = card.target_bounds
            if not (left <= target_left < target_right <= right and top <= target_top < target_bottom <= bottom):
                raise _error(actions, "invalid_bounds", operation_id, before.state)
            left, top, right, bottom = card.target_bounds
        remaining = navigation._remaining_timeout(actions, deadline, operation_id, before.state)
        try:
            actions.device.tap(
                (left + right) // 2, (top + bottom) // 2,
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
                break
            if state.package != actions.boss_package or state.kind != PageKind.JOBS:
                raise _error(actions, "detail_not_confirmed", operation_id, state,
                             effect_may_have_occurred=True)
            if time.monotonic() >= landing_deadline:
                if click_attempt == 1:
                    raise _error(actions, "detail_not_confirmed", operation_id, state,
                                 effect_may_have_occurred=True)
                break
            time.sleep(min(0.2, navigation._remaining_timeout(actions, deadline, operation_id, state)))
        if _detail_page(state, root, boss_package=actions.boss_package):
            break

    detail = _read_detail(
        actions, deadline=deadline, operation_id=operation_id,
        expected_ref=ref, initial_state=state, initial_root=root,
        earlier_effect=True,
    )
    # 列表用公司简称、详情用全称会导致 company 在滚动前后“变化”，不作为身份冲突；
    # 标题或招聘者冲突仍会阻断。
    identity_conflicts = detail.field_conflicts
    if identity_conflicts:
        raise _error(actions, "identity_conflict", operation_id, state,
                     effect_may_have_occurred=True)
    return detail
