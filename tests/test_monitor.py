"""通用监控层与 doctor monitor 观察器的合成回归。

覆盖事件写入/解析、并发写不丢行、并行分支重叠、耗时分布（含 p50/p95）、停止哨兵
触发与不触发、CLI 文本/JSON 脱敏、日志失败不影响业务，以及两个不同工作流共享同一
监控与 ``--latest`` 选择逻辑。所有输入均为合成数据，不含真实聊天、画像或路径。
"""

from __future__ import annotations

import argparse
import io
import json
import tempfile
import threading
import unittest
from collections import UserDict
from pathlib import Path
from unittest.mock import patch

from pydantic import BaseModel

from config.settings import Settings
from doctor.monitor import MonitorSelection, build_report, render_text, run_monitor, select_run
from llm.client import request_json
from workflows import monitor
from workflows.boss.unread_graph import _node_monitor


class _Payload(BaseModel):
    """供 request_json 使用的最小合成请求体。"""

    prompt: str


def _success_envelope(content: str) -> bytes:
    """构造一个最小的 chat-completions 成功封套。"""

    return json.dumps({
        "choices": [{"message": {"content": content}}],
    }).encode("utf-8")


class _CaptureObserver:
    """收集 llm 事件的合成观察者。"""

    def __init__(self) -> None:
        """建立空事件列表。"""

        self.events: list[dict[str, object]] = []

    def emit(self, event: str, **fields: object) -> None:
        """记录事件名与字段。"""

        self.events.append({"event": event, **fields})


class _RaisingObserver:
    """模拟写入即失败的观察者，用于验证不影响业务。"""

    def emit(self, event: str, **fields: object) -> None:
        """总是抛出异常。"""

        raise RuntimeError("boom")


class JournalWriteParseTests(unittest.TestCase):
    """验证 JSONL 事件写入、解析与脱敏白名单。"""

    def test_events_round_trip_and_drop_sensitive_fields(self):
        """写入的事件可原样读回，且白名单外字段（正文/路径）被丢弃。"""

        with tempfile.TemporaryDirectory() as directory:
            journal = monitor.Journal("op-1", root=directory)
            journal.emit("node.start", node="scan_list", branch=None, thread="t1")
            journal.emit("node.end", node="scan_list", status="ok", duration_ms=12.5)
            journal.emit(
                "node.end", node="scan_list", chat_body="SECRET-聊天正文",
                secret_path="C:\\Users\\real\\profile.json",
            )
            events = monitor.read_events(journal.path)
            self.assertEqual([event["event"] for event in events],
                             ["node.start", "node.end", "node.end"])
            self.assertEqual(events[0]["operation_id"], "op-1")
            self.assertEqual(events[1]["duration_ms"], 12.5)
            raw = journal.path.read_text(encoding="utf-8")
            self.assertNotIn("SECRET-聊天正文", raw)
            self.assertNotIn("profile.json", raw)

    def test_concurrent_writes_do_not_lose_lines(self):
        """多线程并发写入后，读回的行数与成功写入次数一致，且每行都是合法 JSON。"""

        with tempfile.TemporaryDirectory() as directory:
            journal = monitor.Journal("op-concurrent", root=directory)
            threads = 8
            per_thread = 40

            def worker(index: int) -> None:
                """循环写入带线程标记的事件。"""

                for step in range(per_thread):
                    journal.emit("step.end", step=f"t{index}-{step}", status="ok")

            workers = [threading.Thread(target=worker, args=(index,)) for index in range(threads)]
            for worker_thread in workers:
                worker_thread.start()
            for worker_thread in workers:
                worker_thread.join()

            events = monitor.read_events(journal.path)
            self.assertEqual(len(events), threads * per_thread)
            self.assertTrue(all(event["event"] == "step.end" for event in events))

    def test_broken_writer_does_not_raise(self):
        """事件文件路径指向目录时 open 失败，emit 静默吞掉异常。"""

        with tempfile.TemporaryDirectory() as directory:
            journal = monitor.Journal("op-broken", root=directory)
            journal.path = Path(directory)  # 指向目录：open 会抛 IsADirectoryError
            journal.emit("run.start", workflow="x")  # 不应抛出


class SummaryContractTests(unittest.TestCase):
    """验证终态摘要白名单、类型边界与失败降级，不调用业务工作流。"""

    def test_counts_dictionary_filters_types_keys_and_limits(self):
        """counts 只保留合法键与 int/bool，最多保留四十个合法项。"""

        counts = UserDict({
            "integer": 2, "flag": True, "false_flag": False, "text": "SECRET-正文",
            "float": 1.0, "none": None, "list": [], "nested": {"x": 1},
            "bad-key": 1, "": 1, "x" * 41: 1, "姓名": 1, 5: 1,
            "x" * 40: 3,
        })
        with tempfile.TemporaryDirectory() as directory:
            journal = monitor.Journal("counts", root=directory)
            journal.emit("summary", counts=counts, private_counts={"leak": 1})
            event = monitor.read_events(journal.path)[0]
            self.assertEqual(event["counts"], {
                "integer": 2, "flag": True, "false_flag": False, "x" * 40: 3,
            })
            self.assertIs(event["counts"]["flag"], True)
            self.assertIs(event["counts"]["false_flag"], False)
            self.assertNotIn("private_counts", event)
            journal.emit("summary", counts={f"k{i}": i for i in range(45)})
            limited = monitor.read_events(journal.path)[1]["counts"]
            self.assertEqual(limited, {f"k{i}": i for i in range(40)})

    def test_empty_or_non_mapping_counts_are_omitted(self):
        """空清洗结果与非 Mapping 不写 counts 字段。"""

        with tempfile.TemporaryDirectory() as directory:
            journal = monitor.Journal("counts-empty", root=directory)
            for value in (None, {}, [], "counts", 1, True, {"bad": 1.5}):
                with self.subTest(value=value):
                    journal.emit("summary", counts=value)
                    self.assertNotIn("counts", monitor.read_events(journal.path)[-1])

    def test_emit_summary_rejects_missing_or_unknown_target(self):
        """缺 journal 或未知工作流返回 False 且不写入事件。"""

        observer = _CaptureObserver()
        self.assertFalse(monitor.emit_summary(None, "new_jobs", status="ok"))
        self.assertFalse(monitor.emit_summary(observer, "unknown", status="ok"))
        self.assertEqual(observer.events, [])

    def test_emit_summary_normalizes_allowed_counts(self):
        """终态摘要保留固定键顺序、补零、整数转换与清理布尔值。"""

        observer = _CaptureObserver()
        for workflow, keys in monitor.SUMMARY_COUNTS.items():
            with self.subTest(workflow=workflow):
                self.assertTrue(monitor.emit_summary(observer, workflow, status="completed"))
                event = observer.events[-1]
                self.assertEqual(list(event["counts"]), list(keys))
                self.assertEqual(event["counts"], {
                    key: False if key in {"scan_complete", "dry_run"} else 0 for key in keys
                })
        self.assertTrue(monitor.emit_summary(observer, "message_cleanup", status="stopped",
                                           reason="stop_requested", counts={
            "scan_complete": False, "dry_run": True, "deleted": "2", "unknown": None,
            "audit_failed": "invalid", "not_performed": float("inf"), "private": 99,
        }))
        event = observer.events[-1]
        self.assertIs(event["counts"]["scan_complete"], False)
        self.assertIs(event["counts"]["dry_run"], True)
        self.assertEqual(event["counts"]["deleted"], 2)
        self.assertEqual(event["counts"]["unknown"], 0)
        self.assertEqual(event["counts"]["audit_failed"], 0)
        self.assertEqual(event["counts"]["not_performed"], 0)
        self.assertNotIn("private", event["counts"])
        self.assertEqual((event["status"], event["reason"]), ("stopped", "stop_requested"))

    def test_emit_summary_writes_journal_and_swallows_errors(self):
        """实际写入保留 bool 类型；观察者异常不会向业务传播。"""

        with tempfile.TemporaryDirectory() as directory:
            journal = monitor.Journal("summary", root=directory)
            self.assertTrue(monitor.emit_summary(journal, "message_cleanup", status="ok",
                                                counts={"scan_complete": True}))
            event = monitor.read_events(journal.path)[0]
            self.assertEqual(event["event"], "summary")
            self.assertIs(event["counts"]["scan_complete"], True)
        self.assertFalse(monitor.emit_summary(_RaisingObserver(), "new_jobs", status="ok"))


