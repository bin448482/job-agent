"""验证 .env 解析、默认值、校验报错以及不读取系统环境变量。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from config import ConfigError, load_settings, parse_env, read_env_file


class ParseEnvTests(unittest.TestCase):
    """覆盖 .env 文本的解析规则和错误边界。"""

    def test_comments_blanks_export_and_quotes(self) -> None:
        """注释、空行、export 前缀和成对引号应被正确处理。"""

        values = parse_env(
            "\n# comment\nexport ADB_PATH = 'adb'\nDB_PATH=\"data/x.db\"\n",
        )
        self.assertEqual(values, {"ADB_PATH": "adb", "DB_PATH": "data/x.db"})

    def test_value_keeps_inner_equals_and_spaces(self) -> None:
        """值中的等号与空格保留，只去掉首尾空白。"""

        values = parse_env("LLM_API_KEY=abc==  def  \n")
        self.assertEqual(values["LLM_API_KEY"], "abc==  def")

    def test_duplicate_invalid_line_and_invalid_key_fail(self) -> None:
        """重复键、缺少等号和非法键名都应报错。"""

        with self.assertRaises(ConfigError):
            parse_env("A=1\nA=2\n")
        with self.assertRaises(ConfigError):
            parse_env("NOEQUALS\n")
        with self.assertRaises(ConfigError):
            parse_env("1BAD=x\n")

    def test_missing_file_returns_empty(self) -> None:
        """文件不存在时返回空映射，由调用方使用默认值。"""

        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(read_env_file(Path(directory) / "none.env"), {})


class LoadSettingsTests(unittest.TestCase):
    """覆盖默认值、覆盖值、校验和历史行为保持。"""

    def _write(self, directory: str, text: str) -> Path:
        """在临时目录写入 .env 并返回路径。"""

        path = Path(directory) / ".env"
        path.write_text(text, encoding="utf-8")
        return path

    def test_missing_file_uses_defaults(self) -> None:
        """没有 .env 时返回原有默认值。"""

        with tempfile.TemporaryDirectory() as directory:
            settings = load_settings(Path(directory) / ".env")
        self.assertEqual(settings.adb_path, "adb")
        self.assertEqual(settings.boss_package, "com.hpbr.bosszhipin")
        self.assertEqual(settings.db_path, "data/job_agent.sqlite3")
        self.assertEqual(settings.trace_log_dir, "data/logs")
        self.assertEqual(settings.default_timeout_s, 5.0)
        self.assertEqual(settings.llm_api_key, "")
        self.assertEqual(settings.llm_timeout_s, 60.0)
        self.assertFalse(hasattr(settings, "llm_fallback_model"))
        self.assertEqual(settings.message_cleanup_days, 7)

    def test_file_overrides_values(self) -> None:
        """文件中的键覆盖默认值，未出现的键保持默认。"""

        with tempfile.TemporaryDirectory() as directory:
            path = self._write(
                directory,
                "ADB_PATH=C:/tools/adb.exe\n"
                "DB_PATH=data/custom.db\n"
                "DEFAULT_TIMEOUT_S=2.5\n"
                "LLM_MODEL=test-model\n"
                "MESSAGE_CLEANUP_DAYS=3\n"
                "VISUAL_REVIEW_MODE=always\n",
            )
            settings = load_settings(path)
        self.assertEqual(settings.adb_path, "C:/tools/adb.exe")
        self.assertEqual(settings.db_path, "data/custom.db")
        self.assertEqual(settings.default_timeout_s, 2.5)
        self.assertEqual(settings.llm_model, "test-model")
        self.assertEqual(settings.message_cleanup_days, 3)
        self.assertEqual(settings.visual_review_mode, "always")
        self.assertEqual(settings.boss_package, "com.hpbr.bosszhipin")

    def test_invalid_values_and_unknown_keys_fail(self) -> None:
        """未知键、空必填值和非法超时应报错，避免拼写错误静默生效。"""

        cases = (
            "ADB_PAHT=adb\n",
            "BOSS_PACKAGE=\n",
            "DEFAULT_TIMEOUT_S=abc\n",
            "DEFAULT_TIMEOUT_S=0\n",
            "LLM_TIMEOUT_S=inf\n",
            "MESSAGE_CLEANUP_DAYS=0\n",
            "MESSAGE_CLEANUP_DAYS=-1\n",
            "MESSAGE_CLEANUP_DAYS=1.5\n",
            "MESSAGE_CLEANUP_DAYS=true\n",
            "MESSAGE_CLEANUP_DAYS=\n",
            "MESSAGE_CLEANUP_DAYS=7天\n",
        )
        for text in cases:
            with self.subTest(text=text):
                with tempfile.TemporaryDirectory() as directory:
                    with self.assertRaises(ConfigError):
                        load_settings(self._write(directory, text))

    def test_invalid_enum_does_not_echo_value(self) -> None:
        """枚举错误保留键名和允许值，但不回显用户填写的值。"""

        raw_value = "PRIVATE-SYNTHETIC-VALUE"
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ConfigError) as caught:
                load_settings(self._write(
                    directory,
                    f"VISUAL_REVIEW_MODE={raw_value}\n",
                ))
        message = str(caught.exception)
        self.assertIn("VISUAL_REVIEW_MODE", message)
        self.assertIn("fallback / always", message)
        self.assertNotIn(raw_value, message)

    def test_system_environment_is_ignored(self) -> None:
        """按用户要求，同名系统环境变量不得影响配置结果。"""

        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.dict(
                os.environ,
                {"ADB_PATH": "/from/system/adb", "MESSAGE_CLEANUP_DAYS": "2"},
            ):
                settings = load_settings(Path(directory) / ".env")
        self.assertEqual(settings.adb_path, "adb")
        self.assertEqual(settings.message_cleanup_days, 7)

    def test_removed_keys_are_rejected(self) -> None:
        """迁入画像的薪资底线和已移除的备用模型键均按未知配置拒绝。"""

        for key, value in (("SALARY_FLOOR_K", "30"),
                           ("LLM_FALLBACK_MODEL", "synthetic-backup")):
            with self.subTest(key=key):
                with tempfile.TemporaryDirectory() as directory:
                    with self.assertRaises(ConfigError) as caught:
                        load_settings(self._write(directory, f"{key}={value}\n"))
                self.assertEqual(str(caught.exception), f"未知配置项: {key}")

    def test_to_adb_config_uses_configured_path(self) -> None:
        """生成的设备配置携带 .env 中的 ADB 路径。"""

        with tempfile.TemporaryDirectory() as directory:
            settings = load_settings(self._write(directory, "ADB_PATH=/opt/adb\n"))
        self.assertEqual(settings.to_adb_config().adb_path, "/opt/adb")

    def test_optional_grader_keys_are_accepted(self) -> None:
        """Optional evaluation-provider configuration remains valid for strict runtime loading."""
        with tempfile.TemporaryDirectory() as directory:
            settings = load_settings(self._write(
                directory,
                "LLM_GRADER_BASE_URL=https://grader.example/v1\n"
                "LLM_GRADER_MODEL=synthetic-grader\n"
                "LLM_GRADER_API_KEY=synthetic-key\n",
            ))
        self.assertEqual(settings.llm_grader_base_url, "https://grader.example/v1")
        self.assertEqual(settings.llm_grader_model, "synthetic-grader")
        self.assertEqual(settings.llm_grader_api_key, "synthetic-key")


if __name__ == "__main__":
    unittest.main()
