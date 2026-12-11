"""安装或移除仓库本地的回放 pre-commit 钩子。"""

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path
from typing import Sequence


def hook_contents(repo_root: Path) -> str:
    """生成调用仓库回放门禁的 POSIX shell 钩子内容。"""
    gate_path = (repo_root / "scripts" / "replay_gate.py").resolve()
    quoted_path = str(gate_path).replace("\\", "/").replace('"', '\\"')
    return f'#!/bin/sh\nexec python "{quoted_path}" --staged\n'


def install_hook(hooks_dir: Path, repo_root: Path) -> tuple[Path, str]:
    """幂等安装钩子，并在首次覆盖时保留原 pre-commit 文件。"""
    hooks_dir.mkdir(parents=True, exist_ok=True)
    hook_path = hooks_dir / "pre-commit"
    backup_path = hooks_dir / "pre-commit.bak"
    content = hook_contents(repo_root)
    if hook_path.exists() and "replay_gate.py" in hook_path.read_text(encoding="utf-8"):
        hook_path.write_text(content, encoding="utf-8", newline="\n")
        return hook_path, "already-installed"
    if hook_path.exists() and not backup_path.exists():
        hook_path.replace(backup_path)
    hook_path.write_text(content, encoding="utf-8", newline="\n")
    return hook_path, "installed"


def uninstall_hook(hooks_dir: Path) -> tuple[Path, str]:
    """删除仅当内容标记为本工具安装的 pre-commit 钩子。"""
    hook_path = hooks_dir / "pre-commit"
    if not hook_path.exists():
        return hook_path, "not-found"
    if "replay_gate.py" not in hook_path.read_text(encoding="utf-8"):
        return hook_path, "preserved-custom-hook"
    hook_path.unlink()
    return hook_path, "uninstalled"


def resolve_hooks_dir(value: str | None, repo_root: Path) -> Path:
    """解析用户指定目录或 Git 配置的默认 hooks 目录。"""
    if value is not None:
        path = Path(value).expanduser()
        return path if path.is_absolute() else (Path.cwd() / path).resolve()
    result = subprocess.run(
        ["git", "rev-parse", "--git-path", "hooks"],
        cwd=repo_root,
        check=True,
        capture_output=True,
        text=True,
    )
    path = Path(result.stdout.strip())
    return path if path.is_absolute() else (repo_root / path).resolve()


def main(argv: Sequence[str] | None = None) -> int:
    """解析参数、执行钩子安装或卸载并报告目标路径。"""
    parser = argparse.ArgumentParser(description="Manage the local replay pre-commit hook.")
    parser.add_argument("--hooks-dir", help="write hooks to this directory")
    parser.add_argument("--uninstall", action="store_true", help="remove this tool's hook")
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[1]
    hooks_dir = resolve_hooks_dir(args.hooks_dir, root)
    path, action = uninstall_hook(hooks_dir) if args.uninstall else install_hook(hooks_dir, root)
    print(f"{action}: {path.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