class UnifiedDiagnosisTests(unittest.TestCase):
    """验证通用诊断合同、活动配对、完整性和新增输出脱敏。"""

    def _report(self, events: list[dict], *, complete: bool = False, **kwargs) -> dict:
        """包装合成事件；可添加带非空摘要的完整运行边界。"""

        if complete:
            events = [{"event": "run.start", "workflow": "new_jobs"}, *events,
                      {"event": "summary", "status": "ok", "counts": {"jobs_seen": 2}},
                      {"event": "run.end", "status": "ok"}]
        return build_report(MonitorSelection("synthetic", Path("unused"), tuple(events)), **kwargs)

    def test_missing_summary_is_partial_and_incomplete(self):
        """run.end 不代替业务摘要；summary 缺失时进度未知。"""

        report = self._report([{"event": "run.end", "status": "ok", "count": 77}])
        self.assertEqual(report["workflow_summary"], {
            "present": False, "status": None, "reason": None, "counts": {},
        })
        self.assertEqual(report["progress"], {"known": False, "counts": {}})
        self.assertEqual((report["basis"], report["health"]), ("partial", "incomplete"))
        self.assertEqual(report["activity"], {"kind": None, "name": None, "status": None})
        self.assertIsNone(report["primary_issue"])
        self.assertEqual(report["next_action"], "无。")

    def test_phase_end_alone_provides_activity(self):
        """只有 phase.end 的新职位事件仍提供统一活动。"""

        report = self._report([{"event": "phase.end", "phase": "open_job", "status": "ok"}])
        self.assertEqual(report["activity"], {"kind": "phase", "name": "open_job", "status": "ok"})

    def test_activity_pairs_by_time_and_keeps_latest_open(self):
        """乱序时间戳、并行分支和同名嵌套活动按开始/结束配对。"""

        events = [
            {"event": "node.end", "node": "outer", "ts_mono": 9, "status": "ok"},
            {"event": "phase.start", "phase": "scan", "ts_mono": 1},
            {"event": "node.start", "node": "outer", "ts_mono": 2},
            {"event": "step.start", "step": "read", "branch": "a", "ts_mono": 3},
            {"event": "step.start", "step": "read", "branch": "b", "ts_mono": 4},
            {"event": "step.end", "step": "read", "branch": "b", "ts_mono": 5, "status": "ok"},
            {"event": "step.start", "step": "read", "branch": "a", "ts_mono": 6},
            {"event": "step.end", "step": "read", "branch": "a", "ts_mono": 7, "status": "ok"},
        ]
        self.assertEqual(self._report(events)["activity"], {
            "kind": "step", "name": "read", "status": "running",
        })
        events.extend([
            {"event": "step.end", "step": "read", "branch": "a", "ts_mono": 10, "status": "ok"},
            {"event": "phase.end", "phase": "scan", "ts_mono": 11, "status": "completed"},
        ])
        self.assertEqual(self._report(events)["activity"], {
            "kind": "phase", "name": "scan", "status": "completed",
        })

    def test_llm_and_action_activity(self):
        """LLM request/response/error 与单次 action 均有稳定活动表示。"""

        request = {"event": "llm.request", "stage": "review", "status": "inflight", "thread": "t"}
        self.assertEqual(self._report([request])["activity"], {
            "kind": "llm", "name": "review", "status": "inflight",
        })
        for ending, status in (("llm.response", "ok"), ("llm.error", "error")):
            with self.subTest(ending=ending):
                report = self._report([request, {**request, "event": ending, "status": status}])
                self.assertEqual(report["activity"], {"kind": "llm", "name": "review", "status": status})
        self.assertEqual(self._report([{"event": "action", "action": "a" * 16,
                                        "status": "performed"}])["activity"], {
            "kind": "action", "name": "action", "status": "performed",
        })

    def test_cleanup_point_events_provide_latest_activity(self):
        """清理点事件显示稳定活动名、保留状态，候选和屏序号不替换活动名。"""

        events = []
        sequence = [
            ({"event": "open_messages", "status": "ok"}, "open_messages", "ok"),
            ({"event": "scan.screen", "count": 3}, "scan.screen", None),
            ({"event": "candidate", "status": "eligible"}, "scan.screen", None),
            ({"event": "delete.start"}, "delete.start", "running"),
            ({"event": "delete.result", "status": "deleted"}, "delete.result", "deleted"),
        ]
        for record, name, status in sequence:
            with self.subTest(event=record["event"]):
                events.append(record)
                self.assertEqual(self._report(events)["activity"], {
                    "kind": "step", "name": name, "status": status,
                })
        for event, status, expected in [
            ("filter_apply", None, None), ("seek_oldest", None, None),
            ("reserve", None, "running"), ("guard.stop", None, None),
            ("reserve", "failed", "failed"), ("delete.start", "queued", "queued"),
        ]:
            with self.subTest(event=event, status=status):
                record = {"event": event}
                if status is not None:
                    record["status"] = status
                self.assertEqual(self._report([record])["activity"], {
                    "kind": "step", "name": event, "status": expected,
                })

    def test_cleanup_point_events_preserve_open_node_activity(self):
        """未闭合节点优先于后续清理点事件，节点结束后显示最近点事件。"""

        events = [
            {"event": "node.start", "node": "cleanup"},
            {"event": "scan.screen", "count": 2},
            {"event": "delete.start"},
            {"event": "delete.result", "status": "deleted"},
        ]
        self.assertEqual(self._report(events)["activity"], {
            "kind": "node", "name": "cleanup", "status": "running",
        })
        events.extend([
            {"event": "node.end", "node": "cleanup", "status": "ok"},
            {"event": "guard.stop", "status": "stopped"},
        ])
        self.assertEqual(self._report(events)["activity"], {
            "kind": "step", "name": "guard.stop", "status": "stopped",
        })

    def test_run_boundaries_alone_have_no_activity(self):
        """只有运行开始和结束时，活动三项保持空值。"""

        report = self._report([
            {"event": "run.start", "workflow": "message_cleanup"},
            {"event": "run.end", "status": "ok"},
        ])
        self.assertEqual(report["activity"], {"kind": None, "name": None, "status": None})

    def test_generic_issue_sources_and_next_action(self):
        """所有通用问题来源有固定优先级文案，停止/失败不猜测业务健康。"""

        cases = [
            ("delete.result", "unknown", "delete_result_unknown", "核对该动作的设备证据与业务审计；确认前不要重放。", "attention"),
            ("step.end", "unknown", "action_result_unknown", "核对该动作的设备证据与业务审计；确认前不要重放。", "attention"),
            ("reserve", "failed", "audit_reservation_failed", "先核对安全状态（审计/筛选/身份）后再继续。", "attention"),
            ("llm.error", "error", "llm_error", "查看对应运行错误并保留现场。", "attention"),
            ("node.end", "error", "node_error", "查看对应运行错误并保留现场。", "attention"),
            ("phase.end", "failed", "phase_error", "查看对应运行错误并保留现场。", "attention"),
            ("phase.end", "error", "phase_error", "查看对应运行错误并保留现场。", "attention"),
            ("phase.end", "unknown", "phase_error", "查看对应运行错误并保留现场。", "attention"),
            ("step.end", "failed", "step_error", "查看对应运行错误并保留现场。", "attention"),
            ("step.end", "error", "step_error", "查看对应运行错误并保留现场。", "attention"),
            ("guard.stop", "stopped", "stopped", "按停止原因检查运行证据；不要自动继续。", "incomplete"),
            ("run.end", "failed", "workflow_failed", "查看工作流失败原因并保留现场。", "attention"),
            ("run.end", "timeout", "timeout", "按停止原因检查运行证据；不要自动继续。", "attention"),
        ]
        for event, status, code, advice, health in cases:
            with self.subTest(event=event, status=status):
                report = self._report(
                    [{"event": event, "status": status, "action": "a" * 16}],
                    complete=event != "run.end",
                )
                self.assertEqual(report["primary_issue"], {"code": code, "count": 1})
                self.assertEqual(report["next_action"], advice)
                self.assertEqual(report["health"], health)
                if status == "timeout":
                    self.assertIn({"code": "workflow_failed", "count": 1}, report["issues"])

    def test_summary_status_controls_workflow_issue_and_health(self):
        """summary 状态优先于 run.end，暂停与失败映射到各自问题。"""

        for summary_status, issue, health, advice in (
            ("paused", "paused", "incomplete", "按停止原因检查运行证据；不要自动继续。"),
            ("failed", "workflow_failed", "attention", "查看工作流失败原因并保留现场。"),
        ):
            with self.subTest(summary_status=summary_status):
                report = self._report([
                    {"event": "run.start", "workflow": "new_jobs"},
                    {"event": "summary", "status": summary_status, "counts": {"jobs_seen": 1}},
                    {"event": "run.end", "status": "failed"},
                ])
                self.assertEqual(report["primary_issue"]["code"], issue)
                self.assertEqual(report["health"], health)
                self.assertEqual(report["next_action"], advice)
                if summary_status == "paused":
                    self.assertNotIn("workflow_failed", {item["code"] for item in report["issues"]})

    def test_run_end_failure_fallback_and_summary_stop_deduplicate(self):
        """缺 summary 时保留 run.end 回退；guard.stop 与 stopped 摘要不重复计数。"""

        failed = self._report([{"event": "run.end", "status": "failed"}])
        self.assertEqual(failed["primary_issue"]["code"], "workflow_failed")
        self.assertEqual(failed["health"], "attention")

        stopped = self._report([
            {"event": "run.start", "workflow": "new_jobs"},
            {"event": "guard.stop", "status": "stopped"},
            {"event": "summary", "status": "stopped", "counts": {"jobs_seen": 1}},
            {"event": "run.end", "status": "stopped"},
        ])
        self.assertIn({"code": "stopped", "count": 1}, stopped["issues"])
        self.assertEqual(stopped["health"], "incomplete")

    def test_completed_run_without_issues_is_healthy(self):
        """已结束且摘要完整的正常运行没有问题时 health 为 ok。"""

        report = self._report([
            {"event": "run.start", "workflow": "new_jobs"},
            {"event": "summary", "status": "completed", "counts": {"jobs_seen": 1}},
            {"event": "run.end", "status": "ok"},
        ])
        self.assertEqual(report["health"], "ok")
        self.assertIsNone(report["primary_issue"])

    def test_issue_priority_frequency_and_alphabetical_tie(self):
        """首要问题先比优先级，再比次数和字母序。"""

        events = [{"event": "phase.end", "status": "error"}] * 4
        events += [{"event": "delete.result", "action": "a" * 16, "status": "unknown"}] * 2
        events += [{"event": "step.end", "status": "unknown"}]
        self.assertEqual(self._report(events)["primary_issue"], {"code": "delete_result_unknown", "count": 2})
        events += [{"event": "step.end", "status": "unknown"}]
        self.assertEqual(self._report(events)["primary_issue"], {"code": "action_result_unknown", "count": 2})

    def test_delete_identity_and_pending_targets_make_basis_partial(self):
        """缺有效短哈希或派发后无终态，不能声称证据完整。"""

        cases = [
            [{"event": "delete.start", "action": "a" * 16}],
            [{"event": "delete.start", "action": "a" * 16},
             {"event": "delete.result", "action": "b" * 16, "status": "deleted"}],
            [{"event": "delete.start", "action": "a" * 16},
             {"event": "delete.result", "action": "a" * 16, "status": "running"}],
            [{"event": "delete.result", "status": "deleted"}],
            [{"event": "delete.result", "action": "invalid", "status": "deleted"}],
        ]
        for events in cases:
            with self.subTest(events=events):
                report = self._report(events, complete=True)
                self.assertEqual((report["basis"], report["health"]), ("partial", "incomplete"))
        report = self._report([
            {"event": "delete.start", "action": "a" * 16},
            {"event": "delete.result", "action": "a" * 16, "status": "deleted"},
            {"event": "delete.result", "action": "a" * 16, "status": "deleted"},
        ], complete=True)
        self.assertEqual((report["basis"], report["health"]), ("complete", "ok"))

    def test_conflicts_and_negative_counts_are_inconsistent(self):
        """删除终态矛盾和负计数覆盖 partial，并产生计数问题。"""

        cases = [
            [{"event": "delete.result", "action": "a" * 16, "status": "deleted"},
             {"event": "delete.result", "action": "a" * 16, "status": "not_performed"}],
            [{"event": "delete.result", "action": "invalid", "status": "deleted"},
             {"event": "delete.result", "action": "invalid", "status": "not_performed"}],
            [{"event": "summary", "counts": {"deleted": -1}}],
            [{"event": "scan.screen", "count": -1}],
        ]
        for events in cases:
            with self.subTest(events=events):
                report = self._report(events)
                self.assertEqual((report["basis"], report["health"]), ("inconsistent", "attention"))
                self.assertEqual(report["primary_issue"], {"code": "counts_inconsistent", "count": 1})
                self.assertEqual(report["next_action"], "核对计数矛盾，依据已标为 inconsistent。")

    def test_latest_summary_controls_progress_and_types(self):
        """进度仅透传最近摘要；标量 count 不当作对象进度，新增字段类型稳定。"""

        events = [
            {"event": "summary", "status": "old", "counts": {"deleted": 99}},
            {"event": "summary", "status": "ok", "reason": "done", "counts": {"dry_run": True, "deleted": 2}},
            {"event": "run.end", "status": "ok"},
        ]
        report = self._report(events, include_summary=False)
        self.assertEqual(report["workflow_summary"], {
            "present": True, "status": "ok", "reason": "done", "counts": {"dry_run": True, "deleted": 2},
        })
        self.assertEqual(report["progress"], {"known": True, "counts": {"dry_run": True, "deleted": 2}})
        self.assertEqual(report["basis"], "complete")
        self.assertNotIn("latency", report)
        self.assertEqual(report["schema_version"], "1")
        for key, expected in {"health": str, "activity": dict, "progress": dict,
                              "workflow_summary": dict, "issues": list, "basis": str,
                              "next_action": str}.items():
            self.assertIsInstance(report[key], expected)
        events.append({"event": "summary", "count": 1000})
        report = self._report(events)
        self.assertTrue(report["workflow_summary"]["present"])
        self.assertEqual(report["progress"], {"known": False, "counts": {}})
        self.assertEqual((report["basis"], report["health"]), ("partial", "incomplete"))

    def test_five_text_sections_and_new_outputs_are_sanitized(self):
        """五段文本顺序稳定，文本/JSON 均不暴露 action、正文或路径。"""

        with tempfile.TemporaryDirectory() as directory:
            journal = monitor.Journal("sanitized", root=directory)
            journal.emit("run.start", workflow="message_cleanup")
            journal.emit("action", action="abcdef0123456789", status="performed",
                         chat_body="SECRET-正文", evidence_path="C:/private/evidence.png")
            monitor.emit_summary(journal, "message_cleanup", status="ok", counts={"deleted": 1})
            journal.emit("run.end", status="ok")
            outputs = []
            for as_json in (False, True):
                stream = io.StringIO()
                self.assertEqual(run_monitor(operation="sanitized", as_json=as_json,
                                             root=directory, output=stream), 0)
                outputs.append(stream.getvalue())
            text, raw_json = outputs
            positions = [text.index(label) for label in (
                "status:", "activity:", "workflow summary:", "primary issue:", "recent steps:",
            )]
            self.assertEqual(positions, sorted(positions))
            self.assertIn("next action: 无。", text)
            self.assertTrue(json.loads(raw_json)["progress"]["known"])
            self.assertIn("workflow summary: 未记录", self._missing_summary_text())
            for output in outputs:
                for secret in ("abcdef0123456789", "SECRET-正文", "C:/private", directory):
                    self.assertNotIn(secret, output)

    def _missing_summary_text(self) -> str:
        """渲染缺摘要的合成运行供明确未记录文案断言。"""

        stream = io.StringIO()
        render_text(self._report([]), output=stream)
        return stream.getvalue()


