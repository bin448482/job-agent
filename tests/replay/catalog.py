"""定义并校验本机回放语料 catalog。"""

from __future__ import annotations

import json
import os
import stat
from functools import lru_cache
from pathlib import Path
from typing import Any


CATALOG_VERSION = 1
PRODUCERS = {"b1_open", "cleanup_delete", "unread_visual"}
PAIR_STATUSES = {"paired", "xml_only", "png_only", "parse_failed"}
PAGE_TYPES = {"messages", "detail", "chat", "filter", "dialog", "other"}
LABEL_CONFIDENCE = {"confirmed", "llm_screened", "inferred"}


class CatalogError(ValueError):
    """表示 catalog 结构或本机文件引用无效。"""


def _relative_file(
    resolved_root: Path, value: str | None, *, required: bool,
    directory_cache: dict[Path, Path] | None = None,
) -> Path | None:
    """校验相对文件路径并返回其位于语料根内的解析路径。"""
    if value is None:
        if required:
            raise CatalogError("missing_required_path")
        return None
    candidate = Path(value)
    if candidate.is_absolute():
        raise CatalogError("path_outside_root")
    if directory_cache is not None and candidate.name and ".." not in candidate.parts:
        parent = (resolved_root / candidate).parent
        resolved_parent = directory_cache.get(parent)
        if resolved_parent is None:
            resolved_parent = parent.resolve()
            if not resolved_parent.is_relative_to(resolved_root):
                raise CatalogError("path_outside_root")
            directory_cache[parent] = resolved_parent
        resolved = resolved_parent / candidate.name
    else:
        resolved = (resolved_root / candidate).resolve()
        if not resolved.is_relative_to(resolved_root):
            raise CatalogError("path_outside_root")
    try:
        mode = os.lstat(resolved).st_mode
    except OSError:
        raise CatalogError("file_missing") from None
    if stat.S_ISLNK(mode):
        resolved = resolved.resolve()
        if not resolved.is_relative_to(resolved_root):
            raise CatalogError("path_outside_root")
        if not resolved.is_file():
            raise CatalogError("file_missing")
    elif not stat.S_ISREG(mode):
        raise CatalogError("file_missing")
    return resolved


def _relative_dir(
    resolved_root: Path, value: str, directory_cache: dict[Path, Path] | None = None,
) -> Path:
    """校验 source_dir 是语料根目录内的现存目录。"""
    candidate = Path(value)
    if candidate.is_absolute():
        raise CatalogError("path_outside_root")
    key = resolved_root / candidate
    resolved = directory_cache.get(key) if directory_cache is not None else None
    if resolved is None:
        resolved = key.resolve()
        if not resolved.is_relative_to(resolved_root):
            raise CatalogError("path_outside_root")
        if directory_cache is not None:
            directory_cache[key] = resolved
    if not resolved.is_dir():
        raise CatalogError("source_dir_missing")
    return resolved


