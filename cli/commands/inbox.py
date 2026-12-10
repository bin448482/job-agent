"""读取本地 Inbox、关闭待办并编排设备核对与单条原文人工回复。"""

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
    "intent", "reason_codes", "missing_fact_keys", "unknown_action_type", "evidence_ref",
    "waiting_message_sent", "status", "resolution",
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
        "unknown_action_type", "evidence_ref",
        "missing_fact_keys", "last_inbound_at", "last_outgoing_at", "last_observed_at",
        "waiting_message_sent",
    )
    for group in payload["display_groups"]:
        print(f"\n{group['company'] or '(无公司)'} / {group['contact_name'] or '(联系人未知)'}")
        print(_format_table([{key: by_id[item_id][key] for key in columns}
                             for item_id in group["item_ids"]], max_width=200))
    if not payload["items"]:
        print("No results.")


def _preview_hash(connection: sqlite3.Connection, item: dict[str, Any]) -> str | None:
    """从本会话最新采集的 ref 读取列表预览哈希，兼容旧 payload 缺字段。"""

    import re

    if item["company"]:
        return None
    rows = connection.execute(
        """SELECT decision_value FROM workflow_decisions WHERE workflow_id = 'unread_hr'
             AND decision_type = 'hr_capture' ORDER BY id DESC""",
    )
    for row in rows:
        try:
            payload = json.loads(row[0])
        except (ValueError, TypeError):
            continue
        if not isinstance(payload, dict) or payload.get("conversation_key") != item["conversation_key"]:
            continue
        ref = payload.get("ref")
        value = ref.get("message_id") if isinstance(ref, dict) else None
        # Message.message_id 和 message_key 均不可充当列表预览哈希。
        return value if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) else None
    return None


def _verify_item(ctx: Any, actions: Any, item: dict[str, Any]) -> dict[str, Any]:
    """调用 T3 只读核对，记录展示依据并通过既有生命周期入口结清明确结果。"""

    from workflows.boss.inbox_verify import InboxVerifyInput, run_inbox_verify
    from workflows.records import (
        mark_followup_superseded, record_hr_followup_verification, resolve_hr_followup,
        resolve_unknown_followup,
    )
    from database.queries import has_unresolved_inbox_send, pending_followups_for_conversation

    unknown_type = item.get("unknown_action_type")
    if "unknown_action" in item.get("reason_codes", []):
        from actions.boss import PageKind
        from actions.boss.shortcuts import classify_top_entry_labels
        try:
            page = actions.inspect_page(timeout_s=max(0.001, ctx.remaining_seconds()))
            if page.kind == PageKind.CHAT:
                view = actions.read_conversation(timeout_s=max(0.001, ctx.remaining_seconds()))
                states = classify_top_entry_labels(view.ui_xml or "")
                entry_name = ("resume" if unknown_type == "unread_resume" else
                              "wechat" if "wechat" in str(unknown_type) else
                              "phone" if "phone" in str(unknown_type) else None)
                if entry_name and states.get(entry_name) in {"requested", "done"}:
                    evidence_ref = item.get("evidence_ref")
                    if evidence_ref:
                        changed = resolve_unknown_followup(
                            ctx, item["followup_id"], evidence_ref=evidence_ref,
                        )
                        return {"item": item["item_id"], "status": "verified" if changed else "pending",
                                "reason": None if changed else "already_closed",
                                "counts": {"selected": 1, "verified": int(changed)}}
        except Exception:
            pass
        return {"item": item["item_id"], "status": "unverified", "reason": "action_not_proven",
                "counts": {"selected": 1, "unverified": 1}}

    result = run_inbox_verify(
        InboxVerifyInput(
            item_id=item["item_id"], conversation_key=item["conversation_key"],
            message_key=item["message_key"], followup_id=item["followup_id"],
            contact_name=item["contact_name"], company=item["company"] or None,
            preview_hash=_preview_hash(ctx.connection, item), serial=actions.device.serial,
            operation_id=ctx.operation_id,
        ), actions=actions, timeout_s=max(0.001, ctx.remaining_seconds()),
        known_outbound_keys=frozenset(
            row["message_key"] for row in item["context"]
            if row.get("direction") == "outbound" and isinstance(row.get("message_key"), str)
        ),
    )
    counts = {"selected": 1, result.status: 1}
    if (has_unresolved_inbox_send(ctx.connection, item["conversation_key"])
            and "unknown_send" not in item.get("reason_codes", [])):
        return {"item": item["item_id"], "status": "blocked", "reason": "hr_followup_reply_unresolved", "counts": {"selected": 1}}
    if "unknown_send" in item.get("reason_codes", []) and result.status == "verified":
        rows = ctx.connection.execute(
            """SELECT decision_value FROM workflow_decisions WHERE workflow_id = 'unread_hr'
               AND decision_type = 'hr_reply' AND subject_type = 'message' AND subject_key = ?
               ORDER BY id DESC LIMIT 1""", (item["message_key"],),
        ).fetchall()
        expected = None
        if rows:
            try:
                expected = json.loads(rows[0][0]).get("reply_text")
            except (TypeError, ValueError):
                expected = None
        keys = result.unmatched_outbound_message_keys
        texts = result.unmatched_outbound_texts
        if (isinstance(expected, str) and len(keys) == 1 and len(texts) == 1
                and texts[0] == expected.strip()
                and result.evidence_ref):
            changed = resolve_unknown_followup(
                ctx, item["followup_id"], evidence_ref=result.evidence_ref,
            )
            return {"item": item["item_id"], "status": "verified" if changed else "pending",
                    "reason": None if changed else "already_closed",
                    "counts": {"selected": 1, "verified": int(changed)}}
        return {"item": item["item_id"], "status": "unverified", "reason": "outbound_not_unique_same_text",
                "counts": {"selected": 1, "unverified": 1}}
    if result.status == "superseded":
        mark_followup_superseded(ctx, item["followup_id"], reason="newer_inbound_requires_sync")
    elif result.status in {"verified", "missing", "ambiguous", "unverified"}:
        if ("unknown_delete" in item.get("reason_codes", []) and result.status == "missing"
                and result.scan_complete and item.get("evidence_ref")):
            changed = resolve_unknown_followup(
                ctx, item["followup_id"], evidence_ref=item["evidence_ref"],
            )
            return {"item": item["item_id"], "status": "verified" if changed else "pending",
                    "reason": None if changed else "already_closed",
                    "counts": {"selected": 1, "verified": int(changed)}}
        if "unknown_send" in item.get("reason_codes", []):
            return {"item": item["item_id"], "status": "unverified", "reason": "action_not_proven",
                    "counts": {"selected": 1, "unverified": 1}}
        record_hr_followup_verification(ctx, item["followup_id"], verification={
            "status": result.status, "reason_code": result.reason_code,
            "observed_at": ctx.now_local(), "evidence_ref": result.evidence_ref,
            "scan_complete": result.scan_complete, "budget_exhausted": result.budget_exhausted,
        })
        if result.status == "verified" and result.unmatched_outbound_message_keys:
            counts["answered"] = 0
            for followup in pending_followups_for_conversation(ctx.connection, item["conversation_key"]):
                if followup["message_key"] == result.latest_inbound_message_key:
                    counts["answered"] += int(resolve_hr_followup(
                        ctx, followup["followup_id"], result="answered",
                        note="verified_external_outbound:" + ",".join(result.unmatched_outbound_message_keys),
                        external_outbound_keys=tuple(result.unmatched_outbound_message_keys),
                    ))
                else:
                    counts["superseded"] = counts.get("superseded", 0) + int(mark_followup_superseded(
                        ctx, followup["followup_id"], reason="newer_inbound_replied",
                    ))
    return {
        "item": item["item_id"], "status": result.status, "reason": result.reason_code,
        "counts": counts, "scan_complete": result.scan_complete,
        "budget_exhausted": result.budget_exhausted, "filter_restore": result.filter_restore,
    }


