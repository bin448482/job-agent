"""用临时 Git 仓库与虚构偏好验证 scripts/check_public_privacy.py 及 test_gate 接入。"""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Iterator

from scripts import check_public_privacy, test_gate


@contextlib.contextmanager
def synthetic_git_repo() -> Iterator[Path]:
    """创建带独立 gitignore 与默认 data/、*.local.json 忽略规则的临时仓库。"""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        _git(root, "init", "-q")
        _git(root, "config", "user.name", "Synthetic Tester")
        _git(root, "config", "user.email", "synthetic@example.invalid")
        excludes = root / ".git" / "empty-excludes"
        excludes.write_text("", encoding="utf-8")
        _git(root, "config", "core.excludesFile", str(excludes))
        _write(root, ".gitignore", "data/\n*.local.json\n")
        _git(root, "add", ".gitignore")
        yield root


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """在临时仓库执行 Git 命令并在失败时抛出合成测试错误。"""
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )


def _write(root: Path, relative: str, content: str | bytes) -> Path:
    """写入临时仓库文件并自动创建父目录。"""
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return path


def _stage_all(root: Path, *, force: bool = False) -> None:
    """暂存当前工作区全部变更，可选强制暂存被忽略路径。"""
    args = ["add", "-A"]
    if force:
        args.append("-f")
    _git(root, *args)


def _run_cli(args: list[str]) -> tuple[int, str]:
    """在进程内调用隐私 lint 入口并捕获单行输出。"""
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = check_public_privacy.main(args)
    return code, buffer.getvalue()


class PublicPrivacyPathTests(unittest.TestCase):
    """覆盖敏感路径、公开示例放行、staged 新文件、gitignore 与本地文件保护。"""

    def test_sensitive_paths_blocked_and_env_example_allowed(self) -> None:
        """敏感路径命中时失败，公开模板与普通文档不误伤。"""
        with synthetic_git_repo() as root:
            _write(root, "README.md", "synthetic public readme\n")
            _write(root, ".env.example", "EXAMPLE_KEY=synthetic\n")
            _write(root, ".env", "LOCAL_KEY=synthetic\n")
            _write(root, "data/notes.txt", "synthetic data\n")
            _write(root, "config/app.local.json", "{}\n")
            _write(root, "llm/profile/private/resume.txt", "synthetic\n")
            _write(root, "db.sqlite3", b"sqlite")
            _write(root, "logs/run.log", "synthetic log\n")
            _write(root, "certs/server.pem", "synthetic pem\n")
            _write(root, "keys/id_rsa", "synthetic key\n")
            _write(root, "screenshots/shot.png", b"\x89PNG synthetic")
            _stage_all(root, force=True)
            code, output = _run_cli(["--repo-root", str(root)])
            self.assertEqual(1, code)
            payload = json.loads(output)
            self.assertFalse(payload["ok"])
            by_path = {
                item["path"]: item["rule"] for item in payload["violations"]
            }
            self.assertNotIn("README.md", by_path)
            self.assertNotIn(".env.example", by_path)
            self.assertEqual("sensitive_env_file", by_path[".env"])
            self.assertEqual("sensitive_data_path", by_path["data/notes.txt"])
            self.assertEqual("local_json_file", by_path["config/app.local.json"])
            self.assertEqual(
                "private_profile_path",
                by_path["llm/profile/private/resume.txt"],
            )
            self.assertEqual("sqlite_file", by_path["db.sqlite3"])
            self.assertEqual("log_file", by_path["logs/run.log"])
            self.assertEqual("private_key_file", by_path["certs/server.pem"])
            self.assertEqual("private_key_file", by_path["keys/id_rsa"])
            self.assertEqual("screenshot_file", by_path["screenshots/shot.png"])

    def test_clean_repo_passes_without_preferences_argument(self) -> None:
        """无本地偏好参数时仍执行路径检查且干净仓库返回 0。"""
        with synthetic_git_repo() as root:
            _write(root, "README.md", "synthetic public readme\n")
            _write(root, ".env.example", "EXAMPLE_KEY=synthetic\n")
            _stage_all(root)
            code, output = _run_cli(["--repo-root", str(root)])
            self.assertEqual(0, code)
            payload = json.loads(output)
            self.assertTrue(payload["ok"])
            self.assertEqual([], payload["violations"])

    def test_staged_new_file_hit_detected_after_commit(self) -> None:
        """已提交仓库中新增并暂存尚未提交的敏感文件也会被拦截。"""
        with synthetic_git_repo() as root:
            _write(root, "README.md", "synthetic public readme\n")
            _stage_all(root)
            _git(root, "commit", "-q", "-m", "synthetic base")
            _write(root, "new_secret.key", "synthetic key material\n")
            _git(root, "add", "new_secret.key")
            code, output = _run_cli(["--repo-root", str(root)])
            self.assertEqual(1, code)
            payload = json.loads(output)
            self.assertEqual(
                [{"path": "new_secret.key", "rule": "private_key_file"}],
                payload["violations"],
            )

    def test_preferences_and_profile_paths_must_be_ignored_and_untracked(
        self,
    ) -> None:
        """未忽略或强制跟踪本地偏好/profile 路径时分别报错。"""
        with synthetic_git_repo() as root:
            _write(root, ".gitignore", "# synthetic comment only\n")
            _stage_all(root)
            code, output = _run_cli(["--repo-root", str(root)])
            self.assertEqual(1, code)
            rules = {
                (item["path"], item["rule"])
                for item in json.loads(output)["violations"]
            }
            self.assertIn(
                ("data/preferences.json", "preferences_file_not_ignored"), rules
            )
            self.assertIn(
                ("llm/profile/profile.local.json", "profile_file_not_ignored"),
                rules,
            )
            _write(root, ".gitignore", "data/\n*.local.json\n")
            partial, partial_output = _run_cli(["--repo-root", str(root)])
            self.assertTrue(json.loads(partial_output)["ok"])
            self.assertEqual(0, partial)
            _write(root, "data/preferences.json", '{"schema_version": 1}\n')
            _write(root, "llm/profile/profile.local.json", '{"facts": []}\n')
            _git(root, "add", "-f", "data/preferences.json")
            _git(root, "add", "-f", "llm/profile/profile.local.json")
            tracked_code, tracked_output = _run_cli(["--repo-root", str(root)])
            self.assertEqual(1, tracked_code)
            tracked_rules = {
                (item["path"], item["rule"])
                for item in json.loads(tracked_output)["violations"]
            }
            self.assertIn(
                ("data/preferences.json", "preferences_file_tracked"),
                tracked_rules,
            )
            self.assertIn(
                ("data/preferences.json", "sensitive_data_path"), tracked_rules
            )
            self.assertIn(
                ("llm/profile/profile.local.json", "profile_file_tracked"),
                tracked_rules,
            )
            self.assertIn(
                ("llm/profile/profile.local.json", "local_json_file"),
                tracked_rules,
            )


