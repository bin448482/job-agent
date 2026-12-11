# tests/replay/ 目录指南

## 目录职责

本机回放语料测试：把 `data/acceptance/` 下的真实取证帧转成结构化 catalog，再用单帧解析与只读 `ReplayDevice` 做离线回归。属于**长期提交**的测试代码（不适用 `tests/AGENTS.md` 的临时测试约定）；真实语料与 catalog 只留本机忽略目录。回放通过不构成任何工作流实机验收结论。

## 当前结构

- `AGENTS.md`：本目录索引。
- `CLAUDE.md`：仅转引本文件。
- `__init__.py`：让根 discovery 递归发现本目录。
- `catalog.py`：catalog 数据模型与校验（版本、相对路径不越出语料根、文件存在性、配对元数据、`device_profile`、`boundary`）；`CATALOG_VERSION=1`。
- `labels.py`：统一严格标签判据 `strict_label`——`confirmed`，或带 `llm_screened_audit_passed=True` 的 `llm_screened`。
- `prescreen.py`：离线视觉预筛工具。分层抽样（messages/other 各 20，硬上限 60 次调用），提示词只要求页面类别枚举并禁止输出 OCR/身份/正文；响应严格校验为 `page_type`/`confidence`/`reason_code`；结构标签、模型标签与 `_classify_ui` 三方一致才写 `label_confidence=llm_screened` 与 `llm_screened_audit_passed=False`，并输出只含计数与 fixture ID 的报告。`--env-file` 可指向本机 `.env`。
- `test_prescreen.py`：预筛的合成合同测试（三方一致、不一致、格式拒绝、绝不写 `audit_passed=True`），不联网。
- `build_catalog.py`：只读扫描 `data/acceptance/`，按三类 producer 配对，输出 `data/analysis/replay/catalog.json` 与只含计数/固定类别的报告。
- `test_catalog.py`：loader 正负例与合成 producer 构建；语料缺失时类级 `skipUnless` 显式 skip。
- `jobs_fixtures.py`：识页与职位回放共用的 catalog 帧加载与 XML 读取。
- `test_page_replay.py`：识页断言——严格标签断言 `_classify_ui` 类别，`inferred`/`other` 只断言返回 `PageState`，`parse_failed` 加 BOSS 前台时断言 `ValueError`。
- `test_jobs_replay.py`：职位列表结构（卡片数、字段存在性、身份三态）与详情非滚动解析路径。
- `conversation_fixtures.py`：会话与候选回放共用的帧加载。
- `test_conversations_replay.py`：会话列表行结构与未读三态、聊天 `_view_from_xml` 的方向/类型/顺序结构。
- `test_candidates_replay.py`：筛选面板、弹窗候选、清理目标行与确认框结构；缺失域以 `zero_strict_fixture` skip 报告。
- `device.py`：只读固定帧 `ReplayDevice`，实现全部 13 个 `Device` 成员；8 个写方法抛 `replay_write_unsupported`（`effect_may_have_occurred=False`）并记录调用，不继承 `AndroidAdbDevice`、不起子进程、不联网。
- `test_device_replay.py`：读动作在真实帧上的覆盖、缺失帧的固定原因、写拒绝与零派发、不可回放帧原因。

## 接口与约定

- `producer`：`b1_open | cleanup_delete | unread_visual`；`pair_status`：`paired | xml_only | png_only | parse_failed`；`page_type`：`messages | detail | chat | filter | dialog | other`；`label_confidence`：`inferred | llm_screened | confirmed`。
- 前台来源：cleanup 为 `<phase>-foreground.json`（含 `package/activity/page_kind`）；unread 为 `foreground.txt`（dumpsys 文本）；b1 无前台文件。
- 尺寸：仅 b1 的 `op-*-attemptN.json` 含 `screen_size`；cleanup/unread 无记录时按 `metadata_missing` 标不可回放。
- 不从不明确文件名推断配对，不猜尺寸，不把 `inferred` 当严格期望。

## 命令

- `python -m tests.replay.build_catalog`
- `python -m tests.replay.prescreen --limit 60`（离线预筛；先探测 1 帧，失败即停，不写标签）
- `python -m unittest tests.replay.test_catalog -v`
- `python -m unittest discover -s tests -v`（根 discovery）

