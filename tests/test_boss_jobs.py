"""验证 B1 职位列表和详情读取的视口、身份及完整度合同。"""

from __future__ import annotations

import json
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from actions.boss import BossActions, JobsSource
from actions.boss.jobs import JobRef, open_job, read_job_detail, read_job_list, scroll_jobs
from actions.boss.types import BossActionError
from actions.device.trace import TraceContext
from tests.support.clock import ClockTestCase
from tests.support.fakes import SnapshotDevice
from tests.support.factories import snapshot
from tests.support.xml import detail_page, list_page, node
from tests.replay.conversation_fixtures import catalog_frames, frame_xml


_PACKAGE = "com.hpbr.bosszhipin"
_RID = f"{_PACKAGE}:id/"


def _replay_xml(test_case: unittest.TestCase, *frames: tuple[str, str]) -> list[str]:
    """按 B1 producer/阶段读取本机 XML；缺前台由原 fake 提供，不冒充严格回放。"""

    indexed = {
        frame["frame_id"]: (run, frame) for run, frame in catalog_frames(test_case)
    }
    result = []
    for frame_id, phase in frames:
        test_case.assertIn(frame_id, indexed, f"fixture={frame_id} reason=fixture_missing")
        run, frame = indexed[frame_id]
        test_case.assertEqual(run["producer"], "b1_open")
        test_case.assertEqual(frame["boundary"]["phase"], phase)
        test_case.assertEqual(run["device_profile"], {"width": 1080, "height": 2400})
        xml = frame_xml(frame)
        ET.fromstring(xml)
        result.append(xml)
    return result


def _text_node(resource_id: str, text: str, *, bounds: str | None = None) -> str:
    """创建带合成显示值的 UI 节点，不使用真实职位资料。"""
    return node(class_="android.widget.TextView", resource_id=_RID + resource_id,
                text=text, bounds=bounds)


def _card(
    title: str,
    company: str = "合成公司",
    recruiter: str = "合成招聘者",
    *,
    bounds: str = "[0,200][1080,600]",
    salary: str = "20-30K",
) -> str:
    """构造具有可见身份字段和当前视口矩形的合成卡片。"""

    return (
        f'<node class="android.widget.LinearLayout" clickable="true" bounds="{bounds}">'
        f'<node resource-id="{_RID}view_job_card"/>'
        f'{_text_node("tv_position_name", title)}'
        f'{_text_node("tv_salary_statue", salary)}'
        f'{_text_node("tv_company_name", company)}'
        f'{_text_node("tv_employer", recruiter)}'
        f'<node resource-id="{_RID}fl_require_info">'
        '<node class="android.widget.TextView" text="合成经验"/>'
        '<node class="android.widget.TextView" text="合成学历"/>'
        '</node></node>'
    )


def _interact_card(
    title: str,
    company: str = "合成公司",
    recruiter: str = "合成招聘者",
    *,
    row_bounds: str = "[0,200][1080,700]",
    company_bounds: str = "[40,260][500,320]",
    salary: str = "20-30K",
) -> str:
    """构造真机新职位页的 clickable 外层行、公司点击区域与职位身份。"""

    return (
        f'<node class="android.widget.LinearLayout" clickable="true" bounds="{row_bounds}">'
        f'<node resource-id="{_RID}cl_card_container"/>'
        f'<node resource-id="{_RID}boss_job_card_view"/>'
        f'{_text_node("tv_position_name", title)}'
        f'{_text_node("tv_salary_statue", salary)}'
        f'{_text_node("tv_company_name", company, bounds=company_bounds)}'
        f'{_text_node("tv_employer", recruiter)}'
        '</node>'
    )


def _list_xml(cards: tuple[str, ...], extra: str = "", selected: str = "推荐") -> str:
    """构造明确显示推荐 Tab 和 RecyclerView 的合成职位列表。"""
    tabs = "".join(
        node(resource_id=_RID + "tv_tab_label", selected=str(selected == label).lower(), text=label)
        for label in ("推荐", "附近")
    )
    return list_page("".join(cards) + extra, header=tabs, resource_id=_RID + "rv_list",
                     bounds="[0,100][1080,2218]", screen_bounds=None)


