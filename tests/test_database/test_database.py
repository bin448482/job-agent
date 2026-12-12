"""Unit tests for schema creation, model serialization, CRUD, and reporting views."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from database import (
    HRConversation,
    HRMessage,
    Job,
    OperationRecord,
    WorkflowDecision,
    get_operation_summary,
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
    run as run_migration,
)
from scripts.init_database import validate_schema
from database.queries import SCHEMA_PATH


class DatabaseTests(unittest.TestCase):
    """Exercise the public database API against an in-memory SQLite database."""

    def setUp(self) -> None:
        """Create a fresh schema for each test."""
        self.conn = open_db(":memory:")

    def tearDown(self) -> None:
        """Release the in-memory connection."""
        self.conn.close()

    def test_schema_has_seven_tables_and_one_view(self) -> None:
        """The schema creates seven tables and only the operation summary view."""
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
        self.assertEqual(views, {"vw_operation_summary"})

    def test_model_round_trip_and_crud(self) -> None:
        """A job can be serialized, inserted, updated, and read back."""
        job = Job(
            dedupe_key="boss:job-1",
            platform="boss",
            title="Python engineer",
            company="Example",
        )
        self.assertNotIn("platform_job_id", job.as_dict())
        self.assertNotIn("detail_complete", job.as_dict())
        self.assertNotIn("source_item", job.as_dict())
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

    def test_operation_record_uses_run_detail(self) -> None:
        """运行明细通过语义正确的 run_detail 列写入并投影。"""
        with transaction(self.conn):
            insert_operation(self.conn, OperationRecord(
                operation_id="op-detail", workflow_id="test", run_detail='{"done":true}'
            ))
        row = self.conn.execute(
            "SELECT run_detail FROM operation_records WHERE operation_id = 'op-detail'"
        ).fetchone()
        self.assertEqual(row["run_detail"], '{"done":true}')
        summary = get_operation_summary(self.conn, "op-detail")
        self.assertEqual(summary["run_detail"], '{"done":true}')

    def test_migrate_pending_view_column_and_conversation_constraint(self) -> None:
        """一次性迁移清理旧结构、保留消息关系，且重复 apply 不写入。"""
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "legacy.sqlite3"
            legacy = open_db(db_path)
            legacy.execute("DROP VIEW vw_operation_summary")
            legacy.execute("ALTER TABLE operation_records RENAME COLUMN run_detail TO error_detail")
            legacy.execute("""CREATE VIEW vw_operation_summary AS
                SELECT o.operation_id, o.workflow_id, o.started_at, o.ended_at,
                       0 AS decisions_made, 0 AS actions_executed, 0 AS trace_entries,
                       o.final_status, o.error_detail
                FROM operation_records AS o""")
            legacy.executescript("""
                PRAGMA foreign_keys = OFF;
                CREATE TABLE hr_conversations_legacy (
                    conversation_key TEXT PRIMARY KEY,
                    platform TEXT NOT NULL CHECK (platform IN ('boss', 'liepin')),
                    contact_name TEXT NOT NULL,
                    company TEXT,
                    position TEXT,
                    recruiter_id TEXT,
                    job_id INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE (platform, contact_name, job_id)
                );
                DROP TABLE hr_conversations;
                ALTER TABLE hr_conversations_legacy RENAME TO hr_conversations;
                PRAGMA foreign_keys = ON;
            """)
            legacy.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
            legacy.executescript("""
                ALTER TABLE jobs ADD COLUMN platform_job_id TEXT;
                ALTER TABLE jobs ADD COLUMN detail_complete INTEGER NOT NULL DEFAULT 0;
                ALTER TABLE jobs ADD COLUMN source_item TEXT;
                DROP TABLE workflow_decisions;
                CREATE TABLE workflow_decisions (
                    id INTEGER PRIMARY KEY,
                    operation_id TEXT NOT NULL REFERENCES operation_records(operation_id) ON DELETE CASCADE,
                    workflow_id TEXT, decision_type TEXT NOT NULL,
                    subject_type TEXT NOT NULL CHECK (subject_type IN ('conversation','job','message','capture')),
                    subject_key TEXT NOT NULL, decision_value TEXT,
                    authorized INTEGER NOT NULL DEFAULT 0 CHECK (authorized IN (0,1)),
                    authorization_note TEXT,
                    action_taken INTEGER NOT NULL DEFAULT 0 CHECK (action_taken IN (0,1)),
                    action_result TEXT, action_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
            """)
            legacy.execute("""CREATE VIEW vw_pending_conversations AS
                SELECT conversation_key FROM hr_conversations""")
            with transaction(legacy):
                insert_conversation(legacy, HRConversation(
                    conversation_key="boss:legacy", platform="boss", contact_name="HR",
                    company="Synthetic Co", created_at="2026-12-12T10:00:00+08:00",
                    updated_at="2026-12-12T10:00:00+08:00",
                ))
                insert_message(legacy, HRMessage(
                    message_key="legacy-message", conversation_key="boss:legacy", platform="boss",
                    direction="inbound", message_type="text", content="synthetic",
                    observed_at="2026-12-12T10:00:00+08:00",
                ))
                legacy.execute("""INSERT INTO operation_records
                    (operation_id, workflow_id, started_at, error_detail)
                    VALUES ('legacy-op', 'test', '2026-12-12T10:00:00+08:00', '{"run":1}')""")
                legacy.execute("""INSERT INTO jobs
                    (dedupe_key, platform, title, company, first_seen_at, last_seen_at,
                     platform_job_id, detail_complete, source_item)
                    VALUES ('legacy-job', 'boss', 'Title', 'Company', '2026-12-12T10:00:00+08:00',
                     '2026-12-12T10:00:00+08:00', NULL, 0, 'new_notice')""")
                legacy.execute("""INSERT INTO job_listing_aliases
                    (alias_key, listing_title, listing_company, platform, job_id)
                    VALUES ('alias', 'Title', 'Company', 'boss', 1)""")
                legacy.execute("""INSERT INTO job_discoveries(job_id, discovered_at, source)
                    VALUES (1, '2026-12-12T10:00:00+08:00', 'new_notice')""")
                legacy.execute("""INSERT INTO workflow_decisions
                    (operation_id, workflow_id, decision_type, subject_type, subject_key, decision_value,
                     authorized, action_taken, created_at, updated_at)
                    VALUES ('legacy-op','test','unread_checkpoint','conversation','unread-legacy-op',
                     '{"conversation_key":"boss:conversation-1"}',0,1,'2026-12-12T10:00:00+08:00','2026-12-12T10:00:00+08:00')""")
                legacy.execute("""INSERT INTO workflow_decisions
                    (operation_id, workflow_id, decision_type, subject_type, subject_key, decision_value,
                     authorized, action_taken, created_at, updated_at)
                    VALUES ('legacy-op','test','visual_review','capture','unread-legacy-op',
                     '{"evidence_ref":"captures/frame-1.png"}',1,0,'2026-12-12T10:00:00+08:00','2026-12-12T10:00:00+08:00')""")
            legacy.close()

            dry_run = run_migration(db_path, apply=False)
            self.assertEqual(dry_run["status"], "dry_run")
            self.assertTrue(dry_run["schema_structure"]["pending_view"])
            self.assertEqual(dry_run["decision_backfill"]["checkpoint_subjects"], 1)
            self.assertEqual(dry_run["decision_backfill"]["visual_subjects"], 1)
            self.assertFalse((Path(directory) / "acceptance").exists())
            check = sqlite3.connect(db_path)
            self.assertIsNotNone(check.execute(
                "SELECT 1 FROM sqlite_master WHERE type='view' AND name='vw_pending_conversations'"
            ).fetchone())
            self.assertIn("error_detail", {row[1] for row in check.execute("PRAGMA table_info(operation_records)")})
            self.assertIn("platform_job_id", {row[1] for row in check.execute("PRAGMA table_info(jobs)")})
            self.assertNotIn("authorization_source", {row[1] for row in check.execute("PRAGMA table_info(workflow_decisions)")})
            self.assertEqual(check.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 1)
            self.assertEqual(check.execute("SELECT COUNT(*) FROM hr_messages").fetchone()[0], 1)
            check.close()

            applied = run_migration(db_path, apply=True)
            self.assertEqual(applied["status"], "applied")
            self.assertEqual(applied["integrity_baseline"], "ok")
            self.assertEqual(applied["integrity_check"], "ok")
            self.assertEqual(applied["foreign_key_violations"], 0)
            self.assertTrue(applied["validate_schema"])
            self.assertEqual(applied["schema_counts"]["before"], applied["schema_counts"]["after"])
            self.assertEqual(applied["schema_counts"]["before"]["hr_messages"], 1)
            self.assertTrue(validate_schema(db_path))

            migrated = sqlite3.connect(db_path)
            self.assertIsNone(migrated.execute(
                "SELECT 1 FROM sqlite_master WHERE type='view' AND name='vw_pending_conversations'"
            ).fetchone())
            operation_columns = {row[1] for row in migrated.execute("PRAGMA table_info(operation_records)")}
            self.assertIn("run_detail", operation_columns)
            self.assertNotIn("error_detail", operation_columns)
            self.assertEqual(migrated.execute(
                "SELECT run_detail FROM operation_records WHERE operation_id='legacy-op'"
            ).fetchone()[0], '{"run":1}')
            conversation_sql = migrated.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='hr_conversations'"
            ).fetchone()[0]
            self.assertNotIn("UNIQUE (platform, contact_name, job_id)", conversation_sql)
            self.assertEqual(migrated.execute("SELECT COUNT(*) FROM hr_messages").fetchone()[0], 1)
            job_columns = {row[1] for row in migrated.execute("PRAGMA table_info(jobs)")}
            self.assertFalse({"platform_job_id", "detail_complete", "source_item"} & job_columns)
            decision_rows = migrated.execute(
                "SELECT decision_type, subject_type, subject_key, authorization_source FROM workflow_decisions ORDER BY id"
            ).fetchall()
            self.assertEqual((decision_rows[0][1], decision_rows[0][2], decision_rows[0][3]),
                             ("conversation", "boss:conversation-1", "policy_default"))
            self.assertEqual((decision_rows[1][1], decision_rows[1][2], decision_rows[1][3]),
                             ("capture", "captures/frame-1.png", "user_explicit"))
            self.assertEqual(migrated.execute("SELECT COUNT(*) FROM job_listing_aliases").fetchone()[0], 1)
            self.assertEqual(migrated.execute("SELECT COUNT(*) FROM job_discoveries").fetchone()[0], 1)
            indexes = {row[1] for row in migrated.execute("PRAGMA index_list(hr_conversations)")}
            self.assertIn("ux_hr_conversations_identity", indexes)
            foreign_tables = {row[2] for row in migrated.execute("PRAGMA foreign_key_list(hr_messages)")}
            self.assertIn("hr_conversations", foreign_tables)
            self.assertEqual(migrated.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(migrated.execute("PRAGMA foreign_key_check").fetchall(), [])
            migrated.close()

            repeated = run_migration(db_path, apply=True)
            self.assertEqual(repeated["status"], "no_op")
            self.assertNotIn("backup", repeated)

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

