"""只读观察工作流运行事件日志（doctor monitor），并支持写入停止哨兵。

观察器只读：不写业务库、不操作设备、不调用模型。它读取
``workflows.monitor.Journal`` 写入的 ``data/logs/monitor/<operation_id>.jsonl``，
按 operation ID 或 ``--latest`` 选择一次运行（不区分 workflow），汇总当前阶段、
活跃节点/分支、在途 LLM 调用、最近步骤、耗时分布与错误，并可渲染为文本或 JSON。
``--stop-request`` 仅写入停止哨兵文件，实际停止在运行中的节点边界生效。
"""

from __future__ import annotations

import json
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

from workflows import monitor


@dataclass(frozen=True)
class MonitorSelection:
    """描述一次被选中的运行：operation ID、事件文件与原始事件。"""

    operation_id: str
    path: Path
    events: tuple[dict[str, Any], ...] = field(default_factory=tuple)


def _normalize_path(value: str | Path | None) -> Path:
    """把监控根目录规整为绝对路径；空值使用默认忽略目录。"""

    return Path(value) if value is not None else monitor.default_monitor_root()


def select_run(
    operation: str | None = None,
    *,
    latest: bool = False,
    root: str | Path | None = None,
) -> MonitorSelection:
    """按 operation ID 或 latest 选择一次运行；找不到时抛 ``MonitorError``。

    不区分 workflow：任何工作流写入的事件文件都可被选中，证明监控是通用层。
    """

    base = _normalize_path(root)
    if operation:
        safe = "".join(
            character for character in str(operation)
            if character.isalnum() or character in "-_."
        )
        path = base / f"{safe}.jsonl"
        if not path.exists():
            raise monitor.MonitorError("operation_not_found")
        return MonitorSelection(
            operation_id=safe, path=path, events=tuple(monitor.read_events(path)),
        )
    if not latest and operation is None:
        # 既未指定 operation 也未要求 latest：默认选最近一次，方便直接观察。
        latest = True
    chosen = monitor.latest_run_path(base) if latest else None
    if chosen is None:
        raise monitor.MonitorError("no_runs_found")
    return MonitorSelection(
        operation_id=chosen.stem, path=chosen, events=tuple(monitor.read_events(chosen)),
    )


def _last(events: list[dict[str, Any]], names: tuple[str, ...]) -> dict[str, Any] | None:
    """返回匹配事件名列表中最后一条事件。"""

    for record in reversed(events):
        if record.get("event") in names:
            return record
    return None


# 汇总分布时只聚合每行都会重复写入的候选事件，避免只看到最后几条重复行误判全貌。
_DISTRIBUTION_EVENTS = frozenset({"candidate"})
# 这些元事件只标识运行边界，不能作为无 node 事件时的当前阶段回退描述。
_META_EVENTS = frozenset({"run.start", "run.end", "summary"})
# 清理点事件只表示最近活动，不参与开始/结束配对；重复候选不作为活动。
_POINT_ACTIVITY_EVENTS = frozenset({
    "open_messages", "filter_apply", "seek_oldest", "scan.screen",
    "reserve", "delete.start", "delete.result", "guard.stop",
})


def _as_number(value: Any) -> float | None:
    """把事件字段收敛为 float；bool、缺失或非数值返回 None。"""

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _describe_event(record: dict[str, Any]) -> str:
    """把一条事件压缩为不含正文/路径的阶段描述（事件名加可选标识与计数）。"""

    event = str(record.get("event") or "-")
    detail = record.get("step") or record.get("phase") or record.get("stage")
    text = f"{event} {detail}" if detail is not None else event
    count = record.get("count")
    if isinstance(count, int) and not isinstance(count, bool):
        text = f"{text} count={count}"
    return text


def _recent_stage(events: list[dict[str, Any]]) -> str | None:
    """无 node 事件时，用最近一条有意义事件的描述作为当前阶段。"""

    for record in reversed(events):
        if record.get("event") in _META_EVENTS:
            continue
        return _describe_event(record)
    return None


