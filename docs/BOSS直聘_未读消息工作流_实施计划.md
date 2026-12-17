# BOSS直聘未读消息工作流

## 定位与状态

本工作流从 BOSS 未读列表发现 HR 会话，采集当前可读聊天快照，按最新有效消息判断处理方式，并在授权范围内执行顶部动作或文本回复。未读只用于发现会话，不代表最新消息一定来自 HR；每次采集独立保存，不以采集次数产生新的发送资格。

当前持久化 LangGraph、未读 HR 语义适配、共享启动预检、筛选、会话采集、顶部三动作、回复、异常恢复及 CLI 已集成。离线专项和合成验证已通过；工作流整体尚未完成实机验收。2026-12-11 耗时拆解中的 A/B/C/D/E/G 优化已离线实施；性能并行方案阶段 E 的完整实机验收仍未执行，约 180 秒仍是目标而非实测保证。

## 现行合同

- 入口：`python -m cli workflow unread-messages --serial SERIAL [--db PATH] [--max-conversations N]`，stdout 为单行 JSON；未读启动前执行固定合成 LLM 预检。`--max-seconds 0` 表示无总时效（2026-12-16 用户确认未读最高优先级、不设时效；转为 `RunContext.max_seconds=None`，单次设备超时和恢复/滚动边界保留；负数仍 `max_seconds_invalid`）；`auto run` 调用未读和未读前只读 `inbox reconcile --all` 均固定传 0 且无子进程硬超时。`unread-reply --conversation <conversation_key|item_id>` 是单会话回复入口，当前视口没有 HR 文本入站时向上有界滚动到最近入站视口并以重算键为目标，不补读完整历史、不删除；顶部三动作按授权执行（默认开启）。
- 会话身份：公司与联系人；无公司时依次使用联系人与职位、联系人与列表预览 SHA-256；有公司时职位不参与身份。打开前以最新配对证据唯一定位，打开后核验目标身份。
- 每次采集保存独立聊天快照、可读消息及读取范围。尾部不完整、身份不确定或历史预算耗尽时保留已读证据并标记边界，不把不确定消息当成发送锚点。
- 回复以最新可确认 HR 入站为目标，发送前核对目标仍唯一且未被我方出站覆盖。发送全文核验后只点击一次；`unknown` 不重放。
- 顶部发简历、换微信、换电话按业务顺序执行；明确入口结构优先，歧义才视觉审核。动作需预留和核验；动作结果 `unknown` 不重放，记录待核对并跳过该会话剩余动作、继续本批扫描，后续批次遇未结 unknown 会在准入阶段暂停等待核对。动作授权由 CLI 的 `--authorize-*` 默认开启，逐项 `--no-authorize-*` 关闭。
- 同一设备动作串行；只读模型判断可并行，持久化与动作预留串行。XML、列表正文等大型证据不进入 LangGraph 检查点。
- 拒绝相关断点若已答复则标记 `superseded`；身份不可判定仍为 `not_performed`。回复后旧待办按入站新旧关系结案，不删除发现、消息或会话。
- 采集结果本身不可判断（如聊天仅有卡片/系统/我方出站、无 HR 文本入站的 `no_inbound_evidence`）时，保留该会话观察与部分快照，把 `unread_discovery` 记 `needs_review` 后返回消息列表继续扫描后续未读，不再整批 finalize（2026-12-15 用户确认）。该项改变原“不可判断即收尾”合同；`needs_review` 不阻塞后续批次，也不 supersede 观察。

## 限制与未完成事项

- 工作流整体未实机验收；离线测试与单项动作实测不能替代端到端验收。
- A/B/C/D/E/G 时延改动未实机复验，约 180 秒目标、忽略动作期间新消息的约 70 秒窗口，以及先记录固定确认句再补做动作可能造成事实措辞不符的风险，均未通过实机验证。
- 启动预检为合成探针；实际设备、真实模型和真实库路径仍需分别验收。
- 性能优化阶段 E 的完整实机验收未执行。

## 2026-12-13 顶部动作 settled 短路与 unknown 继续

- `records.latest_graph_action_states` 只读取同一会话各动作类型的最新、结构有效记录。`unread_resume`、`unread_wechat_entry`、`unread_wechat_confirm`、`unread_phone_entry`、`unread_phone_confirm` 五类均为 `performed` 时，已授权顶部动作的 `review_top_entries` 返回 `top_actions_settled=true`，不读取聊天帧、不调用模型、不写顶部审核缓存，直接路由到回复；`not_performed`、`unknown`、`reserved` 或缺记录时不短路，仍按授权状态走原联合审核和动作顺序。无顶部动作授权时不进入联合审核；终态/恢复状态优先于 settled 短路。
- 采集已完成且页面和身份仍可读、但采集审核无法确认时，保留 `pending` 观察和部分快照、先记审计再回列表继续；顶部三动作后的最终联合确认无法判读时也保留 pending 并回列表继续，两者都不重放动作。有效的顶部联合审核 hold 或其入口证据不再匹配时，跳过该会话剩余顶部动作、保留待核对并回列表继续；联合审核本身不可用、审核记录失败，或证据帧、页面、身份不可用时暂停。采集本身没有可判断 HR 文本入站时按 `needs_review` 保存观察与部分快照，同样继续后续未读。
- 拒绝删除结果为 `unknown` 时先保留 `unknown_delete` 待办，再只读回到消息列表核对页面、列表和筛选状态；三者均可确认才继续扫描，任一不可确认即暂停，绝不再次删除。

