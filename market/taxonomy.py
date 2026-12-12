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
    """保存一个规范标签、类别及其通用别名。"""

    tag: str
    category: str
    aliases: tuple[str, ...]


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
            if not isinstance(tag, str) or not _TAG_PATTERN.fullmatch(tag):
                raise TaxonomyError("tag_invalid")
            if tag in seen_tags:
                raise TaxonomyError("duplicate_tag")
            if not isinstance(category, str) or not category.strip():
                raise TaxonomyError("category_invalid")
            if not isinstance(aliases, list) or any(not isinstance(alias, str) or not alias.strip() for alias in aliases):
                raise TaxonomyError("aliases_invalid")
            names = [tag, *aliases]
            normalized = [cls._normalize_key(name) for name in names]
            if len(set(normalized)) != len(normalized) or any(name in seen_names for name in normalized):
                raise TaxonomyError("duplicate_alias")
            seen_tags.add(tag)
            seen_names.update(normalized)
            tags.append(TaxonomyTag(tag, category.strip(), tuple(aliases)))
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
