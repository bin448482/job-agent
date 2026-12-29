"""用虚构画像验证单文件简历的分组、事实披露、转义与确定性。"""

from html import escape
from html.parser import HTMLParser
from itertools import product
import json
from pathlib import Path
import re
import unittest

from pydantic import ValidationError

from llm import (
    ResumeData,
    ResumeEntry,
    apply_resume_data,
    diff_resume_data,
    facts_from_resume_data,
    render_resume_html,
    resume_data_from_profile,
    supplement_questions,
)
from llm.preflight import load_profile
from llm.preflight import _is_pointer_fact
from llm.schemas import HrPreferences, Profile, ProfileFact


def _fact(fact_id: str, **overrides) -> ProfileFact:
    """构造可答的虚构事实，允许测试覆盖板块、顺序和披露状态。"""

    values = {
        "id": fact_id,
        "topic": f"虚构主题 {fact_id}",
        "text": f"虚构事实 {fact_id}",
        "handling": "answerable",
        "source_revision": 1,
    }
    values.update(overrides)
    return ProfileFact(**values)


def _profile(*facts: ProfileFact) -> Profile:
    """构造不含真实资料的完整画像，只将传入事实用于渲染。"""

    return Profile(
        schema_version=1,
        source={"kind": "fact_list_markdown", "revision": 1},
        identity={
            "disclosure": "虚构示例智能体代聊",
            "first_reply_order": "answer_then_disclose",
        },
        keeps_contact=False,
        new_job_greeting="虚构招呼，不属于简历事实",
        salary_floor_k=1,
        facts=list(facts),
    )


class _DocumentParser(HTMLParser):
    """记录成品的实际标签、属性与文本，区分转义文字和活动 HTML。"""

    def __init__(self):
        """初始化标准库解析器和待断言的文档记录。"""

        super().__init__()
        self.elements = []
        self.text = []

    def handle_starttag(self, tag, attrs):
        """收集真实元素和属性，用于核对结构和资源引用。"""

        self.elements.append((tag, dict(attrs)))

    def handle_data(self, data):
        """收集实体还原后的文字，用于核对用户输入原样保留。"""

        self.text.append(data)


