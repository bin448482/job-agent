"""验证 B2 顶部入口标签分类与职位沟通开始的合成回归。"""

from __future__ import annotations

import tempfile
import unittest
import xml.etree.ElementTree as ET

from actions.boss import (
    BossActionError,
    BossActions,
    JobRef,
    PageKind,
    messages,
    navigation,
    shortcuts,
)
from actions.device.trace import TraceContext
from tests.support.clock import ClockTestCase
from tests.support.factories import device_context
from tests.support.xml import job_match_suggestion_sheet

from tests.test_boss_messages.helpers import (
    _send_chat_xml,
    _chat_xml,
    _generic_overlay_chat_xml,
    _generic_overlay_fields_xml,
    _job_detail_xml,
    _continue_job_dialog_xml,
    _mismatch_detail_xml,
    _job_match_popup_xml,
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

    def _taps(self, device: _FakeDevice) -> list[tuple[int, int]]:
        """提取替身设备记录的按顺序点击坐标。"""

        return [(call[1], call[2]) for call in device.calls if call[0] == "tap"]

    def test_suggestion_detector_ignores_generic_fields_on_chat_and_detail_pages(self) -> None:
        """无不匹配标题时，聊天/详情/普通弹窗的通用字段返回 absent，不误报覆盖层。"""

        chat = _generic_overlay_chat_xml()
        generic_detail = _mismatch_detail_xml(include_popup=False).replace(
            "</hierarchy>", _generic_overlay_fields_xml() + "</hierarchy>",
        )
        ordinary_dialog = (
            '<hierarchy><node resource-id="dialog" text="权限提示"/>'
            '<node resource-id="confirm" clickable="true" text="知道了"/></hierarchy>'
        )
        for name, xml in (
            ("chat", chat),
            ("detail", generic_detail),
            ("dialog", ordinary_dialog),
        ):
            with self.subTest(name=name):
                self.assertEqual(
                    navigation.job_match_suggestion_dialog(ET.fromstring(xml)).status,
                    "absent",
                )

    def test_start_conversation_chat_with_generic_overlay_fields_succeeds(self) -> None:
        """点击立即沟通成功进入含通用字段的聊天页时继续成功，不误判建议层。"""

        ref = JobRef(title="后端工程师", company="示例公司", recruiter="张三")
        detail = _mismatch_detail_xml(include_popup=False)
        chat = _generic_overlay_chat_xml(outbound=("平台自动招呼",))
        snapshots = [
            ("com.hpbr.bosszhipin", ".BossJobPagerActivity", detail),
            ("com.hpbr.bosszhipin", ".ChatRoomActivity", chat),
        ]
        with device_context(
            _FakeDevice, snapshots, name="b2-chat-generic-overlay-fields",
        ) as (trace, device):
            result = BossActions(device).start_conversation(ref, timeout_s=10.0)

        self.assertEqual(result.status, "started")
        self.assertIsNone(result.reason)
        self.assertEqual(result.mode, "new_contact")
        self.assertEqual(result.page.kind, PageKind.CHAT)
        self.assertEqual(result.ref.contact, "张三")
        self.assertTrue(any(
            message.direction == messages.MessageDirection.OUTBOUND
            and message.content == "平台自动招呼"
            for message in result.initial_messages
        ))
        self.assertEqual(self._taps(device), [(550, 1975)])

    def test_shared_suggestion_sheet_fixture_covers_container_and_title_boundaries(self) -> None:
        """共享建议层夹具区分独占容器、标题缺失/歧义与容器外通用字段。"""

        cases = (
            ("ready", {}, "ready"),
            ("container_without_title", dict(title=None, include_desc=False), "unrecognized"),
            ("generic_fields_outside_sheet", dict(
                title="温馨提示", include_container=False, include_desc=False,
            ), "absent"),
            ("title_without_desc", dict(include_desc=False), "ambiguous"),
            ("duplicate_close", dict(duplicate_close=True), "ambiguous"),
            ("close_not_clickable", dict(close_clickable=False), "ambiguous"),
        )
        for name, kwargs, expected in cases:
            with self.subTest(case=name):
                root = ET.fromstring(
                    "<hierarchy>" + job_match_suggestion_sheet(**kwargs) + "</hierarchy>"
                )
                self.assertEqual(
                    navigation.job_match_suggestion_dialog(root).status, expected,
                )

    def test_mismatch_popup_after_click_closes_only_iv_close_and_skips(self) -> None:
        """点击沟通出现不匹配建议层时只点唯一 iv_close、核验回详情并返回跳过结果。"""

        ref = JobRef(title="后端工程师", company="示例公司", recruiter="张三")
        detail = _mismatch_detail_xml(include_popup=False)
        popup_detail = _mismatch_detail_xml()
        after_close = _mismatch_detail_xml(include_popup=False)
        with device_context(
            _FakeDevice, [detail, popup_detail, after_close], name="b2-mismatch-skip",
        ) as (trace, device):
            result = BossActions(device).start_conversation(ref, timeout_s=10.0)

        self.assertEqual(result.status, "skipped")
        self.assertEqual(result.reason, "job_match_suggestion")
        self.assertEqual(result.mode, "job_match_suggestion")
        self.assertEqual(result.page.kind, PageKind.JOB_DETAIL)
        self.assertEqual(result.evidence["close_clicks"], 1)
        taps = self._taps(device)
        self.assertEqual(taps, [(550, 1975), (983, 1838)])
        self.assertNotIn((938, 2070), taps)  # 合成 btn_go 中心，绝不点击
        self.assertEqual(len(result.initial_messages), 0)

    def test_mismatch_popup_present_before_communication_closes_and_skips(self) -> None:
        """开始沟通前已有遗留建议层时只关闭弹层并跳过，不再次点击沟通按钮。"""

        ref = JobRef(title="后端工程师", company="示例公司", recruiter="张三")
        popup_detail = _mismatch_detail_xml()
        after_close = _mismatch_detail_xml(include_popup=False)
        with device_context(
            _FakeDevice, [popup_detail, after_close], name="b2-mismatch-preexisting",
        ) as (trace, device):
            result = BossActions(device).start_conversation(ref, timeout_s=10.0)

        self.assertEqual(result.status, "skipped")
        self.assertEqual(result.reason, "job_match_suggestion")
        self.assertEqual(self._taps(device), [(983, 1838)])

    def test_mismatch_popup_structure_ambiguity_is_conservative_without_extra_click(self) -> None:
        """标题重复、关闭缺失/歧义/不可点击或说明缺失时保守失败且不猜点击。"""

        ref = JobRef(title="后端工程师", company="示例公司", recruiter="张三")
        detail = _mismatch_detail_xml(include_popup=False)
        cases = (
            ("duplicate_close", dict(duplicate_close=True), "job_match_suggestion_ambiguous"),
            ("missing_close", dict(include_close=False), "job_match_suggestion_ambiguous"),
            ("close_not_clickable", dict(close_clickable=False), "job_match_suggestion_ambiguous"),
            ("close_bounds_invalid", dict(close_bounds="invalid"), "job_match_suggestion_ambiguous"),
            ("missing_desc", dict(include_desc=False), "job_match_suggestion_ambiguous"),
            ("desc_unrecognized", dict(desc="其它说明"), "job_match_suggestion_ambiguous"),
            ("title_mismatch", dict(popup_title="温馨提示"), "job_match_suggestion_unrecognized"),
            ("title_duplicate", dict(title="与职位要求不匹配"), "job_match_suggestion_ambiguous"),
        )
        for name, overrides, expected_reason in cases:
            with self.subTest(name=name):
                popup_detail = _mismatch_detail_xml(**overrides)
                if name == "title_duplicate":
                    popup_detail = popup_detail.replace(
                        "</hierarchy>",
                        '<node resource-id="com.hpbr.bosszhipin:id/tv_title" '
                        'text="与职位要求不匹配"/></hierarchy>',
                    )
                with device_context(
                    _FakeDevice, [detail, popup_detail], name=f"b2-mismatch-{name}",
                ) as (trace, device):
                    with self.assertRaises(BossActionError) as raised:
                        BossActions(device).start_conversation(ref, timeout_s=10.0)
                self.assertEqual(raised.exception.reason, expected_reason)
                self.assertTrue(raised.exception.effect_may_have_occurred)
                self.assertEqual(self._taps(device), [(550, 1975)])
                self.assertNotIn((938, 2070), self._taps(device))

    def test_mismatch_popup_ambiguous_before_click_has_no_effect_and_zero_click(self) -> None:
        """开始前已存在的歧义建议层直接保守失败且零点击（不点沟通或按钮）。"""

        ref = JobRef(title="后端工程师", company="示例公司", recruiter="张三")
        popup_detail = _mismatch_detail_xml(duplicate_close=True)
        with device_context(
            _FakeDevice, [popup_detail], name="b2-mismatch-preexisting-ambiguous",
        ) as (trace, device):
            with self.assertRaises(BossActionError) as raised:
                BossActions(device).start_conversation(ref, timeout_s=10.0)
        self.assertEqual(raised.exception.reason, "job_match_suggestion_ambiguous")
        self.assertFalse(raised.exception.effect_may_have_occurred)
        self.assertEqual(self._taps(device), [])

    def test_mismatch_close_failure_stays_unknown_without_second_click(self) -> None:
        """关闭弹层后仍未回到无弹层详情时报告未知且不重复点击关闭或其它按钮。"""

        ref = JobRef(title="后端工程师", company="示例公司", recruiter="张三")
        detail = _mismatch_detail_xml(include_popup=False)
        popup_detail = _mismatch_detail_xml()
        with device_context(
            _FakeDevice, [detail, popup_detail, popup_detail], name="b2-mismatch-close-fail",
        ) as (trace, device):
            with self.assertRaises(BossActionError) as raised:
                BossActions(device).start_conversation(ref, timeout_s=10.0)
        self.assertEqual(raised.exception.reason, "job_match_suggestion_close_unverified")
        self.assertTrue(raised.exception.effect_may_have_occurred)
        taps = self._taps(device)
        self.assertEqual(taps, [(550, 1975), (983, 1838)])
        self.assertNotIn((938, 2070), taps)

    def test_normal_dialog_after_click_remains_confirmation_unrecognized(self) -> None:
        """真实普通弹窗不回退成已确认沟通，也不因建议层识别而误点其中按钮。"""

        ref = JobRef(title="后端工程师", company="示例公司", recruiter="张三")
        normal_dialog = (
            '<hierarchy><node resource-id="dialog" text="权限提示"/>'
            '<node resource-id="confirm" clickable="true" text="知道了" '
            'bounds="[300,1000][800,1200]"/></hierarchy>'
        )
        with device_context(
            _FakeDevice, [_mismatch_detail_xml(include_popup=False), normal_dialog],
            name="b2-normal-dialog",
        ) as (trace, device):
            with self.assertRaises(BossActionError) as raised:
                BossActions(device).start_conversation(ref, timeout_s=10.0)
        self.assertEqual(raised.exception.reason, "confirmation_unrecognized")
        self.assertTrue(raised.exception.effect_may_have_occurred)
        self.assertEqual(self._taps(device), [(550, 1975)])

    def test_login_page_or_missing_button_before_start_stays_conservative(self) -> None:
        """登录页与缺失沟通按钮的详情页保持零点击失败，不把任意页面当作建议层。"""

        ref = JobRef(title="后端工程师", company="示例公司", recruiter="张三")
        login = '<hierarchy><node text="登录"/><node text="验证码登录"/></hierarchy>'
        missing_button = _mismatch_detail_xml(include_popup=False, include_action=False)
        for name, xml, expected in (
            ("login", login, "unsupported_page"),
            ("missing_button", missing_button, "communication_action_unavailable"),
        ):
            with self.subTest(name=name):
                with device_context(
                    _FakeDevice, [xml], name=f"b2-mismatch-{name}",
                ) as (trace, device):
                    with self.assertRaises(BossActionError) as raised:
                        BossActions(device).start_conversation(ref, timeout_s=10.0)
                self.assertEqual(raised.exception.reason, expected)
                self.assertFalse(raised.exception.effect_may_have_occurred)
                self.assertEqual(self._taps(device), [])

    def test_recover_mismatch_popup_closes_iv_close_and_returns_evidence(self) -> None:
        """遗留现场核对动作点击唯一关闭并复核同一职位详情，返回脱敏证据。"""

        ref = JobRef(title="后端工程师", company="示例公司", recruiter="张三")
        with device_context(
            _FakeDevice,
            [_mismatch_detail_xml(), _mismatch_detail_xml(include_popup=False)],
            name="b2-recover-mismatch",
        ) as (trace, device):
            result = BossActions(device).recover_job_match_suggestion(ref, timeout_s=10.0)

        self.assertEqual(result.status, "dismissed")
        self.assertEqual(result.reason, "job_match_suggestion")
        self.assertEqual(result.close_clicks, 1)
        self.assertTrue(result.identity_matched)
        self.assertTrue(result.dialog_present)
        self.assertTrue(result.returned_to_detail)
        self.assertEqual(result.page.kind, PageKind.JOB_DETAIL)
        self.assertEqual(self._taps(device), [(983, 1838)])

    def test_recover_mismatch_popup_without_background_fields_verifies_after_close(self) -> None:
        """真机形态弹层 XML 不含背景字段时，仅在详情 Activity 上关闭后核验职位身份。"""

        ref = JobRef(title="后端工程师", company="示例公司", recruiter="张三")
        popup_only = "<hierarchy>" + _job_match_popup_xml() + "</hierarchy>"
        detail = _mismatch_detail_xml(include_popup=False)
        snapshots = [
            ("com.hpbr.bosszhipin", ".BossJobPagerActivity", popup_only),
            ("com.hpbr.bosszhipin", ".BossJobPagerActivity", detail),
        ]
        with device_context(
            _FakeDevice, snapshots, name="b2-recover-popup-only",
        ) as (trace, device):
            result = BossActions(device).recover_job_match_suggestion(ref, timeout_s=10.0)

        self.assertEqual(result.status, "dismissed")
        self.assertEqual(result.close_clicks, 1)
        self.assertEqual(self._taps(device), [(983, 1838)])

    def test_recover_mismatch_popup_rejects_wrong_scene_identity_or_close_failure(self) -> None:
        """弹层缺失/页面不符/身份不符/结构歧义/关闭未证实均拒绝且只允许安全零点击或关闭一次。"""

        ref = JobRef(title="后端工程师", company="示例公司", recruiter="张三")
        cases = (
            ("popup_absent", [_mismatch_detail_xml(include_popup=False)],
             "job_match_suggestion_absent", 0, False),
            ("page_mismatch_chat", [_chat_xml()],
             "job_match_suggestion_page_mismatch", 0, False),
            ("page_mismatch_chat_generic",
             [("com.hpbr.bosszhipin", ".ChatRoomActivity", _generic_overlay_chat_xml())],
             "job_match_suggestion_page_mismatch", 0, False),
            ("identity_title_mismatch", [_mismatch_detail_xml(title="另一个职位")],
             "job_match_suggestion_identity_mismatch", 0, False),
            ("identity_company_mismatch", [_mismatch_detail_xml(company="另一家公司")],
             "job_match_suggestion_identity_mismatch", 0, False),
            ("identity_recruiter_mismatch", [_mismatch_detail_xml(recruiter="李四")],
             "job_match_suggestion_identity_mismatch", 0, False),
            ("dialog_ambiguous", [_mismatch_detail_xml(duplicate_close=True)],
             "job_match_suggestion_ambiguous", 0, False),
            ("close_unverified",
             [_mismatch_detail_xml(), _mismatch_detail_xml()],
             "job_match_suggestion_close_unverified", 1, True),
        )
        for name, snapshots, expected_reason, expected_taps, expected_effect in cases:
            with self.subTest(name=name):
                with device_context(
                    _FakeDevice, snapshots, name=f"b2-recover-{name}",
                ) as (trace, device):
                    with self.assertRaises(BossActionError) as raised:
                        BossActions(device).recover_job_match_suggestion(
                            ref, timeout_s=10.0,
                        )
                self.assertEqual(raised.exception.reason, expected_reason)
                self.assertEqual(raised.exception.effect_may_have_occurred, expected_effect)
                self.assertEqual(len(self._taps(device)), expected_taps)
                self.assertNotIn((938, 2070), self._taps(device))


if __name__ == "__main__":
    unittest.main()
