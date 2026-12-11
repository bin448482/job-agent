"""对本机回放帧运行脱敏视觉预筛并写回标签候选。"""

from __future__ import annotations

import argparse
import json
import math
import random
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from actions.boss.navigation import BOSS_PACKAGE, _classify_ui
from actions.boss.types import PageKind
from config import load_settings
from llm.client import _urllib_transport, request_json
from tests.replay.catalog import load_catalog


CATALOG_PATH = Path("data/analysis/replay/catalog.json")
REPORT_PATH = Path("data/analysis/replay/prescreen-report.json")
PROMPT_VERSION = "replay_page_prescreen_v1"
PAGE_TYPES = {"messages", "detail", "chat", "filter", "dialog", "other"}
CONFIDENCES = {"high", "medium", "low"}
REASON_CODES = {
    "message_list_structure", "job_detail_structure", "chat_structure",
    "filter_structure", "dialog_structure", "no_recognizable_ui",
    "image_unreadable",
}
PAGE_TYPE_ZH = {
    "messages": "消息列表", "detail": "职位详情", "chat": "聊天",
    "filter": "筛选面板", "dialog": "弹窗", "other": "其他/未识别",
}
FORMAT_ERRORS = {"model_json_invalid", "model_json_duplicate_key"}
SYSTEM_PROMPT = (
    "仅根据随请求提供的截图判断当前页面类别。不要读取或输出 OCR 文本、姓名、公司、"
    "职位、聊天内容、时间或任何数字。只返回严格 JSON，字段必须且只能是 page_type、"
    "confidence、reason_code。page_type 只能是 messages/detail/chat/filter/dialog/other；"
    "confidence 只能是 high/medium/low；reason_code 只能是 message_list_structure、"
    "job_detail_structure、chat_structure、filter_structure、dialog_structure、"
    "no_recognizable_ui、image_unreadable。无法看见图片时使用 other、low、image_unreadable。"
)