class ResumeHtmlTests(unittest.TestCase):
    """覆盖 HTML 简历独立于模型投影的展示合同。"""

    def test_section_order_and_unassigned_facts(self):
        """输入板块可乱序，未指定板块与显式 other 均进入最后一节。"""

        profile = _profile(
            _fact("unassigned"),
            _fact("other", section="other"),
            _fact("award", section="award"),
            _fact("skill", section="skill"),
            _fact("project", section="project"),
            _fact("experience", section="experience"),
            _fact("education", section="education"),
            _fact("summary", section="summary"),
        )
        result = render_resume_html(profile)
        parser = _DocumentParser()
        parser.feed(result)
        self.assertEqual(
            [attrs["id"] for tag, attrs in parser.elements if tag == "section"],
            ["summary", "education", "experience", "project", "skill", "award", "other"],
        )
        other = result.split('<section id="other">')[1]
        self.assertIn("虚构事实 unassigned", other)
        self.assertIn("虚构事实 other", other)

    def test_fact_order_is_stable_and_none_follows_explicit_orders(self):
        """零、大整数与重复顺序均正确处理，未设置顺序的事实保留原序。"""

        profile = _profile(
            _fact("none_first", section="skill"),
            _fact("tie_first", section="skill", order=2),
            _fact("large", section="skill", order=10**20),
            _fact("zero", section="skill", order=0),
            _fact("tie_second", section="skill", order=2),
            _fact("none_second", section="skill"),
        )
        result = render_resume_html(profile)
        expected = ["zero", "tie_first", "tie_second", "large", "none_first", "none_second"]
        positions = [result.index(f"虚构事实 {key}</p>") for key in expected]
        self.assertEqual(positions, sorted(positions))

    def test_excludes_restricted_and_pointer_facts(self):
        """权限和共享指针规则排除整条事实，可答的可迁移事实仍展示。"""

        excluded = [
            _fact("internal", handling="internal_only", section="summary"),
            _fact("unconfirmed", handling="needs_human", section="education"),
            _fact("resume_pointer", text="以简历为准", section="experience"),
            _fact("attachment_pointer", text="详见附件", section="project"),
            _fact("casefold_pointer", text="  MY_RESUME  ", section="award"),
        ]
        profile = _profile(*excluded, _fact("transfer", kind="transfer", section="skill"))
        result = render_resume_html(profile)
        for fact in excluded:
            with self.subTest(fact=fact.id):
                self.assertNotIn(escape(fact.topic), result)
                self.assertNotIn(escape(fact.text), result)
        self.assertIn("虚构事实 transfer", result)
        self.assertEqual(result.count("<section "), 1)

    def test_omits_empty_sections_and_other_profile_fields(self):
        """空画像仅保留通用标题；有事实时也不带入代聊披露或固定招呼。"""

        for template, facts in product(
            ("default", "timeline", "modern"), ((), (_fact("visible", section="skill"),)),
        ):
            with self.subTest(template=template, has_facts=bool(facts)):
                profile = _profile(*facts)
                result = render_resume_html(profile, template=template)
                self.assertIn("<title>个人简历</title>", result)
                self.assertIn("<h1>个人简历</h1>", result)
                self.assertNotIn(profile.identity.disclosure, result)
                self.assertNotIn(profile.new_job_greeting, result)
                self.assertEqual(result.count("<h2>"), len(facts))
                self.assertEqual(result.count("<section "), len(facts))

    def test_escapes_topics_and_text_as_literal_content(self):
        """脚本与伪造图片等输入只显示为文字，双引号和单引号同样转义。"""

        topic = '<script>alert("虚构")</script> & \'主题\''
        value = '<img src="https://example.test/avatar.png" onerror="alert(1)">\nA & B'
        for template in ("default", "timeline", "modern"):
            with self.subTest(template=template):
                result = render_resume_html(
                    _profile(_fact("escaped", topic=topic, text=value)), template=template,
                )
                self.assertIn(f"<h3>{escape(topic)}</h3>", result)
                self.assertIn(f"<p>{escape(value)}</p>", result)
                parser = _DocumentParser()
                parser.feed(result)
                self.assertIn(topic, parser.text)
                self.assertIn(value, parser.text)
                self.assertFalse({"script", "img"} & {tag for tag, _ in parser.elements})

    def test_document_is_self_contained_html(self):
        """语言、编码与内联样式齐全，文本中的 URL 不创建资源或活动链接。"""

        result = render_resume_html(_profile(_fact(
            "resource_text", text="虚构资料 https://example.test 与 http://example.test",
        )))
        self.assertTrue(result.startswith("<!DOCTYPE html>\n"))
        self.assertTrue(result.endswith("</html>\n"))
        parser = _DocumentParser()
        parser.feed(result)
        self.assertIn(("html", {"lang": "zh-CN"}), parser.elements)
        self.assertIn(("meta", {"charset": "UTF-8"}), parser.elements)
        self.assertEqual(sum(tag == "style" for tag, _ in parser.elements), 1)
        for tag, attrs in parser.elements:
            with self.subTest(tag=tag):
                self.assertNotIn(tag, {"script", "link", "img", "iframe", "object", "embed", "a"})
                self.assertFalse({"src", "href", "srcset"} & attrs.keys())
        css = result.split("<style>\n")[1].split("</style>")[0].lower()
        self.assertNotIn("@import", css)
        self.assertNotIn("url(", css)

    def test_render_is_deterministic_and_does_not_mutate_profile(self):
        """同一画像两次渲染的 UTF-8 字节一致，输入事实和值不改变。"""

        profile = _profile(_fact("later", order=3), _fact("earlier", order=0))
        before = profile.model_dump()
        first = render_resume_html(profile)
        self.assertEqual(first.encode("utf-8"), render_resume_html(profile).encode("utf-8"))
        self.assertEqual(profile.model_dump(), before)

    def test_synthetic_example_loads_and_renders(self):
        """仅加载受版本控制的虚构模板，确认可答事实展示且内部备注不泄露。"""

        path = Path(__file__).resolve().parents[1] / "llm" / "profile" / "profile.example.json"
        loaded = load_profile(path)
        self.assertTrue(loaded.valid)
        result = render_resume_html(loaded.profile)
        self.assertIn("虚构示例：流程整理与记录归档", result)
        self.assertIn("<section ", result)
        self.assertNotIn("虚构示例：只供人工判断", result)
        self.assertNotIn("以简历为准", result)

    def test_golden_profiles_render_expected_facts(self):
        """复用合成黄金数据验证完整七板块和无奖项场景的可展示事实及顺序。"""

        path = Path(__file__).parent / "testdata" / "resume_profile_golden.json"
        golden = json.loads(path.read_text(encoding="utf-8"))
        for template, case in product(("default", "timeline", "modern"), golden["cases"]):
            with self.subTest(template=template, case=case["id"]):
                profile = Profile.model_validate({
                    **golden["profile"],
                    "facts": [fact for fact in golden["profile"]["facts"]
                              if fact["id"] not in case["omit_fact_ids"]],
                })
                before = profile.model_dump()
                result = render_resume_html(profile, template=template)
                parser = _DocumentParser()
                parser.feed(result)
                self.assertEqual(
                    [attrs["id"] for tag, attrs in parser.elements if tag == "section"],
                    case["expected_sections"],
                )
                facts = {fact.id: fact for fact in profile.facts}
                for section, expected_ids in golden["expected_fact_ids_by_section"].items():
                    if section not in case["expected_sections"]:
                        self.assertNotIn(f'<section id="{section}">', result)
                        continue
                    content = result.split(f'<section id="{section}">')[1].split("</section>")[0]
                    self.assertEqual(content.count("<article>"), len(expected_ids))
                    positions = []
                    for fact_id in expected_ids:
                        fact = facts[fact_id]
                        positions.append(content.index(f"<h3>{escape(fact.topic)}</h3>"))
                        self.assertIn(f"<p>{escape(fact.text)}</p>", content)
                    self.assertEqual(positions, sorted(positions))
                for fact in golden["profile"]["facts"]:
                    if fact["id"] in golden["excluded_fact_ids"] + case["omit_fact_ids"]:
                        self.assertNotIn(escape(fact["topic"]), result)
                        self.assertNotIn(escape(fact["text"]), result)
                self.assertIn("&lt;script&gt;", result)
                self.assertEqual(
                    result.encode("utf-8"),
                    render_resume_html(profile, template=template).encode("utf-8"),
                )
                self.assertEqual(profile.model_dump(), before)
                self.assertEqual(sum(tag == "style" for tag, _ in parser.elements), 1)
                self.assertNotRegex(result.lower(), r"https?://|<script\b|@import|url\(")
                for tag, attrs in parser.elements:
                    self.assertNotIn(tag, {"script", "link", "img", "iframe", "object", "embed", "a"})
                    self.assertFalse({"src", "href", "srcset"} & attrs.keys())
                if template != "default":
                    self.assertIn("size: A4", result)
                    self.assertIn('"Microsoft YaHei", "PingFang SC", "Source Han Sans SC"', result)
                    self.assertIn("line-height: 1.7; text-align: left;", result)
                    self.assertNotRegex(result, r"justify|uppercase|letter-spacing")
                if template == "modern":
                    self.assertIn("display: grid", result)
                    self.assertIn("#education, #skill, #award { grid-column: 1;", result)
                elif template == "timeline":
                    self.assertIn("border-left: 2px solid", result)
                    self.assertIn("article::before", result)

    def test_default_template_preserves_existing_structure_and_styles(self):
        """无参数与显式 default 一致，保留旧标题、单栏结构及原样样式片段。"""

        profile = _profile(_fact("legacy", topic="虚构旧主题", text="虚构旧内容", section="project"))
        result = render_resume_html(profile)
        self.assertEqual(result.encode("utf-8"), render_resume_html(profile, template="default").encode("utf-8"))
        self.assertIn("font-family: sans-serif; line-height: 1.6;", result)
        self.assertIn("main { max-width: 800px; margin: 32px auto; padding: 40px; background: #fff; }", result)
        self.assertIn("h2, h3 { break-after: avoid; }", result)
        self.assertEqual(result.split("<body>\n")[1], (
            '<main>\n<h1>个人简历</h1>\n<section id="project">\n<h2>项目经历</h2>\n'
            '<article>\n<h3>虚构旧主题</h3>\n<p>虚构旧内容</p>\n</article>\n'
            '</section>\n</main>\n</body>\n</html>\n'
        ))

    def test_unknown_template_has_stable_reason_code(self):
        """未知版式不能静默降级为默认版式，调用方可按原因码处理。"""

        for template in ("unknown", "Default", ""):
            with self.subTest(template=template):
                with self.assertRaisesRegex(ValueError, "^resume_template_unknown$"):
                    render_resume_html(_profile(), template=template)


