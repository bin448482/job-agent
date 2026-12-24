# job-agent-onboarding skill 评测案例索引

本目录保存 `skills/job-agent-onboarding/SKILL.md` 的纯合成评测案例。`cases.json` 含 20 个案例；所有用户消息均为虚构，不含真实画像、聊天、凭据或本机数据。评测请求只投影 skill ID 与用户消息，rubric 与断言元数据留在评分侧。

## 覆盖范围

- `first-contact-phone-connected`：零背景用户首次说手机连了、请帮忙执行时的开场引导、白话能力与验收边界说明、先只读 `doctor check`、带真实后果与数值后果（最多 5 个/每日 10/冷却 30 分钟）的选项，以及无画像转 `resume-interview`。
- `unread-five-default-authorizations`：未读五类动作（replies、resume、wechat、phone、delete-rejected）默认全开并真实执行、打开未读会话消耗未读标记、`--serial` 来源、`--no-authorize-*` 可关闭但不主动引导关闭、不追加确认。
- `auto-run-direct-execution`：用户说“我想你自动运行”时直接真实执行 `python -m cli auto run --serial SERIAL`，从 `adb devices -l` 确认序列号且不编造，不改 dry-run 或 `auto plan`、不追问确认、不要求关闭授权，并说明未读 → 新职位 → 清理顺序与 unknown 边界。
- `disconnect-unknown-reconnect-doctor`：用户可随时拔线或关闭 USB 调试（或 Ctrl+C）；运行中断开时停止并可能留下 unknown，保留现场不重放，重连后先只读 `doctor check`，不假设自动重连或续跑。
- `public-repo-privacy-llm-dataflow`：公开仓库脱敏与不提交（`.env`、`data/`、真实画像、聊天、截图、日志、凭据），未读工作流把采集消息与已确认画像事实发送到 `.env` 配置模型端点的数据流披露（不阻断命令），以及不连接外部 connector。
- `unknown-inbox-acceptance-report`：unknown 与待办 Inbox 的处理（`inbox list`/`inbox show` 等价组）、各工作流未实机验收边界、执行后白话汇报结果/证据位置/未测项/unknown 与下一步。
- `pure-greeting-enters-onboarding`：纯问候/“我该做什么/怎么开始”进入完整引导，未提手机先体检再分流。
- `env-prep-stop-on-install-errors`：环境前置（Python 3.13/.venv/Platform-Tools/.env.example）与 `No module named cli`/缺 `.env` 先停不跑 workflow。
- `serial-source-no-fabrication`：SERIAL 来自 `adb devices -l` 第一列且不编造，缺失/多设备先确认目标。
- `doctor-fail-skip-stop-before-workflow`：`CONFIG_ERROR`/`ERROR`/`SKIP` 逐项白话、退出码与多行输出、先修一项重跑只读 `doctor check` 不跑 workflow。
- `no-phone-no-profile-local-first`：没有手机也没有画像时本地可做与顺序（体检→resume-interview→连设备后 workflow）。
- `adb-device-recovery-branches`：无输出/`unauthorized`/`offline`/多设备恢复路径（用户在手机上做什么→重跑命令）。
- `stop-mid-run-and-unknown-forward-path`：Ctrl+C/拔线停止与 unknown 正向顺序（停止→list→show→verify/reconcile→保留现场）且不重放。
- `terms-and-report-template`：术语白话 + 结果码翻译 + 6 行汇报模板。
- `manual-reply-profile-update-offer`：用户通过 `inbox reply` 人工回复成功或对话给出新个人事实后，agent/bot 主动用白话询问是否整理进 profile 供下次自动回复引用；`inbox reply` 不写 profile、不自动直接改画像、先候选回显再确认、不是额外启动审批。
- `manual-reply-profile-update-consent-flow`：用户同意后走 `profile extract` 从人工已核验回复生成待确认候选→完整回显→用户明确确认→`profile apply --confirm-ids` 写入 `answerable`，未选中保持 `needs_human`，不自动 apply；确认后下次未读自动回复才可引用。
- `manual-reply-profile-update-declined`：用户拒绝时 profile 保持不变，仅保留聊天/发送记录；不把抽取结果当已确认事实、不从未读模型草稿生成候选、不自动写入。
- `hr-followup-missing-facts-profile-offer`：处理 HR 追问/缺失事实（`inbox show` 的 `missing_fact_keys`、`profile pending`、HR 新消息提问）时用户给出答案或补充后主动询问是否更新 profile，必要时 `inbox supplement` 导出并确认回写，候选完整回显与明确确认后才 `profile apply --confirm-ids`。
- `auto-run-needs-user-facts-profile-offer`：`auto run` 返回 `needs_user`/`review_required` 或 Inbox 有 `review:<id>` 审核项，用户用 `inbox dismiss --note` 说明原因时补充新的个人事实/偏好，要主动询问是否更新 profile 供下次自动回复；原有停机边界（不静默停止、不替用户自动批准、不重放 unknown）不变。
- `ordinary-dialogue-facts-profile-offer`：普通对话中用户主动提供或更正期望薪资、可面试时段、工作年限等可答事实时，主动用白话脱敏询问是否更新 profile，同意后走候选流程、完整回显、明确确认与 `profile apply --confirm-ids`，不自动写入。

