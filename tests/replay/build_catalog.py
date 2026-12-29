"""Scan local evidence frames and build a local replay catalog."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import struct
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Any

from tests.replay.catalog import CATALOG_VERSION, CatalogError, load_catalog


PRODUCER_PATTERNS = {
    "b1_open": re.compile(r"^(?P<base>.+-attempt\d+)-(?P<phase>before|after)\.xml$"),
    "cleanup_delete": re.compile(r"^(?P<phase>.+)-ui\.xml$"),
    "unread_visual": re.compile(r"^ui\.xml$"),
}
PAGE_TYPES = {"messages", "detail", "chat", "filter", "dialog", "other"}
UNMATCHED_STEMS = re.compile(
    r"^(?:ui|screen|before|after|current|now|pre|post|final|list|detail|messages|chat).*\.xml$",
    re.IGNORECASE,
)
FOREGROUND_ACTIVITY = re.compile(
    r"topResumedActivity=ActivityRecord\{[^}]*\bu\d+\s+([^/\s]+)/([^\s}]+)"
)
LABEL_FIELDS = {
    "label_confidence", "llm_screened_model_id", "llm_screened_prompt_version",
    "llm_screened_confidence", "llm_screened_reason_code", "llm_screened_classifier_input",
    "llm_screened_audit_passed", "llm_screened_audit_sample_size",
    "llm_screened_audit_error_count", "prescreen_attempted",
}
# These namespaces also retain future confirmation and audit metadata only.
LABEL_FIELD_PREFIXES = ("confirmed_", "audit_", "llm_screened_audit_")


def _id(value: str) -> str:
    """Create a stable identifier without exposing source names."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def _index_corpus(root: Path) -> dict[Path, dict[str, str]]:
    """单次遍历语料目录，按平台规则记录文件名映射供存在性判断复用。"""
    files_by_dir: dict[Path, dict[str, str]] = {}
    for directory, _subdirectories, filenames in os.walk(root):
        files_by_dir[Path(directory)] = {os.path.normcase(name): name for name in filenames}
    return files_by_dir


def _has_name(names: dict[str, str], name: str) -> bool:
    """按当前平台的文件名规则判断目录中是否存在指定文件。"""
    return os.path.normcase(name) in names


def _cached_json(
    path: Path, cache: dict[Path, Any], files_by_dir: dict[Path, dict[str, str]],
) -> Any:
    """单次构建内每个 JSON 证据文件只读取解析一次，缺失文件不触发打开。"""
    if path in cache:
        return cache[path]
    if not _has_name(files_by_dir.get(path.parent, {}), path.name):
        payload = None
    else:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = None
    cache[path] = payload
    return payload


def _image_size(path: Path) -> tuple[int, int] | None:
    """Read PNG dimensions from the IHDR header only."""
    try:
        with path.open("rb") as image:
            header = image.read(24)
        if header[:8] != b"\x89PNG\r\n\x1a\n" or header[12:16] != b"IHDR":
            return None
        return struct.unpack(">II", header[16:24])
    except OSError:
        return None


def _screen_size(metadata: Path | None, read_json: Any) -> dict[str, int] | None:
    """Return valid screen dimensions from a recognized JSON record."""
    if metadata is None:
        return None
    payload = read_json(metadata)
    value = payload.get("screen_size") if isinstance(payload, dict) else None
    if isinstance(value, dict):
        width, height = value.get("width"), value.get("height")
    elif isinstance(value, list) and len(value) == 2:
        width, height = value
    else:
        return None
    if isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0:
        return {"width": width, "height": height}
    return None


def _foreground_json(path: Path | None, read_json: Any) -> dict[str, str] | None:
    """Read package/activity from the producer's same-stage JSON evidence."""
    if path is None:
        return None
    payload = read_json(path)
    if isinstance(payload, dict):
        nested = payload.get("foreground", payload)
        if isinstance(nested, dict):
            package = nested.get("package")
            activity = nested.get("activity")
            if isinstance(package, str) and isinstance(activity, str):
                return {"package": package, "activity": activity}
    return None


