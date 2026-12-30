# tests/replay/ 目录指南

2026-12-29 catalog 构建性能优化（离线测量）：`build_catalog` 在既有 XML 缓存基础上增加单次目录索引与 JSON 证据解析缓存，按目录前缀生成相对路径与同目录排序键，并保持文件名匹配的跨平台大小写语义；`catalog.py` 校验单次复用目录解析并以 `os.lstat` 判定文件类型（越界、缺失、符号链接拒绝语义不变）。对本机主工作树只读语料（1433 XML/1242 帧/306 runs）独立进程三轮交替测量：`tests.replay.test_catalog` 模块（HEAD 17 方法/当前 19 方法）总计中位数 8.018 秒 → 5.353 秒（范围 7.983–8.172 / 5.272–5.402），其中 `test_local_corpus_builds` 中位数 7.265 秒 → 4.681 秒（7.147–7.354 / 4.501–4.693）；独立 `build_catalog` 入口中位数 7.715 秒 → 5.467 秒（7.492–8.113 / 5.307–5.552）。优化前后 catalog 输出 SHA-256 完全一致；新增 2 个纯合成回归（孤儿/仅 XML 帧与嵌套 `foreground.txt`、非法 `source_dir`）。无本机语料 worktree 运行 `python -m unittest tests.replay.test_catalog -v` 为 18 通过、1 个本机语料 skip；外部只读语料下 19 方法全部通过、0 skip。单轮计时尚受磁盘缓存/CPU 影响，未复制或提交真实语料，未改生产代码，不代表真机通过。

2026-12-29 未读图回放性能对齐（离线合成）：`test_unread_graph_replay.py` 的 `UnreadGraphReplayTests` 继承 `tests/support/clock.py::ClockTestCase`（逐方法建立确定性时钟并经 cleanup 恢复，仅用于无线程/锁/真实超时依赖的单线程合成回放），新建空临时业务库改用 `tests/support/database.py::initialized_db` 按当前 schema 模板初始化；保留真实事务、提交可见性、临时目录路径隔离与全部业务断言，12 个测试方法/场景不变。本机相同独立进程入口 `python -m unittest tests.replay.test_unread_graph_replay -v` 三轮中位数由 38.323 秒降至 19.642 秒（范围为单机同入口观测，不构成稳定提速承诺）；无语料环境 skip 口径不变，未操作真实设备/网络/模型。

2026-12-28 W5 结构合成回放与多屏序列（离线合成）：`sequence_fixtures.py` 新增纯合成结构构造器——`synthetic_chat_xml` / `synthetic_chat_entry`（RecyclerView/根 bounds、首尾与内部裁切、空卡片残片、未知方向非文本卡片、系统/日期行、卡片、重复平台 ID、缺失 bounds、通用覆盖字段、内嵌附件卡）、`synthetic_generic_overlay_fields_xml`、`synthetic_inline_attachment_card_xml`、`synthetic_job_detail_xml`（普通详情通用字段或真正 `cl_match_sheet` 建议层）、`synthetic_unknown_page_xml`、`synthetic_frame`、`synthetic_catalog`（临时目录、最小 PNG、合法 v1 catalog 与 confirmed 严格标签）与 `synthetic_sequence_file`。`device.py` 仅新增显式 opt-in 的 `read_transitions`（成功返回来源帧 `dump_ui` XML 后推进一次并记入 `virtual_read_calls`），默认只读与写拒绝、未命中不推进、零子进程/网络合同不变。`test_catalog.py` 新增 `SyntheticStructureCatalogTests`（2 方法）；`test_page_replay.py` 新增 `SyntheticPageStructureReplayTests`（6 方法，覆盖裁切/空残片/内部裁切/重复 ID/缺 bounds、通用字段非建议层、建议层与内嵌卡识别、瞬态 unknown→目标页）；`test_device_replay.py` 新增 `VirtualReplayDeviceTests` 只读转移校验 1 方法及 `SyntheticStructureReplayTests` 2 方法（合成聊天读取、多屏重叠/缺口/无进展虚拟滚动与写未命中不推进）；`test_unread_graph_replay.py` 新增 1 方法验证聊天通用覆盖字段仍只单次输入发送。新增用例全部纯合成、不读取 `data/`、不使用 skip；既有 47 个 corpus skip（本地回放子集内 21 个）不增加，本机有语料时既有用例仍可运行。以上仅合成离线回放结果，不代表真机通过。

