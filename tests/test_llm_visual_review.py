"""验证受限视觉审核合同、分阶段帧绑定、图像拼制、语义一致性和条件边路由。

测试只使用合成 PNG、合成 XML 事实和合成模型响应，不访问网络、设备、真实数据库、
真实画像或历史私有证据。
"""

import base64
import json
import unittest
from io import BytesIO

from pydantic import ValidationError

from config.settings import Settings
from llm.preflight import validate_prompt_file
from llm.visual_image import (
    ControlCrop,
    FrameImage,
    Rect,
    VisualImageError,
    compose_review_image,
)
from llm.visual_review import (
    REVIEW_POINTS,
    TOP_ENTRY_KEYS,
    ForegroundFacts,
    FrameInput,
    TargetFacts,
    VisualObservationOutput,
    VisualReviewResult,
    VISUAL_PROMPT_VERSION,
    build_visual_request,
    review_spec,
    review_visual,
    route_observation,
    top_entry_states,
    validate_visual_observation,
    visual_action,
)

_DEFAULT_PACKAGE = "com.example.boss"
_OTHER_PACKAGE = "org.example.other"


def _solid_png(color=(200, 200, 200), size=(120, 240)) -> bytes:
    """用 Pillow 生成纯色合成 PNG，供拼制和调用点检查使用。"""

    from PIL import Image

    buffer = BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


def _settings() -> Settings:
    """构造不访问真实网络的合成 LLM 配置。"""

    return Settings(
        llm_base_url="https://example.test/v1",
        llm_model="synthetic-model",
        llm_api_key="synthetic-key",
        llm_timeout_s=5,
    )


def _foreground(*, package: str = _DEFAULT_PACKAGE, verified: bool = True,
                page: str = "chat") -> ForegroundFacts:
    """构造由设备核验的合成前台事实。"""

    return ForegroundFacts(
        page=page,
        package=package if verified else None,
        capture_verified=verified,
    )


def _target() -> TargetFacts:
    """构造只含合成身份字段的 XML 目标事实。"""

    return TargetFacts(
        job="合成职位", company="合成公司", contact="合成联系人",
        conversation_ref="conv:synthetic", job_ref="job:synthetic",
    )


def _frames(point: str, stage: str, *,
            package_by_role: dict[str, str] | None = None,
            source_prefix: str | None = None) -> list[FrameInput]:
    """按审核阶段声明的帧角色构造合成帧输入。"""

    stage_spec = review_spec(point).stage(stage)
    packages = package_by_role or {}
    prefix = source_prefix or f"evidence/{point}/{stage}"
    return [
        FrameInput(
            frame_id=f"f{index}",
            role=role,
            caption=f"{role} 合成帧",
            source_ref=f"{prefix}/f{index}.png",
            png=_solid_png((index * 40, 120, 200)),
            foreground=_foreground(package=packages.get(role, _DEFAULT_PACKAGE)),
        )
        for index, role in enumerate(stage_spec.frames, start=1)
    ]


def _request(point: str, stage: str, *, frames=None, expected_package=_DEFAULT_PACKAGE,
             target=None):
    """构建带合成前台与身份事实的审核请求。"""

    spec = review_spec(point)
    return build_visual_request(
        point,
        stage,
        frames if frames is not None else _frames(point, stage),
        capture_ref=f"capture:{point}:{stage}",
        expected_package=expected_package,
        target=target if target is not None else (
            _target() if spec.identity_required else None
        ),
    )


def _observation(request, **overrides) -> dict:
    """构造与请求绑定、默认匹配成功的合成观察值。"""

    stage_spec = review_spec(request.review_point).stage(request.stage)
    values = {
        "step": request.review_point,
        "stage": request.stage,
        "decision": "matched",
        "observed_page": stage_spec.matched_observations[0],
        "identity": "target_confirmed" if request.identity_required else "not_applicable",
        "foreground_matches": True,
        "control_states": [
            {
                "control_key": control.control_key,
                "frame_id": control.frame_id,
                "state": control.allowed_states[0],
            }
            for control in request.control_expectations
        ],
        "evidence_frames": [frame.frame_id for frame in request.frames],
        "undetermined_reason": None,
    }
    values.update(overrides)
    return values


def _response(content: dict) -> bytes:
    """包装一条合成的 OpenAI-compatible 完成响应。"""

    return json.dumps(
        {"choices": [{"message": {"content": json.dumps(content, ensure_ascii=False)}}]},
        ensure_ascii=False,
    ).encode("utf-8")


class ReviewRegistryTests(unittest.TestCase):
    """覆盖 13 个审核点、分阶段注册和合成匹配观察。"""

    def test_all_review_points_have_stages(self):
        """方案中的每个审核点各有一个或多个自洽阶段。"""

        self.assertEqual(len(REVIEW_POINTS), 14)
        self.assertEqual(len(set(REVIEW_POINTS)), 14)
        self.assertIn("unread_top_entries", REVIEW_POINTS)
        self.assertIn("jobs_action_missing", REVIEW_POINTS)
        for point in REVIEW_POINTS:
            with self.subTest(point=point):
                spec = review_spec(point)
                self.assertTrue(spec.stages)
                for stage in spec.stages:
                    self.assertIn(tuple(stage.frames), {
                        ("current",), ("before",), ("action",), ("after",),
                        ("before", "action"), ("action", "after"),
                        ("before", "after"), ("before", "action", "after"),
                    })
                    self.assertTrue(set(stage.matched_observations)
                                    <= set(stage.allowed_observations))

    def test_every_stage_accepts_a_synthetic_matched_observation(self):
        """每个审核阶段的默认合成观察都能通过校验并放行。

        默认观察覆盖 unread_resume/after_click 的后置帧青绿对勾（resume_check_appeared），
        因此不再单列该方法级用例。已声明跳过观察的阶段（如 jobs_action_missing 的
        job_closed）默认匹配后路由为 skip，表示跳过该职位而不执行点击。
        """

        for point in REVIEW_POINTS:
            for stage in review_spec(point).stages:
                with self.subTest(point=point, stage=stage.stage):
                    request = _request(point, stage.stage)
                    observation = VisualObservationOutput(**_observation(request))
                    validate_visual_observation(observation, request)
                    expected = (
                        "skip"
                        if stage.matched_observations[0] in stage.skip_observations
                        else "proceed"
                    )
                    self.assertEqual(route_observation(observation, request), expected)

    def test_prompt_version_matches_contract(self):
        """外置提示词首行版本与合同常量一致。"""

        prompt = validate_prompt_file("llm/prompts/visual_review/system.md")
        self.assertTrue(prompt.valid, prompt.error_code)
        self.assertEqual(prompt.version, "visual_review_v6")
        self.assertEqual(VISUAL_PROMPT_VERSION, "visual_review_v6")

    def test_target_facts_repr_hides_identity_values(self):
        """目标身份合成值不出现在对象 repr，但序列化与请求合同仍保留。"""

        target = _target()
        values = ("合成职位", "合成公司", "合成联系人")
        target_repr = repr(target)
        for value in values:
            with self.subTest(value=value):
                self.assertNotIn(value, target_repr)
        dumped = target.model_dump()
        self.assertEqual(dumped["job"], values[0])
        self.assertEqual(dumped["company"], values[1])
        self.assertEqual(dumped["contact"], values[2])

        request = _request("unread_top_entries", "entry_check")
        for value in values:
            with self.subTest(request_repr=value):
                self.assertNotIn(value, repr(request))
        payload = json.loads(request.model_dump_json())
        self.assertEqual(payload["target"]["company"], values[1])
        self.assertEqual(payload["target"]["contact"], values[2])


