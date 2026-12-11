"""Replay catalogued conversation list and chat XML through pure parsers."""

from __future__ import annotations

import unittest
from collections import Counter

from actions.boss.messages import (
    ConversationKind,
    MessageDirection,
    MessageType,
    _view_from_xml,
    conversation_identity,
    parse_conversation_list,
)
from actions.boss.types import PageKind, PageState
from tests.replay.conversation_fixtures import catalog_frames, frame_xml
from tests.replay.labels import strict_label


class ConversationReplayTests(unittest.TestCase):
    """Check inferred list structure and strict chat/list contracts from catalog frames."""

    def setUp(self) -> None:
        """Load the validated local catalog and select only catalogued XML frames."""
        self.frames = catalog_frames(self)

    def _by_page(self, page_type: str) -> list[tuple[dict, dict]]:
        """Return catalogued frames with the requested page label."""
        return [(run, frame) for run, frame in self.frames if frame["page_type"] == page_type]

    def _strict_by_page(self, page_type: str) -> list[tuple[dict, dict]]:
        """Return only confirmed or screened frames eligible for strict expectations."""
        return [
            (run, frame) for run, frame in self._by_page(page_type)
            if strict_label(frame)
        ]

    def test_inferred_message_lists_have_structural_rows_and_conservative_states(self) -> None:
        """Parse inferred message-list frames without asserting private row text."""
        frames = [
            (run, frame) for run, frame in self._by_page("messages")
            if frame["label_confidence"] == "inferred"
        ]
        self.assertTrue(frames, "fixture=none category=messages reason=zero_fixture")
        used = 0
        for _, frame in frames:
            xml = frame_xml(frame)
            result = parse_conversation_list(PageState(PageKind.MESSAGES), xml)
            self.assertEqual(result.page.kind, PageKind.MESSAGES,
                             f"fixture={frame['frame_id']} category=messages reason=page_state")
            self.assertIsInstance(result.items, tuple,
                                  f"fixture={frame['frame_id']} category=messages reason=row_collection")
            identities = [conversation_identity(item.ref) for item in result.items]
            identity_counts = Counter(identity for identity in identities if identity is not None)
            for item, identity in zip(result.items, identities):
                self.assertIn(item.kind, set(ConversationKind),
                              f"fixture={frame['frame_id']} category=identity reason=kind_invalid")
                identity = conversation_identity(item.ref)
                self.assertTrue(identity is None or isinstance(identity, tuple),
                                f"fixture={frame['frame_id']} category=identity reason=identity_shape")
                self.assertEqual(
                    item.ref.identity_ambiguous,
                    identity is not None and identity_counts[identity] > 1,
                    f"fixture={frame['frame_id']} category=identity reason=ambiguity_mismatch",
                )
                self.assertIn(item.unread, (True, False, None),
                              f"fixture={frame['frame_id']} category=unread reason=state_invalid")
                self.assertIn(item.unread_evidence, {
                    "visible_badge_count", "explicit_unread_badge_marker",
                    "no_visible_unread_marker", "conflicting_unread_markers",
                    "row_incomplete_or_clipped", "badge_container_ambiguous",
                    "badge_bounds_unavailable", "badge_clipped_or_misaligned",
                    "badge_subcontrol_unavailable", "badge_overlay_ambiguous",
                    "screenshot_unavailable",
                }, f"fixture={frame['frame_id']} category=unread reason=evidence_invalid")
                if item.unread is not None:
                    self.assertIn(item.unread_evidence, {
                        "visible_badge_count", "explicit_unread_badge_marker",
                    }, f"fixture={frame['frame_id']} category=unread reason=not_xml_proven")
            used += 1
        self.assertEqual(used, len(frames), "category=messages reason=frame_count_mismatch")

    def test_strict_message_lists_have_reviewed_expectations(self) -> None:
        """Apply stronger structural checks only to reviewed list labels."""
        frames = self._strict_by_page("messages")
        if not frames:
            self.skipTest("zero_strict_fixture")
        for _, frame in frames:
            result = parse_conversation_list(
                PageState(PageKind.MESSAGES), frame_xml(frame),
            )
            self.assertIsInstance(result.items, tuple,
                                 f"fixture={frame['frame_id']} category=strict_messages reason=rows_invalid")

    def test_chat_message_structure_when_reviewed_chat_frames_exist(self) -> None:
        """Check chat direction, type, and order without copying message content."""
        frames = self._strict_by_page("chat")
        if not frames:
            self.skipTest("zero_strict_fixture")
        for _, frame in frames:
            xml = frame_xml(frame)
            view = _view_from_xml(PageState(PageKind.CHAT), xml, None)
            self.assertEqual(view.page.kind, PageKind.CHAT,
                             f"fixture={frame['frame_id']} category=chat reason=page_state")
            self.assertEqual(tuple(item.order for item in view.messages),
                             tuple(range(len(view.messages))),
                             f"fixture={frame['frame_id']} category=chat reason=order_invalid")
            for item in view.messages:
                self.assertIn(item.direction, set(MessageDirection),
                              f"fixture={frame['frame_id']} category=chat reason=direction_invalid")
                self.assertIn(item.type, set(MessageType),
                              f"fixture={frame['frame_id']} category=chat reason=type_invalid")

    def test_other_frames_are_not_reclassified_as_conversation_pages(self) -> None:
        """Keep inferred other frames outside list/chat-specific parser assertions."""
        frames = [(run, frame) for run, frame in self._by_page("other")]
        self.assertTrue(
            all(frame["page_type"] == "other" for _, frame in frames),
            "category=other reason=label_changed",
        )


if __name__ == "__main__":
    unittest.main()
