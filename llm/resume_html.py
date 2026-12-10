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

# 新版式只需增加样式项；共用 HTML、事实筛选、转义与 _SECTIONS 顺序合同。
# default 原样保留以兼容既有输出；中文新样式不加载外部字体或资源。
_CHINESE_STYLE = """@page { size: A4; margin: 16mm; }
body { margin: 0; color: #202630; background: #f3f4f6; font-family: "Microsoft YaHei", "PingFang SC", "Source Han Sans SC", "Noto Sans CJK SC", sans-serif; line-height: 1.7; text-align: left; }
main { box-sizing: border-box; max-width: 210mm; margin: 32px auto; padding: 16mm; background: #fff; }
h1 { margin: 0 0 20px; font-size: 28px; }
section { min-width: 0; margin-top: 20px; }
h2 { margin: 0 0 12px; padding-bottom: 4px; border-bottom: 1px solid #c9cdd3; font-size: 19px; }
article { margin: 12px 0; }
h3 { margin: 0 0 4px; font-size: 16px; }
p { margin: 0; }
h3, p { white-space: pre-wrap; overflow-wrap: anywhere; }
@media print {
  body { background: #fff; }
  main { max-width: none; margin: 0; padding: 0; }
  h2, h3 { break-after: avoid; }
  article { break-inside: avoid; }
}
"""

_TEMPLATE_STYLES = {
    "default": """body { margin: 0; color: #202630; background: #f3f4f6; font-family: sans-serif; line-height: 1.6; }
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
""",
    "timeline": _CHINESE_STYLE + """section { padding-left: 18px; border-left: 2px solid #486b86; }
article { position: relative; padding-left: 12px; }
article::before { content: ""; position: absolute; left: -24px; top: 10px; width: 8px; height: 8px; border-radius: 50%; background: #486b86; }
""",
    "modern": _CHINESE_STYLE + """main { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 2.4fr); gap: 0 24px; grid-auto-flow: row dense; }
h1 { grid-column: 1 / -1; }
section { grid-column: 2; }
#education, #skill, #award { grid-column: 1; padding: 12px; background: #eef3f7; }
@media screen and (max-width: 640px) {
  main { display: block; padding: 20px; }
}
""",
}


def _fact_order(fact: ProfileFact) -> tuple[bool, int]:
    """将未设顺序的事实排在已设顺序之后，同键由稳定排序保留原序。"""

    return fact.order is None, fact.order if fact.order is not None else 0


def render_resume_html(profile: Profile, *, template: str = "default") -> str:
    """选用内置样式展示可答非指针事实；未知版式报 resume_template_unknown，不执行 I/O。"""

    if template not in _TEMPLATE_STYLES:
        raise ValueError("resume_template_unknown")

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
""" + _TEMPLATE_STYLES[template] + """</style>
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
