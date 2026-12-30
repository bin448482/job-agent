"""Unit tests for schema creation, model serialization, CRUD, and reporting views."""

import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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
from database.queries import (
    InboxQueryError, _write_values, get_inbox_item, list_inbox_items,
    recorded_history_messages, recorded_outbound_messages,
    recorded_top_action_context,
)
from database.queries import SCHEMA_PATH
from scripts.cleanup_schema import apply as apply_schema_cleanup
from scripts.migrate_database import (
    _backup,
    apply_operation_counts,
    normalize_timestamp,
    plan_operation_counts,
    run as run_migration,
    run as run_database_migration,
)
from scripts.init_database import validate_schema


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

    def test_migration_backup_includes_committed_wal_pages(self) -> None:
        """SQLite backup API 在 WAL 模式下生成包含已提交数据的一致快照。"""

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.sqlite3"
            source = sqlite3.connect(path)
            source.execute("PRAGMA journal_mode=WAL")
            source.execute("CREATE TABLE sample(value TEXT NOT NULL)")
            source.execute("INSERT INTO sample VALUES ('committed in wal')")
            source.commit()
            try:
                self.assertTrue(Path(str(path) + "-wal").exists())
                backup = _backup(path)
                copied = sqlite3.connect(backup)
                try:
                    self.assertEqual(
                        copied.execute("SELECT value FROM sample").fetchone()[0],
                        "committed in wal",
                    )
                    self.assertEqual(copied.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                finally:
                    copied.close()
            finally:
                source.close()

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

    def test_migration_detects_subject_backfill_and_legacy_identity_index(self) -> None:
        """已迁移库仍有主体键与身份索引残留时应迁移一次并保持幂等。"""
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "final-with-residue.sqlite3"
            conn = open_db(db_path)
            timestamp = "2026-12-12T10:00:00+08:00"
            conn.execute(
                """INSERT INTO operation_records
                   (operation_id, workflow_id, started_at, action_count, decisions_count)
                   VALUES ('residue-op', 'unread', ?, 0, 18)""",
                (timestamp,),
            )
            for index in range(15):
                conn.execute(
                    """INSERT INTO workflow_decisions
                       (operation_id, workflow_id, decision_type, subject_type, subject_key,
                        decision_value, authorization_source, created_at, updated_at)
                       VALUES ('residue-op', 'unread', 'visual_review', 'capture', ?, ?,
                               'none', ?, ?)""",
                    (
                        f"unread-residue-{index}",
                        json.dumps({"frame_ref": f"captures/frame-{index}.png", "keep": index}),
                        timestamp,
                        timestamp,
                    ),
                )
            for index in range(3):
                conn.execute(
                    """INSERT INTO workflow_decisions
                       (operation_id, workflow_id, decision_type, subject_type, subject_key,
                        decision_value, authorization_source, created_at, updated_at)
                       VALUES ('residue-op', 'unread', 'visual_review', 'capture', ?, ?,
                               'user_explicit', ?, ?)""",
                    (
                        f"unread-unresolved-{index}",
                        json.dumps({"review": index, "payload": ["preserve", index]}),
                        timestamp,
                        timestamp,
                    ),
                )
            conn.execute("DROP INDEX ux_hr_conversations_identity")
            conn.execute(
                """CREATE UNIQUE INDEX ux_hr_conversations_identity
                   ON hr_conversations(platform, contact_name, company)
                   WHERE company IS NOT NULL AND trim(company) <> ''"""
            )
            conn.commit()
            conn.close()

            dry_run = run_migration(db_path, apply=False)
            self.assertEqual(dry_run["status"], "dry_run")
            self.assertEqual(dry_run["decision_backfill"]["visual_subjects"], 15)
            self.assertEqual(dry_run["decision_backfill"]["unresolved_subjects"], 3)
            self.assertTrue(dry_run["schema_structure"]["identity_index_form"])

            before = sqlite3.connect(db_path)
            before_tables = [
                row[0] for row in before.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                )
            ]
            before_counts = {
                table: before.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
                for table in before_tables
            }
            before.close()
            applied = run_migration(db_path, apply=True)
            self.assertEqual(applied["status"], "applied")
            self.assertEqual(applied["decision_backfill_applied"]["visual_subjects"], 15)
            self.assertEqual(applied["decision_backfill_applied"]["unresolved_subjects"], 3)
            self.assertEqual(applied["decision_subjects_changed"], 18)
            self.assertEqual(applied["integrity_check"], "ok")
            self.assertEqual(applied["foreign_key_violations"], 0)

            migrated = sqlite3.connect(db_path)
            after_counts = {
                table: migrated.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
                for table in before_tables
            }
            self.assertEqual(after_counts, before_counts)
            self.assertEqual(
                migrated.execute(
                    "SELECT COUNT(*) FROM workflow_decisions WHERE subject_key LIKE 'captures/frame-%'"
                ).fetchone()[0],
                15,
            )
            self.assertEqual(
                migrated.execute(
                    "SELECT subject_type, subject_key, decision_value FROM workflow_decisions "
                    "WHERE decision_type = 'visual_review' ORDER BY id LIMIT 1"
                ).fetchone(),
                ("capture", "captures/frame-0.png", '{"frame_ref": "captures/frame-0.png", "keep": 0}'),
            )
            unresolved = migrated.execute(
                "SELECT subject_type, subject_key, decision_value FROM workflow_decisions "
                "WHERE id IN (16, 17, 18) ORDER BY id"
            ).fetchall()
            self.assertEqual(
                unresolved,
                [("operation", "residue-op", json.dumps({"review": i, "payload": ["preserve", i]}))
                 for i in range(3)],
            )
            self.assertEqual(migrated.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(migrated.execute("PRAGMA foreign_key_check").fetchall(), [])
            index_rows = migrated.execute(
                "PRAGMA index_xinfo(ux_hr_conversations_identity)"
            ).fetchall()
            key_columns = [row for row in index_rows if row[5] == 1]
            self.assertEqual([row[1] for row in key_columns], [1, -2, -2])
            index_sql = migrated.execute(
                "SELECT sql FROM sqlite_master WHERE type='index' AND name='ux_hr_conversations_identity'"
            ).fetchone()[0].lower()
            self.assertIn("trim(", index_sql)
            self.assertIn("replace(", index_sql)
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

    def test_subject_backfill_is_idempotent_with_unread_targets(self) -> None:
        """已回填目标自身带 unread- 前缀时，重复预演与应用均识别为无变化。"""
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "unread-targets.sqlite3"
            conn = open_db(db_path)
            timestamp = "2026-12-12T10:00:00+08:00"
            operation_ids = [
                *(f"unread-20261212-visual-{index}" for index in range(15)),
                *(f"unread-20261212-unresolved-{index}" for index in range(3)),
            ]
            conn.executemany(
                "INSERT INTO operation_records (operation_id, workflow_id, started_at) VALUES (?, 'unread', ?)",
                [(operation_id, timestamp) for operation_id in operation_ids],
            )
            for index in range(15):
                conn.execute(
                    """INSERT INTO workflow_decisions
                       (operation_id, workflow_id, decision_type, subject_type, subject_key,
                        decision_value, authorization_source, created_at, updated_at)
                       VALUES (?, 'unread', 'visual_review', 'capture', ?, ?,
                               'none', ?, ?)""",
                    (
                        f"unread-20261212-visual-{index}",
                        f"unread-legacy-visual-{index}",
                        json.dumps({"frame_ref": f"unread-frame-{index}", "keep": index}),
                        timestamp,
                        timestamp,
                    ),
                )
            for index in range(3):
                conn.execute(
                    """INSERT INTO workflow_decisions
                       (operation_id, workflow_id, decision_type, subject_type, subject_key,
                        decision_value, authorization_source, created_at, updated_at)
                       VALUES (?, 'unread', 'visual_review', 'capture', ?, ?,
                               'none', ?, ?)""",
                    (
                        f"unread-20261212-unresolved-{index}",
                        f"unread-legacy-unresolved-{index}",
                        json.dumps({"review": index}),
                        timestamp,
                        timestamp,
                    ),
                )
            conn.execute("DROP INDEX ux_hr_conversations_identity")
            conn.execute(
                """CREATE UNIQUE INDEX ux_hr_conversations_identity
                   ON hr_conversations(platform, contact_name, company)
                   WHERE company IS NOT NULL AND trim(company) <> ''"""
            )
            conn.commit()
            conn.close()

            first = run_migration(db_path, apply=True)
            self.assertEqual(first["status"], "applied")
            self.assertEqual(first["decision_backfill_applied"]["visual_subjects"], 15)
            self.assertEqual(first["decision_backfill_applied"]["unresolved_subjects"], 3)
            self.assertEqual(first["decision_subjects_changed"], 18)

            migrated = sqlite3.connect(db_path)
            first_values = migrated.execute(
                "SELECT subject_type, subject_key, decision_value FROM workflow_decisions ORDER BY id"
            ).fetchall()
            self.assertEqual(first_values[0][:2], ("capture", "unread-frame-0"))
            self.assertEqual(first_values[15][:2], ("operation", "unread-20261212-unresolved-0"))
            migrated.close()

            dry_run = run_migration(db_path, apply=False)
            self.assertEqual(dry_run["status"], "dry_run")
            self.assertEqual(dry_run["decision_backfill"]["checkpoint_subjects"], 0)
            self.assertEqual(dry_run["decision_backfill"]["visual_subjects"], 0)
            self.assertEqual(dry_run["decision_backfill"]["unresolved_subjects"], 0)
            second = run_migration(db_path, apply=True)
            self.assertEqual(second["status"], "no_op")
            self.assertNotIn("backup", second)

            migrated = sqlite3.connect(db_path)
            self.assertEqual(
                migrated.execute(
                    "SELECT subject_type, subject_key, decision_value FROM workflow_decisions ORDER BY id"
                ).fetchall(),
                first_values,
            )
            migrated.close()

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

    def test_migration_timestamp_normalizer_preserves_fractional_seconds(self) -> None:
        """迁移时间格式转换保留已有的小数秒精度。"""

        self.assertEqual(
            normalize_timestamp("2026-12-10 12:00:00.123456"),
            "2026-12-10T20:00:00.123456+08:00",
        )
        self.assertEqual(
            normalize_timestamp("2026-12-10 12:00:00.000000"),
            "2026-12-10T20:00:00.000000+08:00",
        )

    def test_company_identity_index_normalizes_whitespace_and_keeps_case(self) -> None:
        """公司身份索引按折叠空白比较，保留大小写且不约束无公司会话。"""

        insert = "INSERT INTO hr_conversations " \
            "(conversation_key, platform, contact_name, company, created_at, updated_at) " \
            "VALUES (?, 'boss', ?, ?, '2026-12-12T00:00:00+08:00', '2026-12-12T00:00:00+08:00')"
        for index, (name, company) in enumerate((
            ("Sample Recruiter", "Synthetic Labs"),
            (" Sample Recruiter ", "Synthetic Labs"),
            ("Sample  Recruiter", "Synthetic Labs"),
            ("Sample\tRecruiter", "Synthetic Labs"),
            ("sample Recruiter", "Synthetic Labs"),
            ("Sample Recruiter", None),
            (" Sample Recruiter ", None),
        )):
            key = f"identity-{index}"
            if index in (1, 2, 3):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.conn.execute(insert, (key, name, company))
            else:
                self.conn.execute(insert, (key, name, company))
                self.conn.commit()

    def test_migration_merges_before_creating_identity_index_and_is_idempotent(self) -> None:
        """旧库重复身份先合并再建索引，合法不同公司会话保留且可重复迁移。"""

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic-old.sqlite3"
            conn = sqlite3.connect(path)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            legacy_schema = SCHEMA_PATH.read_text(encoding="utf-8").replace(
                "    updated_at TEXT NOT NULL\n);\nCREATE INDEX IF NOT EXISTS idx_hr_conversations_platform",
                "    updated_at TEXT NOT NULL,\n    UNIQUE (platform, contact_name, job_id)\n);\nCREATE INDEX IF NOT EXISTS idx_hr_conversations_platform",
            )
            conn.executescript(legacy_schema)
            conn.execute("ALTER TABLE hr_conversations ADD COLUMN legacy_marker TEXT")
            conn.execute("DROP INDEX ux_hr_conversations_identity")
            base = "2026-12-12 00:00:00.123456"
            for key, name, company, job_id in (
                ("old-a", "Sample Recruiter", "Synthetic Labs", None),
                ("old-a-duplicate", "Sample Recruiter", "Synthetic Labs", None),
                ("old-b", " Sample\tRecruiter ", " Synthetic   Labs ", None),
                ("old-case", "sample Recruiter", "Synthetic Labs", None),
                ("old-other-company", "Sample Recruiter", "Other Synthetic Labs", None),
            ):
                conn.execute(
                    "INSERT INTO hr_conversations "
                    "(conversation_key, platform, contact_name, company, job_id, created_at, updated_at) "
                    "VALUES (?, 'boss', ?, ?, ?, ?, ?)",
                    (key, name, company, job_id, base, base),
                )
            conn.execute(
                "INSERT INTO hr_messages "
                "(message_key, conversation_key, platform, direction, message_type, observed_at) "
                "VALUES ('legacy', 'old-b', 'boss', 'inbound', 'text', ?)", (base,)
            )
            conn.execute(
                "UPDATE hr_conversations SET legacy_marker = 'preserve-me' WHERE conversation_key = 'old-b'"
            )
            conn.commit()
            with self.assertRaises(sqlite3.IntegrityError):
                conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
            conn.close()

            first = run_database_migration(path, apply=True)
            second = run_database_migration(path, apply=True)
            migrated = sqlite3.connect(path)
            self.assertEqual(first["status"], "applied")
            self.assertEqual(second["status"], "no_op")
            self.assertEqual(
                migrated.execute("SELECT COUNT(*) FROM hr_conversations").fetchone()[0], 3
            )
            self.assertEqual(
                migrated.execute("SELECT conversation_key FROM hr_messages").fetchone()[0],
                "boss:contact:" + hashlib.sha256(
                    "Synthetic Labs\x1fSample Recruiter".encode("utf-8")
                ).hexdigest()[:32],
            )
            self.assertTrue(
                migrated.execute("PRAGMA foreign_key_check").fetchall() == []
            )
            self.assertEqual(
                migrated.execute("SELECT created_at FROM hr_conversations LIMIT 1").fetchone()[0],
                "2026-12-12T08:00:00.123456+08:00",
            )
            self.assertEqual(
                migrated.execute(
                    "SELECT legacy_marker FROM hr_conversations WHERE conversation_key LIKE 'boss:contact:%'"
                ).fetchone()[0],
                "preserve-me",
            )
            self.assertTrue(
                {row[1] for row in migrated.execute("PRAGMA index_list(hr_conversations)")}
                >= {"idx_hr_conversations_platform", "idx_hr_conversations_job_id", "idx_hr_conversations_updated_at", "ux_hr_conversations_identity"}
            )
            migrated.close()

    def test_old_unique_constraint_is_removed_for_same_contact_job(self) -> None:
        """迁移会去除旧表约束，允许同联系人职位关联不同公司的合法会话。"""

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic-old.sqlite3"
            conn = sqlite3.connect(path)
            conn.row_factory = sqlite3.Row
            legacy_schema = SCHEMA_PATH.read_text(encoding="utf-8").replace(
                "    updated_at TEXT NOT NULL\n);\nCREATE INDEX IF NOT EXISTS idx_hr_conversations_platform",
                "    updated_at TEXT NOT NULL,\n    UNIQUE (platform, contact_name, job_id)\n);\nCREATE INDEX IF NOT EXISTS idx_hr_conversations_platform",
            )
            conn.executescript(legacy_schema)
            conn.execute(
                "INSERT INTO jobs (dedupe_key, platform, title, company, first_seen_at, last_seen_at) "
                "VALUES ('job-1', 'boss', 'Engineer', 'Example', '2026-12-12T00:00:00+08:00', '2026-12-12T00:00:00+08:00')"
            )
            job_id = conn.execute("SELECT id FROM jobs").fetchone()[0]
            conn.execute(
                "INSERT INTO hr_conversations "
                "(conversation_key, platform, contact_name, company, job_id, created_at, updated_at) "
                "VALUES ('one', 'boss', 'Sample Recruiter', 'Synthetic Labs', ?, '2026-12-12T00:00:00+08:00', '2026-12-12T00:00:00+08:00')",
                (job_id,),
            )
            conn.commit()
            conn.close()

            run_database_migration(path, apply=True)
            migrated = sqlite3.connect(path)
            migrated.execute(
                "INSERT INTO hr_conversations "
                "(conversation_key, platform, contact_name, company, job_id, created_at, updated_at) "
                "VALUES ('two', 'boss', 'Sample Recruiter', 'Other Synthetic Labs', ?, '2026-12-12T00:00:00+08:00', '2026-12-12T00:00:00+08:00')",
                (job_id,),
            )
            self.assertEqual(
                migrated.execute("SELECT COUNT(*) FROM hr_conversations WHERE job_id = ?", (job_id,)).fetchone()[0], 2
            )
            self.assertEqual(migrated.execute("PRAGMA foreign_key_check").fetchall(), [])
            migrated.close()

    def test_failed_migration_rolls_back_schema_rebuild_ddl(self) -> None:
        """外键终检失败时会回滚会话表重建、视图删除和迁移临时表。"""

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic-invalid-old.sqlite3"
            conn = sqlite3.connect(path)
            legacy_schema = SCHEMA_PATH.read_text(encoding="utf-8").replace(
                "    updated_at TEXT NOT NULL\n);\nCREATE INDEX IF NOT EXISTS idx_hr_conversations_platform",
                "    updated_at TEXT NOT NULL,\n    UNIQUE (platform, contact_name, job_id)\n);\nCREATE INDEX IF NOT EXISTS idx_hr_conversations_platform",
            )
            conn.executescript(legacy_schema)
            conn.execute(
                "INSERT INTO hr_conversations "
                "(conversation_key, platform, contact_name, company, created_at, updated_at) "
                "VALUES ('valid-conversation', 'boss', 'Sample Recruiter', 'Synthetic Labs', 'old', 'old')"
            )
            conn.commit()
            conn.execute("PRAGMA foreign_keys = OFF")
            conn.execute(
                "INSERT INTO hr_messages "
                "(message_key, conversation_key, platform, direction, message_type, observed_at) "
                "VALUES ('orphan-message', 'missing-conversation', 'boss', 'inbound', 'text', 'old')"
            )
            conn.commit()
            conn.close()

            with self.assertRaises(sqlite3.IntegrityError):
                run_database_migration(path, apply=True)

            restored = sqlite3.connect(path)
            objects = {
                (row[0], row[1])
                for row in restored.execute(
                    "SELECT type, name FROM sqlite_master WHERE type IN ('table', 'view')"
                )
            }
            try:
                self.assertNotIn(("view", "vw_pending_conversations"), objects)
                self.assertIn(("view", "vw_operation_summary"), objects)
                self.assertNotIn(("table", "hr_conversations__migration"), objects)
                self.assertEqual(
                    restored.execute("SELECT conversation_key FROM hr_conversations").fetchone()[0],
                    "valid-conversation",
                )
                sql = restored.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name='hr_conversations'"
                ).fetchone()[0]
                self.assertIn("UNIQUE (platform, contact_name, job_id)", sql)
                self.assertEqual(
                    restored.execute("SELECT conversation_key FROM hr_messages").fetchone()[0],
                    "missing-conversation",
                )
            finally:
                restored.close()

    def test_schema_cleanup_rolls_back_when_view_rebuild_fails(self) -> None:
        """视图重建失败时，清理的列、表与视图变更全部回滚。"""

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        conn.execute("ALTER TABLE hr_conversations ADD COLUMN last_intent TEXT")
        conn.execute("CREATE TABLE trace_records (id INTEGER)")
        conn.commit()
        schema = SCHEMA_PATH.read_text(encoding="utf-8").replace(
            "CREATE VIEW IF NOT EXISTS vw_operation_summary",
            "CREATE INDEX forced_failure ON missing_table(id);\nCREATE VIEW vw_operation_summary",
        )
        with tempfile.TemporaryDirectory() as directory:
            broken_schema = Path(directory) / "schema.sql"
            broken_schema.write_text(schema, encoding="utf-8")
            with patch("scripts.cleanup_schema.SCHEMA_PATH", broken_schema):
                with self.assertRaises(sqlite3.OperationalError):
                    apply_schema_cleanup(conn)
        self.assertIn("last_intent", {row[1] for row in conn.execute("PRAGMA table_info(hr_conversations)")})
        self.assertIsNotNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'trace_records'").fetchone())
        self.assertIsNotNone(conn.execute("SELECT 1 FROM sqlite_master WHERE type='view' AND name='vw_operation_summary'").fetchone())
        conn.close()

    def test_schema_cleanup_rebuilds_views_after_removing_redundant_objects(self) -> None:
        """清理成功后冗余对象消失且当前视图存在。"""

        self.conn.execute("ALTER TABLE hr_conversations ADD COLUMN last_intent TEXT")
        self.conn.execute("CREATE TABLE trace_records (id INTEGER)")
        result = apply_schema_cleanup(self.conn)
        self.assertIn("hr_conversations.last_intent", result["columns"])
        self.assertNotIn("last_intent", {row[1] for row in self.conn.execute("PRAGMA table_info(hr_conversations)")})
        self.assertIsNone(self.conn.execute("SELECT 1 FROM sqlite_master WHERE name='trace_records'").fetchone())
        self.assertEqual(
            {row[0] for row in self.conn.execute("SELECT name FROM sqlite_master WHERE type='view'")},
            {"vw_operation_summary"},
        )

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

    def test_consecutive_inbound_pending_followups_share_conversation_item(self) -> None:
        """同一轮连续 HR 入站的多条 pending 待办只投影一个会话 item，目标取最新入站。"""

        from database.queries import pending_followups_for_conversation

        key = "boss:contact:synthetic-segment"
        now = "2026-12-20T10:00:00+08:00"
        with transaction(self.conn):
            insert_operation(self.conn, OperationRecord(
                operation_id="op-segment", platform="boss", workflow_id="unread_hr",
                started_at=now))
            insert_conversation(self.conn, HRConversation(
                conversation_key=key, platform="boss", contact_name="Recruiter",
                company="Example"))
            first = second = None
            for index, observed in enumerate((now, "2026-12-20T10:01:00+08:00"), start=1):
                message_key = f"segment-in-{index}"
                insert_message(self.conn, HRMessage(
                    message_key=message_key, conversation_key=key, platform="boss",
                    direction="inbound", message_type="text", content=f"片段{index}",
                    observed_at=observed))
                decision = WorkflowDecision(
                    operation_id="op-segment", workflow_id="unread_hr",
                    decision_type="hr_followup", subject_type="message",
                    subject_key=message_key,
                    decision_value=json.dumps({
                        "version": 1, "state": "pending", "message_key": message_key,
                        "reason_codes": ["other_review_required"],
                    }),
                    action_result="pending", created_at=observed, updated_at=observed,
                )
                insert_decision(self.conn, decision)
                row = self.conn.execute(
                    "SELECT id FROM workflow_decisions WHERE subject_key = ?", (message_key,)
                ).fetchone()
                if index == 1:
                    first = int(row["id"])
                else:
                    second = int(row["id"])

        items = list_inbox_items(self.conn, needs_review=True)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["item_id"], "segment-in-2")
        self.assertEqual(items[0]["message_key"], "segment-in-2")
        self.assertEqual(items[0]["followup_id"], second)
        self.assertEqual(items[0]["status"], "needs_review")
        pending = pending_followups_for_conversation(self.conn, key)
        self.assertEqual({row["followup_id"] for row in pending}, {first, second})

    def test_recorded_outbound_messages_reads_full_conversation_history(self) -> None:
        """已记录出站与全历史查询返回同会话有序消息，不含他会话且拒绝空键。"""

        key = "boss:contact:synthetic-outbound-history"
        other = "boss:contact:synthetic-other-history"
        with transaction(self.conn):
            for conversation_key, contact_name, company in (
                (key, "Recruiter", "Example"),
                (other, "Other Recruiter", "Other Example"),
            ):
                insert_conversation(self.conn, HRConversation(
                    conversation_key=conversation_key, platform="boss",
                    contact_name=contact_name, company=company,
                ))
            insert_message(self.conn, HRMessage(
                message_key="in-1", conversation_key=key, platform="boss",
                direction="inbound", message_type="text", content="合成问题",
                classification="unread_hr_evidence_v1",
                observed_at="2026-12-20T10:00:00+08:00",
            ))
            insert_message(self.conn, HRMessage(
                message_key="out-opaque", conversation_key=key, platform="boss",
                direction="outbound", message_type="text", content="合成自动回复",
                classification="new_outbound_verified",
                observed_at="2026-12-20T10:01:00+08:00",
            ))
            insert_message(self.conn, HRMessage(
                message_key="out-visible", conversation_key=key, platform="boss",
                direction="outbound", message_type="text", content="合成可见出站",
                classification="unread_capture_outbound_v1",
                observed_at="2026-12-20T10:02:00+08:00",
            ))
            insert_message(self.conn, HRMessage(
                message_key="out-other", conversation_key=other, platform="boss",
                direction="outbound", message_type="text", content="合成他会话出站",
                classification="new_outbound_verified",
                observed_at="2026-12-20T10:03:00+08:00",
            ))
        rows = recorded_outbound_messages(self.conn, key)
        self.assertEqual(
            rows,
            [
                {"message_key": "out-opaque", "message_type": "text",
                 "content": "合成自动回复", "classification": "new_outbound_verified"},
                {"message_key": "out-visible", "message_type": "text",
                 "content": "合成可见出站", "classification": "unread_capture_outbound_v1"},
            ],
        )
        self.assertEqual(recorded_outbound_messages(self.conn, "boss:contact:missing"), [])
        history = recorded_history_messages(self.conn, key)
        self.assertEqual(
            [(row["message_key"], row["direction"], row["message_type"],
              row["content"], row["classification"]) for row in history],
            [
                ("in-1", "inbound", "text", "合成问题", "unread_hr_evidence_v1"),
                ("out-opaque", "outbound", "text", "合成自动回复", "new_outbound_verified"),
                ("out-visible", "outbound", "text", "合成可见出站", "unread_capture_outbound_v1"),
            ],
        )
        self.assertEqual(recorded_history_messages(self.conn, "boss:contact:missing"), [])
        for query in (recorded_outbound_messages, recorded_history_messages):
            with self.assertRaises(InboxQueryError) as error:
                query(self.conn, " ")
            self.assertEqual(error.exception.reason, "inbox_conversation_key_invalid")

    def test_recorded_top_action_context_returns_latest_actions_and_reply_keys(self) -> None:
        """顶部动作上下文取各类型最新状态、同 operation 回复键与最近入站时间。"""

        key = "boss:contact:synthetic-top-context"
        other = "boss:contact:synthetic-top-other"
        with transaction(self.conn):
            for conversation_key, contact_name in ((key, "Recruiter"), (other, "Other")):
                insert_conversation(self.conn, HRConversation(
                    conversation_key=conversation_key, platform="boss",
                    contact_name=contact_name, company="Example",
                ))
            for operation_id, started in (("op-auto", "2026-12-20T10:04:00+08:00"),
                                          ("op-other", "2026-12-20T10:04:00+08:00")):
                insert_operation(self.conn, OperationRecord(
                    operation_id=operation_id, platform="boss", workflow_id="unread_hr",
                    started_at=started,
                ))
            insert_message(self.conn, HRMessage(
                message_key="in-top", conversation_key=key, platform="boss",
                direction="inbound", message_type="text", content="合成问题",
                classification="unread_hr_evidence_v1",
                observed_at="2026-12-20T10:00:00+08:00",
            ))
            decisions = (
                ("op-auto", key, "unread_resume", "performed", "2026-12-20T10:05:00+08:00"),
                ("op-auto", key, "unread_resume", "not_performed", "2026-12-20T10:06:00+08:00"),
                ("op-auto", key, "unread_wechat_confirm", "performed", "2026-12-20T10:06:00+08:00"),
                ("op-auto", key, "unread_phone_entry", "unknown", "2026-12-20T10:07:00+08:00"),
                ("op-other", other, "unread_resume", "performed", "2026-12-20T10:05:00+08:00"),
            )
            for operation_id, subject, action_type, state, action_at in decisions:
                insert_decision(self.conn, WorkflowDecision(
                    operation_id=operation_id, workflow_id="unread_hr",
                    decision_type="graph_action", subject_type="conversation",
                    subject_key=subject,
                    decision_value=json.dumps({
                        "version": 1, "state": state, "action_type": action_type,
                    }),
                    action_taken=int(state != "not_performed"),
                    action_result=state, action_at=action_at,
                    created_at=action_at, updated_at=action_at,
                ))
            insert_decision(self.conn, WorkflowDecision(
                operation_id="op-auto", workflow_id="unread_hr",
                decision_type="hr_reply", subject_type="message",
                subject_key="in-top",
                decision_value=json.dumps({
                    "version": 1, "state": "sent", "reply_text": "合成自动回复",
                    "outbound_message_key": "boss:unread:outbound:synthetic-holding",
                }),
                action_taken=1, action_result="performed",
                action_at="2026-12-20T10:07:00+08:00",
                created_at="2026-12-20T10:07:00+08:00",
                updated_at="2026-12-20T10:07:00+08:00",
            ))
            insert_decision(self.conn, WorkflowDecision(
                operation_id="op-other", workflow_id="unread_hr",
                decision_type="hr_reply", subject_type="message",
                subject_key="other-in",
                decision_value=json.dumps({
                    "version": 1, "state": "sent", "outbound_message_key": "out-other",
                }),
                action_taken=1, action_result="performed",
                action_at="2026-12-20T10:07:00+08:00",
                created_at="2026-12-20T10:07:00+08:00",
                updated_at="2026-12-20T10:07:00+08:00",
            ))
        context = recorded_top_action_context(self.conn, key)
        self.assertEqual(context["latest_inbound_at"], "2026-12-20T10:00:00+08:00")
        self.assertEqual(context["reply_outbound_keys"],
                         ["boss:unread:outbound:synthetic-holding"])
        actions = {item["action_type"]: item for item in context["actions"]}
        self.assertEqual(actions["unread_resume"]["state"], "not_performed")
        self.assertEqual(actions["unread_wechat_confirm"]["state"], "performed")
        self.assertEqual(actions["unread_phone_entry"]["state"], "unknown")
        self.assertNotIn("out-other", context["reply_outbound_keys"])
        with self.assertRaises(InboxQueryError) as error:
            recorded_top_action_context(self.conn, " ")
        self.assertEqual(error.exception.reason, "inbox_conversation_key_invalid")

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

    def test_external_outbound_without_target_id_requires_strictly_later_time(self) -> None:
        """目标消息 id 缺失时，同时间戳出站无论 id 顺序都不能关闭待办。"""

        observed_at = "2026-12-12T10:00:00+08:00"
        for suffix, outbound_first in (("id-smaller", True), ("id-larger", False)):
            key = f"boss:contact:missing-target-id-{suffix}"
            message_pair = (("out", "outbound"), ("in", "inbound")) if outbound_first else (
                ("in", "inbound"), ("out", "outbound")
            )
            with transaction(self.conn):
                insert_operation(self.conn, OperationRecord(
                    operation_id=f"op-missing-id-{suffix}", platform="boss", workflow_id="unread_hr",
                    started_at=observed_at,
                ))
                insert_conversation(self.conn, HRConversation(
                    conversation_key=key, platform="boss", contact_name=f"Synthetic HR {suffix}", company="Example",
                ))
                for message_key, direction in message_pair:
                    insert_message(self.conn, HRMessage(
                        message_key=f"{message_key}-{suffix}", conversation_key=key, platform="boss",
                        direction=direction, message_type="text", content=message_key,
                        observed_at=observed_at,
                    ))

            followup = {
                "followup_id": 1,
                "message_key": f"in-{suffix}",
                "action_result": "pending",
                "decision_value": {},
                "target_observed_at": observed_at,
                "target_message_id": None,
            }
            with patch("database.queries._inbox_followups", return_value=[followup]):
                item = get_inbox_item(self.conn, key)
            self.assertEqual(item["status"], "needs_review")
            self.assertEqual(item["message_key"], f"in-{suffix}")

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


