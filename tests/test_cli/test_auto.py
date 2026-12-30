"""验证只读自动调度入口的参数、优先级与 unknown 停机合同。"""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import time as dt_time
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from cli.commands import auto as auto_module
from cli.commands.auto import (
    _classify_result, _has_unread_resume_reconcile, _is_night,
    _night_state, _CliExecutor, _run_command,
)
from database.models import now_local
from database.queries import SCHEMA_PATH, open_db
from scripts.init_database import validate_schema_report
from tests.support.database import initialized_db
from tests.test_cli._runner import run_cli_isolated
from workflows.auto_scheduler import (
    SchedulerState,
    halt_reason_for,
    plan_next,
    state_from_records,
)
from workflows.auto_supervisor import (
    ExecutionRequest,
    ExecutionResult,
    SupervisorMemory,
    SupervisorSummary,
    run_supervisor,
)
from workflows.context import RunContext
from workflows.unread_classification import classify_unread_reason, needs_review


def _make_db(path: Path, *, completed_jobs: int = 0, last_ended_hours_ago: float = 2.0) -> None:
    """创建带完整 schema 的临时库，可选写入已完成职位。"""

    conn = initialized_db(path)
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


def _make_legacy_operation_timestamp_default_db(path: Path) -> None:
    """创建 operation_records.created_at 仍为旧 CURRENT_TIMESTAMP 默认值的临时库。"""

    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    legacy_created_at = (
        "    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP\n"
        ");\n"
        "CREATE INDEX IF NOT EXISTS idx_operation_records_started_at"
    )
    current_created_at = (
        "    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S+08:00', 'now', '+8 hours'))\n"
        ");\n"
        "CREATE INDEX IF NOT EXISTS idx_operation_records_started_at"
    )
    legacy_schema = schema.replace(current_created_at, legacy_created_at)
    if legacy_schema == schema:
        raise AssertionError("operation_records legacy schema fixture did not apply")
    conn = sqlite3.connect(path)
    try:
        conn.executescript(legacy_schema)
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

    def test_database_directory_returns_db_unavailable_json(self) -> None:
        """数据库路径是目录时沿用缺库 JSON 原因码和退出码。"""

        with tempfile.TemporaryDirectory() as directory:
            payload, stdout, stderr, code = _plan(
                Path(directory), "--device-available", "no"
            )

        self.assertEqual(code, 2)
        self.assertEqual(payload, {"status": "error", "reason": "db_unavailable"})
        self.assertEqual(stdout.count("\n"), 1)
        self.assertEqual(stderr, "")

    def test_missing_database_returns_db_unavailable_json(self) -> None:
        """缺失数据库仍输出原有 db_unavailable JSON。"""

        with tempfile.TemporaryDirectory() as directory:
            missing_path = Path(directory) / "missing.sqlite3"
            payload, stdout, stderr, code = _plan(
                missing_path, "--device-available", "no"
            )

        self.assertEqual(code, 2)
        self.assertEqual(payload, {"status": "error", "reason": "db_unavailable"})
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
        """额度耗尽/超出日限时额度钳制为 0 并选 cleanup；最近清理记录决定 24h 到期边界。"""

        with tempfile.TemporaryDirectory() as directory:
            for completed_jobs in (10, 12):
                with self.subTest(completed_jobs=completed_jobs):
                    db_path = Path(directory) / f"quota-{completed_jobs}.sqlite3"
                    _make_db(db_path, completed_jobs=completed_jobs)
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

        now = now_local()
        interval_s = 24 * 3600
        for elapsed_s, expected in ((interval_s, True), (interval_s - 1, False)):
            with self.subTest(last_cleanup_elapsed_s=elapsed_s):
                with tempfile.TemporaryDirectory() as directory:
                    db_path = Path(directory) / "cleanup.sqlite3"
                    _make_db(db_path)
                    ended_at = now - timedelta(seconds=elapsed_s)
                    conn = open_db(db_path)
                    try:
                        conn.execute(
                            "INSERT INTO operation_records(operation_id, platform,"
                            " workflow_id, started_at, ended_at, final_status,"
                            " final_reason) VALUES (?,?,?,?,?,?,?)",
                            ("op-cleanup-auto-test", "boss", "message_cleanup",
                             ended_at.isoformat(), ended_at.isoformat(),
                             "completed", "cleanup_completed"),
                        )
                        conn.commit()
                        state = state_from_records(
                            conn, device_available=True, unread_pending=0,
                            daily_limit=10, cooldown_minutes=30,
                            now=now, cleanup_interval_s=interval_s,
                        )
                    finally:
                        conn.close()
                self.assertIs(state.cleanup_due, expected)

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