class StageBindingTests(unittest.TestCase):
    """覆盖按动作阶段绑定真实帧，不能伪造未来帧。"""

    def test_resume_existing_check_uses_only_current_frame(self):
        """发简历前已有结果审核只绑定当前真实帧。"""

        request = _request("unread_resume", "existing_check")
        self.assertEqual([frame.role for frame in request.frames], ["current"])
        observation = VisualObservationOutput(**_observation(request))
        validate_visual_observation(observation, request)

        with self.assertRaisesRegex(ValueError, "visual_frames_mismatch"):
            build_visual_request(
                "unread_resume", "existing_check", _frames("unread_resume", "after_click"),
                capture_ref="cap", expected_package=_DEFAULT_PACKAGE, target=_target(),
            )

    def test_resume_after_click_cannot_fake_future_frame(self):
        """点击后审核要求前置和后置两帧，只给前置帧不能伪造未来帧。"""

        stage_spec = review_spec("unread_resume").stage("after_click")
        self.assertEqual(stage_spec.frames, ("before", "after"))
        only_before = _frames("unread_resume", "after_click")[:1]
        with self.assertRaisesRegex(ValueError, "visual_frames_mismatch"):
            build_visual_request(
                "unread_resume", "after_click", only_before,
                capture_ref="cap", expected_package=_DEFAULT_PACKAGE, target=_target(),
            )

    def test_wechat_confirm_check_is_independent_action_frame(self):
        """点确认前可只用确认框当前帧独立审核。"""

        request = _request("unread_wechat", "confirm_check")
        self.assertEqual([frame.role for frame in request.frames], ["action"])
        observation = VisualObservationOutput(
            **_observation(request, observed_page="wechat_dialog_confirm")
        )
        validate_visual_observation(observation, request)

    def test_wechat_after_return_uses_only_after_frame(self):
        """确认后返回审核可绑定单独后置帧。"""

        request = _request("unread_wechat", "after_return")
        self.assertEqual([frame.role for frame in request.frames], ["after"])
        observation = VisualObservationOutput(**_observation(request))
        validate_visual_observation(observation, request)

    def test_send_stage_cannot_use_pre_send_frame_only(self):
        """发送后审核必须有前置和后置帧，不能只凭发送前画面宣称成功。"""

        only_before = _frames("jobs_greeting_send", "send_check")[:1]
        with self.assertRaisesRegex(ValueError, "visual_frames_mismatch"):
            build_visual_request(
                "jobs_greeting_send", "send_check", only_before,
                capture_ref="cap", expected_package=_DEFAULT_PACKAGE, target=_target(),
            )


class ActionRoutingTests(unittest.TestCase):
    """按发简历/换微信/换电话三动作做表驱动分支检查（点击 1/0/0）。"""

    _CASES = (
        ("unread_resume", "existing_check", "resume", (
            ("resume_actionable", "present", "matched", "proceed", "execute", True),
            ("resume_already_checked", "green_check", "matched", "skip", "skip", False),
            ("resume_missing", "absent", "mismatched", "pause", "hold", False),
            ("resume_unknown_badge", "unknown_badge", "undetermined", "recapture",
             "hold", False),
        )),
        ("unread_wechat", "entry_check", "wechat", (
            ("wechat_actionable", "present", "matched", "proceed", "execute", True),
            ("wechat_already_requesting", "clock_requesting", "matched", "skip", "skip",
             False),
            ("wechat_missing", "absent", "mismatched", "pause", "hold", False),
            ("wechat_unknown_badge", "unknown_badge", "undetermined", "recapture",
             "hold", False),
        )),
        ("unread_phone", "entry_check", "phone", (
            ("phone_actionable", "present", "matched", "proceed", "execute", True),
            ("phone_already_requesting", "clock_requesting", "matched", "skip", "skip",
             False),
            ("phone_missing", "absent", "mismatched", "pause", "hold", False),
            ("phone_unknown_badge", "unknown_badge", "undetermined", "recapture",
             "hold", False),
        )),
    )

    def test_three_actions_have_distinct_execute_skip_hold(self):
        """可执行、已完成/请求中、缺失或无法判读分别映射执行/跳过/保持。

        该表也承接“缺失与无法判读绝不放行执行”的断言（点击 0、action=hold）。
        """

        for point, stage, control_key, rows in self._CASES:
            for page, state, decision, route, action, clickable in rows:
                with self.subTest(point=point, page=page):
                    request = _request(point, stage)
                    control_states = _observation(request)["control_states"]
                    for row in control_states:
                        if row["control_key"] == control_key:
                            row["state"] = state
                    values = _observation(
                        request, decision=decision, observed_page=page,
                        control_states=control_states,
                        undetermined_reason=(
                            "crop_unclear" if decision == "undetermined" else None
                        ),
                    )
                    observation = VisualObservationOutput(**values)
                    validate_visual_observation(observation, request)
                    resolved = route_observation(observation, request)
                    self.assertEqual(resolved, route)
                    self.assertEqual(visual_action(resolved), action)
                    self.assertEqual(action == "execute", clickable)