class WorkflowBusinessSummaryTests(unittest.TestCase):
    """验证四种 workflow 的业务摘要只由合成日志证据归约。"""

    def _report(self, workflow: str, events: list[dict]) -> dict:
        """为合成事件加运行起点并生成报告。"""

        return build_report(MonitorSelection("synthetic", Path("unused"), tuple([
            {"event": "run.start", "workflow": workflow}, *events,
        ])))

    def test_non_cleanup_workflows_use_contract_counts(self):
        """新职位和未读摘要只显示各自计数白名单。"""

        for workflow, counts, key in (
            ("new_jobs", {"jobs_seen": 2, "contact_name": "SECRET", "job_hash": "a" * 16}, "jobs_seen"),
            ("unread_messages", {"opened": 3, "body": "SECRET", "phone": "SECRET"}, "opened"),
        ):
            report = self._report(workflow, [
                {"event": "summary", "workflow": workflow, "status": "ok", "counts": counts},
                {"event": "run.end", "status": "ok"},
            ])
            self.assertEqual(report["workflow_summary"]["counts"], {key: counts[key]})
            self.assertNotIn("SECRET", json.dumps(report))
            self.assertNotIn("a" * 16, json.dumps(report))

    def test_chat_unknown_is_primary_and_redacted(self):
        """顶部入口 unknown 成为首要问题，输出不含身份键或证据引用。"""

        report = self._report("chat_shortcut", [
            {"event": "step.end", "step": "send_resume", "action": "a" * 16,
             "status": "unknown", "session_key": "PRIVATE", "evidence_path": "C:/private"},
            {"event": "summary", "workflow": "chat_shortcut", "status": "unknown", "counts": {"clicks": 1}},
            {"event": "run.end", "status": "failed", "reason": "timeout"},
        ])
        self.assertEqual(report["workflow_summary"]["step_status"], "unknown")
        self.assertEqual(report["workflow_summary"]["clicks"], 1)
        self.assertEqual(report["primary_issue"]["code"], "action_result_unknown")
        self.assertIn("确认前不要重放", report["next_action"])
        for secret in ("a" * 16, "PRIVATE", "C:/private"):
            self.assertNotIn(secret, json.dumps(report))

    def test_cleanup_sample_candidate_and_delete_reduction(self):
        """重复视口合并并将 too_recent 纳入已识别数，不改变 eligible 和删除计数。"""

        events = []
        for index in range(60):
            action = f"{index + 1:016x}"
            reason = ("unsupported_kind" if index == 58 else
                      "too_recent" if index == 59 else "eligible")
            events.append({"event": "candidate", "action": action, "reason": reason})
            if index == 0:
                events.append({"event": "candidate", "action": action, "reason": reason})
            if index < 53:
                events.append({"event": "delete.start", "action": action})
                events.append({"event": "delete.result", "action": action,
                               "status": "unknown" if index == 52 else "deleted"})
        events += [
            {"event": "summary", "workflow": "message_cleanup", "status": "ok", "counts": {
                "scan_complete": True, "dry_run": False, "eligible_conversations": 58,
                "deleted": 52, "unknown": 1, "not_performed": 0, "audit_failed": 0}},
            {"event": "run.end", "status": "ok"},
        ]
        report = self._report("message_cleanup", events)
        summary = report["workflow_summary"]
        self.assertEqual(summary["candidate_summary"], {
            "event_rows": 61, "unique_identified_candidates": 60, "unkeyed_candidate_rows": 0,
            "eligible": 58, "unsupported_kind": 1, "classification_conflicts": 0,
        })
        self.assertEqual({key: summary[key] for key in (
            "dispatched", "deleted", "not_performed", "unknown", "unconfirmed", "not_dispatched",
        )}, {
            "dispatched": 53, "deleted": 52, "not_performed": 0, "unknown": 1,
            "unconfirmed": 0, "not_dispatched": 5,
        })
        self.assertEqual((summary["status"], report["basis"]), ("partial_unknown", "complete"))
        self.assertEqual(report["primary_issue"]["code"], "delete_result_unknown")

    def test_cleanup_unkeyed_conflicts_not_performed_and_audit_count(self):
        """不完整身份逐行计数，not_performed 和无终态保持独立且报告 audit_failed。"""

        events = [
            {"event": "candidate", "action": "f" * 16, "reason": "identity_incomplete"},
            {"event": "candidate", "action": "f" * 16, "reason": "identity_incomplete"},
            {"event": "candidate", "action": "1" * 16, "reason": "eligible"},
            {"event": "candidate", "action": "1" * 16, "reason": "unsupported_kind"},
            {"event": "delete.start", "action": "1" * 16},
            {"event": "delete.result", "action": "1" * 16, "status": "not_performed"},
            {"event": "delete.start", "action": "2" * 16},
            {"event": "delete.start", "action": "3" * 16},
            {"event": "delete.result", "action": "unkeyed", "status": "unknown"},
            {"event": "summary", "workflow": "message_cleanup", "status": "ok", "counts": {
                "scan_complete": True, "dry_run": False, "audit_failed": 2}},
            {"event": "run.end", "status": "ok"},
        ]
        report = self._report("message_cleanup", events)
        summary = report["workflow_summary"]
        self.assertEqual(summary["candidate_summary"]["unkeyed_candidate_rows"], 2)
        self.assertEqual(summary["candidate_summary"]["classification_conflicts"], 1)
        self.assertEqual(summary["not_performed"], 1)
        self.assertEqual(summary["unknown"], 0)
        self.assertEqual(summary["unconfirmed"], 2)
        self.assertEqual(summary["audit_failed"], 2)
        self.assertEqual(summary["status"], "partial_unconfirmed")
        self.assertEqual(report["basis"], "inconsistent")

    def test_cleanup_unknown_timeout_and_reserve_failure_preserve_facts(self):
        """unknown 优先级高于 timeout，运行状态和 reservation failure 仍保留。"""

        report = self._report("message_cleanup", [
            {"event": "candidate", "action": "a" * 16, "reason": "eligible"},
            {"event": "delete.start", "action": "a" * 16},
            {"event": "delete.result", "action": "a" * 16, "status": "unknown"},
            {"event": "reserve", "status": "failed"},
            {"event": "summary", "workflow": "message_cleanup", "status": "timeout",
             "reason": "budget_exhausted", "counts": {"scan_complete": False, "dry_run": False,
             "deleted": 0, "unknown": 1, "not_performed": 0}},
            {"event": "run.end", "status": "timeout", "reason": "timeout"},
        ])
        self.assertEqual(report["run"]["status"], "timeout")
        self.assertEqual(report["workflow_summary"]["status"], "partial_unknown")
        self.assertEqual(report["workflow_summary"]["reason"], "budget_exhausted")
        self.assertEqual(report["primary_issue"]["code"], "delete_result_unknown")
        self.assertIn({"code": "audit_reservation_failed", "count": 1}, report["issues"])

    def test_cleanup_conclusions_running_stopped_complete_partial_missing_conflict(self):
        """清理结论覆盖运行中、停止、完整/部分扫描、摘要缺失、终态冲突及计数矛盾。"""

        action = "a" * 16
        target = [{"event": "candidate", "action": action, "reason": "eligible"},
                  {"event": "delete.start", "action": action},
                  {"event": "delete.result", "action": action, "status": "deleted"}]
        summary = {"event": "summary", "workflow": "message_cleanup", "status": "ok", "counts": {
            "scan_complete": True, "dry_run": False, "deleted": 1, "unknown": 0, "not_performed": 0}}
        def report(extra):
            """附加合成事件并归约清理状态。"""

            return self._report("message_cleanup", [*target, *extra])
        self.assertEqual(report([])["workflow_summary"]["status"], "running")
        self.assertEqual(report([summary, {"event": "guard.stop"}, {"event": "run.end", "status": "stopped"}]
                                )["workflow_summary"]["status"], "stopped")
        complete = report([summary, {"event": "run.end", "status": "ok"}])
        self.assertEqual((complete["workflow_summary"]["status"], complete["basis"]), ("completed", "complete"))
        partial_summary = {**summary, "counts": {**summary["counts"], "scan_complete": False}}
        self.assertEqual(report([partial_summary, {"event": "run.end", "status": "ok"}]
                                )["workflow_summary"]["status"], "partial")
        missing = report([{"event": "run.end", "status": "ok"}])
        self.assertEqual((missing["workflow_summary"]["status"], missing["basis"]), ("partial", "partial"))
        conflict = report([{ "event": "delete.result", "action": action, "status": "not_performed"},
                           summary, {"event": "run.end", "status": "ok"}])
        self.assertEqual(conflict["basis"], "inconsistent")
        mismatch_summary = {**summary, "counts": {**summary["counts"], "deleted": 2}}
        self.assertEqual(report([mismatch_summary, {"event": "run.end", "status": "ok"}])["basis"], "inconsistent")

    def test_text_and_json_share_counts_for_all_four_workflows(self):
        """四种摘要文本与 JSON 共用计数归约，输出不含合成隐私字段。"""

        cases = {
            "new_jobs": [{"event": "summary", "workflow": "new_jobs", "status": "ok",
                          "counts": {"jobs_seen": 4, "jobs_saved": 2, "job_hash": "b" * 16}},
                         {"event": "run.end", "status": "ok"}],
            "unread_messages": [{"event": "summary", "workflow": "unread_messages", "status": "ok",
                                 "counts": {"opened": 1, "discovered": 2, "chat": "PRIVATE"}},
                                {"event": "run.end", "status": "ok"}],
            "chat_shortcut": [{"event": "step.end", "step": "send_phone", "status": "ok"},
                              {"event": "summary", "workflow": "chat_shortcut", "status": "ok",
                               "counts": {"clicks": 1}}, {"event": "run.end", "status": "ok"}],
            "message_cleanup": [{"event": "summary", "workflow": "message_cleanup", "status": "ok",
                                 "counts": {"scan_complete": True, "dry_run": True}},
                                {"event": "run.end", "status": "ok"}],
        }
        for workflow, events in cases.items():
            with self.subTest(workflow=workflow):
                report = self._report(workflow, events)
                stream = io.StringIO()
                render_text(report, output=stream)
                self.assertIn(str(report["workflow_summary"]["counts"]), stream.getvalue())
                output = json.dumps(report) + stream.getvalue()
                for secret in ("PRIVATE", "b" * 16, "C:/", "evidence_path", "contact_name"):
                    self.assertNotIn(secret, output)


