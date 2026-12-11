"""Replay catalogued filter, dialog, and cleanup candidate evidence without actions."""

from __future__ import annotations

import xml.etree.ElementTree as ET
import unittest
from collections import defaultdict
from datetime import datetime, timezone
from unittest.mock import patch

from actions.boss import recovery
from actions.boss import cleanup as boss_cleanup
from actions.boss.messages import _is_selected, _option_node, _resource_suffix, parse_conversation_list
from actions.boss.navigation import dialog_roots
from actions.boss.types import PageKind, PageState
from tests.replay.conversation_fixtures import catalog_frames, frame_xml
from tests.replay.labels import strict_label
from workflows.boss.message_cleanup import classify_cleanup_candidate, cleanup_cutoff


class CandidateReplayTests(unittest.TestCase):
    """Check pure candidate parsers using reviewed XML structure for overlays."""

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

    def _strict_xml(self) -> list[tuple[dict, dict, ET.Element]]:
        """Load reviewed XML independently of page labels that can hide overlays."""
        return [
            (run, frame, ET.fromstring(frame_xml(frame)))
            for run, frame in self.frames
            if strict_label(frame) and frame["pair_status"] != "parse_failed"
        ]

    def test_filter_panel_structure_when_reviewed_frames_exist(self) -> None:
        """Validate option containers and explicit selection state on reviewed panels."""
        frames = [
            (run, frame, root) for run, frame, root in self._strict_xml()
            if {"ll_filter_container", "btn_confirm"}.issubset(
                {_resource_suffix(node) for node in root.iter()}
            )
        ]
        print(f"replay_structure=filter_panel strict_frames={len(frames)}")
        if not frames:
            self.skipTest("zero_strict_fixture")
        states = defaultdict(set)
        for run, frame, root in frames:
            options = [_option_node(root, label) for label in ("全部", "未读", "已读")]
            unread = options[1]
            self.assertIsNotNone(unread,
                                 f"fixture={frame['frame_id']} category=filter reason=unread_missing")
            for option in options:
                if option is not None:
                    self.assertIsInstance(_is_selected(root, option[1]), bool,
                                          f"fixture={frame['frame_id']} category=filter reason=selection_invalid")
            states[run["run_id"]].add(_is_selected(root, unread[1]))
        self.assertIn({False, True}, states.values(),
                      "category=filter reason=selected_and_unselected_pair_missing")

    def test_cleanup_menu_structure_when_reviewed_frames_exist(self) -> None:
        """Resolve a unique clickable delete-menu candidate without clicking it."""
        frames = [
            (frame, root) for _, frame, root in self._strict_xml()
            if boss_cleanup._label_nodes(root, boss_cleanup.MENU_DELETE_LABEL)
        ]
        print(f"replay_structure=cleanup_menu strict_frames={len(frames)}")
        if not frames:
            self.skipTest("zero_strict_fixture")
        for frame, root in frames:
            targets = boss_cleanup._clickable_label_targets(root, boss_cleanup.MENU_DELETE_LABEL)
            self.assertEqual(len(targets), 1,
                             f"fixture={frame['frame_id']} category=cleanup_menu reason=delete_not_unique")
            target, bounds = targets[0]
            self.assertEqual(target.attrib.get("clickable"), "true")
            candidates = [candidate for candidate in recovery._candidates((root,))
                          if candidate.label == boss_cleanup.MENU_DELETE_LABEL]
            self.assertEqual(len(candidates), 1,
                             f"fixture={frame['frame_id']} category=cleanup_menu reason=candidate_not_unique")
            self.assertTrue(candidates[0].candidate_id)
            self.assertFalse(candidates[0].ambiguous)
            self.assertEqual(candidates[0].bounds, bounds)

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
        """Require the real cancel/delete pair and an accepted pure dialog verdict."""
        frames = [
            (run, frame, root) for run, frame, root in self._strict_xml()
            if {"cl_container", "ll_buttons"}.issubset(
                {_resource_suffix(node) for node in root.iter()}
            ) or (dialog_roots(root) and boss_cleanup._label_nodes(root, boss_cleanup.DIALOG_TITLE))
        ]
        print(f"replay_structure=cleanup_confirmation strict_frames={len(frames)}")
        if not frames:
            self.skipTest("zero_strict_fixture")
        with patch.object(boss_cleanup, "delete_conversation") as delete:
            for run, frame, root in frames:
                labels = "".join(
                    node.attrib.get(field, "")
                    for node in root.iter()
                    for field in boss_cleanup._LABEL_FIELDS
                )
                match = boss_cleanup._BODY_RE.search(boss_cleanup._normalized(labels))
                self.assertIsNotNone(match,
                                     f"fixture={frame['frame_id']} category=cleanup_dialog reason=body_missing")
                cancels = boss_cleanup._clickable_label_targets(root, boss_cleanup.DIALOG_CANCEL_LABEL)
                confirms = boss_cleanup._clickable_label_targets(root, boss_cleanup.DIALOG_CONFIRM_LABEL)
                self.assertEqual(len(cancels), 1)
                self.assertEqual(len(confirms), 1)
                self.assertNotEqual(cancels[0][1], confirms[0][1])
                size = run.get("device_profile") or frame.get("screen_size")
                verdict, bounds = boss_cleanup._dialog_verdict(
                    root, match.group(1),
                    screen_size=(size["width"], size["height"]) if size else None,
                )
                self.assertEqual(verdict, "ok",
                                 f"fixture={frame['frame_id']} category=cleanup_dialog reason=verdict_rejected")
                self.assertEqual(bounds, confirms[0][1])
                self.assertEqual(len(bounds), 4)
            delete.assert_not_called()


if __name__ == "__main__":
    unittest.main()
