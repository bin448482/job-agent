# HR 回复黄金数据

`hr_reply_golden.json` 保存虚构对话、虚构资料与逐例预期。版本 `hr_decision_golden_20261206_2` 按 2026-12-06 裁定，将组合面试/薪资案例的缺失事实键更新为 `interview_availability` 与 `salary_expectation`：两项事实分别核对后合并；不得把期待清空，也不得把此结果硬编码进生产适配器。意图、事实与消息证据、已定回复策略、措辞质量分别评估。顶层 `decision_pending` 是策略待议注记；四个策略未定案例不将其作为 `expected.response_mode`，也不据此预设生产回复模式或原因码。`attachment_contact_request_001` 明确期待 `human_review`：生产适配器将附件和联系方式请求分类为 `needs_human` 并规范化到该模式，保留无草稿约束。候选人拒绝案例同时需要当前入站处理锚点与候选人已拒绝的出站锚点；面试时间占位资料不得进入可答事实投影。更改案例时同步检查上级目录索引和未读消息实施计划的覆盖记录。