class LatencyAndOverlapTests(unittest.TestCase):
    """验证耗时分布与并行分支重叠识别。"""

    def test_percentiles_and_stats(self):
        """p50/p95 采用最近秩法，count/min/mean/max 计算正确。"""

        stats = monitor.latency_summary(
            [{"event": "node.end", "node": "x", "duration_ms": value}
             for value in (10, 20, 30, 40)],
            key="node",
        )["x"]
        self.assertEqual(stats["count"], 4)
        self.assertEqual(stats["min"], 10.0)
        self.assertEqual(stats["mean"], 25.0)
        self.assertEqual(stats["p50"], 20.0)
        self.assertEqual(stats["p95"], 40.0)
        self.assertEqual(stats["max"], 40.0)

    def test_parallel_branches_are_grouped_and_overlap_detected(self):
        """两个并行分支各自成组，时间线显示重叠区间。"""

        events = [
            {"event": "node.start", "node": "review_context_frame", "branch": "context_review",
             "thread": "w1", "ts_mono": 100.0},
            {"event": "node.start", "node": "infer_hr_intent", "branch": "hr_intent",
             "thread": "w2", "ts_mono": 105.0},
            {"event": "node.end", "node": "review_context_frame", "branch": "context_review",
             "thread": "w1", "ts_mono": 130.0, "duration_ms": 30.0, "status": "ok"},
            {"event": "node.end", "node": "infer_hr_intent", "branch": "hr_intent",
             "thread": "w2", "ts_mono": 160.0, "duration_ms": 55.0, "status": "ok"},
            {"event": "merge", "node": "merge_conversation_results", "wait_ms": 0.0,
             "duration_ms": 2.0, "status": "ok"},
        ]
        selection = type("Sel", (), {
            "operation_id": "op", "path": Path("x"), "events": tuple(events),
        })()
        report = build_report(selection, steps=10, include_summary=True)
        by_branch = report["latency"]["by_branch"]
        self.assertIn("context_review", by_branch)
        self.assertIn("hr_intent", by_branch)
        self.assertEqual(by_branch["context_review"]["count"], 1)
        self.assertEqual(by_branch["hr_intent"]["max"], 55.0)
        # 两个分支在 [105,130] 区间重叠。
        context = next(item for item in report["timeline"] if item["name"] == "context_review")
        intent = next(item for item in report["timeline"] if item["name"] == "hr_intent")
        overlap = min(context["end"], intent["end"]) - max(context["start"], intent["start"])
        self.assertGreater(overlap, 0)


