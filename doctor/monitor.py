"""只读观察工作流运行事件日志（doctor monitor），并支持写入停止哨兵。

观察器只读：不写业务库、不操作设备、不调用模型。它读取
``workflows.monitor.Journal`` 写入的 ``data/logs/monitor/<operation_id>.jsonl``，
按 operation ID 或 ``--latest`` 选择一次运行（不区分 workflow），汇总当前阶段、
活跃节点/分支、在途 LLM 调用、最近步骤、耗时分布与错误，并可渲染为文本或 JSON。
``--stop-request`` 仅写入停止哨兵文件，实际停止在运行中的节点边界生效。
"""

from __future__ import annotations

import json
import time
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


def build_report(
    selection: MonitorSelection, *, steps: int = 8, include_summary: bool = True,
) -> dict[str, Any]:
    """把一次运行整理为稳定、脱敏的观察字典，供文本与 JSON 共用。"""

    events = list(selection.events)
    run_start = _last(events, ("run.start",)) or {}
    run_end = _last(events, ("run.end",))
    last_node = _last(events, ("node.end", "node.start")) or {}
    workflow = run_start.get("workflow") or (
        _last(events, ("summary",)) or {}
    ).get("workflow")
    report: dict[str, Any] = {
        "schema_version": "1",
        "operation_id": selection.operation_id,
        "workflow": workflow,
        "run": {
            "started": bool(run_start),
            "finished": run_end is not None,
            "status": run_end.get("status") if run_end else "running",
            "reason": run_end.get("reason") if run_end else None,
            "exit_code": run_end.get("exit_code") if run_end else None,
            "duration_ms": run_end.get("duration_ms") if run_end else None,
        },
        "current_stage": last_node.get("node") or last_node.get("stage"),
        "active_nodes": _active_nodes(events),
        "inflight_llm": _inflight_llm(events),
        "errors": _errors(events),
        "recent_steps": [
            {
                "event": record.get("event"),
                "node": record.get("node"),
                "branch": record.get("branch"),
                "status": record.get("status"),
                "duration_ms": record.get("duration_ms"),
            }
            for record in events[-max(1, steps):]
        ],
        "event_count": len(events),
    }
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
        f"stage: {report.get('current_stage') or '-'}  events: {report.get('event_count')}",
        file=output,
    )
    if run.get("exit_code") is not None:
        print(f"exit_code: {run.get('exit_code')}  duration_ms: {run.get('duration_ms')}", file=output)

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

    print("recent steps:", file=output)
    for item in report.get("recent_steps") or []:
        branch = f" [{item['branch']}]" if item.get("branch") else ""
        node = item.get("node") or "-"
        duration = item.get("duration_ms")
        tail = f" {duration}ms" if duration is not None else ""
        print(f"  {item.get('event')} {node}{branch} {item.get('status') or ''}{tail}", file=output)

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
