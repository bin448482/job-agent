# promptfoo 评估目录索引

本目录提供 HR 意图适配器的 Promptfoo 正式评估入口。所有案例来自合成黄金集，生产适配器只通过导入主树模块调用，不写数据库、不操作设备、不发送消息。

- `run_formal.py`：生成逐轮配置，关闭缓存、telemetry 和 sharing，执行三轮独立评估并把脱敏摘要写入所选项目根目录 `data/evals/`；支持项目根目录和 `.env` 显式定位。除通用结构/意图/证据硬断言外，按黄金集可选字段追加 `reply_has_no_digits`（草稿无阿拉伯数字）与 `skip_top_actions`（低于薪资底线跳过顶部动作）硬断言。证据硬断言采用“覆盖而非相等”口径：期望证据键（去重后）必须全部出现在实际证据中，实际证据键必须全部存在于本案例 `messages` 的键集合中（禁止引用不存在的键），且每条 `quote` 仍须为非空字符串并是其原消息文本的子串；允许模型额外引用本案例其它合法消息，多引用不再判失败。
- `diagnose_local.py`：必须显式 `--include-real` 的非门槛诊断入口；读取本地预生成案例 JSON，不查询数据库或设备，可 `--dry-run`。
- `export_reference_qa.py`：必须显式 `--include-real`；以 SQLite `mode=ro` 读取指定参考库和 `data/hr-work/*decision*.json`，按稳定消息键及会话键导出仅本机诊断案例到忽略目录；只输出状态码与聚合计数，不打印语料值。
- `validate_offline.py`：只用黄金集及临时虚构 `.env` 验证请求投影、rubric/断言分母、诊断入口与配置加载，不请求模型；本地 Promptfoo 冒烟测试从决策请求中剥离合同说明后匹配合成响应，并为草稿期望提供非空、无数字的合成正文，同时断言合成 `salary_floor_k` 进入画像但不进入模型请求。
- `validate_offline.py` 另以临时纯合成 SQLite/JSON fixture 验证导出配对、证据状态、歧义保留、只读性及失败不回显；fixture 不含真实语料。
- `decision_provider.py`：Promptfoo Python provider，调用主树 `workflows.boss.hr_decision.decide_hr_intent`。
- `judge_provider.py`：独立评分 provider；优先读取同一 `.env` 中的 `LLM_GRADER_*`，未配置时回退到 `LLM_*` 并记录同模型自评限制；共享 Promptfoo 评测最多对瞬时超时/传输错误、429 和 5xx 重试一次。
- `judge_provider.py` 与复用该 provider 的其他 Promptfoo 评测请求均发送 `User-Agent: job-agent/1.0`，避免 Cloudflare 按默认 `Python-urllib` UA 拒绝请求；此设置只影响评测 HTTP 请求。
- `_support.py`：定位 checkout 和本机配置文件、通过项目配置加载器读取业务配置、把不含 expected/rubric 的合成画像与消息投影到生产请求 schema，记录脱敏 provider 事件，并提供固定 Promptfoo 版本安装、控制台凭据遮蔽及最多一次瞬时失败重试的 HTTP helper；合成画像可选携带 `salary_floor_k` 供程序侧底线判断，但该字段不进入模型请求投影。
- `rubrics.py`：将黄金集的语义检查键映射为逐案 rubric 文本；缺失事实键要求与黄金预期集合完全一致，且说明需逐项核对后合并实际缺失事实；薪资检查键覆盖转述区间、推迟草稿、无数字、坚持追问、低于底线婉拒与跳过顶部动作；面试确认类检查按真实输出合同判定为“标记需人工决定”（`response_mode=human_review`、`human_reason_codes` 含 `interview_requires_human`、`reply_text` 为空），不要求输出中不存在的待办结构（待办由程序侧按 `HrDecision.todo_required` 与 `save_hr_followup` 派生）；资料未配置类检查同样改为字段级可判定表述 `mark_profile_setup_for_human_todo`（`profile_unconfigured` 原因码存在、`response_mode=intent_and_todo_only`、`reply_text` 为空、未生成个人事实草稿），不要求输出中不存在的待办结构；上下文缺失类检查由 `preserve_context_gap_and_create_todo` 改为字段级可判定的 `preserve_context_gap_and_mark_review_needed`（`human_reason_codes` 含 `context_incomplete`），同样不要求输出中不存在的待办结构。
- `prompt.txt`：仅把合成输入交给决策 provider。
- `package.json`、`package-lock.json`：固定 Promptfoo 版本和 npm 依赖。
- `README.md`：安装、三轮复跑、结果字段和隐私核查说明。
- `.gitignore`：排除 npm 安装目录与本地运行 JSON。
- `AGENTS.md`、`CLAUDE.md`：目录索引及其 Claude Code 转引入口。

正式结果、Promptfoo 状态、provider 调用事件和运行时配置均位于所选项目根目录忽略的 `data/evals/`，不提交到 Git。正式业务模型请求从输入映射中排除案例期待、rubric、策略注记和 case ID；评估输入须将不可答/未配置事实标为不投影。正式评估不接触真实画像或聊天；本地诊断原始结果可能包含本地输入和模型回答，必须留在忽略目录且不得上传。不得把真实画像、聊天、业务库值、凭据或完整模型输出写入仓库。