class TopEntriesJointReviewTests(unittest.TestCase):
    """覆盖顶部三入口联合审核：一次审核分别给出简历/微信/电话状态。"""

    def _joint_request(self):
        """构建单帧联合审核请求，含三入口控件期望。"""

        return _request("unread_top_entries", "entry_check")

    def _joint_observation(self, request, states: dict[str, str], **overrides):
        """按入口键设置控件状态，其余默认匹配。"""

        rows = _observation(request)["control_states"]
        for row in rows:
            if row["control_key"] in states:
                row["state"] = states[row["control_key"]]
        return VisualObservationOutput(
            **_observation(request, control_states=rows, **overrides)
        )

    def test_joint_review_reports_three_independent_states(self):
        """合法混合状态一次返回三项，方向/相邻时钟不得错配。"""

        request = self._joint_request()
        self.assertEqual(
            [control.control_key for control in request.control_expectations],
            list(TOP_ENTRY_KEYS),
        )
        observation = self._joint_observation(
            request,
            {"resume": "green_check", "wechat": "clock_requesting", "phone": "present"},
        )
        validate_visual_observation(observation, request)

        states = {state.control_key: state for state in top_entry_states(observation, request)}
        self.assertEqual(set(states), set(TOP_ENTRY_KEYS))
        self.assertEqual(states["resume"].status, "already_checked")
        self.assertEqual(states["resume"].action, "skip")
        self.assertEqual(states["wechat"].status, "requesting")
        self.assertEqual(states["wechat"].action, "skip")
        self.assertEqual(states["phone"].status, "actionable")
        self.assertEqual(states["phone"].action, "execute")
        self.assertTrue(states["phone"].control_state == "present")

    def test_resume_requesting_with_wechat_actionable_and_phone_missing(self):
        """简历请求中、微信可操作、电话缺失的混合场景分别映射为跳过/执行/保持。"""

        request = self._joint_request()
        observation = self._joint_observation(
            request,
            {"resume": "clock_requesting", "wechat": "present", "phone": "absent"},
        )
        validate_visual_observation(observation, request)

        states = {state.control_key: state for state in top_entry_states(observation, request)}
        self.assertEqual(states["resume"].status, "requesting")
        self.assertEqual(states["resume"].control_state, "clock_requesting")
        self.assertEqual(states["resume"].action, "skip")
        self.assertEqual(states["wechat"].status, "actionable")
        self.assertEqual(states["wechat"].action, "execute")
        self.assertEqual(states["phone"].status, "missing")
        self.assertEqual(states["phone"].action, "hold")

    def test_each_entry_status_maps_to_expected_action(self):
        """可操作/已完成/请求中/缺失/无法判读分别给出五种独立状态。"""

        request = self._joint_request()
        cases = (
            ("present", "actionable", "proceed", "execute"),
            ("green_check", "already_checked", "skip", "skip"),
            ("clock_requesting", "requesting", "skip", "skip"),
            ("absent", "missing", "pause", "hold"),
            ("unknown_badge", "unknown", "recapture", "hold"),
        )
        for state, status, route, action in cases:
            with self.subTest(state=state):
                observation = self._joint_observation(request, {"resume": state})
                validate_visual_observation(observation, request)
                resume = next(
                    item for item in top_entry_states(observation, request)
                    if item.control_key == "resume"
                )
                self.assertEqual(resume.status, status)
                self.assertEqual(resume.route, route)
                self.assertEqual(resume.action, action)

    def test_unknown_entry_does_not_fake_other_entries(self):
        """一个入口无法判读时其余入口保持各自已读状态，不被牵连改写。"""

        request = self._joint_request()
        observation = self._joint_observation(
            request,
            {"resume": "unknown_badge", "wechat": "clock_requesting", "phone": "absent"},
        )
        validate_visual_observation(observation, request)
        states = {state.control_key: state for state in top_entry_states(observation, request)}
        self.assertEqual(states["resume"].status, "unknown")
        self.assertEqual(states["wechat"].status, "requesting")
        self.assertEqual(states["phone"].status, "missing")

    def test_non_matched_page_yields_unknown_for_all_entries(self):
        """页面加载/遮挡/错会话时三项统一未知并保持现场，不猜可执行。"""

        request = self._joint_request()
        for page, decision in (
            ("page_loading", "mismatched"),
            ("page_unknown", "undetermined"),
        ):
            with self.subTest(page=page):
                observation = self._joint_observation(
                    request, {}, decision=decision, observed_page=page,
                    undetermined_reason=(
                        "other" if decision == "undetermined" else None
                    ),
                )
                validate_visual_observation(observation, request)
                for state in top_entry_states(observation, request):
                    self.assertEqual(state.status, "unknown")
                    self.assertEqual(state.action, "hold")

    def test_wechat_green_check_is_rejected(self):
        """微信/电话入口不接受简历专属的青绿对勾状态。"""

        request = self._joint_request()
        rows = _observation(request)["control_states"]
        for row in rows:
            if row["control_key"] == "wechat":
                row["state"] = "green_check"
        with self.assertRaisesRegex(ValueError, "visual_control_state_not_allowed"):
            observation = VisualObservationOutput(
                **_observation(request, control_states=rows)
            )
            validate_visual_observation(observation, request)

    def test_missing_entry_control_is_rejected(self):
        """三入口必须各自报告，遗漏任一入口即非法输出。"""

        request = self._joint_request()
        rows = _observation(request)["control_states"]
        rows = [row for row in rows if row["control_key"] != "phone"]
        with self.assertRaisesRegex(ValueError, "visual_control_binding_mismatch"):
            validate_visual_observation(
                VisualObservationOutput(**_observation(request, control_states=rows)),
                request,
            )

    def test_top_entry_states_rejects_wrong_review_point(self):
        """单入口审核结果不能冒充联合审核三态。"""

        request = _request("unread_resume", "existing_check")
        observation = VisualObservationOutput(**_observation(request))
        with self.assertRaisesRegex(ValueError, "visual_top_entry_review_required"):
            top_entry_states(observation, request)

    def test_extra_entry_control_is_rejected(self):
        """联合审核不接受三入口以外的控件，防止伪造第四项。"""

        request = self._joint_request()
        rows = _observation(request)["control_states"]
        rows.append({"control_key": "email", "frame_id": "f1", "state": "present"})
        with self.assertRaisesRegex(ValueError, "visual_control_binding_mismatch"):
            validate_visual_observation(
                VisualObservationOutput(**_observation(request, control_states=rows)),
                request,
            )

    def test_joint_review_wrong_identity_pauses(self):
        """联合审核身份不符时三项均为未知，不因聊天页外观放行。"""

        request = self._joint_request()
        observation = self._joint_observation(
            request,
            {"resume": "present", "wechat": "present", "phone": "present"},
            decision="mismatched", identity="identity_mismatch",
        )
        validate_visual_observation(observation, request)
        for state in top_entry_states(observation, request):
            self.assertEqual(state.status, "unknown")
            self.assertEqual(state.action, "hold")

    def test_joint_review_call_site_routes_and_uploads(self):
        """调用点发送图像、校验通过并对三入口分别返回执行/跳过/保持。"""

        request = self._joint_request()
        rows = _observation(request)["control_states"]
        for row in rows:
            row["state"] = {
                "resume": "green_check",
                "wechat": "absent",
                "phone": "present",
            }[row["control_key"]]
        content = _observation(request, control_states=rows)

        captured = {}

        def transport(url, headers, body, timeout_s):
            captured["body"] = body
            return 200, _response(content)

        result = review_visual(
            _settings(), request, _frames("unread_top_entries", "entry_check"),
            transport=transport,
        )
        self.assertIn("body", captured)
        self.assertIsNotNone(result.observation)
        states = {
            state.control_key: state
            for state in top_entry_states(result.observation, request)
        }
        self.assertEqual(states["resume"].action, "skip")
        self.assertEqual(states["wechat"].action, "hold")
        self.assertEqual(states["phone"].action, "execute")


