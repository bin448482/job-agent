"""读取本地 Inbox、关闭待办并编排设备核对与会话级人工原文回复。"""

from __future__ import annotations

import json
import math
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from database.models import now_local_iso
from database.queries import InboxQueryError, get_inbox_item, list_inbox_items, open_db

from .._output import emit_json
from ._profile_store import write_profile_and_resume as _supplement_write
from .query import _format_table


SYNC_NOTICE = "数据来自上次同步，非手机实时未读"
_DEFAULT_RECONCILE_REPLY_TIMEOUT_S = 90.0


def _action_timeout(ctx: Any, *, default: float = _DEFAULT_RECONCILE_REPLY_TIMEOUT_S) -> float:
    """把无限总预算换算成有限单动作超时，避免向设备/动作层传入 inf。"""

    remaining = ctx.remaining_seconds()
    if not math.isfinite(remaining):
        return default
    return max(0.001, remaining)


_LIST_FIELDS = (
    "item_id", "conversation_key", "message_key", "followup_id", "contact_name",
    "company", "position", "last_inbound_at", "last_outgoing_at", "last_observed_at",
    "intent", "reason_codes", "missing_fact_keys", "unknown_action_type", "evidence_ref",
    "waiting_message_sent", "status", "resolution",
    "review_decision_id", "review_kind", "review_category",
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


def _supplement_questions(connection: sqlite3.Connection, item_id: str | None, profile: Any) -> list[dict[str, Any]]:
    """按 Inbox 顺序为 pending followup 生成不含聊天正文的补充问题。"""

    from database.queries import pending_followups_for_conversation
    from llm.resume_data import supplement_questions

    if item_id:
        selected = get_inbox_item(connection, item_id)
        if selected is None:
            raise InboxQueryError("inbox_item_not_found")
        items = [selected]
    else:
        items = []
        for row in list_inbox_items(connection):
            if row["followup_id"] is not None and pending_followups_for_conversation(connection, row["conversation_key"]):
                item = get_inbox_item(connection, row["item_id"])
                if item is not None:
                    items.append(item)
    results = []
    for item in items:
        if item["followup_id"] is None:
            continue
        for followup in pending_followups_for_conversation(connection, item["conversation_key"]):
            value = followup.get("decision_value")
            keys = value.get("missing_fact_keys") if isinstance(value, dict) else None
            if not isinstance(keys, list):
                keys = []
            questions = supplement_questions(keys, profile=profile)
            if questions:
                results.append({
                    "item": item["item_id"], "followup_id": followup["followup_id"],
                    "missing_fact_keys": keys,
                    "questions": [question.model_dump() for question in questions],
                })
    return results


def _supplement(args: Any) -> int:
    """只读导出 Inbox 补充问题，或仅将本次答案项同步到本机画像并保留其他既有事实。"""

    subcommand = "supplement"
    if getattr(args, "resume_json", None) and not getattr(args, "answers_file", None):
        return emit_json(inbox_failure(subcommand, "supplement_arguments_invalid"), 2)
    profile_path = Path(getattr(args, "profile", None) or Path.cwd() / "llm" / "profile" / "profile.local.json")
    if not profile_path.is_absolute():
        profile_path = Path.cwd() / profile_path
    try:
        from llm.preflight import load_profile
        loaded = load_profile(profile_path)
        if loaded.profile is None:
            return emit_json(inbox_failure(subcommand, "profile_invalid"), 2)
        profile = loaded.profile
    except Exception:
        return emit_json(inbox_failure(subcommand, "profile_invalid"), 2)
    connection = None
    try:
        connection = open_db(args.settings.db_path, initialize=False, create=False)
        connection.execute("PRAGMA query_only = ON")
        results = _supplement_questions(connection, getattr(args, "item", None), profile)
    except InboxQueryError as error:
        code = 1 if error.reason == "inbox_item_not_found" or error.reason == "inbox_query_failed" else 2
        return emit_json(inbox_failure(subcommand, error.reason), code)
    except (OSError, sqlite3.Error, ValueError):
        return emit_json(inbox_failure(subcommand, "database_unavailable"), 1)
    finally:
        if connection is not None:
            connection.close()
    allowed = {question["fact_id"]: question for row in results for question in row["questions"]}
    if not getattr(args, "answers_file", None):
        payload = {
            "command": "inbox", "subcommand": subcommand, "status": "completed",
            "notice": "补充不会发送消息或处理待办；followup 仍为 pending。",
            "items": results, "counts": {"items": len(results), "questions": sum(len(r["questions"]) for r in results)},
        }
        if args.format == "json":
            return emit_json(payload, 0)
        print("逐条回答以下问题；补充不会发送消息或关闭待办。")
        for row in results:
            for question in row["questions"]:
                print(f"\nitem: {row['item']} | followup: {row['followup_id']} | fact_id: {question['fact_id']}")
                print(f"问题：{question['question']}\n板块：{question['section']}\n格式示例：{question['example_format']}")
        if not results:
            print("没有待补充问题。")
        print(f"\n待办项：{payload['counts']['items']}；问题：{payload['counts']['questions']}")
        return 0
    try:
        answer_path = Path(args.answers_file)
        if not answer_path.is_absolute():
            answer_path = Path.cwd() / answer_path
        answer_doc = json.loads(answer_path.read_text(encoding="utf-8"))
        answers = answer_doc.get("answers") if isinstance(answer_doc, dict) else None
        if not isinstance(answers, list):
            raise ValueError
        from llm.resume_data import ResumeData, ResumeEntry, apply_resume_data, resume_data_from_profile
        old_data = resume_data_from_profile(profile)
        entries = {entry.id: entry for entry in old_data.entries}
        profile_entries = {
            fact.id: ResumeEntry(
                id=fact.id, topic=fact.topic, text=fact.text,
                section=fact.section or "other", order=fact.order, kind=fact.kind,
            ) for fact in profile.facts
        }
        confirmed_ids = set()
        answer_ids = []
        for answer in answers:
            if not isinstance(answer, dict) or not isinstance(answer.get("fact_id"), str):
                raise ValueError
            fact_id = answer["fact_id"]
            if fact_id not in allowed:
                return emit_json(inbox_failure(subcommand, "supplement_answer_unknown_fact"), 2)
            if fact_id in answer_ids:
                raise ValueError
            answer_ids.append(fact_id)
            confirmed = answer.get("confirmed", False)
            if not isinstance(confirmed, bool):
                raise ValueError
            previous = entries.get(fact_id) or profile_entries.get(fact_id)
            section = answer.get("section", allowed[fact_id]["section"])
            topic = answer.get("topic", fact_id)
            order = answer.get("order", previous.order if previous else None)
            kind = answer.get("kind", "fact")
            entry = ResumeEntry(
                id=fact_id, topic=topic, text=answer.get("text"), section=section,
                order=order, kind=kind,
            )
            entries[fact_id] = entry
            if confirmed:
                confirmed_ids.add(fact_id)
        new_data = ResumeData(schema_version=1, revision=old_data.revision, entries=list(entries.values()))
        # 旧快照中的既有可答项未在本次 answers 中修改时，保留其原 handling/source/verified_at。
        preserved_ids = {entry.id for entry in old_data.entries} - set(answer_ids)
        verified_at = now_local_iso()
        updated = apply_resume_data(
            profile, old_data, new_data, confirmed_ids=confirmed_ids,
            verified_at=verified_at, preserved_ids=preserved_ids,
        )
        canonical = resume_data_from_profile(updated).model_dump_json(indent=2, exclude_none=False) + "\n"
        resume_path = Path(getattr(args, "resume_json", None) or (
            Path.cwd() / "data" / "resume" / f"{profile_path.stem.removesuffix('.local')}-resume.json"
        ))
        if not resume_path.is_absolute():
            resume_path = Path.cwd() / resume_path
        if resume_path.resolve() == profile_path.resolve():
            return emit_json(inbox_failure(subcommand, "supplement_arguments_invalid"), 2)
        try:
            _supplement_write(profile_path, resume_path, updated, canonical)
        except Exception:
            return emit_json(inbox_failure(subcommand, "profile_write_failed"), 1)
        handling = {fact_id: "answerable" if fact_id in confirmed_ids else "needs_human" for fact_id in answer_ids}
        payload = {
            "command": "inbox", "subcommand": subcommand, "status": "completed",
            "notice": "补充不会发送消息或处理待办；followup 仍为 pending，需显式 inbox reply/dismiss。",
            "handling": handling, "counts": {"applied": len(answer_ids), "confirmed": len(confirmed_ids)},
        }
        return emit_json(payload, 0)
    except (OSError, UnicodeError, ValueError, TypeError, KeyError):
        return emit_json(inbox_failure(subcommand, "supplement_answers_invalid"), 2)
    except Exception:
        return emit_json(inbox_failure(subcommand, "profile_write_failed"), 1)


def _disclosure_config(profile_path: Path | None = None) -> dict[str, Any]:
    """仅为 show 读取指定画像的披露文本，缺失时说明原因而不阻断详情。"""

    try:
        from llm.preflight import load_profile
    except ImportError:
        return {"status": "unavailable", "reason": "profile_loader_unavailable"}
    result = load_profile(profile_path or Path.cwd() / "llm" / "profile" / "profile.local.json")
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


def _dismiss(connection: sqlite3.Connection, item: dict[str, Any], note: str, operation_id: str,
             authorization_sources: dict[str, str] | None = None) -> dict[str, Any]:
    """用 T2 接口关闭所选具体 followup；保留生命周期原因和本次运行终态。"""

    from workflows.context import RunContext
    from workflows.records import (
        RecordError, create_hr_operation, finalize_operation, resolve_hr_followup,
    )

    if item.get("review_decision_id") is not None:
        from workflows.context import RunContext
        from workflows.records import RecordError
        from workflows.unread_review import resolve_unread_review

        ctx = RunContext(
            connection=connection, operation_id=operation_id, max_seconds=0,
            authorization_sources=authorization_sources or {},
        )
        changed = False
        reason = None
        try:
            changed = resolve_unread_review(
                ctx, int(item["review_decision_id"]), resolution="dismissed", note=note,
            )
        except RecordError as error:
            reason = error.reason
        except sqlite3.Error:
            reason = "unread_review_record_failed"
        counts = {"selected": 1, "dismissed": int(changed)}
        return {
            "command": "inbox", "subcommand": "dismiss", "operation_id": operation_id,
            "status": "completed" if reason is None else "failed", "reason": reason,
            "item": item["item_id"], "followup_id": None,
            "review_decision_id": item["review_decision_id"], "counts": counts,
        }
    if item["followup_id"] is None:
        return inbox_failure("dismiss", "inbox_followup_unavailable", operation_id=operation_id)
    ctx = RunContext(connection=connection, operation_id=operation_id, max_seconds=0,
                     authorization_sources=authorization_sources or {})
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


def _reply_message_key(item: dict[str, Any]) -> str | None:
    """为会话级手动回复选取库内入站锚点；无待办时回退到最新入站消息键。"""

    if isinstance(item.get("message_key"), str) and item["message_key"].strip():
        return item["message_key"]
    inbound = [
        row["message_key"] for row in item.get("context", [])
        if isinstance(row, dict) and row.get("direction") == "inbound"
        and isinstance(row.get("message_key"), str) and row["message_key"].strip()
    ]
    return inbound[-1] if inbound else None


def _has_unresolved_reply_reservation(
    connection: sqlite3.Connection, conversation_key: str,
) -> bool:
    """只检查同会话消息级未决发送（人工预留/自动回复），不含顶部图动作。"""

    return connection.execute(
        """SELECT 1 FROM workflow_decisions AS wd WHERE
             wd.decision_type IN ('hr_followup_reply', 'hr_reply')
             AND wd.subject_type = 'message'
             AND wd.action_result IN ('pending', 'unknown')
             AND wd.subject_key IN (
                 SELECT message_key FROM hr_messages WHERE conversation_key = ?
             )
           LIMIT 1""",
        (conversation_key,),
    ).fetchone() is not None


def _verify_unknown_action(
    ctx: Any, actions: Any, item: dict[str, Any], unknown_type: str | None,
) -> dict[str, Any]:
    """只读核对顶部入口 unknown 待办；证明 requested/done 才结清记录。"""

    from workflows.boss.inbox_reconcile import (
        capture_inbox_reconcile,
        find_reconcile_target,
        judge_inbox_reconcile_capture,
    )
    from workflows.records import (
        UNREAD_TOP_ENTRY_ACTION_TYPES,
        reconcile_unknown_unread_action,
        record_hr_followup_verification,
    )

    if unknown_type not in UNREAD_TOP_ENTRY_ACTION_TYPES:
        return {"item": item["item_id"], "status": "unverified", "reason": "action_not_proven",
                "counts": {"selected": 1, "unverified": 1}}
    target = find_reconcile_target(ctx.connection, item)
    if target is None:
        return {"item": item["item_id"], "status": "unverified",
                "reason": "inbox_reconcile_target_unavailable",
                "counts": {"selected": 1, "unverified": 1}}
    timeout_s = max(0.001, ctx.remaining_seconds())
    capture = capture_inbox_reconcile(target, actions=actions, timeout_s=timeout_s)
    if capture.result is not None:
        result = capture.result
        if result.status == "superseded":
            reconcile_unknown_unread_action(
                ctx,
                discovery_id=target.discovery_id,
                graph_action_id=target.graph_action_id,
                followup_id=item["followup_id"],
                subject_key=item["conversation_key"],
                action_type=target.action_type,
                result="superseded",
                evidence=dict(result.evidence),
                note="unknown_action_superseded",
            )
            return {"item": item["item_id"], "status": "superseded",
                    "reason": result.reason,
                    "counts": {"selected": 1, "superseded": 1}}
        status = "unverified" if result.reason == "budget_exhausted" else "blocked"
        if status == "unverified":
            record_hr_followup_verification(ctx, item["followup_id"], verification={
                "status": "unverified", "reason_code": "budget_exhausted",
                "observed_at": ctx.now_local(), "evidence_ref": None,
                "scan_complete": False, "budget_exhausted": True,
            })
        return {"item": item["item_id"], "status": status, "reason": result.reason,
                "counts": {"selected": 1, status: 1}}
    judged = judge_inbox_reconcile_capture(capture)
    if judged.status == "performed":
        evidence = dict(judged.evidence)
        evidence["source"] = "inbox_verify"
        reconcile_unknown_unread_action(
            ctx,
            discovery_id=target.discovery_id,
            graph_action_id=target.graph_action_id,
            followup_id=item["followup_id"],
            subject_key=item["conversation_key"],
            action_type=target.action_type,
            result="performed",
            evidence=evidence,
            note="unknown_action_verified",
        )
        return {"item": item["item_id"], "status": "verified", "reason": None,
                "counts": {"selected": 1, "verified": 1}}
    record_hr_followup_verification(ctx, item["followup_id"], verification={
        "status": "unverified", "reason_code": "action_not_proven",
        "observed_at": ctx.now_local(), "evidence_ref": None,
        "scan_complete": False, "budget_exhausted": False,
    })
    return {"item": item["item_id"], "status": "unverified", "reason": "action_not_proven",
            "counts": {"selected": 1, "unverified": 1}}


def _is_unknown_send_item(item: dict[str, Any]) -> bool:
    """判断 Inbox 待办是否为未读文本发送 unknown_send（unread_reply_send）。"""

    return (
        "unknown_send" in item.get("reason_codes", [])
        or item.get("unknown_action_type") == "unread_reply_send"
    )


_UNKNOWN_SEND_UNVERIFIED_REASONS = frozenset({
    "target_message_unavailable", "latest_tail_not_visible",
    "outbound_identity_unavailable", "budget_exhausted",
    "contact_scan_incomplete", "conversation_scan_incomplete",
    "action_not_proven", "target_message_not_visible",
    "outbound_matches_multiple", "outbound_text_mismatch",
    "reply_text_unavailable",
})


def _unknown_send_evidence(ctx: Any, result: Any, reason_code: str) -> dict[str, Any]:
    """构造 unknown_send 自动收敛的脱敏证据，不包含聊天正文或绝对路径。"""

    evidence: dict[str, Any] = {
        "source": "inbox_verify",
        "status": "verified",
        "reason_code": reason_code,
        "observed_at": ctx.now_local(),
        "evidence_ref": result.evidence_ref,
        "scan_complete": bool(result.scan_complete),
        "budget_exhausted": bool(result.budget_exhausted),
        "target_inbound_visible": True,
        "unmatched_outbound_message_keys": list(result.outbound_after_target_message_keys),
    }
    if result.filter_restore != "not_needed":
        evidence["filter_restore"] = result.filter_restore
    return evidence


def _unknown_send_pending(
    ctx: Any, item: dict[str, Any], result: Any, reason: str, *,
    status: str = "unverified",
) -> dict[str, Any]:
    """未知发送证据不足时记录核对展示依据并保持 pending，零收敛零重放。"""

    from workflows.records import record_hr_followup_verification

    if status == "unverified" and reason not in _UNKNOWN_SEND_UNVERIFIED_REASONS:
        reason = "action_not_proven"
    elif status == "missing" and reason != "conversation_missing":
        reason = "conversation_missing"
    elif status == "ambiguous" and reason not in {
            "conversation_ambiguous", "contact_ambiguous",
            "conversation_relocated_ambiguous"}:
        reason = "conversation_ambiguous"
    verification: dict[str, Any] = {
        "status": status, "reason_code": reason,
        "observed_at": ctx.now_local(), "evidence_ref": result.evidence_ref,
        "scan_complete": bool(result.scan_complete),
        "budget_exhausted": bool(result.budget_exhausted),
    }
    if result.filter_restore != "not_needed":
        verification["filter_restore"] = result.filter_restore
    record_hr_followup_verification(ctx, item["followup_id"], verification=verification)
    return {
        "item": item["item_id"], "status": status, "reason": reason,
        "counts": {"selected": 1, status: 1},
        "scan_complete": result.scan_complete,
        "budget_exhausted": result.budget_exhausted,
        "filter_restore": result.filter_restore,
    }


def _verify_unknown_send(
    ctx: Any, item: dict[str, Any], result: Any,
) -> dict[str, Any]:
    """按完整只读证据收敛 unknown_send，区分未发出、唯一匹配与不确定情形。"""

    from workflows.records import (
        reconcile_unknown_unread_reply_send, unknown_reply_send_reply_text,
    )

    base = {
        "scan_complete": result.scan_complete,
        "budget_exhausted": result.budget_exhausted,
        "filter_restore": result.filter_restore,
    }
    if result.status == "blocked":
        return {
            "item": item["item_id"], "status": "blocked",
            "reason": result.reason_code or "action_not_proven",
            "counts": {"selected": 1, "blocked": 1}, **base,
        }
    if result.status != "verified":
        reason = result.reason_code or "action_not_proven"
        status = result.status if result.status in {"missing", "ambiguous"} else "unverified"
        return _unknown_send_pending(ctx, item, result, reason, status=status)
    if not result.target_inbound_visible:
        return _unknown_send_pending(ctx, item, result, "target_message_not_visible")
    if result.outbound_after_target_identity_unavailable:
        return _unknown_send_pending(ctx, item, result, "outbound_identity_unavailable")
    if not result.evidence_ref:
        return _unknown_send_pending(ctx, item, result, "action_not_proven")
    expected = unknown_reply_send_reply_text(ctx.connection, item["message_key"])
    if expected is None:
        return _unknown_send_pending(ctx, item, result, "reply_text_unavailable")
    keys = list(result.outbound_after_target_message_keys)
    texts = list(result.outbound_after_target_texts)
    normalized = expected.strip()
    matches = [text for text in texts if isinstance(text, str) and text == normalized]
    if not keys and not texts:
        evidence = _unknown_send_evidence(ctx, result, "outbound_matches_zero")
        reconcile_unknown_unread_reply_send(
            ctx, conversation_key=item["conversation_key"], message_key=item["message_key"],
            followup_id=item["followup_id"], result="not_performed",
            verification=evidence, note="unknown_send_verified_not_sent",
        )
        return {
            "item": item["item_id"], "status": "verified",
            "reason": "outbound_matches_zero",
            "counts": {"selected": 1, "verified": 1}, **base,
        }
    if len(keys) == 1 and len(texts) == 1 and len(matches) == 1:
        evidence = _unknown_send_evidence(ctx, result, "outbound_unique_match")
        reconcile_unknown_unread_reply_send(
            ctx, conversation_key=item["conversation_key"], message_key=item["message_key"],
            followup_id=item["followup_id"], result="performed",
            verification=evidence, outbound_message_key=keys[0],
            outbound_text=texts[0], note="unknown_send_verified_sent",
        )
        return {
            "item": item["item_id"], "status": "verified", "reason": None,
            "counts": {"selected": 1, "verified": 1}, **base,
        }
    if len(keys) > 1 or len(texts) > 1 or len(matches) > 1:
        return _unknown_send_pending(ctx, item, result, "outbound_matches_multiple")
    return _unknown_send_pending(ctx, item, result, "outbound_text_mismatch")


def _verify_item(ctx: Any, actions: Any, item: dict[str, Any]) -> dict[str, Any]:
    """调用 T3 只读核对，记录展示依据并通过既有生命周期入口结清明确结果。"""

    from workflows.boss.inbox_verify import (
        InboxVerifyInput, known_outbound_from_rows, run_inbox_verify,
        top_action_context_from_record,
    )
    from workflows.records import (
        UNREAD_TOP_ENTRY_ACTION_TYPES,
        mark_followup_superseded, record_hr_followup_verification, resolve_hr_followup,
        resolve_unknown_followup,
    )
    from database.queries import (
        pending_followups_for_conversation, recorded_outbound_messages,
        recorded_top_action_context,
    )

    unknown_type = item.get("unknown_action_type")
    if ("unknown_action" in item.get("reason_codes", [])
            or unknown_type in UNREAD_TOP_ENTRY_ACTION_TYPES):
        return _verify_unknown_action(ctx, actions, item, unknown_type)

    known_outbound, known_outbound_messages = known_outbound_from_rows(
        recorded_outbound_messages(ctx.connection, item["conversation_key"]),
    )
    top_action_context = top_action_context_from_record(
        recorded_top_action_context(ctx.connection, item["conversation_key"]),
    )
    result = run_inbox_verify(
        InboxVerifyInput(
            item_id=item["item_id"], conversation_key=item["conversation_key"],
            message_key=item["message_key"], followup_id=item["followup_id"],
            contact_name=item["contact_name"], company=item["company"] or None,
            preview_hash=_preview_hash(ctx.connection, item), serial=actions.device.serial,
            operation_id=ctx.operation_id, job=item.get("position") or None,
        ), actions=actions, timeout_s=max(0.001, ctx.remaining_seconds()),
        known_outbound_keys=known_outbound,
        known_outbound_messages=known_outbound_messages,
        top_action_context=top_action_context,
    )
    counts = {"selected": 1, result.status: 1}
    if (_has_unresolved_reply_reservation(ctx.connection, item["conversation_key"])
            and not _is_unknown_send_item(item)):
        return {"item": item["item_id"], "status": "blocked", "reason": "hr_followup_reply_unresolved", "counts": {"selected": 1}}
    if _is_unknown_send_item(item):
        return _verify_unknown_send(ctx, item, result)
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
        verification = {
            "status": result.status, "reason_code": result.reason_code,
            "observed_at": ctx.now_local(), "evidence_ref": result.evidence_ref,
            "scan_complete": result.scan_complete, "budget_exhausted": result.budget_exhausted,
        }
        if result.filter_restore != "not_needed":
            verification["filter_restore"] = result.filter_restore
        record_hr_followup_verification(ctx, item["followup_id"], verification=verification)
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
    from workflows.boss.inbox_reply import (
        InboxReconcileReplyInput, InboxReplyInput, run_inbox_reconcile_reply, run_inbox_reply,
    )
    from workflows.boss.inbox_reconcile import (
        apply_inbox_reconcile,
        find_reconcile_target,
        run_inbox_reconcile_batch,
    )
    from workflows.context import RunContext
    from workflows.records import (
        UNREAD_TOP_ENTRY_ACTION_TYPES, RecordError, create_hr_operation, finalize_operation,
    )
    from .unread_messages import _REQUIRED_TABLES

    operation_id = args.operation_id
    subcommand = args.subcommand
    def failure(reason: str, code: int) -> int:
        """输出当前 Inbox 命令的稳定失败原因及操作 ID。"""

        return emit_json(inbox_failure(subcommand, reason, operation_id=operation_id), code)

    if not isinstance(args.serial, str) or not args.serial.strip():
        return failure("serial_required", 2)
    all_items = bool(getattr(args, "all", False))
    confirmed_not_sent = getattr(args, "confirmed_not_sent", False) is True
    confirmed_sent = getattr(args, "confirmed_sent", False) is True
    auto_verify_sent = getattr(args, "auto_verify_sent", False) is True
    reconcile_auto_all = False
    auto_reconcile_reply = subcommand == "reconcile-reply" and auto_verify_sent
    decision_id: int | None = None
    if subcommand == "reconcile-reply":
        mode_count = int(confirmed_not_sent) + int(confirmed_sent) + int(auto_verify_sent)
        if mode_count > 1:
            return failure("inbox_reconcile_reply_confirmation_conflict", 2)
        if mode_count == 0:
            return failure("inbox_reconcile_reply_confirmation_required", 2)
        if auto_verify_sent and all_items:
            if args.item:
                return failure("inbox_item_selection_invalid", 2)
            if getattr(args, "decision_id", None) is not None:
                return failure("inbox_reconcile_reply_decision_id_invalid", 2)
            reconcile_auto_all = True
        else:
            if all_items or not args.item:
                return failure("inbox_item_selection_invalid", 2)
            decision_id = getattr(args, "decision_id", None)
            if type(decision_id) is not int or decision_id <= 0:
                return failure("inbox_reconcile_reply_decision_id_invalid", 2)
    elif bool(args.item) == all_items:
        return failure("inbox_item_selection_invalid", 2)
    try:
        max_seconds = int(args.max_seconds)
    except (TypeError, ValueError):
        return failure("max_seconds_invalid", 2)
    if max_seconds < 0 or (
        max_seconds == 0 and subcommand != "reconcile" and not auto_reconcile_reply
    ):
        return failure("max_seconds_invalid", 2)
    unlimited_seconds = max_seconds == 0 and (
        subcommand == "reconcile" or auto_reconcile_reply
    )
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
    try:
        try:
            connection = open_db(args.settings.db_path, initialize=False, create=False)
            integrity = connection.execute("PRAGMA quick_check").fetchall()
            tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if len(integrity) != 1 or integrity[0][0] != "ok" or not _REQUIRED_TABLES.issubset(tables):
                return failure("database_schema_invalid", 1)
        except (OSError, sqlite3.Error, ValueError):
            return failure("database_unavailable", 1)
        reply_targets: list[dict[str, Any]] = []
        if reconcile_auto_all:
            from database.queries import unknown_hr_followup_reply_targets
            reply_targets = unknown_hr_followup_reply_targets(connection)
            if not reply_targets:
                return failure("inbox_reconcile_reply_target_unavailable", 1)
            items = []
        elif all_items:
            items = [get_inbox_item(connection, row["item_id"]) for row in list_inbox_items(connection)
                     if row["followup_id"] is not None and pending_followups_for_conversation(connection, row["conversation_key"])]
        else:
            item = get_inbox_item(connection, args.item)
            if item is None and subcommand in {"reply", "reconcile-reply", "verify"}:
                # 已关闭待办的历史消息键仍可定位到所属会话，供同一会话再次手动回复；
                # 已收敛的 unknown_send 重复 verify 也按历史消息键返回幂等结果。
                row = connection.execute(
                    "SELECT conversation_key FROM hr_messages WHERE message_key = ?",
                    (args.item,),
                ).fetchone()
                if row is not None:
                    candidate = get_inbox_item(connection, str(row["conversation_key"]))
                    if (
                        subcommand != "verify"
                        or (
                            candidate is not None
                            and candidate["status"] == "closed"
                            and _is_unknown_send_item(candidate)
                        )
                    ):
                        item = candidate
            if item is None:
                return failure("inbox_item_not_found", 1)
            items = [item]
        for item in items:
            if item is None or not item["contact_name"]:
                return failure("inbox_followup_unavailable", 1)
            if subcommand == "reply":
                # 手动回复面向整个会话，不要求仍绑定 pending 待办或旧目标消息。
                if not _reply_message_key(item):
                    return failure("inbox_followup_unavailable", 1)
            elif subcommand == "reconcile-reply":
                # 仅收敛用户明确确认未发出/已发送的历史 unknown 回复预占，不要求仍有 pending 待办。
                pass
            elif (item["followup_id"] is None or not item["message_key"]
                    or not pending_followups_for_conversation(connection, item["conversation_key"])):
                already_closed = (
                    subcommand == "verify"
                    and item["status"] == "closed"
                    and _is_unknown_send_item(item)
                    and item["followup_id"] is not None
                    and bool(item["message_key"])
                )
                if not already_closed:
                    return failure("inbox_followup_unavailable", 1)
            if subcommand == "reply" and item["status"] == "reconcile":
                return failure("hr_followup_reply_unresolved", 1)
            if subcommand == "verify" and item["status"] == "reconcile":
                if (_has_unresolved_reply_reservation(connection, item["conversation_key"])
                        and not _is_unknown_send_item(item)):
                    return failure("hr_followup_reply_unresolved", 1)
        if subcommand == "reconcile":
            items = [
                item for item in items
                if item and item.get("status") == "reconcile"
                and item.get("unknown_action_type") in UNREAD_TOP_ENTRY_ACTION_TYPES
            ]
            if not items:
                return failure("inbox_reconcile_target_unavailable", 1)
        ctx = RunContext(
            connection=connection, operation_id=operation_id,
            max_seconds=None if unlimited_seconds else max_seconds,
            authorization_sources=getattr(args, "authorization_sources", {}),
        )
        create_hr_operation(ctx, "boss")
        created = True
        results = []
        counts: dict[str, int] = {}
        if items or reply_targets:
            trace = TraceContext.create(log_dir=args.settings.trace_log_dir)
            device = AndroidAdbDevice(args.serial.strip(), config=args.settings.to_adb_config(), trace=trace)
            actions = BossActions(device, boss_package=args.settings.boss_package)
        def record_result(result: dict[str, Any]) -> None:
            """追加单条结果并累加脱敏计数。"""

            results.append(result)
            for key, value in result["counts"].items():
                counts[key] = counts.get(key, 0) + value

        if reconcile_auto_all:
            from actions.boss.types import BossActionError
            # 自动只读收敛：逐个 unknown 人工回复预占只读核对；失败保持 unknown 并继续其它项。
            for index, target in enumerate(reply_targets):
                remaining = ctx.remaining_seconds()
                if math.isfinite(remaining) and remaining <= 0:
                    for skipped in reply_targets[index:]:
                        results.append({
                            "item": skipped["conversation_key"],
                            "decision_id": skipped["decision_id"],
                            "status": "unverified", "reason": "budget_exhausted",
                            "counts": {},
                        })
                    break
                if index:
                    try:
                        actions.return_to("messages", timeout_s=_action_timeout(ctx))
                    except BossActionError as error:
                        record_result({
                            "item": target["conversation_key"],
                            "decision_id": target["decision_id"],
                            "status": "blocked",
                            "reason": error.reason or "return_to_failed",
                            "counts": {"selected": 1},
                        })
                        continue
                item = (
                    get_inbox_item(connection, target["conversation_key"])
                    if target["conversation_key"] else None
                )
                if (item is None or not item.get("contact_name")
                        or item.get("conversation_key") != target["conversation_key"]):
                    result = {
                        "item": target["conversation_key"],
                        "decision_id": target["decision_id"],
                        "status": "blocked", "reason": "inbox_item_changed",
                        "counts": {"selected": 1},
                    }
                else:
                    try:
                        outcome = run_inbox_reconcile_reply(
                            InboxReconcileReplyInput(
                                item_id=item["item_id"],
                                conversation_key=item["conversation_key"],
                                decision_id=target["decision_id"],
                                contact_name=item["contact_name"],
                                company=item["company"] or None,
                                preview_hash=_preview_hash(connection, item),
                                serial=args.serial.strip(),
                                operation_id=operation_id,
                                auto_verify_sent=True,
                                job=item.get("position") or None,
                            ), ctx=ctx, actions=actions,
                            timeout_s=_action_timeout(ctx),
                        )
                        result = {
                            "item": item["item_id"], "status": outcome.status,
                            "reason": outcome.reason_code, "decision_id": outcome.decision_id,
                            "filter_restore": outcome.filter_restore,
                            "counts": {
                                "selected": 1,
                                "auto_verified_sent": int(outcome.changed),
                            },
                        }
                    except (RecordError, BossActionError) as error:
                        result = {
                            "item": item["item_id"], "status": "blocked",
                            "reason": error.reason, "decision_id": target["decision_id"],
                            "counts": {"selected": 1},
                        }
                record_result(result)
        elif subcommand == "reconcile":
            # reconcile --all：设备取证串行，XML 判定有界并行，结果按输入顺序串行写回。
            resolved: list[tuple[dict[str, Any], Any]] = [
                (item, find_reconcile_target(connection, item)) for item in items
            ]
            targets = [target for _item, target in resolved if target is not None]
            outcomes = run_inbox_reconcile_batch(
                targets, actions=actions,
                timeout_s=(
                    None if unlimited_seconds
                    else max(0.001, ctx.remaining_seconds())
                ),
            ) if targets else []
            outcome_iter = iter(outcomes)
            for item, target in resolved:
                if target is None:
                    result = {
                        "item": item["item_id"], "status": "blocked",
                        "reason": "inbox_reconcile_target_unavailable",
                        "counts": {"selected": 1},
                    }
                else:
                    outcome = next(outcome_iter)
                    if outcome.status in {"performed", "not_performed", "superseded"}:
                        try:
                            apply_inbox_reconcile(ctx, target, outcome)
                            status = f"reconciled_{outcome.status}"
                            reason = outcome.reason
                        except RecordError as error:
                            status, reason = "blocked", error.reason
                    elif outcome.status == "blocked" and outcome.reason == "budget_exhausted":
                        status, reason = "unverified", "budget_exhausted"
                    else:
                        status, reason = outcome.status, outcome.reason
                    result = {
                        "item": item["item_id"], "status": status,
                        "reason": reason, "resume_state": outcome.resume_state,
                        "filter_restore": outcome.filter_restore,
                        "counts": {"selected": 1},
                    }
                record_result(result)
                if (result["status"] in {"blocked", "unknown"}
                        or result["reason"] == "budget_exhausted"):
                    break
        else:
            for index, item in enumerate(items):
                if ctx.remaining_seconds() <= 0:
                    results.append({"item": item["item_id"], "status": "unverified", "reason": "budget_exhausted", "counts": {}})
                    break
                if index:
                    actions.return_to("messages", timeout_s=ctx.remaining_seconds())
                if subcommand == "verify":
                    if (
                        _is_unknown_send_item(item)
                        and item["status"] == "closed"
                        and not pending_followups_for_conversation(
                            connection, item["conversation_key"],
                        )
                    ):
                        # 已收敛的 unknown_send 重复 verify 只返回幂等结果，不重读设备。
                        result = {
                            "item": item["item_id"], "status": "verified",
                            "reason": "already_closed",
                            "counts": {"selected": 1, "verified": 0},
                        }
                    else:
                        result = _verify_item(ctx, actions, item)
                elif subcommand == "reconcile-reply":
                    outcome = run_inbox_reconcile_reply(
                        InboxReconcileReplyInput(
                            item_id=item["item_id"], conversation_key=item["conversation_key"],
                            decision_id=args.decision_id, contact_name=item["contact_name"],
                            company=item["company"] or None,
                            preview_hash=_preview_hash(connection, item), serial=args.serial.strip(),
                            operation_id=operation_id,
                            confirmed_not_sent=confirmed_not_sent,
                            confirmed_sent=confirmed_sent,
                            auto_verify_sent=auto_verify_sent,
                            job=item.get("position") or None,
                        ), ctx=ctx, actions=actions,
                        timeout_s=_action_timeout(ctx),
                    )
                    count_key = (
                        "auto_verified_sent" if auto_verify_sent
                        else "confirmed_sent" if confirmed_sent else "confirmed_not_sent"
                    )
                    result = {
                        "item": item["item_id"], "status": outcome.status,
                        "reason": outcome.reason_code, "decision_id": outcome.decision_id,
                        "filter_restore": outcome.filter_restore,
                        "counts": {
                            "selected": 1,
                            count_key: int(outcome.changed),
                        },
                    }
                else:
                    outcome = run_inbox_reply(
                        InboxReplyInput(
                            item_id=item["item_id"], conversation_key=item["conversation_key"],
                            message_key=_reply_message_key(item),
                            followup_ids=tuple(row["followup_id"] for row in
                                pending_followups_for_conversation(connection, item["conversation_key"])),
                            contact_name=item["contact_name"], company=item["company"] or None,
                            preview_hash=_preview_hash(connection, item), serial=args.serial.strip(),
                            operation_id=operation_id, text=text, job=item.get("position") or None,
                            confirmed_replace_draft=(
                                getattr(args, "confirmed_replace_draft", False) is True
                            ),
                        ), ctx=ctx, actions=actions, keyboard_package=args.settings.adb_keyboard_package,
                        timeout_s=max(0.001, ctx.remaining_seconds()),
                    )
                    result = {
                        "item": item["item_id"], "status": outcome.status, "reason": outcome.reason_code,
                        "reply_decision_id": outcome.reply_decision_id, "outbound_message_key": outcome.outbound_message_key,
                        "filter_restore": outcome.filter_restore,
                        "counts": {"selected": 1, "sent": int(outcome.status == "sent"),
                                   "unknown": int(outcome.status == "unknown"), "answered": outcome.answered_count,
                                   "superseded": outcome.superseded_count},
                    }
                record_result(result)
                if result["status"] in {"blocked", "unknown"}:
                    break
        successful = (
            {"verified", "missing", "ambiguous", "superseded"} if subcommand == "verify"
            else {"reconciled_performed", "reconciled_not_performed", "reconciled_superseded"} if subcommand == "reconcile"
            else {"confirmed_not_sent", "confirmed_sent", "auto_verified_sent"}
            if subcommand == "reconcile-reply"
            else {"sent"}
        )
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
                final_status = (
                    "completed" if code == 0
                    else str(payload.get("status") or "failed")
                )
                finalize_operation(ctx, status=final_status, reason=payload.get("reason"),
                                   completed=payload["counts"].get("sent", 0), detail={"counts": payload["counts"]})
            except (RecordError, sqlite3.Error):
                payload = inbox_failure(subcommand, "hr_followup_record_failed", operation_id=operation_id)
                code = 1
        if connection is not None:
            connection.close()
    return emit_json(payload, code)


def inbox_command(args: Any) -> int:
    """分派本地查询、关闭或设备核对回复；所有分支不调用 LLM。"""

    subcommand = args.subcommand
    if subcommand == "supplement":
        return _supplement(args)
    if subcommand in {"verify", "reply", "reconcile", "reconcile-reply"}:
        return _device_command(args)
    operation_id = None
    if subcommand == "dismiss":
        operation_id = getattr(args, "operation_id", None) or f"inbox-dismiss-{uuid.uuid4().hex}"
        if not args.reason.strip():
            return emit_json(inbox_failure(subcommand, "hr_followup_note_invalid", operation_id=operation_id), 2)
        has_item = bool(getattr(args, "item", None))
        has_followup = getattr(args, "followup_id", None) is not None
        if has_item == has_followup:
            # 必须且只能给出 item 或 followup_id，避免歧义关闭。
            return emit_json(inbox_failure(
                subcommand, "inbox_dismiss_target_invalid", operation_id=operation_id), 2)
    if subcommand == "show" and not getattr(args, "item", None):
        return emit_json(inbox_failure(subcommand, "inbox_item_required", operation_id=operation_id), 2)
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
        if subcommand == "dismiss" and getattr(args, "followup_id", None) is not None:
            from database.queries import pending_followup_target

            target = pending_followup_target(connection, args.followup_id)
            if target is None:
                return emit_json(inbox_failure(
                    subcommand, "inbox_followup_unavailable", operation_id=operation_id), 1)
            payload = _dismiss(connection, target, args.reason, operation_id,
                               getattr(args, "authorization_sources", {}))
            return emit_json(payload, 0 if payload["status"] == "completed" else 1)
        item = get_inbox_item(connection, args.item)
        if item is None:
            return emit_json(inbox_failure(subcommand, "inbox_item_not_found", operation_id=operation_id), 1)
        if subcommand == "show":
            payload = {
                "command": "inbox", "subcommand": "show", "status": "completed",
                "data_asof": item["last_observed_at"], "notice": SYNC_NOTICE,
                # 审核项不含聊天正文；仅会话级 item 才可能展示正文。
                "contains_chat_body": item["conversation_key"] is not None,
                "disclosure": _disclosure_config(
                    Path(getattr(args, "profile", None)).resolve()
                    if getattr(args, "profile", None)
                    else None
                ), "item": item,
            }
            if args.format == "json":
                return emit_json(payload, 0)
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        payload = _dismiss(connection, item, args.reason, operation_id,
                           getattr(args, "authorization_sources", {}))
        return emit_json(payload, 0 if payload["status"] == "completed" else 1)
    except InboxQueryError as error:
        exit_code = 1 if error.reason == "inbox_query_failed" else 2
        return emit_json(inbox_failure(subcommand, error.reason, operation_id=operation_id), exit_code)
    except sqlite3.Error:
        return emit_json(inbox_failure(subcommand, "inbox_query_failed", operation_id=operation_id), 1)
    finally:
        if connection is not None:
            connection.close()
