"""从指定历史参考库导出仅供本机诊断的 HR 消息案例。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import subprocess
import tempfile
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from typing import Any, Iterable

HERE = Path(__file__).resolve().parent
REFERENCE_ROOT = Path(r"D:\0-development\works\android-job-application")
DEFAULT_DATABASE = REFERENCE_ROOT / "data" / "jobs.sqlite3"
DEFAULT_DECISIONS = REFERENCE_ROOT / "data" / "hr-work"
_CATEGORIES = (
    "draft", "planned_send", "pending", "discarded", "executed_with_body",
    "execution_body_missing", "evidence_insufficient",
)
_INBOUND = {"inbound", "incoming", "received", "hr", "recruiter", "other", "them", "对方", "招聘方"}
_OUTBOUND = {"outbound", "outgoing", "sent", "candidate", "self", "me", "我方", "候选人"}
_SYSTEM = {"system", "notification", "system_message"}
_SENT_STATES = {"sent", "delivered"}
_PENDING_STATES = {"pending", "queued", "awaiting", "waiting"}
_DISCARDED_STATES = {"discarded", "cancelled", "canceled", "abandoned"}
_DRAFT_STATES = {"draft", "drafted"}
_PLANNED_STATES = {"planned", "planned_send", "ready_to_send", "send_planned"}


class ExportError(RuntimeError):
    """保存可报告但不含源数据的稳定导出错误码。"""

    def __init__(self, code: str):
        """仅保留固定错误码，避免异常携带来源值。"""

        super().__init__(code)
        self.code = code


def _quote_identifier(value: str) -> str:
    """为从只读 SQLite schema 发现的标识符做 SQL 引号处理。"""

    return '"' + value.replace('"', '""') + '"'


def _column(columns: list[str], candidates: Iterable[str]) -> str | None:
    """按受支持的字段名优先级选择一个列名。"""

    indexed = {name.casefold(): name for name in columns}
    return next((indexed[name.casefold()] for name in candidates if name.casefold() in indexed), None)


def _read_only_connection(path: Path) -> sqlite3.Connection:
    """以 SQLite mode=ro 打开数据库并禁止当前连接写入。"""

    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only=ON")
    return connection


def _message_rows(database: Path) -> list[dict[str, Any]]:
    """读取具备消息键、会话键、方向与正文列的消息表。"""

    try:
        with closing(_read_only_connection(database)) as connection:
            tables = [row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            )]
            table_shapes: list[tuple[str, list[str]]] = []
            for table in tables:
                columns = [row[1] for row in connection.execute(
                    f"PRAGMA table_info({_quote_identifier(table)})"
                )]
                if _column(columns, ("message_key",)) and _column(columns, ("conversation_key",)):
                    table_shapes.append((table, columns))
            preferred = [shape for shape in table_shapes if shape[0].casefold() == "hr_messages"]
            selected = preferred or table_shapes
            if len(selected) != 1:
                raise ExportError("SOURCE_SCHEMA_AMBIGUOUS")

            table, columns = selected[0]
            keys = _column(columns, ("message_key",))
            conversations = _column(columns, ("conversation_key",))
            body = _column(columns, ("text", "message_text", "content_text", "content", "body", "message"))
            direction = _column(columns, ("direction", "message_direction", "sender_type", "sender"))
            outbound_flag = _column(columns, ("is_outbound", "is_outgoing"))
            kind = _column(columns, ("type", "message_type"))
            order = _column(columns, (
                "sequence", "message_order", "order_index", "created_at", "observed_at",
                "sent_at", "timestamp", "time",
            ))
            hr_inbound_table = table.casefold() == "hr_messages" and body.casefold() == "message_text"
            if not keys or not conversations or not body or not order or not (direction or outbound_flag or hr_inbound_table):
                raise ExportError("SOURCE_SCHEMA_UNSUPPORTED")

            ordering = _quote_identifier(order) if order else "rowid"
            rows = connection.execute(
                f"SELECT * FROM {_quote_identifier(table)} ORDER BY {ordering}, rowid"
            ).fetchall()
            output = []
            for row in rows:
                raw = dict(row)
                message_key = raw.get(keys)
                conversation_key = raw.get(conversations)
                if not isinstance(message_key, str) or not message_key or not isinstance(conversation_key, str) or not conversation_key:
                    continue
                raw_direction = str(raw.get(direction, "") if direction else "").strip().casefold()
                if outbound_flag:
                    flag = raw.get(outbound_flag)
                    mapped_direction = "outbound" if flag in (1, True, "1") else "inbound" if flag in (0, False, "0") else "unknown"
                elif raw_direction in _INBOUND:
                    mapped_direction = "inbound"
                elif raw_direction in _OUTBOUND:
                    mapped_direction = "outbound"
                elif raw_direction in _SYSTEM:
                    mapped_direction = "system"
                elif hr_inbound_table:
                    # This reference table stores HR-authored messages by its table contract.
                    mapped_direction = "inbound"
                else:
                    mapped_direction = "unknown"

                raw_kind = str(raw.get(kind, "") if kind else "").strip().casefold()
                mapped_kind = raw_kind if raw_kind in {"text", "card", "image", "voice"} else "unknown"
                text = raw.get(body)
                text = text if isinstance(text, str) and text.strip() else None
                if not kind and text:
                    mapped_kind = "text"
                output.append({
                    "key": message_key,
                    "conversation_key": conversation_key,
                    "direction": mapped_direction,
                    "type": mapped_kind,
                    "text": text,
                    "order_value": raw.get(order),
                })
            return output
    except ExportError:
        raise
    except Exception as error:
        raise ExportError("SOURCE_DATABASE_READ_FAILED") from None


def _iter_dicts(value: Any, path: tuple[str, ...] = ()) -> Iterable[tuple[dict[str, Any], tuple[str, ...]]]:
    """遍历决策 JSON 对象并保留字段路径用于锚点判断。"""

    if isinstance(value, dict):
        yield value, path
        for key, child in value.items():
            yield from _iter_dicts(child, (*path, str(key).casefold()))
    elif isinstance(value, list):
        for child in value:
            yield from _iter_dicts(child, path)


def _decision_pairs(payload: Any) -> list[tuple[str | None, str]]:
    """提取显式键对，或供唯一消息键映射使用的决策目标键。"""

    pairs: set[tuple[str | None, str]] = set()
    for row, path in _iter_dicts(payload):
        conversation_key = row.get("conversation_key")
        message_key = row.get("target_message_key") or row.get("message_key")
        target_context = any(part in {"target", "processing_pointer", "anchor"} for part in path)
        decision_context = any(key in row for key in (
            "response_mode", "intent", "decision", "decision_status", "execution_status",
            "send_status", "delivery_status", "planned_send", "planned_action",
        ))
        if (target_context or decision_context or not path) and isinstance(message_key, str) and message_key:
            if isinstance(conversation_key, str) and conversation_key:
                pairs.add((conversation_key, message_key))
            elif not path and "message_key" in row:
                pairs.add((None, message_key))
    return sorted(pairs)


def _decision_documents(directory: Path) -> list[dict[str, Any]]:
    """读取指定 hr-work 根目录中名称符合 decision JSON 模式的文件。"""

    try:
        paths = sorted(path for path in directory.glob("*decision*.json") if path.is_file())
        documents = []
        for path in paths:
            raw = path.read_bytes()
            payload = json.loads(raw.decode("utf-8"))
            documents.append({
                "payload": payload,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "pairs": _decision_pairs(payload),
            })
        return documents
    except ExportError:
        raise
    except Exception:
        raise ExportError("SOURCE_DECISION_READ_FAILED") from None


def _field_values(payload: Any, names: set[str]) -> tuple[list[str], set[str]]:
    """收集决策状态与显式发送消息键，不检查或返回正文。"""

    states: list[str] = []
    linked_keys: set[str] = set()
    for row, path in _iter_dicts(payload):
        if any(part in {"messages", "history", "transcript", "conversation"} for part in path):
            continue
        for key, value in row.items():
            normalized = str(key).casefold()
            if normalized in names and isinstance(value, (str, int, bool)):
                states.append(str(value).strip().casefold())
            if normalized in {"planned_send", "send_planned"} and value is True:
                states.append("planned_send")
            if normalized in {"sent_message_key", "outbound_message_key", "reply_message_key"} and isinstance(value, str) and value:
                linked_keys.add(value)
    return states, linked_keys


def _classify_decision(payload: Any, conversation_key: str,
                       outbound_rows: dict[tuple[str, str], dict[str, Any]]) -> str:
    """依显式状态及精确出站消息键分类决策证据。"""

    states, linked_keys = _field_values(payload, {
        "status", "decision_status", "execution_status", "send_status", "delivery_status",
        "result_status", "action_status", "response_mode",
    })
    states_set = set(states)
    if states_set & _DISCARDED_STATES:
        return "discarded"
    if states_set & _PENDING_STATES:
        return "pending"
    if states_set & _DRAFT_STATES:
        return "draft"
    if states_set & _PLANNED_STATES:
        return "planned_send"
    if states_set & _SENT_STATES:
        for key in linked_keys:
            row = outbound_rows.get((conversation_key, key))
            if row and row["direction"] == "outbound" and row["text"]:
                return "executed_with_body"
        return "execution_body_missing"
    return "evidence_insufficient"


def build_reference_cases(message_rows: list[dict[str, Any]],
                          decision_documents: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """按精确双键配对消息与决策，产生可诊断案例及脱敏计数。"""

    by_pair: dict[tuple[str, str], dict[str, Any]] = {}
    by_message_key: dict[str, set[str]] = defaultdict(set)
    by_conversation: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in message_rows:
        pair = (row["conversation_key"], row["key"])
        if pair in by_pair:
            by_pair[pair] = {}
        else:
            by_pair[pair] = row
        by_message_key[row["key"]].add(row["conversation_key"])
        by_conversation[row["conversation_key"]].append(row)

    outbound_rows = {
        pair: row for pair, row in by_pair.items()
        if row and row["direction"] == "outbound"
    }
    counters = Counter({key: 0 for key in (
        "decision_files", "decision_pairs", "paired_cases", "unmatched_pairs",
        "conversation_mismatches", "ambiguous_pairs", "inbound_nontext_or_empty",
        "resolved_by_unique_message_key", "ambiguous_message_keys",
        "duplicate_cases", "draft", "planned_send", "pending", "discarded",
        "executed_with_body", "execution_body_missing", "evidence_insufficient",
    )})
    counters["decision_files"] = len(decision_documents)
    files_for_pair: dict[tuple[str, str], set[str]] = defaultdict(set)
    category_for_pair: dict[tuple[str, str], set[str]] = defaultdict(set)
    for document in decision_documents:
        for conversation_key, message_key in document["pairs"]:
            counters["decision_pairs"] += 1
            if conversation_key is None:
                possible_conversations = by_message_key.get(message_key, set())
                if len(possible_conversations) == 1:
                    conversation_key = next(iter(possible_conversations))
                    counters["resolved_by_unique_message_key"] += 1
                elif len(possible_conversations) > 1:
                    counters["ambiguous_message_keys"] += 1
                    category = _classify_decision(document["payload"], "", outbound_rows)
                    counters[category] += 1
                    continue
                else:
                    counters["unmatched_pairs"] += 1
                    category = _classify_decision(document["payload"], "", outbound_rows)
                    counters[category] += 1
                    continue
            pair = (conversation_key, message_key)
            category = _classify_decision(document["payload"], conversation_key, outbound_rows)
            counters[category] += 1
            category_for_pair[pair].add(category)
            files_for_pair[pair].add(document["sha256"])

    cases = []
    for pair in sorted(files_for_pair):
        conversation_key, message_key = pair
        target = by_pair.get(pair)
        if target is None:
            counters["unmatched_pairs"] += 1
            if message_key in by_message_key:
                counters["conversation_mismatches"] += 1
            continue
        if not target:
            counters["ambiguous_pairs"] += 1
            continue
        if target["direction"] != "inbound" or target["type"] != "text" or not target["text"]:
            counters["inbound_nontext_or_empty"] += 1
            continue

        rows = by_conversation[conversation_key]
        if len({row["key"] for row in rows}) != len(rows):
            counters["ambiguous_pairs"] += 1
            continue
        target_positions = [index for index, row in enumerate(rows) if row["key"] == message_key]
        if len(target_positions) != 1:
            counters["ambiguous_pairs"] += 1
            continue
        target_index = target_positions[0]
        target_order = rows[target_index]["order_value"]
        if any(
            index != target_index and row["order_value"] == target_order
            for index, row in enumerate(rows)
        ):
            counters["ambiguous_pairs"] += 1
            continue
        rows = rows[:target_index + 1]
        messages = []
        for row in rows:
            message = {"key": row["key"], "direction": row["direction"], "type": row["type"]}
            if row["text"] is not None:
                message["text"] = row["text"]
            messages.append(message)
        case_id = "refqa_" + hashlib.sha256(
            (conversation_key + "\0" + message_key).encode("utf-8")
        ).hexdigest()[:20]
        cases.append({
            "case_id": case_id,
            "messages": messages,
            "profile": {"facts": {}},
            "disclosure_status": "unknown",
            "read_scope": "visible_tail_only",
            "latest_tail_visible": False,
            "missing_or_truncated": ["historical_capture_scope_unknown"],
            "provenance": {
                "source_kind": "read_only_reference_sqlite",
                "conversation_key": conversation_key,
                "message_key": message_key,
                "decision_sha256": sorted(files_for_pair[pair]),
                "decision_evidence_categories": sorted(category_for_pair[pair]),
            },
        })
        counters["paired_cases"] += 1

    counters["duplicate_cases"] = sum(max(0, len(values) - 1) for values in files_for_pair.values())
    return cases, {key: int(counters[key]) for key in counters}


def extract_reference_cases(database: Path, decisions: Path) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """只读提取参考 SQLite 与决策 JSON，并返回案例和结构计数。"""

    rows = _message_rows(database)
    documents = _decision_documents(decisions)
    return build_reference_cases(rows, documents)


def _git_result(project_root: Path, arguments: list[str]) -> subprocess.CompletedProcess[str]:
    """静默查询 Git 跟踪或忽略状态，不把命令输出带到终端。"""

    return subprocess.run(
        ["git", *arguments], cwd=project_root, capture_output=True, text=True,
        check=False, timeout=10,
    )


def write_ignored_cases(project_root: Path, output: Path, cases: list[dict[str, Any]],
                        counts: dict[str, int]) -> None:
    """仅将真实案例原子写入 Git 已忽略且未跟踪的本机路径。"""

    root = project_root.resolve()
    target = output.resolve()
    expected_root = (root / "data" / "evals" / "reference-qa").resolve()
    if target.parent != expected_root or target.name != "cases.json":
        raise ExportError("OUTPUT_PATH_OUTSIDE_IGNORED_ROOT")
    ignored = _git_result(root, ["check-ignore", "-q", "--", str(target)])
    tracked = _git_result(root, ["ls-files", "--error-unmatch", "--", str(target)])
    if ignored.returncode != 0:
        raise ExportError("OUTPUT_NOT_IGNORED")
    if tracked.returncode == 0:
        raise ExportError("OUTPUT_ALREADY_TRACKED")
    if not cases:
        raise ExportError("NO_DIAGNOSTIC_CASES")

    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": 1,
        "source_kind": "local_reference_qa_not_a_release_gate",
        "counts": counts,
        "cases": cases,
    }
    encoded = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    temporary_name = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=target.parent,
            prefix=".reference-qa-", suffix=".tmp", delete=False,
        ) as stream:
            temporary_name = stream.name
            stream.write(encoded)
        os.replace(temporary_name, target)
    except Exception:
        if temporary_name:
            try:
                Path(temporary_name).unlink(missing_ok=True)
            except OSError:
                pass
        raise ExportError("OUTPUT_WRITE_FAILED") from None


def main(argv: list[str] | None = None) -> int:
    """执行显式授权的本机历史问答导出，仅打印状态码与计数。"""

    parser = argparse.ArgumentParser(description="export local reference QA for diagnostics only")
    parser.add_argument("--include-real", action="store_true", required=True,
                        help="confirm this command may process the local reference corpus")
    parser.add_argument("--project-root", type=Path, required=True,
                        help="job-agent checkout receiving ignored local data")
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE)
    parser.add_argument("--decisions-dir", type=Path, default=DEFAULT_DECISIONS)
    args = parser.parse_args(argv)
    try:
        cases, counts = extract_reference_cases(args.database, args.decisions_dir)
        output = args.project_root.resolve() / "data" / "evals" / "reference-qa" / "cases.json"
        write_ignored_cases(args.project_root, output, cases, counts)
    except ExportError as error:
        print(json.dumps({"status": error.code, "case_count": 0}, separators=(",", ":")))
        return 2
    except Exception:
        print('{"status":"EXPORT_FAILED","case_count":0}')
        return 2
    print(json.dumps({"status": "EXPORTED", **counts}, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