def _detail_xml(
    *,
    title: str = "合成职位",
    company: str = "合成公司",
    recruiter: str = "合成招聘者",
    description: str = "合成描述甲乙丙",
    leading_descriptions: tuple[str, ...] = (),
    include_title: bool = True,
    location: str = "合成地点",
    company_from_header: bool = False,
    boss_title: str | None = None,
    include_company: bool = True,
) -> str:
    """构造合成详情页；详情文本不代表真实 JD 或全文完整。"""

    title_node = _text_node("tv_job_name", title) if include_title else ""
    if company_from_header:
        company_node = _text_node("tv_boss_title", f"{company} • {recruiter}")
    else:
        company_node = _text_node("tv_com_name", company) if include_company else ""
        if boss_title is not None:
            company_node += _text_node("tv_boss_title", boss_title)
    description_nodes = "".join(
        _text_node("tv_description", text)
        for text in (*leading_descriptions, description)
    )
    return detail_page(
        title_node
        + _text_node("tv_job_salary", "20-30K")
        + company_node
        + _text_node("tv_required_location", location)
        + _text_node("tv_required_work_exp", "合成经验")
        + _text_node("tv_required_degree", "合成学历")
        + _text_node("tv_boss_name", recruiter)
        + description_nodes,
        viewport_attributes=dict(class_="androidx.recyclerview.widget.RecyclerView",
                                 resource_id=_RID + "rv_list", scrollable="true",
                                 bounds="[0,0][1080,2165]"),
        after=node(resource_id=_RID + "btn_chat", text="立即沟通") + node(text="职位描述"),
    )


class _FakeDevice(SnapshotDevice):
    """B1 替身保留嵌套参数记录及点击、滚动后的快照推进。"""

    def __init__(self, log_dir: str, pages: list[str], activities: list[str] | None = None):
        """将职位 XML 和 Activity 配成共享设备快照，不连接设备。"""
        trace = TraceContext.create("boss_jobs_test", log_dir=log_dir)
        snapshots = [snapshot(xml, activity) for xml, activity in zip(
            pages, activities or [".MainActivity"] * len(pages),
        )]
        super().__init__(trace, snapshots, device_alias="synthetic-device",
                         screenshot=b"\x89PNG\r\n\x1a\nsynthetic")
        self.advance_on_swipe = True

    def _record(self, name, *args, timeout_s, parent_operation_id):
        """使用 B1 断言依赖的 (动作, 参数元组) 格式。"""
        self.calls.append((name, (*args, timeout_s)))
        self.parents.append(parent_operation_id)


