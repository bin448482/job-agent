"""将可公开的画像事实确定性地渲染为无外部资源的单文件 HTML 简历。"""

from html import escape

# 直接复用预检的指针判定，保证简历与模型投影使用同一套标记规则。
from .preflight import _is_pointer_fact
from .schemas import Profile, ProfileFact

_SECTIONS = (
    ("summary", "个人简介"),
    ("education", "教育经历"),
    ("experience", "工作经历"),
    ("project", "项目经历"),
    ("skill", "专业技能"),
    ("award", "荣誉奖项"),
    ("other", "其他信息"),
)


def _fact_order(fact: ProfileFact) -> tuple[bool, int]:
    """将未设顺序的事实排在已设顺序之后，同键由稳定排序保留原序。"""

    return fact.order is None, fact.order if fact.order is not None else 0


def render_resume_html(profile: Profile) -> str:
    """按固定板块与稳定顺序展示可答且非指针的事实，不修改画像或执行 I/O。"""

    sections: dict[str, list[ProfileFact]] = {key: [] for key, _ in _SECTIONS}
    for fact in profile.facts:
        if fact.handling == "answerable" and not _is_pointer_fact(fact.text):
            sections[fact.section or "other"].append(fact)

    parts = ["""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>个人简历</title>
<style>
body { margin: 0; color: #202630; background: #f3f4f6; font-family: sans-serif; line-height: 1.6; }
main { max-width: 800px; margin: 32px auto; padding: 40px; background: #fff; }
h1 { margin: 0 0 28px; font-size: 28px; }
section { margin-top: 24px; }
h2 { margin: 0 0 14px; border-bottom: 1px solid #c9cdd3; font-size: 20px; }
article { margin: 14px 0; }
h3 { margin: 0 0 4px; font-size: 16px; }
p { margin: 0; }
h3, p { white-space: pre-wrap; overflow-wrap: anywhere; }
@media print {
  body { background: #fff; }
  main { max-width: none; margin: 0; padding: 0; }
  h2, h3 { break-after: avoid; }
  article { break-inside: avoid; }
}
</style>
</head>
<body>
<main>
<h1>个人简历</h1>"""]
    for key, title in _SECTIONS:
        facts = sections[key]
        if not facts:
            continue
        parts.append(f'<section id="{key}">\n<h2>{title}</h2>')
        for fact in sorted(facts, key=_fact_order):
            parts.append(
                f"<article>\n<h3>{escape(fact.topic)}</h3>\n"
                f"<p>{escape(fact.text)}</p>\n</article>"
            )
        parts.append("</section>")
    parts.append("</main>\n</body>\n</html>\n")
    return "\n".join(parts)
