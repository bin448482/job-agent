"""Inbox 本地 supplement、按待办关闭与审核项命令单元测试。"""

import json
import tempfile
import unittest
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from cli.main import main
from config.settings import Settings
from database.models import OperationRecord, WorkflowDecision
from database.queries import insert_model, insert_operation, open_db, transaction
from tests.support.database import initialized_db


class TestInboxSupplement(unittest.TestCase):
    """Inbox supplement CLI remains local and persists only confirmed synthetic facts."""

    def _profile(self) -> dict:
        """Return a synthetic profile fixture with one already answerable fact."""
        return {
            "schema_version": 1,
            "source": {"kind": "fact_list_markdown", "revision": 3},
            "identity": {"disclosure": "合成测试", "first_reply_order": "answer_then_disclose"},
            "keeps_contact": False,
            "facts": [{
                "id": "known_fact", "topic": "已有事实", "text": "合成可答事实",
                "handling": "answerable", "kind": "fact",
                "source": None, "verified_at": None,
                "source_revision": 3, "section": "experience", "order": 0,
            }],
        }

    def _database(self, path: Path, *, two: bool = False, missing_keys: list[str] | None = None) -> None:
        """Create a synthetic seven-table database with pending Inbox followups."""
        connection = initialized_db(path)
        key_sets = (
            (missing_keys,)
            if missing_keys is not None
            else (
                (["years_experience", "known_fact", "custom_metric"], ["custom_metric"])
                if two else (["years_experience", "known_fact", "custom_metric"],)
            )
        )
        for index, keys in enumerate(key_sets):
            key = f"conv-{index}"
            operation = f"op-{index}"
            message = f"message-{index}"
            now = f"2026-12-10T10:0{index}:00+08:00"
            connection.execute(
                "INSERT INTO hr_conversations (conversation_key, platform, contact_name, created_at, updated_at) VALUES (?, 'boss', ?, ?, ?)",
                (key, f"合成人员{index}", now, now),
            )
            connection.execute(
                "INSERT INTO hr_messages (message_key, conversation_key, platform, direction, message_type, content, observed_at) VALUES (?, ?, 'boss', 'inbound', 'text', '合成聊天正文不可输出', ?)",
                (message, key, now),
            )
            connection.execute(
                "INSERT INTO operation_records (operation_id, platform, workflow_id, started_at) VALUES (?, 'boss', 'unread_hr', ?)",
                (operation, now),
            )
            connection.execute(
                "INSERT INTO workflow_decisions (operation_id, workflow_id, decision_type, subject_type, subject_key, decision_value, action_result, created_at, updated_at) VALUES (?, 'unread_hr', 'hr_followup', 'message', ?, ?, 'pending', ?, ?)",
                (operation, message, json.dumps({"missing_fact_keys": keys}), now, now),
            )
        connection.commit()
        connection.close()

    def _run(self, arguments: list[str], db_path: Path) -> tuple[int, str]:
        """Run the public CLI against a synthetic configured database."""
        with patch("cli.main.load_settings", return_value=Settings(db_path=str(db_path))):
            with patch("sys.stdout", new_callable=StringIO) as stdout:
                code = main(["inbox", "supplement", *arguments])
                return code, stdout.getvalue()

    def _write_profile(self, path: Path) -> None:
        """Write the synthetic local profile fixture."""
        path.write_text(json.dumps(self._profile(), ensure_ascii=False), encoding="utf-8")

    def _rich_profile(self) -> dict:
        """Return a synthetic profile covering answerable, pending, internal and pointer facts."""
        return {
            "schema_version": 1,
            "source": {"kind": "fact_list_markdown", "revision": 5},
            "identity": {"disclosure": "合成测试", "first_reply_order": "answer_then_disclose"},
            "keeps_contact": False,
            "new_job_greeting": "合成招呼",
            "salary_floor_k": 20,
            "facts": [
                {
                    "id": "old_answer", "topic": "旧可答", "text": "合成旧可答事实",
                    "handling": "answerable", "source": "human_confirmed",
                    "verified_at": "2026-12-01T09:00:00+08:00",
                    "source_revision": 4, "section": "experience", "order": 1, "kind": "fact",
                },
                {
                    "id": "old_transfer", "topic": "旧可迁移", "text": "合成旧可迁移事实",
                    "handling": "answerable", "source": "human_confirmed",
                    "verified_at": "2026-12-02T09:00:00+08:00",
                    "source_revision": 5, "section": "skill", "order": 0, "kind": "transfer",
                },
                {
                    "id": "pending_human", "topic": "待人工确认", "text": "合成待人工事实",
                    "handling": "needs_human", "kind": "fact",
                    "source": None, "verified_at": None,
                    "source_revision": 5, "section": "other", "order": 2,
                },
                {
                    "id": "internal_note", "topic": "内部备注", "text": "合成内部事实",
                    "handling": "internal_only", "kind": "fact",
                    "source": None, "verified_at": None,
                    "source_revision": 5, "section": "other", "order": 3,
                },
                {
                    "id": "resume_pointer", "topic": "简历指针", "text": "详见附件中的合成经历",
                    "handling": "answerable", "kind": "fact", "source": "human_confirmed",
                    "verified_at": "2026-12-03T09:00:00+08:00",
                    "source_revision": 4, "section": "experience", "order": 4,
                },
            ],
        }

    def _write_answers(self, path: Path, answers: list[dict]) -> None:
        """Write a synthetic supplement answers document."""
        path.write_text(json.dumps({"answers": answers}, ensure_ascii=False), encoding="utf-8")

    def test_supplement_preserves_unmodified_facts_when_adding_confirmed_answer(self):
        """Only answered facts change; old answerable/needs_human/internal_only/pointer stay intact."""
        (Path.cwd() / "data").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=Path.cwd() / "data") as directory:
            root = Path(directory)
            db_path, profile_path = root / "synthetic.sqlite3", root / "profile.local.json"
            self._database(db_path, missing_keys=["interview_availability"])
            profile_path.write_text(json.dumps(self._rich_profile(), ensure_ascii=False), encoding="utf-8")
            before = {
                fact["id"]: fact
                for fact in json.loads(profile_path.read_text(encoding="utf-8"))["facts"]
            }
            answers_path = root / "answers.json"
            self._write_answers(answers_path, [{
                "fact_id": "interview_availability", "text": "合成可面试时段为工作日晚上",
                "confirmed": True,
            }])
            code, result = self._run([
                "--profile", str(profile_path), "--answers-file", str(answers_path),
                "--resume-json", str(root / "resume.json"),
            ], db_path)
            self.assertEqual(code, 0, result)
            payload = json.loads(result)
            self.assertEqual(payload["handling"], {"interview_availability": "answerable"})
            self.assertEqual(payload["counts"], {"applied": 1, "confirmed": 1})
            updated = json.loads(profile_path.read_text(encoding="utf-8"))
            self.assertEqual(updated["source"]["revision"], 6)
            self.assertEqual(updated["new_job_greeting"], "合成招呼")
            self.assertEqual(updated["salary_floor_k"], 20)
            facts = {fact["id"]: fact for fact in updated["facts"]}
            for fact_id, original in before.items():
                self.assertEqual(facts[fact_id], original, fact_id)
            self.assertEqual(facts["interview_availability"]["handling"], "answerable")
            self.assertEqual(facts["interview_availability"]["source"], "human_confirmed")
            self.assertTrue(facts["interview_availability"]["verified_at"])
            self.assertEqual(facts["interview_availability"]["source_revision"], 6)
            self.assertEqual(
                sorted(fact["handling"] for fact in updated["facts"]),
                ["answerable", "answerable", "answerable", "answerable", "internal_only", "needs_human"],
            )
            canonical = json.loads((root / "resume.json").read_text(encoding="utf-8"))
            self.assertEqual(canonical["revision"], 6)
            self.assertEqual(
                [entry["id"] for entry in canonical["entries"]],
                ["old_answer", "old_transfer", "interview_availability"],
            )

    def test_supplement_mixed_answers_keep_confirmation_state(self):
        """Multiple new answers persist true as answerable, false as needs_human and preserve old facts."""
        (Path.cwd() / "data").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=Path.cwd() / "data") as directory:
            root = Path(directory)
            db_path, profile_path = root / "synthetic.sqlite3", root / "profile.local.json"
            self._database(db_path, missing_keys=[
                "years_experience", "salary_expectation", "interview_availability",
            ])
            profile_path.write_text(json.dumps(self._rich_profile(), ensure_ascii=False), encoding="utf-8")
            before = {
                fact["id"]: fact
                for fact in json.loads(profile_path.read_text(encoding="utf-8"))["facts"]
            }
            answers_path = root / "answers.json"
            self._write_answers(answers_path, [
                {"fact_id": "years_experience", "text": "合成五年经验", "confirmed": True},
                {"fact_id": "salary_expectation", "text": "合成期望薪资", "confirmed": False},
                {"fact_id": "interview_availability", "text": "合成可面试时段", "confirmed": True},
            ])
            code, result = self._run([
                "--profile", str(profile_path), "--answers-file", str(answers_path),
                "--resume-json", str(root / "resume.json"),
            ], db_path)
            self.assertEqual(code, 0, result)
            payload = json.loads(result)
            self.assertEqual(payload["handling"], {
                "years_experience": "answerable",
                "salary_expectation": "needs_human",
                "interview_availability": "answerable",
            })
            self.assertEqual(payload["counts"], {"applied": 3, "confirmed": 2})
            updated = json.loads(profile_path.read_text(encoding="utf-8"))
            self.assertEqual(updated["source"]["revision"], 6)
            facts = {fact["id"]: fact for fact in updated["facts"]}
            for fact_id, original in before.items():
                self.assertEqual(facts[fact_id], original, fact_id)
            self.assertEqual(facts["years_experience"]["handling"], "answerable")
            self.assertEqual(facts["years_experience"]["source"], "human_confirmed")
            self.assertTrue(facts["years_experience"]["verified_at"])
            self.assertEqual(facts["interview_availability"]["handling"], "answerable")
            self.assertEqual(facts["salary_expectation"]["handling"], "needs_human")
            self.assertIsNone(facts["salary_expectation"].get("source"))
            self.assertIsNone(facts["salary_expectation"].get("verified_at"))
            self.assertEqual(facts["salary_expectation"]["source_revision"], 6)

    def test_supplement_empty_existing_answerable_and_unconfirmed_answer(self):
        """Profiles without existing answerable facts add answers without resurrecting old states."""
        (Path.cwd() / "data").mkdir(exist_ok=True)
        base = self._rich_profile()
        non_answerable = [
            fact for fact in base["facts"] if fact["handling"] != "answerable"
        ]
        for label, facts in (("empty", []), ("non_answerable", non_answerable)):
            with self.subTest(label=label), tempfile.TemporaryDirectory(dir=Path.cwd() / "data") as directory:
                root = Path(directory)
                db_path, profile_path = root / "synthetic.sqlite3", root / "profile.local.json"
                self._database(db_path, missing_keys=["years_experience", "salary_expectation"])
                document = {**base, "facts": facts}
                profile_path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
                before = {fact["id"]: fact for fact in facts}
                answers_path = root / "answers.json"
                self._write_answers(answers_path, [
                    {"fact_id": "years_experience", "text": "合成五年经验", "confirmed": True},
                    {"fact_id": "salary_expectation", "text": "合成期望薪资", "confirmed": False},
                ])
                code, result = self._run([
                    "--profile", str(profile_path), "--answers-file", str(answers_path),
                    "--resume-json", str(root / "resume.json"),
                ], db_path)
                self.assertEqual(code, 0, result)
                payload = json.loads(result)
                self.assertEqual(payload["handling"], {
                    "years_experience": "answerable", "salary_expectation": "needs_human",
                })
                self.assertEqual(payload["counts"], {"applied": 2, "confirmed": 1})
                updated = json.loads(profile_path.read_text(encoding="utf-8"))
                self.assertEqual(updated["source"]["revision"], 6)
                facts_by_id = {fact["id"]: fact for fact in updated["facts"]}
                self.assertEqual(len(updated["facts"]), len(facts) + 2)
                for fact_id, original in before.items():
                    self.assertEqual(facts_by_id[fact_id], original, fact_id)
                self.assertEqual(facts_by_id["years_experience"]["handling"], "answerable")
                self.assertEqual(facts_by_id["years_experience"]["source"], "human_confirmed")
                self.assertTrue(facts_by_id["years_experience"]["verified_at"])
                self.assertEqual(facts_by_id["salary_expectation"]["handling"], "needs_human")
                self.assertIsNone(facts_by_id["salary_expectation"].get("source"))
                self.assertIsNone(facts_by_id["salary_expectation"].get("verified_at"))

    def test_exports_all_and_exact_item_questions_without_device_or_llm(self):
        """Bulk and targeted exports use the question helper without touching devices or models."""
        (Path.cwd() / "data").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=Path.cwd() / "data") as directory:
            root = Path(directory)
            db_path, profile_path = root / "synthetic.sqlite3", root / "profile.local.json"
            self._database(db_path, two=True)
            self._write_profile(profile_path)
            original_mtime = db_path.stat().st_mtime_ns
            connection = open_db(db_path, initialize=False, create=False)
            original_counts = tuple(connection.execute(
                f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("operation_records", "workflow_decisions", "hr_messages")
            )
            connection.close()
            profile_path.write_text("{bad profile", encoding="utf-8")
            code, invalid = self._run(["--profile", str(profile_path), "--format", "json"], db_path)
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(invalid)["reason"], "profile_invalid")
            self._write_profile(profile_path)
            with patch("actions.device.AndroidAdbDevice", side_effect=AssertionError("device constructed")), patch(
                "llm.preflight.check_llm_preflight", side_effect=AssertionError("preflight called"),
            ):
                code, output = self._run(["--profile", str(profile_path), "--format", "json"], db_path)
                self.assertEqual(code, 0)
                payload = json.loads(output)
                self.assertEqual(payload["counts"], {"items": 2, "questions": 3})
                questions = [q for item in payload["items"] for q in item["questions"]]
                by_fact = {question["fact_id"]: question for question in questions}
                self.assertIn("起止时间", by_fact["years_experience"]["question"])
                self.assertEqual(by_fact["custom_metric"]["section"], "other")
                self.assertNotIn("known_fact", by_fact)
                self.assertNotIn("合成聊天正文", output)
                code, targeted = self._run(["--profile", str(profile_path), "--item", "conv-1", "--format", "json"], db_path)
                self.assertEqual(code, 0)
                self.assertEqual(json.loads(targeted)["counts"], {"items": 1, "questions": 1})
                code, missing = self._run(["--profile", str(profile_path), "--item", "missing", "--format", "json"], db_path)
                self.assertEqual(code, 1)
                self.assertEqual(json.loads(missing)["reason"], "inbox_item_not_found")
            self.assertEqual(db_path.stat().st_mtime_ns, original_mtime)
            connection = open_db(db_path, initialize=False, create=False)
            current_counts = tuple(connection.execute(
                f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("operation_records", "workflow_decisions", "hr_messages")
            )
            connection.close()
            self.assertEqual(current_counts, original_counts)

    def test_empty_and_answer_write_handling_and_unknown_key(self):
        """Empty exports complete; confirmed and unconfirmed answers preserve handling rules."""
        (Path.cwd() / "data").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=Path.cwd() / "data") as directory:
            root = Path(directory)
            db_path, profile_path = root / "synthetic.sqlite3", root / "profile.local.json"
            self._database(db_path)
            self._write_profile(profile_path)
            connection = open_db(db_path, initialize=False, create=False)
            connection.execute("UPDATE workflow_decisions SET action_result='dismissed'")
            connection.commit()
            connection.close()
            code, empty = self._run(["--profile", str(profile_path), "--format", "json"], db_path)
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(empty)["counts"], {"items": 0, "questions": 0})
            connection = open_db(db_path, initialize=False, create=False)
            connection.execute("UPDATE workflow_decisions SET action_result='pending'")
            connection.commit()
            connection.close()
            original = profile_path.read_bytes()
            original_facts = {
                fact["id"]: fact
                for fact in json.loads(original.decode("utf-8"))["facts"]
            }
            answers_path = root / "answers.json"
            answers_path.write_text(json.dumps({"answers": [
                {"fact_id": "years_experience", "text": "合成经验五年", "confirmed": True},
                {"fact_id": "custom_metric", "text": "合成指标", "confirmed": False},
            ]}, ensure_ascii=False), encoding="utf-8")
            code, result = self._run([
                "--profile", str(profile_path), "--answers-file", str(answers_path),
                "--resume-json", str(root / "resume.json"),
            ], db_path)
            self.assertEqual(code, 0)
            payload = json.loads(result)
            self.assertEqual(payload["handling"], {"years_experience": "answerable", "custom_metric": "needs_human"})
            updated = json.loads(profile_path.read_text(encoding="utf-8"))
            facts = {fact["id"]: fact for fact in updated["facts"]}
            self.assertEqual(facts["known_fact"], original_facts["known_fact"])
            self.assertEqual(facts["years_experience"]["source"], "human_confirmed")
            self.assertEqual(facts["custom_metric"]["handling"], "needs_human")
            self.assertEqual(updated["source"]["revision"], 4)
            resume = root / "resume.json"
            self.assertTrue(resume.exists())
            self.assertEqual(json.loads(resume.read_text(encoding="utf-8"))["revision"], 4)
            after = profile_path.read_bytes()
            answers_path.write_text(json.dumps({"answers": [{"fact_id": "not_allowed", "text": "x", "confirmed": True}]}), encoding="utf-8")
            code, unknown = self._run([
                "--profile", str(profile_path), "--answers-file", str(answers_path),
                "--resume-json", str(root / "resume.json"),
            ], db_path)
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(unknown)["reason"], "supplement_answer_unknown_fact")
            self.assertEqual(profile_path.read_bytes(), after)
            self.assertNotEqual(original, after)
            answers_path.write_text(json.dumps({"answers": [
                {"fact_id": "custom_metric", "text": "回滚测试", "confirmed": True},
            ]}, ensure_ascii=False), encoding="utf-8")
            bad_resume_path = root / "resume-target-directory"
            bad_resume_path.mkdir()
            code, failed_write = self._run([
                "--profile", str(profile_path), "--answers-file", str(answers_path),
                "--resume-json", str(bad_resume_path),
            ], db_path)
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(failed_write)["reason"], "profile_write_failed")
            self.assertEqual(profile_path.read_bytes(), after)

            illegal_documents = (
                {"answers": {}},
                {"answers": [{"text": "缺少事实键", "confirmed": True}]},
                {"answers": [{"fact_id": "custom_metric", "text": "非法确认值", "confirmed": "yes"}]},
                {"answers": [
                    {"fact_id": "custom_metric", "text": "重复一", "confirmed": True},
                    {"fact_id": "custom_metric", "text": "重复二", "confirmed": True},
                ]},
                {"answers": [{"fact_id": "custom_metric", "text": "", "confirmed": True}]},
            )
            for document in illegal_documents:
                answers_path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
                code, invalid = self._run([
                    "--profile", str(profile_path), "--answers-file", str(answers_path),
                    "--resume-json", str(root / "resume.json"),
                ], db_path)
                self.assertEqual(code, 2, document)
                self.assertEqual(json.loads(invalid)["reason"], "supplement_answers_invalid")
                self.assertEqual(profile_path.read_bytes(), after)

            answers_path.write_text(json.dumps({"answers": [
                {"fact_id": "custom_metric", "text": "权限失败测试", "confirmed": True},
            ]}, ensure_ascii=False), encoding="utf-8")
            with patch("cli.commands._profile_store.shutil.copyfile",
                       side_effect=PermissionError("synthetic permission failure")):
                code, failed_permission = self._run([
                    "--profile", str(profile_path), "--answers-file", str(answers_path),
                    "--resume-json", str(root / "resume.json"),
                ], db_path)
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(failed_permission)["reason"], "profile_write_failed")
            self.assertEqual(profile_path.read_bytes(), after)