## 2026-12-15 简历点击后视觉复核

- 发简历点击后的结构结果优先使用顶部标签状态或明确“已发送/已查看”系统行。结构仍无法确认且页面为聊天时，才以点击前后配对帧执行一次 `after_click` 视觉审核；只有审核通过且观察为 `resume_check_appeared` 或 `resume_requesting` 才记录 `performed`。可操作、无变化、加载、失败或缺观察均保持 `unknown`，不据此推断对方收件，也不重放点击。
- 该规则已有合成回归，未完成真实工作流实机复验。

## 2026-12-17 未读列表截图解码

- `read_conversation_list` 默认保留 XML 与截图配对；PNG 头、尺寸、通道、交错和压缩长度先校验，像素行由 Pillow 延迟解码并缓存。没有唯一 badge overlay 时不触发像素解码；损坏、截断、不支持格式、非法过滤器或像素格式不符统一收敛为 `screenshot_invalid`，列表行身份和筛选解析仍按已有 XML 继续。
- 该改动仅离线合成验证，未改变未读工作流整体实机验收结论。

## 2026-12-13 目标视口上滑定位、决策视口去重与收尾收敛

- 目标模式（`unread-reply`）当前视口没有 HR 文本入站时，向上有界滚动到第一个含文本入站的视口即停（复用补读的 6 次/20 秒/90 秒预留常量），采集、`inbound_keys` 与 `target_message_key` 都以该视口重算，避免无平台 ID 的相对锚点键在回滚后漂移；预算/次数耗尽或明确顶部仍无入站报 `latest_inbound_unavailable` 暂停，不发送。
- 决策视口合并已存 `hr_messages` 与快照补入行时按消息键去重：同一键已出现在当前采集视口时不再追加，修复同一卡片曾按 `text` 入库、当前解析为 `card` 时同键两行导致 `decide_hr_intent` 返回 `input_invalid`。
- operation 非暂停收尾时把本 operation 残留的 pending `unread_discovery` 记为 `superseded`；unknown 观察保留待人工核对。已关闭 operation 无法再按旧检查点续接，遗留 pending 只会让后续每批都报 `unread_items_pending`。
- 离线：工作流专项 176 方法通过（新增/扩展目标键去重与收尾收敛断言）；全量检查见提交说明。
- 实机：目标会话（主体已脱敏）最新入站为附件简历请求，模型判定 `intent=interested`、`response_mode=none`（附件请求已由顶部动作处理），因此该会话没有发送文本；目标模式已完成上滑定位、目标键重算与模型决策。随后 `unread-messages --max-conversations 2` 实机处理 2 个新未读会话，`replies_sent=2`、顶部三动作各 2 次 performed、筛选恢复成功，结果 `partial` 仅因会话数上限。工作流整体仍未完成完整实机验收。

## 2026-12-17 会话间列表与聊天读取复用

真机日志显示每次会话收尾到下一次打开之间重复读取：返回列表后连续两次 `read_conversation_list`（一次无截图、一次带截图），`open_conversation` 内部再整页读列表，打开后立即再次 `read_conversation`。本次只减少“当前会话收尾 → 返回列表 → 选下一候选 → 打开下一会话”的重复设备读取，不改变授权、身份、页面/筛选、证据、恢复、unknown 不重放与检查点隐私合同。