class PublicPrivacyValueScanTests(unittest.TestCase):
    """覆盖本地偏好/profile 真实值泄漏检测、脱敏输出、跳过策略与 test_gate 接入。"""

    def test_preferences_value_leak_detected_and_not_echoed(self) -> None:
        """公开文件出现真实偏好值时拦截，输出只含路径/字段/规则且不含原值。"""
        synthetic_values = [
            "synthetic_priority_role_alpha",
            "synthetic_avoid_role_beta",
            "synthetic direction note gamma",
            "synthetic reply guidance delta",
            "synthetic sensitive topic epsilon",
            "synthetic disclosure note zeta",
        ]
        preferences = {
            "schema_version": 1,
            "role_preferences": {
                "priority": [synthetic_values[0], ""],
                "avoid": [synthetic_values[1], "x"],
                "notes": [synthetic_values[2]],
            },
            "reply_guidance": [synthetic_values[3]],
            "sensitive_topics": [synthetic_values[4]],
            "disclosure_note": synthetic_values[5],
        }
        with synthetic_git_repo() as root:
            _write(root, "data/preferences.json", json.dumps(preferences))
            _write(
                root,
                "docs/note.md",
                f"public line containing {synthetic_values[0]} only\n",
            )
            _write(
                root,
                "public_reply.txt",
                f"public line containing {synthetic_values[3]} and x\n",
            )
            _stage_all(root)
            code, output = _run_cli(
                [
                    "--repo-root",
                    str(root),
                    "--preferences-file",
                    "data/preferences.json",
                ]
            )
            self.assertEqual(1, code)
            self.assertEqual(1, len(output.strip().splitlines()))
            for value in synthetic_values:
                self.assertNotIn(value, output)
            payload = json.loads(output)
            self.assertFalse(payload["ok"])
            violations = {
                (item["path"], item["rule"], item.get("field"))
                for item in payload["violations"]
            }
            self.assertIn(
                (
                    "docs/note.md",
                    "preferences_value_leak",
                    "role_preferences.priority[0]",
                ),
                violations,
            )
            self.assertIn(
                (
                    "public_reply.txt",
                    "preferences_value_leak",
                    "reply_guidance[0]",
                ),
                violations,
            )
            self.assertNotIn(
                "data/preferences.json",
                {item["path"] for item in payload["violations"]},
            )
            self.assertTrue(
                all(item["rule"] != "preferences_value_leak" or item["path"] != "data/preferences.json" for item in payload["violations"])
            )

    def test_ignored_preferences_not_scanned_and_clean_public_files_pass(
        self,
    ) -> None:
        """被忽略的本地偏好文件本身不作为公开文件扫描，干净公开仓库通过。"""
        with synthetic_git_repo() as root:
            _write(
                root,
                "data/preferences.json",
                json.dumps(
                    {
                        "schema_version": 1,
                        "role_preferences": {
                            "priority": ["synthetic_hidden_priority"]
                        },
                    }
                ),
            )
            _write(root, "README.md", "synthetic public readme\n")
            _stage_all(root)
            code, output = _run_cli(
                [
                    "--repo-root",
                    str(root),
                    "--preferences-file",
                    "data/preferences.json",
                ]
            )
            self.assertEqual(0, code)
            self.assertTrue(json.loads(output)["ok"])

    def test_profile_scans_only_preferences_field(self) -> None:
        """--profile 只扫描 preferences 字符串值，不扫描 facts/disclosure 等画像字段。"""
        profile = {
            "facts": ["synthetic_fact_should_not_scan"],
            "disclosure": "synthetic_disclosure_should_not_scan",
            "greeting": "synthetic greeting",
            "preferences": {
                "schema_version": 1,
                "role_preferences": {
                    "priority": ["synthetic_profile_priority"]
                },
                "reply_guidance": ["synthetic_profile_reply"],
            },
        }
        with synthetic_git_repo() as root:
            _write(
                root,
                "llm/profile/profile.local.json",
                json.dumps(profile),
            )
            _write(
                root,
                "docs/profile_note.md",
                "synthetic_fact_should_not_scan and "
                "synthetic_disclosure_should_not_scan\n",
            )
            _write(
                root,
                "docs/preference_leak.md",
                "leaked synthetic_profile_priority here\n",
            )
            _stage_all(root)
            code, output = _run_cli(
                [
                    "--repo-root",
                    str(root),
                    "--profile",
                    "llm/profile/profile.local.json",
                ]
            )
            self.assertEqual(1, code)
            self.assertNotIn("synthetic_profile_priority", output)
            self.assertNotIn("synthetic_profile_reply", output)
            payload = json.loads(output)
            self.assertEqual(
                [
                    {
                        "path": "docs/preference_leak.md",
                        "rule": "preferences_value_leak",
                        "field": "preferences.role_preferences.priority[0]",
                    }
                ],
                payload["violations"],
            )

    def test_binary_undecodable_and_large_files_are_skipped(self) -> None:
        """二进制、不可解码与超过扫描上限的文件不会参与偏好值匹配。"""
        needle = "synthetic_skipped_value"
        with synthetic_git_repo() as root:
            _write(
                root,
                "data/preferences.json",
                json.dumps(
                    {
                        "schema_version": 1,
                        "reply_guidance": [needle],
                    }
                ),
            )
            _write(
                root,
                "assets/binary.bin",
                b"\x00\x01" + needle.encode("utf-8"),
            )
            _write(
                root,
                "assets/undecodable.txt",
                b"\xff\xfe" + needle.encode("utf-8"),
            )
            padding = b"a" * (check_public_privacy.MAX_SCAN_BYTES + 16)
            _write(root, "assets/large.txt", padding + needle.encode("utf-8"))
            _write(root, "README.md", "synthetic clean public readme\n")
            _stage_all(root)
            code, output = _run_cli(
                [
                    "--repo-root",
                    str(root),
                    "--preferences-file",
                    "data/preferences.json",
                ]
            )
            self.assertEqual(0, code)
            self.assertTrue(json.loads(output)["ok"])

    def test_test_gate_privacy_gate_reports_violations_without_values(
        self,
    ) -> None:
        """test_gate 隐私门禁接入在敏感文件下返回失败且不回显偏好原值。"""
        needle = "synthetic_gate_secret_value"
        with synthetic_git_repo() as root:
            _write(
                root,
                "data/preferences.json",
                json.dumps({"schema_version": 1, "sensitive_topics": [needle]}),
            )
            _write(root, "docs/leak.md", f"leak {needle}\n")
            _write(root, "secret.key", "synthetic key\n")
            _stage_all(root)
            ok, lines = test_gate.run_privacy_gate(
                root,
                preferences_file=root / "data" / "preferences.json",
            )
            self.assertFalse(ok)
            self.assertTrue(lines[0].startswith("privacy lint: result=failed"))
            joined = "\n".join(lines)
            self.assertNotIn(needle, joined)
            self.assertIn("path=secret.key", joined)
            self.assertIn("rule=preferences_value_leak", joined)

    def test_current_repository_paths_pass_privacy_lint(self) -> None:
        """当前仓库 tracked/staged 路径检查在无本地偏好参数时通过。"""
        repo_root = Path(check_public_privacy.__file__).resolve().parents[1]
        report = check_public_privacy.check_repository(repo_root)
        self.assertTrue(report.ok, [item.to_dict() for item in report.violations])


if __name__ == "__main__":
    unittest.main()
