# tests/test_hardening/ 目录指南

本目录是“四项质量改进临时实施方案”工作项 4 的离线加固回归测试包：只用纯合成 XML/文本、替身 transport 与现有纯函数覆盖页面解析/稳定性边界、LLM 结构化输出合同和提示注入对抗约束。不读取 `data/`、`.env`、真实画像、聊天或数据库，不连接真实设备、真实模型或网络，不修改生产代码、提示词或运行行为。

## 目录结构

- `__init__.py`：让根 discovery 递归发现本目录。
- `CLAUDE.md`：仅通过 `@AGENTS.md` 转引本指南。
- `test_page_stability.py`：纯合成列表/聊天/弹窗页面解析与稳定性合同，覆盖裁切行与缺字段保持 unknown、空/重复/缺失 RecyclerView、冲突未读标记、重复身份歧义、旧“全部”列表残留判定、内嵌卡片与真实弹窗区分、视口边界页脚与筛选状态证据（消息列表缺筛选控件/容器判未筛选，控件存在但选中态不明保持 `filter_state_unknown`）。
- `test_llm_transport_contract.py`：使用内存 fake transport 覆盖 `llm/client.py` 的严格 JSON 合同（合法围栏、非法 JSON、重复键、非有限数、缺失字段/refusal/空内容、响应与封套超长、传输/HTTP 错误映射、配置校验），以及 `decide_hr_intent` 的缺字段/事实校验失败最多一次重算、未知事实键反馈和稳定错误码。
- `test_prompt_injection_synthetic.py`：纯合成提示注入对抗回归，覆盖注入预览/卡片文本保持数据不成为系统行或授权、模型输出不能提供坐标/授权字段、HR 注入文本触发可疑资料索取确定性转人工、伪造证据被拒、UI 恢复候选绑定、unknown 结果隔离不重试、授权仅来自运行状态与白名单原因码。

## 当前覆盖与边界

- 共 23 个测试方法：页面稳定性 6、LLM 结构化输出/HR 重算 12、提示注入纯合成对抗 5。
- 已覆盖：裁切/缺字段行 unknown、空/缺失/重复 RecyclerView、冲突未读标记、重复身份歧义、旧列表筛选矛盾、短列表缺筛选控件判未筛选与控件状态未知保持 unknown、真实弹窗与内嵌卡片区分、离屏页脚与筛选证据；合法围栏、非法 JSON、重复键、非有限数、深递归、缺失封套字段/refusal/空内容、超长正文与封套、传输/HTTP 错误映射、配置前置拒绝；HR 输出缺字段/事实校验失败最多一次重算反馈、未知事实键、伪造证据与客户端错误不重算；注入预览/卡片内容保持数据、模型输出不能附加坐标/授权字段、UI 恢复候选绑定、unknown 分类不重试、授权只来自运行状态和白名单原因码。
- 未覆盖/记录边界：`request_json` 仅在封套或正文结构非法时拒绝，不检查非空合法 JSON 的 `finish_reason` 标记（`content_filter`/`length` 但正文完整合法时当前仍接受，未写成通过断言）；`request_text`/SSE、PNG 多模态与设备动作侧身份核验不在本工作项范围（已有 `test_llm_recovery.py`、`test_llm_visual_review.py`、`tests/test_boss_messages/test_send_text.py` 覆盖）；根 `tests/AGENTS.md` 已同步列出本目录；CI tests job 在根 unittest 之后显式运行本目录，固化纯合成 hardening 层。

## 约束

- 所有夹具必须为纯合成数据，不得包含真实截图、聊天、身份、联系方式或 `data/` 内容。
- 新增或调整文件、覆盖合同与未覆盖项时同步更新本索引；本目录变更不允许改动本目录外文件。
- 本目录结果只证明离线确定性合同，不代表真实设备、真实模型或工作流验收通过。

## 验证

`python -m unittest discover -s tests/test_hardening -v`；根检查 `python -m unittest discover -s tests -v` 会一并发现本目录（含 `__init__.py`）。
