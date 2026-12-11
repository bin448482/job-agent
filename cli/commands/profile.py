"""画像初始化、导入、确认写回、渲染与待补汇总的本地 CLI。"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from .._output import emit_json
from ._profile_store import (
    atomic_write,
    default_profile_path,
    default_resume_path,
    is_git_ignored,
    profile_stem,
    resolve_path,
    write_ignored_file,
    write_profile_and_resume,
)


def _fail(subcommand: str, reason: str, code: int = 2) -> int:
    """构造不含画像正文或路径的稳定失败结果。"""

    return emit_json({
        "command": "profile", "subcommand": subcommand, "status": "failed",
        "reason": reason, "counts": {},
    }, code)


def _ok(subcommand: str, code: int = 0, **fields: Any) -> int:
    """构造不含画像正文的成功结果。"""

    payload = {"command": "profile", "subcommand": subcommand, "status": "completed"}
    payload.update(fields)
    return emit_json(payload, code)


def _relative(path: Path) -> str:
    """返回相对当前工作目录的路径文本，仓库外保留原绝对路径。"""

    try:
        return os.path.relpath(path.resolve(), Path.cwd())
    except ValueError:
        return str(path)


def _load_profile(profile_path: Path) -> Any:
    """严格读取画像；失败返回 None，由调用方报告稳定原因码。"""

    from llm.preflight import load_profile

    result = load_profile(profile_path)
    return result.profile


def _profile_path(args: Any) -> Path:
    """解析画像路径参数，缺省为默认本机画像。"""

    return resolve_path(getattr(args, "profile", None), default_profile_path())


_PERMISSION_FIELDS = ("handling", "source", "verified_at", "source_revision")


def _normalize_candidates(value: Any) -> tuple[Any, int]:
    """剥离候选条目中已知的权限类字段并计数；其余未知字段仍由严格合同拒绝。

    候选生产者（agent/手工 JSON）常从画像事实顺带写入 ``handling`` 等字段，
    但候选本身不授予可答权限，权限只在 apply 时由显式确认决定，故忽略其取值。
    """

    if not isinstance(value, dict) or not isinstance(value.get("entries"), list):
        return value, 0
    stripped = 0
    entries = []
    for entry in value["entries"]:
        if not isinstance(entry, dict):
            entries.append(entry)
            continue
        cleaned = dict(entry)
        for field_name in _PERMISSION_FIELDS:
            if field_name in cleaned:
                del cleaned[field_name]
                stripped += 1
        entries.append(cleaned)
    return {**value, "entries": entries}, stripped


def _timestamp() -> str:
    """生成用于本机派生文件名的本地时间戳。"""

    return datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")


def _init(args: Any) -> int:
    """从虚构模板创建空事实画像，可选覆盖身份与业务字段，不覆盖已有文件。"""

    subcommand = "init"
    profile_path = _profile_path(args)
    if profile_path.exists() or profile_path.is_symlink():
        return _fail(subcommand, "profile_exists")
    if not is_git_ignored(profile_path):
        return _fail(subcommand, "profile_privacy_invalid")
    example_path = Path.cwd() / "llm" / "profile" / "profile.example.json"
    try:
        document = json.loads(example_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return _fail(subcommand, "profile_write_failed", 1)
    if not isinstance(document, dict):
        return _fail(subcommand, "profile_write_failed", 1)
    document["facts"] = []
    identity = dict(document.get("identity") or {})
    if getattr(args, "disclosure", None):
        identity["disclosure"] = args.disclosure
    document["identity"] = identity
    if getattr(args, "greeting", None):
        document["new_job_greeting"] = args.greeting
    else:
        # 模板招呼含“虚构示例”字样，未显式提供时不得成为真实发送文案。
        document.pop("new_job_greeting", None)
    if getattr(args, "keeps_contact", None) is not None:
        document["keeps_contact"] = bool(args.keeps_contact)
    if getattr(args, "salary_floor_k", None) is not None:
        document["salary_floor_k"] = args.salary_floor_k
    try:
        from llm.schemas import Profile

        profile = Profile.model_validate(document)
    except Exception:
        return _fail(subcommand, "profile_invalid")
    try:
        atomic_write(
            profile_path,
            profile.model_dump_json(indent=2, exclude_none=False).encode("utf-8") + b"\n",
        )
    except OSError:
        return _fail(subcommand, "profile_write_failed", 1)
    return _ok(subcommand, profile=_relative(profile_path),
               counts={"facts": 0, "revision": profile.source.revision})


def _import(args: Any) -> int:
    """把 Markdown/文本或 ResumeData JSON 规范为全待确认的候选文件。"""

    subcommand = "import"
    source = resolve_path(getattr(args, "from_file", None), Path.cwd())
    fmt = getattr(args, "format", None) or "auto"
    profile = None
    if getattr(args, "profile", None):
        profile = _load_profile(_profile_path(args))
        if profile is None:
            return _fail(subcommand, "profile_invalid")
    try:
        if fmt == "auto":
            fmt = "resume-json" if source.suffix.casefold() == ".json" else "markdown"
        stripped_fields = 0
        if fmt == "resume-json":
            from llm.client import parse_json
            from llm.resume_data import ResumeData

            value, stripped_fields = _normalize_candidates(
                parse_json(source.read_text(encoding="utf-8"))
            )
            data = ResumeData.model_validate(value)
        elif fmt == "markdown":
            from llm.resume_import import parse_resume_markdown

            revision = profile.source.revision if profile is not None else 0
            data = parse_resume_markdown(
                source.read_text(encoding="utf-8"), revision=revision,
            )
        else:
            return _fail(subcommand, "profile_import_invalid")
    except Exception:
        return _fail(subcommand, "profile_import_invalid")
    out = resolve_path(
        getattr(args, "out", None),
        Path.cwd() / "data" / "profile" / f"import-{_timestamp()}.json",
    )
    try:
        write_ignored_file(
            out, data.model_dump_json(indent=2, exclude_none=False).encode("utf-8") + b"\n",
        )
    except ValueError:
        return _fail(subcommand, "profile_out_not_ignored")
    except OSError:
        return _fail(subcommand, "profile_write_failed", 1)
    existing_ids = {fact.id for fact in profile.facts} if profile is not None else set()
    sections = Counter(entry.section for entry in data.entries)
    normalized_texts = {
        " ".join(entry.text.casefold().split()) for entry in data.entries
    }
    return _ok(
        subcommand, out=_relative(out),
        counts={
            "entries": len(data.entries),
            "stripped_permission_fields": stripped_fields,
            "duplicate_texts": len(data.entries) - len(normalized_texts),
            "existing_id_conflicts": sum(1 for e in data.entries if e.id in existing_ids),
            "sections": dict(sorted(sections.items())),
        },
    )


def _apply(args: Any) -> int:
    """将候选 ResumeData 经显式确认写入画像；未确认条目保持 needs_human。"""

    subcommand = "apply"
    profile_path = _profile_path(args)
    profile = _load_profile(profile_path)
    if profile is None:
        return _fail(subcommand, "profile_invalid")
    candidates_path = resolve_path(getattr(args, "candidates", None), Path.cwd())
    try:
        from llm.client import parse_json
        from llm.resume_data import ResumeData

        candidate_value, stripped_fields = _normalize_candidates(
            parse_json(candidates_path.read_text(encoding="utf-8"))
        )
        new_data = ResumeData.model_validate(candidate_value)
    except Exception:
        return _fail(subcommand, "profile_import_invalid")
    entry_ids = {entry.id for entry in new_data.entries}
    if getattr(args, "confirm_all", False):
        confirmed_ids = set(entry_ids)
    else:
        raw = getattr(args, "confirm_ids", None) or ""
        confirmed_ids = {part.strip() for part in str(raw).split(",") if part.strip()}
    if not confirmed_ids <= entry_ids:
        return _fail(subcommand, "profile_confirm_unknown_id")
    from llm.resume_data import apply_resume_data, resume_data_from_profile

    old_data = resume_data_from_profile(profile)
    retired = {entry.id for entry in old_data.entries} - entry_ids
    verified_at = datetime.now().astimezone().isoformat() if confirmed_ids else None
    try:
        updated = apply_resume_data(
            profile, old_data, new_data,
            confirmed_ids=confirmed_ids, verified_at=verified_at,
        )
        canonical = resume_data_from_profile(updated).model_dump_json(
            indent=2, exclude_none=False,
        ) + "\n"
    except Exception:
        return _fail(subcommand, "profile_invalid")
    resume_path = resolve_path(getattr(args, "resume_json", None), default_resume_path(profile_path))
    if resume_path.resolve() == profile_path.resolve():
        return _fail(subcommand, "profile_arguments_invalid")
    try:
        write_profile_and_resume(profile_path, resume_path, updated, canonical)
    except ValueError as error:
        reason = str(error) if str(error).startswith("profile_backup_") else "profile_write_failed"
        return _fail(subcommand, reason, 1)
    except Exception:
        return _fail(subcommand, "profile_write_failed", 1)
    return _ok(
        subcommand, profile=_relative(profile_path), resume_json=_relative(resume_path),
        notice="数字/日期需自行核对" if getattr(args, "confirm_all", False) else None,
        counts={
            "applied": len(new_data.entries),
            "stripped_permission_fields": stripped_fields,
            "confirmed": len(confirmed_ids),
            "needs_human": len(new_data.entries) - len(confirmed_ids),
            "retired": len(retired),
            "revision": updated.source.revision,
        },
    )


def _render(args: Any) -> int:
    """用既有渲染纯函数生成派生 HTML 与 canonical JSON，不改画像。"""

    subcommand = "render"
    profile_path = _profile_path(args)
    profile = _load_profile(profile_path)
    if profile is None:
        return _fail(subcommand, "profile_invalid")
    template = getattr(args, "template", None) or "default"
    from llm.resume_data import resume_data_from_profile
    from llm.resume_html import render_resume_html

    try:
        html = render_resume_html(profile, template=template)
    except ValueError:
        return _fail(subcommand, "resume_template_unknown")
    out_dir = resolve_path(
        getattr(args, "out", None), Path.cwd() / "data" / "resume",
    )
    stem = profile_stem(profile_path)
    html_path = out_dir / f"{stem}-resume-{template}.html"
    resume_path = out_dir / f"{stem}-resume.json"
    if not is_git_ignored(html_path) or not is_git_ignored(resume_path):
        return _fail(subcommand, "profile_out_not_ignored")
    canonical = resume_data_from_profile(profile).model_dump_json(
        indent=2, exclude_none=False,
    ) + "\n"
    try:
        atomic_write(html_path.resolve(), html.encode("utf-8"))
        atomic_write(resume_path.resolve(), canonical.encode("utf-8"))
    except OSError:
        return _fail(subcommand, "profile_write_failed", 1)
    return _ok(
        subcommand, notice="HTML 为派生展示，不是画像事实源",
        html=_relative(html_path), html_absolute=str(html_path.resolve()),
        resume_json=_relative(resume_path),
        counts={"entries": len(resume_data_from_profile(profile).entries)},
    )


def _pending(args: Any) -> int:
    """复用既有问题生成并跨会话去重，写出可经 inbox supplement 回写的模板。"""

    subcommand = "pending"
    profile = _load_profile(_profile_path(args))
    if profile is None:
        return _fail(subcommand, "profile_invalid")
    settings = getattr(args, "settings", None)
    db_value = getattr(args, "db", None) or getattr(settings, "db_path", None)
    if not db_value:
        return _fail(subcommand, "database_unavailable", 1)
    from database.queries import InboxQueryError, open_db
    from .inbox import _supplement_questions

    connection = None
    try:
        connection = open_db(db_value, initialize=False, create=False)
        connection.execute("PRAGMA query_only = ON")
        rows = _supplement_questions(connection, getattr(args, "item", None), profile)
    except InboxQueryError as error:
        code = 1 if error.reason in {"inbox_item_not_found", "inbox_query_failed"} else 2
        return _fail(subcommand, error.reason, code)
    except (OSError, sqlite3.Error, ValueError):
        return _fail(subcommand, "database_unavailable", 1)
    finally:
        if connection is not None:
            connection.close()
    deduped: dict[str, dict[str, Any]] = {}
    for row in rows:
        for question in row["questions"]:
            deduped.setdefault(question["fact_id"], question)
    answers = [
        {
            "fact_id": question["fact_id"], "question": question["question"],
            "section": question["section"], "text": "", "confirmed": False,
        }
        for question in deduped.values()
    ]
    out = resolve_path(
        getattr(args, "out", None),
        Path.cwd() / "data" / "profile" / f"pending-{_timestamp()}.json",
    )
    try:
        write_ignored_file(
            out, (json.dumps({"answers": answers}, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        )
    except ValueError:
        return _fail(subcommand, "profile_out_not_ignored")
    except OSError:
        return _fail(subcommand, "profile_write_failed", 1)
    return _ok(
        subcommand, out=_relative(out),
        counts={"items": len(rows), "questions": len(answers)},
    )


def _extract(args: Any) -> int:
    """从仅人工的已核验答复抽取待确认候选并生成完整候选快照；不写画像。"""

    subcommand = "extract"
    profile_path = _profile_path(args)
    profile = _load_profile(profile_path)
    if profile is None:
        return _fail(subcommand, "profile_invalid")
    limit = getattr(args, "limit", 10)
    if type(limit) is not int or limit <= 0:
        return _fail(subcommand, "profile_arguments_invalid")
    settings = getattr(args, "settings", None)
    if settings is None:
        return _fail(subcommand, "llm_config_missing")
    from llm.client import validate_llm_settings

    config_error = validate_llm_settings(settings)
    if config_error:
        return _fail(subcommand, config_error)
    out = resolve_path(
        getattr(args, "out", None),
        Path.cwd() / "data" / "profile" / "candidates-extract.json",
    )
    ledger_path = resolve_path(
        getattr(args, "ledger", None),
        Path.cwd() / "data" / "profile" / "extracted-ledger.json",
    )
    if not is_git_ignored(out) or not is_git_ignored(ledger_path):
        return _fail(subcommand, "profile_out_not_ignored")
    if out.resolve() == profile_path.resolve() or ledger_path.resolve() == profile_path.resolve():
        return _fail(subcommand, "profile_arguments_invalid")

    from llm.profile_extract import extract_profile_candidates
    from llm.resume_data import ResumeData, resume_data_from_profile

    # 先载入未应用队列与台账；损坏时不调用模型、不覆盖已有派生文件。
    canonical = resume_data_from_profile(profile)
    queued_existing: list[Any] = []
    try:
        if out.exists():
            value, _ = _normalize_candidates(
                json.loads(out.read_text(encoding="utf-8")),
            )
            previous = ResumeData.model_validate(value)
            queued_existing = [
                entry for entry in previous.entries
                if entry.id not in {item.id for item in canonical.entries}
            ]
    except Exception:
        return _fail(subcommand, "profile_write_failed", 1)
    ledger: dict[str, Any] = {}
    try:
        if ledger_path.exists():
            document = json.loads(ledger_path.read_text(encoding="utf-8"))
            if isinstance(document, dict) and isinstance(document.get("sources"), dict):
                ledger = dict(document["sources"])
            else:
                return _fail(subcommand, "profile_ledger_invalid", 1)
    except (OSError, UnicodeDecodeError, ValueError):
        return _fail(subcommand, "profile_ledger_invalid", 1)

    from database.queries import open_db

    db_value = getattr(args, "db", None) or getattr(settings, "db_path", None)
    if not db_value:
        return _fail(subcommand, "database_unavailable", 1)
    connection = None
    sources: list[dict[str, Any]] = []
    try:
        connection = open_db(db_value, initialize=False, create=False)
        connection.execute("PRAGMA query_only = ON")
        human_keys: list[str] = []
        for row in connection.execute(
            """SELECT decision_value FROM workflow_decisions
               WHERE workflow_id = 'unread_hr' AND decision_type = 'hr_followup_reply'
               AND action_result = 'performed' ORDER BY id"""
        ):
            try:
                payload = json.loads(row[0])
            except (TypeError, ValueError):
                continue
            key = payload.get("outbound_message_key") if isinstance(payload, dict) else None
            if isinstance(key, str) and key and key not in human_keys:
                human_keys.append(key)
        if human_keys:
            placeholders = ",".join("?" * len(human_keys))
            rows = connection.execute(
                f"""SELECT message_key, conversation_key, content, observed_at
                    FROM hr_messages WHERE message_key IN ({placeholders})
                    AND direction = 'outbound' AND message_type = 'text'
                    AND classification = 'new_outbound_verified'
                    AND content IS NOT NULL AND TRIM(content) <> ''
                    ORDER BY observed_at, id""",
                human_keys,
            ).fetchall()
            for row in rows:
                question_row = connection.execute(
                    """SELECT content FROM hr_messages
                       WHERE conversation_key = ? AND direction = 'inbound'
                       AND observed_at <= ? ORDER BY observed_at DESC, id DESC LIMIT 1""",
                    (row["conversation_key"], row["observed_at"]),
                ).fetchone()
                sources.append({
                    "message_key": row["message_key"],
                    "content": row["content"],
                    "question": question_row["content"] if question_row else None,
                })
    except (OSError, sqlite3.Error, ValueError):
        return _fail(subcommand, "database_unavailable", 1)
    finally:
        if connection is not None:
            connection.close()

    def digest(content: str) -> str:
        """返回答复原文的台账哈希。"""

        return hashlib.sha256(content.encode("utf-8")).hexdigest()

    pending_sources = [
        source for source in sources
        if ledger.get(source["message_key"]) != digest(source["content"])
    ][:limit]
    disclosure = profile.identity.disclosure
    known_texts = {
        " ".join(entry.text.casefold().split())
        for entry in (*canonical.entries, *queued_existing)
    }
    queued_new: list[Any] = []
    used_ids = {entry.id for entry in (*canonical.entries, *queued_existing)}
    counts = {"sources": len(pending_sources), "added": 0, "skipped": 0, "filtered": 0, "errors": 0}
    error_codes: set[str] = set()
    from llm.resume_data import ResumeEntry

    for source in pending_sources:
        answer = source["content"].replace(disclosure, "").strip()
        normalized_answer = " ".join(answer.casefold().split())
        if not answer or normalized_answer in known_texts:
            ledger[source["message_key"]] = digest(source["content"])
            counts["skipped"] += 1
            continue
        result = extract_profile_candidates(
            settings, source["question"], answer,
        )
        counts["filtered"] += result.filtered_count
        if result.error_code:
            counts["errors"] += 1
            error_codes.add(result.error_code)
            continue
        ledger[source["message_key"]] = digest(source["content"])
        for entry in result.entries:
            normalized = " ".join(entry.text.casefold().split())
            if normalized in known_texts:
                counts["filtered"] += 1
                continue
            suffix = hashlib.sha256(
                f"{source['message_key']}\x1f{normalized}".encode("utf-8")
            ).hexdigest()[:12]
            candidate_id = f"ext_{suffix}"
            serial = 2
            while candidate_id in used_ids:
                candidate_id = f"ext_{suffix}_{serial}"
                serial += 1
            used_ids.add(candidate_id)
            known_texts.add(normalized)
            queued_new.append(ResumeEntry(
                id=candidate_id, section=entry.section, topic=entry.topic,
                text=entry.text, kind=entry.kind, order=0,
            ))
            counts["added"] += 1

    merged: list[Any] = list(canonical.entries)
    next_order: dict[str, int] = {}
    for entry in canonical.entries:
        next_order[entry.section] = max(next_order.get(entry.section, -1), entry.order or 0)
    for entry in (*queued_existing, *queued_new):
        if entry.id in {item.id for item in merged}:
            counts["filtered"] += 1
            continue
        next_order[entry.section] = next_order.get(entry.section, -1) + 1
        merged.append(entry.model_copy(update={"order": next_order[entry.section]}))
    snapshot = ResumeData(
        schema_version=1, revision=profile.source.revision, entries=merged,
    )
    try:
        # 先写候选快照再写台账：快照失败不标记已处理，台账失败可凭队列文本去重。
        write_ignored_file(
            out, snapshot.model_dump_json(indent=2, exclude_none=False).encode("utf-8") + b"\n",
        )
        write_ignored_file(
            ledger_path,
            (json.dumps({"sources": ledger}, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        )
    except ValueError:
        return _fail(subcommand, "profile_out_not_ignored")
    except OSError:
        return _fail(subcommand, "profile_write_failed", 1)
    payload = {
        "command": "profile", "subcommand": subcommand,
        "status": "partial" if counts["errors"] else "completed",
        "reason": sorted(error_codes)[0] if error_codes else None,
        "errors": sorted(error_codes),
        "out": _relative(out), "ledger": _relative(ledger_path),
        "notice": "候选均为待确认；apply 时须确认保留的 canonical 条目与选中的 ext 条目",
        "counts": {
            **counts,
            "queued": len(merged) - len(canonical.entries),
            "entries": len(merged),
        },
    }
    return emit_json(payload, 1 if counts["errors"] else 0)


def profile_command(args: Any) -> int:
    """分派 profile 子命令；extract 调用受限模型，其余分支为纯本地操作。"""

    subcommand = getattr(args, "subcommand", None)
    handler = {
        "init": _init, "import": _import, "apply": _apply,
        "render": _render, "pending": _pending, "extract": _extract,
    }.get(subcommand)
    if handler is None:
        return _fail(str(subcommand), "profile_arguments_invalid")
    return handler(args)


__all__ = ["profile_command"]
