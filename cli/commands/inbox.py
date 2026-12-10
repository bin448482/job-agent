"""读取本地 Inbox 清单、正文详情，并按具体待办关闭且保留审计。"""

from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from database.queries import InboxQueryError, get_inbox_item, list_inbox_items, open_db

from .._output import emit_json
from .query import _format_table


SYNC_NOTICE = "数据来自上次同步，非手机实时未读"
_LIST_FIELDS = (
    "item_id", "conversation_key", "message_key", "followup_id", "contact_name",
    "company", "position", "last_inbound_at", "last_outgoing_at", "last_observed_at",
    "intent", "reason_codes", "missing_fact_keys", "waiting_message_sent", "status",
)


def inbox_failure(subcommand: str | None, reason: str, *, operation_id: str | None = None) -> dict[str, Any]:
    """构造不含输入原文、正文或本机路径的稳定 CLI 错误。"""

    return {
        "command": "inbox", "subcommand": subcommand, "operation_id": operation_id,
        "status": "failed", "reason": reason, "item": None, "counts": {},
    }


def _display_groups(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按公司和联系人生成展示分组，保留每个具体 item 的独立身份。"""

    groups: dict[tuple[str | None, str | None], dict[str, Any]] = {}
    for item in items:
        company = " ".join((item["company"] or "").split()).casefold() or None
        contact = " ".join((item["contact_name"] or "").split()).casefold() or None
        key = (company, contact)
        # 缺少联系人时不把多条未知身份误显示成同一联系人。
        if contact is None:
            key = (company, item["conversation_key"])
        if key not in groups:
            groups[key] = {
                "company": item["company"], "contact_name": item["contact_name"], "item_ids": [],
            }
        groups[key]["item_ids"].append(item["item_id"])
    return list(groups.values())


def _disclosure_config() -> dict[str, Any]:
    """仅为 show 读取当前画像的披露文本，缺失时说明原因而不阻断详情。"""

    try:
        from llm.preflight import load_profile
    except ImportError:
        return {"status": "unavailable", "reason": "profile_loader_unavailable"}
    result = load_profile(Path.cwd() / "llm" / "profile" / "profile.local.json")
    if result.profile is None:
        return {"status": "unavailable", "reason": result.error_code}
    identity = result.profile.identity
    return {
        "status": "configured", "text": identity.disclosure,
        "first_reply_order": identity.first_reply_order,
    }


def _list(connection: sqlite3.Connection, args: Any) -> dict[str, Any]:
    """透传查询过滤并仅投影清单允许的字段，附同步时间和展示分组。"""

    limit = args.limit
    if limit is not None:
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            raise InboxQueryError("inbox_limit_invalid") from None
    rows = list_inbox_items(
        connection, status=args.status, needs_review=args.needs_review,
        since=args.since, limit=limit, operation_id=args.run,
    )
    items = [{key: row.get(key) for key in _LIST_FIELDS} for row in rows]
    return {
        "command": "inbox", "subcommand": "list", "status": "completed",
        "data_asof": max((item["last_observed_at"] for item in items
                          if item["last_observed_at"]), default=None),
        "notice": SYNC_NOTICE, "counts": {"items": len(items)}, "items": items,
        "display_groups": _display_groups(items),
    }


def _dismiss(connection: sqlite3.Connection, item: dict[str, Any], note: str, operation_id: str) -> dict[str, Any]:
    """用 T2 接口关闭所选具体 followup；保留生命周期原因和本次运行终态。"""

    from workflows.context import RunContext
    from workflows.records import (
        RecordError, create_hr_operation, finalize_operation, resolve_hr_followup,
    )

    if item["followup_id"] is None:
        return inbox_failure("dismiss", "inbox_followup_unavailable", operation_id=operation_id)
    ctx = RunContext(connection=connection, operation_id=operation_id, max_seconds=0)
    changed = False
    reason = None
    created = False
    try:
        create_hr_operation(ctx, "boss")
        created = True
        changed = resolve_hr_followup(ctx, item["followup_id"], result="dismissed", note=note)
    except RecordError as error:
        reason = error.reason
    except sqlite3.Error:
        reason = "hr_followup_record_failed"
    counts = {"selected": 1, "dismissed": int(changed)}
    if created:
        try:
            finalize_operation(
                ctx, status="completed" if reason is None else "failed", reason=reason,
                completed=0, detail={"counts": counts},
            )
        except (RecordError, sqlite3.Error):
            reason = "hr_followup_record_failed"
    return {
        "command": "inbox", "subcommand": "dismiss", "operation_id": operation_id,
        "status": "completed" if reason is None else "failed", "reason": reason,
        "item": item["item_id"], "followup_id": item["followup_id"], "counts": counts,
    }


def _print_list(payload: dict[str, Any]) -> None:
    """在文本清单中显示同步说明、分组及每条可选择的具体 item。"""

    print(f"{payload['notice']}；data_asof={payload['data_asof'] or 'unknown'}")
    by_id = {item["item_id"]: item for item in payload["items"]}
    columns = (
        "item_id", "followup_id", "position", "status", "intent", "reason_codes",
        "missing_fact_keys", "last_inbound_at", "last_outgoing_at", "last_observed_at",
        "waiting_message_sent",
    )
    for group in payload["display_groups"]:
        print(f"\n{group['company'] or '(无公司)'} / {group['contact_name'] or '(联系人未知)'}")
        print(_format_table([{key: by_id[item_id][key] for key in columns}
                             for item_id in group["item_ids"]], max_width=200))
    if not payload["items"]:
        print("No results.")


def inbox_command(args: Any) -> int:
    """执行纯本地 list/show/dismiss；不创建设备、不运行 LLM 预检或请求。"""

    subcommand = args.subcommand
    operation_id = None
    if subcommand == "dismiss":
        operation_id = getattr(args, "operation_id", None) or f"inbox-dismiss-{uuid.uuid4().hex}"
        if not args.reason.strip():
            return emit_json(inbox_failure(subcommand, "hr_followup_note_invalid", operation_id=operation_id), 2)
    connection = None
    try:
        try:
            connection = open_db(args.settings.db_path, initialize=False, create=False)
        except (OSError, sqlite3.Error, ValueError):
            return emit_json(inbox_failure(subcommand, "database_unavailable", operation_id=operation_id), 1)
        if subcommand in {"list", "show"}:
            connection.execute("PRAGMA query_only = ON")
        if subcommand == "list":
            payload = _list(connection, args)
            if args.format == "json":
                return emit_json(payload, 0)
            _print_list(payload)
            return 0
        item = get_inbox_item(connection, args.item)
        if item is None:
            return emit_json(inbox_failure(subcommand, "inbox_item_not_found", operation_id=operation_id), 1)
        if subcommand == "show":
            payload = {
                "command": "inbox", "subcommand": "show", "status": "completed",
                "data_asof": item["last_observed_at"], "notice": SYNC_NOTICE,
                "contains_chat_body": True, "disclosure": _disclosure_config(), "item": item,
            }
            if args.format == "json":
                return emit_json(payload, 0)
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        payload = _dismiss(connection, item, args.reason, operation_id)
        return emit_json(payload, 0 if payload["status"] == "completed" else 1)
    except InboxQueryError as error:
        exit_code = 1 if error.reason == "inbox_query_failed" else 2
        return emit_json(inbox_failure(subcommand, error.reason, operation_id=operation_id), exit_code)
    except sqlite3.Error:
        return emit_json(inbox_failure(subcommand, "inbox_query_failed", operation_id=operation_id), 1)
    finally:
        if connection is not None:
            connection.close()
