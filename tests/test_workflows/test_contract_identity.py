"""会话身份现状合同测试：键派生、身份层级、注册复用与匹配边界。"""

import unittest
from hashlib import sha256

from actions.boss.messages import (
    ConversationKind,
    ConversationRef,
    ConversationSummary,
    conversation_identity,
    matches_conversation_ref,
)
from database.models import HRConversation
from database.queries import (
    InboxQueryError,
    boss_conversation_key,
    insert_model,
    transaction,
)
from tests.test_workflows.workflow_test_helpers import make_unread_identity_context
from workflows import records


class ConversationIdentityContractTests(unittest.TestCase):
    """用表驱动覆盖会话身份的允许/拒绝分支与稳定原因码。"""

    def _ctx(self, name: str):
        """建立独立内存库与当前 operation 记录。"""

        return make_unread_identity_context(self, operation_id=f"op-contract-identity-{name}")

    def test_boss_conversation_key_routing_reject_and_stable_digest(self) -> None:
        """按公司+联系人、联系人+职位、联系人+预览路由；缺联系人/预览拒绝且保留大小写。"""

        cases = (
            (
                "company_contact",
                {"company": " 合成公司 ", "contact": " 合成  联系人 ",
                 "preview_hash": "预览哈希", "job": "合成职位"},
                ("contact", "合成公司\x1f合成 联系人"), None,
            ),
            (
                "job_without_company",
                {"company": "   ", "contact": "合成联系人",
                 "preview_hash": "预览哈希", "job": " 合成  职位 "},
                ("jobcontact", "合成联系人\x1f合成 职位"), None,
            ),
            (
                "preview_without_company_or_job",
                {"company": None, "contact": "合成联系人",
                 "preview_hash": "预览哈希", "job": ""},
                ("message", "合成联系人\x1f预览哈希"), None,
            ),
            (
                "missing_contact",
                {"company": "合成公司", "contact": "  ",
                 "preview_hash": "预览哈希", "job": "合成职位"},
                None, "inbox_ref_invalid",
            ),
            (
                "blank_preview_without_company_or_job",
                {"company": None, "contact": "合成联系人",
                 "preview_hash": "  ", "job": None},
                None, "inbox_ref_identity_incomplete",
            ),
            (
                "missing_preview_without_company_or_job",
                {"company": None, "contact": "合成联系人",
                 "preview_hash": None, "job": ""},
                None, "inbox_ref_identity_incomplete",
            ),
        )
        for name, kwargs, expected, error in cases:
            with self.subTest(case=name):
                if error is not None:
                    with self.assertRaises(InboxQueryError) as caught:
                        boss_conversation_key(**kwargs)
                    self.assertEqual(caught.exception.reason, error)
                    continue
                prefix, identity = expected
                digest = sha256(identity.encode("utf-8")).hexdigest()[:32]
                self.assertEqual(
                    boss_conversation_key(**kwargs),
                    f"boss:{prefix}:{digest}",
                )

        # 有公司时职位与预览不参与；大小写保留不折叠。
        base = boss_conversation_key("合成公司", "合成联系人")
        self.assertEqual(
            boss_conversation_key("合成公司", "合成联系人", "另一预览", job="另一职位"),
            base,
        )
        self.assertNotEqual(
            boss_conversation_key("Acme", "Alice"),
            boss_conversation_key("acme", "alice"),
        )

    def test_conversation_identity_levels_and_payload_stable_id_ignored(self) -> None:
        """统一身份按公司+联系人、联系人+职位、联系人+预览顺次定位并忽略旧平台 ID。"""

        ref = ConversationRef.from_payload({
            "stable_id": "legacy-platform-id",
            "contact": " 合成  联系人 ",
            "company": " 合成  公司 ",
            "job": "合成职位",
        })
        cases = (
            ("company_beats_job_and_preview",
             ConversationRef(contact="合成联系人", company="合成公司", job="合成职位",
                             message_id="预览哈希"),
             ("fields", "合成公司", "合成联系人")),
            ("job_without_company",
             ConversationRef(contact="合成联系人", job="合成职位", message_id="预览哈希"),
             ("job", "合成联系人", "合成职位")),
            ("preview_without_company_or_job",
             ConversationRef(contact="合成联系人", message_id="预览哈希"),
             ("message", "合成联系人", "预览哈希")),
            ("missing_contact",
             ConversationRef(contact="  ", company="合成公司", job="合成职位"),
             None),
            ("contact_only_is_incomplete",
             ConversationRef(contact="合成联系人", company=" ", job=" "),
             None),
        )
        self.assertEqual(conversation_identity(ref), ("fields", "合成 公司", "合成 联系人"))
        for name, candidate, expected in cases:
            with self.subTest(case=name):
                self.assertEqual(conversation_identity(candidate), expected)

    def test_matches_conversation_ref_boundaries(self) -> None:
        """身份精确匹配、联系人兼容与跨层预览回退；冲突公司/职位不回退。"""

        summary = ConversationSummary(
            ref=ConversationRef(
                contact="合成联系人", company="合成公司", job="合成职位",
                message_id="预览哈希",
            ),
            kind=ConversationKind.HR,
        )
        summary_without_company = ConversationSummary(
            ref=ConversationRef(
                contact="合成联系人", job="合成职位", message_id="预览哈希",
            ),
            kind=ConversationKind.HR,
        )
        cases = (
            ("same_company_contact_ignores_job_preview",
             summary, ConversationRef(contact="合成联系人", company="合成公司",
                                      job="另一职位", message_id="另一预览"), True),
            ("different_company",
             summary, ConversationRef(contact="合成联系人", company="另一公司"), False),
            ("contact_string_compat",
             summary, "合成联系人", True),
            ("contact_string_mismatch",
             summary, "另一联系人", False),
            ("cross_layer_preview_fallback_matches",
             summary_without_company, ConversationRef(contact="合成联系人",
                                                      message_id="预览哈希"), True),
            ("cross_layer_conflicting_job",
             summary_without_company,
             ConversationRef(contact="合成联系人", job="另一职位", message_id="预览哈希"), False),
            ("cross_layer_conflicting_company",
             summary,
             ConversationRef(contact="合成联系人", company="另一公司",
                             message_id="预览哈希"), False),
            ("missing_preview_breaks_fallback",
             summary_without_company, ConversationRef(contact="合成联系人", job="另一职位"), False),
        )
        for name, current, query, expected in cases:
            with self.subTest(case=name):
                self.assertEqual(matches_conversation_ref(current, query), expected)

    def test_register_boss_hr_derives_reuses_and_rejects_ambiguous_identity(self) -> None:
        """注册按身份层级建键、复用与补全；缺联系人/歧义/旧随机键冲突给出稳定错误码。"""

        prefixes = (
            ("company", ConversationRef(contact="合成联系人", company="合成公司",
                                        job="合成职位", message_id="预览哈希"),
             "boss:contact:"),
            ("job", ConversationRef(contact="合成联系人", job="合成职位",
                                    message_id="预览哈希"),
             "boss:jobcontact:"),
            ("preview", ConversationRef(contact="合成联系人", message_id="预览哈希"),
             "boss:message:"),
        )
        for name, ref, prefix in prefixes:
            with self.subTest(case=name):
                ctx = self._ctx(name)
                key = records.register_boss_hr(ctx, ref)
                self.assertTrue(key.startswith(prefix))
                self.assertEqual(
                    ctx.connection.execute(
                        "SELECT COUNT(*) FROM hr_conversations WHERE platform = 'boss'"
                    ).fetchone()[0],
                    1,
                )
                # 同一身份再次登记复用原行，不因展示职位/预览变化新建。
                again = records.register_boss_hr(ctx, ref)
                self.assertEqual(again, key)
                self.assertEqual(
                    ctx.connection.execute(
                        "SELECT COUNT(*) FROM hr_conversations WHERE platform = 'boss'"
                    ).fetchone()[0],
                    1,
                )

        with self.subTest(case="fill_blanks_only"):
            ctx = self._ctx("fill")
            key = records.register_boss_hr(ctx, ConversationRef(contact="合成联系人", company="合成公司"))
            records.register_boss_hr(ctx, ConversationRef(
                contact="合成联系人", company="合成公司", job="后补职位",
            ))
            row = ctx.connection.execute(
                "SELECT position FROM hr_conversations WHERE conversation_key = ?", (key,)
            ).fetchone()
            self.assertEqual(row["position"], "后补职位")

        with self.subTest(case="saved_key_without_company_reused"):
            ctx = self._ctx("saved-no-company")
            with transaction(ctx.connection):
                insert_model(ctx.connection, HRConversation(
                    conversation_key="boss:jobcontact:legacy-no-company",
                    platform="boss", contact_name="合成联系人", company=None,
                    position="合成职位",
                ))
            key = records.register_boss_hr(
                ctx, ConversationRef(contact="合成联系人", job="另一职位"),
                conversation_key="boss:jobcontact:legacy-no-company",
            )
            self.assertEqual(key, "boss:jobcontact:legacy-no-company")

        with self.subTest(case="saved_key_mismatch_or_company_ambiguous"):
            for name, existing in (
                ("contact_mismatch", HRConversation(
                    conversation_key="boss:jobcontact:legacy-a", platform="boss",
                    contact_name="另一联系人", company=None, position="合成职位",
                )),
                ("company_now_present", HRConversation(
                    conversation_key="boss:contact:legacy-b", platform="boss",
                    contact_name="合成联系人", company="合成公司", position="合成职位",
                )),
            ):
                ctx = self._ctx(f"ambiguous-{name}")
                with transaction(ctx.connection):
                    insert_model(ctx.connection, existing)
                with self.assertRaises(records.RecordError) as caught:
                    records.register_boss_hr(
                        ctx, ConversationRef(contact="合成联系人", job="合成职位"),
                        conversation_key=existing.conversation_key,
                    )
                self.assertEqual(caught.exception.reason, "conversation_identity_ambiguous")

        with self.subTest(case="legacy_observed_key_reuse"):
            ctx = self._ctx("legacy")
            with transaction(ctx.connection):
                insert_model(ctx.connection, HRConversation(
                    conversation_key="boss:observed:legacy-row", platform="boss",
                    contact_name="合成联系人", company="合成公司", position="合成职位",
                ))
            self.assertEqual(
                records.register_boss_hr(ctx, ConversationRef(
                    contact="合成联系人", company="合成公司",
                )),
                "boss:observed:legacy-row",
            )

        with self.subTest(case="duplicate_legacy_rows_ambiguous"):
            ctx = self._ctx("legacy-duplicate")
            with transaction(ctx.connection):
                for suffix in ("a", "b"):
                    insert_model(ctx.connection, HRConversation(
                        conversation_key=f"boss:observed:legacy-{suffix}", platform="boss",
                        contact_name="合成联系人", company=None, position="合成职位",
                    ))
            with self.assertRaises(records.RecordError) as caught:
                records.register_boss_hr(ctx, ConversationRef(
                    contact="合成联系人", job="合成职位",
                ))
            self.assertEqual(caught.exception.reason, "conversation_identity_ambiguous")

        rejections = (
            ("missing_contact", ConversationRef(contact="  "), "conversation_identity_unavailable"),
            ("ambiguous_flag", ConversationRef(contact="合成联系人", company="合成公司",
                                               identity_ambiguous=True),
             "conversation_identity_ambiguous"),
        )
        for name, ref, reason in rejections:
            with self.subTest(case=name):
                ctx = self._ctx(name)
                with self.assertRaises(records.RecordError) as caught:
                    records.register_boss_hr(ctx, ref)
                self.assertEqual(caught.exception.reason, reason)


if __name__ == "__main__":
    unittest.main()
