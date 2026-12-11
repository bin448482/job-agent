"""验证 UI 异常恢复合同、可选的 PNG 多模态载荷和图像边界。"""

import base64
import json
import unittest

from pydantic import ValidationError

from config.settings import Settings
from llm.client import MAX_IMAGE_BYTES, request_json
from llm.schemas import (
    UiRecoveryPlan,
    UiRecoveryRequest,
    validate_ui_recovery_plan,
)

_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


def _settings() -> Settings:
    """构造不访问真实网络的合成 LLM 配置。"""

    return Settings(
        llm_base_url="https://example.test/v1",
        llm_model="synthetic-model",
        llm_api_key="synthetic-key",
        llm_timeout_s=5,
    )


def _request(**overrides) -> UiRecoveryRequest:
    """构造只含合成候选的 UI 恢复请求。"""

    values = {
        "contract_version": "ui_recovery.v1",
        "prompt_version": "ui_recovery_v1",
        "expected_page": "chat",
        "observed_page": "unknown",
        "candidates": [
            {"candidate_id": "c1", "role": "dialog_dismiss", "label": "知道了"},
            {"candidate_id": "c2", "role": "back", "label": None},
        ],
        "allowed_recovery_intents": ["dismiss_dialog", "navigate_back"],
        "visual_evidence_supplied": True,
    }
    values.update(overrides)
    return UiRecoveryRequest(**values)


def _plan(**overrides) -> dict[str, str]:
    """构造合法的恢复计划 JSON 值。"""

    values = {
        "anomaly": "blocking_dialog",
        "candidate_id": "c1",
        "recovery_intent": "dismiss_dialog",
    }
    values.update(overrides)
    return values


def _response(content: dict[str, str]) -> bytes:
    """包装一条合成的 OpenAI-compatible 完成响应。"""

    return json.dumps(
        {"choices": [{"message": {"content": json.dumps(content, ensure_ascii=False)}}]},
        ensure_ascii=False,
    ).encode("utf-8")


