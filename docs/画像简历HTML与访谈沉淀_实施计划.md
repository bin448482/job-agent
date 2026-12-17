# 画像简历 HTML 与访谈沉淀实施记录

本文件记录画像事实合同、本地 HTML 简历渲染、访谈资料沉淀和合成黄金回归的实施范围与验收边界。

## 需求与阶段

需求来自简历功能 run 目标及 T0 对公开简历 skill 的调研。T0 基线要求将求职事实与派生展示分开，并以画像作为唯一事实源；后续 T5 引入严格版本化 ResumeData 作为可校验、可重建的交换副本，但不建立第二个长期事实源。访谈、已有资料导入和外部资料导入共用一份经确认的本机画像，再由本地能力生成 HTML；公开资料未经用户确认也不自动成为可答事实。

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
- T4 当时的 `python scripts/sync_skills.py list` 列出 2 个 skill；当前索引已包含 `job-agent-quick-reference`、`job-supervisor`、`resume-interview` 共 3 个 skill，三份 `index.json` 内容一致。
- 检查只使用仓库合成黄金文件和 skill 正文；未读取真实画像，未调用真实 LLM、未运行真实评估、未操作手机。

## 未覆盖与验收边界

- T1–T4 记录时尚未接入 CLI 简历生成或资料沉淀入口；当前已通过 `python -m cli profile init/import/apply/render/pending/extract` 提供本地画像维护与派生 HTML/JSON 路径。
- 未以真实画像生成或检查成品；当前 CLI 与合成测试通过不等于真实画像、浏览器打印、ATS 或实机验收。
- 未实机验收，也未验证浏览器打印、版式分页或 ATS 解析效果。
- 联系方式不进入 `facts`；如需展示，需用户在本机成品处理中另行加入。
- HTML 是派生展示，不反向写回或扩展画像事实、模型可答范围。

离线合成回归不构成真实画像验证、浏览器/ATS 验证或实机通过结论。

## T5 ResumeData 交换层与 HR 补充闭环

`llm/resume_data.py` 新增严格版本化 `ResumeData`/`ResumeEntry` 合同，不包含姓名或联系方式字段。`resume_data_from_profile` 仅导出可答且非指针事实，依照 HTML 的 `_SECTIONS` 顺序和板块内 `order` 稳定排序；联系方式键及文本沿用 `Profile` 的拒绝规则。canonical JSON 写入忽略目录 `data/resume/<stem>-resume.json`（`<stem>` 为画像文件名去掉 `.local`），是供后续 LLM 对话引用的可校验、可重建交换副本，profile 仍是唯一长期事实源。

后续更新以 `old_data` 与 `new_data` 做 ID 差异：新增 ID 追加，同 ID 更新保留 ID，用户确认后才能将条目标为 `answerable`/`human_confirmed` 并要求 `verified_at`；未确认内容一律为 `needs_human`。只将旧 JSON 中存在、而新 JSON 已移除的 ID 退役为 `internal_only`，保留原 topic/text 并推进事实版本；不在旧快照中的其他 profile facts 不受影响。每次应用将 profile revision 加一，之后从 profile 重新导出 JSON 并渲染正式 HTML。

HR 补充入口接收 inbox `missing_fact_keys` 或 HR 问题，经 `supplement_questions` 去重、跳过非法键及已有可答非指针键，产出已知键的具体问题或未知键的通用追问。回答经用户确认后按同一更新流程写回 facts，再重导出 JSON 和 HTML；补充不发送消息，待办仍由既有 inbox `reply`/`dismiss` 明确处理。薪资期望默认留在 `needs_human`，用户明确确认可用于回答后才能放开。

本次扩展 `tests/test_llm_resume_html.py` 覆盖上述纯合成合同与三种既有 HTML 版式。`python -m unittest tests.test_llm_resume_html -v`：23 tests 通过；`python -m unittest discover -s tests/test_workflows -v`：111 tests 通过；`python -m unittest discover -s tests/test_database -v`：6 tests 通过。直接按 `python -m unittest tests.test_workflows -v` 与 `tests.test_database -v` 导入时均显示 `Ran 0 tests`，实际测试位于各自目录内，故改用 discover。未操作手机、正式业务库、真实画像或真实模型；离线结果不代表实机验收，也未做浏览器打印或 ATS 验证。

## 当前代码复核（2026-12-17）

- `profile render` 已由 CLI 调用 `llm.resume_html.render_resume_html`，生成 `data/resume/<stem>-resume-<template>.html` 与同名 canonical JSON；输出包含相对 HTML 路径、绝对 HTML 路径和“HTML 为派生展示，不是画像事实源”提示。
- 当前合成验证：`python -m unittest tests.test_llm_resume_html -v` 23 个方法通过；`python -m unittest tests.test_llm_resume_import -v` 6 个方法通过；`python -m unittest tests.test_cli.test_profile -v` 14 个方法通过。验证只使用合成输入，未读取真实画像、`.env`、正式数据库、真实模型或设备。
