# 画像简历 HTML 与访谈沉淀实施记录

本文件记录画像事实合同、本地 HTML 简历渲染、访谈资料沉淀和合成黄金回归的实施范围与验收边界。

## 需求与阶段

需求来自简历功能 run 目标及 T0 对公开简历 skill 的调研：将求职事实与派生展示分开，让访谈、已有资料导入和外部资料导入共用一份经确认的本机画像，再由本地能力生成 HTML。T0 取舍保留画像作为唯一事实源，不引入并行 resume-data、模板工程或评分阈值；公开资料未经用户确认也不自动成为可答事实。

| 阶段 | 合同与状态 |
|---|---|
| T1 字段合同 | 已集成到 `llm/schemas.py`：事实可选 `section`/`order`，支持七个简历板块；旧事实兼容字段缺省，事实权限沿用 `handling`。联系方式不得写入 facts。 |
| T2 HTML 渲染 | 已集成到 `llm/resume_html.py`：纯函数输入经校验的 `Profile`，按固定板块和稳定顺序产生内联样式单文件 HTML，排除非 `answerable` 与指针事实，转义文本，省略空板块且不读取外部资源。 |
| T3 访谈 skill | 已集成到 `skills/resume-interview/SKILL.md`：对话创建、已有简历/资料导入、外部资料导入三个入口沉淀到同一份本机画像；确认后才允许将事实标记为 `answerable`。 |
| T4 合成黄金回归 | 本次新增 `tests/testdata/resume_profile_golden.json`，扩展 `tests/test_llm_resume_html.py` 的渲染合同和 skill 文本检查。 |

## 黄金集覆盖

黄金画像中的候选人、学校、公司、项目、奖项、数字和确认时间均为虚构；数据只存在于 `tests/testdata/`，不依赖真实画像或聊天材料。

| 场景 | 覆盖 |
|---|---|
| 七板块 | `summary`、`education`、`experience`、`project`、`skill`、`award`、`other` 均有可展示事实，并断言输出板块顺序。 |
| 排序与兜底 | 板块内明确 `order` 升序、同序稳定；`order=null` 排在显式顺序后并保持输入相对次序。 |
| 未指定板块 | `section=null` 与显式 `other` 均渲染在最后板块。 |
| 权限与指针 | `answerable` 事实显示；`internal_only`、`needs_human`、指针型事实不显示。 |
| 可迁移事实 | 一条 `kind=transfer` 且合成确认来源的可展示事实。 |
| HTML 字符 | 合成文本含 `<script>` 与 `<`、`>`、`&`、引号；确认作为文字转义且不生成脚本元素。 |
| 空板块 | 第二个用例移除唯一奖项事实，断言 `award` 板块不出现。 |
| 输出边界 | 同一画像两次 UTF-8 输出字节一致；无 HTTP(S)、活动标签或外部资源属性。 |

测试只保存板块 ID、事实 ID 和输入预期，不保存整份 HTML 快照；这是为便于人工审查并减少实现细节耦合而采取的最小预期形式。

## 验证

- `python -m unittest tests.test_llm_resume_html -v`：10 tests 通过。
- `python -m unittest discover -s tests -v`：472 tests 通过。
- `python scripts/sync_skills.py list`：列出 2 个 skill；`skills/index.json`、`.claude/skills/index.json` 与 `.agents/skills/index.json` 三份索引内容一致。本任务只读取索引，没有改 skill 正文或同步副本。
- 检查只使用仓库合成黄金文件和 skill 正文；未读取真实画像，未调用真实 LLM、未运行真实评估、未操作手机。

## 未覆盖与验收边界

- 尚未接入 CLI 简历生成或资料沉淀入口。
- 未以真实画像生成或检查成品。
- 未实机验收，也未验证浏览器打印、版式分页或 ATS 解析效果。
- 联系方式不进入 `facts`；如需展示，需用户在本机成品处理中另行加入。
- HTML 是派生展示，不反向写回或扩展画像事实、模型可答范围。

离线合成回归不构成真实画像验证、浏览器/ATS 验证或实机通过结论。