class UiRecoveryContractTests(unittest.TestCase):
    """覆盖恢复合同的严格字段、候选绑定和有界请求。"""

    def test_strict_plan_rejects_unbound_fields_and_unknown_enums(self):
        """计划只能含三个业务字段，且枚举和候选 ID 必须合法。"""

        self.assertEqual(UiRecoveryPlan(**_plan()).candidate_id, "c1")
        forbidden = (
            {"coordinate": "100,200"},
            {"command": "adb shell input tap 1 2"},
            {"text": "任意回复"},
            {"authorize_send": True},
            {"next_stage": "continue"},
        )
        for extra in forbidden:
            with self.subTest(extra=extra), self.assertRaises(ValidationError):
                UiRecoveryPlan(**{**_plan(), **extra})
        for broken in (
            _plan(recovery_intent="send_message"),
            _plan(anomaly="popup"),
            _plan(candidate_id="C 1"),
            _plan(candidate_id=""),
        ):
            with self.subTest(broken=broken), self.assertRaises(ValidationError):
                UiRecoveryPlan(**broken)

    def test_request_bounds_and_plan_binding(self):
        """重复/超量候选与请求外选择必须被拒绝。"""

        for overrides in (
            {"candidates": _request().candidates * 2},
            {"candidates": []},
            {"candidates": [
                {"candidate_id": f"c{index}", "role": "button"}
                for index in range(1, 26)
            ]},
            {"allowed_recovery_intents": ["navigate_back", "navigate_back"]},
            {"allowed_recovery_intents": []},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(ValidationError):
                _request(**overrides)
        with self.assertRaises(ValidationError):
            _request(candidates=[{"candidate_id": "c1", "role": "button",
                                  "label": "x" * 121}])

        request = _request()
        validate_ui_recovery_plan(UiRecoveryPlan(**_plan()), request)
        with self.assertRaisesRegex(ValueError, "ui_candidate_not_supplied"):
            validate_ui_recovery_plan(UiRecoveryPlan(**_plan(candidate_id="c3")), request)
        with self.assertRaisesRegex(ValueError, "recovery_intent_not_allowed"):
            validate_ui_recovery_plan(
                UiRecoveryPlan(**_plan(recovery_intent="retry_control")), request
            )

        stop_request = _request(allowed_recovery_intents=["dismiss_dialog", "stop"])
        validate_ui_recovery_plan(
            UiRecoveryPlan(anomaly="unknown_anomaly", candidate_id=None, recovery_intent="stop"),
            stop_request,
        )
        with self.assertRaisesRegex(ValueError, "stop_plan_must_not_select_candidate"):
            validate_ui_recovery_plan(
                UiRecoveryPlan(**_plan(recovery_intent="stop")), stop_request
            )
        with self.assertRaisesRegex(ValueError, "recovery_candidate_required"):
            validate_ui_recovery_plan(
                UiRecoveryPlan(
                    anomaly="blocking_dialog", candidate_id=None, recovery_intent="dismiss_dialog"
                ),
                request,
            )


class MultimodalPayloadTests(unittest.TestCase):
    """覆盖纯文本兼容、PNG data URL 组成和图像输入拒绝。"""

    def test_text_request_keeps_existing_string_content(self):
        """省略 image_png 时 user 消息仍是原 JSON 字符串。"""

        captured = {}

        def transport(url, headers, body, timeout_s):
            captured["body"] = body
            return 200, _response(_plan())

        payload = _request()
        result = request_json(
            _settings(), "只输出 JSON。", payload,
            response_schema=UiRecoveryPlan, transport=transport,
        )

        self.assertIsNone(result.error_code)
        self.assertEqual(result.value, _plan())
        body = json.loads(captured["body"].decode("utf-8"))
        self.assertEqual(body["messages"][1]["content"],
                         payload.model_dump_json(exclude_none=False))
        self.assertNotIn("image_url", captured["body"].decode("utf-8"))

    def test_request_sets_application_user_agent(self):
        """请求显式带应用 User-Agent，避免兼容服务按默认 Python-urllib 拦截。"""

        captured = {}

        def transport(url, headers, body, timeout_s):
            captured["headers"] = dict(headers)
            return 200, _response(_plan())

        result = request_json(
            _settings(), "只输出 JSON。", _request(),
            response_schema=UiRecoveryPlan, transport=transport,
        )

        self.assertIsNone(result.error_code)
        agent = captured["headers"].get("User-Agent")
        self.assertTrue(agent)
        self.assertNotIn("urllib", agent.casefold())

    def test_png_request_forms_openai_image_url_payload(self):
        """提供 PNG 时文本和 image_url 共同组成同一条 user 消息。"""

        captured = {}

        def transport(url, headers, body, timeout_s):
            captured["body"] = body
            return 200, _response(_plan())

        payload = _request()
        result = request_json(
            _settings(), "只输出 JSON。", payload,
            response_schema=UiRecoveryPlan, transport=transport, image_png=_PNG,
        )

        self.assertIsNone(result.error_code)
        body = json.loads(captured["body"].decode("utf-8"))
        content = body["messages"][1]["content"]
        self.assertEqual(content[0], {
            "type": "text",
            "text": payload.model_dump_json(exclude_none=False),
        })
        self.assertEqual(content[1]["type"], "image_url")
        data_url = content[1]["image_url"]["url"]
        self.assertTrue(data_url.startswith("data:image/png;base64,"))
        self.assertEqual(base64.b64decode(data_url.split(",", 1)[1]), _PNG)

    def test_invalid_or_oversized_png_is_rejected_before_transport(self):
        """签名、类型和大小不合规时返回稳定错误码且不发送请求。"""

        calls = []

        def transport(url, headers, body, timeout_s):
            calls.append(body)
            return 200, _response(_plan())

        invalid_images = (b"", b"GIF89a" + b"\x00" * 16, "not-bytes", b"\x89PNG")
        for image in invalid_images:
            with self.subTest(image=image):
                result = request_json(
                    _settings(), "只输出 JSON。", _request(),
                    response_schema=UiRecoveryPlan, transport=transport,
                    image_png=image,
                )
                self.assertEqual(result.error_code, "llm_image_invalid")

        oversized = _PNG + b"\x00" * (MAX_IMAGE_BYTES - len(_PNG) + 1)
        result = request_json(
            _settings(), "只输出 JSON。", _request(),
            response_schema=UiRecoveryPlan, transport=transport, image_png=oversized,
        )
        self.assertEqual(result.error_code, "llm_image_too_large")
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