class ResumeSemanticTests(unittest.TestCase):
    """覆盖发简历阶段页面观察与关键控件的一致性。"""

    def _after_click_request(self):
        """构造发简历点击后的两帧请求。"""

        return _request("unread_resume", "after_click")

    def test_resume_check_appeared_requires_green_check(self):
        """观察为出现对勾时，后置帧简历项必须是对勾。"""

        request = self._after_click_request()
        rows = _observation(request)["control_states"]
        rows[1] = {"control_key": "resume", "frame_id": "f2", "state": "unknown_badge"}
        observation = VisualObservationOutput(
            **_observation(request, observed_page="resume_check_appeared", control_states=rows)
        )
        with self.assertRaisesRegex(ValueError, "visual_control_observation_conflict"):
            validate_visual_observation(observation, request)

    def test_resume_conflict_is_rejected_at_call_site(self):
        """调用点把语义冲突归为非法输出且不放行。"""

        request = self._after_click_request()
        rows = _observation(request)["control_states"]
        rows[1] = {"control_key": "resume", "frame_id": "f2", "state": "unknown_badge"}
        content = _observation(
            request, observed_page="resume_check_appeared", control_states=rows
        )

        def transport(url, headers, body, timeout_s):
            return 200, _response(content)

        result = review_visual(_settings(), request, _frames("unread_resume", "after_click"),
                               transport=transport)
        self.assertEqual(result.status, "invalid_output")
        self.assertFalse(result.passed)


class AdjacentClockAndSendTests(unittest.TestCase):
    """覆盖微信/电话相邻时钟、出站失败和真弹窗与内嵌卡冲突。"""

    def test_wechat_clock_must_be_on_wechat_not_phone(self):
        """微信请求中必须绑定微信项，不能把电话时钟归给微信。"""

        request = _request("unread_wechat", "after_return")
        rows = [
            {"control_key": "wechat", "frame_id": "f1", "state": "present"},
            {"control_key": "resume", "frame_id": "f1", "state": "green_check"},
            {"control_key": "phone", "frame_id": "f1", "state": "clock_requesting"},
        ]
        observation = VisualObservationOutput(
            **_observation(request, observed_page="wechat_clock_requesting",
                           control_states=rows)
        )
        with self.assertRaisesRegex(ValueError, "visual_control_observation_conflict"):
            validate_visual_observation(observation, request)

    def test_phone_clock_must_be_on_phone_not_wechat(self):
        """电话请求中必须绑定电话项，不能把微信时钟归给电话。"""

        request = _request("unread_phone", "after_return")
        rows = [
            {"control_key": "phone", "frame_id": "f1", "state": "present"},
            {"control_key": "resume", "frame_id": "f1", "state": "present"},
            {"control_key": "wechat", "frame_id": "f1", "state": "clock_requesting"},
        ]
        observation = VisualObservationOutput(
            **_observation(request, observed_page="phone_clock_requesting",
                           control_states=rows)
        )
        with self.assertRaisesRegex(ValueError, "visual_control_observation_conflict"):
            validate_visual_observation(observation, request)

    def test_send_failed_requires_failed_bubble(self):
        """发送失败观察要求后置帧出站气泡为 failed。"""

        request = _request("jobs_greeting_send", "send_check")
        rows = _observation(request)["control_states"]
        rows[1] = {"control_key": "outbound_bubble", "frame_id": "f2", "state": "new"}
        observation = VisualObservationOutput(
            **_observation(request, decision="mismatched", observed_page="send_failed",
                           control_states=rows)
        )
        with self.assertRaisesRegex(ValueError, "visual_control_observation_conflict"):
            validate_visual_observation(observation, request)

        rows[1] = {"control_key": "outbound_bubble", "frame_id": "f2", "state": "failed"}
        accepted = VisualObservationOutput(
            **_observation(request, decision="mismatched", observed_page="send_failed",
                           control_states=rows)
        )
        validate_visual_observation(accepted, request)

    def test_outbound_new_conflicts_with_failed_bubble(self):
        """声明新增出站时不能同时把气泡记为失败。"""

        request = _request("unread_reply", "send_check")
        rows = _observation(request)["control_states"]
        rows[1] = {"control_key": "outbound_bubble", "frame_id": "f2", "state": "failed"}
        observation = VisualObservationOutput(
            **_observation(request, observed_page="outbound_new", control_states=rows)
        )
        with self.assertRaisesRegex(ValueError, "visual_control_observation_conflict"):
            validate_visual_observation(observation, request)

    def test_blocking_dialog_conflicts_with_clear_chat(self):
        """真弹窗观察要求遮挡控件为 blocking_dialog，不能同时声称无遮挡聊天。"""

        request = _request("unread_chat_open", "open_check")
        rows = [{"control_key": "obstruction", "frame_id": "f1", "state": "none"}]
        observation = VisualObservationOutput(
            **_observation(request, decision="mismatched", observed_page="blocking_dialog",
                           control_states=rows)
        )
        with self.assertRaisesRegex(ValueError, "visual_control_observation_conflict"):
            validate_visual_observation(observation, request)

    def test_chat_target_conflicts_with_blocking_dialog(self):
        """声明目标聊天时遮挡控件不得同时是阻挡弹窗。"""

        request = _request("unread_chat_open", "open_check")
        rows = [{"control_key": "obstruction", "frame_id": "f1", "state": "blocking_dialog"}]
        observation = VisualObservationOutput(
            **_observation(request, observed_page="chat_target", control_states=rows)
        )
        with self.assertRaisesRegex(ValueError, "visual_control_observation_conflict"):
            validate_visual_observation(observation, request)


