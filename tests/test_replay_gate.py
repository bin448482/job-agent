"""验证回放门禁摘要、路径筛选和本地钩子文件操作。"""

from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from scripts import install_git_hooks, replay_gate


class ReplayGateTests(unittest.TestCase):
    """覆盖门禁的纯逻辑和临时目录钩子操作。"""

    def test_replay_related_staged_paths(self) -> None:
        """只将 BOSS 动作和回放测试路径识别为相关改动。"""
        self.assertTrue(replay_gate.is_replay_related_path("actions/boss/x.py"))
        self.assertTrue(replay_gate.is_replay_related_path("tests/replay/y.py"))
        self.assertFalse(replay_gate.is_replay_related_path("cli/x.py"))
        self.assertFalse(replay_gate.is_replay_related_path("docs/y.md"))

    def test_parse_unittest_success_with_skips(self) -> None:
        """解析带跳过测试的 unittest 成功摘要。"""
        self.assertEqual(
            replay_gate.TestSummary(8, 3, 0),
            replay_gate.parse_unittest_summary("Ran 8 tests in 0.1s\nOK (skipped=3)"),
        )

    def test_parse_unittest_success(self) -> None:
        """解析没有跳过测试的 unittest 成功摘要。"""
        self.assertEqual(
            replay_gate.TestSummary(8, 0, 0),
            replay_gate.parse_unittest_summary("Ran 8 tests in 0.1s\nOK"),
        )

    def test_parse_unittest_failures_and_skips(self) -> None:
        """将 unittest 的失败计数和跳过计数分别解析。"""
        self.assertEqual(
            replay_gate.TestSummary(8, 2, 1),
            replay_gate.parse_unittest_summary("Ran 8 tests in 0.1s\nFAILED (failures=1, skipped=2)"),
        )

    def test_install_hook_uses_staged_gate_and_absolute_path(self) -> None:
        """通过 --hooks-dir 参数将绝对门禁路径写入临时钩子目录。"""
        with tempfile.TemporaryDirectory() as directory:
            hooks_dir = Path(directory)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                result = install_git_hooks.main(["--hooks-dir", str(hooks_dir)])
            hook = hooks_dir / "pre-commit"
            contents = hook.read_text(encoding="utf-8")
            self.assertEqual(0, result)
            self.assertIn("replay_gate.py\" --staged", contents)
            gate_path = contents.split('python "', 1)[1].split('"', 1)[0]
            self.assertTrue(Path(gate_path).is_absolute())
            self.assertIn(str(hook.resolve()), output.getvalue())

    def test_uninstall_removes_only_owned_hook(self) -> None:
        """卸载门禁钩子但保留同目录中的自定义钩子。"""
        with tempfile.TemporaryDirectory() as directory:
            hooks_dir = Path(directory)
            owned = hooks_dir / "pre-commit"
            custom = hooks_dir / "custom-hook"
            owned.write_text("#!/bin/sh\npython replay_gate.py --staged\n", encoding="utf-8")
            custom.write_text("#!/bin/sh\necho keep\n", encoding="utf-8")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                result = install_git_hooks.main(["--hooks-dir", str(hooks_dir), "--uninstall"])
            self.assertEqual(0, result)
            self.assertFalse(owned.exists())
            self.assertTrue(custom.exists())
            self.assertIn("uninstalled:", output.getvalue())

    def test_uninstall_preserves_custom_pre_commit(self) -> None:
        """卸载不会删除内容不含门禁标记的自定义 pre-commit。"""
        with tempfile.TemporaryDirectory() as directory:
            hooks_dir = Path(directory)
            hook = hooks_dir / "pre-commit"
            hook.write_text("#!/bin/sh\necho custom\n", encoding="utf-8")
            install_git_hooks.uninstall_hook(hooks_dir)
            self.assertTrue(hook.exists())


if __name__ == "__main__":
    unittest.main()
