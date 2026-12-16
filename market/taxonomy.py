"""加载并校验版本化技能词表，提供确定性的别名归一。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any


_TAG_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")


class TaxonomyError(ValueError):
    """表示技能词表格式错误，并提供不含词表内容的稳定原因码。"""

    def __init__(self, code: str) -> None:
        """保存 taxonomy 读取或校验失败的稳定代码。"""
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class TaxonomyTag:
    """保存一个规范标签、类别、通用别名和可选展示释义。"""

    tag: str
    category: str
    aliases: tuple[str, ...]
    label_zh: str = ""
    hint_zh: str = ""


class Taxonomy:
    """持有经过验证的技能标签，并将规范名或别名归一为标签。"""

    def __init__(self, version: str, tags: tuple[TaxonomyTag, ...]) -> None:
        """构造已验证 taxonomy；通常应使用 ``load`` 加载文件。"""
        self.version = version
        self.tags = tags
        self._lookup = {
            self._normalize_key(name): entry.tag
            for entry in tags
            for name in (entry.tag, *entry.aliases)
        }

    @property
    def display_glossary(self) -> dict[str, dict[str, str]]:
        """返回供报告展示使用的中文标签名与通用说明。"""
        return {entry.tag: {"label_zh": entry.label_zh, "hint_zh": entry.hint_zh}
                for entry in self.tags}

    @staticmethod
    def _normalize_key(raw: str) -> str:
        """按大小写折叠及连续空白折叠生成比较键。"""
        return " ".join(raw.split()).casefold()

    @classmethod
    def from_data(cls, data: Any) -> Taxonomy:
        """从解码后的 JSON 对象加载词表并验证标签、别名和版本。"""
        if not isinstance(data, dict) or not isinstance(data.get("version"), str) or not data["version"].strip():
            raise TaxonomyError("version_invalid")
        raw_tags = data.get("tags")
        if not isinstance(raw_tags, list):
            raise TaxonomyError("tags_invalid")
        tags: list[TaxonomyTag] = []
        seen_tags: set[str] = set()
        seen_names: set[str] = set()
        for raw in raw_tags:
            if not isinstance(raw, dict):
                raise TaxonomyError("tag_entry_invalid")
            tag = raw.get("tag")
            category = raw.get("category")
            aliases = raw.get("aliases")
            label_zh = raw.get("label_zh", "")
            hint_zh = raw.get("hint_zh", "")
            if not isinstance(tag, str) or not _TAG_PATTERN.fullmatch(tag):
                raise TaxonomyError("tag_invalid")
            if tag in seen_tags:
                raise TaxonomyError("duplicate_tag")
            if not isinstance(category, str) or not category.strip():
                raise TaxonomyError("category_invalid")
            if not isinstance(aliases, list) or any(not isinstance(alias, str) or not alias.strip() for alias in aliases):
                raise TaxonomyError("aliases_invalid")
            if not isinstance(label_zh, str) or ("label_zh" in raw and not label_zh.strip()):
                raise TaxonomyError("label_zh_invalid")
            if not isinstance(hint_zh, str) or ("hint_zh" in raw and not hint_zh.strip()):
                raise TaxonomyError("hint_zh_invalid")
            names = [tag, *aliases]
            normalized = [cls._normalize_key(name) for name in names]
            if len(set(normalized)) != len(normalized) or any(name in seen_names for name in normalized):
                raise TaxonomyError("duplicate_alias")
            seen_tags.add(tag)
            seen_names.update(normalized)
            tags.append(TaxonomyTag(tag, category.strip(), tuple(aliases), label_zh.strip(), hint_zh.strip()))
        return cls(data["version"].strip(), tuple(tags))

    @classmethod
    def load(cls, path: str | Path) -> Taxonomy:
        """从 JSON 文件读取并验证版本化技能词表。"""
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise TaxonomyError("taxonomy_unavailable") from exc
        return cls.from_data(data)

    def normalize(self, raw: str) -> str | None:
        """将规范标签或别名按大小写和空白规则归一，未命中时返回 None。"""
        if not isinstance(raw, str):
            return None
        return self._lookup.get(self._normalize_key(raw))