class ForegroundPackageTests(unittest.TestCase):
    """覆盖逐帧前台包核对，错包或多帧混入其他应用必须零上传。"""

    def test_other_package_never_uploads(self):
        """请求前台包为其他应用时，即使 capture_verified 也零上传。"""

        calls = []

        def transport(url, headers, body, timeout_s):
            calls.append(body)
            return 200, _response({})

        request = _request(
            "unread_chat_open", "open_check",
            frames=_frames("unread_chat_open", "open_check",
                           package_by_role={"current": _OTHER_PACKAGE}),
            expected_package=_DEFAULT_PACKAGE,
        )
        result = review_visual(_settings(), request,
                               _frames("unread_chat_open", "open_check",
                                       package_by_role={"current": _OTHER_PACKAGE}),
                               transport=transport)
        self.assertEqual(result.status, "foreground_unverified")
        self.assertFalse(result.passed)
        self.assertEqual(calls, [])

    def test_mixed_other_package_in_second_frame_never_uploads(self):
        """多帧审核中任一帧属于其他应用时零上传。"""

        calls = []

        def transport(url, headers, body, timeout_s):
            calls.append(body)
            return 200, _response({})

        frames = _frames("unread_resume", "after_click",
                         package_by_role={"after": _OTHER_PACKAGE})
        request = _request("unread_resume", "after_click", frames=frames)
        result = review_visual(_settings(), request, frames, transport=transport)
        self.assertEqual(result.status, "foreground_unverified")
        self.assertEqual(calls, [])

    def test_unverified_foreground_never_uploads(self):
        """前台未核验时不调用模型、不上传无关画面。"""

        calls = []

        def transport(url, headers, body, timeout_s):
            calls.append(body)
            return 200, _response({})

        frames = [
            FrameInput(frame_id="f1", role="current", caption="当前帧",
                       source_ref="evidence/unverified/f1.png",
                       png=_solid_png(), foreground=_foreground(verified=False))
        ]
        request = _request("unread_chat_open", "open_check", frames=frames)
        result = review_visual(_settings(), request, frames, transport=transport)
        self.assertEqual(result.status, "foreground_unverified")
        self.assertEqual(calls, [])


class SourceRefConsistencyTests(unittest.TestCase):
    """覆盖实际输入帧与请求声明不一致时传输前拒绝。"""

    def test_wrong_source_ref_is_rejected_before_transport(self):
        """实际帧原始引用被替换后，调用点在传输前拒绝。"""

        calls = []

        def transport(url, headers, body, timeout_s):
            calls.append(body)
            return 200, _response({})

        request = _request("unread_chat_open", "open_check")
        tampered = [
            FrameInput(frame_id="f1", role="current", caption="当前帧",
                       source_ref="unrelated/f1", png=_solid_png(),
                       foreground=_foreground())
        ]
        result = review_visual(_settings(), request, tampered, transport=transport)
        self.assertEqual(result.status, "input_invalid")
        self.assertEqual(result.reason, "visual_frame_declaration_mismatch")
        self.assertEqual(calls, [])

    def test_wrong_frame_count_is_rejected_before_transport(self):
        """实际帧数量与请求声明不一致时传输前拒绝。"""

        calls = []

        def transport(url, headers, body, timeout_s):
            calls.append(body)
            return 200, _response({})

        request = _request("unread_chat_open", "open_check")
        result = review_visual(_settings(), request, [], transport=transport)
        self.assertEqual(result.status, "input_invalid")
        self.assertEqual(calls, [])


class FrameOrderAndReferenceTests(unittest.TestCase):
    """覆盖帧序、本次请求外引用和重复引用的拒绝。"""

    def _pair_request(self):
        """构造两帧发送阶段请求。"""

        return _request("jobs_greeting_send", "send_check")

    def test_reversed_frame_order_is_rejected(self):
        """两帧对照必须按声明顺序引用，颠倒即拒绝。"""

        request = self._pair_request()
        observation = VisualObservationOutput(
            **_observation(request, evidence_frames=["f2", "f1"])
        )
        with self.assertRaisesRegex(ValueError, "visual_frame_order_mismatch"):
            validate_visual_observation(observation, request)

    def test_forged_frame_reference_is_rejected(self):
        """引用本次请求之外的帧序号必须被拒绝。"""

        request = self._pair_request()
        observation = VisualObservationOutput(
            **_observation(request, evidence_frames=["f1", "f3"])
        )
        with self.assertRaisesRegex(ValueError, "visual_frame_not_supplied"):
            validate_visual_observation(observation, request)

    def test_matched_pair_must_reference_both_frames(self):
        """两帧审核在非不确定结论下必须引用全部帧。"""

        request = self._pair_request()
        observation = VisualObservationOutput(
            **_observation(request, evidence_frames=["f1"])
        )
        with self.assertRaisesRegex(ValueError, "visual_frame_order_mismatch"):
            validate_visual_observation(observation, request)

    def test_duplicate_evidence_frame_is_rejected_by_contract(self):
        """重复帧引用在合同层即被拒绝。"""

        request = self._pair_request()
        with self.assertRaises(ValidationError):
            VisualObservationOutput(**_observation(request, evidence_frames=["f1", "f1"]))


