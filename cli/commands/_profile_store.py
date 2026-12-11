"""共享本机画像的路径解析、Git 忽略检查、备份与原子写。"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any


def resolve_path(value: str | Path | None, default: Path) -> Path:
    """把可选相对路径按当前工作目录解析为绝对路径；未给定时用默认值。"""

    path = Path(value) if value is not None else default
    if not path.is_absolute():
        path = Path.cwd() / path
    return path


def default_profile_path() -> Path:
    """返回默认本机画像路径。"""

    return Path.cwd() / "llm" / "profile" / "profile.local.json"


def profile_stem(profile_path: Path) -> str:
    """从画像文件名派生展示词干，去掉尾部 .local 后缀。"""

    return profile_path.stem.removesuffix(".local")


def default_resume_path(profile_path: Path) -> Path:
    """返回画像对应的 canonical ResumeData JSON 默认位置。"""

    return Path.cwd() / "data" / "resume" / f"{profile_stem(profile_path)}-resume.json"


def is_git_ignored(path: Path, *, cwd: Path | None = None) -> bool:
    """用 git check-ignore 判断路径是否被忽略；失败视为未忽略。"""

    cwd = cwd or Path.cwd()
    target = path.resolve()
    try:
        relative = os.path.relpath(target, cwd)
    except ValueError:
        return False
    result = subprocess.run(
        ["git", "check-ignore", "--quiet", "--", relative],
        cwd=cwd, capture_output=True, check=False,
    )
    return result.returncode == 0


def atomic_write(path: Path, data: bytes) -> None:
    """将内容写到同目录临时文件，fsync 后原子替换目标。"""

    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as stream:
            temp_path = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def write_ignored_file(path: Path, data: bytes) -> None:
    """仅当目标被 Git 忽略时原子写入；否则抛 profile_out_not_ignored。"""

    if not is_git_ignored(path):
        raise ValueError("profile_out_not_ignored")
    atomic_write(path.resolve(), data)


def write_profile_and_resume(
    profile_path: Path, resume_path: Path, profile: Any, canonical: str,
) -> None:
    """备份并原子写入画像与 canonical JSON，派生文件失败时恢复画像。"""

    profile_path = profile_path.resolve()
    resume_path = resume_path.resolve()
    stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S-%f")
    backup = profile_path.with_name(f"{profile_path.stem}.{stamp}.local.json")
    if not is_git_ignored(backup):
        raise ValueError("profile_backup_not_ignored")
    if backup.exists():
        raise ValueError("profile_backup_collision")
    shutil.copyfile(profile_path, backup)
    try:
        atomic_write(
            profile_path,
            profile.model_dump_json(indent=2, exclude_none=False).encode("utf-8") + b"\n",
        )
        atomic_write(resume_path, canonical.encode("utf-8"))
    except Exception:
        atomic_write(profile_path, backup.read_bytes())
        raise