2026-12-25 未读筛选合成列表更新（离线合成）：`test_unread_graph_replay.py` 的 `_list_xml` 在 `active=True` 时仅保留未读行（仍将首行放在可点击中宫区域），匹配真实未读筛选不再展示已读会话的语义；同步更新既有批量筛选/恢复断言。仅合成 XML/临时库，未实机。

2026-12-24 严格 dialog 候选自包含合成回放：`sequence_fixtures.py` 新增 `synthetic_dialog_xml` 与 `synthetic_dialog_catalog`，在临时目录生成纯合成严格 `page_type=dialog` 帧、最小 PNG 与可校验 catalog，并复用 `_synthetic_png`；`test_candidates_replay.py` 将 `test_dialog_candidates_when_reviewed_frames_exist` 迁入不依赖本机语料的 `DialogCandidateReplayTests`（模块共 6 方法），新增 `test_dialog_candidate_boundaries`（缺失 dialog/缺失 bounds、弹窗范围排除背景、重复身份边界歧义），断言 `candidate_id` 非空、四元整数 bounds 与 `ambiguous` 布尔不变量。无本机语料时 `CandidateReplayTests` 的 4 个 corpus 用例仍按设计 skip `corpus_unavailable`，dialog 合成用例不 skip；本地可用时仍附加严格 dialog 帧断言。未读取真实语料、未操作设备或模型。

2026-12-14 顶部动作已全部完成短路回放：`test_unread_graph_replay.py` 新增 1 方法，预置同一会话五种顶部动作均为 `performed` 的跨 operation 记录（seed operation 已关闭），用虚拟序列验证串行联合审核零帧、零模型、不点顶部入口，直接进入回复发送；断言回复输入/发送序列、无新 conversation 级 graph_action、`resume/wechat/phone` 本轮计数为 0。回放门禁 executed=73、skipped=1、failed=0 通过；仅合成帧与临时库，不读取真实语料，不构成实机验收。

2026-12-30 未读图聊天历史锚点同步回放夹具对齐（离线合成）：`test_unread_graph_replay.py` 的单屏合成聊天 XML 同时标注 `at-top="true"` 与原有 `at-bottom="true"`，使全新会话无本地历史、无锚点时按顶部边界直接完整收集而不额外发起向上滚动；既有批量/目标虚拟序列与写尝试断言不变，不涉及生产动作层或功能合同，仅合成回放验证。

## 目录职责

本机回放语料测试：把 `data/acceptance/` 下的真实取证帧转成结构化 catalog，再用单帧解析与默认只读 `ReplayDevice` 做离线回归；另有纯合成序列机制检查。属于**长期提交**的测试代码（不适用 `tests/AGENTS.md` 的临时测试约定）；真实语料与 catalog 只留本机忽略目录。回放通过不构成任何工作流实机验收结论。

## 当前结构