class IllegalOutputTests(unittest.TestCase):
    """覆盖非法输出字段、枚举、阶段和不确定原因的拒绝。"""

    def test_action_coordinate_and_free_text_fields_are_rejected(self):
        """模型不能输出动作、坐标、命令或聊天回复字段。"""

        request = _request("unread_chat_open", "open_check")
        for extra in (
            {"coordinate": "10,20"},
            {"command": "adb shell input tap 1 2"},
            {"text": "任意回复"},
            {"action": "tap"},
            {"authorize_send": True},
        ):
            with self.subTest(extra=extra), self.assertRaises(ValidationError):
                VisualObservationOutput(**{**_observation(request), **extra})

    def test_invalid_enums_and_stage_are_rejected(self):
        """步骤、阶段、结论、页面、身份和控件状态都必须属于枚举。"""

        request = _request("unread_chat_open", "open_check")
        for override in (
            {"step": "unknown_step"},
            {"decision": "confirm"},
            {"observed_page": "popup"},
            {"identity": "same"},
            {"undetermined_reason": "because"},
        ):
            with self.subTest(override=override), self.assertRaises(ValidationError):
                VisualObservationOutput(**_observation(request, **override))
        rows = _observation(request)["control_states"]
        rows[0] = {"control_key": "obstruction", "frame_id": "f1", "state": "clicked"}
        with self.assertRaises(ValidationError):
            VisualObservationOutput(**_observation(request, control_states=rows))

    def test_stage_mismatch_is_rejected(self):
        """输出阶段必须与请求阶段一致。"""

        request = _request("unread_resume", "existing_check")
        observation = VisualObservationOutput(
            **_observation(request, stage="after_click")
        )
        with self.assertRaisesRegex(ValueError, "visual_stage_mismatch"):
            validate_visual_observation(observation, request)

    def test_undetermined_reason_consistency(self):
        """不确定结论必须给原因，确定结论不得携带原因。"""

        request = _request("unread_chat_open", "open_check")
        with self.assertRaises(ValidationError):
            VisualObservationOutput(
                **_observation(request, decision="undetermined", observed_page="page_unknown")
            )
        with self.assertRaises(ValidationError):
            VisualObservationOutput(**_observation(request, undetermined_reason="other"))

    def test_decision_identity_conflict_is_rejected(self):
        """身份已确认且页面属于成功观察时，不能同时声明不匹配。"""

        request = _request("unread_top_entries", "entry_check")
        observation = VisualObservationOutput(
            **_observation(request, decision="mismatched", observed_page="chat_target",
                           identity="target_confirmed")
        )
        with self.assertRaisesRegex(ValueError, "visual_decision_identity_conflict"):
            validate_visual_observation(observation, request)


class IdentityForegroundTests(unittest.TestCase):
    """覆盖仍需身份的审核点（顶部三入口）的错会话、身份必填和前台一致性。"""

    def test_wrong_session_does_not_pass(self):
        """身份明确不符时即使页面是聊天也不放行，路由为暂停。"""

        request = _request("unread_top_entries", "entry_check")
        observation = VisualObservationOutput(
            **_observation(request, decision="mismatched", observed_page="chat_target",
                           identity="identity_mismatch")
        )
        validate_visual_observation(observation, request)
        self.assertEqual(route_observation(observation, request), "pause")

    def test_identity_required_but_not_applicable_is_rejected(self):
        """要求身份核对的步骤不能填 not_applicable。"""

        request = _request("unread_top_entries", "entry_check")
        observation = VisualObservationOutput(
            **_observation(request, identity="not_applicable")
        )
        with self.assertRaisesRegex(ValueError, "visual_identity_missing"):
            validate_visual_observation(observation, request)

    def test_identity_required_point_rejects_missing_target(self):
        """仍需身份的审核点缺少 target 时在请求构建阶段即被拒绝。"""

        with self.assertRaisesRegex(ValueError, "target_facts_required"):
            build_visual_request(
                "unread_top_entries", "entry_check",
                _frames("unread_top_entries", "entry_check"),
                capture_ref="cap", expected_package=_DEFAULT_PACKAGE, target=None,
            )

    def test_matched_requires_foreground_match_and_confirmed_identity(self):
        """结论为匹配时前台必须一致且身份必须确认。"""

        request = _request("unread_top_entries", "entry_check")
        with self.assertRaisesRegex(ValueError, "visual_foreground_conflict"):
            validate_visual_observation(
                VisualObservationOutput(**_observation(request, foreground_matches=False)),
                request,
            )
        with self.assertRaisesRegex(ValueError, "visual_identity_not_confirmed"):
            validate_visual_observation(
                VisualObservationOutput(**_observation(request, identity="identity_ambiguous")),
                request,
            )


