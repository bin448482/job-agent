"""验证只读自动调度入口的参数、优先级与 unknown 停机合同。"""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from database.models import now_local
from database.queries import open_db
from tests.test_cli._runner import run_cli_isolated
from workflows.auto_scheduler import (
    SchedulerState,
    halt_reason_for,
    plan_next,
    state_from_records,
)


def _make_db(path: Path, *, completed_jobs: int = 0, last_ended_hours_ago: float = 2.0) -> None:
    """创建带完整 schema 的临时库，可选写入已完成职位。"""

    conn = open_db(path)
    try:
        if completed_jobs:
            now = now_local()
            ended = now - timedelta(hours=last_ended_hours_ago)
            conn.execute(
                "INSERT INTO operation_records(operation_id, workflow_id, started_at,"
                " ended_at, final_status, final_reason) VALUES (?,?,?,?,?,?)",
                ("op-auto-test", "boss_new_jobs", ended.isoformat(), ended.isoformat(),
                 "completed", "batch_size_reached"),
            )
            for index in range(completed_jobs):
                conn.execute(
                    "INSERT INTO workflow_decisions(operation_id, workflow_id, decision_type,"
                    " subject_type, subject_key, action_taken, action_result, action_at,"
                    " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    ("op-auto-test", "boss_new_jobs", "job_completed", "job",
                     f"job-{index}", 1, "performed", now.isoformat(),
                     now.isoformat(), now.isoformat()),
                )
        conn.commit()
    finally:
        conn.close()


def _plan(db_path: Path, *arguments: str) -> tuple[dict, str, str, int]:
    """运行一次 auto plan，返回解析后的 JSON、stdout、stderr 与退出码。"""

    result = run_cli_isolated(
        "auto", "plan", "--db", str(db_path), *arguments
    )
    payload = json.loads(result.stdout) if result.stdout.strip() else {}
    return payload, result.stdout, result.stderr, result.returncode


class AutoPlanCliTests(unittest.TestCase):
    """只读 `auto plan` 的 CLI 合同；不创建设备、不写业务库。"""

    def test_device_unavailable_returns_idle(self) -> None:
        """设备不可用时即使有未读也返回 idle，不选择任务。"""

        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "auto.sqlite3"
            _make_db(db_path)
            payload, stdout, stderr, code = _plan(
                db_path, "--device-available", "no", "--unread-pending", "3"
            )

        self.assertEqual(code, 0)
        self.assertEqual(payload["action"], "idle")
        self.assertEqual(payload["reason"], "device_unavailable")
        self.assertEqual(stdout.count("\n"), 1)
        self.assertEqual(stderr, "")

    def test_unread_pending_has_highest_priority(self) -> None:
        """设备可用且未读积压时选择 unread_messages。"""

        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "auto.sqlite3"
            _make_db(db_path)
            payload, _, _, code = _plan(
                db_path, "--device-available", "yes", "--unread-pending", "2"
            )

        self.assertEqual(code, 0)
        self.assertEqual(payload["action"], "unread_messages")
        self.assertEqual(payload["reason"], "unread_pending")
        self.assertEqual(payload["next_wait_s"], 0)

    def test_new_jobs_when_unread_empty(self) -> None:
        """未读为空、额度未满且无冷却时选择 new_jobs。"""

        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "auto.sqlite3"
            _make_db(db_path)
            payload, _, _, code = _plan(
                db_path, "--device-available", "yes", "--unread-pending", "0"
            )

        self.assertEqual(code, 0)
        self.assertEqual(payload["action"], "new_jobs")
        self.assertEqual(payload["reason"], "new_jobs_eligible")

    def test_invalid_unread_count_rejected(self) -> None:
        """负数未读计数在读取数据库前返回参数错误。"""

        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "auto.sqlite3"
            _make_db(db_path)
            payload, _, _, code = _plan(
                db_path, "--device-available", "yes", "--unread-pending", "-1"
            )

        self.assertEqual(code, 2)
        self.assertEqual(payload["reason"], "unread_pending_invalid")

    def test_auto_device_requires_serial(self) -> None:
        """device-available=auto 缺少 serial 时拒绝，不猜测设备。"""

        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "auto.sqlite3"
            _make_db(db_path)
            payload, _, _, code = _plan(
                db_path, "--device-available", "auto", "--unread-pending", "0"
            )

        self.assertEqual(code, 2)
        self.assertEqual(payload["reason"], "serial_required")


class AutoSchedulerPolicyTests(unittest.TestCase):
    """纯策略合同：优先级、unknown 停机和冷却等待。"""

    def test_cleanup_fills_after_quota_exhausted(self) -> None:
        """额度耗尽且清理到期时选择 cleanup；用纯状态避免依赖本机 .env 日限。"""

        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "auto.sqlite3"
            _make_db(db_path, completed_jobs=10)
            conn = open_db(db_path)
            try:
                state = state_from_records(
                    conn, device_available=True, unread_pending=0,
                    daily_limit=10, cooldown_minutes=30,
                )
            finally:
                conn.close()
            decision = plan_next(state)

        self.assertEqual(decision.action, "cleanup")
        self.assertEqual(decision.reason, "cleanup_due")
        self.assertEqual(state.new_jobs_quota_remaining, 0)

    def test_unknown_result_halts_without_retry(self) -> None:
        """unknown 或可能副作用一律转换为停机原因。"""

        self.assertEqual(halt_reason_for("unread_messages", "unknown"), "unread_messages_unknown")
        self.assertEqual(
            halt_reason_for("new_jobs", "completed", effect_may_have_occurred=True),
            "new_jobs_unknown",
        )
        self.assertIsNone(halt_reason_for("cleanup", "completed"))

    def test_cooldown_waits_window(self) -> None:
        """额度未满但冷却中且无清理时，等待冷却窗口而不是空转。"""

        decision = plan_next(SchedulerState(
            device_available=True,
            new_jobs_quota_remaining=3,
            new_jobs_cooldown_remaining_s=900,
            cleanup_due=False,
        ))
        self.assertEqual(decision.action, "idle")
        self.assertEqual(decision.reason, "new_jobs_cooldown")
        self.assertEqual(decision.next_wait_s, 300)

    def test_halted_state_blocks_all_actions(self) -> None:
        """停机状态优先于未读和新职位。"""

        decision = plan_next(SchedulerState(
            device_available=True,
            unread_pending=5,
            new_jobs_quota_remaining=10,
            halted_reason="open_conversation_unknown",
        ))
        self.assertEqual(decision.action, "idle")
        self.assertEqual(decision.reason, "halted")
        self.assertEqual(decision.halted_reason, "open_conversation_unknown")


if __name__ == "__main__":
    unittest.main()