def validate_catalog(data: dict[str, Any], corpus_root: Path) -> dict[str, Any]:
    """校验版本、帧结构、配对合同及所有语料文件引用。"""
    if data.get("version") != CATALOG_VERSION:
        raise CatalogError("version_mismatch")
    runs = data.get("runs")
    if not isinstance(runs, list):
        raise CatalogError("runs_invalid")
    resolved_root = corpus_root.resolve()
    directory_cache: dict[Path, Path] = {resolved_root: resolved_root}
    for run in runs:
        if not isinstance(run, dict) or run.get("producer") not in PRODUCERS:
            raise CatalogError("run_metadata_invalid")
        if not all(isinstance(run.get(key), str) and run[key] for key in ("run_id", "scenario")):
            raise CatalogError("run_metadata_invalid")
        source_dir = run.get("source_dir")
        if not isinstance(source_dir, str):
            raise CatalogError("source_dir_invalid")
        _relative_dir(resolved_root, source_dir, directory_cache)
        profile = run.get("device_profile")
        if profile is not None and (
            not isinstance(profile, dict)
            or not isinstance(profile.get("width"), int)
            or isinstance(profile.get("width"), bool)
            or profile.get("width", 0) <= 0
            or not isinstance(profile.get("height"), int)
            or isinstance(profile.get("height"), bool)
            or profile.get("height", 0) <= 0
        ):
            raise CatalogError("device_profile_invalid")
        frames = run.get("frames")
        if not isinstance(frames, list):
            raise CatalogError("frames_invalid")
        for frame in frames:
            if not isinstance(frame, dict):
                raise CatalogError("frame_invalid")
            if not isinstance(frame.get("frame_id"), str) or not isinstance(frame.get("seq"), int):
                raise CatalogError("frame_invalid")
            if frame.get("pair_status") not in PAIR_STATUSES:
                raise CatalogError("pair_status_invalid")
            if frame.get("page_type") not in PAGE_TYPES:
                raise CatalogError("page_type_invalid")
            if frame.get("label_confidence") not in LABEL_CONFIDENCE:
                raise CatalogError("label_confidence_invalid")
            files = frame.get("files")
            if not isinstance(files, dict):
                raise CatalogError("files_invalid")
            xml_path = _relative_file(
                resolved_root, files.get("xml"), required=False, directory_cache=directory_cache,
            )
            png_path = _relative_file(
                resolved_root, files.get("png"), required=False, directory_cache=directory_cache,
            )
            for kind in ("xml", "png"):
                if files.get(kind) is None and not files.get(f"{kind}_missing_reason"):
                    raise CatalogError("missing_reason_required")
            if frame["pair_status"] == "paired":
                pair_id = frame.get("pair_id")
                if xml_path is None or png_path is None or not isinstance(pair_id, str) or not pair_id:
                    raise CatalogError("pair_metadata_missing")
            foreground = frame.get("foreground")
            if foreground is not None and (
                not isinstance(foreground, dict)
                or not foreground.get("package")
                or not foreground.get("activity")
            ):
                raise CatalogError("foreground_metadata_invalid")
            boundary = frame.get("boundary")
            if not isinstance(boundary, dict) or not all(
                key in boundary for key in ("step_id", "phase", "is_step_start", "is_step_end")
            ):
                raise CatalogError("boundary_metadata_missing")
    return data


def load_catalog(path: Path, corpus_root: Path | None = None) -> dict[str, Any]:
    """Load a local catalog and validate references against the corpus root."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CatalogError("catalog_unreadable") from exc
    if not isinstance(data, dict):
        raise CatalogError("catalog_invalid")
    root = corpus_root or path.parent.parent.parent / "acceptance"
    return validate_catalog(data, root)


def catalog_usable(path: Path, corpus_root: Path) -> bool:
    """判断本机 catalog 是否完整可用，供测试在语料缺失或损坏时统一跳过。"""
    if not path.is_file() or not corpus_root.is_dir():
        return False
    try:
        load_catalog(path, corpus_root)
    except (OSError, ValueError, TypeError):
        return False
    return True


@lru_cache(maxsize=8)
def _load_cached(path: Path, corpus_root: Path) -> dict[str, Any]:
    """按解析后的路径缓存一次已校验 catalog，供同进程只读测试复用。"""
    return load_catalog(path, corpus_root)


def load_catalog_cached(path: Path, corpus_root: Path) -> dict[str, Any]:
    """加载并校验仓库本机只读语料 catalog，并在进程内复用结果。

    仅用于测试期间不会被改写的语料文件；返回对象由调用方视为只读，不得修改。
    临时目录或会被测试改写的 catalog 仍应直接调用 load_catalog。
    """
    return _load_cached(path.resolve(), corpus_root.resolve())


def catalog_usable_cached(path: Path, corpus_root: Path) -> bool:
    """与 catalog_usable 同等判定，但复用只读本机语料的已校验缓存。"""
    if not path.is_file() or not corpus_root.is_dir():
        return False
    try:
        load_catalog_cached(path, corpus_root)
    except (OSError, ValueError, TypeError):
        return False
    return True
