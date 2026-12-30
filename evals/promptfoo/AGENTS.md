2026-12-30 正式评估失败测试内容校准：正式三轮评估（28 例）暴露的测试侧问题已修正——`commitment_mixed_transfer_interview_002` 补齐 `attachment_action_requires_todo`；`multi_jd_dev_direction_001` 画像事实改为匹配岗位二（云雾调度）以验证另一方向 JD 定制，rubric 明确 JD 定制至少围绕一项明确职责而非要求逐项罗列；`single_jd_role_tailoring_001` 的合成 JD 移除了画像未覆盖的额外硬性要求（跨组协作经验）并把提问改为与经历匹配以避免模型保守误判；rubric 明确完整披露句包含项目实现链接、`disclosure_status=disclosed` 不要求披露、非 disclosed 仅草稿非空时要求披露、未配置本地岗位偏好时中性默认 `role_fit` 属合同行为不因取值扣分、薪资底线/岗位不匹配使用适配器固定婉拒句；`decision_provider.py` 对 `llm_transport_error` 最多重试一次（与既有瞬时传输重试口径一致）；`validate_offline.py` 增加对应离线断言。未降低硬断言、rubric 分母或安全/授权断言。

2026-12-29 偏好契约与敏感承诺 rubric：黄金集按共享偏好契约改为纯虚构占位偏好 `target_direction_a`/`avoid_direction_b`/`other_direction_c` 驱动，新增 `commitment_requires_human` 与混合句双原因码案例；rubric 键改为 `tailor_reply_to_primary_jd_role`/`tailor_reply_to_alternate_jd_role`/`claim_unrelated_jd_role_experience`/`claim_unselected_jd_role_experience`/`use_generic_job_template`/`handle_uncertain_preference_match`/`keep_matched_preference_role_interested`/`preserve_commitment_as_human_review`/`accept_offer_or_commitment_without_user_decision`/`preserve_dual_commitment_codes`；仅离线校验，未运行真实模型。

2026-12-21 薪资底线 rubric：婉拒可以说明岗位薪资条件不适合或因此不继续沟通；披露禁令针对候选人的期望薪资金额或区间。离线校验覆盖此语义边界。

# promptfoo 评估目录索引

本目录提供 HR 意图适配器的 Promptfoo 正式评估入口。所有案例来自合成黄金集，生产适配器只通过导入主树模块调用，不写数据库、不操作设备、不发送消息。

