"""画像 CLI 初始化、导入、确认、渲染、待补与 --profile 路由合成测试。"""

import json
import tempfile
import unittest
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from cli.main import _make_parser, main
from config.settings import Settings
from database.queries import open_db
from tests.test_cli.test_workflow import TestInboxSupplement


class ProfileCliTests(unittest.TestCase):
    """在忽略的临时目录中以合成数据验证 profile 全链路，不触真实画像/库/设备。"""

    def setUp(self):
        """确保本机忽略目录存在，供临时夹具使用。"""

        (Path.cwd() / "data").mkdir(exist_ok=True)

    def _run(self, arguments, db_path=None):
        """patch 配置后运行真实 CLI 并返回退出码与 stdout。"""

        settings = Settings(db_path=str(db_path)) if db_path else Settings()
        with patch("cli.main.load_settings", return_value=settings):
            with patch("sys.stdout", new_callable=StringIO) as stdout:
                code = main(arguments)
                return code, stdout.getvalue()

    def _markdown(self, root: Path) -> Path:
        """写出一份虚构 Markdown 简历并返回路径。"""

        path = root / "resume.md"
        path.write_text(
            "# 求职目标\n后端开发（合成）。\n\n"
            "## 工作经历\n- 示例公司甲：负责订单服务。\n\n"
            "## 项目\n- 示例项目乙：做合成效率优化。\n",
            encoding="utf-8",
        )
        return path

    def test_parser_profile_and_workflow_profile(self):
        """解析器 accepts profile 子命令参数与 workflow --profile。"""

        parser = _make_parser()
        init = parser.parse_args([
            "profile", "init", "--profile", "data/x.local.json",
            "--keeps-contact", "--salary-floor-k", "20",
        ])
        self.assertEqual(init.subcommand, "init")
        self.assertTrue(init.keeps_contact)
        self.assertEqual(init.salary_floor_k, 20)
        workflow = parser.parse_args([
            "workflow", "unread-messages", "--serial", "synthetic",
            "--profile", "data/x.local.json",
        ])
        self.assertEqual(workflow.profile, "data/x.local.json")
        with self.assertRaises(SystemExit):
            with patch("sys.stderr", new_callable=StringIO):
                parser.parse_args([
                    "profile", "apply", "--candidates", "c.json",
                    "--confirm-all", "--confirm-ids", "a",
                ])

    def test_init_import_apply_render_round_trip(self):
        """空画像初始化后导入、确认一条、拒绝未知 ID、渲染三种版式。"""

        with tempfile.TemporaryDirectory(dir=Path.cwd() / "data") as directory:
            root = Path(directory)
            profile_path = root / "candidate.local.json"
            code, output = self._run([
                "profile", "init", "--profile", str(profile_path),
                "--disclosure", "合成代聊", "--salary-floor-k", "20",
                "--keeps-contact",
            ])
            self.assertEqual(code, 0, output)
            document = json.loads(profile_path.read_text(encoding="utf-8"))
            self.assertEqual(document["facts"], [])
            self.assertEqual(document["salary_floor_k"], 20)
            self.assertTrue(document["keeps_contact"])
            original = profile_path.read_bytes()
            code, output = self._run([
                "profile", "init", "--profile", str(profile_path),
            ])
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(output)["reason"], "profile_exists")
            self.assertEqual(profile_path.read_bytes(), original)

            candidates = root / "candidates.json"
            code, output = self._run([
                "profile", "import", "--from", str(self._markdown(root)),
                "--profile", str(profile_path), "--out", str(candidates),
            ])
            self.assertEqual(code, 0, output)
            self.assertNotIn("示例公司甲", output)
            entries = json.loads(candidates.read_text(encoding="utf-8"))["entries"]
            self.assertEqual(len(entries), 3)
            first_id = entries[0]["id"]

            code, output = self._run([
                "profile", "apply", "--candidates", str(candidates),
                "--confirm-ids", "unknown_fact", "--profile", str(profile_path),
            ])
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(output)["reason"], "profile_confirm_unknown_id")
            self.assertEqual(profile_path.read_bytes(), original)

            code, output = self._run([
                "profile", "apply", "--candidates", str(candidates),
                "--confirm-ids", first_id, "--profile", str(profile_path),
                "--resume-json", str(root / "resume.json"),
            ])
            self.assertEqual(code, 0, output)
            updated = json.loads(profile_path.read_text(encoding="utf-8"))
            facts = {fact["id"]: fact for fact in updated["facts"]}
            self.assertEqual(updated["source"]["revision"], 2)
            self.assertEqual(facts[first_id]["handling"], "answerable")
            self.assertEqual(facts[first_id]["source"], "human_confirmed")
            others = [f for f in updated["facts"] if f["id"] != first_id]
            self.assertTrue(all(f["handling"] == "needs_human" for f in others))

            for template in ("default", "timeline", "modern"):
                code, output = self._run([
                    "profile", "render", "--profile", str(profile_path),
                    "--template", template, "--out", str(root),
                ])
                self.assertEqual(code, 0, output)
                self.assertIn("派生展示", json.loads(output)["notice"])
                self.assertTrue((root / f"candidate-resume-{template}.html").is_file())
            code, output = self._run([
                "profile", "render", "--profile", str(profile_path),
                "--template", "bogus", "--out", str(root),
            ])
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(output)["reason"], "resume_template_unknown")

    def test_init_rejects_illegal_salary_and_outside_repo(self):
        """非法薪资底线在写文件前被拒绝；仓库外画像路径按隐私规则拒绝。"""

        with tempfile.TemporaryDirectory(dir=Path.cwd() / "data") as directory:
            profile_path = Path(directory) / "candidate.local.json"
            code, output = self._run([
                "profile", "init", "--profile", str(profile_path),
                "--salary-floor-k", "0",
            ])
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(output)["reason"], "profile_invalid")
            self.assertFalse(profile_path.exists())
        with tempfile.TemporaryDirectory() as directory:
            outside = Path(directory) / "outside.local.json"
            code, output = self._run([
                "profile", "init", "--profile", str(outside),
            ])
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(output)["reason"], "profile_privacy_invalid")
            self.assertFalse(outside.exists())

    def test_import_rejects_unignored_output(self):
        """候选输出指向未被忽略路径时拒绝且不写文件。"""

        tracked = Path.cwd() / "profile-import-tracked.json"
        tracked.unlink(missing_ok=True)
        with tempfile.TemporaryDirectory(dir=Path.cwd() / "data") as directory:
            root = Path(directory)
            code, output = self._run([
                "profile", "import", "--from", str(self._markdown(root)),
                "--out", str(tracked),
            ])
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(output)["reason"], "profile_out_not_ignored")
            self.assertFalse(tracked.exists())

    def test_apply_retires_removed_and_rolls_back(self):
        """全选确认带数字提示；移除条目退役；派生写失败时画像原样保留。"""

        with tempfile.TemporaryDirectory(dir=Path.cwd() / "data") as directory:
            root = Path(directory)
            profile_path = root / "candidate.local.json"
            code, output = self._run([
                "profile", "init", "--profile", str(profile_path),
            ])
            self.assertEqual(code, 0, output)
            candidates = root / "candidates.json"
            code, output = self._run([
                "profile", "import", "--from", str(self._markdown(root)),
                "--out", str(candidates),
            ])
            self.assertEqual(code, 0, output)
            entries = json.loads(candidates.read_text(encoding="utf-8"))["entries"]
            code, output = self._run([
                "profile", "apply", "--candidates", str(candidates),
                "--confirm-all", "--profile", str(profile_path),
            ])
            self.assertEqual(code, 0, output)
            payload = json.loads(output)
            self.assertEqual(payload["notice"], "数字/日期需自行核对")
            self.assertEqual(payload["counts"]["confirmed"], len(entries))

            empty = root / "empty.json"
            empty.write_text(json.dumps(
                {"schema_version": 1, "revision": 0, "entries": []},
            ), encoding="utf-8")
            code, output = self._run([
                "profile", "apply", "--candidates", str(empty),
                "--profile", str(profile_path),
            ])
            self.assertEqual(code, 0, output)
            retired = json.loads(profile_path.read_text(encoding="utf-8"))["facts"]
            self.assertTrue(all(f["handling"] == "internal_only" for f in retired))

            before = profile_path.read_bytes()
            bad_dir = root / "resume-target-directory"
            bad_dir.mkdir()
            extra = root / "extra.json"
            extra.write_text(json.dumps({
                "schema_version": 1, "revision": 0,
                "entries": [{
                    "id": "new_fact", "section": "other", "topic": "合成",
                    "text": "合成回滚条目", "order": 0,
                }],
            }, ensure_ascii=False), encoding="utf-8")
            code, output = self._run([
                "profile", "apply", "--candidates", str(extra),
                "--confirm-ids", "new_fact", "--profile", str(profile_path),
                "--resume-json", str(bad_dir),
            ])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(output)["reason"], "profile_write_failed")
            self.assertEqual(profile_path.read_bytes(), before)

    def test_doctor_profile_path_threaded(self):
        """doctor check 的 --profile 解析并穿线到共享预检的画像路径。"""

        parser = _make_parser()
        parsed = parser.parse_args([
            "doctor", "check", "--profile", "data/alice.local.json",
        ])
        self.assertEqual(parsed.profile, "data/alice.local.json")

        from cli.commands.doctor import run_doctor
        from doctor import DoctorSettings

        captured = {}

        def fake_run_checks(options):
            """记录收到的画像路径并返回无检查结果。"""

            captured["path"] = options.workflow_profile_path
            return []

        with patch("cli.commands.doctor.run_checks", side_effect=fake_run_checks):
            code = run_doctor(
                "check", settings=DoctorSettings(project_root=Path.cwd()),
                profile_path="data/alice.local.json", output=StringIO(),
            )
        self.assertEqual(code, 0)
        self.assertEqual(
            captured["path"], (Path.cwd() / "data" / "alice.local.json").resolve(),
        )

    def test_import_resume_json_round_trip(self):
        """已知权限字段被剥离后规范输出；未知字段仍整份拒绝。"""

        with tempfile.TemporaryDirectory(dir=Path.cwd() / "data") as directory:
            root = Path(directory)
            source = root / "source.json"
            source.write_text(json.dumps({
                "schema_version": 1, "revision": 0,
                "entries": [{
                    "id": "skill_example", "section": "skill",
                    "topic": "合成技能", "text": "合成技能文本", "order": 0,
                    "handling": "answerable", "source": "human_confirmed",
                    "verified_at": "2026-01-01", "source_revision": 3,
                }],
            }, ensure_ascii=False), encoding="utf-8")
            out = root / "out.json"
            code, output = self._run([
                "profile", "import", "--from", str(source), "--out", str(out),
            ])
            self.assertEqual(code, 0, output)
            self.assertEqual(json.loads(output)["counts"]["stripped_permission_fields"], 4)
            entries = json.loads(out.read_text(encoding="utf-8"))["entries"]
            self.assertEqual(entries[0]["id"], "skill_example")
            self.assertNotIn("handling", entries[0])

            bad = root / "bad.json"
            bad.write_text(json.dumps({
                "schema_version": 1, "revision": 0,
                "entries": [{
                    "id": "skill_example", "section": "skill",
                    "topic": "合成技能", "text": "合成技能文本", "confidence": 0.9,
                }],
            }, ensure_ascii=False), encoding="utf-8")
            bad_out = root / "bad-out.json"
            code, output = self._run([
                "profile", "import", "--from", str(bad), "--out", str(bad_out),
            ])
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(output)["reason"], "profile_import_invalid")
            self.assertFalse(bad_out.exists())

    def test_pending_dedupes_and_reports_zero_when_empty(self):
        """pending 复用既有问题生成并跨会话去重；无待办时计数为零且退出 0。"""

        helper = TestInboxSupplement()
        with tempfile.TemporaryDirectory(dir=Path.cwd() / "data") as directory:
            root = Path(directory)
            db_path, profile_path = root / "synthetic.sqlite3", root / "profile.local.json"
            helper._database(db_path, two=True)
            helper._write_profile(profile_path)
            out = root / "pending.json"
            code, output = self._run([
                "profile", "pending", "--db", str(db_path),
                "--profile", str(profile_path), "--out", str(out),
            ], db_path)
            self.assertEqual(code, 0, output)
            payload = json.loads(output)
            self.assertEqual(payload["counts"], {"items": 2, "questions": 2})
            answers = json.loads(out.read_text(encoding="utf-8"))["answers"]
            self.assertEqual(
                sorted(a["fact_id"] for a in answers),
                ["custom_metric", "years_experience"],
            )
            self.assertTrue(all(a["confirmed"] is False for a in answers))

            connection = open_db(db_path, initialize=False, create=False)
            connection.execute("UPDATE workflow_decisions SET action_result='dismissed'")
            connection.commit()
            connection.close()
            code, output = self._run([
                "profile", "pending", "--db", str(db_path),
                "--profile", str(profile_path), "--out", str(root / "empty.json"),
            ], db_path)
            self.assertEqual(code, 0, output)
            self.assertEqual(json.loads(output)["counts"]["questions"], 0)

    def test_unread_batch_reports_pending_hint(self):
        """未读批次把 pending_fact_questions 透传到 JSON 并在 stderr 给出提示。"""

        with tempfile.TemporaryDirectory(dir=Path.cwd() / "data") as directory:
            root = Path(directory)
            db_path = root / "batch.sqlite3"
            default_db = root / "default.sqlite3"
            connection = open_db(db_path)
            connection.close()
            with patch("cli.main.load_settings", return_value=Settings(db_path=str(default_db))), \
                    patch("llm.preflight.check_llm_preflight",
                          return_value=SimpleNamespace(ok=True, blocking_codes=[])), \
                    patch("llm.preflight.load_profile",
                          return_value=SimpleNamespace(valid=True, profile=object(), error_code=None)), \
                    patch("cli.commands.unread_messages.AndroidAdbDevice"), \
                    patch("cli.commands.unread_messages.TraceContext.create", return_value=object()), \
                    patch("cli.commands.unread_messages.BossActions"), \
                    patch("cli.commands.unread_messages.RunContext"), \
                    patch("workflows.boss.unread_messages.run_unread_message_batch",
                          return_value={"status": "completed", "pending_fact_questions": 2}), \
                    patch("sys.stdout", new_callable=StringIO) as stdout, \
                    patch("sys.stderr", new_callable=StringIO) as stderr:
                code = main([
                    "workflow", "unread-messages", "--serial", "synthetic",
                    "--max-seconds", "60", "--db", str(db_path), "--quiet",
                ])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(stdout.getvalue())["pending_fact_questions"], 2)
            self.assertIn("profile pending", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
