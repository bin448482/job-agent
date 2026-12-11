"""向所有工作流提供只读、append-only 的运行事件日志与停止哨兵。

本模块是通用可观测层，不绑定任何具体工作流：``Journal`` 以线程安全的方式把
``run/phase/step/action/node/llm/guard/merge/summary`` 等事件写入
``data/logs/monitor/<operation_id>.jsonl``（忽略目录），供 ``doctor monitor`` 只读
观察。日志只记录稳定的枚举、节点/分支名、耗时、计数、模型名和提示词哈希前缀，
绝不记录聊天正文、提示词原文、模型输出、姓名、本机路径或凭据。

任何写入失败都会被吞掉，不改变业务结果；停止哨兵 ``<operation_id>.stop`` 只影响
“后续动作”，不撤销已经发生的副作用。
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import math
import re
import threading
import time
import uuid
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

MONITOR_DIRNAME = ("data", "logs", "monitor")

# 只允许写入白名单字段，避免调用方误传正文/路径进入日志。
_STR_FIELDS = frozenset({
    "event", "operation_id", "workflow", "phase", "step", "action", "node",
    "branch", "thread", "status", "error_code", "model", "reason", "stage",
    "prompt_sha256_12",
})
_INT_FIELDS = frozenset({
    "attempt", "messages_count", "image_bytes", "exit_code", "count",
})
_FLOAT_FIELDS = frozenset({
    "ts_wall", "ts_mono", "duration_ms", "wait_ms",
})
_DICT_FIELDS = frozenset({"counts"})
_ALLOWED_FIELDS = _STR_FIELDS | _INT_FIELDS | _FLOAT_FIELDS | _DICT_FIELDS
_MAX_STRING = 160

SUMMARY_COUNTS: dict[str, tuple[str, ...]] = {
    "new_jobs": (
        "jobs_seen", "jobs_saved", "duplicates_skipped", "skipped_completed",
        "skipped_reconciliation", "skipped_closed", "contacts_started", "greetings_sent",
    ),
    "unread_messages": (
        "opened", "discovered", "resumed_pending", "resume_abandoned", "decisions", "evidence_saved",
        "human_tasks_created", "human_tasks_pending", "system_skipped", "unknown_skipped",
        "no_reply", "resume_performed", "resume_not_performed", "wechat_performed",
        "wechat_not_performed", "phone_performed", "phone_not_performed",
        "new_inbound_captured", "input_method_restore_failed", "skipped_below_floor",
        "skipped_pending_followup", "already_answered_skipped", "resume_stale_abandoned",
        "visual_review_skipped", "visual_review_fallback",
        "rejected_deleted", "rejected_delete_not_performed", "rejected_delete_unknown",
        "rejected_delete_not_authorized", "rejected_delete_skipped",
    ),
    "chat_shortcut": ("clicks",),
    "message_cleanup": (
        "scan_complete", "dry_run", "scanned_conversations", "eligible_conversations",
        "deleted", "not_performed", "unknown", "audit_failed", "skipped_recent",
        "skipped_timestamp_unknown", "skipped_identity_incomplete",
        "skipped_identity_ambiguous", "skipped_unsupported_kind",
        "skipped_pending_followup",
    ),
    "inbox_verify": ("selected", "verified", "missing", "ambiguous", "unverified", "superseded", "answered"),
    "inbox_reply": ("selected", "sent", "unknown", "answered", "superseded"),
}
"""各工作流的摘要计数合同；只在业务代码已核实终态结果时写。"""


class MonitorError(RuntimeError):
    """表示监控读取参数或目标选择失败；携带稳定原因码。"""

    def __init__(self, reason: str) -> None:
        """保存稳定原因码，不携带任何本机路径或业务正文。"""

        self.reason = reason
        super().__init__(reason)


def default_monitor_root() -> Path:
    """返回默认监控目录（当前工作目录下的忽略目录 data/logs/monitor）。"""

    return Path.cwd().joinpath(*MONITOR_DIRNAME)


def _safe_operation(operation_id: str) -> str:
    """把 operation ID 规整为安全文件名片段，阻断路径穿越。"""

    cleaned = "".join(
        character for character in str(operation_id)
        if character.isalnum() or character in "-_."
    )
    cleaned = cleaned.strip(".")
    return cleaned or "operation"


def _clean_value(field: str, value: Any) -> Any:
    """按字段类型收敛值，截断字符串并拒绝控制字符，避免日志注入。"""

    if value is None:
        return None
    if field in _DICT_FIELDS:
        if not isinstance(value, Mapping):
            return None
        cleaned = {}
        for key, item in value.items():
            if (isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9_]{1,40}", key)
                    and isinstance(item, int)):
                cleaned[key] = item
                if len(cleaned) == 40:
                    break
        return cleaned or None
    if field in _STR_FIELDS:
        text = str(value)
        text = "".join(character for character in text if character.isprintable())
        return text[:_MAX_STRING]
    if field in _INT_FIELDS:
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, int):
            return value
        try:
            return int(value)
        except (TypeError, ValueError):
            return None
    if field in _FLOAT_FIELDS:
        if isinstance(value, bool):
            return float(value)
        if isinstance(value, (int, float)) and math.isfinite(float(value)):
            return float(value)
        return None
    return None


class Journal:
    """线程安全的 append-only JSONL 事件日志，失败时静默降级。"""

    def __init__(
        self,
        operation_id: str,
        root: str | Path | None = None,
        enabled: bool = True,
    ) -> None:
        """确定本次运行的事件文件路径；创建目录失败时自动禁用写入。"""

        self.operation_id = str(operation_id)
        self.enabled = enabled
        base = Path(root) if root is not None else default_monitor_root()
        self.root = base
        self.path = base / f"{_safe_operation(self.operation_id)}.jsonl"
        self._lock = threading.Lock()
        self._started_mono = time.monotonic()
        self._closed = False
        if self.enabled:
            try:
                base.mkdir(parents=True, exist_ok=True)
            except OSError:
                self.enabled = False

    # -- 写入 ---------------------------------------------------------
    def emit(self, event: str, **fields: Any) -> None:
        """追加一条事件；任何异常都被吞掉，绝不影响业务。"""

        if not self.enabled or self._closed:
            return
        record: dict[str, Any] = {
            "ts_wall": round(time.time(), 6),
            "ts_mono": round(time.monotonic(), 6),
            "operation_id": self.operation_id,
            "event": str(event),
            "thread": threading.current_thread().name,
        }
        for key, value in fields.items():
            if key not in _ALLOWED_FIELDS or key in {"event", "operation_id"}:
                continue
            cleaned = _clean_value(key, value)
            if cleaned is not None:
                record[key] = cleaned
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        try:
            with self._lock:
                with open(self.path, "a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
        except OSError:
            # 日志失败不能改变业务结果。
            return

    def elapsed_ms(self) -> float:
        """返回自 Journal 创建以来的单调毫秒耗时。"""

        return round((time.monotonic() - self._started_mono) * 1000.0, 3)

    def close(self) -> None:
        """幂等标记关闭，阻止后续写入（已写内容保持）。"""

        self._closed = True

    # -- 停止哨兵 -----------------------------------------------------
    def stop_requested(self) -> bool:
        """判断本操作是否已被请求停止。"""

        return stop_requested(self.operation_id, root=self.root)

    def request_stop(self) -> Path:
        """写入本操作的停止哨兵文件并返回其路径。"""

        return request_stop(self.operation_id, root=self.root)

    def clear_stop(self) -> bool:
        """删除本操作的停止哨兵；返回是否确有删除。"""

        return clear_stop(self.operation_id, root=self.root)


def emit_summary(
    journal: Journal | None, workflow: str, *, status: str,
    reason: str | None = None, counts: Mapping[str, Any] | None = None,
) -> bool:
    """只在业务代码已核实终态结果时写白名单摘要；失败不影响业务结果。"""

    try:
        if journal is None or workflow not in SUMMARY_COUNTS:
            return False
        source = counts if isinstance(counts, Mapping) else {}
        normalized: dict[str, int | bool] = {}
        for key in SUMMARY_COUNTS[workflow]:
            value = source.get(key)
            if key in {"scan_complete", "dry_run"}:
                normalized[key] = bool(value)
            else:
                try:
                    normalized[key] = int(value)
                except (TypeError, ValueError, OverflowError):
                    normalized[key] = 0
        journal.emit("summary", workflow=workflow, status=status, reason=reason, counts=normalized)
        return True
    except Exception:
        return False


class _Run:
    """一次 dispatch 运行的句柄，负责恰好发送一次 run.end。"""

    def __init__(self, journal: Journal, workflow: str) -> None:
        """保存日志与工作流名，供结束时记录退出码与耗时。"""

        self.journal = journal
        self.workflow = workflow
        self._finished = False

    @property
    def operation_id(self) -> str:
        """暴露本次 dispatch 的 operation ID。"""

        return self.journal.operation_id

    def finish(self, exit_code: int, status: str | None = None) -> None:
        """发送一次 run.end；重复调用是空操作。"""

        if self._finished:
            return
        self._finished = True
        self.journal.emit(
            "run.end",
            workflow=self.workflow,
            exit_code=int(exit_code),
            status=status or ("ok" if exit_code == 0 else "failed"),
            duration_ms=self.journal.elapsed_ms(),
        )


_current_journal: contextvars.ContextVar[Journal | None] = contextvars.ContextVar(
    "monitor_current_journal", default=None
)


def current_journal() -> Journal | None:
    """返回当前 dispatch 上下文绑定的 Journal；未绑定时返回 None。"""

    return _current_journal.get()


@contextlib.contextmanager
def dispatch_run(
    workflow: str,
    operation_id: str | None = None,
    root: str | Path | None = None,
) -> Iterator[_Run]:
    """为一次任意工作流分派建立统一运行日志，发送 run.start/run.end。

    退出码由调用方通过 ``run.finish(exit_code)`` 提供；若未显式提供，上下文结束时
    以 1（未确认成功）收尾，避免伪造成功。
    """

    journal = Journal(operation_id or f"{_safe_operation(workflow)}-{uuid.uuid4().hex}", root=root)
    run = _Run(journal, workflow)
    token = _current_journal.set(journal)
    journal.emit("run.start", workflow=workflow, status="running")
    try:
        yield run
    finally:
        run.finish(1)
        _current_journal.reset(token)


@contextlib.contextmanager
def bind(journal: Journal | None) -> Iterator[Journal | None]:
    """在给定作用域内把已有 Journal 设为当前上下文（同一线程/上下文）。"""

    token = _current_journal.set(journal)
    try:
        yield journal
    finally:
        _current_journal.reset(token)


def journal_for(operation_id: str, root: str | Path | None = None) -> Journal:
    """返回绑定到当前 dispatch 的 Journal；无绑定时创建独立 Journal。

    工作流在 CLI 分派内可用共享日志；被测试或库直接调用时，用自身 operation ID
    创建独立日志（同样落在忽略目录），保持行为一致。
    """

    current = current_journal()
    if current is not None:
        return current
    return Journal(operation_id, root=root)


def note_device_trace(journal: Journal | None, trace: Any = None) -> bool:
    """设备 trace 不可用时向本 operation 日志补一条 ``device.trace.unavailable``。

    同一 operation 的日志文件只保留一条该事件（先扫描已写内容再决定是否追加），
    因此入口和收尾重复检查也不会重复记录。只写稳定原因码，不含路径或凭据；
    journal 缺失、禁用或 trace 可用时为空操作，绝不改变工作流结果。
    """

    if journal is None or not getattr(journal, "enabled", False):
        return False
    if getattr(trace, "available", True) is not False:
        return False
    reason = str(getattr(trace, "error", None) or "device_trace_unavailable")
    try:
        path = Path(journal.path)
        if path.exists() and any(
            record.get("event") == "device.trace.unavailable"
            for record in read_events(path)
        ):
            return False
    except (OSError, UnicodeError):
        pass
    journal.emit("device.trace.unavailable", reason=reason, status="unavailable")
    return True


# ---------------------------------------------------------------------------
# 停止哨兵（模块级）
# ---------------------------------------------------------------------------


def _stop_path(operation_id: str, root: str | Path | None) -> Path:
    """返回哨兵文件路径；root 缺省使用默认监控目录。"""

    base = Path(root) if root is not None else default_monitor_root()
    return base / f"{_safe_operation(operation_id)}.stop"


def stop_requested(operation_id: str, root: str | Path | None = None) -> bool:
    """判断停止哨兵是否存在，仅在后续动作边界生效。"""

    try:
        return _stop_path(operation_id, root).exists()
    except OSError:
        return False


def request_stop(operation_id: str, root: str | Path | None = None) -> Path:
    """写入停止哨兵；父目录缺失时创建，失败不抛出异常。"""

    path = _stop_path(operation_id, root)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(time.time()), encoding="utf-8")
    except OSError:
        return path
    return path


def clear_stop(operation_id: str, root: str | Path | None = None) -> bool:
    """删除停止哨兵；返回是否真的删除了文件。"""

    path = _stop_path(operation_id, root)
    try:
        path.unlink()
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# 读取与耗时分布
# ---------------------------------------------------------------------------


def read_events(path: str | Path) -> list[dict[str, Any]]:
    """读取一个 JSONL 事件文件；跳过损坏行并保持顺序。"""

    events: list[dict[str, Any]] = []
    try:
        with open(Path(path), "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except (ValueError, TypeError):
                    continue
                if isinstance(record, dict):
                    events.append(record)
    except OSError:
        return []
    return events


def list_runs(root: str | Path | None = None) -> list[dict[str, Any]]:
    """列出监控目录下的所有事件文件及其修改时间，按最近优先。"""

    base = Path(root) if root is not None else default_monitor_root()
    runs: list[dict[str, Any]] = []
    try:
        entries = list(base.glob("*.jsonl"))
    except OSError:
        return runs
    for path in entries:
        try:
            stat = path.stat()
        except OSError:
            continue
        runs.append({
            "operation_id": path.stem,
            "path": str(path),
            "mtime": stat.st_mtime,
            "size": stat.st_size,
        })
    runs.sort(key=lambda item: item["mtime"], reverse=True)
    return runs


def latest_run_path(root: str | Path | None = None) -> Path | None:
    """返回监控目录下最近修改的事件文件路径；不存在时返回 None。"""

    runs = list_runs(root)
    return Path(runs[0]["path"]) if runs else None


def percentile(values: list[float], fraction: float) -> float:
    """按最近秩法计算百分位数；空列表返回 0。"""

    if not values:
        return 0.0
    if fraction <= 0:
        return values[0]
    if fraction >= 1:
        return values[-1]
    index = max(0, math.ceil(fraction * len(values)) - 1)
    return values[index]


def _stats(values: Iterable[float]) -> dict[str, float | int]:
    """把一组毫秒值收敛为 count/min/mean/p50/p95/max。"""

    samples = sorted(float(value) for value in values)
    if not samples:
        return {"count": 0, "min": 0.0, "mean": 0.0, "p50": 0.0, "p95": 0.0, "max": 0.0}
    total = sum(samples)
    return {
        "count": len(samples),
        "min": round(samples[0], 3),
        "mean": round(total / len(samples), 3),
        "p50": round(percentile(samples, 0.50), 3),
        "p95": round(percentile(samples, 0.95), 3),
        "max": round(samples[-1], 3),
    }


def latency_summary(
    events: Iterable[Mapping[str, Any]],
    key: str = "node",
    event_names: tuple[str, ...] = ("node.end", "llm.response"),
) -> dict[str, dict[str, float | int]]:
    """按节点或分支统计耗时分布（count/min/mean/p50/p95/max）。

    并行分支（``context_review``/``hr_intent``）各自带有 ``branch`` 字段，因此按
    ``branch`` 分组时分别统计，观察器可据此显示重叠区间。
    """

    groups: dict[str, list[float]] = {}
    for record in events:
        if record.get("event") not in event_names:
            continue
        duration = record.get("duration_ms")
        if not isinstance(duration, (int, float)) or isinstance(duration, bool):
            continue
        group = record.get(key)
        if not isinstance(group, str) or not group:
            group = record.get("node") or record.get("stage") or "unknown"
        groups.setdefault(str(group), []).append(float(duration))
    return {name: _stats(values) for name, values in sorted(groups.items())}


__all__ = [
    "Journal",
    "MonitorError",
    "SUMMARY_COUNTS",
    "bind",
    "clear_stop",
    "current_journal",
    "default_monitor_root",
    "dispatch_run",
    "emit_summary",
    "journal_for",
    "latency_summary",
    "latest_run_path",
    "list_runs",
    "note_device_trace",
    "percentile",
    "read_events",
    "request_stop",
    "stop_requested",
]