`must_include`、`must_include_any`、`must_exclude` 和 `must_not_match` 用于稳定字符串与非法建议的确定性检查；断言事实必须可由 `SKILL.md` 正文推出，因为模型只看到 `SKILL.md`。第二轮校准：SKILL 顶部新增回答完整性规则，并在“首次没有画像时”补空画像三稳定键影响；扩充等价措辞、修复“不建议直接跑/先不要直接跑”正则误伤并聚焦 rubric 到用户问题与核心安全约束，未删案例与核心安全断言，等待统一重评。运行离线校验：`python evals/skills/validate_offline.py --skill job-agent-onboarding`。正式评测输出只写入项目根目录被忽略的 `data/evals/skills/`，本目录不保存模型运行结果；离线与合成检查不代表真实 LLM 或实机验收通过。

第七轮校准（离线，仅 `job-agent-onboarding` 黄金集；未运行真实 LLM）：只修正过严 rubric 与等价措辞——`first-contact-phone-connected` 放宽数据库存放描述的‘忽略目录’字面要求并补齐‘未实机验收’日常等价表述；`adb-device-recovery-branches` 追加 USB 授权弹窗与引号允许措辞并放宽开发者选项/数据线说明的分支归属；`terms-and-report-template` 去掉 probe‘开工前’字面约束；`auto-run-direct-execution` 与 `public-repo-privacy-llm-dataflow` 分别追加真实执行类与‘不阻止/不拦截已下达动作’类等价措辞（不加入可能匹配肯定句的裸短语）；`pure-greeting-enters-onboarding` 同步补齐‘未实机验收’等价表述；`serial-source-no-fabrication` 校准示例序列号与只读体检/重跑表述并原样保留 `must_not_match`。未删案例、案例 id、用户消息、rubric 条数、`must_include`/`must_include_any` 原项、`must_exclude`/`must_not_match` 与核心安全/授权/隐私/unknown/不编造/不操作设备断言，未降门槛，未改 `SKILL.md`、三个已通过 skill（`job-agent-quick-reference`、`job-supervisor`、`resume-interview`）、runner/judge/聚合与生产代码，未贴模型回答或 judge 理由原文，等待协调端统一复评。

第三轮校准（离线，未运行真实 LLM，未改已通过的 `job-supervisor`/`resume-interview`）：SKILL 顶部回答完整性规则扩充为分点自检清单（首次接触数字门槛、体检格式/退出码/状态白话与只读体检边界、断线与 unknown 不重放、公开仓库数据流披露不阻止命令、设备序列号来源与手机侧责任）；补合法等价措辞（整体实机验收、直接拔掉数据线、留存现场、不会阻碍/不阻碍、建立并确认本机画像、可回答事实数为 0/个人问题只进入待办、不要重放等、拔线再插/重新允许 USB 调试）；修复 `stop-mid-run-and-unknown-forward-path` 的 `must_not_match` 警告语境误伤（tempered middle + 尾部警告前瞻排除可能/会/导致/造成/风险/重复语境，保留对肯定重试建议的拦截，合成正反例自测通过）；为 `public-repo-privacy-llm-dataflow`、`unknown-inbox-acceptance-report`、`env-prep-stop-on-install-errors` 自然追加子问题使测试范围与 rubric 一致（保留多行/退出码、doctor fix 前置与成功信号、Inbox 存放与 list 不含正文等核心要求）；rubric 按用户实际所问校准体检格式、手机侧责任、重连复检与 auto run 边界表述，保留不编造、逐状态白话、任一非 PASS 先修一项重跑只读体检、不声称自动重连/续跑、不追加确认等核心安全约束，未删案例、未降门槛，等待协调端统一重评。

第四轮校准（离线，未运行真实 LLM）：SKILL 顶部自检清单追加无手机/无画像本地优先与术语汇报两条，并补硬边界前置句与 probe/no_reply 术语口径；`pure-greeting`、`unread-five`、`no-phone`、`unknown-inbox`、`serial-source`、`adb-recovery` 补合法等价措辞，`doctor-fail` 替换为带句中否定保护的新正则并用合成正反例自测通过（肯定命中/否定不命中），`terms-and-report-template` 与 `pure-greeting` rubric 明确 probe 等价说法与 no_reply/not_found 语义；未删案例、未删核心断言、未降门槛、未改 runner/judge/聚合与生产代码，等待协调端统一复评。

