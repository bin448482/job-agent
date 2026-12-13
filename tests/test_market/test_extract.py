"""验证市场语义抽取的结构、来源和词表边界。"""

from __future__ import annotations

import json
import unittest

from config.settings import Settings
from llm.market_extract import (
    extract_job_requirements, extraction_cache_key, jd_hash, map_profile_tags,
    profile_tag_map_cache_key,
)
from llm.resume_data import ResumeEntry
from market.taxonomy import Taxonomy


class FakeTransport:
    """为 request_json 提供内存中的兼容服务响应，不访问网络。"""

    def __init__(self, value: object) -> None:
        """保存预置结构并记录实际发送请求。"""
        self.value = value
        self.calls: list[tuple[str, dict[str, str], bytes, float]] = []

    def __call__(self, url: str, headers: dict[str, str], body: bytes, timeout: float) -> tuple[int, bytes]:
        """返回符合 JSON 客户端封套的合成响应。"""
        self.calls.append((url, headers, body, timeout))
        content = json.dumps(self.value, ensure_ascii=False)
        envelope = json.dumps({"choices": [{"message": {"content": content}}]}, ensure_ascii=False)
        return 200, envelope.encode("utf-8")


def taxonomy() -> Taxonomy:
    """构造包含中文通用别名的微型虚构词表。"""
    return Taxonomy.from_data({"version": "v0", "tags": [
        {"tag": "python", "category": "language", "aliases": ["Python 编程"]},
        {"tag": "cache", "category": "backend", "aliases": ["缓存"]},
    ]})


def settings() -> Settings:
    """返回只供 fake transport 使用的合成模型连接设置。"""
    return Settings(llm_base_url="https://example.invalid/v1", llm_model="synthetic", llm_api_key="synthetic")


class MarketExtractTests(unittest.TestCase):
    """覆盖岗位抽取与画像事实标签映射的程序侧验证。"""

    def test_job_extraction_filters_unproven_and_unknown_and_deduplicates(self) -> None:
        """引用必须来自 JD，未知标签记入 unmapped，同标签 must 覆盖 nice。"""
        transport = FakeTransport({"requirements": [
            {"tag": "缓存", "type": "nice", "evidence_quote": "有缓存经验优先"},
            {"tag": "cache", "type": "must", "evidence_quote": "必须具备 缓存 经验"},
            {"tag": "python", "type": "must", "evidence_quote": "熟悉 Go"},
            {"tag": "独特平台", "type": "nice", "evidence_quote": "熟悉 Python"},
        ], "years_experience": 3, "education": "本科", "role_family": None,
            "seniority": None, "domain": None, "unmapped": []})
        result = extract_job_requirements(settings(), 7, "必须具备 缓存 经验。熟悉 Python", taxonomy(), transport=transport)
        self.assertIsNone(result.error_code)
        self.assertEqual(result.filtered_count, 3)
        self.assertEqual([(item.tag, item.type) for item in result.extraction.requirements], [("cache", "must")])
        self.assertEqual(result.extraction.unmapped, ["独特平台: 熟悉 Python"])
        self.assertEqual(result.extraction.job_id, 7)
        self.assertEqual(len(transport.calls), 1)

    def test_hash_and_cache_key_are_stable(self) -> None:
        """原文哈希和版本化缓存键对相同输入保持稳定。"""
        self.assertEqual(jd_hash("虚构 JD"), jd_hash("虚构 JD"))
        self.assertNotEqual(jd_hash("虚构 JD"), jd_hash("虚构 JD "))
        self.assertEqual(extraction_cache_key(3, jd_hash("x"), "v0"), extraction_cache_key(3, jd_hash("x"), "v0"))

    def test_profile_map_cache_key_tracks_versions_and_entry_content(self) -> None:
        """画像映射键不受输入顺序影响，但画像内容和版本变化会失效。"""
        entries = [
            {"id": "b", "section": "project", "topic": "虚构 B", "text": "文本 B", "kind": "fact", "order": 1},
            {"id": "a", "section": "skill", "topic": "虚构 A", "text": "文本 A", "kind": "fact", "order": 0},
        ]
        key = profile_tag_map_cache_key(5, "v0", entries)
        self.assertEqual(key, profile_tag_map_cache_key(5, "v0", list(reversed(entries))))
        changed_text = [dict(item) for item in entries]
        changed_text[0]["text"] = "改动文本"
        self.assertNotEqual(key, profile_tag_map_cache_key(5, "v0", changed_text))
        self.assertNotEqual(key, profile_tag_map_cache_key(6, "v0", entries))
        self.assertNotEqual(key, profile_tag_map_cache_key(5, "v1", entries))

    def test_empty_jd_and_invalid_model_shape_return_stable_codes(self) -> None:
        """空 JD 不请求模型，结构无效返回稳定抽取错误码。"""
        untouched = FakeTransport({})
        self.assertEqual(extract_job_requirements(settings(), 1, "  ", taxonomy(), transport=untouched).error_code, "input_invalid")
        self.assertEqual(untouched.calls, [])
        invalid = extract_job_requirements(settings(), 1, "任意虚构文本", taxonomy(), transport=FakeTransport({"oops": True}))
        self.assertEqual(invalid.error_code, "market_extract_invalid")

    def test_profile_unknown_fact_id_rejects_whole_mapping(self) -> None:
        """模型引用未输入的事实 ID 时整份映射作废。"""
        entry = ResumeEntry(id="fake_project", section="project", topic="虚构项目", text="处理过虚构数据", order=0)
        result = map_profile_tags(settings(), 2, [entry], taxonomy(), transport=FakeTransport({
            "tags": [{"tag": "python", "fact_ids": ["missing_fact"], "strength": "strong"}]
        }))
        self.assertEqual(result.error_code, "profile_tag_map_invalid")
        self.assertIsNone(result.mapping)

    def test_profile_mapping_drops_unknown_tag_merges_ids_and_strength(self) -> None:
        """中文别名归一；同标签合并事实 ID，任一 strong 即 strong。"""
        entries = [
            ResumeEntry(id="fake_project", section="project", topic="虚构项目", text="使用虚构 Python 工具", order=0),
            ResumeEntry(id="fake_skill", section="skill", topic="虚构技能", text="了解虚构 Python", order=1),
        ]
        result = map_profile_tags(settings(), 4, entries, taxonomy(), transport=FakeTransport({"tags": [
            {"tag": "Python 编程", "fact_ids": ["fake_project"], "strength": "partial"},
            {"tag": "python", "fact_ids": ["fake_skill", "fake_project"], "strength": "strong"},
            {"tag": "unknown", "fact_ids": ["fake_skill"], "strength": "strong"},
        ]}))
        self.assertIsNone(result.error_code)
        self.assertEqual(result.filtered_count, 1)
        self.assertEqual(result.mapping.tags[0].tag, "python")
        self.assertEqual(result.mapping.tags[0].fact_ids, ["fake_project", "fake_skill"])
        self.assertEqual(result.mapping.tags[0].strength, "strong")


if __name__ == "__main__":
    unittest.main()