- `AGENTS.md`：本目录索引。
- `CLAUDE.md`：仅转引本文件。
- `__init__.py`：让根 discovery 递归发现本目录。
- `catalog.py`：catalog 数据模型与校验（版本、相对路径不越出语料根、文件存在性、配对元数据、`device_profile`、`boundary`）；`CATALOG_VERSION=1`；`catalog_usable` 在 catalog 缺失、引用文件缺失、结构损坏或不可读时返回 False，供语料用例统一 skip。`load_catalog_cached`/`catalog_usable_cached` 仅供本机不可变只读语料在同进程内复用已校验结果，返回对象调用方不得修改；临时目录或会被改写的 catalog 仍使用非缓存的 `load_catalog`/`catalog_usable`。单次校验内按目录缓存已解析路径，使用 `os.lstat` 判定普通文件/符号链接，仍逐文件拒绝越界、缺失和指向根外的链接。
- `sequence.py`：独立版本 `SEQUENCE_VERSION=1` 的序列 JSON 加载/校验、`ReplaySequence` 与 `WriteSignature`；引用已加载 catalog 帧，不改变 catalog v1，不要求旧 catalog 迁移。
- `sequence_fixtures.py`：在临时目录默认生成九份纯合成 XML/最小有效 PNG 和八种操作转移；`frame_count` 供图预演扩充帧数并另设转移。另提供 `synthetic_dialog_xml`（可构造严格弹窗、缺失 dialog/bounds、弹窗外背景与重复身份歧义变体）、`synthetic_dialog_catalog`（写入严格 dialog 帧、最小 PNG 与可校验临时 catalog），以及 W5 结构合成 helper：`synthetic_chat_entry`/`synthetic_chat_xml`（聊天视口几何、裁切、空残片、系统/日期、卡片、未知方向卡、通用字段、内嵌附件卡）、`synthetic_generic_overlay_fields_xml`、`synthetic_inline_attachment_card_xml`、`synthetic_job_detail_xml`（普通详情或 `cl_match_sheet` 建议层）、`synthetic_unknown_page_xml`、`synthetic_frame`、`synthetic_catalog`（临时目录、最小 PNG、合法 v1 catalog、默认 confirmed 标签）和 `synthetic_sequence_file`。供序列、虚拟设备、页面识别与 dialog 候选检查共用，不依赖 `data/`。
- `labels.py`：统一严格标签判据 `strict_label`——`confirmed`，或带 `llm_screened_audit_passed=True` 的 `llm_screened`。
- `prescreen.py`：离线视觉预筛工具。分层抽样（messages/other 各 20，硬上限 60 次调用），提示词只要求页面类别枚举并禁止输出 OCR/身份/正文；响应严格校验为 `page_type`/`confidence`/`reason_code`；结构标签、模型标签与 `_classify_ui` 三方一致才写 `label_confidence=llm_screened` 与 `llm_screened_audit_passed=False`，并输出只含计数与 fixture ID 的报告。`--env-file` 可指向本机 `.env`。
- `test_prescreen.py`：预筛的合成合同测试（三方一致、不一致、格式拒绝、绝不写 `audit_passed=True`），不联网。
- `build_catalog.py`：只读扫描 `data/acceptance/`，按三类 producer 配对，输出 `data/analysis/replay/catalog.json` 与只含计数/固定类别的报告。重建时对 `frame_id` 命中的旧帧保留标签白名单字段（`label_confidence`、`llm_screened_*`、`confirmed_audit_*`、`prescreen_attempted`），报告给出 `carried_over_labels` 与 `previous_catalog_ignored`；单次构建内以一次 `os.walk` 建立目录文件名索引（按平台 `os.path.normcase` 匹配，保留大小写与缺失文件语义），复用 XML/JSON 解析结果、目录前缀与同目录排序键，避免同一文件重复解析和重复路径规范化。
- `test_catalog.py`：loader 正负例、`catalog_usable` 可用性判定与合成 producer 构建；`SequenceLoaderTests` 覆盖序列加载、顺序/帧引用/目标越界/签名类别/重复转移及不可读 JSON；`SyntheticStructureCatalogTests`（2 方法）验证 `synthetic_catalog` 生成合法 v1 confirmed 严格帧与 `synthetic_sequence_file` 绑定结构帧。`CatalogBuilderTests` 另含 `test_builds_orphan_and_xml_only_frames_with_nested_foreground`（b1/cleanup/unread 孤儿 PNG、`xml_only` 帧与祖先 `foreground.txt` 查找），`CatalogLoaderTests` 含 `test_rejects_invalid_source_dir`（`source_dir` 越界/绝对路径/缺失拒绝）。只有既有本机语料类使用缺语料或 catalog 不可用 skip（构建出 0 帧也 skip），新增序列与结构 catalog 检查自包含且不 skip。
- `jobs_fixtures.py`：识页与职位回放共用的 catalog 帧加载与 XML 读取；只读复用本机 catalog 与 XML 正文缓存，语料可忽略目录内容仍按只读处理。
- `test_page_replay.py`：识页断言——严格标签断言 `_classify_ui` 类别，`inferred`/`other` 只断言返回 `PageState`，`parse_failed` 加 BOSS 前台时断言 `ValueError`；`SyntheticPageStructureReplayTests`（6 方法，不 skip）用合成结构帧校验聊天裁切/空残片/内部裁切/重复平台 ID/缺失 bounds 解析与历史完整规则、通用覆盖字段不误判建议层、真正 `cl_match_sheet` 建议层与内嵌附件请求卡识别，以及显式只读转移下瞬态 unknown 进入目标聊天页。
- `test_jobs_replay.py`：职位列表结构（卡片数、字段存在性、身份三态）与详情非滚动解析路径。
- `conversation_fixtures.py`：会话与候选回放共用的帧加载；只读复用本机 catalog 与 XML 正文缓存，临时目录或会被改写的 catalog 不经过缓存。
- `test_conversations_replay.py`：会话列表行结构与未读三态、聊天 `_view_from_xml` 的方向/类型/顺序结构。
- `test_candidates_replay.py`：筛选面板、清理目标行与确认框结构（`CandidateReplayTests` 4 方法，缺失域以 `zero_strict_fixture` 或 `corpus_unavailable` skip 报告）；`DialogCandidateReplayTests` 2 方法（模块合计 6 方法）用自包含临时 catalog 的严格 dialog 合成帧校验候选 `candidate_id` 非空、四元 bounds、`ambiguous` 布尔及缺失/歧义/无候选/弹窗范围边界，不因缺本机语料 skip，本地严格 dialog 帧可用时同时断言。无本机语料的新 worktree 中其他 corpus 回放用例仍按设计 skip，合成 dialog 用例不 skip。
- `device.py`：实现全部 13 个 `Device` 成员的默认只读替身；8 个写方法默认抛 `replay_write_unsupported`（`effect_may_have_occurred=False`）。仅显式 `allow_virtual_transitions=True` 配合已校验序列时推进内存帧；未命中报 `replay_transition_missing`，不推进。额外 opt-in 的 `read_transitions`（来源帧→目标帧）只在成功返回来源帧 `dump_ui` XML 后推进一次并记入 `virtual_read_calls`；未配置来源不推进，来源/目标不在已校验序列或未显式启用虚拟模式时报 `sequence_read_transition_invalid`。不继承 `AndroidAdbDevice`、不起子进程、不联网。
- `test_device_replay.py`：既有真实帧读动作/写拒绝覆盖；`VirtualReplayDeviceTests` 的自包含合成回归覆盖八种默认拒绝/虚拟转移、新帧读取、失败不推进、分类签名、只读转移构造校验、调用记录与子进程/网络零派发；`SyntheticStructureReplayTests`（2 方法）用临时合成 catalog/序列验证带裁切/空残片聊天读取、多屏滚动重叠/缺口/无进展虚拟转移与写未命中不推进。
- `test_unread_graph_replay.py`：用临时 SQLite/checkpoint、显式合成 Profile/Settings、固定决策适配器和虚拟序列运行真实图。测试类继承 `ClockTestCase` 以确定性时钟替代单线程回放中的真实 sleep，并在每个测试退出后恢复；新建空临时业务库用 `initialized_db` 按当前 schema 模板初始化，保留真实事务与提交可见性；缺库/旧库/损坏库/迁移/已有库路径不在本类中。覆盖 target 与批量筛选/扫描/回复；批量回放包含单会话上限与同批两会话上限，后者用同名不同公司、不同入站/回复正文验证第二次列表读取后的身份区分和消息隔离；另覆盖三入口简历→微信→电话→回复的点击/确认和授权、五种顶部动作记录全 performed 时零帧零模型直达回复、顶部 unknown 续跑不重放、拒绝删除授权门、B4 performed/not_performed/unknown、身份歧义跳过及本地记录保留，以及普通聊天含通用 `tv_desc`/`tv_reason`/`btn_go`/`iv_close` 字段时仍只单次输入发送。所有写尝试须匹配完整虚拟调用序列，拦截并确认子进程/网络零调用。仅是合成离线预演，不代表真实发送或实机验收。