class AutoSupervisorLoopTests(unittest.TestCase):
    """离线循环骨架：优先级、unknown 隔离、掉线和只读切换。"""

    def _state(
        self,
        memory: SupervisorMemory,
        *,
        device: bool = True,
        quota: int = 10,
        cooldown: int = 0,
        cleanup: bool = False,
    ) -> SchedulerState:
        """用内存状态构造一次调度状态。"""

        return SchedulerState(
            device_available=device,
            unread_pending=memory.unread_pending,
            new_jobs_quota_remaining=quota,
            new_jobs_cooldown_remaining_s=cooldown,
            cleanup_due=cleanup,
        )

    def test_unknown_quarantines_and_continues_read_only(self) -> None:
        """未读 unknown 后隔离未读，只继续 cleanup dry-run。"""

        memory = SupervisorMemory(unread_pending=1)
        executor = _FakeExecutor([
            ExecutionResult("unread_messages", "unknown"),
            ExecutionResult("cleanup", "completed"),
        ])
        summary = run_supervisor(
            state_provider=lambda mem: self._state(mem, cleanup=True),
            executor=executor,
            memory=memory,
            max_actions=2,
            max_idle_waits=1,
            clock=lambda: 0.0,
            sleep=lambda _: None,
        )

        self.assertEqual([request.action for request in executor.requests],
                         ["unread_messages", "cleanup"])
        self.assertTrue(executor.requests[1].dry_run)
        self.assertEqual(summary.quarantined, frozenset({"unread_messages"}))
        self.assertTrue(summary.read_only)
        self.assertEqual(summary.steps[0].halted_reason, "unread_messages_unknown")

    def test_device_unavailable_stops_without_execution(self) -> None:
        """设备不可用时直接停机，不调用执行器。"""

        executor = _FakeExecutor([])
        summary = run_supervisor(
            state_provider=lambda mem: self._state(mem, device=False),
            executor=executor,
            max_actions=5,
            max_idle_waits=2,
            clock=lambda: 0.0,
            sleep=lambda _: None,
        )

        self.assertEqual(summary.stopped_reason, "device_unavailable")
        self.assertEqual(executor.requests, [])

    def test_cooldown_waits_and_then_idle_limit(self) -> None:
        """额度未满但冷却中且无清理时，等待后按空闲上限停止。"""

        sleep_calls: list[float] = []
        executor = _FakeExecutor([])
        summary = run_supervisor(
            state_provider=lambda mem: self._state(mem, quota=3, cooldown=900),
            executor=executor,
            memory=SupervisorMemory(unread_pending=0, next_unread_check_at=1e9),
            max_actions=5,
            max_idle_waits=1,
            clock=lambda: 0.0,
            sleep=sleep_calls.append,
        )

        self.assertEqual(sleep_calls, [300])
        self.assertEqual(summary.stopped_reason, "idle_limit")
        self.assertEqual(executor.requests, [])

    def test_unread_success_then_new_jobs(self) -> None:
        """未读完成后释放优先级，下一步选择新职位。"""

        memory = SupervisorMemory(unread_pending=1)
        executor = _FakeExecutor([
            ExecutionResult("unread_messages", "completed"),
            ExecutionResult("new_jobs", "completed"),
        ])
        summary = run_supervisor(
            state_provider=lambda mem: self._state(mem, quota=3),
            executor=executor,
            memory=memory,
            max_actions=2,
            clock=lambda: 0.0,
            sleep=lambda _: None,
        )

        self.assertEqual([request.action for request in executor.requests],
                         ["unread_messages", "new_jobs"])
        self.assertEqual(summary.stopped_reason, "max_actions")
        self.assertEqual(memory.unread_pending, 0)

    def test_unread_budget_exhausted_continues_in_same_run(self) -> None:
        """未读时间预算耗尽且无 unknown 计数时，不隔离并在同一轮续跑未读。"""

        memory = SupervisorMemory(unread_pending=1)
        executor = _FakeExecutor([
            ExecutionResult("unread_messages", "partial", "unread_budget_exhausted"),
            ExecutionResult("unread_messages", "completed"),
        ])
        summary = run_supervisor(
            state_provider=lambda mem: self._state(mem),
            executor=executor,
            memory=memory,
            max_actions=2,
            clock=lambda: 0.0,
            sleep=lambda _: None,
        )

        self.assertEqual([request.action for request in executor.requests],
                         ["unread_messages", "unread_messages"])
        self.assertEqual(summary.quarantined, frozenset())
        self.assertEqual(memory.unread_pending, 0)

    def test_unread_list_coverage_unproven_keeps_priority_until_completed(self) -> None:
        """未读覆盖未证明时保持未读优先并续跑，完成后才允许 cleanup delete。"""

        memory = SupervisorMemory(unread_pending=1)
        executor = _FakeExecutor([
            ExecutionResult("unread_messages", "partial", "list_coverage_unproven"),
            ExecutionResult("unread_messages", "completed"),
            ExecutionResult("cleanup", "completed"),
        ])
        summary = run_supervisor(
            state_provider=lambda mem: self._state(mem, quota=0, cleanup=True),
            executor=executor,
            memory=memory,
            max_actions=3,
            clock=lambda: 0.0,
            sleep=lambda _: None,
        )

        self.assertEqual(
            [request.action for request in executor.requests],
            ["unread_messages", "unread_messages", "cleanup"],
        )
        self.assertFalse(executor.requests[2].dry_run)
        self.assertEqual(memory.unread_pending, 0)
        self.assertFalse(summary.unread_incomplete)
        self.assertEqual(summary.unread_retries, 0)
        self.assertEqual(summary.stopped_reason, "max_actions")

    def test_unread_repeated_partial_halts_before_lower_priority(self) -> None:
        """持续 partial/list_coverage_unproven 有界重试后明确停机，不执行清理或新职位。"""

        memory = SupervisorMemory(unread_pending=1)
        executor = _FakeExecutor([
            ExecutionResult("unread_messages", "partial", "list_coverage_unproven"),
            ExecutionResult("unread_messages", "partial", "list_coverage_unproven"),
            ExecutionResult("unread_messages", "partial", "list_coverage_unproven"),
            ExecutionResult("cleanup", "completed"),
        ])
        summary = run_supervisor(
            state_provider=lambda mem: self._state(mem, quota=10, cleanup=True),
            executor=executor,
            memory=memory,
            max_actions=10,
            max_idle_waits=2,
            max_unread_retries=2,
            clock=lambda: 0.0,
            sleep=lambda _: None,
        )

        self.assertEqual(
            [request.action for request in executor.requests],
            ["unread_messages", "unread_messages", "unread_messages"],
        )
        self.assertEqual(summary.stopped_reason, "unread_incomplete")
        self.assertTrue(summary.unread_incomplete)
        self.assertEqual(summary.unread_retries, 3)
        self.assertEqual(summary.quarantined, frozenset())
        self.assertFalse(summary.read_only)
        self.assertEqual(memory.unread_pending, 1)
        self.assertEqual(summary.steps[-1].halted_reason, "unread_retry_exhausted")
        self.assertEqual(summary.steps[-1].result_reason, "list_coverage_unproven")
        self.assertTrue(summary.review_required)
        self.assertEqual(summary.needs_user["category"], "A")
        self.assertEqual(summary.needs_user["kind"], "retry_exhausted")
        self.assertEqual(summary.needs_user["retries"], 3)

    def test_unread_non_completed_results_keep_priority_and_stop_bounded(self) -> None:
        """partial 各原因与 blocked 都不清零未读，重试耗尽后停机且不降级到低优先级。"""

        cases = (
            ("partial", "list_coverage_unproven"),
            ("partial", "list_scroll_no_progress"),
            ("partial", "reply_not_performed"),
            ("partial", "unread_budget_exhausted"),
            ("blocked", "device_busy"),
        )
        for status, reason in cases:
            with self.subTest(status=status, reason=reason):
                memory = SupervisorMemory(unread_pending=1)
                executor = _FakeExecutor([
                    ExecutionResult("unread_messages", status, reason),
                    ExecutionResult("unread_messages", status, reason),
                    ExecutionResult("cleanup", "completed"),
                ])
                summary = run_supervisor(
                    state_provider=lambda mem: self._state(mem, quota=10, cleanup=True),
                    executor=executor,
                    memory=memory,
                    max_actions=5,
                    max_unread_retries=1,
                    clock=lambda: 0.0,
                    sleep=lambda _: None,
                )
                self.assertEqual(
                    [request.action for request in executor.requests],
                    ["unread_messages", "unread_messages"],
                )
                self.assertEqual(memory.unread_pending, 1)
                self.assertEqual(summary.stopped_reason, "unread_incomplete")
                self.assertTrue(summary.unread_incomplete)
                self.assertEqual(summary.unread_retries, 2)
                self.assertEqual(summary.steps[-1].halted_reason, "unread_retry_exhausted")

    def test_new_jobs_partial_not_retried_same_run(self) -> None:
        """新职位干净暂停归 partial 后本轮不再重复派发，也不隔离。"""

        executor = _FakeExecutor([
            ExecutionResult("new_jobs", "partial", "timeout"),
        ])
        summary = run_supervisor(
            state_provider=lambda mem: self._state(mem, quota=3),
            executor=executor,
            memory=SupervisorMemory(unread_pending=0, next_unread_check_at=1e9),
            max_actions=5,
            max_idle_waits=1,
            clock=lambda: 0.0,
            sleep=lambda _: None,
        )

        self.assertEqual([request.action for request in executor.requests], ["new_jobs"])
        self.assertEqual(summary.quarantined, frozenset())
        self.assertEqual(summary.done_actions, frozenset({"new_jobs"}))
        self.assertEqual(summary.steps[0].result_reason, "timeout")

    def test_device_disconnected_result_stops(self) -> None:
        """执行器报告设备断开时停止循环，不隔离为 unknown。"""

        executor = _FakeExecutor([
            ExecutionResult("unread_messages", "device_disconnected"),
        ])
        summary = run_supervisor(
            state_provider=lambda mem: self._state(mem),
            executor=executor,
            memory=SupervisorMemory(unread_pending=1),
            max_actions=5,
            clock=lambda: 0.0,
            sleep=lambda _: None,
        )

        self.assertEqual(summary.stopped_reason, "device_disconnected")
        self.assertEqual(summary.quarantined, frozenset())

    def test_unread_review_category_not_retried_and_stops_non_silent(self) -> None:
        """意图/人工判断（B）不重试，直接非静默停机并给出 needs_user。"""

        memory = SupervisorMemory(unread_pending=1)
        executor = _FakeExecutor([
            ExecutionResult("unread_messages", "partial", "identity_mismatch",
                            category="B"),
            ExecutionResult("cleanup", "completed"),
        ])
        summary = run_supervisor(
            state_provider=lambda mem: self._state(mem, quota=10, cleanup=True),
            executor=executor,
            memory=memory,
            max_actions=5,
            clock=lambda: 0.0,
            sleep=lambda _: None,
        )

        self.assertEqual([request.action for request in executor.requests],
                         ["unread_messages"])
        self.assertEqual(summary.stopped_reason, "review_required")
        self.assertTrue(summary.review_required)
        self.assertFalse(summary.unread_incomplete)
        self.assertEqual(summary.quarantined, frozenset())
        self.assertEqual(summary.needs_user["category"], "B")
        self.assertEqual(summary.needs_user["kind"], "review_required")
        self.assertEqual(summary.needs_user["reason"], "identity_mismatch")
        self.assertEqual(summary.steps[-1].halted_reason, "review_required")
        self.assertEqual(memory.unread_pending, 1)

    def test_unread_user_confirm_category_not_retried(self) -> None:
        """需用户确认（C，如视觉审核未确认）不重试，非静默停机。"""

        memory = SupervisorMemory(unread_pending=1)
        executor = _FakeExecutor([
            ExecutionResult("unread_messages", "partial", "capture_visual_not_confirmed",
                            category="C"),
        ])
        summary = run_supervisor(
            state_provider=lambda mem: self._state(mem, quota=10, cleanup=True),
            executor=executor,
            memory=memory,
            max_actions=5,
            clock=lambda: 0.0,
            sleep=lambda _: None,
        )

        self.assertEqual([request.action for request in executor.requests],
                         ["unread_messages"])
        self.assertEqual(summary.stopped_reason, "review_required")
        self.assertTrue(summary.review_required)
        self.assertEqual(summary.needs_user["category"], "C")
        self.assertEqual(memory.unread_retries, 0)

    def test_review_pending_state_stops_before_lower_priority(self) -> None:
        """存在待人工审核项时停在批次边界，不执行未读、新职位或清理。"""

        executor = _FakeExecutor([])
        state = SchedulerState(
            device_available=True, unread_pending=2,
            new_jobs_quota_remaining=10, cleanup_due=True, review_pending=1,
        )
        summary = run_supervisor(
            state_provider=lambda mem: state,
            executor=executor,
            memory=SupervisorMemory(unread_pending=1),
            max_actions=5,
            clock=lambda: 0.0,
            sleep=lambda _: None,
        )

        self.assertEqual(executor.requests, [])
        self.assertEqual(summary.stopped_reason, "review_required")
        self.assertTrue(summary.review_required)
        self.assertEqual(summary.needs_user["kind"], "review_pending")

    def test_device_disconnected_sets_needs_user(self) -> None:
        """设备断开非静默停机并给出脱敏 needs_user。"""

        executor = _FakeExecutor([
            ExecutionResult("unread_messages", "device_disconnected"),
        ])
        summary = run_supervisor(
            state_provider=lambda mem: self._state(mem),
            executor=executor,
            memory=SupervisorMemory(unread_pending=1),
            max_actions=5,
            clock=lambda: 0.0,
            sleep=lambda _: None,
        )

        self.assertEqual(summary.stopped_reason, "device_disconnected")
        self.assertEqual(summary.needs_user["category"], "device")
        self.assertEqual(summary.needs_user["kind"], "device_disconnected")

    def test_plan_next_review_pending_holds_all_priorities(self) -> None:
        """待人工审核优先于未读、新职位、清理；只读模式仍允许 cleanup dry-run。"""

        state = SchedulerState(
            device_available=True, unread_pending=3,
            new_jobs_quota_remaining=10, cleanup_due=True, review_pending=1,
        )
        decision = plan_next(state)
        self.assertEqual((decision.action, decision.reason),
                         ("idle", "review_pending"))
        self.assertEqual(plan_next(state, read_only=True).action, "cleanup")

    def test_plan_next_read_only_only_selects_cleanup(self) -> None:
        """只读模式只选 cleanup，不重新打开未读或新职位。"""

        state = SchedulerState(
            device_available=True, unread_pending=4,
            new_jobs_quota_remaining=10, cleanup_due=True,
        )
        self.assertEqual(plan_next(state, read_only=True).action, "cleanup")
        idle = plan_next(
            SchedulerState(
                device_available=True, unread_pending=4,
                new_jobs_quota_remaining=10, cleanup_due=False,
            ),
            read_only=True,
        )
        self.assertEqual(idle.action, "idle")
        self.assertEqual(idle.reason, "read_only_idle")

    def test_plan_next_skip_quarantined_actions(self) -> None:
        """被隔离的动作不再参与选择。"""

        state = SchedulerState(
            device_available=True, unread_pending=2,
            new_jobs_quota_remaining=10, cleanup_due=True,
        )
        self.assertEqual(
            plan_next(state, skip=frozenset({"unread_messages"})).action, "new_jobs"
        )
        self.assertEqual(
            plan_next(
                state,
                skip=frozenset({"unread_messages", "new_jobs", "cleanup"}),
            ).reason,
            "no_eligible_work",
        )