class StopSentinelTests(unittest.TestCase):
    """验证停止哨兵触发与不触发。"""

    def test_sentinel_lifecycle(self):
        """默认未请求；写入后为真；清除后恢复为假。"""

        with tempfile.TemporaryDirectory() as directory:
            journal = monitor.Journal("op-stop", root=directory)
            self.assertFalse(journal.stop_requested())
            journal.request_stop()
            self.assertTrue(monitor.stop_requested("op-stop", root=directory))
            self.assertTrue(journal.clear_stop())
            self.assertFalse(journal.stop_requested())

    def test_node_monitor_stops_before_new_action(self):
        """哨兵存在时节点入口返回 stopped 并记录 guard.stop，不执行节点体。"""

        with tempfile.TemporaryDirectory() as directory:
            journal = monitor.Journal("op-stop", root=directory)
            journal.request_stop()
            calls: list[str] = []

            def body(state: dict) -> dict:
                """被观察节点体；命中哨兵时不应调用。"""

                calls.append("ran")
                return {"stage": "ran"}

            wrapped = _node_monitor("open_capture", body, journal)
            result = wrapped({"conversation_attempts": 1})
            self.assertEqual(result["terminal"], "stopped")
            self.assertEqual(result["status"], "stopped")
            self.assertEqual(calls, [])
            events = monitor.read_events(journal.path)
            self.assertTrue(any(event["event"] == "guard.stop" for event in events))

    def test_exempt_node_runs_even_when_stop_requested(self):
        """收尾节点（finalize）即使已请求停止仍执行，保证干净落终态。"""

        with tempfile.TemporaryDirectory() as directory:
            journal = monitor.Journal("op-stop", root=directory)
            journal.request_stop()
            calls: list[str] = []

            def body(state: dict) -> dict:
                """记录并返回终态。"""

                calls.append("ran")
                return {"stage": "finalized"}

            wrapped = _node_monitor("finalize", body, journal)
            result = wrapped({})
            self.assertEqual(result["stage"], "finalized")
            self.assertEqual(calls, ["ran"])

    def test_no_sentinel_runs_and_emits_node_events(self):
        """未请求停止时节点正常执行，并写入 node.start/node.end。"""

        with tempfile.TemporaryDirectory() as directory:
            journal = monitor.Journal("op-run", root=directory)

            def body(state: dict) -> dict:
                """返回正常结果。"""

                return {"stage": "ok"}

            wrapped = _node_monitor("scan_list", body, journal)
            result = wrapped({})
            self.assertEqual(result["stage"], "ok")
            events = [event["event"] for event in monitor.read_events(journal.path)]
            self.assertIn("node.start", events)
            self.assertIn("node.end", events)


