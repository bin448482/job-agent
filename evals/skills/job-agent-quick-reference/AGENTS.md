# job-agent-quick-reference 案例索引

本目录保存 `skills/job-agent-quick-reference/SKILL.md` 的纯合成 skill 评测案例。`cases.json` 含 11 个黄金案例；评测请求只投影 skill ID 和用户消息，rubric 与断言元数据留在评分侧。

## 覆盖范围

- 两个首次使用场景：无画像时先运行 doctor 和正式 new-jobs CLI，并将画像初始化交给 `resume-interview`；已有画像时先运行 doctor，再从正式 unread-messages CLI 开始。
- 正式 CLI 入口：doctor check、new-jobs、unread-messages、chat-shortcut 和 cleanup。
- new-jobs 的 `--manual` 冷却语义与忽略目录证据路径；unread-messages 的数据库、会话数限制和四类独立授权。
- chat-shortcut 的 action 取值与 cancel 专属的 `--expect-conversation`；cleanup 的显式互斥模式和 `mode_required`。
- 实机前通知协调端、先运行正式 doctor、使用正式工作流 CLI，且不以离线测试或临时脚本替代实机证据。
- 有副作用的操作结果为 unknown 时保留现场且不重放；禁止直接导入内部设备、workflow、BOSS action 或数据库写入接口作为实机验收入口。
- 工作流离线检查留在本机忽略目录，不提交可执行验收脚本；没有实机证据时不得宣称工作流通过。

`must_include`、`must_include_any`、`must_exclude` 和 `must_not_match` 用于稳定字符串与非法建议的确定性检查。涉及命令用途、参数语义、先后顺序、授权边界、现场处置和实机验收结论的语境判断由各案例的 `rubric` 评分。

运行离线校验：`python evals/skills/validate_offline.py --skill job-agent-quick-reference`。正式评测输出只写入项目根目录被忽略的 `data/evals/skills/`，本目录不保存模型运行结果。