def _reason_distribution(
    events: list[dict[str, Any]], *, limit: int = 6,
) -> list[dict[str, Any]]:
    """按 (event, status, reason) 汇总重复候选事件，按次数降序取前若干条。"""

    counts: dict[tuple[str, str, str], int] = {}
    for record in events:
        event = record.get("event")
        if event not in _DISTRIBUTION_EVENTS:
            continue
        key = (
            str(event),
            str(record.get("status") or "-"),
            str(record.get("reason") or "-"),
        )
        counts[key] = counts.get(key, 0) + 1
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return [
        {"event": event, "status": status, "reason": reason, "count": count}
        for (event, status, reason), count in ordered[:limit]
    ]


def _elapsed_ms(
    run_start: dict[str, Any], run_end: dict[str, Any] | None, now_mono: float,
) -> float | None:
    """返回运行已耗时：运行中用当前单调时刻减起点，已结束优先用 run.end 耗时。"""

    if run_end is not None:
        duration = _as_number(run_end.get("duration_ms"))
        if duration is not None:
            return round(duration, 3)
        start = _as_number(run_start.get("ts_mono"))
        end = _as_number(run_end.get("ts_mono"))
        if start is not None and end is not None:
            return round(max(0.0, end - start) * 1000.0, 3)
        return None
    start = _as_number(run_start.get("ts_mono"))
    if start is None:
        return None
    return round(max(0.0, now_mono - start) * 1000.0, 3)


def _last_event_age_ms(events: list[dict[str, Any]], now_mono: float) -> float | None:
    """返回距最后一条事件已过去的毫秒数；无事件或缺时间戳时返回 None。"""

    if not events:
        return None
    timestamp = _as_number(events[-1].get("ts_mono"))
    if timestamp is None:
        return None
    return round(max(0.0, now_mono - timestamp) * 1000.0, 3)


