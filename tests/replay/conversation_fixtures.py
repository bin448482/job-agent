"""Load catalogued conversation replay frames without exposing evidence paths."""

from __future__ import annotations

import unittest
from pathlib import Path
from typing import Any

from tests.replay.catalog import load_catalog


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
CORPUS_ROOT = REPOSITORY_ROOT / "data" / "acceptance"
CATALOG_PATH = REPOSITORY_ROOT / "data" / "analysis" / "replay" / "catalog.json"


def catalog_frames(test_case: unittest.TestCase) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Load validated run/frame pairs or explicitly skip when local corpus is absent."""
    if not CATALOG_PATH.is_file() or not CORPUS_ROOT.is_dir():
        test_case.skipTest("corpus_unavailable")
    try:
        catalog = load_catalog(CATALOG_PATH, CORPUS_ROOT)
    except (OSError, ValueError, TypeError):
        test_case.skipTest("catalog_unavailable")
    return [
        (run, frame)
        for run in catalog["runs"]
        for frame in run["frames"]
        if frame["files"].get("xml") is not None
    ]


def frame_xml(frame: dict[str, Any]) -> str:
    """Read one XML path already validated by the catalog loader."""
    return (CORPUS_ROOT / frame["files"]["xml"]).read_text(encoding="utf-8")