class TestInboxDismissByFollowupId(unittest.TestCase):
    """Inbox dismiss 可按待办主键精确关闭同会话中的单条待办。"""

    def _database(self, path: Path) -> tuple[int, int]:
        """建立同一入站消息上的两条 pending 待办，返回两条待办主键。"""
        connection = initialized_db(path)
        now = "2026-12-11T10:00:00+08:00"
        connection.execute(
            "INSERT INTO hr_conversations (conversation_key, platform, contact_name, created_at, updated_at) VALUES ('conv-1', 'boss', '合成人员', ?, ?)",
            (now, now))
        connection.execute(
            "INSERT INTO hr_messages (message_key, conversation_key, platform, direction, message_type, content, observed_at) VALUES ('message-1', 'conv-1', 'boss', 'inbound', 'text', '合成聊天正文不可输出', ?)",
            (now,))
        connection.execute(
            "INSERT INTO operation_records (operation_id, platform, workflow_id, started_at) VALUES ('op-1', 'boss', 'unread_hr', ?)",
            (now,))
        first = connection.execute(
            "INSERT INTO workflow_decisions (operation_id, workflow_id, decision_type, subject_type, subject_key, decision_value, action_result, created_at, updated_at) VALUES ('op-1', 'unread_hr', 'hr_followup', 'message', 'message-1', ?, 'pending', ?, ?)",
            (json.dumps({"version": 1, "state": "pending", "reason_codes": ["attachment_action_requires_todo"]}), now, now)).lastrowid
        second = connection.execute(
            "INSERT INTO workflow_decisions (operation_id, workflow_id, decision_type, subject_type, subject_key, decision_value, action_result, created_at, updated_at) VALUES ('op-1', 'unread_hr', 'hr_followup', 'message', 'message-1', ?, 'pending', ?, ?)",
            (json.dumps({"version": 1, "state": "pending", "reason_codes": ["unknown_action"], "unknown_action_type": "unread_wechat_entry"}), now, now)).lastrowid
        connection.commit()
        connection.close()
        return int(first), int(second)

    def _state(self, path: Path) -> dict[int, str]:
        """读取两条待办当前状态，不含正文。"""
        connection = open_db(path, initialize=False, create=False)
        rows = {int(row[0]): str(row[1]) for row in connection.execute(
            "SELECT id, action_result FROM workflow_decisions WHERE decision_type='hr_followup'")}
        connection.close()
        return rows

    def test_dismiss_followup_id_closes_only_that_followup(self):
        """指定 followup_id 只关闭目标待办，同会话另一条仍保持 pending。"""

        (Path.cwd() / "data").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=Path.cwd() / "data") as directory:
            db_path = Path(directory) / "synthetic.sqlite3"
            first, second = self._database(db_path)
            with patch("cli.main.load_settings", return_value=Settings(db_path=str(db_path))):
                with patch("sys.stdout", new_callable=StringIO) as stdout:
                    code = main([
                        "inbox", "dismiss", "--followup-id", str(first),
                        "--reason", "附件待办核对关闭",
                    ])
            self.assertEqual(code, 0)
            payload = json.loads(stdout.getvalue())
            self.assertEqual(payload["followup_id"], first)
            self.assertEqual(payload["counts"], {"selected": 1, "dismissed": 1})
            self.assertEqual(self._state(db_path), {first: "dismissed", second: "pending"})

            with patch("cli.main.load_settings", return_value=Settings(db_path=str(db_path))):
                with patch("sys.stdout", new_callable=StringIO) as stdout:
                    code = main(["inbox", "dismiss", "--followup-id", str(first), "--note", "重复关闭"])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(stdout.getvalue())["reason"], "inbox_followup_unavailable")
            self.assertEqual(self._state(db_path), {first: "dismissed", second: "pending"})

    def test_dismiss_requires_exactly_one_target(self):
        """item 与 followup_id 同时给出或都不给出时按参数错误拒绝。"""

        (Path.cwd() / "data").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=Path.cwd() / "data") as directory:
            db_path = Path(directory) / "synthetic.sqlite3"
            first, _second = self._database(db_path)
            for arguments in (
                ["inbox", "dismiss", "conv-1", "--followup-id", str(first), "--note", "歧义"],
                ["inbox", "dismiss", "--note", "缺少目标"],
            ):
                with self.subTest(arguments=arguments), patch(
                    "cli.main.load_settings", return_value=Settings(db_path=str(db_path))), patch(
                    "sys.stdout", new_callable=StringIO) as stdout:
                    code = main(arguments)
                self.assertEqual(code, 2)
                self.assertEqual(
                    json.loads(stdout.getvalue())["reason"], "inbox_dismiss_target_invalid")


