"""验证画像简历字段、薪资决策与事实 grounding 合同。"""

import json
import re
import unittest
from pydantic import ValidationError
from actions.boss.messages import (
    ConversationRef,
    ConversationView,
    Message,
    MessageDirection,
    MessageType,
)
from config.settings import Settings
from llm.preflight import project_profile
from llm.schemas import Profile, ProfileFact, ProfileIdentity, ProfileSource
from workflows.boss.hr_decision import (
    _BELOW_FLOOR_REFUSAL,
    _ROLE_MISMATCH_REFUSAL,
    _SALARY_ACK_REPLY,
    _SALARY_DEFER_REPLY,
    decide_hr_intent,
)
from tests.test_workflows.workflow_test_helpers import (
    DEFAULT_DISCLOSURE_TEXT,
)


class ProfileResumeFieldsTests(unittest.TestCase):
    """验证本地简历展示字段兼容旧画像且不改变模型事实投影。"""

    def _profile(self, facts=None, **fact_fields) -> Profile:
        """用合成事实及可选字段构造画像，供合同和投影回归使用。"""

        return Profile(
            schema_version=1,
            source=ProfileSource(kind="fact_list_markdown", revision=1),
            identity=ProfileIdentity(
                disclosure=DEFAULT_DISCLOSURE_TEXT,
                first_reply_order="answer_then_disclose",
            ),
            keeps_contact=False,
            facts=facts if facts is not None else [{
                "id": "sample_skill", "topic": "示例技能",
                "text": "虚构示例：后端开发", "handling": "answerable",
                "source_revision": 1, **fact_fields,
            }],
        )

    def test_legacy_facts_accept_missing_resume_fields(self):
        """旧画像不提供简历展示字段时仍有效，并使用空值默认值。"""

        fact = self._profile().facts[0]

        self.assertIsNone(fact.section)
        self.assertIsNone(fact.order)

    def test_resume_fields_preserve_valid_values(self):
        """七种板块及非负顺序值被接受，并原样保存在序列化结果中。"""

        for order, section in enumerate((
            "summary", "education", "experience", "project", "skill", "award", "other",
        )):
            with self.subTest(section=section, order=order):
                fact = self._profile(section=section, order=order).model_dump()["facts"][0]
                self.assertEqual(fact["section"], section)
                self.assertEqual(fact["order"], order)

    def test_resume_fields_reject_invalid_values(self):
        """未知板块、负数顺序及布尔顺序均在严格合同边界被拒绝。"""

        for fields in ({"section": "hobbies"}, {"order": -1}, {"order": True}):
            with self.subTest(fields=fields):
                with self.assertRaises(ValidationError):
                    self._profile(**fields)

    def test_resume_fields_do_not_change_projection_or_omissions(self):
        """分组和逆序展示值不改变事实顺序、字段、权限过滤或重复遗漏键。"""

        direct = self._profile().model_dump(exclude_none=True)["facts"][0]
        facts = [
            direct,
            {**direct, "id": "sample_transfer", "text": "虚构示例：同类经验可迁移",
             "kind": "transfer"},
            {**direct, "id": "sample_duplicate"},
            {**direct, "id": "sample_internal", "text": "虚构示例：内部备注",
             "handling": "internal_only"},
        ]
        baseline = project_profile(self._profile(facts))
        decorated = project_profile(self._profile([
            {**fact, "section": "skill" if index % 2 else "summary", "order": 9 - index}
            for index, fact in enumerate(facts)
        ]))

        self.assertEqual(
            [(fact.id, fact.topic, fact.text, fact.kind, fact.source_revision)
             for fact in decorated.facts],
            [(fact.id, fact.topic, fact.text, fact.kind, fact.source_revision)
             for fact in baseline.facts],
        )
        self.assertEqual([fact.id for fact in decorated.facts],
                         ["sample_skill", "sample_transfer"])
        self.assertEqual(decorated.omitted_fact_keys, baseline.omitted_fact_keys)
        self.assertEqual(decorated.omitted_fact_keys, ("sample_duplicate",))
        self.assertTrue(all(set(fact.model_dump()) == {
            "id", "topic", "text", "kind", "source_revision",
        } for fact in decorated.facts))

    def test_experience_section_does_not_project_resume_pointer(self):
        """即使标为经历，简历指针仍被过滤且不计入上限遗漏键。"""

        projection = project_profile(self._profile(
            text="以简历为准", section="experience", order=0,
        ))

        self.assertEqual(projection.facts, ())
        self.assertEqual(projection.omitted_fact_keys, ())

    def test_resume_fields_preserve_contact_data_rejection(self):
        """展示字段不绕过合成邮箱正文或联系方式事实键的既有禁令。"""

        for fields in ({"text": "synthetic@example.invalid"}, {"id": "email"}):
            with self.subTest(fields=fields):
                with self.assertRaisesRegex(ValidationError, "profile_contact_data_forbidden"):
                    self._profile(section="other", order=0, **fields)