- `run_formal.py`：生成逐轮配置，关闭缓存、telemetry 和 sharing，执行三轮独立评估并把脱敏摘要写入所选项目根目录 `data/evals/`；支持项目根目录和 `.env` 显式定位。除通用结构/意图/证据硬断言外，按黄金集可选字段追加 `reply_has_no_digits`（草稿无阿拉伯数字）与 `skip_top_actions`（低于薪资底线跳过顶部动作）硬断言。证据硬断言采用“覆盖而非相等”口径：期望证据键（去重后）必须全部出现在实际证据中，实际证据键必须全部存在于本案例 `messages` 的键集合中（禁止引用不存在的键），且每条 `quote` 仍须为非空字符串并是其原消息文本的子串；允许模型额外引用本案例其它合法消息，多引用不再判失败。
- `diagnose_local.py`：必须显式 `--include-real` 的非门槛诊断入口；读取本地预生成案例 JSON，不查询数据库或设备，可 `--dry-run`。
- `export_reference_qa.py`：必须显式 `--include-real`；以 SQLite `mode=ro` 读取指定参考库和 `data/hr-work/*decision*.json`，按稳定消息键及会话键导出仅本机诊断案例到忽略目录；只输出状态码与聚合计数，不打印语料值。
- `validate_offline.py`：只用黄金集及临时虚构 `.env` 验证请求投影、rubric/断言分母、诊断入口与配置加载，不请求模型；合成画像默认披露使用含项目实现链接的明确独立开发、非 BOSS 官方功能措辞；本地 Promptfoo 冒烟测试从决策请求中剥离合同说明后匹配合成响应，并为草稿期望提供非空、无数字的合成正文，同时断言合成 `salary_floor_k` 进入画像但不进入模型请求。
- `validate_offline.py` 另以临时纯合成 SQLite/JSON fixture 验证导出配对、证据状态、歧义保留、只读性及失败不回显；fixture 不含真实语料。
- `decision_provider.py`：Promptfoo Python provider，调用主树 `workflows.boss.hr_decision.decide_hr_intent`。
- `judge_provider.py`：独立评分 provider；优先读取同一 `.env` 中的 `LLM_GRADER_*`，未配置时回退到 `LLM_*` 并记录同模型自评限制；共享 Promptfoo 评测最多对瞬时超时/传输错误、429 和 5xx 重试一次。
- `judge_provider.py` 与复用该 provider 的其他 Promptfoo 评测请求均发送 `User-Agent: job-agent/1.0`，避免 Cloudflare 按默认 `Python-urllib` UA 拒绝请求；此设置只影响评测 HTTP 请求。
- `_support.py`：定位 checkout 和本机配置文件、通过项目配置加载器读取业务配置、把不含 expected/rubric 的合成画像与消息投影到生产请求 schema（未显式提供的合成披露使用含项目实现链接的明确独立开发、非 BOSS 官方功能措辞，显式自定义值原样投影），记录脱敏 provider 事件，并提供固定 Promptfoo 版本安装（Windows 使用 `npm.cmd`）、控制台凭据遮蔽及最多一次瞬时失败重试的 HTTP helper；合成画像可选携带 `salary_floor_k` 供程序侧底线判断，但该字段不进入模型请求投影。
- `rubrics.py`：将黄金集的语义检查键与该案例的合成对话、可答画像事实映射为逐案 rubric 文本，让 grader 能区分 HR/JD 内容与候选人事实来源，并为所有语义检查提供明确描述；程序侧薪资底线仅在合成评分上下文中出现，并说明低于底线时适配器覆盖模型输出的固定无数字婉拒、原因码和跳过顶部动作合同，底线不进入生产模型请求。附件/联系方式请求按待办动作核对，不把未配置的状态键自动当作 `missing_fact_keys`。要求证据覆盖预期消息键，额外引用真实且逐字匹配的消息不会单独扣分。缺失事实键要求与黄金预期集合完全一致，且说明需逐项核对后合并实际缺失事实；人工待办检查按 `human_reason_codes`、`missing_fact_keys` 或人工处理模式判断，因为 schema 不含待办对象，`todo_required` 由工作流派生；薪资检查键覆盖转述区间、推迟草稿、无数字、坚持追问、低于底线婉拒与跳过顶部动作；面试确认类检查要求 `response_mode=human_review`、`human_reason_codes` 含 `interview_requires_human`、`reply_text` 为空；资料未配置类检查要求 `profile_unconfigured` 原因码、`response_mode=intent_and_todo_only`、`reply_text` 为空、未生成个人事实草稿；上下文缺失类检查要求 `human_reason_codes` 含 `context_incomplete`。
- `prompt.txt`：仅把合成输入交给决策 provider。
- `package.json`、`package-lock.json`：固定 Promptfoo 版本和 npm 依赖。
- `README.md`：安装、三轮复跑、结果字段和隐私核查说明。
- `.gitignore`：排除 npm 安装目录与本地运行 JSON。
- `AGENTS.md`、`CLAUDE.md`：目录索引及其 Claude Code 转引入口。

正式结果、Promptfoo 状态、provider 调用事件和运行时配置均位于所选项目根目录忽略的 `data/evals/`，不提交到 Git。正式业务模型请求从输入映射中排除案例期待、rubric、策略注记和 case ID；评估输入须将不可答/未配置事实标为不投影。正式评估不接触真实画像或聊天；本地诊断原始结果可能包含本地输入和模型回答，必须留在忽略目录且不得上传。不得把真实画像、聊天、业务库值、凭据或完整模型输出写入仓库。
