"""验证 taxonomy 词表读取、格式校验和别名归一。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from market.taxonomy import Taxonomy, TaxonomyError


class TaxonomyTests(unittest.TestCase):
    """验证词表基础合同及合成的非法输入拒绝行为。"""

    def setUp(self) -> None:
        """准备最小的虚构词表以隔离测试场景。"""
        self.data = {"version": "v0", "tags": [
            {"tag": "backend_api", "category": "backend", "aliases": ["service api", "api service"]},
            {"tag": "python", "category": "language", "aliases": ["py language"]},
        ]}

    def test_alias_case_and_whitespace_normalization(self) -> None:
        """别名匹配忽略大小写、首尾空白和连续空白。"""
        taxonomy = Taxonomy.from_data(self.data)
        self.assertEqual(taxonomy.normalize("  SERVICE   API  "), "backend_api")
        self.assertEqual(taxonomy.normalize(" PYTHON "), "python")
        self.assertIsNone(taxonomy.normalize("unmapped label"))

    def test_loads_version_from_json(self) -> None:
        """JSON 文件加载保留词表版本并提供规范标签归一。"""
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "taxonomy.json"
            path.write_text(json.dumps(self.data), encoding="utf-8")
            taxonomy = Taxonomy.load(path)
        self.assertEqual(taxonomy.version, "v0")
        self.assertEqual(taxonomy.normalize("backend_api"), "backend_api")

    def test_rejects_duplicate_tags_and_aliases(self) -> None:
        """重复规范标签、跨标签重复别名和标签别名重名均使用稳定错误码拒绝。"""
        duplicate_tag = {"version": "v0", "tags": [*self.data["tags"], self.data["tags"][0]]}
        with self.assertRaisesRegex(TaxonomyError, "duplicate_tag"):
            Taxonomy.from_data(duplicate_tag)
        duplicate_alias = {"version": "v0", "tags": [
            self.data["tags"][0], {"tag": "python", "category": "language", "aliases": ["SERVICE API"]}
        ]}
        with self.assertRaisesRegex(TaxonomyError, "duplicate_alias"):
            Taxonomy.from_data(duplicate_alias)

    def test_rejects_invalid_tag_and_empty_version(self) -> None:
        """tag 不符合小写 snake_case 规则或 version 为空时拒绝加载。"""
        invalid = {"version": "v0", "tags": [{"tag": "Backend-API", "category": "backend", "aliases": []}]}
        with self.assertRaisesRegex(TaxonomyError, "tag_invalid"):
            Taxonomy.from_data(invalid)
        empty_version = {"version": "  ", "tags": []}
        with self.assertRaisesRegex(TaxonomyError, "version_invalid"):
            Taxonomy.from_data(empty_version)

    def test_optional_display_glossary_is_validated_and_readable(self) -> None:
        """可选中文展示释义保持旧词表兼容，并拒绝空的显式释义。"""
        old_taxonomy = Taxonomy.from_data(self.data)
        self.assertEqual(old_taxonomy.display_glossary["python"], {"label_zh": "", "hint_zh": ""})
        self.data["tags"][0]["label_zh"] = "后端接口"
        self.data["tags"][0]["hint_zh"] = "涉及服务端接口的设计与维护。"
        taxonomy = Taxonomy.from_data(self.data)
        self.assertEqual(taxonomy.display_glossary["backend_api"], {
            "label_zh": "后端接口", "hint_zh": "涉及服务端接口的设计与维护。"})
        for field, code in (("label_zh", "label_zh_invalid"), ("hint_zh", "hint_zh_invalid")):
            invalid = {"version": "v0", "tags": [dict(self.data["tags"][0], **{field: "  "})]}
            with self.subTest(field=field), self.assertRaisesRegex(TaxonomyError, code):
                Taxonomy.from_data(invalid)

    def test_repository_taxonomy_has_v0_display_text_for_every_tag(self) -> None:
        """项目 v0 词表的每个既有标签都有非空中文显示名和通用说明。"""
        path = Path(__file__).resolve().parents[2] / "llm" / "skill_taxonomy.json"
        taxonomy = Taxonomy.load(path)
        self.assertEqual(taxonomy.version, "v0")
        self.assertTrue(taxonomy.tags)
        self.assertTrue(all(entry.label_zh and entry.hint_zh for entry in taxonomy.tags))


if __name__ == "__main__":
    unittest.main()
