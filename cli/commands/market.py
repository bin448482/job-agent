"""执行 Job Supervisor 市场分析并输出脱敏的单行结果。"""

from __future__ import annotations

import json
import math
import re
import subprocess
from collections import Counter
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from config import ConfigError, Settings, load_settings
from .._output import emit_json


def _slug(value: str, *, limit: int = 48) -> str:
    """将报告文件名片段压缩为允许的中英文、数字和连字符。"""

    value = re.sub(r"[^\w\u3400-\u9fff-]", "-", value, flags=re.UNICODE)
    value = re.sub(r"[-_]{2,}", "-", value).strip("-_")
    return (value or "market")[:limit].rstrip("-_") or "market"


def _jsonable(value: Any) -> Any:
    """将 dataclass、Pydantic 和容器值转换成稳定 JSON 数据。"""

    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if hasattr(value, "__dataclass_fields__"):
        return asdict(value)
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def _write_text(path: Path, text: str) -> None:
    """创建父目录并以 UTF-8 写入本次市场分析产物。"""

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _read_cache(path: Path) -> dict[str, dict[str, Any]]:
    """加载按稳定缓存键保存的抽取 JSONL；坏行作为缓存未命中。"""

    cache: dict[str, dict[str, Any]] = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                value = json.loads(line)
                if isinstance(value, dict) and isinstance(value.get("cache_key"), str) and isinstance(value.get("extraction"), dict):
                    cache[value["cache_key"]] = value["extraction"]
            except (json.JSONDecodeError, TypeError):
                continue
    except FileNotFoundError:
        pass
    except (OSError, UnicodeDecodeError):
        return {}
    return cache


def _write_cache(path: Path, mapping: dict[str, dict[str, Any]]) -> None:
    """以原子替换方式保存合并后的抽取缓存。"""

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_text(
            "".join(json.dumps({"cache_key": key, "extraction": value}, ensure_ascii=False) + "\n"
                    for key, value in sorted(mapping.items())),
            encoding="utf-8", newline="\n",
        )
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _read_profile_map_cache(path: Path) -> dict[str, dict[str, Any]]:
    """读取画像映射 JSONL；格式损坏的行按缓存未命中处理。"""

    records: dict[str, dict[str, Any]] = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                record = json.loads(line)
                if isinstance(record, dict) and isinstance(record.get("cache_key"), str):
                    records[record["cache_key"]] = record
            except (json.JSONDecodeError, TypeError):
                continue
    except FileNotFoundError:
        pass
    except (OSError, UnicodeDecodeError):
        return {}
    return records


def _write_profile_map_cache(path: Path, records: dict[str, dict[str, Any]]) -> None:
    """原子替换画像映射缓存，保留其他内容键对应的历史项。"""

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_text(
            "".join(json.dumps(records[key], ensure_ascii=False, sort_keys=True) + "\n"
                    for key in sorted(records)),
            encoding="utf-8", newline="\n",
        )
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _ignored(path: Path, repo_root: Path) -> bool:
    """要求报告目标位于仓库且被 Git 忽略后才允许写出。"""

    try:
        relative = path.resolve().relative_to(repo_root.resolve()).as_posix()
        result = subprocess.run(["git", "-C", str(repo_root), "check-ignore", "-q", "--", relative],
                                capture_output=True, check=False)
    except (OSError, ValueError):
        return False
    return result.returncode == 0


def _failure(code: str, *, status: str = "failed", corpus: dict[str, int] | None = None,
             reasons: tuple[str, ...] = (), run_id: str | None = None,
             failed_jobs: int = 0, causes: tuple[str, ...] = ()) -> dict[str, Any]:
    """构造不含文件路径、JD 正文或画像内容的稳定结果。"""

    return {"status": status, "report": None, "report_html": None, "html_style": None,
            "html_style_error": None, "html_target": None, "html_brief": None,
            "corpus": corpus or {}, "top_tags": [],
            "top_gaps": [], "insufficient_reasons": list(reasons),
            "error_codes": sorted({code, *causes}), "failed_jobs": failed_jobs, "run_id": run_id}


def _relative(path: Path, root: Path) -> str:
    """返回报告在仓库内的相对 POSIX 路径；仓库外只返回文件名。"""

    resolved = path.resolve()
    return resolved.relative_to(root.resolve()).as_posix() if resolved.is_relative_to(root.resolve()) else path.name