## 2026-12-11 阶段 0–1 实测（本机）

668 份 XML = 499 帧 + 169 未匹配（`no_producer_template` 112、`ambiguous_capture_stem` 53、`attempt_name_variant` 4）；解析失败 30（帧内 2、未匹配 28）；`paired` 497 / `parse_failed` 2；`page_type` messages 215 / other 284，chat/detail/dialog/filter 均为 0；前台覆盖 cleanup 431/431、unread 3/4、b1 0/64；尺寸可用仅 b1 64/64，其余 435 帧记 `metadata_missing`；`label_confidence` 全为 `inferred`，尚无 `confirmed` 或 `llm_screened`。

阶段 1 四域已实现：识页、职位列表/详情、会话列表/聊天正文、筛选/恢复/清理候选。根 discovery 537 tests 通过，5 项 `zero_strict_fixture` skip；列表解析覆盖 33 帧/122 卡片、详情非滚动 23 帧、cleanup 候选 215 帧，`parse_failed` 负例 2 帧通过。严格断言集为 0。

阶段 2 代码已实现但完成判据未满足：只读 `ReplayDevice` 通过写拒绝与零派发合同验证，读动作成功帧为 `inspect_page` 1、`read_job_list` 0（b1 缺前台）、`read_conversation_list` 1、`read_conversation` 0（无 chat 帧）、`capture_recovery_evidence` 1。根 discovery 548 tests 通过、6 项 skip。严格读动作帧仍为 0。

阶段 4 迁移（M4）：17 个既有 BOSS 测试方法改为读取 catalog 真实帧（消息列表行结构与未读三态、职位列表/详情字段、清理菜单与确认框四阶段、导航页面识别），仍由合成 fixture 覆盖的部分保留；根 discovery 555 tests 通过、5 项 skip。

视觉预筛（维护者已批准数据流）首批 60 次调用：58 成功、2 失败、格式拒绝 0；三方一致 29 帧（全为 messages），模型与"结构标签 + 分类器"不一致 29 帧。维护者抽检 10 帧（占自动通过数 34%，清单只含 fixture/类别/截图绝对路径）全部一致、0 错，按计划把这 29 帧升为 `llm_screened_audit_passed=True`。识页严格断言（`_classify_ui`）因此首次在真实帧上生效：29 帧全部判为消息列表。严格**读动作**帧仍为 0（这些帧缺 `screen_size`）。

预筛扩展到全部候选（2026-12-11）：新增"跳过已标注/已尝试帧"后分批跑完，候选从 403 清到 0；累计 214 帧三方一致升为 `llm_screened`（messages 213、other 1），抽检 19 帧（10% 且不少于 10）全部一致、0 错后标为审计通过；其余帧保持 inferred，其中 313 帧带 `prescreen_attempted` 标记（含不一致帧与模型失败帧，不再自动重测）。识页严格断言现在覆盖 214 帧真实页面，全部判为消息列表或未识别；根 discovery 567 tests、5 项 skip。仍无严格读动作帧。

## 已知限制

- 严格标签集现有 214 帧（messages 213、other 1，均已抽检升格），只支撑识页断言；严格**读动作**集仍为 0，因为"前台 + 尺寸 + 明确配对"三类齐全的帧为 0（cleanup/unread 缺 `screen_size`，b1 缺前台）。chat/detail/dialog/filter 无帧，相关域继续 skip。
- 预筛续批：已标注（`confirmed`/`llm_screened`）与已尝试（`prescreen_attempted`）的帧都会被排除，模型失败或格式拒绝的帧不自动重试；需要重试时手工删除该帧的 `prescreen_attempted` 字段。
- 169 份 XML 来自临时调试命名，不属于三类 producer 模板，只有计数不生成帧。
- 语料与 catalog 为 gitignored 本机数据；新 worktree 或新克隆没有 `data/` 时相关测试只报 skip，skip 不算覆盖通过。
- 只能证明解析与只读分支对历史页面的回归能力；时序、动画、输入法与发送/删除副作用仍以实机为准。

## 同步维护要求

新增、删除或改名本目录文件时同步更新本文件、`tests/AGENTS.md` 与根 `AGENTS.md`；隐私与状态口径按 `docs/job-agent_回放语料库_实施计划.md` 第六、七节。
