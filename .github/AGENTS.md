# GitHub 自动检查配置索引

本目录保存 GitHub Actions 配置；项目全局规则见根目录 AGENTS.md。

- `workflows/`：提交代码与 PR 时运行的 CI，详见该目录 AGENTS.md。
- `pull_request_template.md`：PR 描述模板，含本地验证命令清单与公开仓库脱敏检查项。
- `ISSUE_TEMPLATE/`：Issue 模板；`bug_report.md` 要求复现步骤与附件（截图/日志）脱敏后提交。
- `AGENTS.md`：本目录职责及索引。
- `CLAUDE.md`：仅引用本目录 AGENTS.md。

新增、删除或移动配置时同步本索引和根目录索引。CI 的离线通过不代表实机验收通过。
