"""验证受限视觉审核合同、12 个审核点、图像拼制、帧序/引用与条件边路由。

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
    ForegroundFacts,
    FrameInput,
    TargetFacts,
    VisualObservationOutput,
    VisualReviewResult,
    build_visual_request,
    review_spec,
    review_visual,
    route_observation,
    validate_visual_observation,
)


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


def _foreground(*, verified: bool = True, page: str = "chat") -> ForegroundFacts:
    """构造由设备核验的合成前台事实。"""

    return ForegroundFacts(
        page=page,
        package="com.example.boss" if verified else None,
        capture_verified=verified,
    )


def _target() -> TargetFacts:
    """构造只含合成身份字段的 XML 目标事实。"""

    return TargetFacts(
        job="合成职位", company="合成公司", contact="合成联系人",
        conversation_ref="conv:synthetic", job_ref="job:synthetic",
    )


def _frames(point: str, png_by_role: dict[str, bytes] | None = None) -> list[FrameInput]:
    """按审核点声明的帧角色构造合成帧输入。"""

    spec = review_spec(point)
    images = png_by_role or {}
    return [
        FrameInput(
            frame_id=f"f{index}",
            role=role,
            caption=f"{role} 合成帧",
            source_ref=f"evidence/{point}/f{index}.png",
            png=images.get(role, _solid_png((index * 40, 120, 200))),
        )
        for index, role in enumerate(spec.frames, start=1)
    ]


def _request(point: str, **overrides):
    """构建带合成前台与身份事实的审核请求。"""

    spec = review_spec(point)
    values = {
        "capture_ref": f"capture:{point}",
        "foreground": _foreground(),
        "target": _target() if spec.identity_required else None,
    }
    values.update(overrides)
    return build_visual_request(point, _frames(point), **values)


def _observation(request, **overrides) -> dict:
    """构造与请求绑定、默认匹配成功的合成观察值。"""

    spec = review_spec(request.review_point)
    values = {
        "step": request.review_point,
        "decision": "matched",
        "observed_page": spec.matched_observations[0],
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
    """覆盖 12 个审核点注册、观察集合和合成匹配观察。"""

    def test_all_twelve_review_points_are_registered(self):
        """方案中的 12 个时点各有一个自洽注册项。"""

        self.assertEqual(len(REVIEW_POINTS), 12)
        self.assertEqual(len(set(REVIEW_POINTS)), 12)
        for point in REVIEW_POINTS:
            with self.subTest(point=point):
                spec = review_spec(point)
                self.assertIn(tuple(spec.frames), {
                    ("single",), ("before", "after"), ("before", "action", "after"),
                })
                self.assertTrue(spec.allowed_observations)
                self.assertTrue(set(spec.matched_observations) <= set(spec.allowed_observations))
                for control in spec.controls:
                    self.assertIn(control.frame_role, spec.frames)
                    self.assertTrue(control.allowed_states)

    def test_every_point_accepts_a_synthetic_matched_observation(self):
        """每个审核点都能构建请求并通过合成匹配观察，路由为放行。"""

        for point in REVIEW_POINTS:
            with self.subTest(point=point):
                request = _request(point)
                observation = VisualObservationOutput(**_observation(request))
                validate_visual_observation(observation, request)
                self.assertEqual(route_observation(observation, request), "proceed")

    def test_prompt_version_matches_contract(self):
        """外置提示词首行版本与合同常量一致。"""

        prompt = validate_prompt_file("llm/prompts/visual_review/system.md")
        self.assertTrue(prompt.valid, prompt.error_code)
        self.assertEqual(prompt.version, "visual_review_v1")


class FrameOrderAndReferenceTests(unittest.TestCase):
    """覆盖帧序、本次请求外引用和重复引用的拒绝。"""

    def test_reversed_frame_order_is_rejected(self):
        """两帧对照必须按声明顺序引用，颠倒即拒绝。"""

        request = _request("jobs_greeting_send")
        observation = VisualObservationOutput(
            **_observation(request, evidence_frames=["f2", "f1"])
        )
        with self.assertRaisesRegex(ValueError, "visual_frame_order_mismatch"):
            validate_visual_observation(observation, request)

    def test_forged_frame_reference_is_rejected(self):
        """引用本次请求之外的帧序号必须被拒绝。"""

        request = _request("jobs_greeting_send")
        observation = VisualObservationOutput(
            **_observation(request, evidence_frames=["f1", "f3"])
        )
        with self.assertRaisesRegex(ValueError, "visual_frame_not_supplied"):
            validate_visual_observation(observation, request)

    def test_matched_pair_must_reference_both_frames(self):
        """两帧审核在非不确定结论下必须引用全部帧。"""

        request = _request("jobs_greeting_send")
        observation = VisualObservationOutput(**_observation(request, evidence_frames=["f1"]))
        with self.assertRaisesRegex(ValueError, "visual_frame_order_mismatch"):
            validate_visual_observation(observation, request)

    def test_duplicate_evidence_frame_is_rejected_by_contract(self):
        """重复帧引用在合同层即被拒绝。"""

        request = _request("jobs_greeting_send")
        with self.assertRaises(ValidationError):
            VisualObservationOutput(**_observation(request, evidence_frames=["f1", "f1"]))


class ControlBindingTests(unittest.TestCase):
    """覆盖控件键、帧绑定和状态允许值的严格校验。"""

    def test_missing_control_state_breaks_binding(self):
        """缺少任一控件观察都不放行。"""

        request = _request("unread_resume")
        rows = _observation(request)["control_states"][:-1]
        observation = VisualObservationOutput(**_observation(request, control_states=rows))
        with self.assertRaisesRegex(ValueError, "visual_control_binding_mismatch"):
            validate_visual_observation(observation, request)

    def test_extra_control_state_breaks_binding(self):
        """增加请求未声明的控件观察同样拒绝。"""

        request = _request("unread_resume")
        rows = _observation(request)["control_states"] + [
            {"control_key": "other", "frame_id": "f2", "state": "present"}
        ]
        observation = VisualObservationOutput(**_observation(request, control_states=rows))
        with self.assertRaisesRegex(ValueError, "visual_control_binding_mismatch"):
            validate_visual_observation(observation, request)

    def test_state_outside_allowed_states_is_rejected(self):
        """动作前简历项不允许出现青绿对勾状态。"""

        request = _request("unread_resume")
        rows = _observation(request)["control_states"]
        rows[0] = {"control_key": "resume", "frame_id": "f1", "state": "green_check"}
        observation = VisualObservationOutput(**_observation(request, control_states=rows))
        with self.assertRaisesRegex(ValueError, "visual_control_state_not_allowed"):
            validate_visual_observation(observation, request)


class IdentityForegroundTests(unittest.TestCase):
    """覆盖错会话、前台不一致和身份必填约束。"""

    def test_wrong_session_does_not_pass(self):
        """身份明确不符时即使页面是聊天也不放行，路由为暂停。"""

        request = _request("unread_chat_open")
        values = _observation(
            request, decision="mismatched", observed_page="chat_target",
            identity="identity_mismatch",
        )
        observation = VisualObservationOutput(**values)
        validate_visual_observation(observation, request)
        self.assertEqual(route_observation(observation, request), "pause")

    def test_identity_required_but_not_applicable_is_rejected(self):
        """要求身份核对的步骤不能填 not_applicable。"""

        request = _request("unread_chat_open")
        observation = VisualObservationOutput(
            **_observation(request, identity="not_applicable")
        )
        with self.assertRaisesRegex(ValueError, "visual_identity_missing"):
            validate_visual_observation(observation, request)

    def test_matched_requires_foreground_match_and_confirmed_identity(self):
        """结论为匹配时前台必须一致且身份必须确认。"""

        request = _request("unread_chat_open")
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

    def test_foreground_mismatch_routes_to_recapture(self):
        """前台与截图冲突时条件边只要求重新取证，不推进业务。"""

        request = _request("jobs_list_source")
        observation = VisualObservationOutput(
            **_observation(
                request, decision="mismatched", observed_page="jobs_list_recommended",
                foreground_matches=False,
            )
        )
        validate_visual_observation(observation, request)
        self.assertEqual(route_observation(observation, request), "recapture")


class IllegalOutputTests(unittest.TestCase):
    """覆盖非法输出字段、枚举和不确定原因的拒绝。"""

    def test_action_coordinate_and_free_text_fields_are_rejected(self):
        """模型不能输出动作、坐标、命令或聊天回复字段。"""

        request = _request("unread_chat_open")
        forbidden = (
            {"coordinate": "10,20"},
            {"command": "adb shell input tap 1 2"},
            {"text": "任意回复"},
            {"action": "tap"},
            {"authorize_send": True},
        )
        for extra in forbidden:
            with self.subTest(extra=extra), self.assertRaises(ValidationError):
                VisualObservationOutput(**{**_observation(request), **extra})

    def test_invalid_enums_are_rejected(self):
        """步骤、结论、页面、身份和控件状态都必须属于枚举。"""

        request = _request("unread_chat_open")
        broken = (
            {"step": "unknown_step"},
            {"decision": "confirm"},
            {"observed_page": "popup"},
            {"identity": "same"},
            {"undetermined_reason": "because"},
        )
        for override in broken:
            with self.subTest(override=override), self.assertRaises(ValidationError):
                VisualObservationOutput(**_observation(request, **override))
        rows = _observation(request)["control_states"]
        rows[0] = {"control_key": "obstruction", "frame_id": "f1", "state": "clicked"}
        with self.assertRaises(ValidationError):
            VisualObservationOutput(**_observation(request, control_states=rows))

    def test_undetermined_reason_consistency(self):
        """不确定结论必须给原因，确定结论不得携带原因。"""

        request = _request("unread_chat_open")
        with self.assertRaises(ValidationError):
            VisualObservationOutput(
                **_observation(request, decision="undetermined", observed_page="page_unknown")
            )
        with self.assertRaises(ValidationError):
            VisualObservationOutput(**_observation(request, undetermined_reason="other"))


class TopThreeDisambiguationTests(unittest.TestCase):
    """覆盖简历对勾、双时钟、未知角标和真假遮挡的区分。"""

    def test_resume_check_and_two_clocks_are_reported_separately(self):
        """简历青绿对勾、微信时钟和电话时钟可同时正确归位。"""

        request = _request("unread_resume")
        rows = [
            {"control_key": "resume", "frame_id": "f1", "state": "present"},
            {"control_key": "resume", "frame_id": "f2", "state": "green_check"},
            {"control_key": "wechat", "frame_id": "f2", "state": "clock_requesting"},
            {"control_key": "phone", "frame_id": "f2", "state": "clock_requesting"},
        ]
        observation = VisualObservationOutput(
            **_observation(request, observed_page="resume_check_appeared", control_states=rows)
        )
        validate_visual_observation(observation, request)
        self.assertEqual(route_observation(observation, request), "proceed")

    def test_wechat_and_phone_clocks_are_independent(self):
        """换微信匹配时仍必须单独报告电话和简历入口状态。"""

        request = _request("unread_wechat")
        rows = [
            {"control_key": "wechat", "frame_id": "f1", "state": "present"},
            {"control_key": "wechat", "frame_id": "f2", "state": "dialog_confirm"},
            {"control_key": "wechat", "frame_id": "f3", "state": "clock_requesting"},
            {"control_key": "phone", "frame_id": "f3", "state": "clock_requesting"},
            {"control_key": "resume", "frame_id": "f3", "state": "green_check"},
        ]
        observation = VisualObservationOutput(
            **_observation(
                request, observed_page="wechat_clock_requesting", control_states=rows
            )
        )
        validate_visual_observation(observation, request)
        self.assertEqual(route_observation(observation, request), "proceed")

    def test_unknown_badge_is_observed_but_not_matched(self):
        """未知角标可作为观察，但不构成匹配成功。"""

        request = _request("unread_filter")
        rows = [{"control_key": "unread_badge", "frame_id": "f2", "state": "unknown_badge"}]
        observation = VisualObservationOutput(
            **_observation(
                request, decision="mismatched", observed_page="filter_unapplied",
                control_states=rows,
            )
        )
        validate_visual_observation(observation, request)
        self.assertEqual(route_observation(observation, request), "pause")

    def test_real_dialog_recovers_but_inline_card_proceeds(self):
        """真阻挡弹窗走单步恢复，消息内嵌附件卡不作为弹窗处理。"""

        dialog_request = _request("unread_chat_open")
        dialog = VisualObservationOutput(
            **_observation(
                dialog_request, decision="mismatched", observed_page="blocking_dialog",
                control_states=[{"control_key": "obstruction", "frame_id": "f1",
                                 "state": "blocking_dialog"}],
            )
        )
        validate_visual_observation(dialog, dialog_request)
        self.assertEqual(route_observation(dialog, dialog_request), "recover")

        card = VisualObservationOutput(
            **_observation(
                dialog_request, observed_page="inline_attachment_card",
                control_states=[{"control_key": "obstruction", "frame_id": "f1",
                                 "state": "inline_attachment_card"}],
            )
        )
        validate_visual_observation(card, dialog_request)
        self.assertEqual(route_observation(card, dialog_request), "proceed")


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

        frames = [FrameImage(frame_id="f1", role="single", png=b"not-a-png")]
        with self.assertRaisesRegex(VisualImageError, "visual_image_invalid"):
            compose_review_image(frames)


class ReviewVisualCallSiteTests(unittest.TestCase):
    """覆盖调用点图像送达、前台守卫、错会话和非法输出的脱敏返回。"""

    def _run(self, point, response: dict, *, request=None, frames=None, **kwargs):
        """用合成 transport 运行一次视觉审核并记录请求体。"""

        captured = {}

        def transport(url, headers, body, timeout_s):
            captured["body"] = body
            return 200, _response(response)

        request = request or _request(point)
        result = review_visual(
            _settings(), request, frames or _frames(point),
            transport=transport, **kwargs,
        )
        return result, captured, request

    def test_model_receives_review_image_and_only_desensitized_structure(self):
        """调用点确实发送图像，请求正文只含枚举、身份引用和帧引用。"""

        request = _request("unread_resume")
        observation = _observation(
            request,
            observed_page="resume_check_appeared",
            control_states=[
                {"control_key": "resume", "frame_id": "f1", "state": "present"},
                {"control_key": "resume", "frame_id": "f2", "state": "green_check"},
                {"control_key": "wechat", "frame_id": "f2", "state": "clock_requesting"},
                {"control_key": "phone", "frame_id": "f2", "state": "clock_requesting"},
            ],
        )
        result, captured, request = self._run(
            "unread_resume", observation, request=request,
            controls=[ControlCrop("resume", "f2", Rect(0, 0, 60, 60))],
        )
        self.assertTrue(result.passed, result.reason)
        self.assertEqual(result.frames, (
            ("f1", "evidence/unread_resume/f1.png"),
            ("f2", "evidence/unread_resume/f2.png"),
        ))

        body = json.loads(captured["body"].decode("utf-8"))
        content = body["messages"][1]["content"]
        self.assertEqual(content[0]["type"], "text")
        text_payload = json.loads(content[0]["text"])
        self.assertEqual(text_payload["review_point"], "unread_resume")
        self.assertEqual([frame["frame_id"] for frame in text_payload["frames"]], ["f1", "f2"])
        self.assertNotIn("chat_text", text_payload)
        self.assertNotIn("coordinate", json.dumps(text_payload))

        self.assertEqual(content[1]["type"], "image_url")
        data_url = content[1]["image_url"]["url"]
        self.assertTrue(data_url.startswith("data:image/png;base64,"))
        from PIL import Image
        with Image.open(BytesIO(base64.b64decode(data_url.split(",", 1)[1]))) as image:
            self.assertGreater(image.width, 0)

    def test_unverified_foreground_never_uploads_other_app_screen(self):
        """前台未核验时不调用模型、不上传无关画面。"""

        requests = []

        def transport(url, headers, body, timeout_s):
            requests.append(body)
            return 200, _response({})

        request = _request(
            "unread_chat_open",
            foreground=ForegroundFacts(page="unknown", package=None, capture_verified=False),
        )
        result = review_visual(_settings(), request, _frames("unread_chat_open"),
                                transport=transport)
        self.assertEqual(result.status, "foreground_unverified")
        self.assertFalse(result.passed)
        self.assertEqual(requests, [])

    def test_wrong_session_response_does_not_pass(self):
        """合成模型返回身份不符时，调用点不放行且只返回脱敏状态。"""

        request = _request("unread_chat_open")
        observation = _observation(
            request, decision="mismatched", observed_page="chat_target",
            identity="identity_mismatch",
            control_states=[{"control_key": "obstruction", "frame_id": "f1", "state": "none"}],
        )
        result, _, _ = self._run("unread_chat_open", observation, request=request)
        self.assertFalse(result.passed)
        self.assertEqual(result.route, "pause")
        self.assertNotIn("合成联系人", repr(result))
        self.assertIsInstance(result, VisualReviewResult)

    def test_forged_frame_output_is_rejected(self):
        """模型伪造本次请求外的帧引用时，调用点返回非法输出。"""

        request = _request("jobs_greeting_send")
        observation = _observation(request, evidence_frames=["f1", "f3"])
        result, _, _ = self._run("jobs_greeting_send", observation, request=request)
        self.assertEqual(result.status, "invalid_output")
        self.assertFalse(result.passed)

    def test_undetermined_output_routes_to_recapture(self):
        """证据冲突或过渡不明时只要求重新取证。"""

        request = _request("unread_capture")
        observation = _observation(
            request, decision="undetermined", observed_page="page_unknown",
            undetermined_reason="transition_in_progress", identity="identity_ambiguous",
        )
        result, _, _ = self._run("unread_capture", observation, request=request)
        self.assertFalse(result.passed)
        self.assertEqual(result.route, "recapture")


if __name__ == "__main__":
    unittest.main()