## 接口与约定

- `producer`：`b1_open | cleanup_delete | unread_visual`；`pair_status`：`paired | xml_only | png_only | parse_failed`；`page_type`：`messages | detail | chat | filter | dialog | other`；`label_confidence`：`inferred | llm_screened | confirmed`。
- 前台来源：cleanup 为 `<phase>-foreground.json`（含 `package/activity/page_kind`）；unread 为 `foreground.txt`（dumpsys 文本）；b1 无前台文件。
- 尺寸：仅 b1 的 `op-*-attemptN.json` 含 `screen_size`；cleanup/unread 无记录时按 `metadata_missing` 标不可回放。
- 不从不明确文件名推断配对，不猜尺寸，不把 `inferred` 当严格期望。
- 序列 JSON 只含 `version`、非空且不重复的有序 `frame_ids`、`transitions`；每条转移为 `from_frame`、`signature`、`to_frame`，来源与目标必须在序列内，同一来源及签名不可重复。序列顺序显式给定，不从文件名或 catalog `seq` 猜测；转移可返回任意已列帧，读取本身不推进，也不模拟等待/动画。仅合成的 `read_transitions` 例外：显式传入且成功返回来源帧 `dump_ui` XML 后按来源→目标推进一次，记入 `virtual_read_calls`，未配置来源不推进。
- `signature` 只含 `operation`、`target` 和可选 `parameter`，三者都受固定类别校验。点击/长按目标为屏幕九宫格（`top|middle|bottom` 与 `left|center|right` 拼接）；滑动以起点区域与主轴方向 `up|down|left|right|stationary` 匹配，斜向等距时取纵轴；无有效尺寸/坐标时返回 `replay_target_unavailable`。九宫格无法区分同区域内不同控件，这是机制骨架的明确限制。
- 启动为 `application`，准备/恢复/输入为 `keyboard`，输入参数只区分 `append|replace`，按键为 `system` + `BACK|HOME|ENTER`。不保存包名、输入正文、原始坐标、时长或输入法会话内容；不区分输入法实现或同一类别下的具体正文。`prepare_text_input` 返回纯合成 `InputMethodSession`，不表示真实输入法已切换。
- 使用方式：`sequence = load_sequence(path, run["frames"])` 后，`ReplayDevice(sequence.frames[sequence.frame_ids[0]], corpus_root, trace=trace, sequence=sequence, allow_virtual_transitions=True)`。`calls` 记录全部读取/写尝试名称，`virtual_calls` 只记录成功虚拟写的来源帧、分类签名和目标帧；未命中不产生成功记录；`virtual_read_calls` 只记录显式只读转移。纯合成 catalog 可用 `synthetic_catalog(root, [synthetic_frame(...)])` 生成，序列可用 `synthetic_sequence_file(...)` 写入。
- 未读图合成回放覆盖 target 单会话与批量筛选/扫描/回复，批量场景分别验证上限 1 和同批处理 2 条会话；两会话用同名不同公司及独立正文，检查列表重读后的身份区分与消息归属。列表/筛选/聊天帧仍由预设合成 XML 和九宫格虚拟转移表达，不能证明真实列表滚动、动画时序或实机身份读取；该结果不构成实机或真实发送/删除验收。

