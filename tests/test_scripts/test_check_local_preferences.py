"""验证 scripts/check_local_preferences.py 的 schema、忽略/跟踪与脱敏输出合同。"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "check_local_preferences.py"
SENTINEL = "SYNTHETIC_SECRET_PREFERENCE_VALUE"


class CheckLocalPreferencesTests(unittest.TestCase):
    """使用临时 Git 仓库与虚构占位偏好覆盖合法和失败路径。"""

    def setUp(self) -> None:
        """准备临时仓库根与默认 data/preferences.json 路径。"""
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.preferences = self.root / "data" / "preferences.json"

    def _git(self, *args: str) -> subprocess.CompletedProcess:
        """在临时仓库根执行 Git 命令，失败时让测试直接报错。"""
        result = subprocess.run(
            ["git", "-C", str(self.root), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if result.returncode != 0:
            raise AssertionError(f"git {' '.join(args)} failed: {result.returncode}")
        return result

    def _init_repo(self, gitignore: str | None = "data/\n") -> None:
        """初始化临时 Git 仓库，可选写入忽略 data/ 的规则。"""
        self._git("init", "-q")
        if gitignore is not None:
            (self.root / ".gitignore").write_text(gitignore, encoding="utf-8")

    def _write_preferences(self, payload: object | str) -> None:
        """写入合成偏好文件；字符串按原文写入，其余按 JSON 序列化。"""
        self.preferences.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(payload, str):
            self.preferences.write_text(payload, encoding="utf-8")
        else:
            self.preferences.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def _valid_payload(self) -> dict:
        """返回契约中的虚构占位偏好对象。"""
        return {
            "schema_version": 1,
            "role_preferences": {
                "priority": ["example_priority_role"],
                "avoid": ["example_avoid_role"],
                "notes": ["Free-text guidance for matching role directions."],
            },
            "reply_guidance": ["Free-text reply preference interpreted by the LLM."],
            "sensitive_topics": ["example_sensitive_topic"],
            "disclosure_note": "Optional free-text disclosure note.",
        }

    def _run(self, file_arg: str = "data/preferences.json") -> tuple[int, dict, str]:
        """运行校验脚本，返回退出码、解析后的单行 JSON 与原始 stdout。"""
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT_PATH),
                "--file",
                file_arg,
                "--repo-root",
                str(self.root),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        lines = result.stdout.splitlines()
        self.assertEqual(1, len(lines), f"expected single-line JSON, got: {result.stdout!r}")
        payload = json.loads(lines[0])
        self.assertNotIn(SENTINEL, result.stdout)
        self.assertNotIn(SENTINEL, result.stderr)
        return result.returncode, payload, result.stdout

    def _assert_failure(self, code: str, field: str | None = None, file_arg: str = "data/preferences.json") -> dict:
        """断言失败退出码、错误码与稳定字段路径。"""
        returncode, payload, _ = self._run(file_arg)
        self.assertNotEqual(0, returncode)
        self.assertFalse(payload["ok"])
        self.assertEqual(code, payload["error"]["code"])
        if field is not None:
            self.assertEqual(field, payload["error"].get("field"))
        return payload

    def test_valid_file_ignored_and_untracked_returns_ok(self) -> None:
        """合法忽略文件返回 0、ok true、统计计数且不包含偏好值。"""
        self._init_repo()
        self._write_preferences(self._valid_payload())
        returncode, payload, stdout = self._run()
        self.assertEqual(0, returncode)
        self.assertTrue(payload["ok"])
        self.assertEqual(1, payload["schema_version"])
        self.assertEqual(
            {
                "priority": 1,
                "avoid": 1,
                "notes": 1,
                "reply_guidance": 1,
                "sensitive_topics": 1,
            },
            payload["counts"],
        )
        self.assertNotIn("example_priority_role", stdout)

    def test_minimal_and_null_disclosure_variants_are_valid(self) -> None:
        """仅 schema_version、省略 role_preferences、null disclosure_note 均合法。"""
        self._init_repo()
        for payload in (
            {"schema_version": 1},
            {"schema_version": 1, "disclosure_note": None},
            {"schema_version": 1, "role_preferences": {}},
        ):
            with self.subTest(payload=payload):
                self._write_preferences(payload)
                returncode, result, _ = self._run()
                self.assertEqual(0, returncode)
                self.assertTrue(result["ok"])

    def test_missing_file_has_stable_error(self) -> None:
        """缺失文件返回 file_not_found 且非零退出。"""
        self._init_repo()
        self._assert_failure("file_not_found")

    def test_invalid_utf8_and_invalid_json_do_not_echo_content(self) -> None:
        """非法 UTF-8 与非法 JSON 返回稳定错误且不回显文件片段。"""
        self._init_repo()
        self.preferences.parent.mkdir(parents=True, exist_ok=True)
        self.preferences.write_bytes(b"\xff\xfe" + SENTINEL.encode("utf-8"))
        self._assert_failure("invalid_utf8")
        self._write_preferences('{"schema_version": 1, "reply_guidance": ["' + SENTINEL + '"')
        self._assert_failure("invalid_json")

    def test_schema_version_must_be_integer_one(self) -> None:
        """schema_version 缺失、2、字符串 1、true 均被拒绝且不回显值。"""
        self._init_repo()
        cases = (
            {},
            {"schema_version": 2},
            {"schema_version": "1"},
            {"schema_version": True},
        )
        for payload in cases:
            with self.subTest(payload=payload):
                self._write_preferences(payload)
                self._assert_failure("invalid_schema_version", "schema_version")

    def test_unknown_fields_rejected_at_top_level_and_role_preferences(self) -> None:
        """顶层与 role_preferences 未声明字段均返回 unknown_field 且不回显其值。"""
        self._init_repo()
        self._write_preferences({"schema_version": 1, "extra_preference_field": [SENTINEL]})
        self._assert_failure("unknown_field", "extra_preference_field")
        self._write_preferences(
            {"schema_version": 1, "role_preferences": {"extra_role_field": [SENTINEL]}}
        )
        self._assert_failure("unknown_field", "role_preferences.extra_role_field")

    def test_field_type_errors_are_reported_with_paths(self) -> None:
        """对象/数组/元素/披露字段类型错误均报告稳定字段路径。"""
        self._init_repo()
        cases = (
            ({"schema_version": 1, "role_preferences": []}, "invalid_type", "role_preferences"),
            ({"schema_version": 1, "reply_guidance": "x"}, "invalid_type", "reply_guidance"),
            ({"schema_version": 1, "sensitive_topics": [1]}, "invalid_type", "sensitive_topics[0]"),
            (
                {"schema_version": 1, "role_preferences": {"priority": "x"}},
                "invalid_type",
                "role_preferences.priority",
            ),
            ({"schema_version": 1, "disclosure_note": 3}, "invalid_type", "disclosure_note"),
        )
        for payload, code, field in cases:
            with self.subTest(field=field):
                self._write_preferences(payload)
                self._assert_failure(code, field)

    def test_empty_string_and_duplicate_values_rejected_without_echo(self) -> None:
        """空字符串与重复元素被拒绝，只报告索引路径不报告内容。"""
        self._init_repo()
        self._write_preferences({"schema_version": 1, "reply_guidance": [SENTINEL, ""]})
        self._assert_failure("empty_string", "reply_guidance[1]")
        self._write_preferences({"schema_version": 1, "sensitive_topics": [SENTINEL, SENTINEL]})
        self._assert_failure("duplicate_value", "sensitive_topics[1]")

    def test_not_ignored_file_is_rejected(self) -> None:
        """未被 Git 忽略的文件返回 file_not_ignored 且非零退出。"""
        self._init_repo(gitignore=None)
        self._write_preferences(self._valid_payload())
        self._assert_failure("file_not_ignored")

    def test_tracked_file_is_rejected_even_if_ignored(self) -> None:
        """被 Git 跟踪的文件即使命中忽略规则也返回 file_tracked。"""
        self._init_repo()
        self._write_preferences(self._valid_payload())
        self._git("add", "-f", "data/preferences.json")
        self._assert_failure("file_tracked")

    def test_non_git_directory_is_rejected(self) -> None:
        """未初始化 Git 的目录返回 not_a_git_repository。"""
        self._write_preferences(self._valid_payload())
        self._assert_failure("not_a_git_repository")

    def test_absolute_file_path_and_default_repo_root_work(self) -> None:
        """支持绝对 --file 路径，并在缺省 --repo-root 时以当前目录为仓库根。"""
        self._init_repo()
        self._write_preferences(self._valid_payload())
        result = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), "--file", str(self.preferences)],
            cwd=str(self.root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        self.assertEqual(0, result.returncode, result.stdout)
        payload = json.loads(result.stdout.strip())
        self.assertTrue(payload["ok"])

    def _write_profile(self, payload: object | str, relative: str = "llm/profile/profile.local.json") -> Path:
        """写入合成本地 profile 文件并返回路径。"""
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(payload, str):
            path.write_text(payload, encoding="utf-8")
        else:
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    def _run_args(self, *extra: str) -> tuple[int, dict, str]:
        """以任意参数组合运行校验脚本并校验单行 JSON 与脱敏输出。"""
        result = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), *extra, "--repo-root", str(self.root)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        lines = result.stdout.splitlines()
        self.assertEqual(1, len(lines), f"expected single-line JSON, got: {result.stdout!r}")
        payload = json.loads(lines[0])
        self.assertNotIn(SENTINEL, result.stdout)
        self.assertNotIn(SENTINEL, result.stderr)
        return result.returncode, payload, result.stdout

    def test_profile_preferences_valid_and_missing_are_ok(self) -> None:
        """profile 顶层 preferences 合法或缺失均成功，原有其它字段不被拒绝。"""
        self._init_repo(gitignore="data/\nllm/profile/*.local.json\n")
        profile = {"facts": [{"id": "f1"}], "greeting": "synthetic", "keeps_contact": False}
        self._write_profile(profile)
        returncode, payload, stdout = self._run_args("--profile", "llm/profile/profile.local.json")
        self.assertEqual(0, returncode, payload)
        self.assertTrue(payload["ok"])
        self.assertEqual("no_preferences", payload["sources"]["profile"]["status"])
        self.assertEqual({}, payload["counts"])
        self.assertNotIn("schema_version", payload)
        self.assertNotIn("synthetic", stdout)

        profile["preferences"] = self._valid_payload()
        profile["salary_floor_k"] = 987654
        self._write_profile(profile)
        returncode, payload, stdout = self._run_args("--profile", "llm/profile/profile.local.json")
        self.assertEqual(0, returncode, payload)
        self.assertTrue(payload["ok"])
        self.assertEqual("valid", payload["sources"]["profile"]["status"])
        self.assertEqual(1, payload["schema_version"])
        self.assertEqual(1, payload["counts"]["priority"])
        self.assertNotIn("salary_floor_k", stdout)
        self.assertNotIn("987654", stdout)
        self.assertNotIn("example_priority_role", stdout)

    def test_profile_preferences_null_is_valid_unconfigured(self) -> None:
        """模拟 profile init 写出 preferences: null 时校验通过且正常偏好仍被校验。"""
        from llm.schemas import Profile

        self._init_repo(gitignore="data/\nllm/profile/*.local.json\n")
        profile = Profile.model_validate({
            "schema_version": 1,
            "source": {"kind": "fact_list_markdown", "revision": 0},
            "identity": {
                "disclosure": "Synthetic placeholder disclosure.",
                "first_reply_order": "answer_then_disclose",
            },
            "keeps_contact": False,
            "facts": [],
        })
        serialized = profile.model_dump_json(indent=2, exclude_none=False) + "\n"
        self.assertIn('"preferences": null', serialized)
        self._write_profile(serialized)
        returncode, payload, stdout = self._run_args(
            "--profile", "llm/profile/profile.local.json"
        )
        self.assertEqual(0, returncode, payload)
        self.assertTrue(payload["ok"])
        self.assertEqual("no_preferences", payload["sources"]["profile"]["status"])
        self.assertEqual({}, payload["counts"])
        self.assertNotIn("schema_version", payload)
        self.assertNotIn("Synthetic placeholder disclosure.", stdout)

        self._write_preferences(self._valid_payload())
        returncode, payload, stdout = self._run_args(
            "--profile", "llm/profile/profile.local.json", "--file", "data/preferences.json"
        )
        self.assertEqual(0, returncode, payload)
        self.assertTrue(payload["ok"])
        self.assertEqual("no_preferences", payload["sources"]["profile"]["status"])
        self.assertEqual("valid", payload["sources"]["file"]["status"])
        self.assertEqual(1, payload["counts"]["priority"])
        self.assertNotIn("example_priority_role", stdout)

        document = json.loads(serialized)
        document["preferences"] = self._valid_payload()
        self._write_profile(document)
        returncode, payload, _ = self._run_args(
            "--profile", "llm/profile/profile.local.json"
        )
        self.assertEqual(0, returncode, payload)
        self.assertTrue(payload["ok"])
        self.assertEqual("valid", payload["sources"]["profile"]["status"])
        self.assertEqual(1, payload["schema_version"])
        self.assertEqual(1, payload["counts"]["priority"])

    def test_json_parser_rejects_duplicate_keys_non_finite_bom_and_deep_nesting(self) -> None:
        """JSON 解析与运行时一致：拒绝重复键、非有限数、BOM 与过深嵌套且不回显值。"""
        self._init_repo(gitignore="data/\nllm/profile/*.local.json\n")
        self.preferences.parent.mkdir(parents=True, exist_ok=True)
        cases = (
            (
                "duplicate_key",
                '{"schema_version": 1, "schema_version": 1, "reply_guidance": ["'
                + SENTINEL + '"]}',
            ),
            ("non_finite_nan", '{"schema_version": 1, "disclosure_note": NaN}'),
            ("non_finite_infinity", '{"schema_version": 1, "disclosure_note": Infinity}'),
            (
                "non_finite_negative_infinity",
                '{"schema_version": 1, "disclosure_note": -Infinity}',
            ),
            ("bom", '\ufeff{"schema_version": 1}'),
            ("deep_nesting", "[" * 300 + "]" * 300),
            (
                "deep_object",
                '{"schema_version": 1, "reply_guidance": [' + "[" * 300 + "]" * 300 + "]}",
            ),
        )
        for label, text in cases:
            with self.subTest(label=label):
                self.preferences.write_text(text, encoding="utf-8")
                self._assert_failure("invalid_json")

        self._write_profile(
            '{"preferences": {"schema_version": 1}, "preferences": {"schema_version": 1}}'
        )
        returncode, payload, _ = self._run_args(
            "--profile", "llm/profile/profile.local.json"
        )
        self.assertNotEqual(0, returncode)
        self.assertFalse(payload["ok"])
        self.assertEqual("profile", payload["source"])
        self.assertEqual("invalid_json", payload["error"]["code"])

    def test_profile_preferences_validation_errors_use_prefixed_paths(self) -> None:
        """profile.preferences 的结构/类型/未知字段错误报告带前缀字段路径。"""
        self._init_repo(gitignore="data/\nllm/profile/*.local.json\n")
        cases = (
            ({"preferences": []}, "invalid_type", "preferences"),
            ({"preferences": {}}, "invalid_schema_version", "preferences.schema_version"),
            (
                {"preferences": {"schema_version": 1, "extra_profile_pref": SENTINEL}},
                "unknown_field",
                "preferences.extra_profile_pref",
            ),
            (
                {"preferences": {"schema_version": 1, "sensitive_topics": [""]}},
                "empty_string",
                "preferences.sensitive_topics[0]",
            ),
        )
        for profile, code, field in cases:
            with self.subTest(field=field):
                self._write_profile(profile)
                returncode, payload, _ = self._run_args(
                    "--profile", "llm/profile/profile.local.json"
                )
                self.assertNotEqual(0, returncode)
                self.assertFalse(payload["ok"])
                self.assertEqual("profile", payload["source"])
                self.assertEqual(code, payload["error"]["code"])
                self.assertEqual(field, payload["error"]["field"])

    def test_explicit_profile_missing_fails_but_default_missing_is_ok(self) -> None:
        """显式 --profile 缺失报错；两点都省略时默认路径缺失视为合法未配置。"""
        self._init_repo(gitignore="data/\nllm/profile/*.local.json\n")
        returncode, payload, _ = self._run_args(
            "--profile", "llm/profile/profile.local.json"
        )
        self.assertNotEqual(0, returncode)
        self.assertEqual("profile_not_found", payload["error"]["code"])
        self.assertEqual("profile", payload["source"])

        returncode, payload, _ = self._run_args()
        self.assertEqual(0, returncode, payload)
        self.assertTrue(payload["ok"])
        self.assertEqual("missing", payload["sources"]["profile"]["status"])
        self.assertEqual("missing", payload["sources"]["file"]["status"])
        self.assertEqual({}, payload["counts"])

    def test_default_paths_validate_existing_sources(self) -> None:
        """缺省略参数时默认检查 data/preferences.json 与 profile.local.json。"""
        self._init_repo(gitignore="data/\nllm/profile/*.local.json\n")
        self._write_profile({"preferences": self._valid_payload()})
        self._write_preferences(self._valid_payload())
        returncode, payload, _ = self._run_args()
        self.assertEqual(0, returncode, payload)
        self.assertTrue(payload["ok"])
        self.assertEqual("valid", payload["sources"]["profile"]["status"])
        self.assertEqual("valid", payload["sources"]["file"]["status"])

    def test_profile_git_ignore_and_tracked_checks(self) -> None:
        """profile 未忽略或被跟踪均报错。"""
        self._init_repo(gitignore="data/\n")
        self._write_profile({"preferences": self._valid_payload()})
        returncode, payload, _ = self._run_args(
            "--profile", "llm/profile/profile.local.json"
        )
        self.assertNotEqual(0, returncode)
        self.assertEqual("profile", payload["source"])
        self.assertEqual("file_not_ignored", payload["error"]["code"])

        self._init_repo(gitignore="data/\nllm/profile/*.local.json\n")
        self._write_profile({"preferences": self._valid_payload()})
        self._git("add", "-f", "llm/profile/profile.local.json")
        returncode, payload, _ = self._run_args(
            "--profile", "llm/profile/profile.local.json"
        )
        self.assertNotEqual(0, returncode)
        self.assertEqual("profile", payload["source"])
        self.assertEqual("file_tracked", payload["error"]["code"])

    def test_profile_and_file_merge_overrides_same_fields(self) -> None:
        """同时指定 profile 与 file 时校验两者并字段级合并，file 覆盖同名字段。"""
        self._init_repo(gitignore="data/\nllm/profile/*.local.json\n")
        profile_preferences = {
            "schema_version": 1,
            "role_preferences": {
                "priority": ["profile_priority"],
                "avoid": ["profile_avoid"],
            },
            "reply_guidance": ["profile_reply"],
            "sensitive_topics": ["profile_topic_a", "profile_topic_b"],
        }
        file_preferences = {
            "schema_version": 1,
            "role_preferences": {"notes": ["file_note"]},
            "reply_guidance": ["file_reply_a", "file_reply_b", "file_reply_c"],
        }
        self._write_profile({"facts": [], "preferences": profile_preferences})
        self._write_preferences(file_preferences)
        returncode, payload, stdout = self._run_args(
            "--profile", "llm/profile/profile.local.json", "--file", "data/preferences.json"
        )
        self.assertEqual(0, returncode, payload)
        self.assertTrue(payload["ok"])
        self.assertEqual(
            {
                "priority": 1,
                "avoid": 1,
                "notes": 1,
                "reply_guidance": 3,
                "sensitive_topics": 2,
            },
            payload["counts"],
        )
        self.assertNotIn("profile_reply", stdout)
        self.assertNotIn("file_reply_a", stdout)

    def test_profile_and_file_merge_rejects_invalid_second_source(self) -> None:
        """合并场景下第二个来源非法仍失败并标明来源。"""
        self._init_repo(gitignore="data/\nllm/profile/*.local.json\n")
        self._write_profile({"preferences": self._valid_payload()})
        self._write_preferences({"schema_version": 1, "reply_guidance": [SENTINEL, 2]})
        returncode, payload, _ = self._run_args(
            "--profile", "llm/profile/profile.local.json", "--file", "data/preferences.json"
        )
        self.assertNotEqual(0, returncode)
        self.assertEqual("file", payload["source"])
        self.assertEqual("invalid_type", payload["error"]["code"])
        self.assertEqual("reply_guidance[1]", payload["error"]["field"])

    def test_runtime_schema_limits_and_uniqueness_match_loader(self) -> None:
        """长度/数量限制、大小写归一重复与允许的说明重复和 null 角色对象与运行时一致。"""
        self._init_repo()
        self._write_preferences({"schema_version": 1, "role_preferences": None})
        returncode, payload, _ = self._run()
        self.assertEqual(0, returncode, payload)

        self._write_preferences({
            "schema_version": 1,
            "role_preferences": {"notes": ["same note", "same note"]},
            "reply_guidance": ["same guidance", "same guidance"],
        })
        returncode, payload, _ = self._run()
        self.assertEqual(0, returncode, payload)

        cases = (
            ({"schema_version": 1, "role_preferences": {"priority": ["a" * 81]}},
             "value_too_long", "role_preferences.priority[0]"),
            ({"schema_version": 1, "reply_guidance": ["a" * 301]},
             "value_too_long", "reply_guidance[0]"),
            ({"schema_version": 1, "disclosure_note": "   "},
             "empty_string", "disclosure_note"),
            ({"schema_version": 1, "disclosure_note": "a" * 301},
             "value_too_long", "disclosure_note"),
            ({"schema_version": 1, "sensitive_topics": ["Example", "example"]},
             "duplicate_value", "sensitive_topics[1]"),
            ({"schema_version": 1, "role_preferences": {"notes": ["x"] * 21}},
             "too_many_items", "role_preferences.notes"),
            ({"schema_version": 1, "role_preferences": {"priority": ["x"] * 101}},
             "too_many_items", "role_preferences.priority"),
        )
        for payload_data, code, field in cases:
            with self.subTest(field=field, code=code):
                self._write_preferences(payload_data)
                self._assert_failure(code, field)


if __name__ == "__main__":
    unittest.main()
