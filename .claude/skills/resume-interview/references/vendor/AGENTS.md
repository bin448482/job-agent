# vendor/ 第三方参考包索引

本目录保存以 MIT 许可引入的第三方 skill 副本，只作为简历排版模板与写作指南的只读参考，不参与画像投影、语义决策或自动发送。

- `offer-toolkit/`：`yanliudesign/offer-toolkit-skill`（MIT，Copyright (c) 2026 yanliudesign）的 `resume-skill` 子目录副本，含 `SKILL.md`、`schema/resume-data.md`、`prompts/*.md`、`guides/writing-tips.md` 与 `templates/*.html`（12 套）。
- `AGENTS.md`：本索引。
- `CLAUDE.md`：仅通过 `@AGENTS.md` 转引本索引。

## 使用边界

- 只读参考：不得把内容写入 `llm/profile/*.local.json`，也不得在 `offer-toolkit/schema/resume-data.md` 里维护事实；job-agent 仅以本机画像为唯一事实源。
- 模板里的姓名、公司、邮箱、电话与数字都是占位。套用时必须替换为画像中已确认的事实；缺失项标 `[待确认]` 或整块删除，不得把示例值留在成品。
- 模板不得被当作发送授权；本目录不连接设备、不发送消息。

## 许可与改动

- 复制或再分发时须保留 `offer-toolkit/LICENSE` 与版权声明。
- 除下述脱敏外，副本内容未修改。`templates/editorial-banner.html` 原示例含真实邮箱与电话号码，已替换为虚构占位（`Alex Morgan` / `(555) 010-0000` / `alex.morgan@example.com`）。

## 同步维护

`python scripts/sync_skills.py sync` 会整目录复制到 `.claude/skills/` 与 `.agents/skills/`，因此三处应保持一致；新增或删除本目录内容时同步更新本索引与上级 `references` 说明。
