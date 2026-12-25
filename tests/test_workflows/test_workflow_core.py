"""验证通用工作流入口、审计记录、检查点回收。"""

import sqlite3
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch
from pathlib import Path
from database.models import OperationRecord
from database.queries import insert_model, open_db, transaction
from workflows import (
    WorkflowDecision,
    handle_unread_hr,
    handle_unread_hr_async,
    process_new_jobs,
)
from workflows.boss import graph_runtime
from workflows.decision import run_workflow


class WorkflowTests(unittest.TestCase):
    """覆盖外部决定驱动的同步和异步工作流行为。"""

    def test_unread_hr_executes_authorized_decision_and_records_audit(self):
        """授权决定执行一次，并写入决定与操作记录。"""
        database = MemoryDatabase()
        executed = []

        result = handle_unread_hr(
            [WorkflowDecision("reply", True, {"message": "hello"}, "d1")],
            actions_factory=lambda name: lambda parameters: executed.append((name, parameters)),
            database_adapter=database,
        )

        self.assertEqual(result.status, "completed")
        self.assertEqual(executed, [("reply", {"message": "hello"})])
        self.assertEqual(database.decisions[0]["status"], "authorized")
        self.assertEqual(database.operations[0]["status"], "completed")
        self.assertEqual(database.operations[0]["operation_id"], "d1")

    def test_new_jobs_denied_decision_does_not_resolve_or_execute_action(self):
        """未经授权的决定被审计但不调用动作工厂。"""
        database = MemoryDatabase()
        factory_calls = []

        result = process_new_jobs(
            [{"action": "apply", "authorized": False, "decision_id": "d2"}],
            actions_factory=lambda name: factory_calls.append(name),
            database_adapter=database,
        )

        self.assertEqual(result.status, "unauthorized")
        self.assertEqual(factory_calls, [])
        self.assertEqual(database.decisions[0]["status"], "unauthorized")
        self.assertEqual(database.operations[0]["status"], "unauthorized")

    def test_invalid_decision_is_reported_and_later_decisions_continue(self):
        """无效输入不阻断后续独立决定的处理。"""
        database = MemoryDatabase()
        executed = []

        result = run_workflow(
            "test",
            [
                {"action": "apply", "authorized": "yes"},
                {"action": "save", "authorized": True, "decision_id": "d3"},
            ],
            actions_factory=lambda name: lambda parameters: executed.append(name),
            database_adapter=database,
        )

        self.assertEqual(executed, ["save"])
        self.assertEqual([item.status for item in result.actions], ["invalid", "completed"])
        self.assertEqual(len(database.decisions), 1)
        self.assertEqual(result.status, "partial")

    def test_action_failure_is_recorded_and_next_action_runs(self):
        """单个动作异常被记录为失败，后续动作仍可执行。"""
        database = MemoryDatabase()

        def action_factory(name):
            """为测试提供一个失败动作和一个成功动作。"""
            if name == "fail":
                def fail(parameters):
                    """产生可验证的动作错误。"""
                    raise RuntimeError("action failed")
                return fail
            return lambda parameters: "ok"

        result = run_workflow(
            "test",
            [
                WorkflowDecision("fail", True, decision_id="d4"),
                WorkflowDecision("succeed", True, decision_id="d5"),
            ],
            actions_factory=action_factory,
            database_adapter=database,
        )

        self.assertEqual([item.status for item in result.actions], ["failed", "completed"])
        self.assertEqual(database.operations[0]["status"], "failed")
        self.assertIn("RuntimeError: action failed", database.operations[0]["error"])
        self.assertEqual(result.status, "partial")

    def test_database_write_error_is_returned_without_hiding_action_result(self):
        """审计写入错误可见，且不会丢失已经完成的动作结果。"""

        class BrokenDatabase(MemoryDatabase):
            """模拟决定审计写入失败的适配器。"""

            def record_workflow_decision(self, record):
                """在保存决定时产生错误。"""
                raise OSError("database unavailable")

        result = process_new_jobs(
            [WorkflowDecision("save", True, decision_id="d6")],
            actions_factory=lambda name: lambda parameters: "saved",
            database_adapter=BrokenDatabase(),
        )

        self.assertEqual(result.actions[0].value, "saved")
        self.assertEqual(result.status, "partial")
        self.assertTrue(any("database unavailable" in error for error in result.errors))

    def test_async_handler_awaits_actions_and_audit_adapter(self):
        """异步入口等待异步动作和异步数据库写入。"""
        import asyncio

        class AsyncDatabase:
            """收集异步写入的审计记录。"""

            def __init__(self):
                """创建空记录列表。"""
                self.decisions = []
                self.operations = []

            async def record_workflow_decision(self, record):
                """异步保存决定记录。"""
                self.decisions.append(dict(record))

            async def record_operation(self, record):
                """异步保存操作记录。"""
                self.operations.append(dict(record))

        async def run():
            """调用待验证的异步入口。"""
            database = AsyncDatabase()

            async def action(parameters):
                """模拟异步动作返回职位标识。"""
                return parameters["job_id"]

            result = await handle_unread_hr_async(
                [{"action": "archive", "authorized": True, "parameters": {"job_id": 9}}],
                actions_factory=lambda name: action,
                database_adapter=database,
            )
            return result, database

        result, database = asyncio.run(run())

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.actions[0].value, 9)
        self.assertEqual(len(database.decisions), 1)
        self.assertEqual(len(database.operations), 1)


class MemoryDatabase:
    """为测试收集决定和操作审计记录。"""

    def __init__(self):
        """初始化空审计记录集合。"""
        self.decisions = []
        self.operations = []

    def record_workflow_decision(self, record):
        """保存一条决定记录。"""
        self.decisions.append(dict(record))

    def record_operation(self, record):
        """保存一条操作记录。"""
        self.operations.append(dict(record))


class CheckpointPruneTests(unittest.TestCase):
    """已关闭 operation 的检查点线程回收，开放线程必须保留。"""

    def test_closed_threads_are_pruned_and_open_threads_kept(self):
        """预演只统计，apply 后只删除终态线程，重复执行幂等。"""

        with tempfile.TemporaryDirectory() as tmp:
            business = Path(tmp) / "business.sqlite3"
            connection = open_db(business)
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
            connection = open_db(business)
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