class ResumeDataTests(unittest.TestCase):
    """覆盖 ResumeData 投影、确认回写、版本更新和缺失事实追问。"""

    def test_golden_profile_projects_ordered_answerable_entries_and_round_trips(self):
        """黄金画像只输出可答非指针事实，且 JSON 可由严格合同回读。"""

        path = Path(__file__).parent / "testdata" / "resume_profile_golden.json"
        golden = json.loads(path.read_text(encoding="utf-8"))
        profile = Profile.model_validate(golden["profile"])
        data = resume_data_from_profile(profile)
        self.assertEqual(data.revision, profile.source.revision)
        self.assertEqual(
            [entry.section for entry in data.entries],
            sorted((entry.section for entry in data.entries), key=(
                "summary", "education", "experience", "project", "skill", "award", "other",
            ).index),
        )
        expected_ids = [fact.id for fact in profile.facts
                        if fact.handling == "answerable" and not _is_pointer_fact(fact.text)]
        self.assertEqual({entry.id for entry in data.entries}, set(expected_ids))
        for section in dict.fromkeys(entry.section for entry in data.entries):
            expected_section_ids = [fact.id for _, fact in sorted(
                ((index, fact) for index, fact in enumerate(profile.facts)
                 if fact.handling == "answerable" and not _is_pointer_fact(fact.text)
                 and (fact.section or "other") == section),
                key=lambda row: (row[1].order is None,
                                 row[1].order if row[1].order is not None else 0, row[0]),
            )]
            self.assertEqual([entry.id for entry in data.entries if entry.section == section],
                             expected_section_ids)
        encoded = json.dumps(data.model_dump(mode="json"), ensure_ascii=False)
        self.assertEqual(ResumeData.model_validate_json(encoded), data)

    def test_facts_conversion_requires_timestamp_only_for_confirmed_ids(self):
        """确认项带人工来源和时间，其他项降为待确认且不伪造来源。"""

        data = ResumeData(schema_version=1, revision=4, entries=[
            ResumeEntry(id="confirmed", section="experience", topic="经历", text="虚构经历"),
            ResumeEntry(id="pending", section="skill", topic="技能", text="虚构技能", kind="transfer"),
        ])
        with self.assertRaisesRegex(ValueError, "^human_fact_verification_missing$"):
            facts_from_resume_data(data, confirmed_ids={"confirmed"}, source_revision=5)
        facts = facts_from_resume_data(
            data, confirmed_ids={"confirmed"}, source_revision=5, verified_at="2026-12-11T10:00:00+08:00",
        )
        self.assertEqual((facts[0].handling, facts[0].source, facts[0].verified_at),
                         ("answerable", "human_confirmed", "2026-12-11T10:00:00+08:00"))
        self.assertEqual((facts[1].handling, facts[1].source, facts[1].verified_at),
                         ("needs_human", None, None))
        self.assertEqual((facts[1].kind, facts[1].section), ("transfer", "skill"))

    def test_apply_updates_appends_and_retires_only_removed_resume_ids(self):
        """更新保留稳定 ID，删除只退役旧快照条目且不改其他画像事实。"""

        profile = _profile(
            _fact("alpha", topic="旧主题", text="旧文本", section="experience"),
            _fact("beta", topic="待退役", text="原文保留", section="project"),
            _fact("private_note", topic="内部备注", text="不属于简历 JSON", handling="internal_only"),
        )
        old_data = ResumeData(schema_version=1, revision=1, entries=[
            ResumeEntry(id="alpha", section="experience", topic="旧主题", text="旧文本"),
            ResumeEntry(id="beta", section="project", topic="待退役", text="原文保留"),
        ])
        new_data = ResumeData(schema_version=1, revision=1, entries=[
            ResumeEntry(id="alpha", section="experience", topic="新主题", text="新文本", order=0),
            ResumeEntry(id="gamma", section="skill", topic="新增", text="虚构新技能"),
        ])
        before = profile.model_dump()
        updated = apply_resume_data(
            profile, old_data, new_data, confirmed_ids={"alpha"}, verified_at="2026-12-11T10:00:00+08:00",
        )
        by_id = {fact.id: fact for fact in updated.facts}
        self.assertEqual(updated.source.revision, profile.source.revision + 1)
        self.assertEqual(by_id["alpha"].id, "alpha")
        self.assertEqual((by_id["alpha"].topic, by_id["alpha"].text, by_id["alpha"].handling),
                         ("新主题", "新文本", "answerable"))
        self.assertEqual((by_id["gamma"].handling, by_id["gamma"].source_revision),
                         ("needs_human", updated.source.revision))
        self.assertEqual((by_id["beta"].handling, by_id["beta"].text, by_id["beta"].source_revision),
                         ("internal_only", "原文保留", updated.source.revision))
        self.assertEqual(by_id["private_note"].model_dump(), profile.facts[2].model_dump())
        self.assertEqual(profile.model_dump(), before)

    def test_apply_preserves_preferences_and_identity_behavior(self):
        """apply 回写保留虚构占位 preferences 与身份/披露/招呼配置，不改既有事实降级语义。"""

        preferences = HrPreferences.model_validate({
            "schema_version": 1,
            "role_preferences": {
                "priority": ["example_priority_role"],
                "avoid": ["example_avoid_role"],
                "notes": ["Example placeholder note."],
            },
            "reply_guidance": ["Example placeholder reply preference."],
            "sensitive_topics": ["example_sensitive_topic"],
            "disclosure_note": "Example placeholder disclosure note.",
        })
        profile = _profile(
            _fact("alpha", topic="旧主题", text="旧文本", section="experience"),
            _fact("beta", topic="待退役", text="原文保留", section="project"),
        ).model_copy(update={"preferences": preferences})
        old_data = ResumeData(schema_version=1, revision=1, entries=[
            ResumeEntry(id="alpha", section="experience", topic="旧主题", text="旧文本"),
            ResumeEntry(id="beta", section="project", topic="待退役", text="原文保留"),
        ])
        new_data = ResumeData(schema_version=1, revision=1, entries=[
            ResumeEntry(id="alpha", section="experience", topic="新主题", text="新文本", order=0),
            ResumeEntry(id="gamma", section="skill", topic="新增", text="虚构新技能"),
        ])
        updated = apply_resume_data(
            profile, old_data, new_data, confirmed_ids={"alpha"},
            verified_at="2026-12-11T10:00:00+08:00",
        )
        self.assertEqual(updated.preferences, preferences)
        self.assertEqual(updated.preferences.model_dump(), preferences.model_dump())
        self.assertEqual(updated.identity, profile.identity)
        self.assertEqual(updated.identity.disclosure, profile.identity.disclosure)
        self.assertEqual(updated.new_job_greeting, profile.new_job_greeting)
        self.assertEqual(updated.salary_floor_k, profile.salary_floor_k)
        self.assertEqual(updated.keeps_contact, profile.keeps_contact)
        by_id = {fact.id: fact for fact in updated.facts}
        self.assertEqual((by_id["alpha"].handling, by_id["alpha"].source),
                         ("answerable", "human_confirmed"))
        self.assertEqual((by_id["beta"].handling, by_id["beta"].text),
                         ("internal_only", "原文保留"))
        self.assertEqual(by_id["gamma"].handling, "needs_human")
        plain_profile = _profile(_fact("plain"))
        plain_updated = apply_resume_data(
            plain_profile, resume_data_from_profile(plain_profile),
            resume_data_from_profile(plain_profile), confirmed_ids=set(),
        )
        self.assertIsNone(plain_updated.preferences)

    def test_apply_preserves_selected_existing_facts_without_refreshing_provenance(self):
        """preserved_ids keeps existing facts untouched while default confirmation still downgrades."""

        keep = _fact(
            "keep", handling="answerable", source="human_confirmed",
            verified_at="2026-12-01T09:00:00+08:00", source_revision=1,
        )
        change = _fact(
            "change", handling="answerable", source="human_confirmed",
            verified_at="2026-12-02T09:00:00+08:00", source_revision=1,
        )
        profile = _profile(keep, change)
        old_data = resume_data_from_profile(profile)
        new_data = ResumeData(schema_version=1, revision=1, entries=[
            ResumeEntry(id="keep", section="other", topic=keep.topic, text=keep.text),
            ResumeEntry(id="change", section="other", topic=change.topic, text="更新后合成文本"),
        ])
        default_updated = apply_resume_data(
            profile, old_data, new_data, confirmed_ids={"change"},
            verified_at="2026-12-24T10:00:00+08:00",
        )
        default_facts = {fact.id: fact for fact in default_updated.facts}
        self.assertEqual(default_facts["keep"].handling, "needs_human")
        self.assertEqual(default_facts["change"].handling, "answerable")

        updated = apply_resume_data(
            profile, old_data, new_data, confirmed_ids={"change"},
            verified_at="2026-12-24T10:00:00+08:00", preserved_ids={"keep"},
        )
        facts = {fact.id: fact for fact in updated.facts}
        self.assertEqual(facts["keep"].model_dump(), keep.model_dump())
        self.assertEqual(facts["change"].handling, "answerable")
        self.assertEqual(facts["change"].source, "human_confirmed")
        self.assertEqual(facts["change"].verified_at, "2026-12-24T10:00:00+08:00")
        self.assertEqual(facts["change"].text, "更新后合成文本")
        self.assertEqual(updated.source.revision, 2)

        retired_data = ResumeData(schema_version=1, revision=1, entries=[new_data.entries[1]])
        with self.assertRaisesRegex(ValueError, "^resume_preserve_conflict$"):
            apply_resume_data(
                profile, old_data, retired_data, confirmed_ids={"change"},
                verified_at="2026-12-24T10:00:00+08:00", preserved_ids={"keep"},
            )

    def test_diff_reports_all_categories_in_input_order(self):
        """差异按稳定 ID 分类，类别内部顺序沿用对应快照。"""

        old = ResumeData(schema_version=1, revision=1, entries=[
            ResumeEntry(id="keep", section="skill", topic="技能", text="相同"),
            ResumeEntry(id="change", section="other", topic="旧", text="旧"),
            ResumeEntry(id="remove", section="award", topic="奖项", text="旧奖项"),
        ])
        new = ResumeData(schema_version=1, revision=2, entries=[
            ResumeEntry(id="add", section="summary", topic="新增", text="新项"),
            ResumeEntry(id="change", section="other", topic="新", text="新"),
            ResumeEntry(id="keep", section="skill", topic="技能", text="相同"),
        ])
        diff = diff_resume_data(old, new)
        self.assertEqual((diff.added_ids, diff.updated_ids, diff.removed_ids, diff.unchanged_ids),
                         (("add",), ("change",), ("remove",), ("keep",)))

    def test_supplement_questions_known_unknown_deduplicate_and_filter(self):
        """已知键有具体追问，未知键通用追问，并过滤重复和已可答事实。"""

        profile = _profile(_fact("years_experience", text="相关经验 5 年"))
        questions = supplement_questions([
            "years_experience", "salary_expectation", "salary_expectation",
            "interview_availability", "custom_metric", "bad-key",
        ], profile=profile)
        self.assertEqual([question.fact_id for question in questions], [
            "salary_expectation", "interview_availability", "custom_metric",
        ])
        by_id = {question.fact_id: question for question in questions}
        self.assertIn("范围", by_id["salary_expectation"].question)
        self.assertIn("留待人工", by_id["salary_expectation"].question)
        self.assertIn("时区", by_id["interview_availability"].question)
        self.assertIn("提前", by_id["interview_availability"].question)
        self.assertIn("HR 追问了 custom_metric", by_id["custom_metric"].question)
        self.assertIn("起止", supplement_questions(["years_experience"])[0].question)

    def test_resume_data_rejects_contacts_duplicate_ids_and_overflow(self):
        """交换层沿用画像联系方式禁令，并为重复键和超限提供稳定错误码。"""

        with self.assertRaisesRegex(ValidationError, "profile_contact_data_forbidden"):
            ResumeEntry(id="email_address", section="other", topic="联系", text="demo@example.test")
        entry = ResumeEntry(id="same", section="other", topic="主题", text="虚构事实")
        with self.assertRaisesRegex(ValidationError, "duplicate_resume_entry_id"):
            ResumeData(schema_version=1, revision=0, entries=[entry, entry])
        overflow = [
            ResumeEntry(id=f"entry_{index}", section="other", topic="主题", text="虚构事实")
            for index in range(501)
        ]
        with self.assertRaisesRegex(ValidationError, "resume_data_too_many_entries"):
            ResumeData(schema_version=1, revision=0, entries=overflow)


