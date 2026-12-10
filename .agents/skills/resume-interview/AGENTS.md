# resume-interview/ 目录索引

本目录保存简历三入口访谈与本机画像沉淀 skill，不包含运行代码或真实个人资料。

- `SKILL.md`：对话创建、已有资料导入和外部资料导入的共同确认、画像沉淀与 HTML 派生流程；另含“用 vendor 模板出多版式”的引导式提示词与成品路径约定（`data/resume/`，相对路径与绝对路径都要回报）。
- `references/sources.md`：外部简历 skill 的可用性结论（能否用、冲突点、三种用法与边界），不是执行授权。
- `references/vendor/AGENTS.md`：第三方参考包索引与许可/脱敏说明。
- `references/vendor/offer-toolkit/`：`yanliudesign/offer-toolkit-skill` 的 `resume-skill` 副本（MIT），含 12 套 HTML 模板、schema、prompts 与写作指南；只读参考，不写入画像。
- `AGENTS.md`：本目录内容索引。
- `CLAUDE.md`：仅通过 `@AGENTS.md` 引用本索引。

目录内容变动时同步维护此索引。修改源 skill 后在仓库根运行 `python scripts/sync_skills.py sync`；脚本复制整个目录（含索引、转引、references 与 vendor），更新两个运行时副本与三处 `index.json`，应核对副本文件一致。画像字段以仓库根的 `llm/schemas.py` 为准；真实画像、导入资料与成品只能保存在本机忽略位置。`tests/test_llm_resume_html.py` 的 `ResumeSkillAssetTests` 校验本 skill 引用的路径、12 套模板与成品目录约定；本目录不据文档同步宣称业务流程已通过实机验收。
