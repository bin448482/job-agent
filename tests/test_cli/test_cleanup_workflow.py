"""消息清理只读扫描与清理命令单元测试。"""

import argparse
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import StringIO
from unittest.mock import patch
from actions.boss.messages import ConversationKind, ConversationRef, ConversationSummary
from cli.commands.workflow import workflow_command
from config.settings import Settings
from workflows.boss.message_cleanup import SHANGHAI, ConversationTime, classify_cleanup_candidate, cleanup_cutoff, cleanup_identity, is_cleanup_eligible, parse_conversation_time, run_message_cleanup
from tests.test_cli._cleanup_helpers import _FakeCleanupActions, _list


class TestMessageCleanupWorkflow(unittest.TestCase):
    """消息清理时间、身份和候选的离线合同测试。"""

    NOW = datetime(2026, 12, 8, 12, 34, 56, tzinfo=SHANGHAI)
    CUTOFF = datetime(2026, 12, 1, 12, 34, 56, tzinfo=SHANGHAI)

    def _summary(
        self,
        message_id=None,
        *,
        contact="Synthetic Contact",
        company="Synthetic Company",
        job="Synthetic Job",
        timestamp="2026/11/30",
        kind=ConversationKind.HR,
        unread=False,
        identity_ambiguous=False,
    ):
        """构造不含真实身份的会话摘要。"""

        return ConversationSummary(
            ref=ConversationRef(
                message_id=message_id,
                contact=contact,
                company=company,
                job=job,
                identity_ambiguous=identity_ambiguous,
            ),
            preview="Synthetic preview must stay private",
            timestamp_text=timestamp,
            timestamp=timestamp,
            unread=unread,
            kind=kind,
            bounds=(0, 0, 100, 100),
        )

    def test_conversation_time_parser_covers_supported_and_unknown_forms(self):
        """时间解析器对相对、星期、月日和绝对日期均给出保守上界。"""

        cases = (
            (None, None, "unknown", "timestamp_text_missing"),
            ("", None, "unknown", "timestamp_text_empty"),
            ("   ", None, "unknown", "timestamp_text_empty"),
            ("刚刚", self.NOW, "instant", "just_now"),
            ("10:30", None, "unknown", "time_without_date"),
            ("今天", datetime(2026, 12, 8, 23, 59, 59, tzinfo=SHANGHAI),
             "day", "relative_today"),
            ("昨天", datetime(2026, 12, 7, 23, 59, 59, tzinfo=SHANGHAI),
             "day", "relative_1d"),
            ("前天", datetime(2026, 12, 6, 23, 59, 59, tzinfo=SHANGHAI),
             "day", "relative_2d"),
            ("今天 10:30", datetime(2026, 12, 8, 10, 30, 59, tzinfo=SHANGHAI),
             "minute", "relative_day_with_time"),
            ("  昨天   10:30  ", datetime(2026, 12, 7, 10, 30, 59, tzinfo=SHANGHAI),
             "minute", "relative_day_with_time"),
            ("前天 23:59", datetime(2026, 12, 6, 23, 59, 59, tzinfo=SHANGHAI),
             "minute", "relative_day_with_time"),
            ("星期一", datetime(2026, 12, 7, 23, 59, 59, tzinfo=SHANGHAI),
             "day", "weekday"),
            ("星期二", datetime(2026, 12, 8, 23, 59, 59, tzinfo=SHANGHAI),
             "day", "weekday"),
            ("星期日", datetime(2026, 12, 6, 23, 59, 59, tzinfo=SHANGHAI),
             "day", "weekday"),
            ("周日", datetime(2026, 12, 6, 23, 59, 59, tzinfo=SHANGHAI),
             "day", "weekday"),
            ("周天", datetime(2026, 12, 6, 23, 59, 59, tzinfo=SHANGHAI),
             "day", "weekday"),
            ("12月7日", datetime(2026, 12, 7, 23, 59, 59, tzinfo=SHANGHAI),
             "day", "month_day"),
            ("12月9日", datetime(2025, 12, 9, 23, 59, 59, tzinfo=SHANGHAI),
             "day", "month_day"),
            ("2月30日", None, "unknown", "month_day_invalid_or_future"),
            ("2026/12/07", datetime(2026, 12, 7, 23, 59, 59, tzinfo=SHANGHAI),
             "day", "absolute_date"),
            ("2026-12-08", datetime(2026, 12, 8, 23, 59, 59, tzinfo=SHANGHAI),
             "day", "absolute_date"),
            ("2026/12/09", None, "unknown", "date_future"),
            ("2026-02-30", None, "unknown", "date_invalid"),
            ("未知时间", None, "unknown", "timestamp_unsupported"),
            ("今天25:00", None, "unknown", "timestamp_unsupported"),
        )
        for text, upper_bound, precision, evidence in cases:
            with self.subTest(text=text, evidence=evidence):
                parsed = parse_conversation_time(text, now=self.NOW)
                self.assertEqual(parsed.upper_bound, upper_bound)
                self.assertEqual(parsed.precision, precision)
                self.assertEqual(parsed.evidence, evidence)

        converted = parse_conversation_time(
            "今天", now=datetime(2026, 12, 7, 16, 30, tzinfo=timezone.utc),
        )
        self.assertEqual(
            converted.upper_bound,
            datetime(2026, 12, 8, 23, 59, 59, tzinfo=SHANGHAI),
        )

    def test_cutoff_is_strict_24_hour_window_in_shanghai(self):
        """截止时间换算上海时区，并且等于截止时间的上界仍视为未超期。"""

        cutoff = cleanup_cutoff(
            datetime(2026, 12, 1, 16, 0, tzinfo=timezone.utc), 7,
        )
        expected = datetime(2026, 11, 25, 0, 0, tzinfo=SHANGHAI)
        self.assertEqual(cutoff, expected)
        self.assertEqual(cutoff.utcoffset(), timedelta(hours=8))
        self.assertFalse(is_cleanup_eligible(ConversationTime(expected, "instant", "test"), cutoff))
        self.assertTrue(is_cleanup_eligible(
            ConversationTime(expected - timedelta(microseconds=1), "instant", "test"),
            cutoff,
        ))
        self.assertEqual(
            cleanup_cutoff(datetime(2026, 12, 1, 16, 0), 7),
            datetime(2026, 11, 24, 16, 0, tzinfo=SHANGHAI),
        )
        for invalid in (0, -1, True, 1.0, "7"):
            with self.subTest(days=invalid):
                with self.assertRaises(ValueError):
                    cleanup_cutoff(self.NOW, invalid)

    def test_identity_uses_company_contact_or_contact_preview_hash(self):
        """定位与清理共用公司+联系人；无公司时依次用联系人+职位、联系人+预览哈希。"""

        fallback = self._summary(
            contact="  Synthetic   Contact ",
            company=" Synthetic Company ",
            job=None,
        )
        self.assertEqual(
            cleanup_identity(fallback),
            ("fields", "Synthetic Company", "Synthetic Contact"),
        )
        digest = sha256(b"Synthetic preview").hexdigest()
        without_company = self._summary(company=None, message_id=digest)
        self.assertEqual(
            cleanup_identity(without_company),
            ("job", "Synthetic Contact", "Synthetic Job"),
        )
        without_job = self._summary(company=None, job=None, message_id=digest)
        self.assertEqual(cleanup_identity(without_job), ("message", "Synthetic Contact", digest))

        missing_cases = (
            {"contact": None},
            {"contact": "   "},
            {"company": None, "job": None},
            {"company": "   ", "job": None},
        )
        for overrides in missing_cases:
            with self.subTest(missing=overrides):
                summary = self._summary(**overrides)
                self.assertIsNone(cleanup_identity(summary))

    def test_candidate_status_precedence_covers_all_safe_outcomes(self):
        """超期 HR 仅在时间、身份和未读证据完整且已读时进入 eligible。"""

        cases = (
            ("unsupported_system", self._summary(
                timestamp="2026/11/30", kind=ConversationKind.SYSTEM,
            ), False, "unsupported_kind"),
            ("unsupported_unknown", self._summary(
                timestamp="2026/11/30", kind=ConversationKind.UNKNOWN,
            ), False, "unsupported_kind"),
            ("timestamp_unknown", self._summary(timestamp="10:30"), False,
             "timestamp_unknown"),
            ("too_recent", self._summary(timestamp="2026/12/07"), False, "too_recent"),
            ("identity_incomplete", self._summary(contact=None), False,
             "identity_incomplete"),
            ("identity_ambiguous_argument", self._summary(), True, "identity_ambiguous"),
            ("identity_ambiguous_reference", self._summary(identity_ambiguous=True), False,
             "identity_ambiguous"),
            ("unread_unknown", self._summary(unread=None), False, "unread_unknown"),
            ("pending_unread", self._summary(unread=True), False, "pending_unread"),
            ("eligible", self._summary(timestamp="2026/11/30", unread=False), False,
             "eligible"),
        )
        for name, summary, ambiguous, expected in cases:
            with self.subTest(name=name):
                self.assertEqual(
                    classify_cleanup_candidate(
                        summary,
                        now=self.NOW,
                        cutoff=self.CUTOFF,
                        identity_ambiguous=ambiguous,
                    ),
                    expected,
                )

    def test_dry_run_down_scan_uses_small_step_while_top_seek_keeps_default(self):
        """dry-run 顶部归位保持默认手势，向下连续性扫描使用小步比例。"""

        recent = self._summary(timestamp="2026/11/30", unread=False)
        actions = _FakeCleanupActions(
            reads=[_list([recent], active=False, source="unfiltered", top=False, bottom=False)],
            scrolls=[
                _list([recent], active=False, source="unfiltered", top=True, bottom=False),
                _list([recent], active=False, source="unfiltered", top=True, bottom=True, overlap=True),
            ],
        )

        result = run_message_cleanup(
            actions, deletion_days=7, dry_run=True,
            operation_id="op-cleanup-dry", timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["scan_complete"])
        self.assertEqual(result["scan_reason"], "complete")
        self.assertEqual(actions.scroll_calls, ["up", "down"])
        self.assertEqual(actions.swipe_fractions, [None, 0.25])