class LlmObserverTests(unittest.TestCase):
    """验证 llm/client 的 observer 事件与业务不受干扰。"""

    def test_success_emits_request_and_response(self):
        """成功调用发出 llm.request 与 llm.response，含模型名与耗时。"""

        observer = _CaptureObserver()
        settings = Settings(llm_base_url="https://example.invalid", llm_model="m1",
                            llm_api_key="k")
        result = request_json(
            settings, "system", _Payload(prompt="hi"),
            transport=lambda url, headers, body, timeout: (200, _success_envelope('{"ok": true}')),
            observer=observer, stage="hr_decision",
        )
        self.assertEqual(result.value, {"ok": True})
        names = [event["event"] for event in observer.events]
        self.assertEqual(names, ["llm.request", "llm.response"])
        self.assertEqual(observer.events[0]["model"], "m1")
        self.assertEqual(observer.events[0]["stage"], "hr_decision")
        self.assertIsInstance(observer.events[1]["duration_ms"], float)

    def test_timeout_emits_error_and_returns_code(self):
        """超时发出 llm.error 并返回稳定错误码。"""

        observer = _CaptureObserver()
        settings = Settings(llm_base_url="https://example.invalid", llm_model="m1",
                            llm_api_key="k")

        def transport(url, headers, body, timeout):
            """模拟底层超时。"""

            raise TimeoutError

        result = request_json(
            settings, "system", _Payload(prompt="hi"),
            transport=transport, observer=observer,
        )
        self.assertEqual(result.error_code, "llm_timeout")
        self.assertEqual(observer.events[-1]["event"], "llm.error")
        self.assertEqual(observer.events[-1]["error_code"], "llm_timeout")

    def test_raising_observer_does_not_change_result(self):
        """观察者写入抛错时，request_json 仍返回正常结果。"""

        settings = Settings(llm_base_url="https://example.invalid", llm_model="m1",
                            llm_api_key="k")
        result = request_json(
            settings, "system", _Payload(prompt="hi"),
            transport=lambda url, headers, body, timeout: (200, _success_envelope('{"ok": 1}')),
            observer=_RaisingObserver(),
        )
        self.assertEqual(result.value, {"ok": 1})


