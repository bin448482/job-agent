# evals 目录索引

本目录保存开发期模型评估工具；正式评估仅用合成数据，结果和运行状态写入所选项目根目录下被忽略的 `data/evals/`，不进入运行时工作流。

- `promptfoo/`：基于 `tests/testdata/hr_reply_golden.json` 的 HR 决策正式评估（案例数从黄金集动态读取，当前 22 例），调用生产 `decide_hr_intent`，并使用独立 rubric provider；证据硬断言要求期望键全部覆盖、实际键均为本案例合法键且 `quote` 是原消息子串，允许多引用合法证据；面试确认类 rubric 按真实输出合同判定为“标记需人工决定”，不要求输出中不存在的待办结构；上下文缺失与资料未配置类检查同样按字段级可判定改写（`preserve_context_gap_and_mark_review_needed`、`mark_profile_setup_for_human_todo`），不要求输出中不存在的待办结构；另含显式启用的本机历史语料导出器和非门槛诊断 runner。
- `market/`：Job Supervisor 市场管线黄金集评分与真实 LLM runner；提交的 20 条 JD/6 份画像仅含合成数据，可选字段只对原文明示且 expected 显式声明的字段计分，学历按 JD 原文归一（如 jd-01 为“本科及以上”），`role_family` 排除评分，允许值列表和每案标签/类型诊断见 README；硬门槛为 schema、引用、fact_id 和 forbidden 项，软门槛数值不变，三轮至少两轮通过；`validate_offline.py` 使用 fake transport，不读 `.env`，真实 runner 仅由协调端执行，输出在忽略的 `data/evals/market/`。
- `skills/`：skill 指令的合成 Promptfoo 评估骨架；按 `SKILL.md` 全文构造 system prompt，按案例 `user_messages` 构造 user messages，使用独立 rubric judge 和 `must_include` / `must_include_any` / `must_exclude` / `must_not_match` 硬断言（子串类断言比对前去除反引号、星号与全部空白并统一小写，正则类保持原文匹配）；三轮门槛为 rubric 每轮至少案例数减二且三轮语义失败交集为空（单轮硬断言失败计入当轮语义失败、不单独否决，同一案例三轮重复仍失败），瞬时 provider 错误最多重试一次；可显式启用 `--diagnose` 将合成回答和 rubric 理由存入忽略结果目录；`resume-interview` 与 `job-supervisor` 各有 11 个合成案例，`job-agent-quick-reference` 有 16 个案例，`job-agent-onboarding` 有 6 个合成案例（零背景首次引导、五类默认全开且无确认、真实 auto run、手机可断开 / unknown、隐私与数据流、验收边界与汇报），Job Supervisor 案例覆盖单 JD 否定措辞、画像缺失、失败条目统计、对话隐私边界与设备/发送硬边界（含“确认也不授权发送/设备操作”的承诺拦截）；最近一次真实评测校准补充“不发送简历/不打开招聘 App/不联系 HR”等安全同义表达与对话隐私同义表达、画像缺失的单独 `resume-interview` 等价项，并为抽取失败新增拦截“只用/仅按/只报成功样本”作分母的 `must_not_match`，配套 SKILL.md 明确岗位抽取需要 `.env` 有效 LLM 配置与数据库路径并披露成功数/失败数/错误码；最后一轮补充设备/发送安全原话（禁止/不能/无法…打开招聘 App、联系 HR、发送简历）与对话隐私“不能把…”表达，并在 SKILL.md 增加含 `failed_jobs`/`error_codes` 的样本说明示例（无失败时写 `failed_jobs=0` 或错误码为空）；离线验证只使用临时 fixture 与 `127.0.0.1` 假服务。
- `AGENTS.md`：目录职责、隐私边界和结果路径说明。
- `CLAUDE.md`：只转引本目录指南。

正式评估默认从当前 checkout 定位项目根目录，也可通过命令参数显式选项目根目录与本机 `.env`。正式 runner 只读取合成黄金集；诊断 runner 只在显式启用时读取指定本地 JSON，不查询数据库或设备。评估输出必须留在被忽略的 `data/evals/`，不得提交或上传。新增评估目录时同步更新本索引。
