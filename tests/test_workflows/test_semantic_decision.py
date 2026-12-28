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
    """覆盖职业方向匹配、跨领域教学岗婉拒与仅语言能力画像的保守护栏。"""

    DISCLOSURE = DEFAULT_DISCLOSURE_TEXT
    TEACHER_MESSAGE = (
        "您好，我们虚构示例英语培训机构是一家专注于青少年素养英语提升的教学机构，"
        "目前诚聘英语口语教师，工作地点在虚构示例校区，"
        "综合薪酬范围15K到35K，这边可以聊聊嘛～"
    )

    def _fact(self, fact_id: str, topic: str, text: str) -> dict:
        """构造一条可进入模型投影的合成画像事实。"""

        return {
            "id": fact_id,
            "topic": topic,
            "text": text,
            "handling": "answerable",
            "source_revision": 1,
        }

    def _tech_profile(self) -> Profile:
        """构造 AI/软件职业经历加语言能力事实的合成画像。"""

        return self._profile([
            self._fact(
                "ai_experience", "职业方向",
                "虚构示例：负责过 AI 应用开发、后端服务开发与 Agent 工作流项目",
            ),
            self._fact(
                "english_work_language", "语言能力",
                "英语口语可作为工作语言沟通",
            ),
            self._fact("english_interview", "语言能力", "可以英文面试"),
        ])

    def _language_only_profile(self) -> Profile:
        """构造只有语言能力事实、没有目标职业方向事实的合成画像。"""

        return self._profile([
            self._fact(
                "english_work_language", "语言能力",
                "英语口语可作为工作语言沟通",
            ),
            self._fact("english_interview", "语言能力", "可以英文面试"),
        ])

    def _profile(self, facts: list[dict]) -> Profile:
        """把合成事实包装为严格画像合同。"""

        return Profile(
            schema_version=1,
            source=ProfileSource(kind="fact_list_markdown", revision=1),
            identity=ProfileIdentity(
                disclosure=self.DISCLOSURE,
                first_reply_order="answer_then_disclose",
            ),
            keeps_contact=False,
            facts=facts,
        )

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
            "missing_fact_keys": [],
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
    ):
        """以合成传输驱动一次 HR 决策。"""

        return decide_hr_intent(
            self._view(target),
            profile,
            self._settings(),
            disclosure_status=disclosure_status,
            transport=self._transport(output),
            job_context=job_context,
        )

    def test_teacher_recruitment_is_declined_without_contact_or_resume(self):
        """AI 求职者收到英语口语教师招聘时被确定性护栏改为礼貌婉拒。"""

        output = self._output(
            self.TEACHER_MESSAGE,
            used_fact_keys=["english_work_language"],
            sub_intents=["job_details"],
        )
        for disclosure_status in ("disclosed", "not_disclosed"):
            with self.subTest(disclosure_status=disclosure_status):
                result = self._decide(
                    self._tech_profile(), self.TEACHER_MESSAGE, output,
                    disclosure_status=disclosure_status,
                )

                self.assertTrue(result.valid, result.error_code)
                decision = result.decision
                self.assertEqual(decision.intent, "declined")
                self.assertEqual(decision.response_mode, "draft")
                self.assertEqual(decision.human_reason_codes, ("role_mismatch",))
                self.assertEqual(decision.missing_fact_keys, ())
                self.assertEqual(decision.used_fact_keys, ())
                self.assertTrue(decision.skip_top_actions)
                self.assertTrue(decision.reply_text.startswith(_ROLE_MISMATCH_REFUSAL))
                if disclosure_status == "disclosed":
                    self.assertEqual(decision.reply_text, _ROLE_MISMATCH_REFUSAL)
                else:
                    self.assertTrue(decision.reply_text.endswith(self.DISCLOSURE))
                self.assertNotIn("愿意", decision.reply_text)
                self.assertNotIn("简历", decision.reply_text)
                self.assertNotIn("微信", decision.reply_text)
                self.assertNotIn("电话", decision.reply_text)
                self.assertIsNone(re.search(r"\d", _ROLE_MISMATCH_REFUSAL))
                self.assertIsNotNone(result.human_task)

    def test_other_teaching_roles_and_job_context_are_guarded(self):
        """中学/成人英语教师、教学管理及仅职位标题教学岗均不判 interested。"""

        targets = (
            "您好，我们是一家培训机构，诚聘中学英语教师，工作地点在深圳，欢迎聊聊。",
            "我们正在招聘成人英语培训讲师，负责成人英语课程授课和学员辅导。",
            "招聘教学管理，负责校区教学安排与教研管理，期待沟通。",
        )
        for target in targets:
            with self.subTest(target=target):
                output = self._output(target)
                result = self._decide(self._tech_profile(), target, output)
                self.assertTrue(result.valid, result.error_code)
                self.assertEqual(result.decision.intent, "declined")
                self.assertEqual(result.decision.response_mode, "draft")
                self.assertEqual(result.decision.human_reason_codes, ("role_mismatch",))
                self.assertTrue(result.decision.skip_top_actions)
                self.assertEqual(result.decision.reply_text, _ROLE_MISMATCH_REFUSAL)

        generic_target = "您好，可以聊聊这个岗位吗？"
        result = self._decide(
            self._tech_profile(), generic_target, self._output(generic_target),
            job_context={"title": "教学管理", "company": "虚构示例教育公司"},
        )
        self.assertTrue(result.valid, result.error_code)
        self.assertEqual(result.decision.intent, "declined")
        self.assertEqual(result.decision.human_reason_codes, ("role_mismatch",))
        self.assertTrue(result.decision.skip_top_actions)

    def test_matching_ai_software_roles_keep_normal_interested_reply(self):
        """真正匹配的 AI/软件/算法/Agent 岗位仍保持 interested 和正常回复。"""

        reply = "我做过 AI 应用与后端服务开发，这个方向与我的经历匹配。"
        targets = (
            "我们招聘 AI 应用开发工程师，负责大模型应用与 Agent 工作流，可以聊聊吗？",
            "诚聘后端开发工程师，负责服务端接口与数据库开发。",
            "算法工程师岗位，负责推荐模型训练与离线评估。",
            "Agent 开发工程师，负责智能体工作流研发。",
        )
        for target in targets:
            with self.subTest(target=target):
                output = self._output(
                    target,
                    reply=reply,
                    used_fact_keys=["ai_experience"],
                    sub_intents=["job_details"],
                )
                result = self._decide(self._tech_profile(), target, output)
                self.assertTrue(result.valid, result.error_code)
                decision = result.decision
                self.assertEqual(decision.intent, "interested")
                self.assertEqual(decision.response_mode, "draft")
                self.assertEqual(decision.human_reason_codes, ())
                self.assertEqual(decision.used_fact_keys, ("ai_experience",))
                self.assertFalse(decision.skip_top_actions)
                self.assertEqual(decision.reply_text, reply.rstrip("。"))

    def test_language_only_profile_does_not_become_interested(self):
        """只有语言能力事实时，教学岗或模糊岗位的 interested 被保守拦截。"""

        cases = (
            (self.TEACHER_MESSAGE, None),
            ("您好，我们这边有岗位，可以聊聊吗？", None),
            ("您好，可以聊聊吗？", {"title": "英语口语教师"}),
        )
        for target, job_context in cases:
            with self.subTest(target=target, job_context=job_context):
                output = self._output(
                    target,
                    reply="好的，我愿意进一步了解。",
                    used_fact_keys=["english_work_language"],
                )
                result = self._decide(
                    self._language_only_profile(), target, output,
                    job_context=job_context,
                )
                self.assertTrue(result.valid, result.error_code)
                decision = result.decision
                self.assertEqual(decision.intent, "needs_human")
                self.assertEqual(decision.response_mode, "human_review")
                self.assertEqual(decision.human_reason_codes, ("other_review_required",))
                self.assertEqual(decision.reply_text, "")
                self.assertTrue(decision.skip_top_actions)
                self.assertTrue(decision.todo_required)
                self.assertIsNotNone(result.human_task)

    def test_role_mismatch_skip_top_actions_survives_model_result_and_route(self):
        """_model_result 透传 skip_top_actions，决定路由绕开全部顶部入口。"""

        from workflows.boss.unread.helpers import _skip_top_actions
        from workflows.boss.unread_graph import _route_after_decide
        from workflows.boss.unread_messages import _model_result

        output = self._output(self.TEACHER_MESSAGE)
        params, text = _model_result(
            self._view(self.TEACHER_MESSAGE),
            self._tech_profile(),
            self._settings(),
            "hr-1",
            "disclosed",
            transport=self._transport(output),
            prompt_dir=None,
            decision_adapter=decide_hr_intent,
            job_context={"title": "教学管理", "company": "虚构示例公司"},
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

    def _tech_profile_with_floor(self) -> Profile:
        """构造 AI/软件背景且期望薪资高于四十千的合成画像。"""

        return self._tech_profile().model_copy(update={"salary_floor_k": 40})

    def test_general_non_target_categories_override_wrong_interested_and_draft(self):
        """教学/销售/客服/售后/低薪/校长/社群老师等明显非目标类别一律婉拒并跳过动作。"""

        targets = (
            "您好，虚构示例英语培训机构目前诚聘英语口语教师，综合薪酬范围15K到35K，可以聊聊吗？",
            "我们正在招聘青少年英语培训课程老师，负责班级教学。",
            "诚聘企业培训师/讲师，负责课程开发、教学管理与内部授课。",
            "招聘教学管理，负责校区教学安排与教研管理。",
            "招校长，负责校区整体运营与教学管理。",
            "招聘在线 tutor/兼职导师，负责英语口语辅导。",
            "招聘社群运营老师，负责家长社群维护。",
            "招聘城市经理，负责个税二次退税/代理合伙人及兼职副业拓展。",
            "招聘渠道销售，负责代理商招商与渠道拓展。",
            "招聘售后技术支持，负责客户售后与投诉处理。",
            "岗位无责底薪加提成，综合收入15K到35K，欢迎加入。",
        )
        for target in targets:
            with self.subTest(target=target):
                output = self._output(
                    target,
                    reply="好的，我很感兴趣，愿意进一步了解这个岗位。",
                    sub_intents=["job_details"],
                )
                result = self._decide(
                    self._tech_profile_with_floor(), target, output,
                )
                self.assertTrue(result.valid, result.error_code)
                decision = result.decision
                self.assertEqual(decision.intent, "declined")
                self.assertEqual(decision.response_mode, "draft")
                self.assertEqual(decision.role_fit, "mismatch")
                self.assertEqual(decision.human_reason_codes, ("role_mismatch",))
                self.assertEqual(decision.missing_fact_keys, ())
                self.assertTrue(decision.skip_top_actions)
                self.assertEqual(decision.reply_text, _ROLE_MISMATCH_REFUSAL)
                self.assertNotIn("愿意", decision.reply_text)
                self.assertNotIn("简历", decision.reply_text)
                self.assertNotIn("微信", decision.reply_text)
                self.assertNotIn("电话", decision.reply_text)

    def test_general_uncertain_categories_go_human_without_auto_interest_or_actions(self):
        """泛产品/户储/治理/运维/外包/联合创始人/硬件缺经历等保守转人工并跳过动作。"""

        targets = (
            "招聘产品经理，负责需求分析与版本规划。",
            "招聘户储产品总监，负责户用储能产品规划。",
            "招聘电商产品经理，负责商城活动与商品运营。",
            "招聘平台治理产品经理，负责规则与商家治理。",
            "招聘纯运维工程师，负责服务器日常巡检。",
            "招聘后端开发工程师，签外包合同与第三方派遣。",
            "招募联合创始人/合伙人，一起做新业务。",
            "招聘 AI+TV 硬件工程师，负责硬件设计、电路与固件开发。",
        )
        for target in targets:
            with self.subTest(target=target):
                output = self._output(
                    target,
                    reply="好的，我很感兴趣，愿意进一步了解这个岗位。",
                    sub_intents=["job_details"],
                )
                result = self._decide(self._tech_profile_with_floor(), target, output)
                self.assertTrue(result.valid, result.error_code)
                decision = result.decision
                self.assertEqual(decision.intent, "needs_human")
                self.assertEqual(decision.response_mode, "human_review")
                self.assertEqual(decision.role_fit, "uncertain")
                self.assertEqual(decision.human_reason_codes, ("other_review_required",))
                self.assertEqual(decision.reply_text, "")
                self.assertTrue(decision.skip_top_actions)
                self.assertIsNotNone(result.human_task)

    def test_matched_technology_roles_keep_interested_and_do_not_skip_actions(self):
        """AI Agent/大模型/算法/后端/全栈/数据/架构/FDE/技术负责人/CTO/AI 技术产品保持匹配。"""

        targets = (
            "我们招聘 AI Agent 开发工程师，负责智能体工作流，可以聊聊吗？",
            "诚聘大模型应用开发工程师，负责 LLM 应用与算法优化。",
            "招聘算法工程师，负责推荐模型训练。",
            "诚聘后端开发工程师，负责服务端接口与数据库。",
            "招聘全栈开发工程师，负责前后端开发。",
            "招聘数据工程师，负责数据平台建设。",
            "招聘数据分析师，负责数据建模。",
            "招聘系统架构师，负责系统架构设计。",
            "招聘 FDE 现场部署工程师，负责客户现场交付。",
            "招聘技术负责人/研发负责人，负责技术团队管理。",
            "招聘 CTO/首席技术官。",
            "招聘 AI 技术产品经理，负责大模型产品规划。",
        )
        reply = "我的经历与该技术方向匹配，愿意进一步沟通。"
        for target in targets:
            with self.subTest(target=target):
                output = self._output(
                    target,
                    reply=reply,
                    used_fact_keys=["ai_experience"],
                    sub_intents=["job_details"],
                )
                result = self._decide(self._tech_profile_with_floor(), target, output)
                self.assertTrue(result.valid, result.error_code)
                decision = result.decision
                self.assertEqual(decision.intent, "interested")
                self.assertEqual(decision.response_mode, "draft")
                self.assertEqual(decision.role_fit, "matched")
                self.assertEqual(decision.human_reason_codes, ())
                self.assertFalse(decision.skip_top_actions)
                self.assertEqual(decision.reply_text, reply.rstrip("。"))

    def test_needs_human_decision_on_matched_or_mismatched_role_skips_top_actions(self):
        """其他 needs_human 场景无论岗位匹配与否都不得自动发简历/微信/电话。"""

        matched_target = "我们招聘 AI 应用开发工程师，方便明天参加面试吗？"
        matched_output = self._output(
            matched_target,
            intent="needs_human",
            mode="human_review",
            reply="",
            used_fact_keys=[],
            sub_intents=["interview"],
            human_reason_codes=["interview_requires_human"],
        )
        result = self._decide(
            self._tech_profile_with_floor(), matched_target, matched_output,
        )
        self.assertTrue(result.valid, result.error_code)
        self.assertEqual(result.decision.intent, "needs_human")
        self.assertEqual(result.decision.role_fit, "matched")
        self.assertTrue(result.decision.skip_top_actions)

        mismatch_target = "我们正在招聘英语口语教师，可以聊聊吗？"
        mismatch_output = self._output(
            mismatch_target, intent="needs_human", mode="human_review", reply="",
        )
        result = self._decide(
            self._tech_profile_with_floor(), mismatch_target, mismatch_output,
        )
        self.assertTrue(result.valid, result.error_code)
        self.assertEqual(result.decision.intent, "declined")
        self.assertEqual(result.decision.role_fit, "mismatch")
        self.assertTrue(result.decision.skip_top_actions)

    def test_matched_role_attachment_or_contact_request_keeps_top_actions_for_confirmation(self):
        """matched 岗位纯附件/联系方式人工分支保留顶部动作并进入确认路由。"""

        from workflows.boss.unread.helpers import (
            _action_confirmation_required,
            _skip_top_actions,
            _top_actions_allowed,
        )
        from workflows.boss.unread_graph import (
            _route_after_decide,
            _route_after_top_entries,
        )
        from workflows.boss.unread_messages import _model_result

        cases = (
            (
                "我们招聘 AI 应用开发工程师，我想要一份您的附件简历，您是否同意",
                ["attachment"],
                ["attachment_action_requires_todo"],
            ),
            (
                "我们招聘后端开发工程师，请把简历发来，并留下联系方式便于沟通",
                ["attachment", "contact_exchange"],
                ["attachment_action_requires_todo", "contact_exchange_requires_todo"],
            ),
            (
                "我们招聘大模型算法工程师，请提供一种便于联系的方式",
                ["contact_exchange"],
                ["contact_exchange_requires_todo"],
            ),
        )
        for target, sub_intents, reason_codes in cases:
            with self.subTest(target=target):
                output = self._output(
                    target,
                    intent="needs_human",
                    mode="human_review",
                    reply="",
                    sub_intents=sub_intents,
                    human_reason_codes=reason_codes,
                )
                result = self._decide(self._tech_profile(), target, output)
                self.assertTrue(result.valid, result.error_code)
                decision = result.decision
                self.assertEqual(decision.intent, "needs_human")
                self.assertEqual(decision.response_mode, "human_review")
                self.assertEqual(decision.role_fit, "matched")
                self.assertEqual(list(decision.human_reason_codes), reason_codes)
                self.assertEqual(decision.reply_text, "")
                self.assertFalse(decision.skip_top_actions)

                params, text = _model_result(
                    self._view(target),
                    self._tech_profile(),
                    self._settings(),
                    "hr-1",
                    "disclosed",
                    transport=self._transport(output),
                    prompt_dir=None,
                    decision_adapter=decide_hr_intent,
                )
                self.assertIsNone(text)
                self.assertFalse(params["skip_top_actions"])
                self.assertFalse(_skip_top_actions(params))
                self.assertTrue(_action_confirmation_required(params))
                state = {
                    "decision_saved": True,
                    "intent": params["intent"],
                    "response_mode": params["response_mode"],
                    "role_fit": params["role_fit"],
                    "skip_top_actions": params["skip_top_actions"],
                    "action_confirmation_pending": True,
                }
                self.assertTrue(_top_actions_allowed(state))
                self.assertEqual(_route_after_decide(state), "review_top_entries")
                self.assertEqual(_route_after_top_entries(state), "resume_action")
                # 仅人工分支未标记确认时仍不得绕开顶部二次门控。
                self.assertFalse(_top_actions_allowed({
                    **state, "action_confirmation_pending": False,
                }))
                self.assertEqual(
                    _route_after_decide({**state, "action_confirmation_pending": False}),
                    "reply",
                )

        # 混合受保护原因、面试、uncertain 与 mismatch 岗位仍必须跳过顶部动作。
        guarded = (
            (
                "我们招聘 AI 应用开发工程师，我想要一份您的附件简历，方便明天参加面试吗？",
                "human_review",
                ["attachment"],
                ["attachment_action_requires_todo", "interview_requires_human"],
                "matched",
            ),
            (
                "我们招聘 AI 应用开发工程师，请把简历发来",
                "human_review",
                ["attachment"],
                ["attachment_action_requires_todo", "salary_requires_human"],
                "matched",
            ),
            (
                "招聘产品经理，负责需求分析与版本规划，请把简历发来",
                "human_review",
                ["attachment"],
                ["attachment_action_requires_todo"],
                "uncertain",
            ),
            (
                "我们正在招聘英语口语教师，请把简历发来",
                "human_review",
                ["attachment"],
                ["attachment_action_requires_todo"],
                "mismatch",
            ),
            (
                "我们招聘 AI 应用开发工程师，您好，可以进一步沟通吗？",
                "draft",
                [],
                ["attachment_action_requires_todo"],
                "matched",
            ),
        )
        for target, mode, sub_intents, reason_codes, expected_role_fit in guarded:
            with self.subTest(guarded=target, mode=mode):
                output = self._output(
                    target,
                    intent="needs_human",
                    mode=mode,
                    reply="" if mode == "human_review" else "好的，已了解。",
                    sub_intents=sub_intents,
                    human_reason_codes=reason_codes,
                )
                result = self._decide(self._tech_profile(), target, output)
                self.assertTrue(result.valid, result.error_code)
                self.assertEqual(result.decision.role_fit, expected_role_fit)
                self.assertTrue(result.decision.skip_top_actions)
                params, _text = _model_result(
                    self._view(target),
                    self._tech_profile(),
                    self._settings(),
                    "hr-1",
                    "disclosed",
                    transport=self._transport(output),
                    prompt_dir=None,
                    decision_adapter=decide_hr_intent,
                )
                self.assertTrue(_skip_top_actions(params))
                self.assertEqual(
                    _route_after_decide({
                        "decision_saved": True,
                        "intent": params["intent"],
                        "response_mode": params["response_mode"],
                        "role_fit": params["role_fit"],
                        "skip_top_actions": params["skip_top_actions"],
                        "action_confirmation_pending": True,
                    }),
                    "reply",
                )

    def test_role_fit_gate_adjacent_decision_combinations(self):
        """role_fit × intent/mode × 人工原因的单点相邻组合保持门控与稳定原因码。"""

        from workflows.boss.unread.helpers import (
            _action_confirmation_required,
            _skip_top_actions,
            _top_actions_allowed,
        )

        attachment_target = (
            "我们招聘 AI 应用开发工程师，我想要一份您的附件简历，您是否同意"
        )
        attachment_text_target = "我们招聘 AI 应用开发工程师，请把简历发来"
        contact_target = "我们招聘后端开发工程师，请提供一种便于联系的方式"
        tech_target = "我们招聘 AI 应用开发工程师，可以聊聊吗？"
        generic_product = "招聘产品经理，负责需求分析与版本规划。"
        teaching_target = "我们正在招聘英语口语教师，可以聊聊吗？"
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
                "matched_contact_none", contact_target,
                self._output(
                    contact_target, intent="needs_human", mode="none", reply="",
                    sub_intents=["contact_exchange"],
                    human_reason_codes=["contact_exchange_requires_todo"],
                ),
                "matched", "needs_human", "none", "",
                ("contact_exchange_requires_todo",), False,
            ),
            (
                "matched_attachment_detected_from_text", attachment_text_target,
                self._output(
                    attachment_text_target, intent="interested", mode="draft",
                    reply="好的，我可以进一步沟通。",
                    sub_intents=[], human_reason_codes=[],
                ),
                "matched", "needs_human", "human_review", "",
                ("attachment_action_requires_todo",), False,
            ),
            (
                "matched_declined", tech_target,
                self._output(
                    tech_target, intent="declined", mode="draft", reply="收到，谢谢。",
                    sub_intents=[], human_reason_codes=[],
                ),
                "matched", "declined", "draft", "收到，谢谢", (), True,
            ),
            (
                "matched_rejected", tech_target,
                self._output(
                    tech_target, intent="rejected", mode="none", reply="",
                    sub_intents=[], human_reason_codes=[],
                ),
                "matched", "rejected", "none", "", (), True,
            ),
            (
                "uncertain_declined", generic_product,
                self._output(
                    generic_product, intent="declined", mode="draft",
                    reply="收到，谢谢。", sub_intents=[], human_reason_codes=[],
                ),
                "uncertain", "declined", "draft", "收到，谢谢", (), True,
            ),
            (
                "uncertain_rejected", generic_product,
                self._output(
                    generic_product, intent="rejected", mode="none", reply="",
                    sub_intents=[], human_reason_codes=[],
                ),
                "uncertain", "rejected", "none", "", (), True,
            ),
            (
                "mismatch_rejected", teaching_target,
                self._output(
                    teaching_target, intent="rejected", mode="none", reply="",
                    sub_intents=[], human_reason_codes=[],
                ),
                "mismatch", "rejected", "none", "", (), True,
            ),
        )
        for (
            name, target, output, expected_role, expected_intent,
            expected_mode, expected_reply, expected_codes, expected_skip,
        ) in cases:
            with self.subTest(case=name):
                result = self._decide(self._tech_profile(), target, output)
                self.assertTrue(result.valid, result.error_code)
                decision = result.decision
                self.assertEqual(decision.role_fit, expected_role)
                self.assertEqual(decision.intent, expected_intent)
                self.assertEqual(decision.response_mode, expected_mode)
                self.assertEqual(decision.reply_text, expected_reply)
                self.assertEqual(decision.human_reason_codes, expected_codes)
                self.assertEqual(decision.skip_top_actions, expected_skip)

                parameters = {
                    "skip_top_actions": decision.skip_top_actions,
                    "role_fit": decision.role_fit,
                    "intent": decision.intent,
                    "response_mode": decision.response_mode,
                    "human_reason_codes": list(decision.human_reason_codes),
                }
                self.assertEqual(_skip_top_actions(parameters), expected_skip)
                confirmation = _action_confirmation_required(parameters)
                self.assertEqual(
                    confirmation,
                    decision.intent == "needs_human"
                    and not decision.skip_top_actions,
                )
                self.assertEqual(
                    _top_actions_allowed({
                        **parameters,
                        "action_confirmation_pending": confirmation,
                    }),
                    not expected_skip,
                )

    def test_followup_inline_request_card_keeps_conversation_role_context(self):
        """非目标岗位后续仅交换微信/附件请求卡仍不 matched，匹配技术岗同卡片保持正常。"""

        from workflows.boss.unread.helpers import (
            _action_confirmation_required,
            _skip_top_actions,
            _top_actions_allowed,
        )
        from workflows.boss.unread_graph import _route_after_decide
        from workflows.boss.unread_messages import _model_result

        cards = (
            (
                "我想要和您交换微信，您是否同意\n拒绝\n同意",
                ["contact_exchange"],
                ["contact_exchange_requires_todo"],
            ),
            (
                "我想要一份您的附件简历，您是否同意\n拒绝\n同意",
                ["attachment"],
                ["attachment_action_requires_todo"],
            ),
        )
        non_target_contexts = (
            {"title": "销售经理/主管", "company": "虚构示例有限公司"},
            {"title": "英语培训讲师", "company": "虚构示例教育有限公司"},
            {"title": "客服专员", "company": "虚构示例服务有限公司"},
            {"title": "社群运营", "company": "虚构示例运营有限公司"},
        )
        for card, sub_intents, reason_codes in cards:
            output = self._output(
                card, intent="needs_human", mode="human_review", reply="",
                sub_intents=sub_intents, human_reason_codes=reason_codes,
            )
            for job_context in non_target_contexts:
                with self.subTest(card=card, job_context=job_context):
                    result = self._decide(
                        self._tech_profile(), card, output, job_context=job_context,
                    )
                    self.assertTrue(result.valid, result.error_code)
                    decision = result.decision
                    self.assertEqual(decision.role_fit, "mismatch")
                    self.assertEqual(decision.intent, "declined")
                    self.assertEqual(decision.response_mode, "draft")
                    self.assertEqual(decision.human_reason_codes, ("role_mismatch",))
                    self.assertTrue(decision.skip_top_actions)
                    self.assertEqual(decision.reply_text, _ROLE_MISMATCH_REFUSAL)
                    state = {
                        "decision_saved": True,
                        "intent": decision.intent,
                        "response_mode": decision.response_mode,
                        "role_fit": decision.role_fit,
                        "skip_top_actions": decision.skip_top_actions,
                        "action_confirmation_pending": True,
                    }
                    self.assertFalse(_top_actions_allowed(state))
                    self.assertEqual(_route_after_decide(state), "reply")
                    params, _text = _model_result(
                        self._view(card), self._tech_profile(), self._settings(),
                        "hr-1", "disclosed",
                        transport=self._transport(output), prompt_dir=None,
                        decision_adapter=decide_hr_intent, job_context=job_context,
                    )
                    self.assertEqual(params["role_fit"], "mismatch")
                    self.assertTrue(params["skip_top_actions"])
                    self.assertTrue(_skip_top_actions(params))
                    self.assertFalse(_action_confirmation_required(params))

            # 缺少岗位上下文时纯请求卡也不再默认 matched，保守转人工并跳过顶部动作。
            without_context = self._decide(self._tech_profile(), card, output)
            self.assertTrue(without_context.valid, without_context.error_code)
            decision = without_context.decision
            self.assertEqual(decision.role_fit, "uncertain")
            self.assertEqual(decision.intent, "needs_human")
            self.assertEqual(decision.response_mode, "human_review")
            self.assertTrue(decision.skip_top_actions)
            params, _text = _model_result(
                self._view(card), self._tech_profile(), self._settings(),
                "hr-1", "disclosed",
                transport=self._transport(output), prompt_dir=None,
                decision_adapter=decide_hr_intent,
            )
            self.assertEqual(params["role_fit"], "uncertain")
            self.assertTrue(params["skip_top_actions"])
            self.assertTrue(_skip_top_actions(params))
            self.assertFalse(_action_confirmation_required(params))

            for job_context in (
                {"title": "AI 应用开发工程师", "company": "虚构示例科技有限公司"},
                {"title": "高性能计算工程师", "company": "虚构示例科技有限公司"},
            ):
                with self.subTest(card=card, matched_context=job_context):
                    result = self._decide(
                        self._tech_profile(), card, output, job_context=job_context,
                    )
                    self.assertTrue(result.valid, result.error_code)
                    decision = result.decision
                    self.assertEqual(decision.role_fit, "matched")
                    self.assertEqual(decision.intent, "needs_human")
                    self.assertEqual(decision.response_mode, "human_review")
                    self.assertEqual(list(decision.human_reason_codes), reason_codes)
                    self.assertFalse(decision.skip_top_actions)
                    params, _text = _model_result(
                        self._view(card), self._tech_profile(), self._settings(),
                        "hr-1", "disclosed",
                        transport=self._transport(output), prompt_dir=None,
                        decision_adapter=decide_hr_intent, job_context=job_context,
                    )
                    self.assertEqual(params["role_fit"], "matched")
                    self.assertFalse(params["skip_top_actions"])
                    self.assertFalse(_skip_top_actions(params))
                    self.assertTrue(_action_confirmation_required(params))
                    state = {
                        "decision_saved": True,
                        "intent": decision.intent,
                        "response_mode": decision.response_mode,
                        "role_fit": decision.role_fit,
                        "skip_top_actions": decision.skip_top_actions,
                        "action_confirmation_pending": True,
                    }
                    self.assertTrue(_top_actions_allowed(state))
                    self.assertEqual(_route_after_decide(state), "review_top_entries")

            # 匹配岗位同卡片但混入其他受保护原因时仍阻止全部顶部动作。
            mixed = self._output(
                card, intent="needs_human", mode="human_review", reply="",
                sub_intents=sub_intents,
                human_reason_codes=[*reason_codes, "other_review_required"],
            )
            result = self._decide(
                self._tech_profile(), card, mixed,
                job_context={"title": "AI 应用开发工程师", "company": "虚构示例科技有限公司"},
            )
            self.assertTrue(result.valid, result.error_code)
            self.assertEqual(result.decision.role_fit, "matched")
            self.assertTrue(result.decision.skip_top_actions)

    def test_clear_low_salary_without_technical_content_is_guarded(self):
        """岗位薪资上限低于期望且无目标技术内容时不自动 interested。"""

        target = "岗位薪资15K到35K，可以聊聊吗？"
        output = self._output(target, reply="好的，我很感兴趣。")
        result = self._decide(self._tech_profile_with_floor(), target, output)
        self.assertTrue(result.valid, result.error_code)
        decision = result.decision
        self.assertEqual(decision.intent, "declined")
        self.assertEqual(decision.response_mode, "draft")
        self.assertEqual(decision.role_fit, "mismatch")
        self.assertEqual(decision.human_reason_codes, ("below_salary_floor",))
        self.assertTrue(decision.skip_top_actions)
        self.assertNotIn("愿意", decision.reply_text)

    def test_model_error_result_marks_role_fit_uncertain_and_skips_top_actions(self):
        """解析失败/未知结果透传不确定与 skip_top_actions，避免默认授权误发资料。"""

        from workflows.boss.unread_messages import _model_result

        adapter_calls = []

        def failing_adapter(*_args, **_kwargs):
            """返回稳定解析错误，模拟模型输出不可用。"""
            adapter_calls.append(1)
            return unread_decision_result()

        def unread_decision_result():
            """构造无有效决定的结果对象。"""
            from workflows.boss.hr_decision import HrDecisionResult
            return HrDecisionResult(error_code="model_schema_invalid")

        params, text = _model_result(
            self._view("您好，可以聊聊吗？"),
            self._tech_profile(),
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
