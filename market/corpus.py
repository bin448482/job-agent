"""只读选择、预检和序列化岗位样本池语料。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

from database import list_jobs, open_db


@dataclass(frozen=True)
class CorpusRecord:
    """表示可供分析的一条岗位记录及其采集信息。"""

    job_id: int
    dedupe_key: str | None
    platform: str | None
    title: str | None
    company: str | None
    location: str | None
    salary: str | None
    first_seen_at: str
    last_seen_at: str
    detail_text: str


@dataclass(frozen=True)
class CorpusFilter:
    """描述标题、平台、时间、地域、规模和文本长度筛选条件。"""

    title_contains: tuple[str, ...] = ()
    platform: str | None = None
    since: str | None = None
    until: str | None = None
    location_contains: str | None = None
    max_jobs: int | None = None
    min_text_chars: int = 50


@dataclass(frozen=True)
class CorpusResult:
    """保存筛选后的岗位、样本统计、筛选描述和预检原因。"""

    records: tuple[CorpusRecord, ...]
    jobs_total: int
    jobs_used: int
    jobs_empty_text: int
    duplicates_removed: int
    time_span: dict[str, str | None]
    platforms: dict[str, int]
    filters: CorpusFilter
    insufficient_reasons: tuple[str, ...]
    error: str | None = None


@dataclass(frozen=True)
class PreflightResult:
    """给出样本池是否可进入批量分析或单 JD 分析的状态。"""

    status: str
    sample_count: int
    minimum_required: int
    reasons: tuple[str, ...]


def _parse_time(value: str | None, *, end_of_day: bool = False) -> datetime | None:
    """把 ISO 日期或时间转换为可比较的 datetime。"""
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        try:
            day = date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError("invalid_time_filter") from exc
        parsed = datetime.combine(day, time.max if end_of_day else time.min)
    if parsed.tzinfo is None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed


def _compare_time(value: str, boundary: datetime, *, end_of_day: bool = False) -> int:
    """将记录时间转换为与筛选边界一致的本地无时区时间。"""
    parsed = _parse_time(value)
    assert parsed is not None
    if boundary.tzinfo is not None:
        if parsed.tzinfo is None:
            parsed = parsed.astimezone(boundary.tzinfo)
        return (parsed > boundary) - (parsed < boundary)
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return (parsed > boundary) - (parsed < boundary)


def select_corpus(db_path: str | Path, filters: CorpusFilter) -> CorpusResult:
    """从既有 SQLite 库只读筛选职位，返回去重且文本合格的分析语料。"""
    empty_span: dict[str, str | None] = {"start": None, "end": None}
    try:
        since = _parse_time(filters.since)
        until = _parse_time(filters.until, end_of_day=True)
        if filters.max_jobs is not None and filters.max_jobs < 0:
            raise ValueError("invalid_max_jobs")
        if filters.min_text_chars < 0:
            raise ValueError("invalid_min_text_chars")
    except (TypeError, ValueError) as exc:
        reason = str(exc) if str(exc).startswith("invalid_") else "invalid_time_filter"
        return CorpusResult((), 0, 0, 0, 0, empty_span, {}, filters, (reason,), reason)

    conn = None
    try:
        conn = open_db(db_path, initialize=False, create=False)
        conn.execute("PRAGMA query_only = ON")
        rows = list_jobs(conn, order_by="first_seen_at DESC")
    except Exception:
        return CorpusResult((), 0, 0, 0, 0, empty_span, {}, filters, ("database_unavailable",), "database_unavailable")
    finally:
        if conn is not None:
            conn.close()

    title_terms = tuple(term.casefold() for term in filters.title_contains if term)
    location_term = filters.location_contains.casefold() if filters.location_contains else None
    selected: list[dict[str, Any]] = []
    for row in rows:
        title = str(row.get("title") or "")
        location = str(row.get("location") or "")
        if title_terms and not any(term in title.casefold() for term in title_terms):
            continue
        if filters.platform and row.get("platform") != filters.platform:
            continue
        if location_term and location_term not in location.casefold():
            continue
        first_seen = str(row.get("first_seen_at") or "")
        try:
            if since is not None and _compare_time(first_seen, since) < 0:
                continue
            if until is not None and _compare_time(first_seen, until) > 0:
                continue
        except (TypeError, ValueError):
            continue
        selected.append(row)

    selected.sort(key=lambda row: int(row.get("id") or 0))
    # Stable explicit key: first_seen_at descending, then job_id ascending.
    selected.sort(key=lambda row: str(row.get("first_seen_at") or ""), reverse=True)
    deduped: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, Any]] = set()
    duplicates_removed = 0
    for row in selected:
        key = row.get("dedupe_key")
        stable_key = ("dedupe", key) if key is not None else ("id", row.get("id"))
        if stable_key in seen_keys:
            duplicates_removed += 1
            continue
        seen_keys.add(stable_key)
        deduped.append(row)

    jobs_total = len(selected)
    jobs_empty_text = 0
    valid: list[CorpusRecord] = []
    for row in deduped:
        detail = row.get("detail_text")
        if not isinstance(detail, str) or len(detail.strip()) < filters.min_text_chars:
            jobs_empty_text += 1
            continue
        valid.append(CorpusRecord(
            job_id=int(row["id"]), dedupe_key=row.get("dedupe_key"), platform=row.get("platform"),
            title=row.get("title"), company=row.get("company"), location=row.get("location"),
            salary=row.get("salary"), first_seen_at=str(row.get("first_seen_at") or ""),
            last_seen_at=str(row.get("last_seen_at") or ""), detail_text=detail,
        ))
    if filters.max_jobs is not None:
        valid = valid[:filters.max_jobs]

    # Sort order is first_seen_at descending, then job_id ascending.
    valid.sort(key=lambda record: record.job_id)
    valid.sort(key=lambda record: record.first_seen_at, reverse=True)
    used = tuple(valid)
    dates = [record.first_seen_at for record in used]
    platforms: dict[str, int] = {}
    for record in used:
        if record.platform is not None:
            platforms[record.platform] = platforms.get(record.platform, 0) + 1
    reasons = () if len(used) >= 20 or len(used) == 1 else (f"sample_count_{len(used)}_below_minimum_20",)
    return CorpusResult(used, jobs_total, len(used), jobs_empty_text, duplicates_removed,
                       {"start": min(dates) if dates else None, "end": max(dates) if dates else None},
                       dict(sorted(platforms.items())), filters, reasons)


def preflight(result: CorpusResult) -> PreflightResult:
    """按固定阈值判断语料应停止、走单 JD 分析还是进入批量分析。"""
    count = result.jobs_used
    if count == 1:
        return PreflightResult("single", count, 20, ())
    if count < 20:
        return PreflightResult("insufficient", count, 20,
                               (f"sample_count_{count}_below_minimum_20",))
    return PreflightResult("ok", count, 20, ())


def to_jsonl(result: CorpusResult) -> str:
    """按数据契约字段顺序将语料序列化为 JSONL 文本，不写入文件。"""
    keys = ("job_id", "dedupe_key", "platform", "title", "company", "location", "salary",
            "first_seen_at", "last_seen_at", "detail_text")
    return "".join(json.dumps({key: getattr(record, key) for key in keys}, ensure_ascii=False) + "\n"
                   for record in result.records)