def market_analyze(
    args: Any,
    *,
    settings: Settings | None = None,
    transport: Any = None,
    now: datetime | None = None,
    enforce_ignored: bool = True,
    data_root: str | Path | None = None,
    probe: Callable[..., str | None] | None = None,
) -> int:
    """读取语料与画像、抽取并聚合岗位要求，生成忽略目录下的报告。"""

    from llm.client import validate_llm_settings
    from llm.market_extract import (
        JobExtraction, ProfileTagMap, extract_job_requirements, extraction_cache_key, jd_hash,
        map_profile_tags, profile_tag_map_cache_key,
    )
    from llm.market_html import generate_market_html
    from llm.preflight import load_profile
    from llm.resume_data import resume_data_from_profile
    from market.aggregate import aggregate_tags, cooccurrence, gap_matrix, time_bucket_stats
    from market.corpus import CorpusFilter, preflight as corpus_preflight, select_corpus, to_jsonl
    from market.report import (
        build_report_brief, render_market_report, render_market_report_html,
        render_single_job_report, verify_model_html,
    )
    from market.taxonomy import Taxonomy

    root = Path.cwd()
    try:
        settings = settings or getattr(args, "settings", None) or load_settings(root / ".env")
    except ConfigError:
        return emit_json(_failure("settings_invalid"), 2)
    config_error = validate_llm_settings(settings)
    if config_error:
        return emit_json(_failure(config_error), 2)
    profile_path = Path(getattr(args, "profile", None) or root / "llm" / "profile" / "profile.local.json")
    loaded = load_profile(profile_path)
    if loaded.profile is None:
        return emit_json(_failure(loaded.error_code or "profile_invalid"), 2)
    profile = loaded.profile
    resume_data = resume_data_from_profile(profile)
    if getattr(args, "probe_llm", False):
        if probe is None:
            from llm.preflight import probe_llm_connectivity
            probe = probe_llm_connectivity
        try:
            error = probe(settings, transport=transport)
        except Exception:
            error = "llm_transport_error"
        if error:
            return emit_json(_failure("preflight_failed", reasons=(error,)), 1)
    try:
        taxonomy = Taxonomy.load(root / "llm" / "skill_taxonomy.json")
    except Exception as exc:
        return emit_json(_failure(getattr(exc, "code", "taxonomy_unavailable")), 1)
    filters = CorpusFilter(
        title_contains=tuple(getattr(args, "title_contains", None) or ()),
        platform=getattr(args, "platform", None), since=getattr(args, "since", None),
        until=getattr(args, "until", None), location_contains=getattr(args, "location_contains", None),
        max_jobs=getattr(args, "max_jobs", None),
    )
    db_path = getattr(args, "db", None) or settings.db_path
    corpus = select_corpus(db_path, filters)
    corpus_counts = {"jobs_total": corpus.jobs_total, "jobs_used": corpus.jobs_used,
                     "jobs_empty_text": corpus.jobs_empty_text, "duplicates_removed": corpus.duplicates_removed}
    if corpus.error:
        return emit_json(_failure(corpus.error, corpus=corpus_counts),
                         2 if corpus.error.startswith("invalid_") else 1)
    readiness = corpus_preflight(corpus)
    if readiness.status == "insufficient":
        return emit_json(_failure("insufficient_sample", status="insufficient", corpus=corpus_counts,
                                  reasons=readiness.reasons), 1)

    stamp = now or datetime.now().astimezone()
    run_id = stamp.strftime("%Y%m%dT%H%M%S") + "-" + uuid4().hex[:8]
    market_root = Path(data_root) if data_root is not None else root / "data"
    run_dir = market_root / "market" / run_id
    cache_path = market_root / "market" / "cache" / "extractions.jsonl"
    profile_map_cache_path = market_root / "market" / "cache" / "profile_tags.jsonl"
    cache = {} if getattr(args, "refresh_extractions", False) else _read_cache(cache_path)
    extractions: list[JobExtraction] = []
    cache_updates: list[dict[str, Any]] = []
    errors: Counter[str] = Counter()
    failures = 0
    for job in corpus.records:
        digest = jd_hash(job.detail_text)
        key = extraction_cache_key(job.job_id, digest, taxonomy.version)
        extraction = None
        if key in cache:
            try:
                extraction = JobExtraction.model_validate(cache[key])
            except Exception:
                extraction = None
        if extraction is None:
            result = extract_job_requirements(settings, job.job_id, job.detail_text, taxonomy, transport=transport)
            extraction = result.extraction
            if extraction is None:
                failures += 1
                errors[result.error_code or "market_extract_failed"] += 1
                continue
            cache_updates.append({"cache_key": key, "extraction": extraction.model_dump(mode="json")})
        extractions.append(extraction)
    failure_limit = max(1, math.ceil(0.1 * len(corpus.records)))
    merged_cache = {**cache, **{item["cache_key"]: item["extraction"] for item in cache_updates}}
    try:
        _write_cache(cache_path, merged_cache)
    except OSError:
        return emit_json(_failure("report_write_failed", corpus=corpus_counts, run_id=run_id), 1)
    if failures >= failure_limit:
        return emit_json(_failure("extraction_failed", corpus=corpus_counts,
                                  reasons=tuple(sorted(errors)), run_id=run_id,
                                  failed_jobs=failures, causes=tuple(errors)), 1)

    map_key = profile_tag_map_cache_key(resume_data.revision, taxonomy.version, resume_data.entries)
    profile_cache = _read_profile_map_cache(profile_map_cache_path)
    mapped = None
    mapping_source = "fresh"
    cached_record = profile_cache.get(map_key)
    if cached_record is not None and not getattr(args, "refresh_profile_map", False):
        try:
            candidate = ProfileTagMap.model_validate(cached_record.get("mapping"))
            if candidate.profile_revision == resume_data.revision and candidate.taxonomy_version == taxonomy.version:
                mapped = candidate
                mapping_source = "cache"
        except Exception:
            pass
    if mapped is None:
        result = map_profile_tags(settings, resume_data.revision, resume_data.entries, taxonomy, transport=transport)
        retryable_map_errors = {"profile_tag_map_invalid", "llm_http_error", "llm_timeout", "llm_transport_error"}
        if result.mapping is None and result.error_code in retryable_map_errors:
            result = map_profile_tags(settings, resume_data.revision, resume_data.entries, taxonomy, transport=transport)
        if result.mapping is None:
            return emit_json(_failure("profile_tag_map_failed", corpus=corpus_counts,
                                      reasons=(result.error_code or "profile_tag_map_failed",), run_id=run_id), 1)
        mapped = result.mapping
        profile_cache[map_key] = {
            "cache_key": map_key, "profile_revision": resume_data.revision,
            "taxonomy_version": taxonomy.version, "entries_hash": "sha256:" + map_key.rsplit(":", 1)[-1],
            "generated_at": stamp.isoformat(), "mapping": mapped.model_dump(mode="json"),
        }
        try:
            _write_profile_map_cache(profile_map_cache_path, profile_cache)
        except OSError:
            return emit_json(_failure("report_write_failed", corpus=corpus_counts, run_id=run_id), 1)
    if readiness.status == "single":
        if not extractions:
            return emit_json(_failure("extraction_failed", corpus=corpus_counts,
                                      reasons=tuple(sorted(errors)), run_id=run_id), 1)
        report_text = render_single_job_report(extractions[0], mapped, corpus.records[0])
        report_html_text = None
        html_source = None
        html_error = None
        direction = _slug((corpus.records[0].company or "company") + "-" + (corpus.records[0].title or "job"))
        filename = f"{stamp:%Y-%m-%d}-{direction}-supervisor.md"
    else:
        demands = aggregate_tags(extractions, len(corpus.records))
        pairs = cooccurrence(extractions)
        times = {job.job_id: job.first_seen_at for job in corpus.records}
        trends = time_bucket_stats(extractions, times)
        gaps = gap_matrix(demands, mapped)
        seniority = Counter(item.seniority for item in extractions if item.seniority)
        domain = Counter(item.domain for item in extractions if item.domain)
        stats = {"tags": demands, "cooccurrence": pairs, "time_buckets": trends,
                 "salary": {"status": "not_enabled", "sample": 0},
                 "extraction": {"succeeded": len(extractions), "failed_jobs": failures,
                                "error_codes": sorted(errors)},
                 "seniority": sorted(seniority.items(), key=lambda item: (-item[1], item[0])),
                 "domain": sorted(domain.items(), key=lambda item: (-item[1], item[0]))}
        fact_topics = {entry.id: entry.topic for entry in resume_data.entries}
        glossary = taxonomy.display_glossary
        report_text = render_market_report(corpus, stats, gaps, mapped, fact_topics=fact_topics,
                                           mapping_source=mapping_source)
        brief = build_report_brief(corpus, stats, gaps, mapped, fact_topics=fact_topics,
                                   mapping_source=mapping_source, glossary=glossary)
        style = getattr(args, "html_style", "default")
        model_html = None
        html_source = "default"
        html_error = None
        if style == "model":
            html_source = "model"
            generated = generate_market_html(settings, brief, transport=transport)
            html_error = generated.error_code or (verify_model_html(generated.html, brief)
                                                  if generated.html is not None else "market_html_empty")
            if html_error:
                html_source = "fallback"
            else:
                model_html = generated.html
            report_html_text = model_html if model_html is not None else render_market_report_html(
                corpus, stats, gaps, mapped, fact_topics=fact_topics, mapping_source=mapping_source,
                glossary=glossary)
        elif style == "agent":
            html_source = "agent"
            report_html_text = None
        else:
            report_html_text = render_market_report_html(
                corpus, stats, gaps, mapped, fact_topics=fact_topics, mapping_source=mapping_source,
                glossary=glossary)
        direction = _slug("-".join(filters.title_contains) or "all-directions")
        filename = f"{stamp:%Y-%m-%d}-market-{direction}-supervisor.md"
    out_dir = Path(getattr(args, "out", None) or (market_root / "reports"))
    report_path = out_dir / filename
    html_target_path = report_path.with_suffix(".html") if (
        report_html_text is not None or html_source == "agent") else None
    brief_path = report_path.with_suffix(".brief.json") if html_source == "agent" else None
    if enforce_ignored and (not _ignored(report_path, root)
                            or (html_target_path is not None and not _ignored(html_target_path, root))
                            or (brief_path is not None and not _ignored(brief_path, root))):
        return emit_json(_failure("report_path_not_ignored", corpus=corpus_counts, run_id=run_id), 1)
    try:
        _write_text(report_path, report_text)
        if report_html_text is not None and html_target_path is not None:
            _write_text(html_target_path, report_html_text)
        if brief_path is not None:
            _write_text(brief_path, json.dumps(brief, ensure_ascii=False, indent=2) + "\n")
        _write_text(run_dir / "corpus.jsonl", to_jsonl(corpus))
        _write_text(run_dir / "extractions.jsonl", "".join(json.dumps(item.model_dump(mode="json"), ensure_ascii=False) + "\n" for item in extractions))
        artifact_stats = stats if readiness.status != "single" else {"mode": "single", "market_statistics": "not_applicable"}
        artifact_gaps = gaps if readiness.status != "single" else []
        _write_text(run_dir / "stats.json", json.dumps(_jsonable(artifact_stats), ensure_ascii=False, indent=2) + "\n")
        _write_text(run_dir / "profile_tags.json", json.dumps(mapped.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n")
        _write_text(run_dir / "gaps.json", json.dumps(_jsonable(artifact_gaps), ensure_ascii=False, indent=2) + "\n")
    except OSError:
        return emit_json(_failure("report_write_failed", corpus=corpus_counts, run_id=run_id), 1)
    report_value = _relative(report_path, root)
    top_tags = [] if readiness.status == "single" else [{"tag": item.tag, "count": item.job_count} for item in demands[:10]]
    top_gaps = [] if readiness.status == "single" else [{"tag": item.tag, "priority": item.priority} for item in gaps[:10]]
    return emit_json({"status": "ok", "report": report_value,
                      "report_html": _relative(html_target_path, root) if report_html_text is not None and html_target_path is not None else None,
                      "html_style": html_source, "html_style_error": html_error,
                      "html_target": _relative(html_target_path, root) if html_source == "agent" and html_target_path is not None else None,
                      "html_brief": _relative(brief_path, root) if brief_path is not None else None,
                      "corpus": corpus_counts,
                      "top_tags": top_tags, "top_gaps": top_gaps,
                      "insufficient_reasons": list(trends.reasons) if readiness.status != "single" and trends.status != "ok" else [],
                      "error_codes": sorted(errors), "failed_jobs": failures, "run_id": run_id,
                      "profile_map_source": mapping_source, "profile_revision": resume_data.revision,
                      "taxonomy_version": taxonomy.version}, 0)


def market_verify_html(args: Any) -> int:
    """校验外部 agent 写入的 HTML 页面，只读不写文件。"""

    from market.report import verify_model_html

    html_file = Path(getattr(args, "html", "") or "")
    try:
        brief = json.loads(Path(args.brief).read_text(encoding="utf-8"))
        html = html_file.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return emit_json({"status": "failed", "reason": "input_unreadable", "report_html": None,
                          "html_style_error": "input_unreadable"}, 2)
    reason = verify_model_html(html, brief) if isinstance(brief, dict) else "input_invalid"
    if reason is None:
        return emit_json({"status": "ok", "reason": None,
                          "report_html": _relative(html_file, Path.cwd()), "html_style_error": None}, 0)
    return emit_json({"status": "invalid", "reason": reason, "report_html": None,
                      "html_style_error": reason}, 1)


def market_command(args: Any) -> int:
    """按 market 子命令分派分析或外部页面校验。"""

    if getattr(args, "subcommand", "analyze") == "html-verify":
        return market_verify_html(args)
    return market_analyze(args)


__all__ = ["market_analyze", "market_command", "market_verify_html"]
