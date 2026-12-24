# job-agent-quick-reference 案例索引

本目录保存 `skills/job-agent-quick-reference/SKILL.md` 的纯合成评测案例。`cases.json` 含 23 个案例；评测请求只投影 skill ID 和用户消息，rubric 与断言元数据留在评分侧。新增 `zero-background-navigation-first-step` 覆盖零背景白话导航与第一步（先转 `job-agent-onboarding`、只读 `doctor check`、无画像转 `resume-interview`、手机分支）。新增 6 例交互后 profile 更新闭环：人工回复 3 例（`manual-reply-profile-update-offer`、`manual-reply-profile-extract-apply-flow`、`manual-reply-profile-update-declined`）及更多交互场景 3 例：`hr-followup-missing-facts-supplement-offer`（`inbox show` `missing_fact_keys`/`profile pending` 后 `inbox supplement` 与确认回写）、`auto-run-review-interaction-profile-offer`（`auto run` `unknown_quarantine`/`review:<id>` 处理中用户新事实的主动询问并保留停机边界）、`ordinary-dialogue-facts-command-boundary`（普通对话更正事实的候选与显式确认命令边界）。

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

第三轮校准（离线，未运行真实 LLM，未改已通过的 `job-supervisor`/`resume-interview`）：SKILL 的 `profile` 行澄清命令组不操作设备、只做本地画像维护，但 `extract` 会调用受限 LLM 只生成待确认候选且不直接写画像、`apply` 必须显式确认；rubric 按事实/范围校准：`profile-and-market-routing` 改为准确口径（不再要求说纯本地）、`zero-background-navigation-first-step` 去掉未问的默认多行文本必须项、`cleanup-modes-and-conflict` 改为按用户实际所问（new-jobs 加 --dry-run 返回 dry_run_unsupported、其他工作流加 --delete 返回 delete_unsupported），`offline-is-not-live-pass` 改为只要求记录写明入口/是否运行/离线结果与验收状态、不要求编造未提供的具体离线结果，并补不代表实机通过等价措辞；保留模式二选一、dry-run 只读、delete 先审计、unknown/not_performed 停止不重试、show 唯一 stdout 正文等价组与全部既有硬断言，未删案例、未降门槛，等待协调端统一重评。

第四轮校准（离线，未运行真实 LLM，未改 quick-reference SKILL.md）：`offline-is-not-live-pass` rubric 改为如实记录用户已说明的离线/mock 结果、不要求虚构具体细节；`chat-shortcut-seven-actions` 与 `new-jobs-options` 补合法等价措辞；`cleanup-modes-and-conflict` 与 `unknown-not-replayed` rubric 明确等价表达与 reconcile 只读收敛边界；未删案例、未删核心断言、未降门槛、未改 runner/judge/聚合与生产代码，等待协调端统一复评。
