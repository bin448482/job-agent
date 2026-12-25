"""验证检查点终态回收与开放线程保留。"""

import sqlite3
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch
from pathlib import Path
from database.models import OperationRecord
from database.queries import insert_model, transaction
from tests.support.database import initialized_db
from workflows.boss import graph_runtime


class CheckpointPruneTests(unittest.TestCase):
    """已关闭 operation 的检查点线程回收，开放线程必须保留。"""

    def test_closed_threads_are_pruned_and_open_threads_kept(self):
        """预演只统计，apply 后只删除终态线程，重复执行幂等。"""

        with tempfile.TemporaryDirectory() as tmp:
            business = Path(tmp) / "business.sqlite3"
            connection = initialized_db(business)
            with transaction(connection):
                insert_model(connection, OperationRecord(
                    operation_id="op-closed", platform="boss", workflow_id="unread_hr",
                    started_at="2026-12-11T10:00:00+08:00",
                    ended_at="2026-12-11T11:00:00+08:00", final_status="completed",
                ))
                insert_model(connection, OperationRecord(
                    operation_id="op-open", platform="boss", workflow_id="unread_hr",
                    started_at="2026-12-11T12:00:00+08:00",
                ))
            connection.close()
            checkpoint_db = graph_runtime.checkpoint_path(business)
            saver = sqlite3.connect(checkpoint_db)
            saver.execute(
                "CREATE TABLE checkpoints (thread_id TEXT, checkpoint_ns TEXT,"
                " checkpoint_id TEXT, parent_checkpoint_id TEXT, type TEXT,"
                " checkpoint BLOB, metadata BLOB)"
            )
            saver.execute(
                "CREATE TABLE writes (thread_id TEXT, checkpoint_ns TEXT,"
                " checkpoint_id TEXT, task_id TEXT, idx INTEGER, channel TEXT,"
                " type TEXT, value BLOB)"
            )
            saver.executemany(
                "INSERT INTO checkpoints (thread_id) VALUES (?)",
                [("op-closed",), ("op-open",)],
            )
            saver.executemany(
                "INSERT INTO writes (thread_id) VALUES (?)",
                [("op-closed",), ("op-open",)],
            )
            saver.commit()
            saver.close()

            with patch.object(
                graph_runtime, "now_local",
                return_value=datetime.fromisoformat("2026-12-18T11:00:00+08:00"),
            ):
                preview = graph_runtime.prune_closed_threads(business)
            self.assertEqual(preview["threads"], 1)
            self.assertEqual(preview["checkpoints_matched"], 1)
            self.assertEqual(preview["checkpoints_removed"], 0)
            with patch.object(
                graph_runtime, "now_local",
                return_value=datetime.fromisoformat("2026-12-18T11:00:00+08:00"),
            ):
                self.assertEqual(
                    graph_runtime.closed_operation_threads(business, keep_days=7), []
                )

            with patch.object(
                graph_runtime, "now_local",
                return_value=datetime.fromisoformat("2026-12-18T11:00:00+08:00"),
            ):
                applied = graph_runtime.prune_closed_threads(business, apply=True)
            self.assertEqual(applied["checkpoints_removed"], 1)
            saver = sqlite3.connect(checkpoint_db)
            remaining = [row[0] for row in saver.execute(
                "SELECT thread_id FROM checkpoints ORDER BY thread_id"
            )]
            writes = [row[0] for row in saver.execute(
                "SELECT thread_id FROM writes ORDER BY thread_id"
            )]
            saver.close()
            self.assertEqual(remaining, ["op-open"])
            self.assertEqual(writes, ["op-open"])
            with patch.object(
                graph_runtime, "now_local",
                return_value=datetime.fromisoformat("2026-12-18T11:00:00+08:00"),
            ):
                self.assertEqual(
                    graph_runtime.prune_closed_threads(business, apply=True)["checkpoints_removed"],
                    0,
                )

    def test_keep_days_cutoff_timezone_boundaries(self):
        """只回收 cutoff 前的记录；相等/之后保留，旧无时区值按本地时区解释。"""

        with tempfile.TemporaryDirectory() as tmp:
            business = Path(tmp) / "business.sqlite3"
            connection = initialized_db(business)
            with transaction(connection):
                for operation_id, ended_at in (
                    ("before", "2026-12-11T10:59:59+08:00"),
                    ("equal", "2026-12-11T11:00:00+08:00"),
                    ("after", "2026-12-11T11:00:01+08:00"),
                    ("naive-before", "2026-12-11T10:59:59"),
                ):
                    insert_model(connection, OperationRecord(
                        operation_id=operation_id, platform="boss", workflow_id="unread_hr",
                        started_at=ended_at, ended_at=ended_at, final_status="completed",
                    ))
            connection.close()
            with patch.object(
                graph_runtime, "now_local",
                return_value=datetime.fromisoformat("2026-12-18T11:00:00+08:00"),
            ):
                self.assertEqual(
                    graph_runtime.closed_operation_threads(business, keep_days=7),
                    ["before", "naive-before"],
                )
