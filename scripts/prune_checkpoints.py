"""回收已关闭 operation 对应的 LangGraph 检查点线程。

默认只读预演；``--apply`` 会先把检查点库备份到 ``data/acceptance`` 再删除
终态 operation 的 ``checkpoints``/``writes`` 行，可选 ``--vacuum`` 收缩文件。
暂停或未结束的 operation 永不回收，保证断点续跑仍可用。
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Iterable

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from database.models import now_local
from workflows.boss.graph_runtime import checkpoint_path, prune_closed_threads


def _default_db_path() -> Path:
    """读取 .env 的 DB_PATH；失败时回退到本地默认路径。"""

    try:
        from config import load_settings

        return Path(load_settings().db_path)
    except Exception:  # noqa: BLE001 - 仅用于 CLI 默认值
        return Path("data/job_agent.sqlite3")


def _backup(path: Path) -> Path | None:
    """写入前备份检查点库，返回备份路径；库不存在时返回 None。"""

    if not path.exists():
        return None
    stamp = now_local().strftime("%Y%m%d-%H%M%S")
    target = path.parent / "acceptance" / f"backup-checkpoints-{stamp}.sqlite3"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, target)
    return target


def run(
    business_db: Path,
    *,
    keep_days: int,
    apply: bool,
    vacuum: bool,
) -> dict[str, object]:
    """执行预演或正式回收，返回脱敏摘要。"""

    if not business_db.exists():
        return {"status": "missing", "db": business_db.name}
    checkpoint_db = checkpoint_path(business_db)
    backup = _backup(checkpoint_db) if apply else None
    result = prune_closed_threads(
        business_db, keep_days=keep_days, apply=apply, vacuum=vacuum
    )
    result["status"] = "applied" if apply else "dry_run"
    result["business_db"] = business_db.name
    if backup is not None:
        result["backup"] = (
            str(backup.relative_to(REPO_ROOT))
            if backup.is_relative_to(REPO_ROOT)
            else backup.name
        )
    return result


def main(argv: Iterable[str] | None = None) -> int:
    """解析参数并输出单行 JSON；参数或写入失败返回非零。"""

    parser = argparse.ArgumentParser(description="回收已关闭 operation 的 LangGraph 检查点")
    parser.add_argument("--db", default=str(_default_db_path()), help="业务库路径")
    parser.add_argument(
        "--keep-days", type=int, default=0,
        help="只回收结束时间早于 N 天的 operation；0 表示全部已关闭 operation",
    )
    parser.add_argument("--apply", action="store_true", help="真正删除；删除前自动备份")
    parser.add_argument("--vacuum", action="store_true", help="删除后执行 VACUUM 收缩文件")
    args = parser.parse_args(argv)
    if args.keep_days < 0:
        parser.error("--keep-days must be non-negative")
    try:
        result = run(
            Path(args.db), keep_days=args.keep_days,
            apply=bool(args.apply), vacuum=bool(args.vacuum),
        )
    except Exception as error:  # noqa: BLE001 - CLI 只输出稳定原因
        print(json.dumps({"status": "failed", "reason": type(error).__name__}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