## 命令

- `python -m tests.replay.build_catalog`
- `python -m tests.replay.prescreen --limit 60`（离线预筛；先探测 1 帧，失败即停，不写标签）
- `python -m tests.replay.prescreen --write-audit-sheet <path>`（导出待审计清单，不调用模型）
- `python -m tests.replay.prescreen --promote-audited --sample-size N --errors M`（按 10% 且不少于 10 帧、错误率 ≤2% 的规则升格）
- `python scripts/replay_gate.py [--staged|--full]`（回放门禁；`--staged` 供 pre-commit 使用）
- `python scripts/install_git_hooks.py [--hooks-dir PATH|--uninstall]`（安装/移除本地 pre-commit 钩子）
- `python -m unittest tests.replay.test_catalog -v`
- `python -m unittest tests.replay.test_catalog.SequenceLoaderTests tests.replay.test_device_replay.VirtualReplayDeviceTests -v`（序列机制自包含合成检查；不因缺语料 skip，门禁也包含这两个类）
- `python -m unittest tests.replay.test_unread_graph_replay -v`（未读图 target 与批量合成预演；使用临时数据库与 checkpoint，不读取 `data/`）
- `python scripts/replay_gate.py`（包含未读图 target 与批量预演；无本机 catalog 时既有真实帧检查仍会 skip，新增场景不 skip）
- `python -m unittest discover -s tests -v`（根 discovery）

