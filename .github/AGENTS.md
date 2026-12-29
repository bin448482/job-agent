# GitHub 自动检查配置索引

本目录保存 GitHub Actions 配置；项目全局规则见根目录 AGENTS.md。

- `workflows/`：提交代码与 PR 时运行的 CI，详见该目录 AGENTS.md。
- `pull_request_template.md`：PR 描述模板，含变更说明、测试治理（AI 增量开发，按调研报告 W12/9.4 记录测试缺口、夹具复用、方法与参数场景增减、实际验收与未测边界）、本地验证命令清单与公开仓库脱敏检查项。
- `ISSUE_TEMPLATE/`：Issue 模板；`bug_report.md` 要求复现步骤与附件（截图/日志）脱敏后提交。
- `AGENTS.md`：本目录职责及索引。
- `CLAUDE.md`：仅引用本目录 AGENTS.md。

新增、删除或移动配置时同步本索引和根目录索引。CI 是确定性验收门禁的一部分（Ruff、gitleaks、根 unittest、工作流专项）；不运行本机回放门禁与离线黄金集校验，CI 通过不代表本机完整回放覆盖，也不冒称为“真机通过”。