def _format_duration_ms(value: float | None) -> str:
    """把毫秒渲染为易读秒数：不足 60s 显示小数秒，否则显示分秒。"""

    if value is None:
        return "-"
    total_s = float(value) / 1000.0
    if total_s < 60.0:
        return f"{total_s:.1f}s"
    minutes = int(total_s // 60)
    seconds = total_s - minutes * 60
    return f"{minutes}m{seconds:.0f}s"


def _active_nodes(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """配对 node.start/node.end，返回仍未结束的活跃节点（含分支与线程）。"""

    open_nodes: dict[tuple[str, str], dict[str, Any]] = {}
    for record in events:
        event = record.get("event")
        key = (str(record.get("node")), str(record.get("thread")))
        if event == "node.start":
            open_nodes[key] = record
        elif event == "node.end":
            open_nodes.pop(key, None)
    active = []
    for record in open_nodes.values():
        active.append({
            "node": record.get("node"),
            "branch": record.get("branch"),
            "thread": record.get("thread"),
        })
    return active


def _inflight_llm(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按线程配对 llm.request / llm.response|llm.error，返回在途 LLM 调用。"""

    open_calls: dict[str, dict[str, Any]] = {}
    for record in events:
        event = record.get("event")
        thread = str(record.get("thread"))
        if event == "llm.request":
            open_calls[thread] = record
        elif event in {"llm.response", "llm.error"}:
            open_calls.pop(thread, None)
    now = time.monotonic()
    inflight = []
    for record in open_calls.values():
        started = record.get("ts_mono")
        elapsed = None
        if isinstance(started, (int, float)) and not isinstance(started, bool):
            elapsed = round((now - float(started)) * 1000.0, 3)
        inflight.append({
            "stage": record.get("stage"),
            "model": record.get("model"),
            "thread": record.get("thread"),
            "elapsed_ms": elapsed,
            "image_bytes": record.get("image_bytes"),
        })
    return inflight


def _errors(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """收集带错误码的事件（llm.error、node.end error、guard.stop 等）。"""

    found = []
    for record in events:
        if record.get("event") in {"llm.error", "guard.stop"} or (
            record.get("event") == "node.end" and record.get("status") == "error"
        ):
            found.append({
                "event": record.get("event"),
                "node": record.get("node"),
                "error_code": record.get("error_code") or record.get("reason"),
                "status": record.get("status"),
            })
    return found


def _phase_timeline(events: list[dict[str, Any]], branch: bool) -> list[dict[str, Any]]:
    """把节点（或分支）事件整理为带起止的区间，供观察重叠并行分支。"""

    starts: dict[str, dict[str, Any]] = {}
    intervals: list[dict[str, Any]] = []
    for record in events:
        if branch and not record.get("branch"):
            continue
        key = str(record.get("branch") if branch else record.get("node"))
        if record.get("event") == "node.start":
            starts[key] = record
        elif record.get("event") == "node.end":
            start = starts.pop(key, None)
            start_mono = start.get("ts_mono") if start else None
            end_mono = record.get("ts_mono")
            intervals.append({
                "name": key,
                "branch": record.get("branch"),
                "thread": record.get("thread"),
                "start": start_mono,
                "end": end_mono,
                "duration_ms": record.get("duration_ms"),
                "status": record.get("status"),
            })
    return intervals


_ISSUE_PRIORITY = {
    "action_result_unknown": 1, "delete_result_unknown": 1, "delete_result_unconfirmed": 1,
    "audit_reservation_failed": 2, "filter_state_unknown_or_failed": 2,
    "llm_error": 3, "node_error": 3, "phase_error": 3, "step_error": 3,
    "stopped": 4, "paused": 4, "timeout": 4, "budget_exhausted": 4, "scan_incomplete": 4,
    "counts_inconsistent": 5, "workflow_failed": 6,
}
_NEXT_ACTION = {
    1: "核对该动作的设备证据与业务审计；确认前不要重放。",
    2: "先核对安全状态（审计/筛选/身份）后再继续。",
    3: "查看对应运行错误并保留现场。",
    4: "按停止原因检查运行证据；不要自动继续。",
    5: "核对计数矛盾，依据已标为 inconsistent。",
    6: "查看工作流失败原因并保留现场。",
}

_WORKFLOW_COUNTS = monitor.SUMMARY_COUNTS
_ACTION_HASH = re.compile(r"[0-9a-fA-F]{16}")


def _valid_action(value: Any) -> bool:
    """判断事件身份是否为 monitor 合同使用的短哈希。"""

    return isinstance(value, str) and _ACTION_HASH.fullmatch(value) is not None


def _safe_token(value: Any) -> str | None:
    """仅保留短小稳定的枚举标签，过滤哈希、路径及自由文本。"""

    if not isinstance(value, str) or len(value) > 64 or _valid_action(value):
        return None
    if not re.fullmatch(r"[A-Za-z0-9_.:-]+", value):
        return None
    return value


def _cleanup_summary(events: list[dict[str, Any]], summary: dict[str, Any] | None,
                     issues: Counter[str]) -> tuple[dict[str, Any], bool, bool, str | None]:
    """按可靠 action 哈希归并清理候选和删除事件，返回摘要及诊断事实。"""

    candidates: dict[str, set[str]] = defaultdict(set)
    unkeyed_rows = 0
    event_rows = 0
    candidate_conflicts = 0
    invalid_delete_events = 0
    dispatched: set[str] = set()
    terminals: dict[str, set[str]] = defaultdict(set)
    eligible: set[str] = set()
    unsupported: set[str] = set()

    for record in events:
        event = record.get("event")
        if event == "candidate":
            event_rows += 1
            action = record.get("action")
            reason = record.get("reason")
            if reason == "identity_incomplete" or not _valid_action(action):
                unkeyed_rows += 1
                continue
            classifications = candidates[action]
            if isinstance(reason, str):
                classifications.add(reason)
        elif isinstance(event, str) and event.startswith("delete."):
            action = record.get("action")
            if not _valid_action(action):
                invalid_delete_events += 1
                continue
            if event == "delete.start":
                dispatched.add(action)
            elif event == "delete.result" and record.get("status") in {
                    "deleted", "not_performed", "unknown"}:
                terminals[action].add(record["status"])

    for action, classes in candidates.items():
        if len(classes) > 1:
            candidate_conflicts += 1
        if "eligible" in classes:
            eligible.add(action)
        if "unsupported_kind" in classes:
            unsupported.add(action)
    if candidate_conflicts:
        issues["counts_inconsistent"] += candidate_conflicts
    conflicts = sum(len(states) > 1 for states in terminals.values())
    if conflicts:
        issues["counts_inconsistent"] += conflicts
    if invalid_delete_events:
        issues["counts_inconsistent"] += invalid_delete_events

    deleted = sum(states == {"deleted"} for states in terminals.values())
    not_performed = sum(states == {"not_performed"} for states in terminals.values())
    unknown = sum("unknown" in states for states in terminals.values())
    unconfirmed = len(dispatched - terminals.keys())
    counts = summary.get("counts") if summary and isinstance(summary.get("counts"), dict) else {}
    summary_deleted = counts.get("deleted")
    summary_unknown = counts.get("unknown")
    summary_not_performed = counts.get("not_performed")
    contradictions = 0
    summary_eligible = counts.get("eligible_conversations")
    if candidates and isinstance(summary_eligible, int) and not isinstance(summary_eligible, bool):
        if summary_eligible != len(eligible):
            contradictions += 1
    if terminals:
        for observed, reported in ((deleted, summary_deleted), (unknown, summary_unknown),
                                   (not_performed, summary_not_performed)):
            if isinstance(reported, int) and not isinstance(reported, bool) and reported != observed:
                contradictions += 1
    if len(dispatched) > len(eligible):
        contradictions += 1
    if contradictions:
        issues["counts_inconsistent"] += contradictions

    scan_complete = counts.get("scan_complete") if isinstance(counts.get("scan_complete"), bool) else None
    run_end = _last(events, ("run.end",))
    stopped = any(record.get("event") == "guard.stop" for record in events)
    if summary and (summary.get("status") in {"stopped", "timeout", "budget_exhausted"}
                    or summary.get("reason") in {"stopped", "timeout", "budget_exhausted"}):
        stopped = True
    stop_reason = (run_end or {}).get("reason") if run_end else None
    if run_end and run_end.get("status") in {"failed", "timeout", "stopped"}:
        stopped = True
        stop_reason = stop_reason or run_end.get("status")
    if summary and isinstance(summary.get("reason"), str):
        stop_reason = summary.get("reason") or stop_reason

    if unknown:
        status = "partial_unknown"
    elif unconfirmed:
        status = "partial_unconfirmed"
    elif run_end is None:
        status = "running"
    elif not (deleted or not_performed or unknown
              or any(isinstance(counts.get(key), int) and not isinstance(counts.get(key), bool)
                     and counts.get(key) > 0 for key in ("deleted", "not_performed", "unknown"))) and (
            run_end.get("status") in {"failed", "timeout", "stopped"}
            or (summary and summary.get("status") in {"failed", "error"})):
        status = "failed"
    elif stopped:
        status = "stopped"
    elif scan_complete is not True or eligible - dispatched:
        status = "partial"
    else:
        status = "completed"

    candidate_summary = {
        "event_rows": event_rows,
        "unique_identified_candidates": len(candidates),
        "unkeyed_candidate_rows": unkeyed_rows,
        "eligible": len(eligible),
        "unsupported_kind": len(unsupported),
        "classification_conflicts": candidate_conflicts,
    }
    delete_summary = {
        "dispatched": len(dispatched), "deleted": deleted,
        "not_performed": not_performed, "unknown": unknown,
        "unconfirmed": unconfirmed,
        "not_dispatched": len(eligible - dispatched),
    }
    audit_failed = counts.get("audit_failed")
    basis_partial = bool(unkeyed_rows or invalid_delete_events or unconfirmed or summary is None
                         or run_end is None or scan_complete is not True)
    basis_inconsistent = bool(candidate_conflicts or conflicts or contradictions or invalid_delete_events)
    result = {
        "present": summary is not None,
        "status": status,
        "reason": _safe_token(stop_reason),
        "counts": {key: counts[key] for key in _WORKFLOW_COUNTS["message_cleanup"] if key in counts},
        "dry_run": counts.get("dry_run") if isinstance(counts.get("dry_run"), bool) else None,
        "scan_complete": scan_complete,
        "candidate_summary": candidate_summary,
        **delete_summary,
        "audit_failed": audit_failed if isinstance(audit_failed, int) and not isinstance(audit_failed, bool) else None,
        "counts_inconsistent": bool(contradictions or conflicts or candidate_conflicts),
    }
    if invalid_delete_events:
        result["invalid_identity_events"] = invalid_delete_events
    return result, basis_partial, basis_inconsistent, status


def _activity(events: list[dict[str, Any]]) -> dict[str, Any]:
    """按事件时间配对活动，优先显示最近未闭合活动，且不输出 action 身份哈希。"""

    open_activities: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    latest = {"kind": None, "name": None, "status": None}
    ordered = sorted(enumerate(events), key=lambda item: (
        _as_number(item[1].get("ts_mono"))
        if _as_number(item[1].get("ts_mono")) is not None else item[0]
    ))
    for _, record in ordered:
        event = record.get("event", "")
        if event in _POINT_ACTIVITY_EVENTS:
            status = record.get("status")
            if status is None and event in {"delete.start", "reserve"}:
                status = "running"
            latest = {"kind": "step", "name": event, "status": status}
            continue
        if event == "action":
            kind, ending = "action", True
        elif event in {"node.start", "node.end", "phase.start", "phase.end",
                       "step.start", "step.end", "llm.request", "llm.response", "llm.error"}:
            kind, suffix = event.split(".")
            ending = suffix in {"end", "response", "error"}
        else:
            continue
        name = record.get("stage") if kind == "llm" else record.get(kind)
        if kind == "action":
            name = record.get("step") or record.get("node") or record.get("stage") or "action"
        key = (kind, name, record.get("thread"), record.get("branch"))
        activity = {"kind": kind, "name": name, "status": record.get("status")}
        if ending:
            for index in range(len(open_activities) - 1, -1, -1):
                if open_activities[index][0] == key:
                    open_activities.pop(index)
                    break
            latest = activity
        else:
            activity["status"] = record.get("status") or "running"
            open_activities.append((key, activity))
    return open_activities[-1][1] if open_activities else latest


def _diagnosis(events: list[dict[str, Any]], finished: bool) -> dict[str, Any]:
    """归约通用诊断和四类工作流白名单业务摘要。"""

    summary = _last(events, ("summary",))
    workflow = (summary or {}).get("workflow") or (_last(events, ("run.start",)) or {}).get("workflow")
    source_counts = summary.get("counts") if summary and isinstance(summary.get("counts"), dict) else {}
    count_keys = _WORKFLOW_COUNTS.get(workflow, tuple(source_counts))
    counts = {
        key: source_counts[key] for key in count_keys
        if key in source_counts and isinstance(source_counts[key], (int, bool))
    }
    issues: Counter[str] = Counter()
    partial = not finished or summary is None or not counts
    inconsistent = False
    dispatched: set[str] = set()
    results: dict[str, set[str]] = {}
    for record in events:
        event, status = record.get("event", ""), record.get("status")
        code = None
        if event == "delete.result" and status == "unknown":
            code = "delete_result_unknown"
        elif event == "step.end" and status == "unknown":
            code = "action_result_unknown"
        elif event == "reserve" and status == "failed":
            code = "audit_reservation_failed"
        elif event == "llm.error":
            code = "llm_error"
        elif event == "node.end" and status == "error":
            code = "node_error"
        elif event == "phase.end" and status in {"failed", "error", "unknown"}:
            code = "phase_error"
        elif event == "step.end" and status in {"failed", "error"}:
            code = "step_error"
        elif event == "guard.stop":
            code = "stopped"
        elif event == "run.end" and summary is None and status in {"failed", "timeout"}:
            code = "workflow_failed"
            if status == "timeout":
                issues["timeout"] += 1
        if code:
            issues[code] += 1
        values = [record.get("count")]
        if isinstance(record.get("counts"), dict):
            values.extend(record["counts"].values())
        negative = sum(isinstance(value, (int, float)) and value < 0 for value in values)
        if negative:
            inconsistent = True
            issues["counts_inconsistent"] += negative
        if workflow != "message_cleanup" and isinstance(event, str) and event.startswith("delete."):
            action = record.get("action")
            if (workflow != "message_cleanup" and event == "delete.result" and isinstance(action, str) and action
                    and status in {"deleted", "not_performed", "unknown"}):
                previous = results.setdefault(action, set())
                if previous and status not in previous:
                    inconsistent = True
                    issues["counts_inconsistent"] += 1
                previous.add(status)
            if not _valid_action(action):
                partial = True
                continue
            if event == "delete.start":
                dispatched.add(action)
    if summary is not None and isinstance(summary.get("status"), str):
        summary_issue = {
            "paused": "paused",
            "stopped": "stopped",
            "failed": "workflow_failed",
            "error": "workflow_failed",
            "timeout": "timeout",
        }.get(summary["status"])
        if summary_issue is not None and not issues[summary_issue]:
            issues[summary_issue] = 1
    partial = partial or bool(dispatched - results.keys())
    cleanup = None
    if workflow == "message_cleanup":
        cleanup, cleanup_partial, cleanup_inconsistent, _ = _cleanup_summary(events, summary, issues)
        partial = partial or cleanup_partial
        inconsistent = inconsistent or cleanup_inconsistent
    basis = "inconsistent" if inconsistent else "partial" if partial else "complete"
    ordered = sorted(issues, key=lambda code: (_ISSUE_PRIORITY[code], -issues[code], code))
    items = [{"code": code, "count": issues[code]} for code in ordered]
    primary = items[0] if items else None
    attention = any(_ISSUE_PRIORITY[code] in {1, 2, 3, 5, 6} for code in issues)
    workflow_summary: dict[str, Any] = {
        "present": summary is not None,
        "status": _safe_token(summary.get("status")) if summary else None,
        "reason": _safe_token(summary.get("reason")) if summary else None,
        "counts": counts,
    }
    if cleanup is not None:
        workflow_summary.update(cleanup)
    elif workflow == "chat_shortcut":
        step_end = _last(events, ("step.end",))
        step = _safe_token((step_end or {}).get("step"))
        action = _safe_token((step_end or {}).get("action"))
        workflow_summary.update({
            "action": action,
            "step": step,
            "step_status": (step_end or {}).get("status"),
            "clicks": counts.get("clicks"),
        })
    return {
        "health": "attention" if attention else "incomplete"
        if issues or basis != "complete" or not finished else "ok",
        "activity": _activity(events),
        "progress": {"known": bool(counts), "counts": counts},
        "workflow_summary": workflow_summary,
        "primary_issue": primary,
        "issues": items,
        "basis": basis,
        "next_action": _NEXT_ACTION[_ISSUE_PRIORITY[primary["code"]]] if primary else "无。",
    }


def build_report(
    selection: MonitorSelection, *, steps: int = 8, include_summary: bool = True,
) -> dict[str, Any]:
    """把一次运行整理为稳定、脱敏的观察字典，供文本与 JSON 共用。"""

    events = list(selection.events)
    now_mono = time.monotonic()
    run_start = _last(events, ("run.start",)) or {}
    run_end = _last(events, ("run.end",))
    last_node = _last(events, ("node.end", "node.start"))
    workflow = run_start.get("workflow") or (
        _last(events, ("summary",)) or {}
    ).get("workflow")
    if last_node is not None:
        current_stage = last_node.get("node") or last_node.get("stage")
    else:
        current_stage = _recent_stage(events)
    report: dict[str, Any] = {
        "schema_version": "1",
        "operation_id": selection.operation_id,
        "workflow": workflow,
        "elapsed_ms": _elapsed_ms(run_start, run_end, now_mono),
        "last_event_age_ms": _last_event_age_ms(events, now_mono),
        "run": {
            "started": bool(run_start),
            "finished": run_end is not None,
            "status": run_end.get("status") if run_end else "running",
            "reason": _safe_token(run_end.get("reason")) if run_end else None,
            "exit_code": run_end.get("exit_code") if run_end else None,
            "duration_ms": run_end.get("duration_ms") if run_end else None,
        },
        "current_stage": current_stage,
        "active_nodes": _active_nodes(events),
        "inflight_llm": _inflight_llm(events),
        "errors": _errors(events),
        "recent_steps": [
            {
                "event": record.get("event"),
                "node": record.get("node"),
                "branch": record.get("branch"),
                "status": record.get("status"),
                "reason": record.get("reason"),
                "count": record.get("count"),
                "duration_ms": record.get("duration_ms"),
            }
            for record in events[-max(1, steps):]
        ],
        "reason_distribution": _reason_distribution(events),
        "event_count": len(events),
    }
    report.update(_diagnosis(events, run_end is not None))
    if include_summary:
        report["latency"] = {
            "by_node": monitor.latency_summary(events, key="node"),
            "by_branch": monitor.latency_summary(
                [record for record in events if record.get("branch")], key="branch",
            ),
        }
        report["timeline"] = _phase_timeline(events, branch=True)
    return report


def render_text(report: dict[str, Any], *, summary: bool = False, output: TextIO) -> None:
    """以人类可读文本输出观察结果；不含聊天正文、提示词或路径。"""

    run = report.get("run", {})
    print(f"operation: {report.get('operation_id')}  workflow: {report.get('workflow') or '-'}", file=output)
    print(
        f"status: {run.get('status')}  finished: {run.get('finished')}  "
        f"health: {report.get('health')}  events: {report.get('event_count')}  "
        f"elapsed: {_format_duration_ms(report.get('elapsed_ms'))}  "
        f"last_event_age: {_format_duration_ms(report.get('last_event_age_ms'))}",
        file=output,
    )
    if run.get("exit_code") is not None:
        print(f"exit_code: {run.get('exit_code')}  duration_ms: {run.get('duration_ms')}", file=output)

    activity = report.get("activity") or {}
    print(
        f"activity: {activity.get('kind') or '-'} {activity.get('name') or '-'} "
        f"{activity.get('status') or '-'}  stage: {report.get('current_stage') or '-'}",
        file=output,
    )
    progress = report.get("progress") or {}
    print(f"progress: {progress.get('counts') if progress.get('known') else '未知'}", file=output)
    active = report.get("active_nodes") or []
    if active:
        print("active nodes:", file=output)
        for item in active:
            branch = f" [{item['branch']}]" if item.get("branch") else ""
            print(f"  {item['node']}{branch} (thread={item.get('thread')})", file=output)

    inflight = report.get("inflight_llm") or []
    if inflight:
        print("inflight llm:", file=output)
        for item in inflight:
            print(
                f"  {item.get('stage') or '-'} model={item.get('model') or '-'} "
                f"elapsed_ms={item.get('elapsed_ms')}",
                file=output,
            )

    workflow_summary = report.get("workflow_summary") or {}
    if workflow_summary.get("present"):
        print(
            f"workflow summary: status={workflow_summary.get('status')} "
            f"reason={workflow_summary.get('reason')} counts={workflow_summary.get('counts')}",
            file=output,
        )
        if report.get("workflow") == "chat_shortcut":
            print(
                f"  action={workflow_summary.get('action') or '-'} "
                f"step={workflow_summary.get('step') or '-'} "
                f"step_status={workflow_summary.get('step_status') or '-'} "
                f"clicks={workflow_summary.get('clicks')}", file=output,
            )
        if report.get("workflow") == "message_cleanup":
            print(
                f"  dry_run={workflow_summary.get('dry_run')} "
                f"scan_complete={workflow_summary.get('scan_complete')} "
                f"candidates={workflow_summary.get('candidate_summary')} "
                f"deletions={{'dispatched': {workflow_summary.get('dispatched')}, "
                f"'deleted': {workflow_summary.get('deleted')}, "
                f"'not_performed': {workflow_summary.get('not_performed')}, "
                f"'unknown': {workflow_summary.get('unknown')}, "
                f"'unconfirmed': {workflow_summary.get('unconfirmed')}, "
                f"'not_dispatched': {workflow_summary.get('not_dispatched')}}} "
                f"audit_failed={workflow_summary.get('audit_failed')}", file=output,
            )
    else:
        print("workflow summary: 未记录", file=output)
    print(f"primary issue: {report.get('primary_issue') or '无'}  basis: {report.get('basis')}", file=output)
    print(f"next action: {report.get('next_action')}", file=output)

    print("recent steps:", file=output)
    for item in report.get("recent_steps") or []:
        branch = f" [{item['branch']}]" if item.get("branch") else ""
        parts = [str(item.get("event")), f"{item.get('node') or '-'}{branch}"]
        if item.get("status"):
            parts.append(str(item.get("status")))
        if item.get("reason") is not None:
            parts.append(f"reason={item.get('reason')}")
        if item.get("count") is not None:
            parts.append(f"count={item.get('count')}")
        if item.get("duration_ms") is not None:
            parts.append(f"{item.get('duration_ms')}ms")
        print("  " + " ".join(parts), file=output)

    distribution = report.get("reason_distribution") or []
    if distribution:
        print("reason distribution:", file=output)
        for item in distribution:
            print(
                f"  {item.get('event')} {item.get('status')}/{item.get('reason')}: "
                f"{item.get('count')}",
                file=output,
            )

    errors = report.get("errors") or []
    if errors:
        print("last errors:", file=output)
        for item in errors[-5:]:
            print(f"  {item.get('event')} {item.get('node') or '-'}: {item.get('error_code')}", file=output)

    if summary:
        latency = report.get("latency") or {}
        for label, group in (("by node", latency.get("by_node")), ("by branch", latency.get("by_branch"))):
            if not group:
                continue
            print(f"latency {label}:", file=output)
            for name, stats in group.items():
                print(
                    f"  {name}: count={stats['count']} min={stats['min']} "
                    f"mean={stats['mean']} p50={stats['p50']} p95={stats['p95']} max={stats['max']}",
                    file=output,
                )
        timeline = report.get("timeline") or []
        if timeline:
            print("branch timeline:", file=output)
            for item in timeline:
                print(
                    f"  {item.get('name')} status={item.get('status')} "
                    f"duration_ms={item.get('duration_ms')}",
                    file=output,
                )


def _render_follow(
    selection: MonitorSelection,
    *,
    steps: int,
    summary: bool,
    output: TextIO,
    poll_interval_s: float = 0.5,
    max_wait_s: float | None = None,
) -> None:
    """边运行边刷新：反复读取事件文件，直到出现 run.end 或超时。"""

    path = selection.path
    deadline = None if max_wait_s is None else time.monotonic() + max_wait_s
    while True:
        events = monitor.read_events(path)
        snapshot = MonitorSelection(selection.operation_id, path, tuple(events))
        report = build_report(snapshot, steps=steps, include_summary=summary)
        print("\033[2J\033[H", end="", file=output)  # 清屏，便于终端连续观察
        render_text(report, summary=summary, output=output)
        if report["run"]["finished"]:
            return
        if deadline is not None and time.monotonic() >= deadline:
            return
        time.sleep(poll_interval_s)


def run_monitor(
    *,
    operation: str | None = None,
    latest: bool = False,
    follow: bool = False,
    as_json: bool = False,
    summary: bool = False,
    stop_request: bool = False,
    steps: int = 8,
    root: str | Path | None = None,
    output: TextIO | None = None,
    follow_max_wait_s: float | None = None,
) -> int:
    """执行 doctor monitor：选择运行、可选写停止哨兵，再渲染文本或 JSON。

    返回 0 成功，1 表示未找到运行或选择失败，2 表示请求停止后仍需观察的通用失败。
    """

    import sys

    stream = output or sys.stdout
    try:
        selection = select_run(operation, latest=latest, root=root)
    except monitor.MonitorError as error:
        if as_json:
            print(json.dumps({"status": "failed", "reason": error.reason}), file=stream)
        else:
            print(f"monitor: failed ({error.reason})", file=stream)
        return 1

    if stop_request:
        monitor.request_stop(selection.operation_id, root=_normalize_path(root))
        if not as_json and not follow:
            print(f"stop requested for {selection.operation_id}", file=stream)

    if follow and not as_json:
        _render_follow(
            selection, steps=steps, summary=summary, output=stream,
            max_wait_s=follow_max_wait_s,
        )
        return 0

    report = build_report(selection, steps=steps, include_summary=summary or as_json)
    if as_json:
        print(json.dumps(report, ensure_ascii=False, sort_keys=True), file=stream)
    else:
        render_text(report, summary=summary, output=stream)
    return 0


__all__ = [
    "MonitorSelection",
    "build_report",
    "render_text",
    "run_monitor",
    "select_run",
]