## 2026-12-11 阶段 0–1 实测（本机）

668 份 XML = 499 帧 + 169 未匹配（`no_producer_template` 112、`ambiguous_capture_stem` 53、`attempt_name_variant` 4）；解析失败 30（帧内 2、未匹配 28）；`paired` 497 / `parse_failed` 2；`page_type` messages 215 / other 284，chat/detail/dialog/filter 均为 0；前台覆盖 cleanup 431/431、unread 3/4、b1 0/64；尺寸可用仅 b1 64/64，其余 435 帧记 `metadata_missing`；`label_confidence` 全为 `inferred`，尚无 `confirmed` 或 `llm_screened`。

阶段 1 四域已实现：识页、职位列表/详情、会话列表/聊天正文、筛选/恢复/清理候选。根 discovery 537 tests 通过，5 项 `zero_strict_fixture` skip；列表解析覆盖 33 帧/122 卡片、详情非滚动 23 帧、cleanup 候选 215 帧，`parse_failed` 负例 2 帧通过。严格断言集为 0。

阶段 2 代码已实现但完成判据未满足：只读 `ReplayDevice` 通过写拒绝与零派发合同验证，读动作成功帧为 `inspect_page` 1、`read_job_list` 0（b1 缺前台）、`read_conversation_list` 1、`read_conversation` 0（无 chat 帧）、`capture_recovery_evidence` 1。根 discovery 548 tests 通过、6 项 skip。严格读动作帧仍为 0。

阶段 4 迁移（M4）：17 个既有 BOSS 测试方法改为读取 catalog 真实帧（消息列表行结构与未读三态、职位列表/详情字段、清理菜单与确认框四阶段、导航页面识别），仍由合成 fixture 覆盖的部分保留；根 discovery 555 tests 通过、5 项 skip。

视觉预筛（维护者已批准数据流）首批 60 次调用：58 成功、2 失败、格式拒绝 0；三方一致 29 帧（全为 messages），模型与"结构标签 + 分类器"不一致 29 帧。维护者抽检 10 帧（占自动通过数 34%，清单只含 fixture/类别/截图绝对路径）全部一致、0 错，按计划把这 29 帧升为 `llm_screened_audit_passed=True`。识页严格断言（`_classify_ui`）因此首次在真实帧上生效：29 帧全部判为消息列表。严格**读动作**帧仍为 0（这些帧缺 `screen_size`）。

预筛扩展到全部候选（2026-12-11）：新增"跳过已标注/已尝试帧"后分批跑完，候选从 403 清到 0；累计 214 帧三方一致升为 `llm_screened`（messages 213、other 1），抽检 19 帧（10% 且不少于 10）全部一致、0 错后标为审计通过；其余帧保持 inferred，其中 313 帧带 `prescreen_attempted` 标记（含不一致帧与模型失败帧，不再自动重测）。识页严格断言现在覆盖 214 帧真实页面，全部判为消息列表或未识别；根 discovery 567 tests、5 项 skip。仍无严格读动作帧。

**数据丢失事故（2026-12-11，已修复机制）**：随后一次 `build_catalog` 重建把上述 214 帧标签与审计标记冲回 inferred；模型判定结果没有单独存档，无法回填。已改为重建时按 `frame_id` 保留标签白名单字段（`carried_over_labels`），此后重建不再丢标签。当前 catalog 因该事故只有补录帧带标签。