class ChatContextOnlyIdentityTests(unittest.TestCase):
    """打开、采集和回复只按实际聊天上下文审核，不再以列表身份拦截。"""

    def test_chat_open_without_target_proceeds(self):
        """请求不带 target 时，聊天页清晰仍按聊天目标放行。"""

        request = _request("unread_chat_open", "open_check")
        self.assertFalse(request.identity_required)
        self.assertIsNone(request.target)
        observation = VisualObservationOutput(
            **_observation(request, observed_page="chat_target", identity="not_applicable")
        )
        validate_visual_observation(observation, request)
        self.assertEqual(route_observation(observation, request), "proceed")
        self.assertEqual(visual_action(route_observation(observation, request)), "execute")

    def test_chat_open_rejects_identity_verdicts_when_not_required(self):
        """身份不参与该阶段时，模型不得用联系方式或职位差异输出错会话并阻断。"""

        request = _request("unread_chat_open", "open_check")
        for identity in ("identity_mismatch", "identity_ambiguous", "target_confirmed"):
            with self.subTest(identity=identity):
                observation = VisualObservationOutput(
                    **_observation(request, observed_page="chat_target", identity=identity)
                )
                with self.assertRaisesRegex(ValueError, "visual_identity_not_applicable"):
                    validate_visual_observation(observation, request)

    def test_chat_open_different_target_facts_do_not_block(self):
        """即使调用方带回与聊天页不同的 target 事实，结论仍只由页面观察决定。"""

        different = TargetFacts(
            job="另一合成职位", company="另一合成公司", contact="另一合成联系人",
            conversation_ref="conv:other",
        )
        request = build_visual_request(
            "unread_chat_open", "open_check",
            _frames("unread_chat_open", "open_check"),
            capture_ref="cap", expected_package=_DEFAULT_PACKAGE, target=different,
        )
        observation = VisualObservationOutput(
            **_observation(request, observed_page="chat_target", identity="not_applicable")
        )
        validate_visual_observation(observation, request)
        self.assertEqual(route_observation(observation, request), "proceed")

    def test_capture_with_clear_direction_proceeds(self):
        """气泡方向清楚时即使身份展示不同也照常放行采集。"""

        request = _request("unread_capture", "capture_check")
        self.assertFalse(request.identity_required)
        self.assertIsNone(request.target)
        observation = VisualObservationOutput(
            **_observation(
                request, observed_page="bubble_direction_clear", identity="not_applicable",
            )
        )
        validate_visual_observation(observation, request)
        self.assertEqual(route_observation(observation, request), "proceed")

    def test_capture_rejects_identity_verdicts_when_not_required(self):
        """采集审核不再接受错会话结论，避免因列表身份差异暂停。"""

        request = _request("unread_capture", "capture_check")
        observation = VisualObservationOutput(
            **_observation(
                request, observed_page="bubble_direction_clear", identity="identity_mismatch",
            )
        )
        with self.assertRaisesRegex(ValueError, "visual_identity_not_applicable"):
            validate_visual_observation(observation, request)

    def test_reply_input_and_send_checks_proceed_without_identity(self):
        """回复输入全文正确、发送后出现新增出站时，不因身份展示不同而阻断。"""

        input_request = _request("unread_reply", "input_check")
        self.assertFalse(input_request.identity_required)
        self.assertIsNone(input_request.target)
        input_observation = VisualObservationOutput(
            **_observation(
                input_request, observed_page="input_text_correct", identity="not_applicable",
            )
        )
        validate_visual_observation(input_observation, input_request)
        self.assertEqual(route_observation(input_observation, input_request), "proceed")

        send_request = _request("unread_reply", "send_check")
        self.assertFalse(send_request.identity_required)
        self.assertIsNone(send_request.target)
        send_observation = VisualObservationOutput(
            **_observation(
                send_request, observed_page="outbound_new", identity="not_applicable",
            )
        )
        validate_visual_observation(send_observation, send_request)
        self.assertEqual(route_observation(send_observation, send_request), "proceed")

    def test_reply_rejects_identity_verdicts_when_not_required(self):
        """回复审核阶段不得用身份差异替代气泡或输入框观察。"""

        request = _request("unread_reply", "send_check")
        observation = VisualObservationOutput(
            **_observation(
                request, observed_page="outbound_new", identity="identity_mismatch",
            )
        )
        with self.assertRaisesRegex(ValueError, "visual_identity_not_applicable"):
            validate_visual_observation(observation, request)


class EntryRecoveryTests(unittest.TestCase):
    """覆盖共享入口和恢复阶段的加载、不明与遮挡调用。"""

    def test_entry_loading_and_occlusion_are_callable(self):
        """入口加载/遮挡/不明观察可实际构建、校验并映射到重采或恢复。"""

        request = _request("jobs_list_source", "entry")
        for page, expected_route in (
            ("page_loading", "recapture"),
            ("page_occluded", "recover"),
            ("page_unknown", "recapture"),
        ):
            with self.subTest(page=page):
                observation = VisualObservationOutput(
                    **_observation(request, decision="mismatched", observed_page=page)
                )
                validate_visual_observation(observation, request)
                self.assertEqual(route_observation(observation, request), expected_route)

    def test_recovery_dialog_and_inline_card_are_distinct(self):
        """恢复阶段真弹窗走恢复，内嵌附件卡放行。"""

        request = _request("unread_chat_open", "open_check")
        dialog = VisualObservationOutput(
            **_observation(
                request, decision="mismatched", observed_page="blocking_dialog",
                control_states=[{"control_key": "obstruction", "frame_id": "f1",
                                 "state": "blocking_dialog"}],
            )
        )
        validate_visual_observation(dialog, request)
        self.assertEqual(route_observation(dialog, request), "recover")

        card = VisualObservationOutput(
            **_observation(
                request, observed_page="inline_attachment_card",
                control_states=[{"control_key": "obstruction", "frame_id": "f1",
                                 "state": "inline_attachment_card"}],
            )
        )
        validate_visual_observation(card, request)
        self.assertEqual(route_observation(card, request), "proceed")

    def test_filter_entry_occlusion_is_callable(self):
        """未读入口遮挡可实际调用并路由到恢复。"""

        request = _request("unread_filter", "entry")
        observation = VisualObservationOutput(
            **_observation(request, decision="mismatched", observed_page="list_occluded",
                           control_states=[{"control_key": "unread_badge",
                                            "frame_id": "f1", "state": "unknown_badge"}])
        )
        validate_visual_observation(observation, request)
        self.assertEqual(route_observation(observation, request), "recover")


class CompositionTests(unittest.TestCase):
    """覆盖带帧序标注的拼图、遮蔽和控件局部图。"""

    def test_composition_annotates_order_masks_and_controls(self):
        """拼图保持帧序，应用遮蔽，并额外附加控件局部图行。"""

        from PIL import Image

        first = _solid_png((10, 10, 10))
        second = _solid_png((240, 240, 240))
        frames = [
            FrameImage(frame_id="f1", role="before", png=first,
                       masks=(Rect(0, 0, 20, 20),)),
            FrameImage(frame_id="f2", role="after", png=second),
        ]
        controls = [
            ControlCrop("resume", "f2", Rect(10, 10, 40, 40)),
            ControlCrop("wechat", "f2", Rect(50, 10, 80, 40)),
        ]
        composed = compose_review_image(frames, controls, max_width=400)
        self.assertTrue(composed.startswith(b"\x89PNG\r\n\x1a\n"))
        frames_only = compose_review_image(frames, (), max_width=400)
        with Image.open(BytesIO(composed)) as image:
            composed_height = image.height
            composed_width = image.width
        with Image.open(BytesIO(frames_only)) as image:
            self.assertGreater(composed_height, image.height)
        self.assertEqual(composed_width, 400)
        # 遮蔽矩形在 FRAME 1 的左上区域留下黑色像素；图像在画布内水平居中。
        with Image.open(BytesIO(composed)) as image:
            header = 12 + 24  # padding + label_height
            left = (400 - 120) // 2
            self.assertEqual(image.getpixel((left + 15, header + 5)), (0, 0, 0))

    def test_invalid_frame_bytes_raise_stable_error(self):
        """非 PNG 字节只返回稳定图像错误码。"""

        frames = [FrameImage(frame_id="f1", role="current", png=b"not-a-png")]
        with self.assertRaisesRegex(VisualImageError, "visual_image_invalid"):
            compose_review_image(frames)


