"""Unit tests for schema creation, model serialization, CRUD, and reporting views."""

import json
import sqlite3
import unittest

from database import (
    HRConversation,
    HRMessage,
    Job,
    OperationRecord,
    WorkflowDecision,
    get_operation_summary,
    get_pending_conversations,
    insert_conversation,
    insert_decision,
    insert_job,
    insert_message,
    insert_operation,
    list_jobs,
    open_db,
    transaction,
)
from database.models import now_local_iso
from database.queries import _write_values, get_inbox_item, list_inbox_items
from scripts.migrate_database import (
    apply_operation_counts,
    normalize_timestamp,
    plan_operation_counts,
)


class DatabaseTests(unittest.TestCase):
    """Exercise the public database API against an in-memory SQLite database."""

    def setUp(self) -> None:
        """Create a fresh schema for each test."""
        self.conn = open_db(":memory:")

    def tearDown(self) -> None:
        """Release the in-memory connection."""
        self.conn.close()

    def test_schema_has_seven_tables_and_two_views(self) -> None:
        """The schema creates all documented tables and views."""
        tables = {
            row[0]
            for row in self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        views = {
            row[0]
            for row in self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'view'"
            )
        }
        self.assertEqual(
            tables,
            {
                "jobs",
                "job_listing_aliases",
                "job_discoveries",
                "hr_conversations",
                "hr_messages",
                "workflow_decisions",
                "operation_records",
            },
        )
        self.assertEqual(views, {"vw_pending_conversations", "vw_operation_summary"})

    def test_model_round_trip_and_crud(self) -> None:
        """A job can be serialized, inserted, updated, and read back."""
        job = Job(
            dedupe_key="boss:job-1",
            platform="boss",
            title="Python engineer",
            company="Example",
            detail_complete=True,
        )
        self.assertTrue(job.as_dict()["detail_complete"])
        self.assertTrue(Job.from_dict(job.as_dict()).detail_complete)
        with transaction(self.conn):
            job_id = insert_job(self.conn, job)
        self.assertIsInstance(job_id, int)
        row = self.conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        self.assertEqual(row["title"], "Python engineer")
        job.title = "Senior Python engineer"
        self.conn.execute("UPDATE jobs SET title = ? WHERE id = ?", (job.title, job.id))
        self.assertEqual(
            self.conn.execute("SELECT title FROM jobs WHERE id = ?", (job_id,)).fetchone()[0],
            "Senior Python engineer",
        )

    def test_list_jobs_filters(self) -> None:
        """Job listing supports exact and contains filters."""
        with transaction(self.conn):
            insert_job(
                self.conn,
                Job(dedupe_key="boss:1", platform="boss", title="Backend", company="Acme"),
            )
            insert_job(
                self.conn,
                Job(dedupe_key="liepin:1", platform="liepin", title="Frontend", company="Beta"),
            )
        rows = list_jobs(self.conn, {"platform": "boss", "title_contains": "Back"})
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["company"], "Acme")

    def test_pending_conversations_view_and_platform_filter(self) -> None:
        """Unread messages and drafts appear in the pending-conversations view."""
        conversation = HRConversation(
            conversation_key="boss:conversation-1",
            platform="boss",
            contact_name="Recruiter",
        )
        with transaction(self.conn):
            insert_conversation(self.conn, conversation)
            insert_message(
                self.conn,
                HRMessage(
                    message_key="message-1",
                    conversation_key=conversation.conversation_key,
                    platform="boss",
                    direction="inbound",
                    message_type="text",
                    content="Hello",
                ),
            )
        rows = get_pending_conversations(self.conn, "boss")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["unread_inbound_count"], 1)

    def test_operation_summary_view(self) -> None:
        """Operation summaries count decisions, actions, and trace rows."""
        operation = OperationRecord(operation_id="op-1", workflow_id="test")
        with transaction(self.conn):
            insert_operation(self.conn, operation)
            insert_decision(
                self.conn,
                WorkflowDecision(
                    operation_id="op-1",
                    decision_type="send_reply",
                    subject_type="conversation",
                    subject_key="conversation-1",
                    decision_value=json.dumps({"reply_text": "Hi"}),
                    authorized=True,
                    action_taken=True,
                ),
            )
        summary = get_operation_summary(self.conn, "op-1")
        self.assertIsNotNone(summary)
        self.assertEqual(summary["decisions_made"], 1)
        self.assertEqual(summary["actions_executed"], 1)
        self.assertEqual(summary["trace_entries"], 0)

    def test_timestamp_defaults_use_plus_eight(self) -> None:
        """Schema 默认值与模型时钟都写入统一的 +08:00 ISO 时间。"""

        self.assertTrue(now_local_iso().endswith("+08:00"))
        with transaction(self.conn):
            job_id = insert_job(
                self.conn,
                Job(dedupe_key="boss:ts", platform="boss", title="Backend", company="Acme"),
            )
        row = self.conn.execute(
            "SELECT first_seen_at, created_at FROM jobs WHERE id = ?", (job_id,)
        ).fetchone()
        self.assertRegex(row["first_seen_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$")
        self.assertRegex(row["created_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$")

    def test_insert_model_fills_standard_timestamps(self) -> None:
        """旧库仍保留 CURRENT_TIMESTAMP 默认值时，插入也显式写入 +08:00 时间。"""

        columns, values = _write_values(
            Job(dedupe_key="boss:ts2", platform="boss", title="Backend", company="Acme")
        )
        row = dict(zip(columns, values))
        self.assertTrue(row["created_at"].endswith("+08:00"))
        self.assertTrue(row["updated_at"].endswith("+08:00"))

    def test_migration_timestamp_normalizer_uses_plus_eight(self) -> None:
        """迁移函数把空格格式与其它偏移统一为 +08:00，非法值返回 None。"""

        self.assertEqual(
            normalize_timestamp("2026-12-10 12:00:00"), "2026-12-10T20:00:00+08:00"
        )
        self.assertEqual(
            normalize_timestamp("2026-12-10T12:00:00+00:00"), "2026-12-10T20:00:00+08:00"
        )
        self.assertEqual(
            normalize_timestamp("2026-12-10T20:00:00+08:00"), "2026-12-10T20:00:00+08:00"
        )
        self.assertIsNone(normalize_timestamp("not-a-date"))

    def test_operation_count_backfill_matches_decisions(self) -> None:
        """迁移回填按本 operation 的决定行修正 action/decision 计数。"""

        with transaction(self.conn):
            insert_operation(self.conn, OperationRecord(
                operation_id="op-count", platform="boss", workflow_id="message_cleanup",
                started_at="2026-12-11T10:00:00+08:00",
            ))
            for index, taken in enumerate((True, False)):
                insert_decision(self.conn, WorkflowDecision(
                    operation_id="op-count",
                    workflow_id="message_cleanup",
                    decision_type="message_cleanup",
                    subject_type="conversation",
                    subject_key=f"k{index}",
                    action_taken=taken,
                    action_result="performed" if taken else "not_performed",
                ))
        self.assertEqual(plan_operation_counts(self.conn), {"mismatched": 1})
        self.assertEqual(apply_operation_counts(self.conn), 1)
        row = self.conn.execute(
            "SELECT action_count, decisions_count FROM operation_records WHERE operation_id = 'op-count'"
        ).fetchone()
        self.assertEqual((row["action_count"], row["decisions_count"]), (1, 2))
        self.assertEqual(plan_operation_counts(self.conn), {"mismatched": 0})

    def test_pending_followup_with_newer_inbound_stays_visible(self) -> None:
        """pending 待办遇到更新入站时仍进入 needs_review，不被投影成 superseded。"""

        with transaction(self.conn):
            insert_operation(self.conn, OperationRecord(
                operation_id="op-unread", platform="boss", workflow_id="unread_hr",
                started_at="2026-12-10T22:49:19+08:00",
            ))
            insert_conversation(self.conn, HRConversation(
                conversation_key="boss:contact:synthetic",
                platform="boss",
                contact_name="Recruiter",
                company="Example",
                created_at="2026-12-10T22:49:19+08:00",
                updated_at="2026-12-11T10:31:18+08:00",
            ))
            for key, observed in (
                ("m1", "2026-12-10T22:49:19+08:00"),
                ("m2", "2026-12-11T10:31:18+08:00"),
            ):
                insert_message(self.conn, HRMessage(
                    message_key=key,
                    conversation_key="boss:contact:synthetic",
                    platform="boss",
                    direction="inbound",
                    message_type="text",
                    content=key,
                    observed_at=observed,
                ))
            insert_decision(self.conn, WorkflowDecision(
                operation_id="op-unread",
                workflow_id="unread_hr",
                decision_type="hr_followup",
                subject_type="message",
                subject_key="m1",
                decision_value=json.dumps({
                    "intent": "uncertain",
                    "message_key": "m1",
                    "reason_codes": ["unknown_action"],
                    "missing_fact_keys": [],
                    "original_question": "question",
                    "version": 1,
                }),
                action_result="pending",
                created_at="2026-12-10T22:49:19+08:00",
                updated_at="2026-12-10T22:49:19+08:00",
            ))
        items = list_inbox_items(self.conn, needs_review=True)

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["status"], "needs_review")
        self.assertEqual(items[0]["item_id"], "m1")

    def test_external_outbound_uses_message_id_for_equal_timestamps(self) -> None:
        """同一时间的人工出站仅在消息 id 晚于目标入站时关闭待办。"""

        for suffix, outbound_first, expected in (("after", False, "closed"), ("before", True, "needs_review")):
            key = f"boss:contact:equal-{suffix}"
            with transaction(self.conn):
                insert_operation(self.conn, OperationRecord(
                    operation_id=f"op-equal-{suffix}", platform="boss", workflow_id="unread_hr",
                    started_at="2026-12-12T10:00:00+08:00"))
                insert_conversation(self.conn, HRConversation(
                    conversation_key=key, platform="boss", contact_name=f"HR-{suffix}", company="Example"))
                pair = (("out", "outbound"), ("in", "inbound")) if outbound_first else (("in", "inbound"), ("out", "outbound"))
                for message_key, direction in pair:
                    insert_message(self.conn, HRMessage(
                        message_key=f"{message_key}-{suffix}", conversation_key=key, platform="boss",
                        direction=direction, message_type="text", content=message_key,
                        observed_at="2026-12-12T10:00:00+08:00"))
                insert_decision(self.conn, WorkflowDecision(
                    operation_id=f"op-equal-{suffix}", workflow_id="unread_hr", decision_type="hr_followup",
                    subject_type="message", subject_key=f"in-{suffix}", decision_value=json.dumps({"version": 1}),
                    action_result="pending", created_at="2026-12-12T10:00:00+08:00"))
            self.assertEqual(get_inbox_item(self.conn, key)["status"], expected)

    def test_transaction_rolls_back(self) -> None:
        """A failed transaction does not leave a partially inserted operation."""
        with self.assertRaises(sqlite3.IntegrityError):
            with transaction(self.conn):
                insert_operation(self.conn, OperationRecord(operation_id="op-rollback"))
                insert_operation(self.conn, OperationRecord(operation_id="op-rollback"))
        self.assertIsNone(
            self.conn.execute(
                "SELECT operation_id FROM operation_records WHERE operation_id = 'op-rollback'"
            ).fetchone()
        )


if __name__ == "__main__":
    unittest.main()

