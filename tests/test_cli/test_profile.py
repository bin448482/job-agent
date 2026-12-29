"""画像 CLI 初始化、导入、确认、渲染、待补与 --profile 路由合成测试。"""

import json
import tempfile
import unittest
from contextlib import contextmanager
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from cli.commands import _profile_store
from cli.main import _make_parser, main
from config.settings import Settings
from database.queries import open_db
from tests.support.database import initialized_db


class ProfileCliTests(unittest.TestCase):
    """在忽略的临时目录中以合成数据验证 profile 全链路，不触真实画像/库/设备。"""

    def setUp(self):
        """让每次派生简历输出都落在测试临时目录。"""

        (Path.cwd() / "data").mkdir(exist_ok=True)

    @contextmanager
    def _synthetic_root(self):
        """在忽略目录下创建临时工作区；仅其内路径按已忽略处理，其它路径回退真实 Git 检查。"""

        with tempfile.TemporaryDirectory(dir=Path.cwd() / "data") as directory:
            root = Path(directory).resolve()
            real_check = _profile_store.is_git_ignored

            def scoped_check(path, *, cwd=None):
                """只把明确指定的临时工作区内路径视为已忽略，未知路径仍调用真实检查。"""

                target = Path(path).resolve()
                if target == root or root in target.parents:
                    return True
                return real_check(path, cwd=cwd)

            with patch("cli.commands._profile_store.is_git_ignored", new=scoped_check), \
                    patch("cli.commands.profile.is_git_ignored", new=scoped_check):
                yield root

    def _run(self, arguments, db_path=None):
        """patch 配置后运行真实 CLI 并返回退出码与 stdout。"""

        settings = Settings(db_path=str(db_path)) if db_path else Settings()
        command = list(arguments)
        with tempfile.TemporaryDirectory(dir=Path.cwd() / "data") as isolated_root:
            sentinel_path = None
            if command[:2] == ["profile", "apply"] and "--resume-json" not in command:
                profile_path = Path(command[command.index("--profile") + 1])
                resume_name = f"{profile_path.stem.removesuffix('.local')}-resume.json"
                sentinel_path = Path(isolated_root) / resume_name
                sentinel_path.write_bytes(b"synthetic existing canonical sentinel")
                command.extend([
                    "--resume-json", str(Path(isolated_root) / "canonical-resume.json"),
                ])
            with patch("cli.main.load_settings", return_value=settings), \
                    patch("cli.commands.profile.default_resume_path", return_value=sentinel_path):
                with patch("sys.stdout", new_callable=StringIO) as stdout:
                    code = main(command)
                    if sentinel_path is not None:
                        self.assertEqual(
                            sentinel_path.read_bytes(), b"synthetic existing canonical sentinel",
                        )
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

    def test_init_default_disclosure_is_independent_developer_not_official(self):
        """未传 --disclosure 时采用含项目实现链接的默认披露；自定义披露仍原样保留。"""

        with self._synthetic_root() as root:
            default_path = root / "default.local.json"
            code, output = self._run([
                "profile", "init", "--profile", str(default_path),
            ])
            self.assertEqual(code, 0, output)
            document = json.loads(default_path.read_text(encoding="utf-8"))
            disclosure = document["identity"]["disclosure"]
            self.assertEqual(
                disclosure,
                "我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通。项目实现：https://github.com/bin448482/job-agent",
            )
            self.assertIn("独立开发", disclosure)
            self.assertIn("非 BOSS 直聘官方功能", disclosure)
            self.assertIn("项目实现：https://github.com/bin448482/job-agent", disclosure)
            self.assertNotIn("www.miidea.top", disclosure)
            self.assertIsNone(document.get("new_job_greeting"))

            custom_path = root / "custom.local.json"
            custom_disclosure = "由合成自定义助手代为沟通"
            code, output = self._run([
                "profile", "init", "--profile", str(custom_path),
                "--disclosure", custom_disclosure,
            ])
            self.assertEqual(code, 0, output)
            custom = json.loads(custom_path.read_text(encoding="utf-8"))
            self.assertEqual(custom["identity"]["disclosure"], custom_disclosure)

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
            # 未给 --greeting 时不得继承模板的虚构示例招呼。
            self.assertIsNone(document.get("new_job_greeting"))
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

    def test_confirmed_profile_fact_reaches_hr_decision_request(self):
        """CLI 确认的画像事实进入 HR 请求，待确认事实不进入。"""

        from actions.boss.messages import (
            ConversationView, Message, MessageDirection, MessageType,
        )
        from llm.preflight import load_profile, project_profile
        from workflows.boss.hr_decision import decide_hr_intent

        with self._synthetic_root() as root:
            profile_path = root / "new-user.local.json"
            code, output = self._run([
                "profile", "init", "--profile", str(profile_path),
                "--disclosure", "由合成自定义助手代为沟通。",
            ])
            self.assertEqual(code, 0, output)

            markdown = root / "synthetic-resume.md"
            markdown.write_text(
                "# 合成求职资料\n\n"
                "## 工作经历\n- 示例公司岚桥：维护虚构的星砂订单服务。\n\n"
                "## 项目\n- 示例项目雾灯：将合成任务处理时间缩短到 17 秒。\n",
                encoding="utf-8",
            )
            candidates = root / "synthetic-candidates.json"
            code, output = self._run([
                "profile", "import", "--from", str(markdown),
                "--profile", str(profile_path), "--out", str(candidates),
            ])
            self.assertEqual(code, 0, output)
            entries = json.loads(candidates.read_text(encoding="utf-8"))["entries"]
            self.assertGreaterEqual(len(entries), 2)
            confirmed_id = entries[0]["id"]
            code, output = self._run([
                "profile", "apply", "--candidates", str(candidates),
                "--confirm-ids", confirmed_id, "--profile", str(profile_path),
            ])
            self.assertEqual(code, 0, output)

            loaded = load_profile(profile_path)
            self.assertIsNotNone(loaded.profile, loaded.error_code)
            profile = loaded.profile
            facts_by_id = {fact.id: fact for fact in profile.facts}
            self.assertEqual(facts_by_id[confirmed_id].handling, "answerable")
            pending_ids = {fact.id for fact in profile.facts if fact.id != confirmed_id}
            self.assertTrue(pending_ids)
            self.assertTrue(all(
                facts_by_id[fact_id].handling == "needs_human"
                for fact_id in pending_ids
            ))

            projection = project_profile(profile)
            self.assertEqual([fact.id for fact in projection.facts], [confirmed_id])
            self.assertEqual(projection.facts[0].text, facts_by_id[confirmed_id].text)

            target_key = "synthetic-hr-question"
            target_text = "请简单介绍一下你做过的项目。"
            view = ConversationView(
                ref=None,
                messages=(Message(
                    message_id=target_key,
                    direction=MessageDirection.INBOUND,
                    type=MessageType.TEXT,
                    content=target_text,
                    order=0,
                ),),
                read_scope="current_viewport",
                latest_tail_visible=True,
            )
            captured = {}

            def fake_transport(_url, _headers, body, _timeout):
                """捕获请求 JSON 并返回确定的合成决策结果。"""

                captured["body"] = json.loads(body)
                output = {
                    "intent": "interested",
                    "response_mode": "none",
                    "sub_intents": [],
                    "evidence": [{"message_key": target_key, "quote": target_text}],
                    "reply_text": "",
                    "human_reason": "",
                    "human_reason_codes": [],
                    "used_fact_keys": [],
                    "missing_fact_keys": [],
                }
                envelope = {"choices": [{"message": {"content": json.dumps(output)}}]}
                return 200, json.dumps(envelope).encode("utf-8")

            result = decide_hr_intent(
                view,
                profile,
                Settings(
                    llm_base_url="https://synthetic.invalid/v1",
                    llm_model="synthetic-model",
                    llm_api_key="synthetic-key",
                ),
                disclosure_status="disclosed",
                transport=fake_transport,
            )
            self.assertTrue(result.valid, result.error_code)
            self.assertIn("body", captured)
            request_text = captured["body"]["messages"][1]["content"]
            request_json = request_text.rsplit("\n", 1)[-1]
            request = json.loads(request_json)
            self.assertEqual(request["profile_revision"], profile.source.revision)
            requested_facts = {fact["id"]: fact for fact in request["facts"]}
            self.assertIn(confirmed_id, requested_facts)
            self.assertEqual(requested_facts[confirmed_id]["text"], facts_by_id[confirmed_id].text)
            for fact_id in pending_ids:
                self.assertNotIn(fact_id, requested_facts)
                self.assertNotIn(facts_by_id[fact_id].text, request_text)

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
            code, output = self._run([
                "profile", "init", "--profile", str(profile_path),
                "--greeting", "合成招呼",
            ])
            self.assertEqual(code, 0, output)
            self.assertEqual(
                json.loads(profile_path.read_text(encoding="utf-8"))["new_job_greeting"],
                "合成招呼",
            )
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

        with self._synthetic_root() as root:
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

    def test_apply_preserves_preferences_and_identity_fields(self):
        """profile apply 写回保留顶层 preferences 与身份/披露/招呼/薪资等既有字段。"""

        preferences = {
            "schema_version": 1,
            "role_preferences": {
                "priority": ["example_priority_role"],
                "avoid": ["example_avoid_role"],
                "notes": ["Example placeholder note."],
            },
            "reply_guidance": ["Example placeholder reply preference."],
            "sensitive_topics": ["example_sensitive_topic"],
            "disclosure_note": "Example placeholder disclosure note.",
        }
        with self._synthetic_root() as root:
            profile_path = root / "preferences.local.json"
            code, output = self._run([
                "profile", "init", "--profile", str(profile_path),
                "--greeting", "合成招呼", "--salary-floor-k", "20", "--keeps-contact",
            ])
            self.assertEqual(code, 0, output)
            document = json.loads(profile_path.read_text(encoding="utf-8"))
            document["preferences"] = preferences
            profile_path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
            identity_disclosure = document["identity"]["disclosure"]

            candidates = root / "candidates.json"
            candidates.write_text(json.dumps({
                "schema_version": 1, "revision": 0,
                "entries": [{
                    "id": "new_fact", "section": "other", "topic": "合成",
                    "text": "合成偏好保留条目", "order": 0,
                }],
            }, ensure_ascii=False), encoding="utf-8")
            code, output = self._run([
                "profile", "apply", "--candidates", str(candidates),
                "--confirm-ids", "new_fact", "--profile", str(profile_path),
            ])
            self.assertEqual(code, 0, output)
            written = json.loads(profile_path.read_text(encoding="utf-8"))
            self.assertEqual(written["preferences"], preferences)
            self.assertEqual(written["identity"]["disclosure"], identity_disclosure)
            self.assertEqual(written["new_job_greeting"], "合成招呼")
            self.assertEqual(written["salary_floor_k"], 20)
            self.assertTrue(written["keeps_contact"])
            facts = {fact["id"]: fact for fact in written["facts"]}
            self.assertEqual(facts["new_fact"]["handling"], "answerable")
            self.assertEqual(facts["new_fact"]["source"], "human_confirmed")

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

        with self._synthetic_root() as root:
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

        from tests.test_cli.test_inbox_local import TestInboxSupplement

        helper = TestInboxSupplement()
        with self._synthetic_root() as root:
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

    def _extract_database(self, path):
        """构造仅含一条人工已核验答复与一条模型草稿出站的合成库。"""

        connection = initialized_db(path)
        now = "2026-12-11T10:00:00+08:00"
        later = "2026-12-11T10:01:00+08:00"
        connection.execute(
            "INSERT INTO hr_conversations (conversation_key, platform, contact_name, created_at, updated_at) VALUES ('conv-extract', 'boss', '合成人员', ?, ?)",
            (now, now),
        )
        connection.execute(
            "INSERT INTO operation_records (operation_id, platform, workflow_id, started_at) VALUES ('op-extract', 'boss', 'unread_hr', ?)",
            (now,),
        )
        for key, direction, content, classification, observed in (
            ("q-1", "inbound", "合成问题：经验几年？", None, now),
            ("a-1", "outbound", "我有 5 年相关经验，主要负责后端服务。", "new_outbound_verified", later),
            ("a-2", "outbound", "模型草稿不应抽取 7 年。", "new_outbound_verified", later),
        ):
            connection.execute(
                "INSERT INTO hr_messages (message_key, conversation_key, platform, direction, message_type, content, classification, observed_at) VALUES (?, 'conv-extract', 'boss', ?, 'text', ?, ?, ?)",
                (key, direction, content, classification, observed),
            )
        connection.execute(
            "INSERT INTO workflow_decisions (operation_id, workflow_id, decision_type, subject_type, subject_key, decision_value, action_result, created_at, updated_at) VALUES ('op-extract', 'unread_hr', 'hr_followup_reply', 'message', 'q-1', ?, 'performed', ?, ?)",
            (json.dumps({"state": "sent", "outbound_message_key": "a-1"}), now, now),
        )
        connection.commit()
        connection.close()

    def _run_extract(self, arguments, db_path, fake_request):
        """以合成 LLM 配置与假传输运行 profile extract。"""

        settings = Settings(
            db_path=str(db_path), llm_base_url="https://example.invalid/v1",
            llm_model="synthetic-model", llm_api_key="synthetic-key",
        )
        with patch("cli.main.load_settings", return_value=settings):
            with patch("llm.profile_extract.request_json", side_effect=fake_request):
                with patch("sys.stdout", new_callable=StringIO) as stdout:
                    code = main(["profile", "extract", *arguments])
                    return code, stdout.getvalue()

    def test_extract_human_reply_only_once_and_apply_snapshot(self):
        """仅人工答复被抽取一次；快照含 canonical 条目且可经 apply 确认。"""

        from llm.client import JsonCallResult

        from tests.test_cli.test_inbox_local import TestInboxSupplement

        helper = TestInboxSupplement()
        with self._synthetic_root() as root:
            db_path = root / "extract.sqlite3"
            profile_path = root / "profile.local.json"
            self._extract_database(db_path)
            helper._write_profile(profile_path)
            calls = []

            def fake_request(settings, prompt, payload, **kwargs):
                """返回一条有据候选、一条无据数字与一条重复。"""

                calls.append(payload)
                return JsonCallResult(value={
                    "schema_version": 1, "revision": 0,
                    "entries": [
                        {"id": "cand_1", "section": "experience", "topic": "合成经验", "text": "我有 5 年相关经验，主要负责后端服务", "kind": "fact", "order": 0},
                        {"id": "cand_2", "section": "experience", "topic": "合成经验", "text": "我有 9 年相关经验", "kind": "fact", "order": 1},
                        {"id": "cand_3", "section": "experience", "topic": "合成经验", "text": "我有 5 年相关经验，主要负责后端服务", "kind": "fact", "order": 2},
                    ],
                })

            out, ledger = root / "candidates.json", root / "ledger.json"
            args = [
                "--db", str(db_path), "--profile", str(profile_path),
                "--out", str(out), "--ledger", str(ledger),
            ]
            code, output = self._run_extract(args, db_path, fake_request)
            self.assertEqual(code, 0, output)
            payload = json.loads(output)
            self.assertEqual(payload["counts"]["sources"], 1)
            self.assertEqual(payload["counts"]["added"], 1)
            self.assertEqual(payload["counts"]["filtered"], 2)
            self.assertEqual(payload["counts"]["queued"], 1)
            self.assertEqual(len(calls), 1)
            self.assertIn("5 年", calls[0].answer)
            self.assertNotIn("7 年", calls[0].answer)
            snapshot = json.loads(out.read_text(encoding="utf-8"))
            ids = [entry["id"] for entry in snapshot["entries"]]
            self.assertIn("known_fact", ids)
            ext_id = next(entry_id for entry_id in ids if entry_id.startswith("ext_"))

            code, output = self._run_extract(args, db_path, fake_request)
            self.assertEqual(code, 0, output)
            self.assertEqual(json.loads(output)["counts"]["sources"], 0)
            self.assertEqual(len(calls), 1)

            code, output = self._run([
                "profile", "apply", "--candidates", str(out),
                "--confirm-ids", f"known_fact,{ext_id}",
                "--profile", str(profile_path),
            ])
            self.assertEqual(code, 0, output)
            facts = {
                fact["id"]: fact
                for fact in json.loads(profile_path.read_text(encoding="utf-8"))["facts"]
            }
            self.assertEqual(facts["known_fact"]["handling"], "answerable")
            self.assertEqual(facts[ext_id]["handling"], "answerable")

    def test_extract_error_does_not_mark_ledger(self):
        """模型错误时已核验答复不标记台账，下次可重试。"""

        from llm.client import JsonCallResult

        from tests.test_cli.test_inbox_local import TestInboxSupplement

        helper = TestInboxSupplement()
        with self._synthetic_root() as root:
            db_path = root / "extract.sqlite3"
            profile_path = root / "profile.local.json"
            self._extract_database(db_path)
            helper._write_profile(profile_path)
            out, ledger = root / "candidates.json", root / "ledger.json"
            code, output = self._run_extract([
                "--db", str(db_path), "--profile", str(profile_path),
                "--out", str(out), "--ledger", str(ledger),
            ], db_path, lambda *a, **k: JsonCallResult(error_code="llm_timeout"))
            self.assertEqual(code, 1)
            payload = json.loads(output)
            self.assertEqual(payload["status"], "partial")
            self.assertEqual(payload["counts"]["errors"], 1)
            self.assertNotIn("a-1", json.loads(ledger.read_text(encoding="utf-8"))["sources"])

    def test_unread_batch_reports_pending_hint(self):
        """未读批次把 pending_fact_questions 透传到 JSON 并在 stderr 给出提示。"""

        with tempfile.TemporaryDirectory(dir=Path.cwd() / "data") as directory:
            root = Path(directory)
            db_path = root / "batch.sqlite3"
            default_db = root / "default.sqlite3"
            connection = initialized_db(db_path)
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
                    "--max-seconds", "60", "--db", str(db_path),
                ])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(stdout.getvalue())["pending_fact_questions"], 2)
            self.assertIn("profile pending", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