class UnreadReviewInboxTests(unittest.TestCase):
    """持久 unread_review 待审核项在 Inbox 投影、show 与过滤中的脱敏合同。"""

    def setUp(self) -> None:
        """建立含操作记录的内存库，不创建会话或聊天消息。"""

        self.conn = open_db(":memory:")
        self.now = "2026-12-22T10:00:00+08:00"
        with transaction(self.conn):
            insert_operation(self.conn, OperationRecord(
                operation_id="op-review", platform="boss", workflow_id="unread_hr",
                started_at=self.now,
            ))
            self.decision_id = int(insert_decision(self.conn, WorkflowDecision(
                operation_id="op-review", workflow_id="unread_hr",
                decision_type="unread_review", subject_type="capture",
                subject_key="unread-review:synthetic-hash",
                decision_value=json.dumps({
                    "version": 1, "state": "pending", "kind": "capture_needs_review",
                    "category": "B", "reason": "no_inbound_evidence",
                    "detail": {"reason_codes": ["conversation_review_required"]},
                    "created_at": self.now,
                }),
                action_result="pending", authorized=True,
                created_at=self.now, updated_at=self.now,
            )))

    def tearDown(self) -> None:
        """关闭内存连接，避免测试间串库。"""

        self.conn.close()

    def test_pending_review_visible_and_sanitized(self) -> None:
        """--needs-review 与 status 过滤都能看到审核项，且不含身份/正文/路径。"""

        items = list_inbox_items(self.conn, needs_review=True)
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["item_id"], f"review:{self.decision_id}")
        self.assertEqual(item["status"], "needs_review")
        self.assertEqual(item["conversation_key"], None)
        self.assertEqual(item["contact_name"], None)
        self.assertEqual(item["company"], None)
        self.assertEqual(item["review_kind"], "capture_needs_review")
        self.assertEqual(item["review_category"], "B")
        self.assertEqual(item["reason_codes"],
                         ["no_inbound_evidence", "conversation_review_required"])
        self.assertEqual(list_inbox_items(self.conn, status="needs_review"), [item])
        self.assertEqual(list_inbox_items(self.conn, status="closed"), [])
        for key in item:
            self.assertNotIn("content", key)
            self.assertFalse(isinstance(item[key], str)
                             and (item[key].startswith("/") or ":\\" in item[key]))

    def test_show_returns_review_without_context_and_closed_is_hidden(self) -> None:
        """review:<id> 可被 show 精确读取；非 pending 后从列表与 show 隐藏。"""

        shown = get_inbox_item(self.conn, f"review:{self.decision_id}")
        self.assertEqual(shown["item_id"], f"review:{self.decision_id}")
        self.assertEqual(shown["context"], [])
        self.assertEqual(shown["decision_evidence"], {})
        self.assertIsNone(shown["conversation_key"])
        with self.assertRaises(InboxQueryError) as error:
            get_inbox_item(self.conn, "review:not-a-number")
        self.assertEqual(error.exception.reason, "inbox_item_id_invalid")
        with transaction(self.conn):
            self.conn.execute(
                "UPDATE workflow_decisions SET action_result = 'dismissed' WHERE id = ?",
                (self.decision_id,),
            )
        self.assertEqual(list_inbox_items(self.conn, needs_review=True), [])
        self.assertIsNone(get_inbox_item(self.conn, f"review:{self.decision_id}"))


if __name__ == "__main__":
    unittest.main()

