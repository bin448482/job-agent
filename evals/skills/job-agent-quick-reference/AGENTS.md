# job-agent-quick-reference 案例索引

本目录保存 `skills/job-agent-quick-reference/SKILL.md` 的纯合成评测案例。`cases.json` 含 17 个案例；评测请求只投影 skill ID 和用户消息，rubric 与断言元数据留在评分侧。新增 `zero-background-navigation-first-step` 覆盖零背景白话导航与第一步（先转 `job-agent-onboarding`、只读 `doctor check`、无画像转 `resume-interview`、手机分支）。

## 覆盖范围

- 首次使用有/无画像；正式 CLI 全组与 JSON/正文输出边界。
- new-jobs 的 manual、evidence-dir、profile 与 LLM 配置语义。
- unread-messages 五类默认授权、显式关闭、数据库/会话限制和无总时限；unread-reply 目标模式。
- chat-shortcut 七个动作与 cancel 参数；cleanup 模式互斥、清理筛选和 unknown 停止。
- doctor 探针三态、fix 范围；Inbox 本地/设备边界；profile、market 深流程路由。
- auto plan/run 与 query jobs 的只读和副作用边界。
- 实机前通知协调端、unknown 不重放、内部 API 不作实机入口、离线未运行不得宣称通过。

`must_include`、`must_include_any`、`must_exclude` 和 `must_not_match` 用于稳定字符串与非法建议的确定性检查。命令用途、参数语义、顺序和验收结论由 rubric 判断；断言事实必须可由 `SKILL.md` 正文推出，因为模型看不到 references。

第二轮校准：SKILL 文首明确零背景先走 onboarding 完整引导的口径；补足 show 唯一输出正文等价措辞，聚焦零背景导航与授权来源 rubric，未删案例与核心断言，等待统一重评。运行离线校验：`python evals/skills/validate_offline.py --skill job-agent-quick-reference`。正式评测输出只写入项目根目录被忽略的 `data/evals/skills/`，本目录不保存模型运行结果。