class ReviewVisualCallSiteTests(unittest.TestCase):
    """覆盖调用点图像送达、错会话和非法输出的脱敏返回。"""

    def _run(self, point, stage, response: dict, *, request=None, frames=None, **kwargs):
        """用合成 transport 运行一次视觉审核并记录请求体。"""

        captured = {}

        def transport(url, headers, body, timeout_s):
            captured["body"] = body
            return 200, _response(response)

        request = request or _request(point, stage)
        result = review_visual(
            _settings(), request, frames or _frames(point, stage),
            transport=transport, **kwargs,
        )
        return result, captured, request

    def test_model_receives_review_image_and_only_desensitized_structure(self):
        """调用点确实发送图像，请求正文只含枚举、身份引用和帧引用。"""

        request = _request("unread_resume", "after_click")
        rows = [
            {"control_key": "resume", "frame_id": "f1", "state": "present"},
            {"control_key": "resume", "frame_id": "f2", "state": "green_check"},
            {"control_key": "wechat", "frame_id": "f2", "state": "clock_requesting"},
            {"control_key": "phone", "frame_id": "f2", "state": "clock_requesting"},
        ]
        observation = _observation(
            request, observed_page="resume_check_appeared", control_states=rows
        )
        result, captured, request = self._run(
            "unread_resume", "after_click", observation, request=request,
            controls=[ControlCrop("resume", "f2", Rect(0, 0, 60, 60))],
        )
        self.assertTrue(result.passed, result.reason)
        self.assertEqual(result.frames, (
            ("f1", "evidence/unread_resume/after_click/f1.png"),
            ("f2", "evidence/unread_resume/after_click/f2.png"),
        ))

        body = json.loads(captured["body"].decode("utf-8"))
        content = body["messages"][1]["content"]
        self.assertEqual(content[0]["type"], "text")
        instruction, payload = content[0]["text"].rsplit("\n", 1)
        self.assertIn("control_states", instruction)
        text_payload = json.loads(payload)
        self.assertEqual(text_payload["review_point"], "unread_resume")
        self.assertEqual(text_payload["stage"], "after_click")
        self.assertEqual([frame["frame_id"] for frame in text_payload["frames"]], ["f1", "f2"])
        self.assertEqual(text_payload["expected_package"], _DEFAULT_PACKAGE)
        self.assertNotIn("chat_text", text_payload)
        self.assertNotIn("coordinate", json.dumps(text_payload))

        self.assertEqual(content[1]["type"], "image_url")
        data_url = content[1]["image_url"]["url"]
        self.assertTrue(data_url.startswith("data:image/png;base64,"))
        from PIL import Image
        with Image.open(BytesIO(base64.b64decode(data_url.split(",", 1)[1]))) as image:
            self.assertGreater(image.width, 0)

    def test_entry_action_is_distinguishable_at_call_site(self):
        """入口可执行返回 execute，已请求中返回 skip，缺失返回 hold。"""

        request = _request("unread_wechat", "entry_check")
        base = _observation(request)["control_states"]

        def run(page, state, decision):
            rows = [dict(row) for row in base]
            for row in rows:
                if row["control_key"] == "wechat":
                    row["state"] = state
            values = _observation(request, decision=decision, observed_page=page,
                                  control_states=rows)
            result, _, _ = self._run("unread_wechat", "entry_check", values,
                                     request=request)
            return result

        actionable = run("wechat_actionable", "present", "matched")
        self.assertEqual(actionable.action, "execute")
        self.assertTrue(actionable.clickable)

        already = run("wechat_already_requesting", "clock_requesting", "matched")
        self.assertEqual(already.status, "skip")
        self.assertEqual(already.action, "skip")
        self.assertFalse(already.clickable)

        missing = run("wechat_missing", "absent", "mismatched")
        self.assertEqual(missing.action, "hold")
        self.assertFalse(missing.clickable)

    def test_wrong_session_response_does_not_pass(self):
        """仍需身份的审核点返回身份不符时，调用点不放行且只返回脱敏状态。"""

        request = _request("unread_top_entries", "entry_check")
        rows = _observation(request)["control_states"]
        for row in rows:
            row["state"] = "present"
        observation = _observation(
            request, decision="mismatched", observed_page="chat_target",
            identity="identity_mismatch", control_states=rows,
        )
        result, _, _ = self._run("unread_top_entries", "entry_check", observation,
                                 request=request)
        self.assertFalse(result.passed)
        self.assertEqual(result.route, "pause")
        self.assertNotIn("合成联系人", repr(result))
        self.assertIsInstance(result, VisualReviewResult)

    def test_forged_frame_output_is_rejected(self):
        """模型伪造本次请求外的帧引用时，调用点返回非法输出。"""

        request = _request("jobs_greeting_send", "send_check")
        observation = _observation(request, evidence_frames=["f1", "f3"])
        result, _, _ = self._run("jobs_greeting_send", "send_check", observation,
                                 request=request)
        self.assertEqual(result.status, "invalid_output")
        self.assertFalse(result.passed)

    def test_undetermined_output_routes_to_recapture(self):
        """证据冲突或过渡不明时只要求重新取证。"""

        request = _request("unread_capture", "capture_check")
        observation = _observation(
            request, decision="undetermined", observed_page="page_unknown",
            undetermined_reason="transition_in_progress", identity="not_applicable",
        )
        result, _, _ = self._run("unread_capture", "capture_check", observation,
                                 request=request)
        self.assertFalse(result.passed)
        self.assertEqual(result.route, "recapture")


if __name__ == "__main__":
    unittest.main()