def _foreground_text(path: Path | None) -> dict[str, str] | None:
    """Extract only package/activity from a synthetic-compatible dumpsys line."""
    if path is None or not path.is_file():
        return None
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    match = FOREGROUND_ACTIVITY.search(content)
    if match is None:
        return None
    return {"package": match.group(1), "activity": match.group(2)}


def _inspect_xml(xml_path: Path) -> tuple[bool, frozenset[str] | None]:
    """解析一次 XML，返回解析失败标记和归一化的 resource-id 集合。"""
    try:
        root = ET.parse(xml_path).getroot()
    except (ET.ParseError, OSError):
        return True, None
    return False, frozenset(
        node.attrib.get("resource-id", "").rsplit("/", 1)[-1].lower()
        for node in root.iter()
    )


def _page_type(
    xml_path: Path | None, metadata: Path | None, foreground: dict[str, str] | None,
    xml_ids: frozenset[str] | None, read_json: Any,
) -> str:
    """Prefer an explicit page_kind; otherwise use narrow exact UI signatures."""
    if metadata is not None:
        data = read_json(metadata)
        if isinstance(data, dict) and "page_kind" in data:
            label = data["page_kind"]
            page_types = {
                "job_detail": "detail", "messages": "messages", "chat": "chat",
                "dialog": "dialog", "jobs": "other", "home": "other",
                "login": "other", "unknown": "other",
            }
            return page_types.get(label, "other") if isinstance(label, str) else "other"
    if xml_path is None or xml_ids is None:
        return "other"
    ids = set(xml_ids)
    activity = (foreground or {}).get("activity", "").rsplit(".", 1)[-1].lower()
    exact_activity = {
        "chatroomactivity": "chat",
        "jobdetailactivity": "detail",
        "messagelistactivity": "messages",
    }.get(activity)
    if exact_activity:
        return exact_activity
    signatures = (
        ({"filter_panel", "filter_option"}, "filter"),
        ({"chat_input", "chat_send"}, "chat"),
        ({"job_detail_title", "job_detail_company"}, "detail"),
        ({"conversation_list", "conversation_item"}, "messages"),
        ({"dialog_title", "dialog_message"}, "dialog"),
    )
    for required, page in signatures:
        if required <= ids:
            return page
    return "other"


def _parse_failed(xml_path: Path | None) -> bool:
    """判断 XML 是否缺失或无法解析，避免将其加入正例配对。"""
    if xml_path is None:
        return False
    try:
        ET.parse(xml_path)
        return False
    except (ET.ParseError, OSError):
        return True


def _relative(relative_dir: str, path: Path | None) -> str | None:
    """Encode an evidence file relative to the corpus root from its directory prefix."""
    if path is None:
        return None
    return path.name if relative_dir == "." else f"{relative_dir}/{path.name}"


def _frame(
    relative_dir: str, producer: str, directory: Path, xml_path: Path | None,
    png_path: Path | None, metadata: Path | None, foreground_json: Path | None,
    foreground_txt: Path | None, sequence: int, pair_key: str | None, phase: str,
    xml_info: Any, read_json: Any,
) -> dict[str, Any]:
    """Build one frame with provenance, boundary, integrity, and device metadata."""
    failed, xml_ids = xml_info(xml_path)
    status = "parse_failed" if failed else (
        "paired" if xml_path is not None and png_path is not None and pair_key else
        "xml_only" if xml_path is not None else "png_only"
    )
    profile = _screen_size(metadata, read_json)
    image_size = _image_size(png_path) if png_path is not None and profile is not None else None
    unusable = None
    if profile is None or (png_path is not None and image_size is None):
        unusable = "metadata_missing"
    elif image_size is not None and image_size != (profile["width"], profile["height"]):
        unusable = "dimension_mismatch"
    rel_xml, rel_png = _relative(relative_dir, xml_path), _relative(relative_dir, png_path)
    foreground = _foreground_json(foreground_json, read_json) or _foreground_text(foreground_txt)
    return {
        "frame_id": _id(f"{producer}:{rel_xml or rel_png}"),
        "seq": sequence,
        "files": {
            "xml": rel_xml,
            "xml_missing_reason": "not_present" if xml_path is None else None,
            "png": rel_png,
            "png_missing_reason": "not_present" if png_path is None else None,
        },
        "foreground": foreground,
        "pair_status": status,
        "pair_id": _id(f"{producer}:{pair_key}") if pair_key and status in {"paired", "parse_failed"} else None,
        "page_type": _page_type(xml_path, foreground_json or metadata, foreground, xml_ids, read_json),
        "label_confidence": "inferred",
        "boundary": {"step_id": _id(f"{producer}:{phase}"), "phase": phase,
                     "is_step_start": phase in {"before", "open"},
                     "is_step_end": phase in {"after", "close"}},
        "next_transition": None,
        "unusable_reason": unusable,
    }