P1 真机补录（2026-12-11，维护者授权）：真机 `47bc9173`（1080×2400）按阶段逐步点击取证，新增 run `p1-capture-20261211` 共 18 帧，全部配对并带现场 `wm size` 记录：消息列表 10、聊天 3、职位详情 1、覆盖层与列表返回 4（长按菜单、删除确认框、职位列表返回）。维护者分两批逐帧确认（12/12、6/6）后标为 `confirmed`。分类器对覆盖层只能判 `messages`/`unknown`，故菜单与确认框标签为 `other`；结构断言按 XML 结构选帧。**第五节阶段 2 完成判据达成**：五个读动作在严格帧上全部跑通——`inspect_page` 18/18、`read_job_list` 1/1、`read_conversation_list` 10/10、`read_conversation` 3/3、`capture_recovery_evidence` 18/18；结构断言覆盖筛选面板 2 帧、长按菜单 1 帧、删除确认框 1 帧。根 discovery 593 tests、1 项 skip（缺通用 `page_type=dialog` 严格帧）。

补录第二批同时暴露并修好一处分类缺陷：`page_kind` 的 `job_detail` 与 catalog 枚举 `detail` 不匹配，导致职位详情帧被判成 `other`；现已显式映射（`job_detail→detail`，其余显式值→`other`），重建后详情帧 65。重建也曾丢失 `llm_screened_classifier_input`，已加入标签保留白名单。

预筛全量重跑（2026-12-11，第二次）：候选扩展到全部页面类别，并为无前台文件的 b1 详情帧增加受控规则——用 BOSS 包名 + `activity=None` 参与三方一致，来源记 `package_only`；分层抽样覆盖全部页面类别。候选 496 逐批跑完至 0，三方一致 233 帧（messages 210、detail 22、other 1），维护者抽检 24 帧（10% 且不少于 10，含 3 帧 detail 与唯一的 other）全部一致、0 错后升为审计通过。当前标签分布：`confirmed 18 / llm_screened 233 / inferred 266`；严格帧合计 251（detail 23、messages 220、chat 3、other 5），其中 22 帧为 `package_only` 来源。根 discovery 606 tests、1 项 skip（缺通用 `page_type=dialog` 严格帧）。严格识页断言已支持 package_only：完整前台优先，缺失时用 BOSS 包名与 `activity=None`，两者都没有才报 `foreground_missing`。

## 已知限制

- 严格标签：当前 251 帧（`confirmed` 18 + 审计通过的 `llm_screened` 233），按页面类别为 messages 220、detail 23、chat 3、other 5；其中 22 帧为 `package_only`（b1 详情，无真实前台）。仍为 `inferred` 的 266 帧是预筛三方不一致或模型失败的帧。
- 前台证据分级：严格读动作只认帧内完整 `foreground`；`package_only` 只用于识页与标签候选，不代表有前台。
- 页面标签的固有局限：筛选面板、长按菜单、删除确认框是覆盖层，`_classify_ui` 只能给出 `messages`/`unknown`，`page_type` 不会出现 `filter`/`dialog`；相关严格断言按 XML 结构选帧。`page_kind` 与 catalog 枚举的映射为 `job_detail→detail`、`messages/chat/dialog` 直通、`jobs/home/login/unknown→other`，仅缺 `page_kind` 时才回退 XML 启发式。
- 预筛续批：已标注（`confirmed`/`llm_screened`）与已尝试（`prescreen_attempted`）的帧都会被排除，模型失败或格式拒绝的帧不自动重试；需要重试时手工删除该帧的 `prescreen_attempted` 字段。
- 169 份 XML 来自临时调试命名，不属于三类 producer 模板，只有计数不生成帧。
- 语料与 catalog 为 gitignored 本机数据；新 worktree 或新克隆没有 `data/` 时 corpus 相关测试只报 skip（合成 dialog、结构合成帧/catalog/序列与虚拟设备检查不依赖 `data/`，不 skip）；catalog 引用文件缺失、结构损坏或 `data/acceptance` 只有无法配对的散落 XML 时同样 skip，不报错；skip 不算覆盖通过。合成结构帧只能证明解析/分类与虚拟转移合同，不证明真实页面几何、动画、IME 或实机行为。
- 只能证明解析与只读分支对历史页面的回归能力；时序、动画、输入法与发送/删除副作用仍以实机为准。

## 同步维护要求

新增、删除或改名本目录文件时同步更新本文件、`tests/AGENTS.md` 与根 `AGENTS.md`；隐私与状态口径按 `docs/job-agent_回放语料库_实施计划.md` 第六、七节。
