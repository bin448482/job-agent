"""Replay catalogued filter, dialog, and cleanup candidate evidence without actions."""

from __future__ import annotations

import xml.etree.ElementTree as ET
import unittest
from datetime import datetime, timezone

from actions.boss import recovery
from actions.boss import cleanup as boss_cleanup
from actions.boss.messages import _is_selected, _option_node, parse_conversation_list
from actions.boss.types import PageKind, PageState
from tests.replay.conversation_fixtures import catalog_frames, frame_xml
from tests.replay.labels import strict_label
from workflows.boss.message_cleanup import classify_cleanup_candidate, cleanup_cutoff


class CandidateReplayTests(unittest.TestCase):
    """Check pure candidate parsers on only the frame domains named by the catalog."""

    def setUp(self) -> None:
        """Load validated catalog frames and a fixed reference time for classification."""
        self.frames = catalog_frames(self)
        self.now = datetime(2026, 12, 11, tzinfo=timezone.utc)
        self.cutoff = cleanup_cutoff(self.now, 7)

    def _by_page(self, page_type: str) -> list[tuple[dict, dict]]:
        """Return catalogued frames with the requested page label."""
        return [(run, frame) for run, frame in self.frames if frame["page_type"] == page_type]

    def _strict_by_page(self, page_type: str) -> list[tuple[dict, dict]]:
        """Return only confirmed or screened frames eligible for strict expectations."""
        return [
            (run, frame) for run, frame in self._by_page(page_type)
            if strict_label(frame)
        ]

    def test_filter_panel_structure_when_reviewed_frames_exist(self) -> None:
        """Validate option containers and explicit selection state on reviewed panels."""
        frames = self._strict_by_page("filter")
        if not frames:
            self.skipTest("zero_strict_fixture")
        for _, frame in frames:
            root = ET.fromstring(frame_xml(frame))
            options = [_option_node(root, label) for label in ("全部", "未读", "已读")]
            self.assertTrue(any(option is not None for option in options),
                            f"fixture={frame['frame_id']} category=filter reason=options_missing")
            for option in options:
                if option is not None:
                    self.assertIsInstance(_is_selected(root, option[1]), bool,
                                          f"fixture={frame['frame_id']} category=filter reason=selection_invalid")

    def test_dialog_candidates_when_reviewed_frames_exist(self) -> None:
        """Check candidate structure without resolving labels to private identities."""
        frames = self._strict_by_page("dialog")
        if not frames:
            self.skipTest("zero_strict_fixture")
        for _, frame in frames:
            candidates = recovery.dialog_candidates(frame_xml(frame))
            for candidate in candidates:
                self.assertTrue(candidate.candidate_id,
                                f"fixture={frame['frame_id']} category=dialog reason=candidate_id_missing")
                self.assertEqual(len(candidate.bounds), 4,
                                 f"fixture={frame['frame_id']} category=dialog reason=bounds_invalid")
                self.assertIsInstance(candidate.ambiguous, bool,
                                      f"fixture={frame['frame_id']} category=dialog reason=ambiguity_invalid")

    def test_cleanup_candidates_from_inferred_message_list_frames(self) -> None:
        """Classify parsed rows without acting on or printing their identifying fields."""
        frames = [
            (run, frame) for run, frame in self._by_page("messages")
            if frame["label_confidence"] == "inferred"
        ]
        self.assertTrue(frames, "fixture=none category=cleanup reason=zero_fixture")
        allowed = {
            "unsupported_kind", "timestamp_unknown", "too_recent", "identity_ambiguous",
            "identity_incomplete", "unread_unknown", "pending_unread", "eligible",
        }
        used = 0
        for _, frame in frames:
            page = parse_conversation_list(PageState(PageKind.MESSAGES), frame_xml(frame))
            for item in page.items:
                status = classify_cleanup_candidate(item, now=self.now, cutoff=self.cutoff)
                self.assertIn(status, allowed,
                              f"fixture={frame['frame_id']} category=cleanup reason=status_invalid")
            used += 1
        self.assertEqual(used, len(frames), "category=cleanup reason=frame_count_mismatch")

    def test_cleanup_confirmation_structure_when_reviewed_frames_exist(self) -> None:
        """Run the pure confirmation verdict parser on reviewed dialog frames."""
        frames = [
            (run, frame) for run, frame in self._strict_by_page("dialog")
            if run["producer"] == "cleanup_delete"
        ]
        if not frames:
            self.skipTest("zero_strict_fixture")
        for _, frame in frames:
            root = ET.fromstring(frame_xml(frame))
            labels = "".join(
                node.attrib.get(field, "")
                for node in root.iter()
                for field in boss_cleanup._LABEL_FIELDS
            )
            match = boss_cleanup._BODY_RE.search(boss_cleanup._normalized(labels))
            expected_contact = match.group(1) if match is not None else ""
            verdict, bounds = boss_cleanup._dialog_verdict(root, expected_contact)
            self.assertIn(verdict, {
                "confirmation_unavailable", "confirmation_ambiguous", "title_missing",
                "body_missing", "contact_mismatch", "buttons_mismatch",
                "confirmation_identity_mismatch", "ok",
            }, f"fixture={frame['frame_id']} category=cleanup_dialog reason=verdict_invalid")
            self.assertTrue(bounds is None or len(bounds) == 4,
                            f"fixture={frame['frame_id']} category=cleanup_dialog reason=bounds_invalid")


if __name__ == "__main__":
    unittest.main()