class TestMessageCleanupCommand(unittest.TestCase):
    """消息清理 dry-run、参数隔离和未校准删除边界测试。"""

    def _args(self, **overrides):
        """构造清理命令的完整合成参数命名空间。"""

        values = {
            "workflow_id": "cleanup",
            "serial": "synthetic",
            "action": None,
            "db": None,
            "max_conversations": None,
            "manual": False,
            "authorize_replies": False,
            "authorize_resume": False,
            "authorize_wechat": False,
            "authorize_phone": False,
            "evidence_dir": None,
            "format": "json",
            "expect_conversation": None,
            "max_seconds": 60,
            "dry_run": True,
        }
        values.update(overrides)
        return argparse.Namespace(**values)

    def test_dry_run_builds_only_scan_dependencies_and_emits_one_safe_line(self):
        """dry-run 只执行扫描路径，并只输出不含身份或路径的计数摘要。"""

        payload = {
            "workflow": "message_cleanup",
            "operation_id": "message-cleanup-synthetic",
            "status": "completed",
            "reason": None,
            "dry_run": True,
            "cleanup_days": 7,
            "scan_complete": True,
            "scanned_conversations": 2,
            "eligible_conversations": 1,
            "deleted": 0,
            "skipped_recent": 1,
            "skipped_timestamp_unknown": 0,
            "skipped_identity_incomplete": 0,
            "skipped_identity_ambiguous": 0,
            "skipped_unsupported_kind": 0,
            "pending_unread": 0,
            "unread_unknown": 0,
            "not_performed": 1,
            "unknown": 0,
            "filter_active": False,
            "final_page": "messages",
        }
        with tempfile.TemporaryDirectory() as directory:
            settings = Settings(trace_log_dir=directory)
            with patch("cli.commands.cleanup.TraceContext.create", return_value=object()):
                with patch("cli.commands.cleanup.AndroidAdbDevice") as device_factory:
                    with patch("cli.commands.cleanup.BossActions"):
                        with patch(
                            "cli.commands.cleanup.run_message_cleanup",
                            return_value=payload,
                        ) as runner:
                            with patch("sys.stdout", new_callable=StringIO) as stdout:
                                result = workflow_command(self._args(settings=settings))

        self.assertEqual(result, 0)
        device_factory.assert_called_once()
        self.assertTrue(runner.call_args.kwargs["dry_run"])
        self.assertEqual(runner.call_args.kwargs["deletion_days"], 7)
        self.assertEqual(runner.call_args.kwargs["timeout_s"], 60.0)
        output = stdout.getvalue()
        self.assertEqual(len(output.strip().splitlines()), 1)
        self.assertEqual(json.loads(output)["deleted"], 0)
        for forbidden in ("张三", "示例公司", "后端工程师", "你好，最近怎么样", directory, "data/"):
            self.assertNotIn(forbidden, output)

    def test_cleanup_rejects_options_owned_by_other_workflows(self):
        """清理入口拒绝数据库、会话上限、顶部动作、取证和其他授权选项。"""

        cases = (
            ({"db": "synthetic.sqlite3"}, "db_unsupported"),
            ({"max_conversations": "1"}, "max_conversations_unsupported"),
            ({"action": "wechat"}, "action_unsupported"),
            ({"evidence_dir": "data/acceptance/synthetic"}, "evidence_dir_unsupported"),
            ({"authorize_phone": True}, "authorize_phone_unsupported"),
        )
        with tempfile.TemporaryDirectory() as directory:
            settings = Settings(trace_log_dir=directory)
            with patch("cli.commands.cleanup.AndroidAdbDevice") as device_factory:
                with patch("cli.commands.cleanup.run_message_cleanup") as runner:
                    for overrides, reason in cases:
                        with self.subTest(reason=reason):
                            with patch("sys.stdout", new_callable=StringIO) as stdout:
                                result = workflow_command(self._args(
                                    settings=settings, **overrides,
                                ))
                            self.assertEqual(result, 2)
                            self.assertEqual(json.loads(stdout.getvalue())["reason"], reason)
        device_factory.assert_not_called()
        runner.assert_not_called()
