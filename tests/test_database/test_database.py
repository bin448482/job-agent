"""Unit tests for schema creation, model serialization, CRUD, and reporting views."""

import json
import sqlite3
import unittest

from database import (
    HRConversation,
    HRMessage,
    Job,
    OperationRecord,
    TraceRecord,
    WorkflowDecision,
    get_operation_summary,
    get_pending_conversations,
    insert_conversation,
    insert_decision,
    insert_job,
    insert_message,
    insert_operation,
    insert_trace,
    list_jobs,
    open_db,
    transaction,
)


class DatabaseTests(unittest.TestCase):
    """Exercise the public database API against an in-memory SQLite database."""

    def setUp(self) -> None:
        """Create a fresh schema for each test."""
        self.conn = open_db(":memory:")

    def tearDown(self) -> None:
        """Release the in-memory connection."""
        self.conn.close()

    def test_schema_has_nine_tables_and_two_views(self) -> None:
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
                "trace_records",
                "page_snapshots",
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
            insert_trace(
                self.conn,
                TraceRecord(trace_id="trace-1", operation_id="op-1", status="success"),
            )
        summary = get_operation_summary(self.conn, "op-1")
        self.assertIsNotNone(summary)
        self.assertEqual(summary["decisions_made"], 1)
        self.assertEqual(summary["actions_executed"], 1)
        self.assertEqual(summary["trace_entries"], 1)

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

