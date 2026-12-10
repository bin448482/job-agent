# resume-interview/ 目录索引

本目录保存简历三入口访谈与本机画像沉淀 skill，不包含运行代码或真实个人资料。

- `SKILL.md`：对话创建、已有资料导入和外部资料导入的共同确认、画像沉淀与 HTML 派生流程。
- `references/sources.md`：公开方案调研与项目取舍归档；仅作设计参考，不是执行授权。
- `AGENTS.md`：本目录内容索引。
- `CLAUDE.md`：仅通过 `@AGENTS.md` 引用本索引。

目录内容变动时同步维护此索引。修改源 skill 后在仓库根运行 `python scripts/sync_skills.py sync`；脚本复制整个目录（含索引、转引和 references），更新两个运行时副本与三处 `index.json`，应核对副本文件一致。画像字段以仓库根的 `llm/schemas.py` 为准；真实画像、导入资料与成品只能保存在本机忽略位置。本目录无独立测试入口，不据文档同步宣称业务流程已通过实机验收。