class AutoRunContractTests(unittest.TestCase):
    """auto run 的结果归类、夜间窗口和 CLI 命令构造合同。"""

    def test_unread_config_failed_is_user_confirm_not_unknown(self) -> None:
        """配置/前置失败归 C（可修复环境问题），不当作业务 unknown 隔离。"""

        for reason in ("preflight_failed", "profile_invalid", "database_unavailable"):
            with self.subTest(reason=reason):
                result = _classify_result(
                    "unread_messages", 2,
                    {"status": "failed", "reason": reason, "counts": {}},
                )
                self.assertEqual(result.status, "failed")
                self.assertEqual(result.category, "C")
                self.assertFalse(result.effect_may_have_occurred)
        graph_failed = _classify_result(
            "unread_messages", 1,
            {"status": "failed", "reason": "graph_execution_failed", "counts": {}},
        )
        self.assertEqual(graph_failed.status, "unknown")
        self.assertEqual(graph_failed.category, "unknown")
        self.assertTrue(graph_failed.effect_may_have_occurred)

    def test_unread_device_execution_errors_are_retryable(self) -> None:
        """真实设备底层错误码属于 A 类执行问题，可同轮有界重试。"""

        for reason in ("timeout", "adb_unavailable", "command_failed", "invalid_output"):
            with self.subTest(reason=reason):
                result = _classify_result(
                    "unread_messages", 1,
                    {"status": "paused", "reason": reason, "counts": {}},
                )
                self.assertEqual(result.status, "partial")
                self.assertEqual(result.category, "A")
                self.assertFalse(result.effect_may_have_occurred)

    def test_unread_classification_boundaries(self) -> None:
        """核对 A/B/C 边界：覆盖未证明 A、身份不一致 B、视觉未确认 C、未知默认 C。"""

        cases = (
            ("completed", "some_future_unknown_state", "completed"),
            ("partial", "list_coverage_unproven", "A"),
            ("partial", "list_scroll_no_progress", "A"),
            ("blocked", "device_busy", "A"),
            ("blocked", "some_future_unknown_state", "A"),
            ("partial", "identity_mismatch", "B"),
            ("partial", "conversation_identity_ambiguous", "B"),
            ("partial", "unread_items_pending", "B"),
            ("partial", "capture_visual_not_confirmed", "C"),
            ("partial", "preexisting_filter_scope_limited", "C"),
            ("partial", "some_future_unknown_state", "C"),
        )
        for status, reason, expected in cases:
            with self.subTest(status=status, reason=reason):
                result = _classify_result(
                    "unread_messages", 1,
                    {"status": status, "reason": reason, "counts": {}},
                )
                self.assertEqual(result.category, expected)

        self.assertEqual(classify_unread_reason(None, status="completed"), "completed")
        for status in ("partial", "failed", "blocked"):
            with self.subTest(device_status=status):
                self.assertEqual(
                    classify_unread_reason("device_offline", status=status), "device"
                )
        self.assertEqual(
            classify_unread_reason("device_unauthorized", status="blocked"), "device"
        )
        self.assertEqual(
            classify_unread_reason("anything", status="device_disconnected"), "device"
        )
        self.assertEqual(
            classify_unread_reason("list_coverage_unproven", status="unknown"), "unknown"
        )
        self.assertEqual(classify_unread_reason("device_busy", status="unknown"), "unknown")
        self.assertEqual(
            classify_unread_reason("some_future_unknown_state", status="failed"), "unknown"
        )
        self.assertEqual(
            classify_unread_reason("graph_execution_failed", status="failed"), "unknown"
        )
        self.assertEqual(classify_unread_reason("preflight_failed", status="failed"), "C")
        for category in ("device", "B", "C", "unknown"):
            with self.subTest(review_category=category):
                self.assertTrue(needs_review(category))
        for category in ("A", "completed"):
            with self.subTest(non_review_category=category):
                self.assertFalse(needs_review(category))

    def test_unread_persistent_unsupported_page_keeps_category_c_review(self) -> None:
        """启动瞬态修复后，持续到预算耗尽的 unsupported_page 仍归 C 停待审核。"""

        result = _classify_result(
            "unread_messages", 1,
            {"status": "paused", "reason": "unsupported_page", "counts": {}},
        )
        self.assertEqual(result.status, "partial")
        self.assertEqual(result.reason, "unsupported_page")
        self.assertEqual(result.category, "C")
        self.assertFalse(result.effect_may_have_occurred)

        memory = SupervisorMemory(unread_pending=1)
        executor = _FakeExecutor([
            ExecutionResult("unread_messages", "partial", "unsupported_page",
                            category="C"),
        ])
        state = SchedulerState(
            device_available=True, unread_pending=1,
            new_jobs_quota_remaining=10, cleanup_due=True,
        )
        summary = run_supervisor(
            state_provider=lambda mem: state,
            executor=executor,
            memory=memory,
            max_actions=5,
            clock=lambda: 0.0,
            sleep=lambda _: None,
        )
        self.assertEqual([request.action for request in executor.requests],
                         ["unread_messages"])
        self.assertEqual(summary.stopped_reason, "review_required")
        self.assertTrue(summary.review_required)
        self.assertEqual(summary.needs_user["category"], "C")
        self.assertEqual(summary.needs_user["reason"], "unsupported_page")
        self.assertEqual(memory.unread_retries, 0)

    def test_unread_unknown_count_halts(self) -> None:
        """未读 counts 中任一 *_unknown 大于 0 视为可能副作用。"""

        result = _classify_result(
            "unread_messages", 0,
            {"status": "partial", "counts": {"wechat_unknown": 1}},
        )
        self.assertEqual(result.status, "unknown")
        self.assertTrue(result.effect_may_have_occurred)

    def test_unread_coverage_unproven_partial_is_non_effect_partial(self) -> None:
        """列表覆盖未证明的 partial 不隔离为 unknown，保留原因供调度层续跑/停机。"""

        result = _classify_result(
            "unread_messages", 0,
            {"status": "partial", "reason": "list_coverage_unproven", "counts": {}},
        )
        self.assertEqual(result.status, "partial")
        self.assertEqual(result.reason, "list_coverage_unproven")
        self.assertFalse(result.effect_may_have_occurred)

    def test_unread_budget_pause_is_resumable_partial(self) -> None:
        """仅时间预算耗尽的暂停归为可续跑 partial；带 unknown 计数仍隔离。"""

        result = _classify_result(
            "unread_messages", 1,
            {"status": "paused", "reason": "unread_budget_exhausted", "counts": {}},
        )
        self.assertEqual(result.status, "partial")
        self.assertEqual(result.reason, "unread_budget_exhausted")
        self.assertFalse(result.effect_may_have_occurred)
        unknown = _classify_result(
            "unread_messages", 1,
            {"status": "paused", "reason": "unread_budget_exhausted",
             "counts": {"resume_unknown": 1}},
        )
        self.assertEqual(unknown.status, "unknown")
        self.assertTrue(unknown.effect_may_have_occurred)
        pending_action = _classify_result(
            "unread_messages", 1,
            {"status": "paused", "reason": "unread_budget_exhausted",
             "counts": {}, "action_counts": {"pending": 1}},
        )
        self.assertEqual(pending_action.status, "unknown")
        self.assertTrue(pending_action.effect_may_have_occurred)

    def test_new_jobs_daily_limit_is_success(self) -> None:
        """新职位日限跳过不是 unknown。"""

        result = _classify_result(
            "new_jobs", 0, {"status": "skipped", "reason": "daily_limit_reached"}
        )
        self.assertEqual(result.status, "skipped")
        self.assertFalse(result.effect_may_have_occurred)

    def test_device_busy_is_blocked_not_unknown(self) -> None:
        """设备忙是可恢复状态，不隔离为业务 unknown。"""

        result = _classify_result(
            "cleanup", 1, {"status": "blocked", "reason": "device_busy"}
        )
        self.assertEqual(result.status, "blocked")
        self.assertFalse(result.effect_may_have_occurred)

    def test_device_disconnected_reason_stops(self) -> None:
        """设备掉线原因映射为 device_disconnected。"""

        result = _classify_result(
            "new_jobs", 1, {"status": "skipped", "reason": "device_disconnected"}
        )
        self.assertEqual(result.status, "device_disconnected")
        self.assertFalse(result.effect_may_have_occurred)

    def test_cleanup_unknown_count_halts(self) -> None:
        """清理删除 unknown 大于 0 立即隔离。"""

        result = _classify_result(
            "cleanup", 1, {"status": "failed", "unknown": 1}
        )
        self.assertEqual(result.status, "unknown")
        self.assertTrue(result.effect_may_have_occurred)

    def test_clean_paused_results_are_partial_not_unknown(self) -> None:
        """无未知计数的 paused/stopped 安全停手归 partial，不隔离。"""

        unread = _classify_result(
            "unread_messages", 1,
            {"status": "paused", "reason": "identity_mismatch", "counts": {}},
        )
        self.assertEqual(unread.status, "partial")
        self.assertFalse(unread.effect_may_have_occurred)
        new_jobs = _classify_result(
            "new_jobs", 1,
            {"status": "paused", "reason": "timeout", "effect_may_have_occurred": False},
        )
        self.assertEqual(new_jobs.status, "partial")
        self.assertFalse(new_jobs.effect_may_have_occurred)
        cleanup = _classify_result(
            "cleanup", 1,
            {"status": "stopped", "reason": "stop_requested", "unknown": 0, "audit_failed": 0},
        )
        self.assertEqual(cleanup.status, "partial")
        self.assertFalse(cleanup.effect_may_have_occurred)

    def test_paused_with_unknown_effect_still_halts(self) -> None:
        """新职位 paused 带副作用标记或缺标记时保守隔离；清理 stopped 带 unknown 亦然。"""

        effect = _classify_result(
            "new_jobs", 1,
            {"status": "paused", "reason": "timeout", "effect_may_have_occurred": True},
        )
        self.assertEqual(effect.status, "unknown")
        self.assertTrue(effect.effect_may_have_occurred)
        unmarked = _classify_result(
            "new_jobs", 1, {"status": "paused", "reason": "timeout"}
        )
        self.assertEqual(unmarked.status, "unknown")
        cleanup = _classify_result(
            "cleanup", 1,
            {"status": "stopped", "reason": "timeout", "unknown": 1, "audit_failed": 0},
        )
        self.assertEqual(cleanup.status, "unknown")
        self.assertTrue(cleanup.effect_may_have_occurred)

    def test_night_window_crosses_midnight(self) -> None:
        """22:00-08:00 跨午夜判断。"""

        self.assertTrue(_is_night(dt_time(23, 0), dt_time(22, 0), dt_time(8, 0)))
        self.assertTrue(_is_night(dt_time(7, 0), dt_time(22, 0), dt_time(8, 0)))
        self.assertFalse(_is_night(dt_time(12, 0), dt_time(22, 0), dt_time(8, 0)))

    def test_night_only_disables_new_jobs(self) -> None:
        """夜间只停新职位额度，未读与清理保持可用。"""

        state = SchedulerState(
            device_available=True, unread_pending=3,
            new_jobs_quota_remaining=5, cleanup_due=True,
        )
        night = _night_state(state, dt_time(23, 0), dt_time(22, 0), dt_time(8, 0))
        self.assertEqual(night.unread_pending, 3)
        self.assertEqual(night.new_jobs_quota_remaining, 0)
        self.assertTrue(night.cleanup_due)
        day = _night_state(state, dt_time(12, 0), dt_time(22, 0), dt_time(8, 0))
        self.assertEqual(day.unread_pending, 3)
        self.assertEqual(day.new_jobs_quota_remaining, 5)

    def test_cli_executor_builds_explicit_commands(self) -> None:
        """执行器显式传授权开关，清理区分 dry-run/delete。"""

        executor = _CliExecutor(
            serial="SERIAL", db_path=Path("data/job_agent.sqlite3"),
            timeout_s=60,
        )
        unread = executor._command(ExecutionRequest("unread_messages"))
        self.assertIn("unread-messages", unread)
        self.assertIn("--authorize-replies", unread)
        self.assertIn("--authorize-delete-rejected", unread)
        self.assertEqual(unread[unread.index("--max-seconds") + 1], "0")
        self.assertNotIn("--db", unread)
        self.assertIn("--dry-run", executor._command(
            ExecutionRequest("cleanup", dry_run=True)
        ))
        self.assertIn("--delete", executor._command(
            ExecutionRequest("cleanup", dry_run=False)
        ))

    def test_cli_executor_unread_has_no_hard_timeout(self) -> None:
        """未读最高优先级：命令显式不限时且子进程不设硬超时。"""

        calls: list[tuple[list[str], float | None]] = []

        def runner(command, timeout_s):
            calls.append((command, timeout_s))
            return SimpleNamespace(
                returncode=0, stdout='{"status":"completed","reason":null}\n',
                stderr="",
            )

        executor = _CliExecutor(
            serial="SERIAL", db_path=Path("data/job_agent.sqlite3"),
            timeout_s=600, runner=runner,
        )
        result = executor.run(ExecutionRequest("unread_messages"))

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.category, "completed")
        command, timeout_s = calls[0]
        self.assertEqual(command[command.index("--max-seconds") + 1], "0")
        self.assertIsNone(timeout_s)

    def test_unlimited_run_context_never_exhausts(self) -> None:
        """未读无总时效时剩余预算返回无限；有限预算保持原计算。"""

        unlimited = RunContext(connection=None, operation_id="op", max_seconds=None)
        finite = RunContext(connection=None, operation_id="op", max_seconds=30)
        self.assertEqual(unlimited.remaining_seconds(), float("inf"))
        self.assertGreater(finite.remaining_seconds(), 0.0)

    def test_cli_executor_parses_last_json_line(self) -> None:
        """执行器取最后一条 JSON 并归类结果。"""

        calls: list[list[str]] = []

        def runner(command, timeout_s):
            calls.append(command)
            return SimpleNamespace(
                returncode=0,
                stdout='noise\n{"status":"completed","reason":null}\n',
                stderr="",
            )

        executor = _CliExecutor(
            serial="SERIAL", db_path=Path("data/job_agent.sqlite3"),
            timeout_s=60, runner=runner,
        )
        result = executor.run(ExecutionRequest("new_jobs"))
        self.assertEqual(result.status, "completed")
        self.assertEqual(len(calls), 1)

    def test_cli_executor_illegal_utf8_is_unknown_without_raising(self) -> None:
        """子进程输出非法 UTF-8 时以稳定 unknown 收敛，不逸出 supervisor。"""

        executor = _CliExecutor(
            serial="SERIAL", db_path=Path("synthetic.sqlite3"), timeout_s=60,
            runner=lambda command, timeout_s: SimpleNamespace(
                returncode=0, stdout=b'{"status":"completed"}\xff', stderr=b"",
            ),
        )
        result = executor.run(ExecutionRequest("new_jobs"))
        self.assertEqual((result.status, result.reason, result.effect_may_have_occurred),
                         ("unknown", "unparsable_output", True))

        reconciled = executor.reconcile_unknowns()
        self.assertEqual(reconciled, {
            "status": "unknown", "reason": "unparsable_output", "counts": {}, "remaining": None,
        })

    def test_cli_executor_reconciles_unknowns_without_total_timeout(self) -> None:
        """未读前收敛同样无总时效：传 0 且子进程无硬超时，并只返回脱敏摘要。"""

        calls: list[tuple[list[str], float | None]] = []

        def runner(command, timeout_s):
            calls.append((command, timeout_s))
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps({
                    "status": "completed", "reason": None,
                    "counts": {"selected": 2, "reconciled_performed": 1,
                               "reconciled_not_performed": 1},
                    "results": [
                        {"status": "reconciled_performed"},
                        {"status": "reconciled_not_performed"},
                    ],
                }) + "\n",
                stderr="",
            )

        executor = _CliExecutor(
            serial="SERIAL", db_path=Path("data/job_agent.sqlite3"),
            timeout_s=600, runner=runner,
        )
        result = executor.reconcile_unknowns()
        command, timeout_s = calls[0]

        self.assertEqual(command[:5], [
            sys.executable, "-m", "cli", "inbox", "reconcile",
        ])
        self.assertIn("--all", command)
        self.assertIn("--serial", command)
        self.assertIn("SERIAL", command)
        self.assertEqual(command[command.index("--max-seconds") + 1], "0")
        self.assertIsNone(timeout_s)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["remaining"], 0)
        self.assertEqual(result["counts"]["selected"], 2)

    def test_unknown_preflight_only_runs_for_unread_resume_reconcile(self) -> None:
        """顶部入口 reconcile 待办（含 unread_wechat_entry）都会触发自动只读收敛。"""

        conn = MagicMock()
        with patch("cli.commands.auto._readonly_conn", return_value=conn):
            with patch("cli.commands.auto.list_inbox_items", return_value=[
                {"status": "needs_review", "unknown_action_type": "unread_resume"},
                {"status": "reconcile", "unknown_action_type": "unread_reply_send"},
            ]):
                self.assertFalse(_has_unread_resume_reconcile(Path("synthetic.sqlite3")))
            with patch("cli.commands.auto.list_inbox_items", return_value=[
                {"status": "reconcile", "unknown_action_type": "unread_resume"},
            ]):
                self.assertTrue(_has_unread_resume_reconcile(Path("synthetic.sqlite3")))
            with patch("cli.commands.auto.list_inbox_items", return_value=[
                {"status": "reconcile", "unknown_action_type": "unread_wechat_entry"},
            ]):
                self.assertTrue(_has_unread_resume_reconcile(Path("synthetic.sqlite3")))
        self.assertEqual(conn.close.call_count, 3)

    def test_cli_executor_reconcile_reply_unknowns_command_and_summary(self) -> None:
        """自动人工回复收敛命令传 --all/--auto-verify-sent/0 且无硬超时，并统计未收敛项。"""

        calls: list[tuple[list[str], float | None]] = []
        payloads = [
            {
                "status": "auto_verified_sent", "reason": None,
                "counts": {"selected": 1, "auto_verified_sent": 1},
                "results": [{"status": "auto_verified_sent"}],
            },
            {
                "status": "failed", "reason": "budget_exhausted",
                "counts": {"selected": 1, "auto_verified_sent": 1},
                "results": [
                    {"status": "auto_verified_sent"},
                    {"status": "blocked", "reason": "outbound_delivery_unconfirmed"},
                    {"status": "unverified", "reason": "budget_exhausted"},
                ],
            },
        ]

        def runner(command, timeout_s):
            calls.append((command, timeout_s))
            return SimpleNamespace(
                returncode=0, stdout=json.dumps(payloads[len(calls) - 1]) + "\n",
                stderr="",
            )

        executor = _CliExecutor(
            serial="SERIAL", db_path=Path("data/job_agent.sqlite3"),
            timeout_s=600, runner=runner,
        )
        result = executor.reconcile_reply_unknowns()
        command, timeout_s = calls[0]
        self.assertEqual(command[:5], [
            sys.executable, "-m", "cli", "inbox", "reconcile-reply",
        ])
        for flag in ("--all", "--auto-verify-sent", "--serial"):
            self.assertIn(flag, command)
        self.assertIn("SERIAL", command)
        self.assertEqual(command[command.index("--max-seconds") + 1], "0")
        self.assertIsNone(timeout_s)
        self.assertEqual(result["status"], "auto_verified_sent")
        self.assertEqual(result["remaining"], 0)
        self.assertEqual(result["counts"]["auto_verified_sent"], 1)

        failed = executor.reconcile_reply_unknowns()
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["remaining"], 2)

    def test_has_unknown_manual_replies_detection_and_bad_db(self) -> None:
        """只读检测 unknown 人工回复预占；空结果或坏库不抛错。"""

        conn = MagicMock()
        with patch.object(auto_module, "_readonly_conn", return_value=conn), \
                patch.object(
                    auto_module, "unknown_hr_followup_reply_targets",
                    return_value=[{"decision_id": 1}],
                ):
            self.assertTrue(auto_module._has_unknown_manual_replies(Path("synthetic.sqlite3")))
        with patch.object(auto_module, "_readonly_conn", return_value=conn), \
                patch.object(
                    auto_module, "unknown_hr_followup_reply_targets",
                    return_value=[],
                ):
            self.assertFalse(auto_module._has_unknown_manual_replies(Path("synthetic.sqlite3")))
        with patch.object(
            auto_module, "_readonly_conn", side_effect=FileNotFoundError("synthetic"),
        ):
            self.assertFalse(auto_module._has_unknown_manual_replies(Path("missing.sqlite3")))

    def test_auto_run_reply_unknown_preflight_runs_and_never_blocks_supervisor(self) -> None:
        """自动 run 先尝试自动只读收敛 unknown 人工回复；成功或失败均不阻塞 supervisor。"""

        for outcome, expected_remaining in (
            (
                {
                    "status": "auto_verified_sent", "reason": None,
                    "counts": {"selected": 1, "auto_verified_sent": 1},
                    "remaining": 0,
                },
                0,
            ),
            (
                {
                    "status": "failed", "reason": "outbound_delivery_unconfirmed",
                    "counts": {"selected": 1, "auto_verified_sent": 0},
                    "remaining": 1,
                },
                1,
            ),
        ):
            with self.subTest(output=outcome["status"]):
                calls: list[str] = []
                emitted: dict = {}

                class _FakeExecutor:
                    def __init__(self, **kwargs):
                        """接受与真实执行器相同的构造参数。"""

                    def reconcile_unknowns(self):
                        """无顶部入口 unknown 时不被调用。"""

                        raise AssertionError("top-entry reconcile should be skipped")

                    def reconcile_reply_unknowns(self):
                        """记录自动人工回复预检被调用并返回给定脱敏摘要。"""

                        calls.append("reply_reconcile")
                        return dict(outcome)

                summary = SupervisorSummary((), "max_actions", frozenset(), frozenset(), False)
                args = SimpleNamespace(
                    serial="SERIAL", max_actions=1, max_idle_waits=0,
                    workflow_timeout_s=60, unread_refresh_s=900,
                    night_start="22:00", night_end="08:00", dry_run=False,
                )
                with tempfile.TemporaryDirectory() as directory:
                    db_path = Path(directory) / "auto.sqlite3"
                    db_path.write_bytes(b"")
                    settings = SimpleNamespace(
                        db_path=str(db_path), trace_log_dir=str(Path(directory) / "logs"),
                        daily_job_limit=10, job_cooldown_minutes=30,
                    )

                    def supervisor(**kwargs):
                        """记录 supervisor 仍被启动。"""

                        calls.append("supervisor")
                        return summary

                    with patch.object(auto_module, "_CliExecutor", _FakeExecutor), \
                            patch.object(auto_module, "load_settings", return_value=settings), \
                            patch.object(
                                auto_module, "_has_unread_resume_reconcile", return_value=False,
                            ), \
                            patch.object(
                                auto_module, "_has_unknown_manual_replies", return_value=True,
                            ), \
                            patch.object(auto_module, "run_supervisor", side_effect=supervisor), \
                            patch.object(
                                auto_module, "emit_json",
                                side_effect=lambda payload, code:
                                emitted.update(payload=payload, code=code) or code,
                            ):
                        code = _run_command(args)

                self.assertEqual(calls, ["reply_reconcile", "supervisor"])
                self.assertEqual(code, 0)
                self.assertEqual(emitted["payload"]["status"], "completed")
                self.assertTrue(emitted["payload"]["reply_unknown_preflight"]["ran"])
                self.assertEqual(
                    emitted["payload"]["reply_unknown_preflight"]["remaining"],
                    expected_remaining,
                )
                self.assertEqual(
                    emitted["payload"]["unknown_preflight"]["reason"],
                    "no_reconcile_targets",
                )

    def test_auto_run_reply_preflight_real_action_path_converges_without_mock_verify_or_executor(self) -> None:
        """auto run 回复预检经真实 _CliExecutor+CLI+BossActions+合成设备收敛。"""

        from hashlib import sha256
        from io import StringIO

        from cli.main import main as cli_main
        from config.settings import Settings
        from database.models import HRConversation, HRMessage, OperationRecord
        from database.queries import insert_model, transaction
        from tests.support.fakes import SnapshotDevice
        from tests.test_cli.test_inbox_reply import _auto_reply_chat_xml
        from workflows import records

        reply_text = "合成的 auto run 预检真实动作路径回复"
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "auto-preflight-real.sqlite3"
            trace_dir = Path(directory) / "logs"
            trace_dir.mkdir(parents=True, exist_ok=True)
            now = "2026-12-20T10:00:00+08:00"
            key = "conv-auto-preflight-real"
            message_key = f"{key}:message-in"
            connection = initialized_db(db_path)
            with transaction(connection):
                insert_model(connection, OperationRecord(
                    operation_id="op-auto-preflight-origin", platform="boss",
                    workflow_id="unread_hr", started_at=now,
                ))
                insert_model(connection, HRConversation(
                    conversation_key=key, platform="boss", contact_name="合成联系人",
                    company="合成公司", position="合成职位",
                ))
                insert_model(connection, HRMessage(
                    message_key=message_key, conversation_key=key, platform="boss",
                    direction="inbound", message_type="text", content="合成问题",
                    classification="unread_hr_evidence_v1", observed_at=now,
                ))
            ctx = RunContext(connection, "op-auto-preflight-origin", 90)
            followup_id, created = records.save_hr_followup(ctx, message_key, {
                "message_key": message_key, "original_question": "合成问题",
                "evidence": [{"message_key": message_key}], "intent": "uncertain",
                "sub_intents": [], "reason_codes": ["other_review_required"],
                "missing_fact_keys": [], "suggested_reply": reply_text,
            })
            self.assertTrue(created)
            decision_id, reserved = records.reserve_hr_followup_reply(
                ctx, message_key, followup_id,
                reply_sha256=sha256(reply_text.encode("utf-8")).hexdigest(),
            )
            self.assertTrue(reserved)
            self.assertTrue(records.record_hr_followup_reply_result(
                ctx, decision_id, "unknown",
            ))
            connection.close()

            settings = Settings(
                db_path=str(db_path), trace_log_dir=str(trace_dir),
                daily_job_limit=10, job_cooldown_minutes=30,
            )
            hold = MagicMock()
            devices: list[SnapshotDevice] = []

            def device_factory(serial, *, config, trace):
                """为 CLI 构造真实 BossActions 所用的合成聊天设备。"""

                device = SnapshotDevice(
                    trace, [_auto_reply_chat_xml(reply_text)],
                    device_alias="auto-preflight-real",
                )
                device.serial = serial
                device.activity = ".ChatRoomActivity"
                device.advance_on_swipe = False
                devices.append(device)
                return device

            commands: list[tuple[list[str], float | None]] = []

            def runner(command, timeout_s):
                """在当前进程运行真实 CLI 命令，仅替换设置与设备构造来源。"""

                commands.append((list(command), timeout_s))
                out = StringIO()
                with patch("cli.main.load_settings", return_value=settings), \
                        patch("workflows.records.acquire_device_hold", return_value=hold), \
                        patch("actions.device.AndroidAdbDevice", side_effect=device_factory), \
                        patch("sys.stdout", out):
                    code = cli_main(command[3:])
                return SimpleNamespace(
                    returncode=code,
                    stdout=out.getvalue().encode("utf-8"), stderr=b"",
                )

            real_executor = auto_module._CliExecutor

            def executor_factory(*, serial, db_path, timeout_s):
                """返回真实 _CliExecutor，仅注入同进程 runner 避免真实子进程/设备。"""

                return real_executor(
                    serial=serial, db_path=db_path, timeout_s=timeout_s, runner=runner,
                )

            summary = SupervisorSummary((), "max_actions", frozenset(), frozenset(), False)
            args = SimpleNamespace(
                serial="synthetic-serial", max_actions=1, max_idle_waits=0,
                workflow_timeout_s=60, unread_refresh_s=900,
                night_start="22:00", night_end="08:00", dry_run=False,
            )
            emitted: dict = {}
            with patch.object(auto_module, "_CliExecutor", side_effect=executor_factory), \
                    patch.object(auto_module, "load_settings", return_value=settings), \
                    patch.object(auto_module, "run_supervisor", return_value=summary), \
                    patch.object(
                        auto_module, "emit_json",
                        side_effect=lambda payload, code:
                        emitted.update(payload=payload, code=code) or code,
                    ):
                code = _run_command(args)

            self.assertEqual(code, 0, emitted)
            payload = emitted["payload"]
            self.assertTrue(payload["reply_unknown_preflight"]["ran"])
            self.assertEqual(
                payload["reply_unknown_preflight"]["status"], "auto_verified_sent",
            )
            self.assertEqual(
                payload["reply_unknown_preflight"]["counts"].get("auto_verified_sent"), 1,
            )
            self.assertEqual(payload["reply_unknown_preflight"]["remaining"], 0)
            self.assertEqual(len(commands), 1)
            command, hard_timeout = commands[0]
            self.assertEqual(command[:5], [
                sys.executable, "-m", "cli", "inbox", "reconcile-reply",
            ])
            for flag in ("--all", "--auto-verify-sent", "--serial"):
                self.assertIn(flag, command)
            self.assertEqual(command[command.index("--max-seconds") + 1], "0")
            self.assertIsNone(hard_timeout)
            self.assertEqual(len(devices), 1)
            self.assertFalse(any(call[0] == "tap" for call in devices[0].calls))
            connection = open_db(db_path)
            try:
                row = connection.execute(
                    "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
                    (decision_id,),
                ).fetchone()
                self.assertEqual(row["action_result"], "performed")
                confirmed = json.loads(row["decision_value"])
                self.assertEqual(confirmed["resolution"], "auto_verified_sent")
                self.assertEqual(confirmed["sent_verification_source"], "auto_readonly")
                self.assertEqual(connection.execute(
                    "SELECT action_result FROM workflow_decisions WHERE id = ?",
                    (followup_id,),
                ).fetchone()["action_result"], "answered")
            finally:
                connection.close()

    def test_auto_run_reconciles_unknowns_before_starting_supervisor(self) -> None:
        """auto run 先只读收敛 unknown，再启动 supervisor，并把摘要写入结果。"""

        calls: list[str] = []
        emitted: dict = {}

        class _FakeExecutor:
            def __init__(self, **kwargs):
                """接受与真实执行器相同的构造参数。"""

            def reconcile_unknowns(self):
                """记录预收敛被调用，返回脱敏摘要。"""

                calls.append("reconcile")
                return {
                    "status": "completed", "reason": None,
                    "counts": {"selected": 1, "reconciled_performed": 1},
                    "remaining": 0,
                }

        summary = SupervisorSummary((), "max_actions", frozenset(), frozenset(), False)
        args = SimpleNamespace(
            serial="SERIAL", max_actions=1, max_idle_waits=0,
            workflow_timeout_s=60, unread_refresh_s=900,
            night_start="22:00", night_end="08:00", dry_run=False,
        )
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "auto.sqlite3"
            db_path.write_bytes(b"")
            settings = SimpleNamespace(
                db_path=str(db_path), trace_log_dir=str(Path(directory) / "logs"),
                daily_job_limit=10, job_cooldown_minutes=30,
            )

            def supervisor(**kwargs):
                """记录 supervisor 在预收敛之后启动。"""

                calls.append("supervisor")
                return summary

            with patch.object(auto_module, "_CliExecutor", _FakeExecutor), \
                    patch.object(auto_module, "load_settings", return_value=settings), \
                    patch.object(auto_module, "_has_unread_resume_reconcile", return_value=True), \
                    patch.object(auto_module, "run_supervisor", side_effect=supervisor), \
                    patch.object(auto_module, "emit_json",
                                 side_effect=lambda payload, code:
                                 emitted.update(payload=payload, code=code) or code):
                code = _run_command(args)

        self.assertEqual(calls, ["reconcile", "supervisor"])
        self.assertEqual(code, 0)
        self.assertEqual(emitted["payload"]["unknown_preflight"]["ran"], True)
        self.assertEqual(emitted["payload"]["unknown_preflight"]["remaining"], 0)
        self.assertEqual(emitted["payload"]["status"], "completed")

    def test_auto_run_unread_incomplete_is_halted_and_journaled(self) -> None:
        """未读未完成停机不以 completed 伪报，JSON 与 journal 保留脱敏审计。"""

        emitted: dict = {}
        summary = SupervisorSummary(
            (), "unread_incomplete", frozenset(), frozenset(), False,
            unread_incomplete=True, unread_retries=3,
        )
        args = SimpleNamespace(
            serial="SERIAL", max_actions=5, max_idle_waits=2,
            workflow_timeout_s=60, unread_refresh_s=900,
            night_start="22:00", night_end="08:00", dry_run=False,
        )
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "auto.sqlite3"
            db_path.write_bytes(b"")
            log_dir = Path(directory) / "logs"
            settings = SimpleNamespace(
                db_path=str(db_path), trace_log_dir=str(log_dir),
                daily_job_limit=10, job_cooldown_minutes=30,
            )
            with patch.object(auto_module, "load_settings", return_value=settings), \
                    patch.object(auto_module, "_has_unread_resume_reconcile", return_value=False), \
                    patch.object(auto_module, "run_supervisor", return_value=summary), \
                    patch.object(auto_module, "emit_json",
                                 side_effect=lambda payload, code:
                                 emitted.update(payload=payload, code=code) or code):
                code = _run_command(args)
            journals = list(log_dir.glob("auto-supervisor-*.jsonl"))
            journal_lines = [
                json.loads(line)
                for path in journals
                for line in path.read_text(encoding="utf-8").splitlines()
            ]

        self.assertEqual(code, 1)
        self.assertEqual(emitted["payload"]["status"], "halted")
        self.assertEqual(emitted["payload"]["stopped_reason"], "unread_incomplete")
        self.assertTrue(emitted["payload"]["unread_incomplete"])
        self.assertEqual(emitted["payload"]["unread_retries"], 3)
        self.assertTrue(emitted["payload"]["journal_written"])
        self.assertEqual(len(journal_lines), 1)
        self.assertEqual(journal_lines[0]["status"], "halted")
        self.assertEqual(journal_lines[0]["stopped_reason"], "unread_incomplete")
        self.assertTrue(journal_lines[0]["unread_incomplete"])
        self.assertEqual(journal_lines[0]["unread_retries"], 3)
        self.assertEqual(emitted["payload"]["needs_user"]["category"], "A")
        self.assertEqual(emitted["payload"]["needs_user"]["kind"], "retry_exhausted")
        self.assertTrue(emitted["payload"]["review_required"])
        self.assertEqual(journal_lines[0]["needs_user"]["kind"], "retry_exhausted")

    def test_auto_run_review_required_persists_pending_once(self) -> None:
        """B/C 非静默停机写持久待审核项、输出 needs_user/review_ids 且重复运行幂等。"""

        summary = SupervisorSummary(
            (), "review_required", frozenset(), frozenset(), False,
            needs_user={"category": "B", "kind": "review_required",
                        "reason": "identity_mismatch"},
            review_required=True,
        )
        args = SimpleNamespace(
            serial="SERIAL", max_actions=5, max_idle_waits=2,
            workflow_timeout_s=60, unread_refresh_s=900,
            night_start="22:00", night_end="08:00", dry_run=False,
        )
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "auto.sqlite3"
            _make_db(db_path)
            log_dir = Path(directory) / "logs"
            settings = SimpleNamespace(
                db_path=str(db_path), trace_log_dir=str(log_dir),
                daily_job_limit=10, job_cooldown_minutes=30,
            )
            emitted: list[dict] = []
            with patch.object(auto_module, "load_settings", return_value=settings), \
                    patch.object(auto_module, "_has_unread_resume_reconcile", return_value=False), \
                    patch.object(auto_module, "run_supervisor", return_value=summary), \
                    patch.object(auto_module, "emit_json",
                                 side_effect=lambda payload, code:
                                 emitted.append({"payload": payload, "code": code}) or code):
                first_code = _run_command(args)
                second_code = _run_command(args)
            conn = open_db(db_path, initialize=False, create=False)
            try:
                rows = conn.execute(
                    "SELECT id, action_result, decision_value FROM workflow_decisions"
                    " WHERE decision_type = 'unread_review'"
                ).fetchall()
            finally:
                conn.close()
            journal = sorted(log_dir.glob("auto-supervisor-*.jsonl"))[-1]
            journal_text = journal.read_text(encoding="utf-8")

        self.assertEqual(first_code, 1)
        self.assertEqual(second_code, 1)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["action_result"], "pending")
        first = emitted[0]["payload"]
        self.assertEqual(first["status"], "halted")
        self.assertEqual(first["stopped_reason"], "review_required")
        self.assertTrue(first["review_required"])
        self.assertTrue(first["needs_user"]["required"])
        self.assertEqual(first["needs_user"]["category"], "B")
        self.assertIn("inbox_dismiss_review", first["needs_user"]["options"])
        self.assertEqual(first["pending_review_count"], 1)
        self.assertEqual(first["needs_user"]["review_ids"], ["review:" + str(rows[0]["id"])])
        self.assertEqual(emitted[1]["payload"]["pending_review_count"], 1)
        self.assertEqual(emitted[1]["payload"]["needs_user"]["review_ids"],
                         first["needs_user"]["review_ids"])
        self.assertNotIn("data/", journal_text)
        self.assertIn('"review_required": true', journal_text)

    def test_auto_run_review_timestamps_stay_local_iso_across_rounds(self) -> None:
        """旧默认值库上多轮运行级审核操作仍显式写本地 ISO，schema 校验不混格式。"""

        first_summary = SupervisorSummary(
            (), "review_required", frozenset(), frozenset(), False,
            needs_user={"category": "B", "kind": "review_required",
                        "reason": "identity_mismatch"},
            review_required=True,
        )
        second_summary = SupervisorSummary(
            (), "unknown_quarantine", frozenset({"unread_messages"}), frozenset(), True,
            needs_user={"category": "unknown", "kind": "unknown_quarantine",
                        "reason": "unread_messages_unknown"},
        )
        args = SimpleNamespace(
            serial="SERIAL", max_actions=5, max_idle_waits=2,
            workflow_timeout_s=60, unread_refresh_s=900,
            night_start="22:00", night_end="08:00", dry_run=False,
        )
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "auto.sqlite3"
            _make_legacy_operation_timestamp_default_db(db_path)
            existing = "2026-12-24T10:00:00+08:00"
            conn = open_db(db_path, initialize=False, create=False)
            try:
                conn.execute(
                    "INSERT INTO operation_records(operation_id, platform, workflow_id,"
                    " started_at, ended_at, final_status, final_reason, created_at)"
                    " VALUES (?,?,?,?,?,?,?,?)",
                    ("op-existing", "boss", "unread_hr", existing, existing,
                     "completed", "existing", existing),
                )
                conn.commit()
            finally:
                conn.close()
            log_dir = Path(directory) / "logs"
            settings = SimpleNamespace(
                db_path=str(db_path), trace_log_dir=str(log_dir),
                daily_job_limit=10, job_cooldown_minutes=30,
            )
            emitted: list[dict] = []
            with patch.object(auto_module, "load_settings", return_value=settings), \
                    patch.object(auto_module, "_has_unread_resume_reconcile", return_value=False), \
                    patch.object(auto_module, "run_supervisor",
                                 side_effect=[first_summary, first_summary, second_summary]), \
                    patch.object(auto_module, "emit_json",
                                 side_effect=lambda payload, code:
                                 emitted.append({"payload": payload, "code": code}) or code):
                codes = [_run_command(args) for _ in range(3)]
            conn = open_db(db_path, initialize=False, create=False)
            try:
                operations = conn.execute(
                    "SELECT operation_id, workflow_id, started_at, ended_at, final_status,"
                    " final_reason, created_at FROM operation_records ORDER BY rowid"
                ).fetchall()
                decisions = conn.execute(
                    "SELECT operation_id, decision_value, created_at, updated_at"
                    " FROM workflow_decisions WHERE decision_type = 'unread_review'"
                    " ORDER BY id"
                ).fetchall()
            finally:
                conn.close()
            report = validate_schema_report(db_path)

        self.assertEqual(codes, [1, 1, 1])
        self.assertTrue(all(item["payload"]["status"] == "halted" for item in emitted))
        self.assertEqual(len(operations), 3)
        self.assertEqual(operations[0]["operation_id"], "op-existing")
        self.assertEqual(operations[0]["created_at"], existing)
        timestamp = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$"
        review_ops = operations[1:]
        self.assertEqual(len(review_ops), 2)
        for row in review_ops:
            self.assertEqual(row["workflow_id"], "auto_supervisor")
            self.assertEqual(row["final_status"], "completed")
            self.assertEqual(row["final_reason"], "review_recorded")
            self.assertEqual(row["started_at"], row["ended_at"])
            self.assertEqual(row["started_at"], row["created_at"])
            for key in ("started_at", "ended_at", "created_at"):
                self.assertRegex(row[key], timestamp)
        self.assertEqual(len(decisions), 2)
        self.assertEqual(len({row["operation_id"] for row in decisions}), 2)
        for row in decisions:
            self.assertRegex(row["created_at"], timestamp)
            self.assertRegex(row["updated_at"], timestamp)
            self.assertEqual(json.loads(row["decision_value"])["created_at"], row["created_at"])
        self.assertTrue(report["valid"], report["reason_codes"])
        self.assertNotIn("timestamp_format_mixed", report["reason_codes"])
        for column in ("started_at", "ended_at", "created_at"):
            formats = report["timestamp_formats"][f"operation_records.{column}"]
            self.assertEqual(formats["legacy_space_count"], 0)
            self.assertEqual(formats["local_iso_0800_count"], 3)


class _FakeExecutor:
    """按顺序返回预设结果的假执行器。"""

    def __init__(self, results: list[ExecutionResult]) -> None:
        self.results = list(results)
        self.requests: list[ExecutionRequest] = []

    def run(self, request: ExecutionRequest) -> ExecutionResult:
        """记录请求并返回下一条预设结果。"""

        self.requests.append(request)
        return self.results.pop(0)


if __name__ == "__main__":
    unittest.main()