def _nearest_foreground_txt(
    directory: Path, root: Path, files_by_dir: dict[Path, dict[str, str]],
) -> Path | None:
    """Find unread foreground metadata in this capture's containing run."""
    current = directory
    while current == root or root in current.parents:
        if _has_name(files_by_dir.get(current, {}), "foreground.txt"):
            return current / "foreground.txt"
        if current == root:
            break
        current = current.parent
    return None


def _discover(
    root: Path, producer: str, xml_files: list[Path], xml_info: Any,
    files_by_dir: dict[Path, dict[str, str]], read_json: Any,
) -> list[dict[str, Any]]:
    """Scan one producer and pair only explicitly defined names and phases."""
    groups: dict[Path, list[dict[str, Any]]] = {}
    consumed_png: set[Path] = set()
    for xml_path in xml_files:
        match = PRODUCER_PATTERNS[producer].match(xml_path.name)
        if match is None:
            continue
        directory = xml_path.parent
        directory_files = files_by_dir.get(directory, {})
        foreground_json = None
        foreground_txt = None
        if producer == "b1_open":
            base, phase = match.group("base"), match.group("phase")
            png_path = directory / f"{base}-{phase}.png"
            metadata = directory / f"{base}.json"
            pair_key = f"{base}-{phase}"
        elif producer == "cleanup_delete":
            source_phase = match.group("phase")
            png_path = directory / f"{source_phase}-screen.png"
            metadata = directory / f"{source_phase}.json"
            foreground_json = directory / f"{source_phase}-foreground.json"
            pair_key = source_phase
            phase = source_phase if source_phase in {"before", "after", "open", "close"} else "capture"
        else:
            foreground_txt = _nearest_foreground_txt(directory, root, files_by_dir)
            if foreground_txt is None and not _has_name(directory_files, "screen.png"):
                continue
            phase = "capture"
            png_path = directory / "screen.png"
            metadata = None
            pair_key = f"{directory.as_posix()}:same_stage" if _has_name(directory_files, "screen.png") else None
        if not _has_name(directory_files, png_path.name):
            png_path = None
        else:
            consumed_png.add(png_path)
        groups.setdefault(directory, []).append({
            "xml": xml_path, "png": png_path, "metadata": metadata,
            "foreground_json": foreground_json, "foreground_txt": foreground_txt,
            "pair_key": pair_key if png_path is not None else None, "phase": phase,
        })

    if producer == "b1_open":
        for directory, names in files_by_dir.items():
            for png_name in sorted(name for name in names.values() if fnmatch.fnmatch(name, "*.png")):
                png_path = directory / png_name
                match = re.match(r"^(?P<base>.+-attempt\d+)-(?P<phase>before|after)\.png$", png_name)
                if match is None or png_path in consumed_png:
                    continue
                base, phase = match.group("base"), match.group("phase")
                if not _has_name(names, f"{base}-{phase}.xml"):
                    groups.setdefault(directory, []).append({
                        "xml": None, "png": png_path, "metadata": directory / f"{base}.json",
                        "foreground_json": None, "foreground_txt": None,
                        "pair_key": None, "phase": phase,
                    })
                    consumed_png.add(png_path)
    elif producer == "cleanup_delete":
        for directory, names in files_by_dir.items():
            for png_name in sorted(name for name in names.values() if fnmatch.fnmatch(name, "*-screen.png")):
                png_path = directory / png_name
                source_phase = png_path.name[:-len("-screen.png")]
                if not _has_name(names, f"{source_phase}-ui.xml"):
                    groups.setdefault(directory, []).append({
                        "xml": None, "png": png_path, "metadata": directory / f"{source_phase}.json",
                        "foreground_json": directory / f"{source_phase}-foreground.json",
                        "foreground_txt": None, "pair_key": None, "phase": "capture",
                    })
                    consumed_png.add(png_path)
    else:
        for directory, names in files_by_dir.items():
            if not _has_name(names, "screen.png"):
                continue
            png_path = directory / "screen.png"
            foreground_txt = _nearest_foreground_txt(directory, root, files_by_dir)
            if foreground_txt is not None and not _has_name(names, "ui.xml"):
                groups.setdefault(directory, []).append({
                    "xml": None, "png": png_path, "metadata": None,
                    "foreground_json": None, "foreground_txt": foreground_txt,
                    "pair_key": None, "phase": "capture",
                })
                consumed_png.add(png_path)

    runs: list[dict[str, Any]] = []
    for directory, entries in groups.items():
        relative_dir = directory.relative_to(root).as_posix()
        frames = [
            _frame(relative_dir, producer, directory, entry["xml"], entry["png"], entry["metadata"],
                   entry["foreground_json"], entry["foreground_txt"], index,
                   entry["pair_key"], entry["phase"], xml_info, read_json)
            for index, entry in enumerate(sorted(entries, key=lambda item: (item["xml"] or item["png"]).name), 1)
        ]
        profiles = [value for entry in entries if (value := _screen_size(entry["metadata"], read_json)) is not None]
        unique_profiles = {json.dumps(value, sort_keys=True) for value in profiles}
        profile = profiles[0] if len(unique_profiles) == 1 else None
        runs.append({
            "run_id": _id(f"{producer}:{relative_dir}"),
            "scenario": {"b1_open": "new_jobs", "cleanup_delete": "cleanup", "unread_visual": "unread_messages"}[producer],
            "source_dir": relative_dir,
            "producer": producer,
            "device_profile": profile,
            "frames": frames,
        })
    return runs