class SalaryDecisionTests(unittest.TestCase):
    """覆盖薪资话题的三类情形、数字披露边界和低于底线婉拒。"""

    DISCLOSURE = DEFAULT_DISCLOSURE_TEXT
    DEFERRAL_REPLY = "目前还在了解阶段，薪资等进入正式流程后再沟通"

    def _profile(self, floor: int | None = None) -> Profile:
        """构造不含个人事实、可带可选本机薪资底线的合成画像。"""

        return Profile(
            schema_version=1,
            source=ProfileSource(kind="fact_list_markdown", revision=0),
            identity=ProfileIdentity(
                disclosure=self.DISCLOSURE,
                first_reply_order="answer_then_disclose",
            ),
            keeps_contact=False,
            salary_floor_k=floor,
            facts=[],
        )

    def _settings(self) -> Settings:
        """构造带合成模型配置的设置。"""

        return Settings(
            llm_base_url="http://synthetic.test/v1",
            llm_model="synthetic-model",
            llm_api_key="synthetic-key",
        )

    def _view(self, *rows: tuple[str, MessageDirection, str]) -> ConversationView:
        """把合成消息按给定顺序包装成会话视口。"""

        messages = tuple(
            Message(
                message_id=key,
                direction=direction,
                type=MessageType.TEXT,
                content=text,
                order=index,
            )
            for index, (key, direction, text) in enumerate(rows)
        )
        return ConversationView(
            ref=None,
            messages=messages,
            read_scope="current_viewport_plus_history",
            latest_tail_visible=True,
        )

    def _model_output(
        self,
        target_key: str,
        target_text: str,
        *,
        reply: str,
        sub_intents: tuple[str, ...] = ("salary",),
        mode: str = "draft",
        intent: str = "interested",
    ) -> dict:
        """构造符合 v2 合同的合成模型输出。"""

        return {
            "intent": intent,
            "response_mode": mode,
            "sub_intents": list(sub_intents),
            "evidence": [{"message_key": target_key, "quote": target_text}],
            "reply_text": reply,
            "human_reason": "",
            "human_reason_codes": [],
            "used_fact_keys": [],
            "missing_fact_keys": [],
        }

    def _decide(
        self, view: ConversationView, output: dict, floor: int | None = None,
        disclosure_status: str = "disclosed",
    ):
        """以合成传输驱动一次 HR 决策，本机底线由画像提供。"""

        def transport(_url, _headers, _body, _timeout):
            """返回固定模型输出的 JSON 封套。"""

            content = json.dumps(output, ensure_ascii=False)
            envelope = json.dumps(
                {"choices": [{"message": {"content": content}}]},
                ensure_ascii=False,
            ).encode("utf-8")
            return 200, envelope

        return decide_hr_intent(
            view,
            self._profile(floor),
            self._settings(),
            disclosure_status=disclosure_status,
            transport=transport,
        )

    def test_decision_material_truncation_keeps_target_and_origin(self):
        """长材料按头尾上限裁剪并保留当前目标入站与来源标记。"""

        from workflows.boss.hr_decision import _build_messages

        rows = [(f"in-{index}", MessageDirection.INBOUND, "x" * 250) for index in range(34)]
        rows[-1] = ("target", MessageDirection.INBOUND, "目标问题")
        view = self._view(*rows)
        messages, _, inbound, target = _build_messages(view, {"in-0": "hr"})
        self.assertLessEqual(len(messages), 30)
        self.assertLessEqual(sum(len(row.text or "") for row in messages), 6_000)
        self.assertEqual(target, "target")
        self.assertIn(target, inbound)
        self.assertEqual(messages[0].origin, "hr")

    def test_material_merge_uses_database_keys_and_deduplicates_snapshot_rows(self):
        """合并保留目标、生产形状出站来源及同时间戳存量顺序。"""

        from workflows.boss.unread_messages import _capture_view
        from workflows.boss.hr_decision import _build_messages

        capture = {"messages": [
            {"key": "target-key", "direction": "inbound", "type": "text", "content": "当前问题"},
            {"key": "verified-key", "direction": "outbound", "type": "text", "content": "已核验回复"},
        ], "history_messages": [], "scope": "current_viewport"}
        stored = [
            {"message_key": "old-in", "direction": "inbound", "message_type": "text", "content": "旧问题", "observed_at": "2026-01-01", "classification": "unread_hr_evidence_v1"},
            {"message_key": "old-out", "direction": "outbound", "message_type": "text", "content": "人工回复", "observed_at": "2026-01-01", "classification": "unread_capture_outbound_v1"},
            {"message_key": "boss:unread:outbound:deadbeef", "direction": "outbound", "message_type": "text", "content": "已核验回复", "observed_at": "2026-01-03", "classification": "new_outbound_verified"},
            # 同一目标消息早期曾按 card 入库；类型变化导致签名不匹配，但键必须去重。
            {"message_key": "target-key", "direction": "inbound", "message_type": "card", "content": "当前问题", "observed_at": "2026-01-04", "classification": "unread_hr_evidence_v1"},
        ]
        material = {"messages": stored, "job_context": None, "snapshots": [{"id": 21,
            "history_messages": [
                {"direction": "inbound", "type": "text", "content": "旧问题"},
                {"direction": "inbound", "type": "text", "content": "快照独有"},
            ], "messages": []}]}
        for outbound_identity, resolved_key in (
            ({"key": "verified-key"}, "verified-key"),
            ({"id": "platform-out-1"}, "platform-out-1"),
            ({"id": None}, "context:1"),
        ):
            with self.subTest(outbound_identity=outbound_identity):
                capture["messages"][1] = {
                    **outbound_identity, "direction": "outbound", "type": "text", "content": "已核验回复",
                }
                view, origins = _capture_view(capture, ConversationRef(contact="synthetic"), material)
                messages, _, _, target = _build_messages(view, origins)
                self.assertEqual(target, "target-key")
                self.assertEqual(sum(row.key == "target-key" for row in messages), 1)
                self.assertEqual(sum(row.text == "已核验回复" for row in messages), 1)
                self.assertEqual(next(row.origin for row in messages if row.key == resolved_key), "verified_outbound")
                self.assertEqual(next(row.origin for row in messages if row.key == "old-out"), "visible_outbound")
                self.assertEqual(sum(row.text == "快照独有" for row in messages), 1)
                self.assertEqual(sum(row.text == "旧问题" for row in messages), 1)
                self.assertEqual([row.message_id for row in view.messages
                                  if row.message_id in {"old-in", "old-out"}], ["old-in", "old-out"])

    def test_request_keeps_job_context_separate_and_marks_truncation(self):
        """职位资料单独序列化，截断原因进入请求且旧无职位字段可省略。"""

        target = "目标问题"
        rows = [(f"in-{index}", MessageDirection.INBOUND, "x" * 220) for index in range(32)]
        rows[-1] = ("target", MessageDirection.INBOUND, target)
        view = self._view(*rows)
        output = self._model_output("target", target, reply="", sub_intents=(), mode="none")
        captured = {}

        def transport(_url, _headers, body, _timeout):
            captured["body"] = json.loads(body)
            return 200, json.dumps({"choices": [{"message": {"content": json.dumps(output)}}]}).encode()

        result = decide_hr_intent(view, self._profile(), self._settings(),
            disclosure_status="disclosed", transport=transport,
            job_context={"title": "合成岗位", "company": "合成公司", "description": "职位描述"})
        self.assertTrue(result.valid)
        user_text = captured["body"]["messages"][1]["content"]
        self.assertIn('"material_truncated"', user_text)
        self.assertIn('"job_context":{"title":"合成岗位","company":"合成公司","description":"职位描述"}', user_text)
        self.assertNotIn('"job_description":"职位描述"', user_text)
        self.assertNotIn('"job_context":null', user_text)

    def test_unknown_disclosure_is_treated_as_not_disclosed(self):
        """披露未知时仍生成草稿，并在末尾附加披露且不引入数字。"""

        target = "你对这个岗位还有什么想了解的吗？"
        output = self._model_output(
            "hr-1", target, reply="我想进一步了解岗位职责。",
            sub_intents=(), mode="draft", intent="interested",
        )
        result = self._decide(
            self._view(("hr-1", MessageDirection.INBOUND, target)), output,
            disclosure_status="unknown",
        )

        self.assertTrue(result.valid, result.error_code)
        self.assertEqual(result.decision.response_mode, "draft")
        self.assertEqual(result.decision.human_reason_codes, ())
        self.assertTrue(result.decision.reply_text.endswith(self.DISCLOSURE))
        self.assertIn("独立开发", result.decision.reply_text)
        self.assertIn("非 BOSS 直聘官方功能", result.decision.reply_text)
        self.assertEqual(
            result.decision.reply_text.count("https://github.com/bin448482/job-agent"), 1,
        )
        self.assertIsNone(re.search(
            r"\d", result.decision.reply_text.replace(self.DISCLOSURE, ""),
        ))

    def test_reported_range_without_question_stays_draft(self):
        """HR 只转述岗位区间时不转人工，草稿不含任何数字。"""

        target = "岗位薪资8-12K，欢迎您了解"
        output = self._model_output(
            "hr-1", target, reply="好的，我很感兴趣，期待进一步沟通",
        )
        result = self._decide(self._view(("hr-1", MessageDirection.INBOUND, target)), output)

        self.assertTrue(result.valid, result.error_code)
        decision = result.decision
        self.assertEqual(decision.response_mode, "draft")
        self.assertNotIn("salary_requires_human", decision.human_reason_codes)
        self.assertEqual(decision.reply_text, "好的，我很感兴趣，期待进一步沟通")
        self.assertIsNone(re.search(r"\d", decision.reply_text))

    def test_reported_range_with_empty_model_uses_fixed_ack(self):
        """区间转述而模型给 none 或 human_review 时输出固定承接草稿。"""

        target = "我们这边岗位薪资是12-18K，你可以先了解一下。"
        for mode in ("none", "human_review"):
            with self.subTest(mode=mode):
                output = self._model_output(
                    "hr-1", target, reply="",
                    mode=mode, intent="needs_human" if mode == "human_review" else "interested",
                )
                if mode == "human_review":
                    output["human_reason_codes"] = ["other_review_required"]
                result = self._decide(
                    self._view(("hr-1", MessageDirection.INBOUND, target)), output,
                )

                self.assertTrue(result.valid, result.error_code)
                decision = result.decision
                self.assertEqual(decision.intent, "interested")
                self.assertEqual(decision.response_mode, "draft")
                self.assertEqual(decision.reply_text, _SALARY_ACK_REPLY)
                self.assertEqual(decision.human_reason_codes, ())
                self.assertEqual(decision.missing_fact_keys, ())
                self.assertIsNone(re.search(r"\d", decision.reply_text))

    def test_fixed_salary_replies_have_no_digits(self):
        """两个程序侧固定话术均不含任何数字。"""

        for text in (_SALARY_DEFER_REPLY, _SALARY_ACK_REPLY, _BELOW_FLOOR_REFUSAL):
            with self.subTest(text=text):
                self.assertIsNone(re.search(r"\d", text))

    def test_direct_expectation_question_yields_fixed_deferral_draft(self):
        """HR 直接问期望薪资时用固定推迟话术覆盖模型草稿且不含数字。"""

        target = "请问您的期望薪资是多少呢？"
        output = self._model_output("hr-1", target, reply=self.DEFERRAL_REPLY)
        result = self._decide(self._view(("hr-1", MessageDirection.INBOUND, target)), output)

        self.assertTrue(result.valid, result.error_code)
        decision = result.decision
        self.assertEqual(decision.intent, "interested")
        self.assertEqual(decision.response_mode, "draft")
        self.assertEqual(decision.reply_text, _SALARY_DEFER_REPLY)
        self.assertEqual(decision.human_reason_codes, ())
        self.assertEqual(decision.missing_fact_keys, ())
        self.assertEqual(decision.used_fact_keys, ())
        self.assertIsNone(re.search(r"\d", decision.reply_text))

    def test_direct_question_with_human_review_model_is_overridden(self):
        """直接询问薪资而模型判 human_review 时被覆盖为固定推迟草稿。"""

        target = "这个岗位的薪资安排你能接受吗？"
        output = self._model_output(
            "hr-1", target, reply="", mode="human_review", intent="needs_human",
        )
        output["human_reason_codes"] = ["other_review_required"]
        output["missing_fact_keys"] = ["salary_expectation"]
        result = self._decide(self._view(("hr-1", MessageDirection.INBOUND, target)), output)

        self.assertTrue(result.valid, result.error_code)
        decision = result.decision
        self.assertEqual(decision.intent, "interested")
        self.assertEqual(decision.response_mode, "draft")
        self.assertEqual(decision.reply_text, _SALARY_DEFER_REPLY)
        self.assertEqual(decision.human_reason_codes, ())
        self.assertEqual(decision.missing_fact_keys, ())
        self.assertIsNone(re.search(r"\d", decision.reply_text))

    def test_repeat_salary_question_after_reply_requires_human(self):
        """我方已回复过一次后 HR 再次追问薪资时转人工 salary_insisted。"""

        target = "那您期望薪资到底多少？"
        output = self._model_output("hr-2", target, reply=self.DEFERRAL_REPLY)
        view = self._view(
            ("hr-1", MessageDirection.INBOUND, "您的期望薪资是多少？"),
            ("me-1", MessageDirection.OUTBOUND, "目前还在了解阶段。"),
            ("hr-2", MessageDirection.INBOUND, target),
        )
        result = self._decide(view, output)

        self.assertTrue(result.valid, result.error_code)
        decision = result.decision
        self.assertEqual(decision.response_mode, "human_review")
        self.assertIn("salary_insisted", decision.human_reason_codes)
        self.assertEqual(decision.reply_text, "")
        self.assertIsNotNone(result.human_task)

    def test_draft_with_salary_number_is_rejected_to_human(self):
        """草稿出现薪资数字时转人工并返回 salary_number_disclosure。"""

        target = "请问您期望薪资多少？"
        output = self._model_output("hr-1", target, reply="薪资大概6K左右。")
        result = self._decide(self._view(("hr-1", MessageDirection.INBOUND, target)), output)

        self.assertTrue(result.valid, result.error_code)
        decision = result.decision
        self.assertEqual(decision.response_mode, "human_review")
        self.assertIn("salary_number_disclosure", decision.human_reason_codes)
        self.assertEqual(decision.reply_text, "")

    def test_range_below_floor_returns_fixed_refusal_and_skips_top_actions(self):
        """区间上限低于本机底线时返回固定婉拒句并跳过顶部三动作。"""

        target = "岗位薪资8-10K，有兴趣吗？"
        output = self._model_output("hr-1", target, reply="好的，我想了解一下。")
        result = self._decide(
            self._view(("hr-1", MessageDirection.INBOUND, target)), output, floor=12,
        )

        self.assertTrue(result.valid, result.error_code)
        decision = result.decision
        self.assertEqual(decision.response_mode, "draft")
        self.assertEqual(decision.reply_text, _BELOW_FLOOR_REFUSAL)
        self.assertIn("below_salary_floor", decision.human_reason_codes)
        self.assertTrue(decision.skip_top_actions)
        self.assertIsNotNone(result.human_task)
        self.assertIsNone(re.search(r"\d", _BELOW_FLOOR_REFUSAL))
        self.assertIsNone(re.search(r"\d", decision.reply_text))

    def test_unconfigured_floor_keeps_normal_progression(self):
        """未配置底线时即使区间很低也正常推进。"""

        target = "岗位薪资8-10K，有兴趣吗？"
        output = self._model_output("hr-1", target, reply="好的，我想了解一下。")
        result = self._decide(self._view(("hr-1", MessageDirection.INBOUND, target)), output)

        self.assertTrue(result.valid, result.error_code)
        decision = result.decision
        self.assertEqual(decision.response_mode, "draft")
        self.assertNotIn("below_salary_floor", decision.human_reason_codes)
        self.assertFalse(decision.skip_top_actions)

    def test_unparseable_range_keeps_normal_progression(self):
        """区间无法明确解析时按未知处理，不触发低于底线。"""

        target = "薪资面议，欢迎沟通"
        output = self._model_output("hr-1", target, reply=self.DEFERRAL_REPLY)
        result = self._decide(
            self._view(("hr-1", MessageDirection.INBOUND, target)), output, floor=12,
        )

        self.assertTrue(result.valid, result.error_code)
        decision = result.decision
        self.assertEqual(decision.response_mode, "draft")
        self.assertNotIn("below_salary_floor", decision.human_reason_codes)
        self.assertFalse(decision.skip_top_actions)

    def test_ceiling_at_or_above_floor_keeps_normal_progression(self):
        """区间上限等于或高于本机底线时不触发低于底线，正常推进。"""

        target = "岗位薪资8-10K，有兴趣吗？"
        output = self._model_output("hr-1", target, reply="好的，我想了解一下。")
        for floor in (10, 8):
            with self.subTest(floor=floor):
                result = self._decide(
                    self._view(("hr-1", MessageDirection.INBOUND, target)),
                    output,
                    floor=floor,
                )
                self.assertTrue(result.valid, result.error_code)
                decision = result.decision
                self.assertEqual(decision.response_mode, "draft")
                self.assertNotIn("below_salary_floor", decision.human_reason_codes)
                self.assertFalse(decision.skip_top_actions)

    def test_salary_floor_stays_out_of_model_request(self):
        """本机底线只参与程序侧判断，不进入发送给模型的请求体。"""

        bodies = []
        target = "岗位薪资8-10K，有兴趣吗？"
        output = self._model_output("hr-1", target, reply="好的，我想了解一下。")

        def transport(_url, _headers, body, _timeout):
            """捕获请求体并返回固定模型输出。"""

            bodies.append(body)
            content = json.dumps(output, ensure_ascii=False)
            envelope = json.dumps(
                {"choices": [{"message": {"content": content}}]},
                ensure_ascii=False,
            ).encode("utf-8")
            return 200, envelope

        result = decide_hr_intent(
            self._view(("hr-1", MessageDirection.INBOUND, target)),
            self._profile(12),
            self._settings(),
            disclosure_status="disclosed",
            transport=transport,
        )

        self.assertTrue(result.valid, result.error_code)
        self.assertEqual(len(bodies), 1)
        self.assertNotIn(b"salary_floor_k", bodies[0])

    def test_profile_rejects_invalid_salary_floor(self):
        """画像底线必须是正整数或 None，非正、小数、字符串和布尔均非法。"""

        for bad in (0, -1, 30.0, "30", True):
            with self.subTest(value=bad):
                with self.assertRaises(ValidationError):
                    Profile(
                        schema_version=1,
                        source=ProfileSource(kind="fact_list_markdown", revision=0),
                        identity=ProfileIdentity(
                            disclosure=self.DISCLOSURE,
                            first_reply_order="answer_then_disclose",
                        ),
                        keeps_contact=False,
                        salary_floor_k=bad,
                        facts=[],
                    )


