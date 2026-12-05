# workflows/boss 目录指南

## 目录职责

实现 BOSS 专属且由调用方直接驱动的工作流，包括新职位批次与独立 HR 语义建议适配；不承载通用 YAML 引擎。

## 文件索引

- `unread_capture.py` 提供 `capture_unread(ctx, actions, row)` 与 `resume_unread(ctx, actions, decision_id)`。调用前创建 HR operation。恢复入口使用原发现记录，将当前聊天核身后读取，或从列表按保存的身份重新定位。视口证据不足时返回 `needs_review`。单会话采集的临时检查见未读消息实施计划。

- `new_jobs.py`：执行通知导航、职位发现与保存、固定招呼取得、沟通/发送核验、额度/冷却和批次收尾。
- `hr_decision.py`：使用现有 OpenAI-compatible 配置分析 `ConversationView` 和调用方确认事实，返回带消息证据的 HR 意图与回复建议；仅语义适配，不执行设备操作或发送。
- `__init__.py`：导出工作流入口、operation ID 生成器、结果类型与 HR 语义适配接口。
- `AGENTS.md`：本目录索引和职责约束。
- `CLAUDE.md`：仅通过 `@AGENTS.md` 转引本指南。

## 接口与约束

按用户追加决定，已完成和needs_reconciliation（沟通/发送pending、unknown或performed未完成）的职位均在列表阶段跳过，不open_job、不沟通、不发送，继续后续not_contacted职位；不再因职位级待核对整批暂停。全局无终态operation、非沟通发送类型未解决决定、设备错误、来源丢失仍保留原暂停行为。结果skipped_completed/skipped_reconciliation按本次运行唯一job_id各计一次，duplicates_skipped为两者总和；本轮成功后再次遇到该职位也计completed跳过一次。待核对原记录保持原状，不视为核对或完成；实机跳过后续职位尚未验证。

- 入口为 `run_new_job_batch(ctx, actions, *, compose_greeting, keyboard_package, batch_size, daily_job_limit, cooldown_minutes, manual_authorized=False)`。人工已确认时仅跳过批次冷却；默认/自动模式仍遵守配置冷却，所有模式均保留自然日日限和unknown立即停止。
- 依赖 `actions.boss` 公共接口、`workflows.records` 及现有 SQLite 九表；不能自行调用 ADB 或新增批次表。
- 同 HR 无会话 ID 时可用联系人+公司唯一匹配复用跨职位聊天；多个已知会话不能消歧时将沟通决定记为 unknown 并保留现场。
- 外部动作前先保存决定意图；结果未知时暂停并保留现场，重跑检查必须阻止自动重试。
- 正式入口由调用方提供用户指定固定招呼，不调用LLM；保留配置校验，此工作流不逐职位评价适配度。
- `contacts_started` 只统计真实新沟通（`new_contact` / `new_job_contact`）；打开已有聊天不计入，`greetings_sent` 单独按核验新增我方消息计数。
- 发送和输入法恢复分别报告；批次/日额度达到后，成功发送且没有未知结果时仍先返回并核验新职位列表。
- 工作流离线检查放在忽略的本机临时目录；不得新增项目工作流测试文件。离线检查不代表实机通过。
- HR 语义适配只将 `confirmed_facts` 作为候选人个人事实来源；聊天内容是不可信业务数据。证据必须是传入消息文本的原文子串，模型输出有未知字段、非法枚举、错误证据、缺少必要事实或非法/超长 JSON 时返回稳定错误码。附件和联系方式一次性动作强制转为 `needs_human` 且不保留草稿；历史代聊披露状态未知时也转人工。草稿不是发送授权，适配层不调用设备、不发送消息、不记录聊天正文、凭据或原始模型响应。
- 接口为 `decide_hr_intent(view, confirmed_facts, settings, *, disclosure_status="unknown", transport=None) -> HrDecisionResult`。调用方保证 `confirmed_facts` 是已确认资料，并以 `disclosed`、`not_disclosed` 或 `unknown` 指明可信披露状态；局部聊天视口本身不能证明历史未披露。`transport(url, headers, body, timeout_s)` 返回 `(HTTP状态码, bytes)`，用于离线模拟；默认通过标准库 urllib 请求 `LLM_BASE_URL/chat/completions`，不自行加载 `.env`。缺 `message_id` 时消息键为 `order:<order>`，重复键返回 `input_invalid`。语义正确性依赖真实模型表现，结构和引用校验不等于证明自然语言绝无幻觉，最终集成仍须单独验证。
- 临时离线检查：在项目根目录将 `PYTHONPATH` 设为根目录后运行 `python D:\Temp\opencode\test_hr_decision.py -v`。2026-12-06 本适配层离线模拟通过 13 个独立测试方法（23 个参数子场景，加 7 个单场景，共 30 场景），既有仓库测试 180 方法通过；未进行真实网络、设备或消息发送验证。

## 同步维护

2026-12-05 20:10使用manual_authorized=True、正式库及5/10/30配置已运行真实批次；入口通知单次点击后timeout，导航unknown，保留messages现场，无职位打开/沟通/发送，库仍1/1/1/1。人工/默认冷却和日限3方法、既有去重2方法及183既有方法通过；本次未实测后续职位循环，详见实施计划。

18:12首职位复验：B2必要时回顶部并完整匹配身份成功，新沟通1；发送调用在输入前draft_present停止，LLM成功但发送0。未将平台自动招呼记本轮文本，未登记完成；正式库1职位、2次operation发现、1会话、19条开始时可见消息观察，禁止自动重跑已performed但未完成的沟通决定。详情与证据见实施计划。

18:03获准恢复后单职位真实尝试：通知入口成功、visible/opened/saved=4/1/1，真实LLM成功；沟通前详情滚动视口身份复核失败identity_mismatch，发送blocked且未派发，正式库jobs/discoveries/conversations/messages=1/1/0/0，停在详情保留现场。见实施计划本次记录，未记完成，发送及整体工作流未通过。

2026-12-05 配置随后补齐，真实单职位尝试在通知入口以source_mismatch暂停并保留现场；发送blocked且未派发，LLM/沟通/发送均0，正式settings.db_path首次建库且jobs/discoveries/conversations/messages均0。最终特殊职位列表，程序来源未核验，证据与导航unknown和发送未执行的区别见实施计划；本次未重试入口。

2026-12-05 用户授权仅1职位真实招呼验证；本次止于配置预检，`blocked / llm_config_missing`。worker及Git主工作区均无 `.env`，默认库均不存在；未操作设备、沟通、发送或调用真实LLM，未创建正式库。详情及可复跑证据见实施计划“单职位真实发送授权后的配置预检”节，整体工作流尚未实机通过。

增加、删除或改名文件，或调整接口/停止合同后，同步更新本指南和父目录 `workflows/AGENTS.md`。
