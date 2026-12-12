"""在隔离的临时目录中运行真实 CLI，供多个 CLI 测试共享。"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def run_cli_isolated(*arguments: str, no_site: bool = False) -> subprocess.CompletedProcess[str]:
    """在无可发现 adb/设备端点的临时 cwd 中运行 `python -m cli`。

    ``no_site`` 为真时追加 ``-S``，用于验证缺少运行期第三方包时 CLI 仍能输出报告。
    """

    source_root = Path(__file__).resolve().parents[2]
    environment = dict(os.environ)
    for key in ("ANDROID_SDK_ROOT", "ANDROID_HOME", "LOCALAPPDATA", "ADB_SERVER_SOCKET", "ANDROID_ADB_SERVER_PORT"):
        environment.pop(key, None)
    environment.pop("PYTHONHOME", None)
    environment["PYTHONUTF8"] = "1"
    adb_path = shutil.which("adb")
    if adb_path:
        adb_directory = os.path.normcase(str(Path(adb_path).parent.resolve()))
        environment["PATH"] = os.pathsep.join(
            entry for entry in environment.get("PATH", "").split(os.pathsep)
            if entry and os.path.normcase(str(Path(entry).resolve())) != adb_directory
        )
    environment["PYTHONPATH"] = str(source_root)
    command = [sys.executable] + (["-S"] if no_site else []) + ["-m", "cli", *arguments]
    with tempfile.TemporaryDirectory() as directory:
        return subprocess.run(
            command,
            cwd=directory,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )


__all__ = ["run_cli_isolated"]