class TestInboxReviewItems(unittest.TestCase):
    """持久 unread_review 审核项在 inbox list/show/dismiss 中的可见与幂等关闭。"""

    def _database(self, path: Path) -> int:
        """建立一条 pending 审核项，返回决策主键。"""

        connection = initialized_db(path)
        now = "2026-12-22T10:00:00+08:00"
        with transaction(connection):
            insert_operation(connection, OperationRecord(
                operation_id="op-review", platform="boss", workflow_id="auto_supervisor",
                started_at=now,
            ))
            decision_id = int(insert_model(connection, WorkflowDecision(
                operation_id="op-review", workflow_id="auto_supervisor",
                decision_type="unread_review", subject_type="operation",
                subject_key="unread-review:synthetic-auto-hash",
                decision_value=json.dumps({
                    "version": 1, "state": "pending", "kind": "retry_exhausted",
                    "category": "A", "reason": "list_coverage_unproven",
                    "created_at": now,
                }),
                action_result="pending", authorized=True,
                created_at=now, updated_at=now,
            )))
        connection.close()
        return decision_id

    def test_list_show_and_dismiss_review_item(self) -> None:
        """审核项可在 --needs-review 与 show 查看，dismiss 后保留审计且不可重复关闭。"""

        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "review.sqlite3"
            decision_id = self._database(db_path)
            item_id = f"review:{decision_id}"
            settings = Settings(db_path=str(db_path))
            with patch("cli.main.load_settings", return_value=settings):
                with patch("sys.stdout", new_callable=StringIO) as stdout:
                    code = main(["inbox", "list", "--needs-review", "--format", "json"])
                listed = json.loads(stdout.getvalue())
                with patch("sys.stdout", new_callable=StringIO) as stdout:
                    show_code = main(["inbox", "show", item_id, "--format", "json"])
                shown = json.loads(stdout.getvalue())
            self.assertEqual(code, 0)
            self.assertEqual(show_code, 0)
            self.assertEqual([row["item_id"] for row in listed["items"]], [item_id])
            self.assertEqual(listed["items"][0]["status"], "needs_review")
            self.assertIsNone(listed["items"][0]["contact_name"])
            self.assertFalse(shown["contains_chat_body"])
            self.assertEqual(shown["item"]["context"], [])

            with patch("cli.main.load_settings", return_value=settings):
                with patch("sys.stdout", new_callable=StringIO) as stdout:
                    dismiss_code = main([
                        "inbox", "dismiss", item_id, "--note", "用户已确认关闭",
                    ])
                dismissed = json.loads(stdout.getvalue())
                with patch("sys.stdout", new_callable=StringIO) as stdout:
                    repeat_code = main([
                        "inbox", "dismiss", item_id, "--note", "重复关闭",
                    ])
                repeated = json.loads(stdout.getvalue())
            self.assertEqual(dismiss_code, 0)
            self.assertEqual(dismissed["status"], "completed")
            self.assertEqual(dismissed["review_decision_id"], decision_id)
            self.assertEqual(dismissed["counts"], {"selected": 1, "dismissed": 1})
            self.assertEqual(repeat_code, 1)
            self.assertEqual(repeated["reason"], "inbox_item_not_found")

            connection = open_db(db_path, initialize=False, create=False)
            try:
                row = connection.execute(
                    "SELECT action_result, decision_value FROM workflow_decisions"
                    " WHERE id = ?", (decision_id,),
                ).fetchone()
            finally:
                connection.close()
            self.assertEqual(row["action_result"], "dismissed")
            value = json.loads(row["decision_value"])
            self.assertEqual(value["resolution"], "dismissed")
            self.assertEqual(value["audit"]["note"], "用户已确认关闭")
