"""Load catalogued conversation replay frames without exposing evidence paths."""

from __future__ import annotations

from functools import lru_cache
import unittest
from pathlib import Path
from typing import Any

from tests.replay.catalog import load_catalog_cached


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
CORPUS_ROOT = REPOSITORY_ROOT / "data" / "acceptance"
CATALOG_PATH = REPOSITORY_ROOT / "data" / "analysis" / "replay" / "catalog.json"


def catalog_frames(test_case: unittest.TestCase) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Load validated run/frame pairs or explicitly skip when local corpus is absent."""
    if not CATALOG_PATH.is_file() or not CORPUS_ROOT.is_dir():
        test_case.skipTest("corpus_unavailable")
    try:
        catalog = load_catalog_cached(CATALOG_PATH, CORPUS_ROOT)
    except (OSError, ValueError, TypeError):
        test_case.skipTest("catalog_unavailable")
    return [
        (run, frame)
        for run in catalog["runs"]
        for frame in run["frames"]
        if frame["files"].get("xml") is not None
    ]


@lru_cache(maxsize=1024)
def _read_xml(relative_path: str) -> str:
    """按相对路径缓存只读本机 XML 正文，避免同一帧被多个测试反复读盘。"""
    return (CORPUS_ROOT / relative_path).read_text(encoding="utf-8")


def frame_xml(frame: dict[str, Any]) -> str:
    """Read one XML path already validated by the catalog loader."""
    return _read_xml(frame["files"]["xml"])
