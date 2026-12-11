"""将约定标题合同的 Markdown/纯文本简历确定性解析为候选 ResumeData。"""

from __future__ import annotations

import hashlib
import re
from collections import Counter

from .resume_data import ResumeData, ResumeEntry
from .schemas import ResumeSection

_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*\S)\s*$")
_LIST_ITEM = re.compile(r"^\s*[-*]\s+(.*\S)\s*$")

# 先匹配更具体的板块关键词，避免“项目经历”被泛化的“经历”抢走。
_SECTION_KEYWORDS: tuple[tuple[ResumeSection, tuple[str, ...]], ...] = (
    ("summary", ("求职意向", "目标", "简介", "摘要", "求职目标")),
    ("education", ("教育", "学历", "学校")),
    ("project", ("项目", "作品")),
    ("experience", ("工作", "经历", "实习", "任职")),
    ("skill", ("技能", "能力", "技术栈")),
    ("award", ("奖项", "荣誉", "证书", "认证")),
)


def section_for_heading(heading: str) -> ResumeSection:
    """按关键词把标题映射到简历板块；未识别标题归入 other。"""

    for section, keywords in _SECTION_KEYWORDS:
        if any(keyword in heading for keyword in keywords):
            return section
    return "other"


def _stable_id(section: ResumeSection, text: str, taken: Counter[str]) -> str:
    """用板块与正文哈希生成稳定事实键；碰撞时追加序号。"""

    digest = hashlib.sha256(f"{section}\x1f{text}".encode("utf-8")).hexdigest()[:12]
    base = f"imp_{digest}"
    taken[base] += 1
    if taken[base] == 1:
        return base
    return f"{base}_{taken[base]}"


def parse_resume_markdown(text: str, *, revision: int = 0) -> ResumeData:
    """解析 Markdown/纯文本为全待确认的候选 ResumeData，不调用模型、不写文件。

    标题切换当前板块；列表项各为一条，缩进续行并入上一条；空行分隔的
    普通段落各为一条；首个标题前的文本归入 other。
    """

    entries: list[ResumeEntry] = []
    taken: Counter[str] = Counter()
    counters: Counter[ResumeSection] = Counter()
    section: ResumeSection = "other"
    paragraph: list[str] = []
    list_buffer: str | None = None

    def emit(raw: str) -> None:
        """把一段未结构化文本转为一条候选条目并维护稳定键与顺序。"""

        cleaned = raw.strip()
        if not cleaned:
            return
        if len(entries) >= 500:
            raise ValueError("resume_import_too_many_entries")
        if len(cleaned) > 2_000:
            raise ValueError("resume_import_text_too_long")
        topic = cleaned.splitlines()[0].strip()[:120]
        entry = ResumeEntry(
            id=_stable_id(section, cleaned, taken),
            section=section,
            topic=topic,
            text=cleaned,
            order=counters[section],
        )
        counters[section] += 1
        entries.append(entry)

    def flush_paragraph() -> None:
        """收尾当前普通段落缓冲。"""

        if paragraph:
            emit("\n".join(paragraph))
            paragraph.clear()

    def flush_list() -> None:
        """收尾当前列表项缓冲。"""

        nonlocal list_buffer
        if list_buffer is not None:
            emit(list_buffer)
            list_buffer = None

    def flush_all() -> None:
        """按出现顺序收尾段落与列表缓冲。"""

        flush_paragraph()
        flush_list()

    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        heading = _HEADING.match(line)
        if heading:
            flush_all()
            section = section_for_heading(heading.group(1))
            continue
        if not line.strip():
            flush_all()
            continue
        item = _LIST_ITEM.match(line)
        if item:
            flush_paragraph()
            flush_list()
            list_buffer = item.group(1).strip()
            continue
        indented = line[:1] in {" ", "\t"} and (list_buffer is not None or paragraph)
        if list_buffer is not None and indented:
            list_buffer = f"{list_buffer}\n{line.strip()}"
            continue
        if list_buffer is not None:
            # 未缩进的普通行结束上一列表项，按新段落处理。
            flush_list()
        paragraph.append(line.strip())
    flush_all()
    return ResumeData(schema_version=1, revision=revision, entries=entries)


__all__ = ["parse_resume_markdown", "section_for_heading"]
