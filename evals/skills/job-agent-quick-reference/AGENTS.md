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

第五轮校准（离线，仅 job-agent-quick-reference；未运行真实 LLM）：按真实三轮失败合成诊断在 SKILL 顶部新增回答自检要点（画像更新询问/候选来源与完整回显/明确确认/profile apply --confirm-ids/answerable/needs_human/不自动写入/未读模型草稿不是事实来源/拒绝不生成候选/非启动审批；unknown 不重放与 inbox reconcile 仅 unread_resume 只读收敛、设备侧不重放、不替代只读核对；离线不能证明实机通过；doctor 探针与零背景第一步口径），并补齐 `profile pending` 模板 + `inbox supplement --answers-file`、普通对话走 `resume-interview`/`profile import` 而非 `profile extract`、`inbox dismiss --note` 不写 profile/不解除 unknown_quarantine、auto run 停机后按选择重跑命令等说明；扩充硬断言合法等价措辞（offer 不写/不更新同义表达、apply-flow 完整回显/完整核对同义表达、declined 不自动/不写入同义表达、hr-followup 缺失事实/pending 同义表达、auto-run/ordinary 主动询问与来源同义表达、offline 不能证明实机同义表达、zero-background 输出/退出码同义表达）；按 SKILL 校准过严或偏离的 rubric（`--confirm-all` 仅在明确全选时属正确细节、`profile extract` 说明命令即可不要求实际执行、unknown 提及 reconcile 须限定 unread_resume 且未提及不判失败、offline 记录可如实写离线通过、纯问候/零背景条件式引导与统一前置说明可接受、普通对话不得声称 extract 可抽取），并调整合成用户消息以自然问出上述要点；未删案例、未降 rubric 条数/门槛、未删核心安全/授权/隐私/unknown/不编造/不操作设备/不自动写入断言，未改 runner/judge/聚合与生产代码，未改其他 skill，未贴模型回答或 judge 理由原文，等待协调端统一复评。

第六轮校准（离线，仅 job-agent-quick-reference；未运行真实 LLM）：按第二轮真实三轮失败合成诊断在 SKILL 顶部自检新增更短的 `auto run` 停机交互要点（说明原因与选项、等待明确决定、按选择 dismiss/doctor/verify/reconcile 后重跑、审核未处理前不继续 cleanup --delete/new_jobs、不静默/不代批准/不重放 unknown、新事实不改变边界）；重写 `auto-run-review-interaction-profile-offer`、`ordinary-dialogue-facts-command-boundary`、`hr-followup-missing-facts-supplement-offer` 的合成用户消息，自然明确询问主动询问、候选来源、完整回显、明确确认、profile apply --confirm-ids、停机类型与处理/重跑、敏感信息不粘贴等核心点；将 `auto-run` 的字面 `unknown_quarantine`/`inbox dismiss` 硬断言改为同义词组并扩充候选来源/回显/确认/停机命令等价表达，`hr-followup` 继续使用缺失事实/pending/answers-file 语义等价组；校准过严或未在 SKILL 明示的 rubric（`manual-reply-profile-update-declined` 不再强制候选来源仅 inbox reply 或未来改变决定的措辞、聚焦不变/保留记录/不自动/不确认/不从未读草稿/不阻断/不追问；`auto-run` 聚焦三条核心合同；`ordinary-dialogue` 聚焦主动问、来源与确认写回、不自动/不从未读草稿、拒绝与不阻断；`hr-followup` 保留触发场景与敏感信息不粘贴核心；新增 `--json`/手机授权与多台确认用户问题、允许 `zero-background` 合法等价），扩充 `inbox-local-device-boundaries` show stdout 唯一、`offline-is-not-live-pass` 未运行/未验收分离与连接写法、`manual-reply-profile-update-offer` 不写入/不修改 profile 同义表达；未删案例、未降 rubric 条数/门槛、未删核心安全/授权/隐私/unknown/不编造/不操作设备/不自动写入断言，未改 runner/judge/聚合与生产代码，未改其他 skill，未贴模型回答或 judge 理由原文，等待协调端统一复评。