class ResumeInterviewSkillTests(unittest.TestCase):
    """用标准库检查访谈入口与画像确认规则，避免依赖模型或 YAML 库。"""

    def test_skill_frontmatter_and_profile_confirmation_rules(self):
        """检查现有 YAML 前言的必填字段及三入口汇入同一画像的关键约定。"""

        path = Path(__file__).resolve().parents[1] / "skills" / "resume-interview" / "SKILL.md"
        self.assertTrue(path.is_file())
        document = path.read_text(encoding="utf-8")
        frontmatter = re.match(r"\A---\n(.*?)\n---\n(.*)\Z", document, re.DOTALL)
        self.assertIsNotNone(frontmatter)
        header, body = frontmatter.groups()
        for key in ("id", "name", "description", "supports"):
            self.assertRegex(header, rf"(?m)^{key}:\s*\S")
        self.assertRegex(header, r"(?m)^id: resume-interview$")
        self.assertRegex(header, r"supports:\n(?:  - (?:claude|codex)\n?){2}")
        for rule in (
            "### 入口一：对话式创建",
            "### 入口二：已有简历或资料导入",
            "### 入口三：外部资料导入",
            "该画像是唯一长期事实源",
            "canonical ResumeData 交换副本",
            '新事实默认 `handling="needs_human"`',
            "只有用户确认该事实可用于回答后才改为 `answerable`",
            "## 后续更新与追加",
            "## HR 追问补充闭环",
            "待办仍须通过既有 `inbox reply` 或 `dismiss` 显式处理",
        ):
            self.assertIn(rule, body)


