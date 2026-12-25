"""验证 B2 顶部入口标签分类与职位沟通开始的合成回归。"""

from __future__ import annotations

import tempfile
import unittest

from actions.boss import (
    BossActionError,
    BossActions,
    JobRef,
    messages,
    shortcuts,
)
from actions.device.trace import TraceContext
from tests.support.clock import ClockTestCase
from tests.support.factories import device_context

from tests.test_boss_messages.helpers import (
    _send_chat_xml,
    _job_detail_xml,
    _continue_job_dialog_xml,
    _FakeDevice,
)


class BossMessagesConversationStartTests(ClockTestCase):
    """覆盖顶部入口标签分类及 start_conversation 的身份、确认框与联系人语义。"""

    def test_top_entry_xml_states_require_unique_known_labels(self) -> None:
        """三入口标签明确且唯一时按真实工具栏顺序分类，否则全体回退 unknown。"""

        xml = (
            '<hierarchy><node resource-id="toolbar">'
            '<node resource-id="mTextView" text="换电话" />'
            '<node resource-id="mTextView" text="换微信" />'
            '<node resource-id="mTextView" text="发简历" />'
            '</node></hierarchy>'
        )
        self.assertEqual(shortcuts.classify_top_entry_labels(xml), {
            "resume": "executable", "wechat": "executable", "phone": "executable",
        })
        requested = xml.replace('text="换微信"', 'text="请求中"')
        self.assertEqual(shortcuts.classify_top_entry_labels(requested)["wechat"], "requested")
        self.assertEqual(shortcuts.classify_top_entry_labels(xml.replace('text="换电话"', '')), {
            "resume": "unknown", "wechat": "unknown", "phone": "unknown",
        })
        self.assertEqual(shortcuts.classify_top_entry_labels(
            xml.replace('</node></hierarchy>',
                        '<node resource-id="mTextView" text="换电话" /></node></hierarchy>')),
            {"resume": "unknown", "wechat": "unknown", "phone": "unknown"})

    def test_start_conversation_verifies_job_and_distinguishes_existing_session(self) -> None:
        """核对详情和聊天身份，并把继续沟通与平台前置消息单独记录。"""

        ref = JobRef(title="后端工程师", company="示例公司", recruiter="张三")
        chat = _send_chat_xml(outbound=("平台自动招呼",))
        chat = chat.replace('direction="outbound" type="text"', 'direction="system" type="text"', 1)
        with device_context(_FakeDevice, [_job_detail_xml(action="继续沟通"), chat], name='b2-existing-conversation') as (trace, device):
            result = BossActions(device).start_conversation(ref, timeout_s=2.0)

        self.assertEqual(result.mode, "existing_conversation")
        self.assertEqual(result.ref.contact, "张三")
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 1)
        self.assertEqual(result.initial_messages[0].direction, messages.MessageDirection.SYSTEM)

    def test_start_conversation_requires_dialog_confirmation(self) -> None:
        """已沟通过职位须经明确确认；聊天联系人与详情不同不再拦截沟通。"""

        dialog = (
            '<hierarchy><node resource-id="dialog" text="已沟通过"/>'
            '<node resource-id="confirm_continue" clickable="true" text="继续沟通" '
            'bounds="[300,1000][800,1200]"/></hierarchy>'
        )
        ref = JobRef(title="后端工程师", company="示例公司", recruiter="张三")
        with device_context(_FakeDevice, [_job_detail_xml(action="继续沟通"), dialog, _send_chat_xml()], name='b2-confirm') as (trace, device):
            result = BossActions(device).start_conversation(ref, timeout_s=2.0)

        self.assertEqual(result.mode, "existing_conversation")
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)

        with device_context(_FakeDevice, [_job_detail_xml(), _send_chat_xml(contact="另一位联系人")], name='b2-contact-display') as (trace, device):
            result = BossActions(device).start_conversation(ref, timeout_s=2.0)
        self.assertEqual(result.mode, "new_contact")
        self.assertEqual(result.ref.contact, "另一位联系人")
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 1)

    def test_start_conversation_shares_agency_role_and_client_company_semantics(self) -> None:
        """B2 沟通前与 B1 共用“人才经纪人”和“客户公司：”语义，代理机构不冒充公司。"""

        ref = JobRef(title="合成职位甲", company="星海客户公司", recruiter="林青")
        detail = _job_detail_xml(
            title="合成职位甲", company="客户公司：星海客户公司",
            recruiter="林青", boss_title="代理机构 • 人才经纪人",
        )
        chat = _send_chat_xml(contact="林青", company="星海客户公司", job="合成职位甲")
        with device_context(_FakeDevice, [detail, chat], name='b2-agency-identity') as (trace, device):
            result = BossActions(device).start_conversation(ref, timeout_s=2.0)

        self.assertEqual(result.mode, "new_contact")
        self.assertEqual(result.ref.contact, "林青")
        self.assertEqual(result.ref.company, "星海客户公司")
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 1)

    def test_start_conversation_uses_detail_display_without_list_comparison(self) -> None:
        """详情联系人/客户公司与列表不同时不再在沟通前拦截，以详情实读进入沟通。"""

        ref = JobRef(title="合成职位甲", company="星海客户公司", recruiter="林青")
        cases = (
            ("contact", "周岚", "星海客户公司", dict(
                title="合成职位甲", company="客户公司：星海客户公司",
                recruiter="周岚", boss_title="代理机构 • 人才经纪人",
            )),
            ("company", "林青", "另一家客户公司", dict(
                title="合成职位甲", company="客户公司：另一家客户公司",
                recruiter="林青", boss_title="代理机构 • 人才经纪人",
            )),
        )
        for field, contact, company, overrides in cases:
            with self.subTest(field=field), tempfile.TemporaryDirectory() as log_dir:
                detail = _job_detail_xml(**overrides)
                chat = _send_chat_xml(contact=contact, company=company, job="合成职位甲")
                trace = TraceContext.create("b2-agency-detail", log_dir=log_dir)
                device = _FakeDevice(trace, [detail, chat])
                result = BossActions(device).start_conversation(ref, timeout_s=2.0)

            self.assertEqual(result.mode, "new_contact")
            self.assertEqual(result.ref.contact, contact)
            self.assertEqual(result.ref.company, company)
            self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 1)

    def test_start_conversation_resolves_contact_from_verified_detail_or_chat(self) -> None:
        """列表缺招聘者时，用已核验详情招聘者补齐联系人；聊天同人时也采用该联系人。"""

        ref = JobRef(title="合成职位甲", company="星海客户公司")
        for include_contact in (False, True):
            with self.subTest(include_contact=include_contact), tempfile.TemporaryDirectory() as log_dir:
                detail = _job_detail_xml(
                    title="合成职位甲", company="星海客户公司", recruiter="林青",
                )
                chat = _send_chat_xml(
                    company="星海客户公司", job="合成职位甲",
                    contact="林青", include_contact=include_contact,
                )
                trace = TraceContext.create("b2-detail-contact", log_dir=log_dir)
                device = _FakeDevice(trace, [detail, chat])
                result = BossActions(device).start_conversation(ref, timeout_s=2.0)

            self.assertEqual(result.mode, "new_contact")
            self.assertEqual(result.ref.contact, "林青")
            self.assertEqual(result.ref.company, "星海客户公司")
            self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 1)

    def test_start_conversation_rejects_contact_less_success_without_verified_recruiter(self) -> None:
        """列表、详情和聊天都没有联系人时不得返回无联系人成功对象。"""

        ref = JobRef(title="合成职位甲", company="星海客户公司")
        detail = _job_detail_xml(
            title="合成职位甲", company="星海客户公司", include_recruiter=False,
        )
        chat = _send_chat_xml(
            company="星海客户公司", job="合成职位甲", include_contact=False,
        )
        with device_context(_FakeDevice, [detail, chat], name='b2-contact-unavailable') as (trace, device):
            with self.assertRaises(BossActionError) as raised:
                BossActions(device).start_conversation(ref, timeout_s=2.0)

        self.assertEqual(raised.exception.reason, "identity_unavailable")
        self.assertTrue(raised.exception.effect_may_have_occurred)
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 1)

    def test_start_conversation_accepts_chat_contact_different_from_detail(self) -> None:
        """聊天联系人与详情招聘者不同时以聊天头实读联系人为准，不再拦截沟通。"""

        ref = JobRef(title="合成职位甲", company="星海客户公司")
        detail = _job_detail_xml(
            title="合成职位甲", company="星海客户公司", recruiter="林青",
        )
        chat = _send_chat_xml(
            company="星海客户公司", job="合成职位甲", contact="周岚",
        )
        with device_context(_FakeDevice, [detail, chat], name='b2-contact-display') as (trace, device):
            result = BossActions(device).start_conversation(ref, timeout_s=2.0)

        self.assertEqual(result.mode, "new_contact")
        self.assertEqual(result.ref.contact, "周岚")
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 1)

    def test_start_conversation_accepts_real_new_job_confirmation_phrase(self) -> None:
        """按真实新职位提示文案选择唯一“沟通新职位”控件并区分新沟通。"""

        ref = JobRef(title="后端工程师", company="示例公司", recruiter="张三")
        with device_context(_FakeDevice, [
                _job_detail_xml(action="继续沟通"), _continue_job_dialog_xml(),
                _send_chat_xml(),
            ], name='b2-new-job-confirm') as (trace, device):
            result = BossActions(device).start_conversation(ref, timeout_s=10.0)

        self.assertEqual(result.mode, "new_job_contact")
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)

    def test_start_conversation_confirms_late_continue_job_dialog(self) -> None:
        """点击继续沟通后异步出现的确认框仍被唯一确认，不把聊天页误当可输入。"""

        ref = JobRef(title="后端工程师", company="示例公司", recruiter="张三")
        with device_context(_FakeDevice, [
                _job_detail_xml(action="继续沟通"), _send_chat_xml(),
            ], name='b2-late-new-job-confirm') as (trace, device):
            device.dump_snapshots = [
                _job_detail_xml(action="继续沟通"),
                _send_chat_xml(),
                _continue_job_dialog_xml(),
                _send_chat_xml(),
            ]
            result = BossActions(device).start_conversation(ref, timeout_s=10.0)

        self.assertEqual(result.mode, "new_job_contact")
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)


if __name__ == "__main__":
    unittest.main()