class BossJobsTests(ClockTestCase):
    """验证 B1 的公开动作仅报告可见事实和已观察的副作用。"""

    def _actions(self, log_dir: str, pages: list[str], activities: list[str] | None = None) -> tuple[BossActions, _FakeDevice]:
        """创建使用纯内存 XML 的 BOSS facade。"""

        device = _FakeDevice(log_dir, pages, activities)
        return BossActions(device), device

    def test_read_job_list_returns_visible_fields_and_unknown_missing_values(self) -> None:
        """只返回视口卡片，保留未知来源字段而不把 bounds 当职位身份。"""

        (xml,) = _replay_xml(self, ("e435190da0614144", "before"))
        with tempfile.TemporaryDirectory() as log_dir:
            actions, replay_device = self._actions(log_dir, [xml])
            replay = read_job_list(actions, deadline=time.monotonic() + 3, operation_id="op-replay")
        self.assertEqual(replay.status, "ready")
        self.assertEqual(replay.scope, "current_viewport")
        self.assertEqual(replay.source, JobsSource.RECOMMENDED)
        self.assertEqual(len(replay.items), 4)
        # 第四张真实卡片只露出公司/职位，没有 recruiter；不推断隐藏字段或稳定 ID。
        clipped = replay.items[-1]
        self.assertIsNone(clipped.ref.recruiter)
        self.assertIn("recruiter", clipped.missing_fields)
        self.assertIsNone(clipped.ref.stable_id)
        self.assertFalse(hasattr(clipped.ref, "bounds"))
        self.assertEqual(clipped.unresolved_fields, ("location", "experience", "education"))
        self.assertEqual(set(replay_device.parents), {"op-replay"})

        # 语料的职位卡都有薪资，且只含推荐来源；缺薪资/附近来源仍用原合成形态。
        with tempfile.TemporaryDirectory() as log_dir:
            actions, device = self._actions(
                log_dir, [_list_xml((_card("合成工程师", salary=""),))]
            )
            page = read_job_list(actions, deadline=time.monotonic() + 3, operation_id="op-b1")

        self.assertEqual(page.status, "ready")
        self.assertEqual(page.scope, "current_viewport")
        self.assertEqual(page.source, JobsSource.RECOMMENDED)
        self.assertEqual(len(page.items), 1)
        summary = page.items[0]
        self.assertEqual(summary.ref.title, "合成工程师")
        self.assertEqual(summary.ref.stable_id, None)
        self.assertFalse(hasattr(summary.ref, "bounds"))
        self.assertIsNone(summary.salary)
        self.assertIn("salary", summary.missing_fields)
        self.assertEqual(summary.unresolved_fields, ("location", "experience", "education"))
        self.assertEqual(summary.visible_attributes, ("合成经验", "合成学历"))
        self.assertEqual(set(device.parents), {"op-b1"})

        with tempfile.TemporaryDirectory() as log_dir:
            actions, _ = self._actions(log_dir, [_list_xml((_card("附近职位"),), selected="附近")])
            nearby_page = read_job_list(
                actions, deadline=time.monotonic() + 3, operation_id="op-nearby"
            )
        self.assertIsNone(nearby_page.source)

    def test_read_job_list_normalizes_card_badge_recruiter_role_and_company_label(self) -> None:
        """列表徽标、招聘者角色与“客户公司：”标签不应造成身份与详情不一致。"""

        (xml,) = _replay_xml(self, ("e435190da0614144", "before"))
        raw_recruiter = next(
            node.get("text", "") for node in ET.fromstring(xml).iter()
            if node.get("resource-id", "").endswith("/tv_employer")
            and "人才经纪人" in node.get("text", "")
        )
        with tempfile.TemporaryDirectory() as log_dir:
            actions, _ = self._actions(log_dir, [xml])
            replay = read_job_list(actions, deadline=time.monotonic() + 3, operation_id="op-replay")
        expected_contact = raw_recruiter.split("·", 1)[0].strip()
        self.assertTrue(any(
            item.ref.recruiter == expected_contact for item in replay.items
        ), "fixture=e435190da0614144 reason=recruiter_role_not_normalized")

        # 语料无“客户公司：”前缀及 &@ 徽标组合，原合成输入继续验证这两项归一。
        with tempfile.TemporaryDirectory() as log_dir:
            actions, _ = self._actions(
                log_dir,
                [_list_xml((_card(
                    "合成职位 &@", company="客户公司：星海客户公司",
                    recruiter="合成招聘者 · 人才经纪人",
                ),))],
            )
            page = read_job_list(
                actions, deadline=time.monotonic() + 3, operation_id="op-b1"
            )

        self.assertEqual(page.items[0].ref.title, "合成职位")
        self.assertEqual(page.items[0].ref.recruiter, "合成招聘者")
        self.assertEqual(page.items[0].ref.company, "星海客户公司")

    def test_scroll_jobs_reports_overlap_and_content_direction(self) -> None:
        """按 down/up 内容方向计算手势，并只记录唯一身份重叠与视口变化。"""

        cards_a = (_card("甲职位"), _card("乙职位", bounds="[0,600][1080,1000]"))
        cards_b = (_card("乙职位"), _card("丙职位", bounds="[0,600][1080,1000]"))
        for direction, expected_sign in (("down", -1), ("up", 1)):
            with self.subTest(direction=direction), tempfile.TemporaryDirectory() as log_dir:
                actions, device = self._actions(
                    log_dir, [_list_xml(cards_a), _list_xml(cards_b)]
                )
                page = scroll_jobs(
                    actions, direction, deadline=time.monotonic() + 3,
                    operation_id="op-scroll",
                )
                gesture = next(args for name, args in device.calls if name == "swipe")

            self.assertEqual((gesture[3] - gesture[1]) * expected_sign > 0, True)
            self.assertTrue(page.changed)
            self.assertEqual(len(page.overlap_refs), 1)
            self.assertEqual(page.overlap_refs[0].title, "乙职位")
            self.assertTrue(page.overlap_complete)
            self.assertIsNone(page.bottom_reached)
            self.assertIsNone(page.top_reached)
            self.assertEqual(set(device.parents), {"op-scroll"})

    def test_empty_loading_and_unclassified_list_states_do_not_scroll(self) -> None:
        """显式结构支持时区分 empty/loading；无证据时保留 unclassified。"""

        cases = (
            ("unclassified", ""),
            ("loading", '<node class="android.widget.ProgressBar"/>'),
            ("empty", f'<node resource-id="{_RID}empty_view"/>'),
        )
        for expected, marker in cases:
            with self.subTest(status=expected), tempfile.TemporaryDirectory() as log_dir:
                actions, device = self._actions(log_dir, [_list_xml((), marker)])
                page = read_job_list(
                    actions, deadline=time.monotonic() + 3, operation_id="op-state"
                )
                returned = scroll_jobs(
                    actions, "down", deadline=time.monotonic() + 3,
                    operation_id="op-state-scroll",
                )
            self.assertEqual(page.status, expected)
            self.assertEqual(returned.status, expected)
            self.assertEqual(page.items, ())
            self.assertFalse(any(name == "swipe" for name, _ in device.calls))

    def test_open_job_relocates_by_identity_then_verifies_partial_detail(self) -> None:
        """真实 before/after 回放唯一重定位；同帧复读不宣称滚动进展或详情完整。"""

        before, after = _replay_xml(
            self, ("e435190da0614144", "before"), ("00753a73489757b6", "after"),
        )
        with tempfile.TemporaryDirectory() as log_dir:
            # b1_open 缺前台记录，沿用 fake 的 BOSS 前台；只迁移 XML，不补造实机元数据。
            actions, device = self._actions(log_dir, [before, after])
            reference = read_job_list(
                actions, deadline=time.monotonic() + 3, operation_id="op-read",
            ).items[0].ref
            detail = open_job(
                actions, reference, deadline=time.monotonic() + 3, operation_id="op-open",
            )

        taps = [args for name, args in device.calls if name == "tap"]
        self.assertEqual(len(taps), 1)
        # e435190da0614144 第一行公司控件 [55,544][413,596] 的中心；保留既有几何断言。
        self.assertEqual(taps[0][:2], (234, 570))
        self.assertTrue(detail.scroll_attempted)
        self.assertFalse(detail.scroll_changed)
        self.assertEqual(detail.completeness, "partial")
        self.assertIn("no_end_of_content_evidence", detail.completeness_evidence)
        self.assertIsNone(detail.expanded)
        self.assertTrue(detail.ref == reference, "fixture=00753a73489757b6 reason=detail_identity")
        description = next(
            node.get("text") for node in ET.fromstring(after).iter()
            if node.get("resource-id", "").endswith("/tv_description")
        )
        self.assertTrue(detail.description == description, "fixture=00753a73489757b6 reason=description")
        self.assertEqual(set(device.parents), {"op-read", "op-open"})

    def test_open_job_scrolls_clipped_bottom_card_into_view_before_tap(self) -> None:
        """底部被视口截断的卡片先滚动完整露出再点击，避免点到空白或半屏卡。"""

        with tempfile.TemporaryDirectory() as log_dir:
            actions, device = self._actions(
                log_dir,
                [
                    _list_xml((_card("底部职位", bounds="[0,2100][1080,2400]"),)),
                    _list_xml((_card("底部职位", bounds="[0,1700][1080,2100]"),)),
                    _detail_xml(title="底部职位", description="合成描述甲乙丙"),
                    _detail_xml(title="底部职位", description="丙丁戊", include_title=False),
                ],
                [".MainActivity", ".MainActivity", ".BossJobPagerActivity", ".BossJobPagerActivity"],
            )
            reference = read_job_list(
                actions, deadline=time.monotonic() + 3, operation_id="op-read"
            ).items[0].ref
            detail = open_job(
                actions, reference, deadline=time.monotonic() + 3, operation_id="op-open"
            )

        swipes = [args for name, args in device.calls if name == "swipe"]
        taps = [args for name, args in device.calls if name == "tap"]
        self.assertGreaterEqual(len(swipes), 1)
        self.assertEqual(len(taps), 1)
        self.assertEqual(taps[0][:2], (540, 1900))
        self.assertEqual(detail.ref.title, "底部职位")

    def test_read_job_detail_keeps_missing_fields_and_partial_scope(self) -> None:
        """详情滚动合并重复段，缺失字段保持 None，且不宣称 JD 完整。"""

        with tempfile.TemporaryDirectory() as log_dir:
            actions, _ = self._actions(
                log_dir,
                [
                    _detail_xml(description="合成描述甲乙丙", location=""),
                    _detail_xml(description="丙丁戊", include_title=False, location=""),
                ],
                [".BossJobPagerActivity", ".BossJobPagerActivity"],
            )
            detail = read_job_detail(
                actions, deadline=time.monotonic() + 3, operation_id="op-detail"
            )

        self.assertEqual(detail.description, "合成描述甲乙丙丁戊")
        self.assertIsNone(detail.location)
        self.assertIn("partial", detail.completeness)
        self.assertEqual(detail.missing_fields, ("location",))

    def test_read_job_detail_derives_company_from_header_when_missing(self) -> None:
        """真实详情缺少 tv_com_name 时，采用招聘者标题中公司段，保持 partial。"""

        (xml,) = _replay_xml(self, ("ea9c848de334684d", "after"))
        root = ET.fromstring(xml)
        self.assertFalse(any(
            node.get("resource-id", "").endswith("/tv_com_name") for node in root.iter()
        ))
        header = next(
            node.get("text", "") for node in root.iter()
            if node.get("resource-id", "").endswith("/tv_boss_title")
        )
        self.assertIn("•", header)
        expected_company = header.split("•", 1)[0].strip()
        self.assertTrue(expected_company)
        with tempfile.TemporaryDirectory() as log_dir:
            actions, _ = self._actions(log_dir, [xml], [".BossJobPagerActivity"])
            detail = read_job_detail(
                actions, deadline=time.monotonic() + 3, operation_id="op-detail",
            )

        self.assertTrue(detail.ref.company == expected_company, "fixture=ea9c848de334684d reason=header_company")
        self.assertEqual(detail.completeness, "partial")

    def test_open_job_rejects_duplicate_or_unavailable_identity_without_tapping(self) -> None:
        """重复身份及缺少身份线索均停止在列表，不用旧 bounds 或序号猜测。"""

        cases = (
            (
                _list_xml((_card("重复职位"), _card("重复职位", bounds="[0,600][1080,1000]"))),
                JobRef(title="重复职位", company="合成公司", recruiter="合成招聘者"),
                "target_ambiguous",
            ),
            (_list_xml((_card("职位"),)), JobRef(), "identity_unavailable"),
            (
                _list_xml((_card("其他职位", recruiter=""),)),
                JobRef(title="目标职位", company="合成公司", recruiter="合成招聘者"),
                "job_not_visible",
            ),
            (
                _list_xml((_card("半露职位", bounds="[0,2100][1080,2300]"),)),
                JobRef(title="半露职位", company="合成公司", recruiter="合成招聘者"),
                "target_not_fully_visible",
            ),
        )
        for xml, ref, reason in cases:
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as log_dir:
                actions, device = self._actions(log_dir, [xml])
                with self.assertRaises(BossActionError) as raised:
                    open_job(
                        actions, ref, deadline=time.monotonic() + 3, operation_id="op-fail"
                    )
            self.assertEqual(raised.exception.reason, reason)
            self.assertFalse(any(name == "tap" for name, _ in device.calls))

    def test_open_job_accepts_detail_display_and_reports_conflict(self) -> None:
        """详情展示字段与列表不同不再拦截打开；详情滚动前后冲突仍报告。"""

        with tempfile.TemporaryDirectory() as log_dir:
            actions, device = self._actions(
                log_dir,
                [
                    _list_xml((_card("职位甲", company="公司甲"),)),
                    _detail_xml(title="职位甲", company="公司乙"),
                    _detail_xml(title="职位甲", company="公司乙", include_title=False),
                ],
                [".MainActivity", ".BossJobPagerActivity", ".BossJobPagerActivity"],
            )
            ref = read_job_list(
                actions, deadline=time.monotonic() + 3, operation_id="op-ref"
            ).items[0].ref
            detail = open_job(actions, ref, deadline=time.monotonic() + 3, operation_id="op-open")

        self.assertEqual(detail.ref.title, "职位甲")
        self.assertEqual(detail.ref.company, "公司乙")
        self.assertEqual(sum(name == "tap" for name, _ in device.calls), 1)

        with tempfile.TemporaryDirectory() as log_dir:
            actions, device = self._actions(
                log_dir,
                [
                    _list_xml((_card("职位甲", company="公司甲"),)),
                    _detail_xml(title="职位甲", company="公司甲"),
                    _detail_xml(title="职位甲", company="公司乙", include_title=False),
                ],
                [".MainActivity", ".BossJobPagerActivity", ".BossJobPagerActivity"],
            )
            ref = read_job_list(
                actions, deadline=time.monotonic() + 3, operation_id="op-ref"
            ).items[0].ref
            with self.assertRaises(BossActionError) as raised:
                open_job(actions, ref, deadline=time.monotonic() + 3, operation_id="op-open")

        self.assertEqual(raised.exception.reason, "identity_conflict")
        self.assertTrue(raised.exception.effect_may_have_occurred)
        self.assertEqual(sum(name == "swipe" for name, _ in device.calls), 1)

    def test_open_job_clicks_visible_company_target_on_clipped_row_without_scroll(self) -> None:
        """卡片行被视口下缘截断但公司点击区域完整可见时直接点击，不额外滚动。"""

        with tempfile.TemporaryDirectory() as log_dir:
            actions, device = self._actions(
                log_dir,
                [
                    _list_xml((
                        _interact_card(
                            "贴边职位",
                            row_bounds="[0,2000][1080,2350]",
                            company_bounds="[40,2050][500,2110]",
                        ),
                    )),
                    _detail_xml(title="贴边职位", description="合成描述甲乙丙"),
                    _detail_xml(title="贴边职位", description="丙丁戊", include_title=False),
                ],
                [".MainActivity", ".BossJobPagerActivity", ".BossJobPagerActivity"],
            )
            ref = read_job_list(
                actions, deadline=time.monotonic() + 3, operation_id="op-ref"
            ).items[0].ref
            detail = open_job(
                actions, ref, deadline=time.monotonic() + 3, operation_id="op-open"
            )

        first_tap = next(index for index, (name, _) in enumerate(device.calls) if name == "tap")
        taps = [args for name, args in device.calls if name == "tap"]
        self.assertFalse(any(name == "swipe" for name, _ in device.calls[:first_tap]))
        self.assertEqual(len(taps), 1)
        self.assertEqual(taps[0][:2], (270, 2080))
        self.assertEqual(detail.ref.title, "贴边职位")

    def test_open_job_relocates_refreshed_candidate_to_current_bounds(self) -> None:
        """候选来自旧视口；刷新插入新卡后仍按最新 XML 身份重新定位并点击新坐标。"""

        reference = JobRef(
            title="刷新职位", company="合成公司", recruiter="合成招聘者",
            source=JobsSource.RECOMMENDED,
        )
        with tempfile.TemporaryDirectory() as log_dir:
            actions, device = self._actions(
                log_dir,
                [
                    _list_xml((
                        _interact_card(
                            "新插入职位", company="新公司", recruiter="新招聘者",
                            row_bounds="[0,200][1080,700]",
                            company_bounds="[40,260][500,320]",
                        ),
                        _interact_card(
                            "刷新职位",
                            row_bounds="[0,800][1080,1300]",
                            company_bounds="[40,860][500,920]",
                        ),
                    )),
                    _detail_xml(title="刷新职位", description="合成描述甲乙丙"),
                    _detail_xml(title="刷新职位", description="丙丁戊", include_title=False),
                ],
                [".MainActivity", ".BossJobPagerActivity", ".BossJobPagerActivity"],
            )
            detail = open_job(
                actions, reference, deadline=time.monotonic() + 3, operation_id="op-open"
            )

        taps = [args for name, args in device.calls if name == "tap"]
        self.assertEqual(len(taps), 1)
        self.assertEqual(taps[0][:2], (270, 890))
        self.assertEqual(detail.ref.title, "刷新职位")

    def test_open_job_reports_vanished_candidate_without_tapping(self) -> None:
        """刷新后候选不在当前视口时明确报告 job_not_visible，不猜测、不点击。"""

        reference = JobRef(
            title="已消失职位", company="合成公司", recruiter="合成招聘者",
            source=JobsSource.RECOMMENDED,
        )
        with tempfile.TemporaryDirectory() as log_dir:
            actions, device = self._actions(
                log_dir,
                [_list_xml((_interact_card(
                    "其他职位", company="其他公司", recruiter="其他招聘者",
                ),))],
            )
            with self.assertRaises(BossActionError) as raised:
                open_job(
                    actions, reference, deadline=time.monotonic() + 3,
                    operation_id="op-open",
                )

        self.assertEqual(raised.exception.reason, "job_not_visible")
        self.assertFalse(raised.exception.effect_may_have_occurred)
        self.assertFalse(any(name == "tap" for name, _ in device.calls))

    def test_open_job_accepts_different_list_and_detail_display_fields(self) -> None:
        """详情字段以实读为准；普通和客户公司标签的不同展示都不拦截打开。"""
        cases = (
            ("title", "其他职位", {}, dict(title="其他职位")),
            ("company", "另一公司", {}, dict(company="另一公司")),
            ("recruiter", "其他招聘者", {}, dict(recruiter="其他招聘者")),
            ("company", "另一家客户公司",
             dict(title="合成职位甲", company="星海客户公司", recruiter="林青 · 人才经纪人"),
             dict(title="合成职位甲", company="客户公司：另一家客户公司",
                  recruiter="林青", boss_title="代理机构 • 人才经纪人")),
            ("recruiter", "周岚",
             dict(title="合成职位甲", company="星海客户公司", recruiter="林青 · 人才经纪人"),
             dict(title="合成职位甲", company="客户公司：星海客户公司",
                  recruiter="周岚", boss_title="代理机构 • 人才经纪人")),
        )
        for field, expected, list_kwargs, detail_kwargs in cases:
            with self.subTest(field=field, expected=expected), tempfile.TemporaryDirectory() as log_dir:
                list_fields = dict(title="目标职位") | list_kwargs
                detail_fields = dict(title="目标职位", company="合成公司",
                                     recruiter="合成招聘者", description="合成描述甲乙丙") | detail_kwargs
                actions, device = self._actions(
                    log_dir, [_list_xml((_interact_card(**list_fields),)), _detail_xml(**detail_fields)],
                    [".MainActivity", ".BossJobPagerActivity"],
                )
                ref = read_job_list(actions, deadline=time.monotonic() + 3, operation_id="op-ref").items[0].ref
                detail = open_job(actions, ref, deadline=time.monotonic() + 3, operation_id="op-open")
                self.assertEqual(getattr(detail.ref, field), expected)
                self.assertEqual(sum(name == "tap" for name, _ in device.calls), 1)

    def test_open_job_accepts_full_company_name_and_agency_display(self) -> None:
        """公司简称/全称与客户公司标签均正常打开，人才经纪人角色不混入联系人。"""
        cases = (
            ("full_name", dict(title="目标职位", company="合成公司"),
             dict(title="目标职位", company="合成公司科技有限公司"), None),
            ("agency", dict(title="合成职位甲", company="星海客户公司", recruiter="林青 · 人才经纪人"),
             dict(title="合成职位甲", company="客户公司：星海客户公司",
                  recruiter="林青", boss_title="代理机构 • 人才经纪人"), "林青"),
        )
        for case, list_fields, detail_fields, expected_recruiter in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as log_dir:
                actions, device = self._actions(
                    log_dir, [
                        _list_xml((_interact_card(**list_fields),)),
                        _detail_xml(**detail_fields, description="合成描述甲乙丙"),
                        _detail_xml(**detail_fields, description="丙丁戊", include_title=False),
                    ], [".MainActivity", ".BossJobPagerActivity", ".BossJobPagerActivity"],
                )
                ref = read_job_list(actions, deadline=time.monotonic() + 3, operation_id="op-ref").items[0].ref
                detail = open_job(actions, ref, deadline=time.monotonic() + 3, operation_id="op-open")
                self.assertEqual(detail.ref.title, list_fields["title"])
                self.assertEqual(sum(name == "tap" for name, _ in device.calls), 1)
                if case == "full_name":
                    self.assertIn("合成公司", detail.ref.company or "")
                else:
                    self.assertEqual(detail.ref.company, "星海客户公司")
                    self.assertEqual(detail.ref.recruiter, expected_recruiter)

    def test_open_job_keeps_header_brand_when_detail_description_viewport_changes(self) -> None:
        """滚动后工商公司名与标题品牌不互含时，仅共享非空 JD 文本锚点才保留品牌。"""

        before_detail = _detail_xml(
            title="合成职位", company="合成品牌", recruiter="合成招聘者",
            company_from_header=True, description="合成职位详情甲乙丙",
            leading_descriptions=("合成薪资详情",),
        )
        after_detail = _detail_xml(
            title="合成职位", company="另一家科技有限公司", recruiter="合成招聘者",
            include_title=False, description="合成职位详情甲乙丙",
        )
        with tempfile.TemporaryDirectory() as log_dir:
            actions, device = self._actions(
                log_dir,
                [
                    _list_xml((_card("合成职位", company="合成品牌"),)),
                    before_detail,
                    after_detail,
                ],
                [".MainActivity", ".BossJobPagerActivity", ".BossJobPagerActivity"],
            )
            ref = read_job_list(
                actions, deadline=time.monotonic() + 3, operation_id="op-ref"
            ).items[0].ref
            detail = open_job(
                actions, ref, deadline=time.monotonic() + 3, operation_id="op-open"
            )

        self.assertEqual(detail.ref.company, "合成品牌")
        self.assertEqual(detail.field_conflicts, ())
        self.assertEqual(sum(name == "tap" for name, _ in device.calls), 1)

        with tempfile.TemporaryDirectory() as log_dir:
            actions, device = self._actions(
                log_dir,
                [
                    _list_xml((_card("合成职位", company="合成品牌"),)),
                    before_detail,
                    _detail_xml(
                        title="合成职位", company="另一家科技有限公司",
                        recruiter="合成招聘者", include_title=False,
                        description="另一份职位详情丁戊己",
                    ),
                ],
                [".MainActivity", ".BossJobPagerActivity", ".BossJobPagerActivity"],
            )
            ref = read_job_list(
                actions, deadline=time.monotonic() + 3, operation_id="op-ref"
            ).items[0].ref
            with self.assertRaises(BossActionError) as raised:
                open_job(
                    actions, ref, deadline=time.monotonic() + 3, operation_id="op-open"
                )

        self.assertEqual(raised.exception.reason, "identity_conflict")
        self.assertEqual(sum(name == "swipe" for name, _ in device.calls), 1)

    def test_open_job_writes_paired_click_evidence_when_requested(self) -> None:
        """真实点击前后层级写入同次取证；矩形对应被点击职位与公司区域。"""

        before, after = _replay_xml(
            self, ("e435190da0614144", "before"), ("00753a73489757b6", "after"),
        )
        with tempfile.TemporaryDirectory() as log_dir:
            actions, device = self._actions(log_dir, [before, after])
            ref = read_job_list(
                actions, deadline=time.monotonic() + 3, operation_id="op-ref",
            ).items[0].ref
            open_job(
                actions, ref, deadline=time.monotonic() + 3,
                operation_id="op-open", evidence_dir=log_dir,
            )
            evidence_dir = Path(log_dir)
            payload = json.loads(
                (evidence_dir / "op-open-attempt1.json").read_text(encoding="utf-8")
            )
            annotation = (evidence_dir / "op-open-attempt1-before.html").read_text(encoding="utf-8")
            saved_before = (evidence_dir / "op-open-attempt1-before.xml").read_text(encoding="utf-8")
            saved_after = (evidence_dir / "op-open-attempt1-after.xml").read_text(encoding="utf-8")
            self.assertTrue((evidence_dir / "op-open-attempt1-before.png").is_file())
            self.assertTrue((evidence_dir / "op-open-attempt1-after.png").is_file())

        self.assertEqual(payload["operation_id"], "op-open")
        self.assertEqual(payload["attempt"], 1)
        self.assertEqual(payload["outcome"], "opened")
        # 几何来自 e435190da0614144：第一行、其公司控件、职位列表容器与公司中心。
        self.assertEqual(payload["card_bounds"], [0, 388, 1080, 896])
        self.assertEqual(payload["target_bounds"], [55, 544, 413, 596])
        self.assertEqual(payload["container_bounds"], [0, 388, 1080, 2356])
        self.assertEqual(payload["tap"], [234, 570])
        self.assertIn("left:234px", annotation)
        self.assertTrue(saved_before == before, "fixture=e435190da0614144 reason=before_evidence")
        self.assertTrue(saved_after == after, "fixture=00753a73489757b6 reason=after_evidence")
        self.assertEqual(sum(name == "tap" for name, _ in device.calls), 1)


    def test_read_job_detail_does_not_use_agency_header_as_company(self) -> None:
        """缺少 tv_com_name 时代理机构标题不得冒充客户公司，滚动后再读取客户公司。"""

        with tempfile.TemporaryDirectory() as log_dir:
            actions, _ = self._actions(
                log_dir,
                [
                    _detail_xml(
                        title="合成职位甲", recruiter="林青",
                        boss_title="代理机构 • 人才经纪人", include_company=False,
                        description="合成描述甲乙丙",
                    ),
                    _detail_xml(
                        title="合成职位甲", company="客户公司：星海客户公司",
                        recruiter="林青", boss_title="代理机构 • 人才经纪人",
                        description="合成描述甲乙丙", include_title=False,
                    ),
                ],
                [".BossJobPagerActivity", ".BossJobPagerActivity"],
            )
            detail = read_job_detail(
                actions, deadline=time.monotonic() + 3, operation_id="op-detail"
            )

        self.assertEqual(detail.ref.company, "星海客户公司")
        self.assertNotIn("代理机构", detail.ref.company or "")


    def test_expired_deadline_stops_before_device_read(self) -> None:
        """共享截止时间已过时不派发任何 D1/D2 设备操作。"""

        with tempfile.TemporaryDirectory() as log_dir:
            actions, device = self._actions(log_dir, [_list_xml((_card("职位"),))])
            with self.assertRaises(BossActionError) as raised:
                read_job_list(actions, deadline=time.monotonic() - 1, operation_id="op-expired")

        self.assertEqual(raised.exception.reason, "timeout")
        self.assertEqual(device.calls, [])


if __name__ == "__main__":
    unittest.main()