class MonitorCliTests(unittest.TestCase):
    """验证 doctor monitor 运行、脱敏输出与跨工作流 --latest 选择。"""

    def _write_run(self, root: str, operation_id: str, workflow: str) -> None:
        """写入一次带运行与节点事件以及敏感尝试的合成运行。"""

        journal = monitor.Journal(operation_id, root=root)
        journal.emit("run.start", workflow=workflow, status="running")
        journal.emit("node.start", node="scan_list")
        journal.emit("node.end", node="scan_list", status="ok", duration_ms=5.0)
        journal.emit("llm.request", model="m1", stage="hr_decision", status="inflight")
        journal.emit("llm.response", model="m1", stage="hr_decision", status="ok",
                     duration_ms=9.0)
        journal.emit("run.end", workflow=workflow, status="completed", exit_code=0,
                     duration_ms=20.0)
        journal.emit("summary", workflow=workflow, status="completed",
                     chat_body="LEAK-聊天正文")

    def test_json_report_is_sanitized_and_contains_latency(self):
        """JSON 输出可解析、含耗时分布，且不含被丢弃的正文尝试。"""

        with tempfile.TemporaryDirectory() as directory:
            self._write_run(directory, "new-jobs-1", "new_jobs")
            stream = io.StringIO()
            code = run_monitor(operation="new-jobs-1", as_json=True, summary=True,
                               root=directory, output=stream)
            self.assertEqual(code, 0)
            payload = json.loads(stream.getvalue())
            self.assertEqual(payload["operation_id"], "new-jobs-1")
            self.assertEqual(payload["workflow"], "new_jobs")
            self.assertTrue(payload["run"]["finished"])
            self.assertIn("by_node", payload["latency"])
            # 已结束运行用 run.end 的 duration_ms，且新增字段稳定存在。
            self.assertEqual(payload["elapsed_ms"], 20.0)
            self.assertIsNotNone(payload["last_event_age_ms"])
            self.assertGreaterEqual(payload["last_event_age_ms"], 0.0)
            self.assertIsInstance(payload["reason_distribution"], list)
            for step in payload["recent_steps"]:
                self.assertIn("reason", step)
                self.assertIn("count", step)
            self.assertNotIn("LEAK-聊天正文", stream.getvalue())

    def test_text_report_sanitized(self):
        """文本视图包含状态与步骤，且不含被丢弃的正文尝试。"""

        with tempfile.TemporaryDirectory() as directory:
            self._write_run(directory, "unread-1", "unread_messages")
            stream = io.StringIO()
            code = run_monitor(operation="unread-1", summary=True, root=directory, output=stream)
            self.assertEqual(code, 0)
            text = stream.getvalue()
            self.assertIn("operation: unread-1", text)
            self.assertIn("recent steps", text)
            self.assertNotIn("LEAK-聊天正文", text)

    def test_latest_selects_most_recent_across_workflows(self):
        """--latest 不区分 workflow，选出最近写入的任意运行。"""

        with tempfile.TemporaryDirectory() as directory:
            self._write_run(directory, "new-jobs-older", "new_jobs")
            # 后写的一次修改时间更晚。
            self._write_run(directory, "cleanup-newer", "message_cleanup")
            selection = select_run(latest=True, root=directory)
            self.assertEqual(selection.operation_id, "cleanup-newer")
            self.assertEqual(selection.events[0]["workflow"], "message_cleanup")

    def test_stop_request_from_cli_writes_sentinel(self):
        """--stop-request 为选中运行写入停止哨兵。"""

        with tempfile.TemporaryDirectory() as directory:
            self._write_run(directory, "op-stop-cli", "new_jobs")
            stream = io.StringIO()
            code = run_monitor(operation="op-stop-cli", stop_request=True,
                               root=directory, output=stream)
            self.assertEqual(code, 0)
            self.assertTrue(monitor.stop_requested("op-stop-cli", root=directory))

    def test_missing_operation_reports_failure(self):
        """指定不存在的 operation 时返回失败退出码。"""

        with tempfile.TemporaryDirectory() as directory:
            stream = io.StringIO()
            code = run_monitor(operation="does-not-exist", as_json=True,
                               root=directory, output=stream)
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(stream.getvalue())["reason"], "operation_not_found")


class MonitorDisplayDetailTests(unittest.TestCase):
    """验证原因/计数/阶段回退、耗时头部与候选事件原因分布（清理类运行）。"""

    def _selection(self, operation_id: str, events: list[dict]) -> object:
        """把合成事件包装成 build_report 需要的选择对象。"""

        return type("Sel", (), {
            "operation_id": operation_id, "path": Path("x"), "events": tuple(events),
        })()

    def _cleanup_events(self) -> list[dict]:
        """构造扫描中的清理类事件：逐屏 scan.screen 与带 reason 的 candidate。"""

        events: list[dict] = [
            {"event": "run.start", "workflow": "message_cleanup", "status": "running",
             "ts_mono": 100.0},
            {"event": "open_messages", "status": "ok", "ts_mono": 100.5},
            {"event": "scan.screen", "count": 1, "status": "continue", "ts_mono": 101.0},
        ]
        for _ in range(5):
            events.append({"event": "candidate", "status": "not_eligible",
                           "reason": "too_recent", "ts_mono": 101.1})
        events.append({"event": "candidate", "status": "not_eligible",
                       "reason": "identity_ambiguous", "ts_mono": 101.2})
        events.append({"event": "candidate", "status": "expired",
                       "reason": "eligible", "ts_mono": 101.3})
        events.append({"event": "scan.screen", "count": 2, "status": "continue",
                       "ts_mono": 102.0})
        events.append({"event": "candidate", "status": "not_eligible",
                       "reason": "too_recent", "ts_mono": 102.1})
        events.append({"event": "scan.screen", "count": 3, "status": "continue",
                       "ts_mono": 103.0})
        return events

    def test_cleanup_stage_reason_count_and_distribution(self):
        """无 node 事件时阶段回退到最近 scan.screen，recent steps 带 reason/count。"""

        report = build_report(self._selection("cleanup-1", self._cleanup_events()), steps=8)
        self.assertEqual(report["current_stage"], "scan.screen count=3")
        steps = report["recent_steps"]
        self.assertTrue(any(item["reason"] == "too_recent" for item in steps))
        self.assertTrue(any(item["count"] is not None for item in steps))
        distribution = {
            (item["event"], item["status"], item["reason"]): item["count"]
            for item in report["reason_distribution"]
        }
        self.assertEqual(distribution[("candidate", "not_eligible", "too_recent")], 6)
        self.assertEqual(distribution[("candidate", "not_eligible", "identity_ambiguous")], 1)
        self.assertEqual(distribution[("candidate", "expired", "eligible")], 1)

    def test_cleanup_text_shows_reason_stage_and_distribution(self):
        """文本头部显示 stage/elapsed/last_event_age，并输出原因分布行。"""

        report = build_report(self._selection("cleanup-1", self._cleanup_events()), steps=8)
        stream = io.StringIO()
        render_text(report, output=stream)
        text = stream.getvalue()
        self.assertIn("stage: scan.screen count=3", text)
        self.assertIn("elapsed:", text)
        self.assertIn("last_event_age:", text)
        self.assertIn("reason=too_recent", text)
        self.assertIn("count=3", text)
        self.assertIn("candidate not_eligible/too_recent: 6", text)

    def test_elapsed_and_last_event_age_present(self):
        """扫描中运行按当前单调时刻推算已耗时与最后事件年龄。"""

        report = build_report(self._selection("cleanup-1", self._cleanup_events()), steps=8)
        self.assertIsInstance(report["elapsed_ms"], float)
        self.assertGreaterEqual(report["elapsed_ms"], 0.0)
        self.assertIsInstance(report["last_event_age_ms"], float)
        self.assertGreater(report["last_event_age_ms"], 0.0)

    def test_node_run_stage_unchanged(self):
        """有 node 事件时仍以节点名作为当前阶段，忽略后续非节点事件。"""

        events = [
            {"event": "run.start", "workflow": "new_jobs", "ts_mono": 100.0},
            {"event": "node.start", "node": "open_job", "ts_mono": 100.1},
            {"event": "node.end", "node": "open_job", "status": "ok", "ts_mono": 100.2},
            {"event": "scan.screen", "count": 9, "status": "continue", "ts_mono": 100.3},
        ]
        report = build_report(self._selection("op", events), steps=8)
        self.assertEqual(report["current_stage"], "open_job")