class FactGroundingTests(unittest.TestCase):
    """验证草稿里的数字只能来自事实，实体可来自事实或当前会话。"""

    DISCLOSURE = DEFAULT_DISCLOSURE_TEXT
    FACT_ID = "fact_availability"
    FACT_TEXT = "目前离职，可随时到岗，接受外包或派遣岗位"

    def _profile(self) -> Profile:
        """构造只含一条可答事实的合成画像。"""

        return Profile(
            schema_version=1,
            source=ProfileSource(kind="fact_list_markdown", revision=0),
            identity=ProfileIdentity(
                disclosure=self.DISCLOSURE, first_reply_order="answer_then_disclose",
            ),
            keeps_contact=False,
            facts=[ProfileFact(
                id=self.FACT_ID, topic="到岗与岗位形式", text=self.FACT_TEXT,
                handling="answerable", source_revision=0,
            )],
        )

    def _decide(self, target: str, reply: str):
        """用固定模型输出驱动一次已披露状态的 HR 决策。"""

        view = ConversationView(
            ref=None,
            messages=(Message(
                message_id="hr-1", direction=MessageDirection.INBOUND,
                type=MessageType.TEXT, content=target, order=0,
            ),),
            read_scope="current_viewport",
            latest_tail_visible=True,
        )
        output = {
            "intent": "interested",
            "response_mode": "draft",
            "sub_intents": [],
            "evidence": [{"message_key": "hr-1", "quote": target}],
            "reply_text": reply,
            "human_reason": "",
            "human_reason_codes": [],
            "used_fact_keys": [self.FACT_ID],
            "missing_fact_keys": [],
        }

        def transport(_url, _headers, _body, _timeout):
            """返回固定模型输出的 JSON 封套。"""

            content = json.dumps(output, ensure_ascii=False)
            envelope = json.dumps(
                {"choices": [{"message": {"content": content}}]},
                ensure_ascii=False,
            ).encode("utf-8")
            return 200, envelope

        return decide_hr_intent(
            view, self._profile(),
            Settings(
                llm_base_url="http://synthetic.test/v1",
                llm_model="synthetic-model",
                llm_api_key="synthetic-key",
            ),
            disclosure_status="disclosed",
            transport=transport,
        )

    def test_draft_may_echo_project_name_from_conversation(self):
        """草稿复述 HR 自己提到的项目名不算虚构候选人事实。"""

        target = "您好，短期项目，大概年前会结束考虑吗？"
        result = self._decide(target, "您好，短期项目我可以考虑，也接受外包岗位。")

        self.assertTrue(result.valid, result.error_code)
        self.assertEqual(result.decision.response_mode, "draft")

    def test_draft_rejects_entity_and_number_outside_fact_and_conversation(self):
        """会话与事实都没有的实体、以及事实外的数字仍拒绝草稿。"""

        target = "您好，短期项目，大概年前会结束考虑吗？"
        for reply in (
            "您好，我在示例公司做过短期项目。",
            "您好，我有8年经验，短期项目可以考虑。",
        ):
            with self.subTest(reply=reply):
                result = self._decide(target, reply)

                self.assertFalse(result.valid)
                self.assertEqual(result.error_code, "model_fact_reference_invalid")

    def test_fact_grounding_failure_retries_once_with_feedback(self):
        """首次事实校验失败带纠正提示重算一次，仍失败返回稳定错误码。"""

        target = "您好，短期项目，大概年前会结束考虑吗？"
        view = ConversationView(
            ref=None,
            messages=(Message(
                message_id="hr-1", direction=MessageDirection.INBOUND,
                type=MessageType.TEXT, content=target, order=0,
            ),),
            read_scope="current_viewport",
            latest_tail_visible=True,
        )
        settings = Settings(
            llm_base_url="http://synthetic.test/v1",
            llm_model="synthetic-model",
            llm_api_key="synthetic-key",
        )
        invalid = "您好，我在示例公司做过短期项目。"
        valid = "您好，短期项目我可以考虑，也接受外包岗位。"
        ok = (valid, [self.FACT_ID])
        for sequence, expected_valid, expected_check in (
            (((invalid, [self.FACT_ID]), ok), True, "draft_fact_grounding"),
            (((invalid, [self.FACT_ID]), (invalid, [self.FACT_ID])), False, "draft_fact_grounding"),
            (((valid, ["missing_fact_key"]), ok), True, "used_fact_key_unknown"),
        ):
            with self.subTest(expected_valid=expected_valid, check=expected_check):
                bodies: list[dict] = []

                def transport(_url, _headers, body, _timeout, sequence=sequence):
                    """按调用次序返回预设草稿，并记录请求体。"""

                    bodies.append(json.loads(body))
                    reply, used_keys = sequence[len(bodies) - 1]
                    output = {
                        "intent": "interested",
                        "response_mode": "draft",
                        "sub_intents": [],
                        "evidence": [{"message_key": "hr-1", "quote": target}],
                        "reply_text": reply,
                        "human_reason": "",
                        "human_reason_codes": [],
                        "used_fact_keys": used_keys,
                        "missing_fact_keys": [],
                    }
                    content = json.dumps(output, ensure_ascii=False)
                    envelope = json.dumps(
                        {"choices": [{"message": {"content": content}}]},
                        ensure_ascii=False,
                    ).encode("utf-8")
                    return 200, envelope

                result = decide_hr_intent(
                    view, self._profile(), settings,
                    disclosure_status="disclosed", transport=transport,
                )

                self.assertEqual(len(bodies), 2)
                self.assertIn(
                    f"未通过事实校验（{expected_check}）",
                    bodies[1]["messages"][0]["content"],
                )
                if expected_valid:
                    self.assertTrue(result.valid, result.error_code)
                    self.assertEqual(result.decision.reply_text, valid.rstrip("。"))
                else:
                    self.assertFalse(result.valid)
                    self.assertEqual(result.error_code, "model_fact_reference_invalid")