def build_catalog(corpus_root: Path, output_path: Path) -> dict[str, Any]:
    """Rescan evidence, retain validated labels by frame ID, and report counts."""
    root = corpus_root.resolve()
    previous_labels: dict[str, dict[str, Any]] = {}
    previous_catalog_ignored = None
    if output_path.exists():
        try:
            previous = load_catalog(output_path, root)
        except CatalogError as exc:
            previous_catalog_ignored = str(exc)
        except (OSError, ValueError, TypeError) as exc:
            # Do not expose a decoder's input or an OS error's local path.
            previous_catalog_ignored = type(exc).__name__
        else:
            previous_labels = {
                frame["frame_id"]: {
                    key: value for key, value in frame.items()
                    if key in LABEL_FIELDS or key.startswith(LABEL_FIELD_PREFIXES)
                }
                for run in previous["runs"] for frame in run["frames"]
            }
    files_by_dir = _index_corpus(root)
    xml_files = sorted(
        directory / name
        for directory, names in files_by_dir.items()
        for name in names.values()
        if fnmatch.fnmatch(name, "*.xml")
    )
    xml_cache: dict[Path, tuple[bool, frozenset[str] | None]] = {}
    json_cache: dict[Path, Any] = {}

    def inspect_xml(path: Path | None) -> tuple[bool, frozenset[str] | None]:
        """在单次构建内复用 XML 解析结果，避免同一文件被多次解析。"""
        if path is None:
            return False, None
        cached = xml_cache.get(path)
        if cached is None:
            cached = _inspect_xml(path)
            xml_cache[path] = cached
        return cached

    def read_json(path: Path) -> Any:
        """在单次构建内复用 JSON 解析结果，缺失文件不尝试打开。"""
        return _cached_json(path, json_cache, files_by_dir)

    runs = [
        run for producer in PRODUCER_PATTERNS
        for run in _discover(root, producer, xml_files, inspect_xml, files_by_dir, read_json)
    ]
    frames = [frame for run in runs for frame in run["frames"]]
    carried_over_labels = 0
    for frame in frames:
        if frame["frame_id"] in previous_labels:
            frame.update(previous_labels[frame["frame_id"]])
            carried_over_labels += 1
    catalog = {"version": CATALOG_VERSION, "runs": runs}
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = output_path.with_suffix(output_path.suffix + ".tmp")
    temporary.write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(output_path)
    load_catalog(output_path, root)
    pair_counts = Counter(frame["pair_status"] for frame in frames)
    page_counts = Counter(frame["page_type"] for frame in frames)
    producer_coverage: dict[str, dict[str, int]] = {}
    for producer in PRODUCER_PATTERNS:
        selected = [frame for run in runs if run["producer"] == producer for frame in run["frames"]]
        producer_coverage[producer] = {
            "frames": len(selected),
            "foreground_present": sum(frame["foreground"] is not None for frame in selected),
            "foreground_missing": sum(frame["foreground"] is None for frame in selected),
        }
        if producer == "b1_open":
            known_sizes = 0
            for frame in selected:
                relative_xml = frame["files"]["xml"]
                if relative_xml is None:
                    continue
                xml_path = root / relative_xml
                match = PRODUCER_PATTERNS[producer].match(xml_path.name)
                if match and _screen_size(
                    xml_path.parent / f"{match.group('base')}.json", read_json,
                ) is not None:
                    known_sizes += 1
            producer_coverage[producer]["screen_size_present"] = known_sizes
    classified_xml = {
        frame["files"]["xml"] for frame in frames if frame["files"]["xml"] is not None
    }
    classified_xml_paths = {root / relative for relative in classified_xml}
    unmatched = [path for path in xml_files if path not in classified_xml_paths]
    unmatched_reasons = Counter()
    for path in unmatched:
        if re.search(r"attempt\d+", path.name, re.IGNORECASE):
            reason = "attempt_name_variant"
        elif UNMATCHED_STEMS.match(path.name):
            reason = "ambiguous_capture_stem"
        else:
            reason = "no_producer_template"
        unmatched_reasons[reason] += 1
    parse_failed_total = sum(inspect_xml(path)[0] for path in xml_files)
    parse_failed_unmatched = sum(inspect_xml(path)[0] for path in unmatched)
    unusable_counts = Counter(frame["unusable_reason"] for frame in frames if frame["unusable_reason"])
    return {
        "frames": len(frames),
        "carried_over_labels": carried_over_labels,
        "previous_catalog_ignored": previous_catalog_ignored,
        "total_xml_scanned": len(xml_files),
        "xml_in_frames": len(classified_xml),
        "unmatched_xml": len(unmatched),
        "unmatched_reasons": {key: unmatched_reasons[key] for key in (
            "attempt_name_variant", "ambiguous_capture_stem", "no_producer_template",
        )},
        "pair_status": {key: pair_counts[key] for key in ("paired", "xml_only", "png_only", "parse_failed")},
        "page_type": {key: page_counts[key] for key in sorted(PAGE_TYPES)},
        "parse_failed": parse_failed_total,
        "parse_failed_in_frames": sum(frame["pair_status"] == "parse_failed" for frame in frames),
        "parse_failed_unmatched": parse_failed_unmatched,
        "foreground_missing": sum(frame["foreground"] is None for frame in frames),
        "dimension_missing_or_conflict": sum(frame["unusable_reason"] is not None for frame in frames),
        "dimension_unusable_reasons": {key: unusable_counts[key] for key in ("metadata_missing", "dimension_mismatch")},
        "producer_coverage": producer_coverage,
    }


def main() -> None:
    """Build the default local catalog and print category counts only."""
    repository_root = Path(__file__).resolve().parents[2]
    report = build_catalog(repository_root / "data" / "acceptance",
                           repository_root / "data" / "analysis" / "replay" / "catalog.json")
    print(json.dumps(report, ensure_ascii=True, sort_keys=True))


if __name__ == "__main__":
    main()