class DispatchObservationTests(unittest.TestCase):
    """验证工作流分派的监控提示、--monitor 实时事件与 --quiet 抑制。

    分派日志重定向到临时目录，事件全部为合成枚举，不含真实聊天、画像或路径。
    提示与 journal 都按结果 JSON 的 operation_id 对齐，避免用户看到两份不同日志。
    """

    def _dispatch(
        self, directory: str, args: argparse.Namespace, call,
    ) -> tuple[int, str, str]:
        """执行一次 dispatch_logged，返回退出码、stdout 与 stderr 文本。"""

        from cli.commands.workflow import dispatch_logged
        from workflows.monitor import dispatch_run as real_dispatch_run

        def bound(workflow: str, operation_id: str | None = None):
            """把 dispatch_run 的日志根目录固定到临时目录（调用真实实现）。"""

            return real_dispatch_run(workflow, operation_id=operation_id, root=directory)

        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch("workflows.monitor.dispatch_run", side_effect=bound):
            with patch("sys.stdout", stdout), patch("sys.stderr", stderr):
                code = dispatch_logged("new_jobs", call, args)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_start_hint_uses_latest_and_end_hint_uses_result_operation_id(self):
        """开始提示 --latest；结束按结果 operation_id 提示，且 journal 同名。"""

        args = argparse.Namespace()

        def call() -> int:
            """模拟命令：按注入的 operation_id 生成结果并输出单行 JSON。"""

            print(json.dumps(
                {"operation_id": args.operation_id, "status": "completed"},
                separators=(",", ":"),
            ))
            return 0

        with tempfile.TemporaryDirectory() as directory:
            code, stdout, stderr = self._dispatch(directory, args, call)
            journal_files = sorted(Path(directory).glob("*.jsonl"))

        self.assertEqual(code, 0)
        # stdout 仍恰好一行 JSON，且保留命令自己的 operation_id。
        self.assertEqual(len(stdout.strip().splitlines()), 1)
        self.assertEqual(json.loads(stdout)["operation_id"], args.operation_id)
        # 提示为两行中文：一句请另开终端，下一行给命令。
        lines = stderr.strip().splitlines()
        self.assertEqual(lines[0], "监控：请另开一个 CLI 终端运行：")
        self.assertEqual(lines[1], "  python -m cli doctor monitor --latest --follow")
        self.assertIn("另开一个 CLI 终端", stderr)
        # 结束提示按真实 operation_id 精确输出，同样两行中文。
        self.assertEqual(lines[-2], "监控：本次运行可另开一个 CLI 终端查看：")
        self.assertEqual(
            lines[-1],
            f"  python -m cli doctor monitor --operation {args.operation_id} --follow",
        )
        # 不再保留旧的 monitor: 前缀，开始提示的引导句恰好出现一次。
        self.assertNotIn("monitor:", stderr)
        self.assertEqual(lines.count("监控：请另开一个 CLI 终端运行："), 1)
        self.assertEqual([path.stem for path in journal_files], [args.operation_id])

    def test_monitor_hint_renders_two_lines(self) -> None:
        """构造提示时返回“引导句 + 缩进命令”两行，不添加旧前缀。"""

        from cli.commands.workflow import _monitor_hint

        self.assertEqual(
            _monitor_hint(
                "python -m cli doctor monitor --latest --follow",
                "监控：请另开一个 CLI 终端运行：",
            ),
            "监控：请另开一个 CLI 终端运行：\n"
            "  python -m cli doctor monitor --latest --follow",
        )

    def test_quiet_suppresses_default_hint(self):
        """--quiet 关闭开始与结束提示且不产生任何 stderr 输出。"""

        with tempfile.TemporaryDirectory() as directory:
            code, _stdout, stderr = self._dispatch(
                directory, argparse.Namespace(quiet=True), lambda: 0,
            )
        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")

    def test_monitor_prints_events_to_stderr_and_keeps_exit_code(self):
        """--monitor 逐行打印本次运行事件，退出码与业务返回一致。"""

        args = argparse.Namespace(monitor=True)

        def call() -> int:
            """写入两条合成节点事件并输出单行 JSON。"""

            journal = monitor.current_journal()
            journal.emit("node.start", node="scan_list", status="running")
            journal.emit("node.end", node="scan_list", status="ok", duration_ms=5.0)
            print(json.dumps({"operation_id": args.operation_id}))
            return 0

        with tempfile.TemporaryDirectory() as directory:
            code, stdout, stderr = self._dispatch(directory, args, call)

        self.assertEqual(code, 0)
        self.assertEqual(len(stdout.strip().splitlines()), 1)
        self.assertIn("node.start scan_list", stderr)
        self.assertIn("node.end scan_list ok 5.0ms", stderr)
        # 开始/结束提示与实时事件都在 stderr，不进入 stdout。
        self.assertIn("doctor monitor --latest --follow", stderr)

    def test_quiet_with_monitor_still_streams_events(self):
        """--quiet 与 --monitor 同时传入时静默提示但仍显式流式打印事件。"""

        def call() -> int:
            """写入一条合成事件。"""

            monitor.current_journal().emit("node.start", node="scan_list")
            return 3

        with tempfile.TemporaryDirectory() as directory:
            code, _stdout, stderr = self._dispatch(
                directory, argparse.Namespace(monitor=True, quiet=True), call,
            )
        self.assertEqual(code, 3)
        self.assertNotIn("doctor monitor", stderr)
        self.assertIn("node.start scan_list", stderr)

    def test_journal_read_failure_does_not_change_result(self):
        """事件读取失败时 --monitor 静默降级，不改变业务退出码。"""

        with tempfile.TemporaryDirectory() as directory:
            with patch("workflows.monitor.read_events", side_effect=OSError("boom")):
                code, _stdout, stderr = self._dispatch(
                    directory, argparse.Namespace(monitor=True), lambda: 7,
                )
        self.assertEqual(code, 7)
        self.assertIn("doctor monitor --latest --follow", stderr)

    def test_monitor_output_is_sanitized(self):
        """--monitor 输出只含枚举与耗时，不含正文、路径或姓名。"""

        def call() -> int:
            """写入一条带敏感尝试的事件后返回成功。"""

            monitor.current_journal().emit(
                "node.end", node="scan_list", status="ok",
                chat_body="LEAK-聊天正文", secret_path="C:\\Users\\real\\profile.json",
            )
            return 0

        with tempfile.TemporaryDirectory() as directory:
            code, _stdout, stderr = self._dispatch(
                directory, argparse.Namespace(monitor=True), call,
            )
        self.assertEqual(code, 0)
        self.assertNotIn("LEAK-聊天正文", stderr)
        self.assertNotIn("profile.json", stderr)
        self.assertNotIn(directory, stderr)


if __name__ == "__main__":
    unittest.main()