- `return_list` 继续扫描时只读取一次带截图列表：以 `messages_listing_handle` 交给紧邻 `scan_list` 直接判定未读与候选，不再返回后连读两次；同时保留 `filter_listing_handle` 供筛选被清除时的 `apply_filter`/收尾 `restore_filter` 复用。达到 `max_conversations` 上限或路由将转向 `apply_filter` 时只读结构列表，不额外截图。
- `scan_list` 选中候选时把本屏已核对列表经 `candidate_listing_handle`（本进程随机短句柄，不写列表/XML/正文）交给 `open_capture`；`open_capture` 一次消费后经 `begin_capture_unread(..., listing=)` 透传 `BossActions.open_conversation(..., listing=)`。动作层仍先做前台包/Activity 新鲜度核对，通过才复用行位置跳过整页列表读取，失效则回退完整读取；无扫描能力改动动作层既有 `open_conversation` 实现（仅在 `actions/boss/actions.py` 薄 facade 透传 `listing` 参数）。
- `begin_capture_unread` 直接复用 `open_conversation` 返回且已核验聊天头身份的 `ConversationView`，跳过随即再读一次 `read_conversation`；非有效视口（旧替身/异常返回）仍回退既有 `_read_chat_without_identity_block`。身份不可读仍按原用户确认不追加拦截、身份不一致时 `open_conversation` 已先拒绝；DIALOG 恢复与读取失败处理保持原路径。
- 句柄缺失、类型不符、进程重启、目标模式（`target_conversation`）、`resume_pending`、未知或失败恢复均安全回退完整读取；打开后/暂停/切屏/收尾释放句柄，避免跨会话或跨滚动误用旧列表。列表/XML/聊天正文仍不入图状态或检查点。
- 离线验证：工作流专项 188 方法通过、`tests/replay/test_unread_graph_replay` 10 方法通过、全量 686 方法通过（48 既有缺语料 skip）；`git diff --check` 无输出。新增/更新断言覆盖返回后只读一次带截图列表、`open_conversation` 收到合法列表并跳过整页读取、句柄缺失/类型不符回退、打开视口复用与旧替身回退，以及 `conversation_limit`、`restore_filter`、`apply_filter` 行为不变。
- 实测预期与限制：按日志分段，预计每次会话间过渡减少约 10 秒级重复列表/聊天读取（非实测值，不宣称达成 180 秒目标）。本次未操作真实手机/ADB、正式业务库、真实 LLM 或网络，未实机复验；整批端到端与耗时待实机验收。

## 2026-12-17 失败自动输入草稿安全替换

- 背景（脱敏）：此前新职位批次固定招呼在 `input_text` 后发送前超时未点发送，输入框残留自动招呼草稿；后续未读流程打开同一会话时已有非空草稿，后续回复若走到发送会被 `draft_present` 拒绝。
- 修复：`records.known_auto_draft_hashes` 只读返回该会话可安全替换的旧自动草稿 SHA-256：关联职位的 `send_text` 决定为 `failed` 且 `action_taken=0`（含事后人工审计收敛、旧记录按 `hr_conversations.job_id` 兼容关联），或未读回复输入已尝试但该入站最新回复非 `performed`；`unknown` 与已成功回复不列入。回复节点、兼容未读回复入口与 Inbox 回复把哈希透传 `send_text(..., replace_verified_draft_sha256=...)`；动作层仅哈希匹配时清空重输（正文相同则按已核验草稿直接发送），其它已有草稿仍 `draft_present` 零触碰。业务库不返回正文、不改变图状态/检查点字段与发送核验/unknown 不重放合同。
- 验证：合成回归覆盖哈希关联与排除、动作层替换/拒绝和回复节点透传；仅离线验证，未实机复验。

## 2026-12-17 HR 事实引用校验失败单次重试

- 背景（脱敏）：实机续跑停在 `model_fact_reference_invalid`。只读复现确认是模型偶发混用不同画像事实的专有名词（例如引用一条事实却在草稿里写入另一条事实的项目/产品名），或未引用事实却写入画像中的名称；原校验正确拒绝，但未对事实校验失败做第二次模型调用，导致每次未读批次都可能被偶发草稿打断。
- 修复：`decide_hr_intent` 在事实引用校验（`used_fact_key_unknown`、`missing_fact_key_conflict`、`draft_fact_grounding`、`draft_transfer_framing`）首次失败时，把对应稳定检查码与纠正提示附加到系统指令后最多重算一次；第二次仍失败返回原 `model_fact_reference_invalid`。提示不含画像事实键、聊天正文或模型原文；数字/实体 grounding、事实键存在性、证据锚点、transfer 框架与既有后处理边界均不变；仍只使用同一模型和既有传输，不引入备用模型或设备副作用。schema 校验原有重试保持不变。
- 验证：合成回归扩展 `FactGroundingTests` 覆盖首次 grounding 失败后第二次合规输出被采用、第二次仍失败返回稳定错误码且仅两次调用，并断言重试请求包含纠正提示；离线测试通过。另以本机现有上下文直接调用真实模型复现到首次草稿混入未引用名称（`draft_fact_grounding`），同一逻辑重试一次后取得合规草稿；该复现只调用模型，未操作手机/ADB、未写正式库，未实机复验。

## 决策记录

- 未读仅是发现入口；回复资格由当前聊天的已保存历史和最新入站决定。
- `unknown` 表示副作用结果不确定，禁止自动重放。
- 设备读写串行，纯只读模型判断可并行；证据缓存失效时回到完整读取。

## 历史记录

逐字历史快照：[未读工作流历史记录](_archive/BOSS直聘_未读消息工作流_实施计划-history.md)。