def _device_command(args: Any) -> int:
    """校验设备命令并装配既有库、T3/T6 和审计；公共 dispatch 已持有设备锁。"""

    from actions.boss import BossActions
    from actions.device import AndroidAdbDevice, TraceContext
    from database.queries import pending_followups_for_conversation
    from workflows import monitor
    from workflows.boss.inbox_reply import InboxReplyInput, run_inbox_reply
    from workflows.context import RunContext
    from workflows.records import RecordError, create_hr_operation, finalize_operation
    from .unread_messages import _REQUIRED_TABLES

    operation_id = args.operation_id
    subcommand = args.subcommand
    workflow = f"inbox_{subcommand}"
    failure = lambda reason, code: emit_json(inbox_failure(subcommand, reason, operation_id=operation_id), code)
    if not isinstance(args.serial, str) or not args.serial.strip():
        return failure("serial_required", 2)
    try:
        max_seconds = int(args.max_seconds)
    except (TypeError, ValueError):
        return failure("max_seconds_invalid", 2)
    if max_seconds <= 0:
        return failure("max_seconds_invalid", 2)
    all_items = bool(getattr(args, "all", False))
    if bool(args.item) == all_items:
        return failure("inbox_item_selection_invalid", 2)
    text = None
    if subcommand == "reply":
        if not getattr(args, "text_file", None):
            return failure("inbox_reply_text_file_required", 2)
        try:
            with Path(args.text_file).open(encoding="utf-8", newline="") as source:
                text = source.read()
        except (OSError, UnicodeError, ValueError):
            return failure("inbox_reply_text_file_invalid", 2)
        if not text.strip():
            return failure("inbox_reply_text_invalid", 2)
    connection = None
    ctx = None
    created = False
    payload = inbox_failure(subcommand, "workflow_setup_failed", operation_id=operation_id)
    code = 1
    journal = monitor.current_journal()
    try:
        try:
            connection = open_db(args.settings.db_path, initialize=False, create=False)
            integrity = connection.execute("PRAGMA quick_check").fetchall()
            tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if len(integrity) != 1 or integrity[0][0] != "ok" or not _REQUIRED_TABLES.issubset(tables):
                return failure("database_schema_invalid", 1)
        except (OSError, sqlite3.Error, ValueError):
            return failure("database_unavailable", 1)
        if all_items:
            items = [get_inbox_item(connection, row["item_id"]) for row in list_inbox_items(connection)
                     if row["followup_id"] is not None and pending_followups_for_conversation(connection, row["conversation_key"])]
        else:
            item = get_inbox_item(connection, args.item)
            if item is None:
                return failure("inbox_item_not_found", 1)
            items = [item]
        for item in items:
            if (item is None or item["followup_id"] is None or not item["message_key"]
                    or not item["contact_name"] or not pending_followups_for_conversation(connection, item["conversation_key"])):
                return failure("inbox_followup_unavailable", 1)
            if item["status"] == "reconcile":
                return failure("hr_followup_reply_unresolved", 1)
        ctx = RunContext(connection=connection, operation_id=operation_id, max_seconds=max_seconds)
        create_hr_operation(ctx, "boss")
        created = True
        results = []
        counts: dict[str, int] = {}
        if items:
            trace = TraceContext.create(log_dir=args.settings.trace_log_dir)
            device = AndroidAdbDevice(args.serial.strip(), config=args.settings.to_adb_config(), trace=trace)
            actions = BossActions(device, boss_package=args.settings.boss_package)
            monitor.note_device_trace(journal, trace)
        for index, item in enumerate(items):
            if ctx.remaining_seconds() <= 0:
                results.append({"item": item["item_id"], "status": "unverified", "reason": "budget_exhausted", "counts": {}})
                break
            if index:
                actions.return_to("messages", timeout_s=ctx.remaining_seconds())
            if journal is not None:
                journal.emit("step.start", workflow=workflow, step=subcommand)
            if subcommand == "verify":
                result = _verify_item(ctx, actions, item)
            else:
                outcome = run_inbox_reply(
                    InboxReplyInput(
                        item_id=item["item_id"], conversation_key=item["conversation_key"],
                        message_key=item["message_key"], followup_ids=tuple(row["followup_id"] for row in
                            pending_followups_for_conversation(connection, item["conversation_key"])),
                        contact_name=item["contact_name"], company=item["company"] or None,
                        preview_hash=_preview_hash(connection, item), serial=args.serial.strip(),
                        operation_id=operation_id, text=text,
                    ), ctx=ctx, actions=actions, keyboard_package=args.settings.adb_keyboard_package,
                    timeout_s=max(0.001, ctx.remaining_seconds()),
                )
                result = {
                    "item": item["item_id"], "status": outcome.status, "reason": outcome.reason_code,
                    "reply_decision_id": outcome.reply_decision_id, "outbound_message_key": outcome.outbound_message_key,
                    "counts": {"selected": 1, "sent": int(outcome.status == "sent"),
                               "unknown": int(outcome.status == "unknown"), "answered": outcome.answered_count,
                               "superseded": outcome.superseded_count},
                }
            results.append(result)
            for key, value in result["counts"].items():
                counts[key] = counts.get(key, 0) + value
            if journal is not None:
                journal.emit("step.end", workflow=workflow, step=subcommand, status=result["status"])
            if result["status"] in {"blocked", "unknown"}:
                break
        successful = {"verified", "missing", "ambiguous", "superseded"} if subcommand == "verify" else {"sent"}
        code = 0 if all(result["status"] in successful for result in results) else 1
        payload = {
            "command": "inbox", "subcommand": subcommand, "operation_id": operation_id,
            "status": results[0]["status"] if len(results) == 1 else "completed" if code == 0 else "failed",
            "reason": next((row["reason"] for row in results if row["status"] not in successful), None),
            "item": args.item, "counts": counts, "results": results,
        }
    except InboxQueryError as error:
        payload = inbox_failure(subcommand, error.reason, operation_id=operation_id)
        code = 1 if error.reason == "inbox_query_failed" else 2
    except RecordError as error:
        payload = inbox_failure(subcommand, error.reason, operation_id=operation_id)
    except (sqlite3.Error, OSError, ValueError):
        payload = inbox_failure(subcommand, "workflow_setup_failed", operation_id=operation_id)
    except Exception:
        payload = inbox_failure(subcommand, "workflow_failed", operation_id=operation_id)
    finally:
        if created:
            try:
                finalize_operation(ctx, status="completed" if code == 0 else "failed", reason=payload.get("reason"),
                                   completed=payload["counts"].get("sent", 0), detail={"counts": payload["counts"]})
            except (RecordError, sqlite3.Error):
                payload = inbox_failure(subcommand, "hr_followup_record_failed", operation_id=operation_id)
                code = 1
        if connection is not None:
            connection.close()
    monitor.emit_summary(journal, workflow, status=payload["status"], reason=payload.get("reason"), counts=payload["counts"])
    return emit_json(payload, code)


def inbox_command(args: Any) -> int:
    """分派本地查询、关闭或设备核对回复；所有分支不调用 LLM。"""

    subcommand = args.subcommand
    if subcommand in {"verify", "reply"}:
        return _device_command(args)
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