class PrescreenPayload(BaseModel):
    """把发送给模型的输入限制为固定页面类别任务。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    task: str = "classify_page_type"


def parse_prediction(value: object) -> dict[str, str] | None:
    """仅接受键和值都精确符合预筛枚举的 JSON 对象。"""
    if not isinstance(value, dict) or set(value) != {"page_type", "confidence", "reason_code"}:
        return None
    page_type = value.get("page_type")
    confidence = value.get("confidence")
    reason_code = value.get("reason_code")
    if page_type not in PAGE_TYPES or confidence not in CONFIDENCES or reason_code not in REASON_CODES:
        return None
    return {"page_type": page_type, "confidence": confidence, "reason_code": reason_code}


def classifier_page_type(package: str, activity: str | None, xml: str) -> str:
    """把 BOSS 代码分类器页面状态映射到 catalog 页面枚举。"""
    kind = _classify_ui(package, activity, xml).kind
    return {
        PageKind.MESSAGES: "messages",
        PageKind.JOB_DETAIL: "detail",
        PageKind.CHAT: "chat",
        PageKind.DIALOG: "dialog",
    }.get(kind, "other")


def classify_frame(
    frame: dict[str, Any],
    png: bytes,
    settings: Any,
    *,
    transport: Any = None,
) -> tuple[str, dict[str, str] | None]:
    """调用视觉模型并只返回经过严格格式校验的类别字段。"""
    def strict_transport(url: str, headers: Any, body: bytes, timeout: float) -> tuple[int, bytes]:
        """拒绝客户端兼容层会放宽接受的 fenced JSON 或额外说明文本。"""
        frame["prescreen_attempted"] = True
        status, response_body = (transport or _urllib_transport)(url, headers, body, timeout)
        if not 200 <= status < 300:
            return status, response_body
        try:
            envelope = json.loads(response_body.decode("utf-8"))
            content = envelope["choices"][0]["message"]["content"]
            if not isinstance(content, str) or not isinstance(json.loads(content), dict):
                raise ValueError
        except (KeyError, IndexError, TypeError, UnicodeDecodeError, ValueError):
            rejected = {"choices": [{"message": {"content": "rejected_format"}}]}
            return status, json.dumps(rejected).encode("utf-8")
        return status, response_body

    call = request_json(
        settings,
        SYSTEM_PROMPT,
        PrescreenPayload(),
        transport=strict_transport,
        image_png=png,
        model=settings.llm_model,
    )
    if call.error_code:
        if call.error_code in FORMAT_ERRORS:
            return "rejected_format", None
        return call.error_code, None
    prediction = parse_prediction(call.value)
    if prediction is None:
        return "rejected_format", None
    return "success", prediction


def apply_prediction(
    frame: dict[str, Any], prediction: dict[str, str], classifier_type: str, model_id: str,
    classifier_input: str,
) -> tuple[bool, tuple[str, ...]]:
    """按三方一致合同标记候选，或返回需要人工处理的固定原因码。"""
    reasons = []
    if frame["page_type"] != prediction["page_type"]:
        reasons.append("structure_model_mismatch")
    if frame["page_type"] != classifier_type:
        reasons.append("structure_classifier_mismatch")
    if prediction["page_type"] != classifier_type:
        reasons.append("model_classifier_mismatch")
    if reasons:
        return False, tuple(reasons)
    frame["label_confidence"] = "llm_screened"
    frame["llm_screened_audit_passed"] = False
    frame["llm_screened_model_id"] = model_id
    frame["llm_screened_prompt_version"] = PROMPT_VERSION
    frame["llm_screened_confidence"] = prediction["confidence"]
    frame["llm_screened_reason_code"] = prediction["reason_code"]
    frame["llm_screened_classifier_input"] = classifier_input
    return True, ()


def _eligible_frames(catalog: dict[str, Any], corpus_root: Path) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """选择配对齐全的未尝试 inferred 帧，区分完整前台与 b1 详情仅包名输入。"""
    selected = []
    for run in catalog["runs"]:
        for frame in run["frames"]:
            foreground = frame.get("foreground")
            if (frame.get("label_confidence") != "inferred"
                    or frame.get("prescreen_attempted") is True
                    or frame.get("pair_status") != "paired"
                    or frame.get("page_type") not in PAGE_TYPES):
                continue
            if isinstance(foreground, dict) and foreground.get("package") and foreground.get("activity"):
                package, activity = foreground["package"], foreground["activity"]
                classifier_input = "foreground"
            elif foreground is None and run.get("producer") == "b1_open" and frame["page_type"] == "detail":
                package, activity = BOSS_PACKAGE, None
                classifier_input = "package_only"
            else:
                continue
            png_ref, xml_ref = frame["files"].get("png"), frame["files"].get("xml")
            if not png_ref or not xml_ref:
                continue
            png_path = (corpus_root / png_ref).resolve()
            xml_path = (corpus_root / xml_ref).resolve()
            if not png_path.is_file() or not xml_path.is_file():
                continue
            selected.append((frame, {
                "png": png_path, "xml": xml_path, "package": package, "activity": activity,
                "classifier_input": classifier_input,
            }))
    return selected


def _pending_audit_frames(catalog: dict[str, Any]) -> list[dict[str, Any]]:
    """返回所有已由模型预筛但尚未通过人工抽检的帧。"""
    return [
        frame
        for run in catalog["runs"]
        for frame in run["frames"]
        if frame.get("label_confidence") == "llm_screened"
        and frame.get("llm_screened_audit_passed") is not True
    ]


def write_audit_sheet(
    catalog_path: Path, corpus_root: Path, output_path: Path,
) -> dict[str, Any]:
    """导出待人工审核帧清单，仅包含序号、截图路径、页面类别和来源。"""
    catalog = load_catalog(catalog_path, corpus_root)
    pending = _pending_audit_frames(catalog)
    rows = ["| 序号 | 截图绝对路径 | 中文页面类别 | 来源 |", "|---:|---|---|---|"]
    for index, frame in enumerate(pending, start=1):
        source = frame.get("llm_screened_classifier_input")
        if source not in {"foreground", "package_only"}:
            raise ValueError("audit_source_invalid")
        image_path = (corpus_root.resolve() / frame["files"]["png"]).resolve()
        if not image_path.is_relative_to(corpus_root.resolve()):
            raise ValueError("audit_path_invalid")
        rows.append(f"| {index} | {image_path} | {PAGE_TYPE_ZH[frame['page_type']]} | {source} |")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = output_path.with_suffix(output_path.suffix + ".tmp")
    temporary.write_text("\n".join(rows) + "\n", encoding="utf-8")
    temporary.replace(output_path)
    return {
        "pending_audit_count": len(pending), "audit_sheet_row_count": len(pending),
        "status": "zero_pending_audit" if not pending else "written",
    }


def promote_audited(
    catalog_path: Path, corpus_root: Path, sample_size: int, errors: int,
) -> dict[str, Any]:
    """按抽检数量与错误率门槛升格全部待审计帧并原子写回 catalog。"""
    if (isinstance(sample_size, bool) or not isinstance(sample_size, int) or sample_size < 0
            or isinstance(errors, bool) or not isinstance(errors, int) or errors < 0):
        raise ValueError("audit_numbers_invalid")
    catalog = load_catalog(catalog_path, corpus_root)
    pending = _pending_audit_frames(catalog)
    count = len(pending)
    if count == 0:
        return {"pending_audit_count": 0, "status": "zero_pending_audit"}
    minimum = max(10, math.ceil(count * 0.10))
    if sample_size < minimum:
        return {"error": "audit_sample_too_small", "pending_audit_count": count,
                "required_sample_size": minimum}
    if sample_size == 0 or errors / sample_size > 0.02:
        return {"error": "audit_error_rate_too_high", "pending_audit_count": count}
    for frame in pending:
        frame["llm_screened_audit_passed"] = True
        frame["llm_screened_audit_sample_size"] = sample_size
        frame["llm_screened_audit_error_count"] = errors
    _write_json(catalog_path, catalog)
    return {"pending_audit_count": count, "promoted_count": count, "status": "promoted"}


def select_sample(
    eligible: list[tuple[dict[str, Any], dict[str, Any]]], limit: int = 40, seed: int = 20261211
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """按存在的页面类别固定种子分层抽样，总数不超过 limit 与 60。"""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 60:
        raise ValueError("limit_invalid")
    rng = random.Random(seed)
    groups = {
        label: sorted((item for item in eligible if item[0]["page_type"] == label),
                      key=lambda item: item[0]["frame_id"])
        for label in sorted({item[0]["page_type"] for item in eligible})
    }
    for items in groups.values():
        rng.shuffle(items)
    chosen: list[tuple[dict[str, Any], dict[str, Any]]] = []
    base_quota = min(20, limit // len(groups)) if groups else 0
    for label in groups:
        chosen.extend(groups[label][:base_quota])
    remaining = limit - len(chosen)
    while remaining:
        progressed = False
        for label in groups:
            if len(chosen) >= limit or len(chosen) >= 60:
                break
            already = {item[0]["frame_id"] for item in chosen}
            pool = next((item for item in groups[label] if item[0]["frame_id"] not in already), None)
            if pool is not None:
                chosen.append(pool)
                remaining -= 1
                progressed = True
                if remaining <= 0:
                    break
        if not progressed:
            break
    return chosen[:limit]


def _reason_counts(outcomes: list[dict[str, Any]]) -> Counter[str]:
    """按固定原因码汇总格式拒绝和三方不一致。"""
    counts: Counter[str] = Counter()
    for item in outcomes:
        reason = item.get("reason")
        if isinstance(reason, tuple):
            counts.update(reason)
        elif reason:
            counts[reason] += 1
    return counts


def _write_json(path: Path, value: dict[str, Any]) -> None:
    """原子写入本机忽略数据，避免中断留下半份 catalog 或报告。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def run_prescreen(
    catalog_path: Path = CATALOG_PATH,
    corpus_root: Path = Path("data/acceptance"),
    report_path: Path = REPORT_PATH,
    *,
    limit: int = 40,
    settings: Any = None,
    transport: Any = None,
) -> dict[str, Any]:
    """先探测一帧视觉能力，再预筛样本并仅写入三方一致候选标签。"""
    data = load_catalog(catalog_path, corpus_root)
    eligible = _eligible_frames(data, corpus_root.resolve())
    sampled = select_sample(eligible, limit)
    selected_settings = settings or load_settings()
    report: dict[str, Any] = {
        "candidate_count": len(eligible), "model_call_count": 0, "success_count": 0,
        "candidate_counts_by_page_type": {
            label: sum(frame["page_type"] == label for frame, _ in eligible)
            for label in sorted(PAGE_TYPES)
        },
        "candidate_counts_by_classifier_input": {
            source: sum(files["classifier_input"] == source for _, files in eligible)
            for source in ("foreground", "package_only")
        },
        "sampled_counts_by_page_type": {
            label: sum(frame["page_type"] == label for frame, _ in sampled)
            for label in sorted(PAGE_TYPES)
        },
        "failure_count": 0, "rejected_format_count": 0, "three_way_match_count": 0,
        "disagreement_counts": {}, "automatic_pass_count": 0,
        "manual_review_sample_count": 0, "manual_review_fixture_ids": [],
        "sampling_fixture_ids": [], "image_probe_supported": False,
        "strict_set_requires_manual_audit": True,
        "audit_error_rate_over_2_percent_rejects_batch": True,
    }
    if not sampled:
        _write_json(report_path, report)
        return report

    def classify_and_save(frame: dict[str, Any], files: dict[str, Any]) -> tuple[str, dict[str, str] | None]:
        """仅在实际进入传输后持久化尝试标记，包含失败和探测提前退出。"""
        try:
            return classify_frame(
                frame, files["png"].read_bytes(), selected_settings, transport=transport
            )
        finally:
            if frame.get("prescreen_attempted") is True:
                _write_json(catalog_path, data)

    outcomes: list[dict[str, Any]] = []
    first_frame, first_files = sampled[0]
    first_prediction_status, first_prediction = classify_and_save(first_frame, first_files)
    report["model_call_count"] = 1
    if first_prediction_status != "success" or first_prediction is None:
        report["failure_count"] = int(first_prediction_status != "rejected_format")
        report["rejected_format_count"] = int(first_prediction_status == "rejected_format")
        report["probe_failure_code"] = first_prediction_status
        _write_json(report_path, report)
        return report
    if first_prediction["reason_code"] == "image_unreadable":
        report["probe_failure_code"] = "image_probe_unsupported"
        _write_json(report_path, report)
        return report
    report["image_probe_supported"] = True

    for index, (frame, files) in enumerate(sampled):
        if index == 0:
            status, prediction = first_prediction_status, first_prediction
        else:
            status, prediction = classify_and_save(frame, files)
            report["model_call_count"] += 1
        if status == "rejected_format":
            report["rejected_format_count"] += 1
            outcomes.append({"frame": frame, "reason": "rejected_format"})
            continue
        if status != "success" or prediction is None:
            report["failure_count"] += 1
            outcomes.append({"frame": frame, "reason": "model_error"})
            continue
        report["success_count"] += 1
        try:
            xml = files["xml"].read_text(encoding="utf-8")
            classifier_type = classifier_page_type(
                files["package"], files["activity"], xml
            )
        except (OSError, UnicodeDecodeError, ET.ParseError, ValueError):
            outcomes.append({"frame": frame, "reason": "classifier_unavailable"})
            continue
        matched, mismatch_reasons = apply_prediction(
            frame, prediction, classifier_type, selected_settings.llm_model, files["classifier_input"]
        )
        if matched:
            report["three_way_match_count"] += 1
            outcomes.append({"frame": frame, "reason": None})
        else:
            outcomes.append({"frame": frame, "reason": mismatch_reasons})

    passed = [item["frame"] for item in outcomes if item["reason"] is None]
    sample_size = min(len(passed), max(10, (len(passed) + 9) // 10)) if passed else 0
    random.Random(20261211).shuffle(passed)
    sample_ids = sorted(frame["frame_id"] for frame in passed[:sample_size])
    manual_ids = {
        item["frame"]["frame_id"] for item in outcomes if item["reason"] is not None
    } | set(sample_ids)
    report["automatic_pass_count"] = len(passed)
    report["manual_review_sample_count"] = sample_size
    report["sampling_fixture_ids"] = sample_ids
    report["manual_review_fixture_ids"] = sorted(manual_ids)
    report["disagreement_counts"] = dict(sorted(_reason_counts(outcomes).items()))
    _write_json(catalog_path, data)
    _write_json(report_path, report)
    return report


def main() -> int:
    """运行脱敏预筛并只打印不含语料路径或正文的汇总 JSON。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, help="最多调用模型次数，范围 1–60")
    parser.add_argument("--write-audit-sheet", type=Path, metavar="PATH")
    parser.add_argument("--promote-audited", action="store_true")
    parser.add_argument("--sample-size")
    parser.add_argument("--errors")
    parser.add_argument("--env-file", type=Path, help="指定现有本机 .env 配置文件")
    args = parser.parse_args()
    offline_mode = args.write_audit_sheet is not None or args.promote_audited
    if ((args.write_audit_sheet is not None and args.promote_audited)
            or (offline_mode and args.limit is not None)):
        print(json.dumps({"error": "mode_conflict"}))
        return 1
    try:
        if args.write_audit_sheet is not None:
            result = write_audit_sheet(CATALOG_PATH, Path("data/acceptance"), args.write_audit_sheet)
        elif args.promote_audited:
            if args.sample_size is None or args.errors is None:
                raise ValueError("audit_numbers_invalid")
            try:
                sample_size, errors = int(args.sample_size), int(args.errors)
            except ValueError as exc:
                raise ValueError("audit_numbers_invalid") from exc
            result = promote_audited(
                CATALOG_PATH, Path("data/acceptance"), sample_size, errors,
            )
        else:
            result = run_prescreen(
                limit=40 if args.limit is None else args.limit,
                settings=load_settings(args.env_file),
            )
    except (ValueError, OSError) as exc:
        stable_errors = {"audit_numbers_invalid", "audit_source_invalid", "audit_path_invalid"}
        error = str(exc) if str(exc) in stable_errors else "prescreen_failed"
        print(json.dumps({"error": error}))
        return 1
    if result.get("error"):
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 1
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if offline_mode or result.get("image_probe_supported") else 1


if __name__ == "__main__":
    raise SystemExit(main())