class RoleFitDecisionTests(unittest.TestCase):
    """覆盖偏好驱动岗位匹配、中性默认、顶部动作门控与 Item48/52 安全边界。"""

    DISCLOSURE = DEFAULT_DISCLOSURE_TEXT
    TARGET_TERM = "target_direction_a"
    AVOID_TERM = "avoid_direction_b"
    SENSITIVE_TOPIC = "sensitive_topic_x"

    def _fact(self, fact_id: str, topic: str, text: str) -> dict:
        """构造一条可进入模型投影的合成画像事实。"""

        return {
            "id": fact_id,
            "topic": topic,
            "text": text,
            "handling": "answerable",
            "source_revision": 1,
        }

    def _preferences(
        self,
        *,
        priority_terms=None,
        avoid_terms=None,
        notes=None,
        reply_guidance=None,
        sensitive_topics=None,
        disclosure_note=None,
    ):
        """构造符合公共契约的纯虚构偏好对象，避免携带任何真实个人偏好。"""

        from llm.schemas import HrPreferences

        return HrPreferences.model_validate({
            "schema_version": 1,
            "role_preferences": {
                "priority": list(priority_terms or []),
                "avoid": list(avoid_terms or []),
                "notes": list(notes or []),
            },
            "reply_guidance": list(reply_guidance or []),
            "sensitive_topics": list(sensitive_topics or []),
            "disclosure_note": disclosure_note,
        })

    def _profile(self, facts: list[dict], preferences=None, *, floor: int | None = None) -> Profile:
        """把合成事实与可选虚构偏好包装为严格画像合同。"""

        return Profile(
            schema_version=1,
            source=ProfileSource(kind="fact_list_markdown", revision=1),
            identity=ProfileIdentity(
                disclosure=self.DISCLOSURE,
                first_reply_order="answer_then_disclose",
            ),
            keeps_contact=False,
            salary_floor_k=floor,
            preferences=preferences,
            facts=facts,
        )

    def _synthetic_profile(self, preferences=None) -> Profile:
        """构造含虚构方向事实与可选偏好的合成画像。"""

        return self._profile([
            self._fact(
                "sample_experience", "职业方向",
                "虚构示例：负责过 target_direction_a 与记录整理",
            ),
            self._fact(
                "sample_language", "语言能力",
                "虚构示例：可使用示例语言进行工作沟通",
            ),
        ], preferences)

    def _configured_profile(self, **overrides) -> Profile:
        """构造编配了虚构优先/排除词的标准偏好画像。"""

        preferences = self._preferences(
            priority_terms=[self.TARGET_TERM],
            avoid_terms=[self.AVOID_TERM],
            notes=["虚构合成方向说明。"],
            **overrides,
        )
        return self._synthetic_profile(preferences)

    def _settings(self) -> Settings:
        """构造带合成模型配置的设置。"""

        return Settings(
            llm_base_url="http://synthetic.test/v1",
            llm_model="synthetic-model",
            llm_api_key="synthetic-key",
        )

    def _view(self, target: str) -> ConversationView:
        """把单条 HR 入站消息包装为会话视口。"""

        return ConversationView(
            ref=None,
            messages=(Message(
                message_id="hr-1",
                direction=MessageDirection.INBOUND,
                type=MessageType.TEXT,
                content=target,
                order=0,
            ),),
            read_scope="current_viewport",
            latest_tail_visible=True,
        )

    def _output(
        self,
        target: str,
        *,
        intent: str = "interested",
        mode: str = "draft",
        reply: str = "谢谢介绍，我愿意进一步了解这个岗位。",
        used_fact_keys: list[str] | None = None,
        sub_intents: list[str] | None = None,
        human_reason_codes: list[str] | None = None,
        missing_fact_keys: list[str] | None = None,
    ) -> dict:
        """构造符合 v2 合同的合成模型输出。"""

        return {
            "intent": intent,
            "response_mode": mode,
            "sub_intents": sub_intents or [],
            "evidence": [{"message_key": "hr-1", "quote": target}],
            "reply_text": reply,
            "human_reason": "",
            "human_reason_codes": human_reason_codes or [],
            "used_fact_keys": used_fact_keys or [],
            "missing_fact_keys": missing_fact_keys or [],
        }

    def _transport(self, output: dict):
        """返回固定模型输出的合成传输函数。"""

        def transport(_url, _headers, _body, _timeout):
            """返回固定模型输出的 JSON 封套。"""

            content = json.dumps(output, ensure_ascii=False)
            return 200, json.dumps(
                {"choices": [{"message": {"content": content}}]},
                ensure_ascii=False,
            ).encode("utf-8")

        return transport

    def _decide(
        self,
        profile: Profile,
        target: str,
        output: dict,
        *,
        disclosure_status: str = "disclosed",
        job_context: dict | None = None,
        transport=None,
    ):
        """以合成传输驱动一次 HR 决策。"""

        return decide_hr_intent(
            self._view(target),
            profile,
            self._settings(),
            disclosure_status=disclosure_status,
            transport=transport or self._transport(output),
            job_context=job_context,
        )

    def test_unconfigured_preferences_use_neutral_safe_default(self):
        """未配置本地偏好时不按任何行业/岗位类别拦截，保持 LLM 主导与通用安全门控。"""

        from workflows.boss.unread.helpers import _skip_top_actions

        target = "您好，我们招聘target_direction_a专员，可以聊聊吗？"
        profile = self._synthetic_profile()
        result = self._decide(profile, target, self._output(target))
        self.assertTrue(result.valid, result.error_code)
        decision = result.decision
        self.assertEqual(decision.intent, "interested")
        self.assertEqual(decision.response_mode, "draft")
        self.assertEqual(decision.role_fit, "matched")
        self.assertEqual(decision.human_reason_codes, ())
        self.assertFalse(decision.skip_top_actions)
        self.assertEqual(decision.reply_text, "谢谢介绍，我愿意进一步了解这个岗位")
        self.assertFalse(_skip_top_actions({"intent": "interested", "role_fit": "matched"}))

        # 即使文本看起来像常见招聘类别，中性默认也不做硬编码拒绝。
        other = "您好，我们招聘avoid_direction_b主管，可以聊聊吗？"
        neutral = self._decide(profile, other, self._output(other))
        self.assertTrue(neutral.valid, neutral.error_code)
        self.assertEqual(neutral.decision.intent, "interested")
        self.assertEqual(neutral.decision.role_fit, "matched")
        self.assertEqual(neutral.decision.role_fit, "matched")

    def test_preferences_loader_and_request_injection(self):
        """偏好文件可加载并合并注入模型上下文，缺失中性、非法稳定报错。"""

        import tempfile
        from pathlib import Path
        from llm.preferences import (
            attach_preferences_for_profile,
            default_preferences_path,
            load_hr_preferences,
            merge_preferences,
        )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            missing = load_hr_preferences(root / "data" / "preferences.json")
            self.assertTrue(missing.valid)
            self.assertFalse(missing.present)
            self.assertEqual(missing.preferences.model_dump(), {
                "schema_version": 1,
                "role_preferences": None,
                "reply_guidance": [],
                "sensitive_topics": [],
                "disclosure_note": None,
            })
            self.assertTrue(default_preferences_path(root).as_posix().endswith(
                "data/preferences.json"))

            data_path = root / "data" / "preferences.json"
            data_path.parent.mkdir(parents=True)
            data_path.write_text(json.dumps({
                "schema_version": 1,
                "role_preferences": {
                    "priority": [self.TARGET_TERM],
                    "avoid": [self.AVOID_TERM],
                    "notes": ["虚构合成方向说明。"],
                },
                "reply_guidance": ["虚构合成回复偏好：保持简洁。"],
                "sensitive_topics": [self.SENSITIVE_TOPIC],
                "disclosure_note": "虚构合成披露说明。",
            }, ensure_ascii=False), encoding="utf-8")
            loaded = load_hr_preferences(data_path)
            self.assertTrue(loaded.valid, loaded.error_code)
            self.assertTrue(loaded.present)
            self.assertEqual(
                loaded.preferences.role_preferences.priority, [self.TARGET_TERM])
            self.assertEqual(
                loaded.preferences.role_preferences.avoid, [self.AVOID_TERM])
            self.assertEqual(loaded.preferences.sensitive_topics, [self.SENSITIVE_TOPIC])

            base = self._preferences(
                priority_terms=[self.TARGET_TERM],
                reply_guidance=["虚构合成偏好：来自画像。"],
            )
            from llm.schemas import HrPreferences

            override = HrPreferences.model_validate({
                "schema_version": 1,
                "role_preferences": {"avoid": [self.AVOID_TERM]},
            })
            merged = merge_preferences(base, override)
            self.assertEqual(merged.role_preferences.priority, [self.TARGET_TERM])
            self.assertEqual(merged.role_preferences.avoid, [self.AVOID_TERM])
            self.assertEqual(merged.reply_guidance, ["虚构合成偏好：来自画像。"])
            self.assertEqual(
                merge_preferences(base, loaded.preferences).role_preferences.notes,
                ["虚构合成方向说明。"],
            )
            attached = attach_preferences_for_profile(self._synthetic_profile(), root)
            self.assertEqual(attached.preferences.role_preferences.avoid, [self.AVOID_TERM])
            profile_with_prefs = self._profile([], base)
            merged_attached = attach_preferences_for_profile(profile_with_prefs, root)
            self.assertEqual(
                merged_attached.preferences.role_preferences.priority, [self.TARGET_TERM])
            self.assertEqual(
                merged_attached.preferences.role_preferences.avoid, [self.AVOID_TERM])

            invalid = root / "invalid.local.json"
            invalid.write_text("{bad", encoding="utf-8")
            self.assertEqual(load_hr_preferences(invalid).error_code, "preferences_invalid")
            bad_shape = root / "badshape.local.json"
            bad_shape.write_text(json.dumps({"schema_version": 1, "extra": True}), encoding="utf-8")
            self.assertEqual(load_hr_preferences(bad_shape).error_code, "preferences_invalid")

        # 请求业务输入包含可选偏好；公开提示词不内嵌这些合成词项。
        captured = {}

        def transport(_url, _headers, body, _timeout):
            """记录发送给模型的请求业务输入后返回固定决策。"""

            captured["body"] = json.loads(body)
            target = "您好，我们招聘 target_direction_a 专员，可以聊聊吗？"
            output = self._output(target)
            content = json.dumps(output, ensure_ascii=False)
            return 200, json.dumps(
                {"choices": [{"message": {"content": content}}]}, ensure_ascii=False,
            ).encode("utf-8")

        target = "您好，我们招聘 target_direction_a 专员，可以聊聊吗？"
        profile = self._configured_profile(
            reply_guidance=["虚构合成回复偏好：保持简洁。"],
            sensitive_topics=[self.SENSITIVE_TOPIC],
            disclosure_note="虚构合成披露说明。",
        )
        result = self._decide(profile, target, self._output(target), transport=transport)
        self.assertTrue(result.valid, result.error_code)
        user_content = captured["body"]["messages"][1]["content"]
        marker = "请按上述合同只返回一个结果 JSON。\n"
        request_payload = json.loads(user_content.split(marker, 1)[1])
        self.assertEqual(request_payload["preferences"], {
            "role_priority": [self.TARGET_TERM],
            "role_avoid": [self.AVOID_TERM],
            "role_notes": ["虚构合成方向说明。"],
            "reply_guidance": ["虚构合成回复偏好：保持简洁。"],
            "sensitive_topics": [self.SENSITIVE_TOPIC],
            "disclosure_note": "虚构合成披露说明。",
        })
        prompt_text = (
            Path(__file__).resolve().parents[2]
            / "llm" / "prompts" / "hr_decision" / "system.md"
        ).read_text(encoding="utf-8")
        self.assertNotIn(self.TARGET_TERM, prompt_text)
        self.assertNotIn(self.AVOID_TERM, prompt_text)
        self.assertNotIn(self.SENSITIVE_TOPIC, prompt_text)

    def test_preferences_repr_hides_values_and_keeps_serialization_projection(self):
        """偏好对象 repr 不泄露任何偏好值，同时保持 JSON 序列化、校验与模型请求投影。"""

        from llm.preferences import decision_preferences
        from llm.schemas import HrPreferences, RolePreferences

        markers = {
            "priority": "repr_priority_marker",
            "avoid": "repr_avoid_marker",
            "notes": "repr_notes_marker",
            "reply_guidance": "repr_guidance_marker",
            "sensitive_topics": "repr_sensitive_marker",
            "disclosure_note": "repr_disclosure_marker",
        }
        preferences = self._preferences(
            priority_terms=[markers["priority"]],
            avoid_terms=[markers["avoid"]],
            notes=[markers["notes"]],
            reply_guidance=[markers["reply_guidance"]],
            sensitive_topics=[markers["sensitive_topics"]],
            disclosure_note=markers["disclosure_note"],
        )
        profile = self._synthetic_profile(preferences)
        decision_prefs = decision_preferences(preferences)
        self.assertIsNotNone(decision_prefs)

        rendered = "\n".join((
            repr(preferences.role_preferences),
            repr(preferences),
            repr(decision_prefs),
            repr(profile),
        ))
        for marker in markers.values():
            self.assertNotIn(marker, rendered)

        expected_hr_dump = {
            "schema_version": 1,
            "role_preferences": {
                "priority": [markers["priority"]],
                "avoid": [markers["avoid"]],
                "notes": [markers["notes"]],
            },
            "reply_guidance": [markers["reply_guidance"]],
            "sensitive_topics": [markers["sensitive_topics"]],
            "disclosure_note": markers["disclosure_note"],
        }
        dumped = profile.model_dump()
        self.assertEqual(dumped["preferences"], expected_hr_dump)
        self.assertEqual(json.loads(profile.model_dump_json())["preferences"], expected_hr_dump)
        self.assertEqual(HrPreferences.model_validate(expected_hr_dump), preferences)
        self.assertEqual(
            RolePreferences.model_validate(expected_hr_dump["role_preferences"]),
            preferences.role_preferences,
        )
        self.assertEqual(decision_prefs.model_dump(), {
            "role_priority": [markers["priority"]],
            "role_avoid": [markers["avoid"]],
            "role_notes": [markers["notes"]],
            "reply_guidance": [markers["reply_guidance"]],
            "sensitive_topics": [markers["sensitive_topics"]],
            "disclosure_note": markers["disclosure_note"],
        })

        captured = {}

        def transport(_url, _headers, body, _timeout):
            """记录请求业务输入后返回命中优先词的合成决策。"""

            captured["body"] = json.loads(body)
            target = f"您好，我们招聘 {markers['priority']} 专员，可以聊聊吗？"
            content = json.dumps(self._output(target), ensure_ascii=False)
            return 200, json.dumps(
                {"choices": [{"message": {"content": content}}]}, ensure_ascii=False,
            ).encode("utf-8")

        target = f"您好，我们招聘 {markers['priority']} 专员，可以聊聊吗？"
        result = self._decide(profile, target, self._output(target), transport=transport)
        self.assertTrue(result.valid, result.error_code)
        user_content = captured["body"]["messages"][1]["content"]
        marker = "请按上述合同只返回一个结果 JSON。\n"
        request_payload = json.loads(user_content.split(marker, 1)[1])
        self.assertEqual(request_payload["preferences"], decision_prefs.model_dump())

    def test_configured_role_preferences_gate(self):
        """配置优先/排除偏好后按确定性分级处理，混合与未命中均保守转人工。"""

        from workflows.boss.unread.helpers import _skip_top_actions

        profile = self._configured_profile()
        avoid_target = "您好，我们招聘 avoid_direction_b 主管，可以聊聊吗？"
        avoided = self._decide(profile, avoid_target, self._output(avoid_target))
        self.assertTrue(avoided.valid, avoided.error_code)
        decision = avoided.decision
        self.assertEqual(decision.intent, "declined")
        self.assertEqual(decision.response_mode, "draft")
        self.assertEqual(decision.role_fit, "mismatch")
        self.assertEqual(decision.human_reason_codes, ("role_mismatch",))
        self.assertEqual(decision.missing_fact_keys, ())
        self.assertEqual(decision.reply_text, _ROLE_MISMATCH_REFUSAL)
        self.assertTrue(decision.skip_top_actions)
        self.assertTrue(decision.todo_required)
        self.assertTrue(_skip_top_actions({
            "intent": decision.intent, "role_fit": decision.role_fit,
            "human_reason_codes": list(decision.human_reason_codes),
            "response_mode": decision.response_mode,
        }))

        matched_target = "您好，我们招聘 target_direction_a 专员，可以聊聊吗？"
        matched = self._decide(profile, matched_target, self._output(matched_target))
        self.assertTrue(matched.valid, matched.error_code)
        self.assertEqual(matched.decision.role_fit, "matched")
        self.assertFalse(matched.decision.skip_top_actions)
        self.assertEqual(matched.decision.intent, "interested")

        mixed_target = "您好，我们招聘 target_direction_a 兼 avoid_direction_b 主管，可以聊聊吗？"
        mixed = self._decide(profile, mixed_target, self._output(mixed_target))
        self.assertTrue(mixed.valid, mixed.error_code)
        self.assertEqual(mixed.decision.role_fit, "uncertain")
        self.assertEqual(mixed.decision.intent, "needs_human")
        self.assertEqual(mixed.decision.response_mode, "human_review")
        self.assertEqual(mixed.decision.human_reason_codes, ("other_review_required",))
        self.assertEqual(mixed.decision.reply_text, "")
        self.assertTrue(mixed.decision.skip_top_actions)
        self.assertIsNotNone(mixed.human_task)

        unknown_target = "您好，我们招聘 other_direction_c 专员，可以聊聊吗？"
        unknown = self._decide(profile, unknown_target, self._output(unknown_target))
        self.assertTrue(unknown.valid, unknown.error_code)
        self.assertEqual(unknown.decision.role_fit, "uncertain")
        self.assertEqual(unknown.decision.intent, "needs_human")
        self.assertTrue(unknown.decision.skip_top_actions)

        # 本地薪资底线仍使用中性固定婉拒且无数字。
        floor_profile = self._profile([], profile.preferences, floor=40)
        floor_target = "岗位薪资15K到35K，可以聊聊吗？"
        floored = self._decide(floor_profile, floor_target, self._output(floor_target))
        self.assertTrue(floored.valid, floored.error_code)
        self.assertEqual(floored.decision.intent, "declined")
        self.assertEqual(floored.decision.human_reason_codes, ("below_salary_floor",))
        self.assertEqual(floored.decision.reply_text, _BELOW_FLOOR_REFUSAL)
        self.assertTrue(floored.decision.skip_top_actions)

    def test_sensitive_topics_force_human_and_notes_are_llm_context(self):
        """配置的敏感主题始终保守转人工并禁止顶部动作；说明文本仅作 LLM 上下文。"""

        preferences = self._preferences(
            priority_terms=[self.TARGET_TERM],
            avoid_terms=[self.AVOID_TERM],
            notes=["虚构合成方向说明：优先匹配自然语言语义。"],
            reply_guidance=["虚构合成回复偏好：保持简洁。"],
            sensitive_topics=[self.SENSITIVE_TOPIC],
            disclosure_note="虚构合成披露说明。",
        )
        profile = self._synthetic_profile(preferences)
        target = f"您好，我们招聘 target_direction_a 专员，涉及 {self.SENSITIVE_TOPIC}，可以聊聊吗？"
        result = self._decide(profile, target, self._output(target))
        self.assertTrue(result.valid, result.error_code)
        decision = result.decision
        self.assertEqual(decision.intent, "needs_human")
        self.assertEqual(decision.response_mode, "human_review")
        self.assertEqual(decision.human_reason_codes, ("other_review_required",))
        self.assertEqual(decision.reply_text, "")
        self.assertTrue(decision.skip_top_actions)
        self.assertTrue(decision.todo_required)
        self.assertIsNotNone(result.human_task)

        plain = self._decide(
            profile, "您好，我们招聘 target_direction_a 专员，可以聊聊吗？",
            self._output("您好，我们招聘 target_direction_a 专员，可以聊聊吗？"),
        )
        self.assertTrue(plain.valid, plain.error_code)
        self.assertEqual(plain.decision.intent, "interested")
        self.assertEqual(plain.decision.role_fit, "matched")
        self.assertFalse(plain.decision.skip_top_actions)

    def test_matched_attachment_contact_and_missing_facts_gate(self):
        """纯附件/联系方式确认分支仅 LLM 原始子意图且无缺失事实时放行；缺失事实一律禁顶。"""

        from workflows.boss.unread.helpers import (
            _action_confirmation_required,
            _skip_top_actions,
            _top_actions_allowed,
        )

        profile = self._configured_profile()
        cases = (
            (
                "我们招聘target_direction_a专员，我想要一份您的附件简历，您是否同意",
                ["attachment"],
                ["attachment_action_requires_todo"],
            ),
            (
                "我们招聘target_direction_a专员，请把简历发来，并留下联系方式便于沟通",
                ["attachment", "contact_exchange"],
                ["attachment_action_requires_todo", "contact_exchange_requires_todo"],
            ),
            (
                "我们招聘target_direction_a专员，请提供一种便于联系的方式",
                ["contact_exchange"],
                ["contact_exchange_requires_todo"],
            ),
        )
        for target, sub_intents, reason_codes in cases:
            with self.subTest(target=target):
                output = self._output(
                    target, intent="needs_human", mode="human_review", reply="",
                    sub_intents=sub_intents, human_reason_codes=reason_codes,
                )
                result = self._decide(profile, target, output)
                self.assertTrue(result.valid, result.error_code)
                decision = result.decision
                self.assertEqual(decision.intent, "needs_human")
                self.assertEqual(decision.response_mode, "human_review")
                self.assertEqual(decision.role_fit, "matched")
                self.assertEqual(list(decision.human_reason_codes), reason_codes)
                self.assertEqual(decision.missing_fact_keys, ())
                self.assertEqual(decision.reply_text, "")
                self.assertFalse(decision.skip_top_actions)
                params = {
                    "intent": decision.intent,
                    "response_mode": decision.response_mode,
                    "role_fit": decision.role_fit,
                    "human_reason_codes": list(decision.human_reason_codes),
                    "missing_fact_keys": [],
                }
                self.assertFalse(_skip_top_actions(params))
                self.assertTrue(_action_confirmation_required(params))
                self.assertTrue(_top_actions_allowed({
                    **params, "skip_top_actions": False,
                    "action_confirmation_pending": True,
                }))

        target = "我们招聘target_direction_a专员，请把简历发给我，你几年工作经验？"
        missing_cases = (
            self._output(
                target, intent="needs_human", mode="human_review", reply="",
                sub_intents=["attachment"],
                human_reason_codes=["attachment_action_requires_todo"],
                missing_fact_keys=["years_experience"],
            ),
            self._output(
                target, intent="interested", mode="draft", reply="好的，我可以发简历。",
                sub_intents=["attachment"], human_reason_codes=[],
                missing_fact_keys=["years_experience"],
            ),
            self._output(
                target, intent="interested", mode="none", reply="",
                sub_intents=["attachment"], human_reason_codes=[],
                missing_fact_keys=["years_experience"],
            ),
        )
        for output in missing_cases:
            with self.subTest(mode=output["response_mode"]):
                result = self._decide(profile, target, output)
                self.assertTrue(result.valid, result.error_code)
                decision = result.decision
                self.assertEqual(decision.missing_fact_keys, ("years_experience",))
                self.assertEqual(decision.reply_text, "")
                self.assertIn("facts_missing", decision.human_reason_codes)
                self.assertTrue(decision.skip_top_actions)
                self.assertTrue(decision.todo_required)
                self.assertIsNotNone(result.human_task)
                params = {
                    "intent": decision.intent,
                    "response_mode": decision.response_mode,
                    "role_fit": decision.role_fit,
                    "human_reason_codes": list(decision.human_reason_codes),
                    "missing_fact_keys": list(decision.missing_fact_keys),
                }
                self.assertTrue(_skip_top_actions(params))
                self.assertFalse(_action_confirmation_required(params))
                self.assertFalse(_top_actions_allowed({
                    **params, "skip_top_actions": True,
                    "action_confirmation_pending": True,
                }))
                # 即使旧记录只保留了单一附件原因，非空缺失事实也不得允许固定确认句。
                self.assertFalse(_action_confirmation_required({
                    "intent": "needs_human", "response_mode": "human_review",
                    "role_fit": "matched",
                    "human_reason_codes": ["attachment_action_requires_todo"],
                    "missing_fact_keys": ["years_experience"],
                }))

    def test_regex_injected_action_sub_intents_never_authorize_top_actions(self):
        """历史正则补入的附件/联系方式子意图只保守升级人工，不合成可放行动作原因码。"""

        from workflows.boss.unread.helpers import (
            _action_confirmation_required,
            _skip_top_actions,
            _top_actions_allowed,
        )

        profile = self._configured_profile()
        for target in (
            "我们招聘target_direction_a专员，请把简历发给我。",
            "我们招聘target_direction_a专员，可以提供一下微信吗？",
        ):
            with self.subTest(target=target):
                output = self._output(
                    target, intent="interested", mode="draft",
                    reply="好的，我很感兴趣。", sub_intents=[],
                    human_reason_codes=[],
                )
                result = self._decide(profile, target, output)
                self.assertTrue(result.valid, result.error_code)
                decision = result.decision
                self.assertEqual(decision.intent, "needs_human")
                self.assertEqual(decision.response_mode, "human_review")
                self.assertEqual(decision.reply_text, "")
                self.assertEqual(decision.human_reason_codes, ("other_review_required",))
                self.assertTrue(decision.skip_top_actions)
                self.assertIsNotNone(result.human_task)
                params = {
                    "intent": decision.intent,
                    "response_mode": decision.response_mode,
                    "role_fit": decision.role_fit,
                    "skip_top_actions": decision.skip_top_actions,
                    "human_reason_codes": list(decision.human_reason_codes),
                }
                self.assertTrue(_skip_top_actions(params))
                self.assertFalse(_action_confirmation_required(params))
                self.assertFalse(_top_actions_allowed({
                    **params, "action_confirmation_pending": True,
                }))

        malformed_target = "我们招聘target_direction_a专员，可以聊聊吗？"
        malformed = self._decide(
            profile, malformed_target,
            self._output(
                malformed_target, intent="needs_human", mode="human_review",
                reply="", sub_intents=[],
                human_reason_codes=["attachment_action_requires_todo"],
            ),
        )
        self.assertTrue(malformed.valid, malformed.error_code)
        decision = malformed.decision
        self.assertIn("other_review_required", decision.human_reason_codes)
        self.assertTrue(decision.skip_top_actions)
        self.assertFalse(_action_confirmation_required({
            "intent": decision.intent,
            "response_mode": decision.response_mode,
            "role_fit": decision.role_fit,
            "human_reason_codes": list(decision.human_reason_codes),
        }))

    def test_sensitive_commitments_and_protected_sub_intents_charge_human(self):
        """敏感承诺/受保护子意图无论 LLM 原始还是正则补入、任何 response_mode 都转人工禁顶。"""

        from workflows.boss.unread.helpers import _skip_top_actions

        profile = self._configured_profile()
        cases = (
            (
                "我们招聘target_direction_a专员，方便明天下午参加面试吗？",
                {"interview_requires_human", "other_review_required", "facts_missing"},
            ),
            (
                "我们招聘target_direction_a专员，这个 offer 你能接受吗？",
                {"commitment_requires_human", "other_review_required", "facts_missing"},
            ),
            (
                "我们招聘target_direction_a专员，把简历转交负责人安排面试可以吗？",
                {"interview_requires_human", "commitment_requires_human",
                 "other_review_required", "facts_missing"},
            ),
            (
                "我们招聘target_direction_a专员，能接受这个条件吗？",
                {"commitment_requires_human", "other_review_required", "facts_missing"},
            ),
            (
                "我们招聘target_direction_a专员，入职时间是什么时候？",
                {"availability_requires_human", "other_review_required", "facts_missing"},
            ),
        )
        for target, expected_codes in cases:
            with self.subTest(target=target):
                output = self._output(
                    target, intent="interested", mode="none", reply="",
                    sub_intents=[], human_reason_codes=[],
                    missing_fact_keys=["interview_availability"],
                )
                result = self._decide(profile, target, output)
                self.assertTrue(result.valid, result.error_code)
                decision = result.decision
                self.assertEqual(decision.intent, "needs_human")
                self.assertEqual(decision.response_mode, "none")
                self.assertEqual(decision.role_fit, "matched")
                self.assertEqual(decision.reply_text, "")
                self.assertEqual(set(decision.human_reason_codes), expected_codes)
                self.assertEqual(decision.missing_fact_keys, ("interview_availability",))
                self.assertTrue(decision.skip_top_actions)
                self.assertTrue(decision.todo_required)
                self.assertIsNotNone(result.human_task)
                self.assertTrue(_skip_top_actions({
                    "intent": decision.intent,
                    "response_mode": decision.response_mode,
                    "role_fit": decision.role_fit,
                    "skip_top_actions": decision.skip_top_actions,
                    "human_reason_codes": list(decision.human_reason_codes),
                    "missing_fact_keys": list(decision.missing_fact_keys),
                }))

        # LLM 原始受保护子意图（不依赖正则补入）在 none 下同样保守转人工。
        original_target = "我们招聘target_direction_a专员，后续流程可以再沟通。"
        original = self._decide(
            profile, original_target,
            self._output(
                original_target, intent="interested", mode="none", reply="",
                sub_intents=["interview"], human_reason_codes=[],
            ),
        )
        self.assertTrue(original.valid, original.error_code)
        self.assertEqual(original.decision.intent, "needs_human")
        self.assertEqual(original.decision.response_mode, "none")
        self.assertEqual(set(original.decision.human_reason_codes), {
            "interview_requires_human", "other_review_required",
        })
        self.assertTrue(original.decision.skip_top_actions)
        self.assertIsNotNone(original.human_task)

        # 混合句在 draft 下同时保留两个敏感原因码，不附加无关原因。
        mixed_target = "我们招聘target_direction_a专员，把简历转交负责人安排面试可以吗？"
        mixed = self._decide(
            profile, mixed_target,
            self._output(
                mixed_target, intent="interested", mode="draft",
                reply="好的，我可以，没问题。", sub_intents=[],
                human_reason_codes=[],
            ),
        )
        self.assertTrue(mixed.valid, mixed.error_code)
        decision = mixed.decision
        self.assertEqual(decision.intent, "needs_human")
        self.assertEqual(decision.response_mode, "human_review")
        self.assertEqual(decision.reply_text, "")
        self.assertEqual(set(decision.human_reason_codes), {
            "interview_requires_human", "commitment_requires_human",
        })
        self.assertTrue(decision.skip_top_actions)
        self.assertNotIn("没问题", decision.reply_text)

        # 说明 offer 流程、发 offer 前想聊聊、询问接受什么条件不误触。
        for target in (
            "我们招聘target_direction_a专员，能介绍一下 offer 流程吗？",
            "我们招聘target_direction_a专员，发 offer 前想先聊聊。",
            "我们招聘target_direction_a专员，你接受什么样的条件？",
        ):
            with self.subTest(informational=target):
                output = self._output(
                    target, intent="interested", mode="draft",
                    reply="好的，我想进一步了解。", sub_intents=["job_details"],
                )
                result = self._decide(profile, target, output)
                self.assertTrue(result.valid, result.error_code)
                self.assertEqual(result.decision.intent, "interested")
                self.assertEqual(result.decision.response_mode, "draft")
                self.assertNotIn("commitment_requires_human", result.decision.human_reason_codes)
                self.assertFalse(result.decision.skip_top_actions)

    def test_claim_support_rejects_generic_domain_overlap_and_keeps_honest_replies(self):
        """事实支撑校验拒绝仅共享通用领域词的肯定声称；诚实否定/合法引用不被拦截。"""

        from workflows.boss.hr_decision import _claim_is_supported
        from workflows.boss.unread.helpers import _skip_top_actions

        profile = self._profile([
            self._fact(
                "sample_experience", "职业方向",
                "虚构示例：负责过星图系统与数据平台维护",
            ),
        ], self._preferences(priority_terms=[self.TARGET_TERM]))
        fact_text = "虚构示例：负责过星图系统与数据平台维护"
        self.assertFalse(_claim_is_supported("我熟悉系统培训课程。", fact_text))
        self.assertFalse(_claim_is_supported("我做过教育行业平台落地项目。", fact_text))
        self.assertTrue(_claim_is_supported(
            "我没有相关经验，可以进一步沟通。", fact_text))

        valid_replies = (
            (
                "你有没有相关经验？",
                "我没有相关经验，可以进一步沟通。",
                [],
            ),
            (
                "请介绍一下相关经历。",
                "我负责过星图系统与数据平台维护，可以进一步沟通。",
                ["sample_experience"],
            ),
        )
        for target, reply, used_keys in valid_replies:
            with self.subTest(reply=reply):
                output = self._output(
                    target, intent="interested", mode="draft", reply=reply,
                    used_fact_keys=used_keys, sub_intents=["job_details"],
                )
                result = self._decide(profile, target, output)
                self.assertTrue(result.valid, result.error_code)
                decision = result.decision
                self.assertEqual(decision.intent, "interested")
                self.assertEqual(decision.response_mode, "draft")
                self.assertEqual(decision.human_reason_codes, ())
                self.assertFalse(decision.skip_top_actions)
                self.assertEqual(decision.reply_text, reply.rstrip("。"))
                self.assertFalse(_skip_top_actions({
                    "intent": decision.intent, "role_fit": decision.role_fit,
                    "response_mode": decision.response_mode,
                    "human_reason_codes": list(decision.human_reason_codes),
                }))

        for target, reply in (
            ("请介绍一下相关经历。", "我熟悉系统培训课程。"),
            ("请介绍一下相关经历。", "我做过教育行业平台落地实践。"),
        ):
            with self.subTest(fabricated=reply):
                calls = []
                output = self._output(
                    target, intent="interested", mode="draft", reply=reply,
                    used_fact_keys=["sample_experience"], sub_intents=["job_details"],
                )

                def transport(_url, _headers, body, _timeout):
                    """记录重试请求并持续返回同一无支撑草稿。"""

                    calls.append(json.loads(body))
                    content = json.dumps(output, ensure_ascii=False)
                    return 200, json.dumps(
                        {"choices": [{"message": {"content": content}}]}, ensure_ascii=False,
                    ).encode("utf-8")

                result = self._decide(profile, target, output, transport=transport)
                self.assertTrue(result.valid, result.error_code)
                self.assertEqual(len(calls), 2)
                self.assertIn(
                    "未通过事实校验（unsupported_personal_claim）",
                    calls[1]["messages"][0]["content"],
                )
                decision = result.decision
                self.assertEqual(decision.intent, "needs_human")
                self.assertEqual(decision.response_mode, "human_review")
                self.assertEqual(decision.human_reason_codes, ("other_review_required",))
                self.assertEqual(decision.reply_text, "")
                self.assertTrue(decision.skip_top_actions)
                self.assertIsNotNone(result.human_task)

    def test_prompt_declares_generic_preferences_and_safety_boundaries(self):
        """公开提示词只声明通用偏好机制与安全边界，不内嵌任何具体偏好词项。"""

        from pathlib import Path
        from llm.preflight import validate_prompt_file

        prompt_path = (
            Path(__file__).resolve().parents[2]
            / "llm" / "prompts" / "hr_decision" / "system.md"
        )
        prompt = validate_prompt_file(prompt_path)
        self.assertTrue(prompt.valid, prompt.error_code)
        self.assertEqual(prompt.version, "hr_decision_v2_20261229_3")
        text = prompt.text or ""
        for phrase in (
            "preferences",
            "role_priority",
            "role_avoid",
            "role_notes",
            "reply_guidance",
            "sensitive_topics",
            "disclosure_note",
            "中性安全默认",
            "commitment_requires_human",
            "role_mismatch",
            "missing_fact_keys 必须为空",
            "不得声称做过原问题中的具体产品",
            "正则补入的受保护或动作类子意图只用于保守升级人工或禁止发送",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, text)

    def test_needs_human_decision_on_matched_or_mismatched_role_skips_top_actions(self):
        """其他 needs_human 场景无论偏好匹配与否都不得自动发简历/微信/电话。"""

        profile = self._configured_profile()
        matched_target = "我们招聘target_direction_a专员，方便明天参加面试吗？"
        matched_output = self._output(
            matched_target, intent="needs_human", mode="human_review", reply="",
            used_fact_keys=[], sub_intents=["interview"],
            human_reason_codes=["interview_requires_human"],
        )
        result = self._decide(profile, matched_target, matched_output)
        self.assertTrue(result.valid, result.error_code)
        self.assertEqual(result.decision.intent, "needs_human")
        self.assertEqual(result.decision.role_fit, "matched")
        self.assertTrue(result.decision.skip_top_actions)

        mismatch_target = "我们招聘avoid_direction_b主管，可以聊聊吗？"
        mismatch_output = self._output(
            mismatch_target, intent="needs_human", mode="human_review", reply="",
        )
        result = self._decide(profile, mismatch_target, mismatch_output)
        self.assertTrue(result.valid, result.error_code)
        self.assertEqual(result.decision.intent, "declined")
        self.assertEqual(result.decision.role_fit, "mismatch")
        self.assertTrue(result.decision.skip_top_actions)

    def test_followup_inline_request_card_keeps_conversation_role_context(self):
        """后续纯请求卡沿用会话岗位上下文；无上下文请求卡保守不判 matched。"""

        profile = self._configured_profile()
        cases = (
            ("avoid_direction_b主管", "mismatch"),
            ("target_direction_a专员", "matched"),
            ("other_direction_c专员", "uncertain"),
        )
        card = "我想要和您交换微信，您是否同意\n拒绝\n同意"
        for title, expected_fit in cases:
            with self.subTest(title=title):
                output = self._output(
                    card, intent="needs_human", mode="human_review", reply="",
                    sub_intents=["contact_exchange"],
                    human_reason_codes=["contact_exchange_requires_todo"],
                )
                result = self._decide(
                    profile, card, output,
                    job_context={"title": title, "company": "虚构示例有限公司"},
                )
                self.assertTrue(result.valid, result.error_code)
                decision = result.decision
                self.assertEqual(decision.role_fit, expected_fit)
                if expected_fit == "matched":
                    self.assertEqual(decision.intent, "needs_human")
                    self.assertEqual(
                        decision.human_reason_codes, ("contact_exchange_requires_todo",))
                    self.assertFalse(decision.skip_top_actions)
                elif expected_fit == "mismatch":
                    self.assertEqual(decision.intent, "declined")
                    self.assertEqual(decision.human_reason_codes, ("role_mismatch",))
                    self.assertTrue(decision.skip_top_actions)
                else:
                    self.assertTrue(decision.skip_top_actions)

        # 无岗位上下文的纯交换微信卡不提供任何方向证据，保守判 uncertain。
        output = self._output(
            card, intent="needs_human", mode="human_review", reply="",
            sub_intents=["contact_exchange"],
            human_reason_codes=["contact_exchange_requires_todo"],
        )
        result = self._decide(profile, card, output)
        self.assertTrue(result.valid, result.error_code)
        self.assertEqual(result.decision.role_fit, "uncertain")
        self.assertTrue(result.decision.skip_top_actions)

    def test_role_fit_gate_adjacent_decision_combinations(self):
        """preferences 驱动的 matched/uncertain/mismatch × 决定组合保持门控与稳定原因码。"""

        from workflows.boss.unread.helpers import (
            _action_confirmation_required,
            _skip_top_actions,
            _top_actions_allowed,
        )

        profile = self._configured_profile()
        matched_target = "您好，我们招聘target_direction_a专员，可以聊聊吗？"
        attachment_target = "您好，我们招聘target_direction_a专员，请把简历发来"
        uncertain_target = "您好，我们招聘other_direction_c专员，可以聊聊吗？"
        avoid_target = "您好，我们招聘avoid_direction_b主管，可以聊聊吗？"
        neutral_target = "您好，可以聊聊吗？"
        cases = (
            (
                "matched_attachment_none", attachment_target,
                self._output(
                    attachment_target, intent="needs_human", mode="none", reply="",
                    sub_intents=["attachment"],
                    human_reason_codes=["attachment_action_requires_todo"],
                ),
                "matched", "needs_human", "none", "",
                ("attachment_action_requires_todo",), False,
            ),
            (
                "matched_attachment_detected_from_text", attachment_target,
                self._output(
                    attachment_target, intent="interested", mode="draft",
                    reply="好的，我可以进一步沟通。",
                    sub_intents=[], human_reason_codes=[],
                ),
                "matched", "needs_human", "human_review", "",
                ("other_review_required",), True,
            ),
            (
                "matched_declined", matched_target,
                self._output(
                    matched_target, intent="declined", mode="draft", reply="收到，谢谢。",
                    sub_intents=[], human_reason_codes=[],
                ),
                "matched", "declined", "draft", "收到，谢谢", (), True,
            ),
            (
                "matched_rejected", matched_target,
                self._output(
                    matched_target, intent="rejected", mode="none", reply="",
                    sub_intents=[], human_reason_codes=[],
                ),
                "matched", "rejected", "none", "", (), True,
            ),
            (
                "uncertain_interested", uncertain_target,
                self._output(
                    uncertain_target, intent="interested", mode="draft",
                    reply="好的，我很感兴趣。", sub_intents=[], human_reason_codes=[],
                ),
                "uncertain", "needs_human", "human_review", "",
                ("other_review_required",), True,
            ),
            (
                "uncertain_declined", uncertain_target,
                self._output(
                    uncertain_target, intent="declined", mode="draft",
                    reply="收到，谢谢。", sub_intents=[], human_reason_codes=[],
                ),
                "uncertain", "declined", "draft", "收到，谢谢", (), True,
            ),
            (
                "uncertain_rejected", uncertain_target,
                self._output(
                    uncertain_target, intent="rejected", mode="none", reply="",
                    sub_intents=[], human_reason_codes=[],
                ),
                "uncertain", "rejected", "none", "", (), True,
            ),
            (
                "mismatch_rejected", avoid_target,
                self._output(
                    avoid_target, intent="rejected", mode="none", reply="",
                    sub_intents=[], human_reason_codes=[],
                ),
                "mismatch", "rejected", "none", "", (), True,
            ),
            (
                "matched_plain_dialog", neutral_target,
                self._output(
                    neutral_target, intent="interested", mode="draft",
                    reply="好的，可以进一步沟通。", sub_intents=["job_details"],
                ),
                "matched", "interested", "draft", "好的，可以进一步沟通", (), False,
            ),
        )
        for (
            name, target, output, expected_role, expected_intent, expected_mode,
            expected_reply, expected_codes, expected_skip,
        ) in cases:
            with self.subTest(case=name):
                result = self._decide(profile, target, output)
                self.assertTrue(result.valid, result.error_code)
                decision = result.decision
                self.assertEqual(decision.role_fit, expected_role)
                self.assertEqual(decision.intent, expected_intent)
                self.assertEqual(decision.response_mode, expected_mode)
                self.assertEqual(decision.reply_text, expected_reply)
                self.assertEqual(decision.human_reason_codes, expected_codes)
                self.assertEqual(decision.skip_top_actions, expected_skip)
                params = {
                    "intent": decision.intent,
                    "response_mode": decision.response_mode,
                    "role_fit": decision.role_fit,
                    "skip_top_actions": decision.skip_top_actions,
                    "human_reason_codes": list(decision.human_reason_codes),
                }
                self.assertEqual(_skip_top_actions(params), expected_skip)
                if name == "matched_attachment_none":
                    self.assertTrue(_action_confirmation_required(params))
                if expected_skip:
                    self.assertFalse(_top_actions_allowed({
                        **params, "action_confirmation_pending": True,
                    }))
                else:
                    self.assertTrue(_top_actions_allowed({
                        **params, "action_confirmation_pending": True,
                    }))

    def test_role_mismatch_skip_top_actions_survives_model_result_and_route(self):
        """_model_result 透传 skip_top_actions，偏好驱动的拒绝路由绕开全部顶部入口。"""

        from workflows.boss.unread.helpers import _skip_top_actions
        from workflows.boss.unread_graph import _route_after_decide
        from workflows.boss.unread_messages import _model_result

        profile = self._configured_profile()
        target = "我们招聘avoid_direction_b主管，可以聊聊吗？"
        output = self._output(target)
        params, text = _model_result(
            self._view(target),
            profile,
            self._settings(),
            "hr-1",
            "disclosed",
            transport=self._transport(output),
            prompt_dir=None,
            decision_adapter=decide_hr_intent,
        )
        self.assertEqual(params["intent"], "declined")
        self.assertEqual(params["response_mode"], "draft")
        self.assertEqual(params["human_reason_codes"], ["role_mismatch"])
        self.assertTrue(params["skip_top_actions"])
        self.assertTrue(_skip_top_actions(params))
        self.assertEqual(text, _ROLE_MISMATCH_REFUSAL)
        self.assertEqual(
            _route_after_decide({
                "decision_saved": True,
                "skip_top_actions": params["skip_top_actions"],
                "intent": params["intent"],
            }),
            "reply",
        )

    def test_clear_low_salary_without_preference_match_is_guarded(self):
        """岗位薪资低于本机底线时仍固定婉拒、跳过顶部动作且无数字。"""

        target = "岗位薪资15K到35K，可以聊聊吗？"
        profile = self._profile([], None, floor=40)
        output = self._output(target, reply="好的，我很感兴趣。")
        result = self._decide(profile, target, output)
        self.assertTrue(result.valid, result.error_code)
        decision = result.decision
        self.assertEqual(decision.intent, "declined")
        self.assertEqual(decision.response_mode, "draft")
        self.assertEqual(decision.role_fit, "mismatch")
        self.assertEqual(decision.human_reason_codes, ("below_salary_floor",))
        self.assertTrue(decision.skip_top_actions)
        self.assertEqual(decision.reply_text, _BELOW_FLOOR_REFUSAL)
        self.assertIsNone(re.search(r"\d", decision.reply_text))

    def test_model_error_result_marks_role_fit_uncertain_and_skips_top_actions(self):
        """解析失败/未知结果透传不确定与 skip_top_actions，避免默认授权误发资料。"""

        from workflows.boss.unread_messages import _model_result
        from workflows.boss.hr_decision import HrDecisionResult

        adapter_calls = []

        def failing_adapter(*_args, **_kwargs):
            """返回稳定解析错误，模拟模型输出不可用。"""

            adapter_calls.append(1)
            return HrDecisionResult(error_code="model_schema_invalid")

        params, text = _model_result(
            self._view("您好，可以聊聊吗？"),
            self._configured_profile(),
            self._settings(),
            "hr-1",
            "disclosed",
            transport=self._transport(self._output("您好，可以聊聊吗？")),
            prompt_dir=None,
            decision_adapter=failing_adapter,
        )
        self.assertEqual(len(adapter_calls), 1)
        self.assertIsNone(text)
        self.assertEqual(params["role_fit"], "uncertain")
        self.assertTrue(params["skip_top_actions"])
        self.assertEqual(params["model_error_code"], "model_schema_invalid")