class ResumeSkillAssetTests(unittest.TestCase):
    """检查 skill 引用的路径与 vendor 模板真实存在，避免 LLM 跟到失效引用。"""

    ROOT = Path(__file__).resolve().parents[1]
    SKILL_DIR = ROOT / "skills" / "resume-interview"
    VENDOR = SKILL_DIR / "references" / "vendor" / "offer-toolkit"

    def _skill_text(self) -> str:
        """读取源 skill 正文，供路径与约定断言使用。"""

        return (self.SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")

    def test_referenced_repository_paths_exist(self):
        """SKILL.md 指向的画像合同、渲染器与归档文件都必须存在。"""

        for relative in ("llm/schemas.py", "llm/profile/profile.example.json",
                         "llm/resume_html.py"):
            with self.subTest(path=relative):
                self.assertTrue((self.ROOT / relative).is_file(), relative)
        for relative in (
            "references/sources.md",
            "references/vendor/AGENTS.md",
            "references/vendor/offer-toolkit/LICENSE",
            "references/vendor/offer-toolkit/SKILL.md",
            "references/vendor/offer-toolkit/schema/resume-data.md",
            "references/vendor/offer-toolkit/guides/writing-tips.md",
            "../job-agent-quick-reference/SKILL.md",
        ):
            with self.subTest(path=relative):
                self.assertTrue((self.SKILL_DIR / relative).is_file(), relative)

    def test_documented_template_options_have_files(self):
        """内置版式名称与正文一致，vendor 的 12 套参考模板仍存在。"""

        text = self._skill_text()
        for template in ("default", "timeline", "modern"):
            self.assertIn(f'`template="{template}"`', text)
        for label in ("Classic", "Ledger", "Modern", "Executive", "Timeline",
                      "Atelier", "Swiss", "Editorial", "Photo Corporate",
                      "Photo Minimal"):
            with self.subTest(label=label):
                self.assertIn(label, text)
        templates = sorted((self.VENDOR / "templates").glob("*.html"))
        self.assertEqual(len(templates), 12)
        for path in templates:
            with self.subTest(template=path.name):
                self.assertGreater(path.stat().st_size, 1000)

    def test_vendor_templates_are_self_contained(self):
        """模板自带样式、不含脚本，套用后仍是单文件。"""

        for path in sorted((self.VENDOR / "templates").glob("*.html")):
            body = path.read_text(encoding="utf-8")
            with self.subTest(template=path.name):
                self.assertIn("<style", body)
                self.assertNotRegex(body.lower(), r"<script\b")

    def test_output_path_convention_is_ignored_directory(self):
        """成品路径约定写在忽略目录，避免真实简历被提交。"""

        self.assertIn("data/resume/", self._skill_text())
        gitignore = (self.ROOT / ".gitignore").read_text(encoding="utf-8")
        self.assertRegex(gitignore, r"(?m)^data/")

    def test_golden_profile_validates_and_renders_for_every_documented_entry(self):
        """黄金画像经 pydantic 校验后可渲染，且正文引用的渲染入口真实存在。"""

        golden = json.loads(
            (Path(__file__).parent / "testdata" / "resume_profile_golden.json")
            .read_text(encoding="utf-8"))
        profile = Profile.model_validate(golden["profile"])
        html = render_resume_html(profile)

        self.assertTrue(html.startswith("<!DOCTYPE html>"))
        self.assertIn("</html>", html)
        self.assertNotRegex(html, r"(?i)src=|href=")
        self.assertIn("render_resume_html", self._skill_text())


if __name__ == "__main__":
    unittest.main()