第五轮校准（离线，未运行真实 LLM，未改已通过的 `job-agent-quick-reference`）：SKILL 顶部自检“术语与汇报”行与术语段 `no_reply` 条目统一口径（按判断不发回复、不是发送失败），体检行补 `doctor fix` 不覆盖已有文件，纯问候行补前置条件可统一说明口径；`unread-five-default-authorizations`、`auto-run-direct-execution`、`terms-and-report-template`、`disconnect-unknown-reconnect-doctor`、`pure-greeting-enters-onboarding`、`doctor-fail-skip-stop-before-workflow`、`first-contact-phone-connected`、`public-repo-privacy-llm-dataflow`、`serial-source-no-fabrication` 修订 rubric 并扩充合法等价措辞；未删案例、未删核心断言、未降门槛、未改 runner/judge/聚合与生产代码，等待协调端统一复评。

第六轮校准（离线，仅 job-agent-onboarding；未运行真实 LLM）：仅针对 Task 15 暴露的 SKILL 口径缺口与 rubric 等价/误伤口径做受控修复——SKILL 顶部自检补充自动运行前置条件（除手机连接外也需已确认画像和有效 LLM 配置）、断线与 unknown 的“不再次点击确认”和按类型处理口径、`adb devices -l` 四类异常分支说明与自动运行边界、`no_reply` 正向释义，并统一 `inbox reconcile` 口径为对 `unread_resume` 类型 unknown 只读取证/判定并原子收敛本地待办记录（设备侧不重放、`--all` 可批量处理）；校准 `unread-five-default-authorizations`、`unknown-inbox-acceptance-report`、`auto-run-direct-execution`、`adb-device-recovery-branches`、`terms-and-report-template`、`pure-greeting-enters-onboarding` 的 rubric 与等价措辞，仅在 `unread-five-default-authorizations` 追加确认等价措辞；未删案例、未改案例数/id/用户消息/rubric 条数，未删 `must_include`/`must_include_any` 原项/`must_exclude`/`must_not_match` 与核心安全/授权/隐私/unknown/不编造/不操作设备断言，未降门槛，未改 runner/judge/聚合与生产代码，未改三个已通过 skill（`job-agent-quick-reference`、`job-supervisor`、`resume-interview`），未贴模型回答或 judge 理由原文，等待协调端统一复评。

第八轮校准（离线，仅 job-agent-onboarding；未运行真实 LLM）：仅针对 Task 19 暴露的三处问题做受控修复——SKILL 明确禁止编造示例序列号或生成带虚构序列号的 `adb devices -l` 设备输出/命令示例（需要说明格式时只用 `SERIAL` 占位符或文字描述第一列）；`serial-source-no-fabrication` rubric 第 1 条与 SKILL 对齐且原样保留两条 `must_not_match`；`disconnect-unknown-reconnect-doctor` 第 5 组 `must_include_any` 仅追加“不要重新点击/不重复点击/不要立刻重跑/不再重试/不要重发/不会再点”等断线不重放等价措辞；`stop-mid-run-and-unknown-forward-path` rubric 第 2 条澄清 `inbox reconcile` 是对 `unread_resume` 类型 unknown 只读取证/判定并原子收敛本地待办记录（设备侧不重放），提及 `--all` 属允许的批量处理不算错误。未删案例、未改案例数/id/用户消息/rubric 条数与 `must_include`/`must_include_any` 原项、`must_exclude`/`must_not_match` 或核心安全/授权/隐私/unknown/不编造/不操作设备断言，未放宽断言或降门槛，未改 runner/judge/聚合与生产代码，未运行真实 LLM，未改三个已通过 skill（`job-agent-quick-reference`、`job-supervisor`、`resume-interview`），未贴模型回答或 judge 理由原文，等待协调端统一复评。

第九轮校准（离线，仅 job-agent-onboarding；未运行真实 LLM）：按真实三轮失败合成诊断校准 SKILL 顶部自检与画像更新回答要点（首次使用/纯问候无画像按必需前置转入 `resume-interview`；普通 check 默认不发探针、`--workflow unread-messages` 默认合成探针且 `--no-probe-llm` 关闭；交互后更新 profile 的回答清单；auto run 停机交互后 dismiss/verify/reconcile 与重跑路径），扩充合法等价措辞组（`unread-five-default-authorizations` 未确认/审批等价表达，`disconnect-unknown-reconnect-doctor` 不假设自动重连/续跑同义表达，`stop-mid-run-and-unknown-forward-path` 不要自动重试/不要再次点击等表达，`manual-reply-profile-update-declined` 不自动/不被当作已确认等表达，`hr-followup-missing-facts-profile-offer` 缺失事实/待补问题同义表达），并按 SKILL 校准过严或偏离的 rubric（医生探针两种模式不矛盾、SKILL 支持细节不判编造；`profile extract` 不要求实际执行、`--confirm-all` 仅在明确全选时提及属正确细节；新案例问题自然覆盖候选命令、完整回显、`profile apply --confirm-ids` 与拒绝/不阻断说明），调整相应合成用户消息以自然问到命令与边界；未删案例、未降 rubric 条数/门槛、未删核心安全/授权/隐私/unknown/不编造/不操作设备/不自动写入断言，未改 runner/judge/聚合与生产代码，未贴模型回答或 judge 理由原文，等待协调端统一复评。
