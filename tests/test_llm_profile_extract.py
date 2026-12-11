"""人工答复候选抽取适配器的合成合同测试。"""

import unittest
from unittest.mock import patch

from config.settings import Settings
from llm.client import JsonCallResult
from llm.profile_extract import extract_profile_candidates


def _settings() -> Settings:
    """返回合成 LLM 配置。"""

    return Settings(
        llm_base_url="https://example.invalid/v1",
        llm_model="synthetic-model",
        llm_api_key="synthetic-key",
    )


def _entry(text: str, entry_id: str = "cand_1") -> dict:
    """构造一条合成候选条目字典。"""

    return {
        "id": entry_id, "section": "experience", "topic": "合成经验",
        "text": text, "kind": "fact", "order": 0,
    }


class ProfileExtractTests(unittest.TestCase):
    """数字溯源、去重、错误透传与提示词合同测试。"""

    def test_filters_ungrounded_numbers_and_duplicates(self):
        """无原文数字与重复条目被丢弃，有据条目保留。"""

        value = {
            "schema_version": 1, "revision": 0,
            "entries": [
                _entry("合成经验 5 年"),
                _entry("合成经验 9 年", "cand_2"),
                _entry("合成经验 5 年", "cand_3"),
            ],
        }
        calls = []

        def fake_request(settings, prompt, payload, **kwargs):
            """记录调用并返回合成结构化结果。"""

            calls.append((prompt, payload, kwargs))
            return JsonCallResult(value=value)

        with patch("llm.profile_extract.request_json", side_effect=fake_request):
            result = extract_profile_candidates(
                _settings(), "合成问题", "我有 5 年相关经验。",
            )

        self.assertIsNone(result.error_code)
        self.assertEqual([entry.text for entry in result.entries], ["合成经验 5 年"])
        self.assertEqual(result.filtered_count, 2)
        self.assertIn("候选人已核验的答复原文", calls[0][0])
        self.assertEqual(calls[0][2]["stage"], "profile_extract")

    def test_transport_error_is_passed_through_without_entries(self):
        """传输错误以稳定码返回且不产出条目。"""

        with patch(
            "llm.profile_extract.request_json",
            return_value=JsonCallResult(error_code="llm_timeout"),
        ):
            result = extract_profile_candidates(_settings(), None, "合成答复。")

        self.assertEqual(result.error_code, "llm_timeout")
        self.assertEqual(result.entries, ())

    def test_invalid_model_output_is_stable_error(self):
        """不符合 ResumeData 合同的输出返回稳定错误码。"""

        with patch(
            "llm.profile_extract.request_json",
            return_value=JsonCallResult(value={"unexpected": True}),
        ):
            result = extract_profile_candidates(_settings(), None, "合成答复。")

        self.assertEqual(result.error_code, "profile_extract_invalid")


if __name__ == "__main__":
    unittest.main()
