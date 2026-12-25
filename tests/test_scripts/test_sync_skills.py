"""验证 scripts/sync_skills.py --check 的只读一致性检查与当前仓库一致性。"""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts import sync_skills


class SyncSkillsCheckTests(unittest.TestCase):
    """覆盖 --check 的一致/差异场景、退出码、差异输出与只读不变性。"""

    def _write(self, root: Path, relative: str, content: str) -> None:
        """在指定项目根写入合成文本文件并自动创建父目录。"""
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="")

    def _build_project(self, root: Path) -> None:
        """构造合成的 skills 源与两个内容一致的镜像目录。"""
        source_files = {
            "AGENTS.md": "# skills guide\n",
            "index.json": '{"skills": ["demo"], "count": 1}\n',
            "demo/SKILL.md": "# demo skill\n",
            "demo/references/note.md": "synthetic reference\n",
        }
        for relative, content in source_files.items():
            self._write(root, f"skills/{relative}", content)
        for mirror in (".claude/skills", ".agents/skills"):
            for relative, content in source_files.items():
                self._write(root, f"{mirror}/{relative}", content)

    @staticmethod
    def _snapshot(root: Path) -> dict[str, dict]:
        """记录项目内全部目录与文件的内容及修改时间，用于断言只读不变。"""
        entries: dict[str, dict] = {}
        for path in sorted(root.rglob("*"), key=lambda item: item.as_posix()):
            relative = path.relative_to(root).as_posix()
            stat = path.stat()
            entries[relative] = {
                "is_dir": path.is_dir(),
                "mtime_ns": stat.st_mtime_ns,
                "content": None if path.is_dir() else path.read_bytes(),
            }
        return entries

    @staticmethod
    def _run_check(project_root: Path) -> tuple[int, str]:
        """以指定项目根调用 --check 入口并返回退出码与捕获输出。"""
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            exit_code = sync_skills.main(["--check"], project_root=project_root)
        return exit_code, output.getvalue()

    def test_check_consistent_temp_project_returns_zero_without_writes(self) -> None:
        """一致镜像返回 0，且运行前后文件内容与目录列表不变。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._build_project(root)
            before = self._snapshot(root)
            exit_code, output = self._run_check(root)
            self.assertEqual(0, exit_code)
            self.assertIn("consistent", output)
            self.assertEqual(before, self._snapshot(root))

    def test_check_reports_differences_and_is_read_only(self) -> None:
        """内容修改、镜像缺失与镜像多余文件均被报告，返回 1 且零写入。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._build_project(root)
            self._write(root, ".claude/skills/AGENTS.md", "# stale mirror guide\n")
            (root / ".agents/skills/demo/references/note.md").unlink()
            self._write(root, ".agents/skills/extra.md", "extra mirror file\n")
            before = self._snapshot(root)
            exit_code, output = self._run_check(root)
            self.assertEqual(1, exit_code)
            self.assertIn(".claude/skills/AGENTS.md: content differs", output)
            self.assertIn(
                ".agents/skills/demo/references/note.md: missing in mirror", output
            )
            self.assertIn(".agents/skills/extra.md: extra in mirror", output)
            self.assertEqual(before, self._snapshot(root))

    def test_check_does_not_create_missing_mirrors(self) -> None:
        """镜像目录不存在时返回 1，并保持只读不创建任何目录。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root, "skills/demo/SKILL.md", "# demo\n")
            before = self._snapshot(root)
            exit_code, output = self._run_check(root)
            self.assertEqual(1, exit_code)
            self.assertIn(".claude/skills/demo/SKILL.md: missing in mirror", output)
            self.assertIn(".agents/skills/demo/SKILL.md: missing in mirror", output)
            self.assertFalse((root / ".claude").exists())
            self.assertFalse((root / ".agents").exists())
            self.assertEqual(before, self._snapshot(root))

    def test_cli_check_passes_on_current_repository(self) -> None:
        """直接运行脚本入口 --check 在当前仓库断言一致并退出 0。"""
        repo_root = Path(sync_skills.__file__).resolve().parent.parent
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        result = subprocess.run(
            [
                sys.executable,
                str(repo_root / "scripts" / "sync_skills.py"),
                "--check",
            ],
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            check=False,
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("consistent", result.stdout)


if __name__ == "__main__":
    unittest.main()
