"""加载经过 catalog 校验的本机帧，并提供无设备的内存读取边界。"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from tests.replay.catalog import catalog_usable_cached, load_catalog_cached


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
CORPUS_ROOT = REPOSITORY_ROOT / "data" / "acceptance"
CATALOG_PATH = REPOSITORY_ROOT / "data" / "analysis" / "replay" / "catalog.json"
HAS_CATALOG = catalog_usable_cached(CATALOG_PATH, CORPUS_ROOT)


def load_frames() -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """通过 catalog 公共 loader 校验本机路径后返回 run/frame 对。"""
    catalog = load_catalog_cached(CATALOG_PATH, CORPUS_ROOT)
    return [
        (run, frame)
        for run in catalog["runs"]
        for frame in run["frames"]
    ]


@lru_cache(maxsize=1024)
def _read_xml(relative_path: str) -> str:
    """按相对路径缓存只读本机 XML 正文，避免同一帧被多个测试反复读盘。"""
    return (CORPUS_ROOT / relative_path).read_text(encoding="utf-8", errors="replace")


def xml_for(frame: dict[str, Any]) -> str:
    """读取单帧 XML 正文供测试内存解析，不向断言或日志暴露正文。"""
    relative_path = frame["files"]["xml"]
    return _read_xml(relative_path)


def memory_actions(ui_xml: str, package: str, activity: str | None) -> Any:
    """构造只提供固定前台与 XML 的内存 reader，任何写操作均不存在。"""
    device = SimpleNamespace(
        trace=SimpleNamespace(trace_id="replay"),
        get_foreground_app=lambda **_: SimpleNamespace(package=package, activity=activity),
        dump_ui=lambda **_: ui_xml,
    )
    return SimpleNamespace(device=device, boss_package="com.hpbr.bosszhipin", _jobs_source=None)
