# 合成测试数据

本目录保存允许提交的长期纯合成测试数据；不得写入真实聊天、个人画像、联系方式、凭据、截图、录音或 `data/` 内容。

`hr_reply_golden.json` 保存虚构对话、虚构资料与逐例预期。当前版本 `hr_decision_golden_20261230_1`，共 28 例：2026-12-06/09/10 的面试薪资缺失键、多 JD 选择与薪资推迟/底线规则保留；2026-12-29 将岗位匹配案例改为本地虚构占位偏好（`target_direction_a`/`avoid_direction_b`/`other_direction_c`）驱动，并新增敏感承诺 `commitment_requires_human` 与混合句多原因码案例（`attachment_action_requires_todo` + `commitment_requires_human` + `interview_requires_human`）；2026-12-30 按正式评估失败测试内容校准：混合句补齐程序侧附件待办原因码，多 JD 另一方向案例的合成事实改为匹配岗位二（云雾调度），单 JD 匹配案例移除画像未覆盖的额外硬性要求（跨组协作经验）并把提问对齐为经历匹配，rubric 明确完整披露句含项目实现链接、实际披露状态语义、中性默认 `role_fit`、JD 职责至少命中一项及适配器固定婉拒句。所有人物、机构、项目、数字与偏好均为虚构；正式评估案例数与 rubric 分母从黄金集动态读取，不得清空期待或把结果硬编码进生产适配器。`attachment_contact_request_001` 明确期待 `human_review`：正式图仅在 matched 岗位且附件/联系方式为唯一人工原因、无 `missing_fact_keys`、顶部动作来自 LLM 原始子意图且任一顶部动作获授权时保留顶部动作并程序侧生成确认草稿；候选人员拒绝案例同时需要当前入站处理锚点与候选人已拒绝的出站锚点；面试时间占位资料不得进入可答事实投影。更改案例时同步检查上级目录索引和未读消息实施计划的覆盖记录。

`resume_profile_golden.json` 保存纯合成的简历渲染事实与板块预期，覆盖七板块、order 排序和 `null` 兜底、未指定板块归 `other`、三种处理权限、指针事实排除、可迁移事实、HTML 特殊字符转义、确定性与空板块省略。所有人物、机构、项目、奖项、数字和时间均为虚构；测试只检查最小业务结果，不保存整份 HTML 快照。目标命令：`python -m unittest tests.test_llm_resume_html -v`。

`market_golden.json` 保存 Job Supervisor 市场管线纯合成黄金集，版本 `job_supervisor_market_20261213_3`：20 个 JD 要求抽取案例覆盖 v0 标签、明确 must/nice、中文表达、无技术要求、unmapped、JD 原文明示的年限/学历（学历按原文归一，如 jd-01 为“本科及以上”）和 forbidden 标签；可选字段只在 expected 显式声明时计分，role_family 排除；6 份画像覆盖强/部分/无证据、多标签事实、中文别名和无法映射事实，并补齐原文支持的 performance/deployment 标签；管线预期由生产 aggregate/gap 函数推导。只用于离线评分及显式真实 LLM 评测，不含真实岗位或画像。验证：`python evals/market/validate_offline.py`、`python -m unittest tests.test_market.test_eval_scoring -v`。

`expected_skips.json` 保存无本机语料环境下确定性根测试允许跳过的固定清单，纯合成，仅含测试 id 与固定跳过原因（不保存路径、正文、身份或其他业务数据）；当前基线 47 项，由 `scripts/test_gate.py --manifest tests/testdata/expected_skips.json --strict-manifest` 基于一次实际 unittest 运行核对。`--manifest` 下未登记 skip 或原因变化失败；`--strict-manifest` 要求实际 skip 集合与清单精确相等（新增、缺失或原因变化均失败）；非 strict 仅允许本机带 `data/` 语料时实际 skip 少于清单（含 0 skip），不把 skip 计为通过。确有环境边界新增 skip 时须显式更新清单并评审，不得通过环境变量或宽松参数绕过门禁。验证：`python -m unittest tests.test_scripts.test_test_gate -v`、`python scripts/test_gate.py --manifest tests/testdata/expected_skips.json --strict-manifest -q`。

新增或删除黄金数据文件或 skip 清单时同步更新本索引、`tests/AGENTS.md` 与根目录 `AGENTS.md`。
