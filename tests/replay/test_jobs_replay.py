"""对职位列表与非滚动详情 XML 执行脱敏的静态回放断言。"""

from __future__ import annotations

import unittest
import xml.etree.ElementTree as ET
from collections import Counter
from time import monotonic

from actions.boss.jobs import (
    JobRef,
    _detail_values,
    _identity_fields,
    _identity_match,
    _list_snapshot,
    _make_detail,
)
from actions.boss.navigation import _classify_ui
from actions.boss.types import PageKind
from actions.boss.types import BossActionError
from tests.replay.jobs_fixtures import (
    CATALOG_PATH,
    CORPUS_ROOT,
    load_frames,
    memory_actions,
    xml_for,
)


HAS_CATALOG = CATALOG_PATH.is_file() and CORPUS_ROOT.is_dir()


@unittest.skipUnless(HAS_CATALOG, "local replay catalog unavailable")
class JobsReplayTests(unittest.TestCase):
    """覆盖职位列表结构、身份三态与非滚动详情字段解析。"""

    @classmethod
    def setUpClass(cls) -> None:
        """加载一次通过 catalog loader 校验的本机帧。"""
        cls.frames = load_frames()

    def test_job_list_frames_parse_cards_and_identity_states(self) -> None:
        """从职位列表帧解析可见卡片，并只断言匿名结构和身份状态。"""
        totals = Counter()
        for _, frame in self.frames:
            if frame["pair_status"] == "parse_failed":
                continue
            foreground = frame["foreground"] or {
                "package": "com.hpbr.bosszhipin", "activity": None,
            }
            ui_xml = xml_for(frame)
            page = _classify_ui(foreground["package"], foreground["activity"], ui_xml)
            if page.kind is not PageKind.JOBS:
                continue
            actions = memory_actions(ui_xml, foreground["package"], foreground["activity"])
            try:
                result = _list_snapshot(actions, deadline=monotonic() + 2, operation_id="replay").page
            except BossActionError as error:
                self.assertEqual(error.reason, "unsupported_page",
                                 f"{frame['frame_id']} category=jobs reason=unexpected_parse_error")
                totals["non_list_jobs_candidates"] += 1
                continue
            self.assertIn(result.status, {"ready", "unclassified", "loading", "empty"},
                          f"{frame['frame_id']} category=jobs reason=list_status")
            totals["list_frames"] += 1
            totals["cards"] += len(result.items)
            for card in result.items:
                ref = card.ref
                fields = _identity_fields(ref)
                self.assertTrue(fields or card.missing_fields,
                                f"{frame['frame_id']} category=jobs reason=identity_structure")
                if len(fields) == 3:
                    totals["identity_same"] += _identity_match(ref, ref) is True
                else:
                    totals["identity_unavailable"] += _identity_match(ref, JobRef()) is None
            identity_keys = [_identity_fields(card.ref) for card in result.items]
            totals["identity_ambiguous"] += sum(
                1 for key in identity_keys if key and identity_keys.count(key) > 1
            )
        self.assertGreater(totals["list_frames"], 0, "category=jobs reason=no_list_frames")
        self.assertGreater(totals["cards"], 0, "category=jobs reason=no_cards")
        self.assertGreater(totals["identity_same"] + totals["identity_ambiguous"] +
                           totals["identity_unavailable"], 0,
                           "category=identity reason=no_tri_state_observation")

    def test_detail_frames_use_non_scrolling_field_path(self) -> None:
        """详情帧直接走纯字段与组装函数，显式保持非滚动观察状态。"""
        count = 0
        for _, frame in self.frames:
            if frame["pair_status"] == "parse_failed":
                continue
            foreground = frame["foreground"] or {
                "package": "com.hpbr.bosszhipin", "activity": None,
            }
            ui_xml = xml_for(frame)
            page = _classify_ui(foreground["package"], foreground["activity"], ui_xml)
            if page.kind is not PageKind.JOB_DETAIL:
                continue
            root = ET.fromstring(ui_xml)
            values = _detail_values(root)
            detail = _make_detail(values, {}, None, scroll_attempted=False, scroll_changed=None)
            self.assertEqual(detail.completeness, "partial",
                             f"{frame['frame_id']} category=detail reason=completeness_contract")
            self.assertFalse(detail.scroll_attempted,
                             f"{frame['frame_id']} category=detail reason=unexpected_scroll")
            self.assertIsNone(detail.scroll_changed,
                              f"{frame['frame_id']} category=detail reason=unexpected_scroll_result")
            count += 1
        self.assertGreater(count, 0, "category=detail reason=no_detail_frames")


if __name__ == "__main__":
    unittest.main()
