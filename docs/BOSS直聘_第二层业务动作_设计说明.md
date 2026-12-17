# BOSS直聘第二层业务动作设计说明

2026-12-17 失败自动输入草稿安全替换：实机新职位曾出现 `input_text` 已写入招呼但发送前核验超时，残留草稿卡在聊天输入框；后续未读流程打开同一会话时，已有草稿会触发 `draft_present`，导致后续回复无法发出。现 `send_text` 新增关键字 `replace_verified_draft_sha256: tuple[str, ...] = ()`（facade 同步透传）：只接受调用方经业务库证据核实、属于本系统此前自动输入且未发送的草稿 SHA-256 集合；输入框非空草稿的原文/去首尾空白哈希匹配时才允许清空重输（`input_text(replace_existing=True)`），正文与本次 `text` 完全相同时按已核验草稿直接发送；不匹配的任何既有草稿仍保持 `draft_present`、零准备/零点击/零输入。动作层不读业务库、不保存草稿正文，哈希不在 trace/stdout 输出；原文核验、单次发送、输入消费、新增出站、输入法恢复及 unknown 不重放合同不变。`workflows/boss/records.py::known_auto_draft_hashes` 只从“关联职位 send_text failed 且 action_taken=0（含事后人工审计）”或“未读回复输入已尝试但最新回复非 performed”提取哈希；新职位 send_text 决定新增保存 `conversation_key` 供后续关联（旧记录兼容按 `hr_conversations.job_id`）。新增合成回归覆盖允许哈希清空重输、错误哈希仍拒绝、业务库仅列失败草稿/排除 unknown 与已成功回复、未读节点把哈希交给动作层。仅离线验证，未实机。

2026-12-15 海外 HR 跨境简历同意框与点击后对勾：实机点「发简历」后弹出「确定与对方交换简历吗？」（正文说明 HR 在中国大陆以外地区使用平台、同意跨境隐私条款，按钮取消/确认），无 dialog 资源。原 `is_resume_confirmation` 只认「确定发送附件简历吗」，页面被判为 chat，发简历后状态 `unknown`，该会话后续微信/电话/回复按串行合同停止。经用户确认允许自动点「确认」：`is_resume_confirmation` 接受「确定发送附件简历吗」与「确定与对方交换简历吗？」两种唯一标题（仍要求 `ll_buttons`/唯一按钮），`confirm_chat_shortcut("resume")` 仍只点唯一「确认」一次并核对回车聊天。另一类会话发送成功后文字仍为「发简历」，只在入口图标出现青绿对勾；XML 不暴露角标，故点击后 XML 仍为 executable 时用一次只读 `unread_resume/after_click` 视觉审核，明确 `resume_check_appeared`/`resume_requesting` 才记 `performed` 并继续微信/电话，审核失败保留 unknown（用户确认允许）。新增合成回归覆盖跨境弹窗识别/唯一确认与 after_click 结论过滤；既有普通确认框、内嵌卡排除和 unknown 合同不变。实机待复验。

2026-12-14 简历发送后系统行识别：实机未读多次把「发简历」点击记成 unknown——点击后顶部标签仍为「发简历」，但会话列表预览已出现「您的附件简历 resume.zh 已发送给Boss」，说明简历实际已发送。原 `resume_already_sent` 只精确匹配「对方已同意…已发送给对方/附件简历已发送/对方已查看…」，不认这种发送成功行，导致误报 unknown 且 reconcile 误判 not_performed。现在额外接受以「您的附件简历」开头、含「已发送给Boss/已发送给对方」且不含「请求」的系统行；「附件简历请求已发送」仍不算。新增/扩展合成回归覆盖该正例与两种请求行反例；实机待 phone 重连后 reconcile 最新两条并复验。

2026-12-14 猎头会话公司身份修正：实机未读连续两次停在同一个猎头会话（主体已脱敏）——列表身份公司是代理方，聊天头副标题是纯角色、职位卡 `tv_company_name` 是客户公司；`_verify_chat_identity` 在副标题无公司时回退整页职位卡公司，把客户公司当作会话公司，与实际列表身份冲突并报 `identity_mismatch`（点击已发生、effect=true），重跑复用同一目标再次暂停。现区分副标题角色：猎头/人才经纪人/代理机构等代理角色下，职位卡公司是客户，不作会话公司，仅按联系人核对；直接雇主（HR/招聘者）仍保留职位卡公司回退，联系人冲突仍 `identity_mismatch`。新增 1 个合成回归方法覆盖代理角色通过、直接雇主公司冲突拒绝、代理角色联系人冲突拒绝；`tests.test_boss_messages` 96 方法通过。实机目标聊天 XML 离线复核通过；实机重跑结果见后续记录。

2026-12-12 无公司会话职位层身份：部分 HR 在消息列表与聊天页均无公司信息（副标题纯角色、无公司职位卡），预览哈希随新消息变化不能做稳定身份。`conversation_identity` 新增第二层“联系人+职位”（仅公司缺失时启用，有公司仍为公司+联系人且职位不参与），再缺职位才用联系人+预览哈希；会话键新增 `boss:jobcontact:`。`matches_conversation_ref` 对字段完整度不同的新旧引用保留联系人+预览精确回退，公司/职位任一冲突时不回退。合成回归更新 `ConversationKeyTests`、动作层身份匹配与清理身份用例；未操作手机、未迁移正式库，历史 `boss:message:`/`boss:observed:` 无公司行不在本次自动合并。

2026-12-12 聊天头身份容器限定：实机聊天页头部链路为 `tv_title→cl_title→title_view`，消息流职位卡也含同名 `tv_title`/`tv_sub_title`/`tv_company_name`；`_verify_chat_identity` 在缺少 `chat_header_*` 标记时回退整页，会受文档顺序影响。现将 `cl_title` 纳入头部容器标记，联系人/公司优先限定在标题容器；补合成回归覆盖“职位卡排在头部之前”和“用职位卡字段冒充身份被拒”。实机抽样会话联系人/公司均匹配；本次修改的实机复验见取证记录。

2026-12-13 B2 继续沟通确认框识别与异步复查：新职位实机批次点击“继续沟通”后，客户端先切到旧会话、再异步弹出“您与该Boss已沟通过，是否就新职位…继续沟通？”确认框；该提示没有 `dialog` 资源，原页面识别按 ChatRoomActivity 归为 CHAT，随后 `send_text` 找不到输入框并以 `message_input_unavailable` 暂停（零输入、零发送）。现按 `cl_container`+唯一 `tv_title=温馨提示`+`tv_content` 含继续沟通+`ll_buttons` 唯一取消/沟通按钮识别为 DIALOG（内嵌卡片子树仍排除），并在 `start_conversation` 收尾前对有已沟通会话做一次 0.8 秒有界复查，异步弹框只在唯一明确时点击确认一次。合成回归：新增继续沟通弹窗正例/内嵌卡片与重复按钮反例，以及“先聊天后弹框”的晚弹框序列；`tests.test_boss_messages` 98 方法、`tests.test_boss_navigation` 53 方法通过。实机该确认框由动作层识别，但本轮批次已因原缺口暂停并保留待核对职位，未重放。

2026-12-13 实机顶部入口与身份补正：聊天头只显示联系人、无公司时 `require_all` 不再报 `identity_unavailable`；真实工具栏容器含图标和文字，标签中心/容器中心点击均未生效，入口图标中心可打开确认框。已用图标中心完成简历、微信、电话三项请求，顶部三项均为 `requested/请求中`；未发送文本回复。`tap_chat_shortcut` 现优先点图标中心，图标不可用才用标签/容器中心；合成回归覆盖图标/标签/容器三级选择。

2026-12-07 B2 会话联系人缺失修正：`start_conversation` 不再只依赖列表 `ref.recruiter`，而是使用 `_restore_detail_identity` 返回的已核验详情字段补齐联系人/职位/公司；聊天页显示联系人时须与详情招聘者一致，不同报 `identity_mismatch`（effect=true）；聊天页和详情都没有联系人时，在返回前报 `identity_unavailable`（effect=true），不得返回无联系人成功对象让 `save_conversation_start` 事后失败。`records.save_conversation_start` 的 `conversation_contact_unavailable` 保留为持久化安全网；沟通点击后的身份错误仍由工作流记为 unknown、暂停且不重放，历史 unknown 决定不清除。合成回归新增 3 方法覆盖详情兜底、无联系人拒绝和聊天联系人冲突；`tests.test_boss_messages` 40 方法、全量 220 tests 通过；本轮未操作手机、未连接真实库。

2026-12-07 人才经纪人角色与客户公司标签身份修正：列表 `tv_employer=姓名 · 人才经纪人` 与详情 `tv_boss_name=姓名` 视为同一招聘者，角色词表增加“人才经纪人”；列表 `tv_company_name` 与详情 `tv_com_name` 共用客户公司规范化，只剥离明确的 `客户公司：`/`客户公司:` 标签。详情缺少 `tv_com_name` 时，`tv_boss_title` 前段仅在角色不是代理机构/人才经纪人/猎头时作为公司回退，中介方不冒充客户公司；滚动后保留已核验品牌的分支要求初始公司非空，避免覆盖滚动后读到的客户公司。B2 `start_conversation` 继续复用 B1 的 `_restore_detail_identity`、`_detail_values` 与 `_identity_match`，聊天副标题解析同样排除代理机构/人才经纪人，因此沟通前与 B1 共用身份语义。真不同客户公司/不同联系人仍分别返回 `identity_mismatch`，不按实例姓名或代理机构放宽。合成回归 `tests.test_boss_jobs` 20 方法、`tests.test_boss_messages` 37 方法及全量 217 tests 通过；本轮未操作手机或读取真实文件。

2026-12-07 B1 open_job 点击定位与同次点击取证最小修正：综合列表存在独立公司控件时，以该点击区域完整位于列表视口内作为可点击条件；整卡被视口边缘截断但公司区域完整可见时直接点击，不再为整卡边界触发多余滚动。无独立点击区域仍按整卡可见性。点击前始终按最新 XML 唯一身份重定位；身份不唯一、目标消失或详情标题/公司/招聘者不一致仍分别报 `target_ambiguous`/`job_not_visible`/`identity_mismatch` 等，保留原停止与可能副作用合同。新增可选 `evidence_dir`，按操作 ID 和点击次数保存点击前列表截图/XML、卡片与目标矩形、实际点击点、点击后详情截图/XML 及标注 HTML，仅本机诊断；默认不启用、不改变业务判定。新职位批次对无副作用的 `job_not_visible` 只在本批次跳过该职位 ID 并重读列表继续。离线 `tests.test_boss_jobs` 17 方法、正式 CLI 到 `open_job` 的端到端取证 1 方法与整合本地 main 后全量 212 测试通过，临时批次恢复 1 方法通过；本轮未操作手机，未验证真实设备上的身份冲突根因，配对实机证据见实施计划。

2026-12-05 20:58移除mServedView硬等待，B2最新XML输入框点击后等800ms广播、全文核验，空占位最多再等400ms输入一次，发送只一次。实机job3续接sent1，后续job4/job5各sent1并返回列表成功，本轮固定招呼新增outbound共3，IME均restored、LLM0；job6打开详情timeout/导航unknown立即停止，未沟通发送。续跑visible/opened/saved=4/2/3、contacts/greetings=2/2、skipped_completed/reconciliation=3/0，正式库合计3/5/3/4→6/9/5/9、verified固定招呼总5、unknown消息0、今日completed5、integrity ok。最终新职位列表GeekInteractAllActivity，证据data/acceptance/20261205-205855-resume-job3-87aed6与20261205-210003-manual-batch-bb68bf；183既有及6临时方法通过，整体批次未通过，保留现场不重试。

2026-12-05 20:50聊天角色副标题最小修正：公司·角色剥离明确角色，纯角色不作公司，用职位卡tv_company_name补证；真实不同公司仍拒绝。当前job3联系人/公司/职位实机核验通过，续发首次固定招呼在输入连接就绪轮询阶段timeout，返回not_performed，尚未广播输入、发送控件点击0、新固定招呼outbound0，IME restored，立即停止未处理job4及后续。正式库jobs/discoveries/conversations/messages=3/5/2/3→3/5/3/4（新增消息为已发生的平台默认招呼观察），job3沟通已审计记performed、未job_completed、仍needs_reconciliation；最终ChatRoomActivity，证据data/acceptance/20261205-205050-resume-job3-0e184a。183既有测试及2临时方法通过，完整批次仍未通过。

2026-12-05 20:35返回导航修正复验：open_messages从旧聊天返回成功，trace共3次BACK；进入新职位列表后job1 completed跳过，job2不在已读视口、未操作。job3打开保存后start_conversation返回unknown/identity_mismatch并立即停止，未输入、未点发送、固定招呼新增outbound0、LLM0；最终ChatRoomActivity截图可见新发起沟通及平台默认招呼已送达，存在沟通副作用，不能以程序contacts_started=0冒称未沟通。visible/opened/saved=3/1/1、confirmed contacts/greetings=0/0、skipped_completed/reconciliation=1/0，正式库2/3/2/3→3/5/2/3，job3保留needs_reconciliation；证据data/acceptance/20261205-203518-manual-batch-28ba24。183既有及18临时方法通过；发送后return_to分支本轮未测，完整批次未通过。

返回导航改为每次按前重读前台/XML、按后短等2秒核验，整个open_messages/return_to返回链共用最多4次BACK；无页面变化才补按，目标到达立即停止。聊天→详情→列表逐页核验，目标jobs却落到messages等错误页面报navigation_wrong_page/unknown，次数耗尽navigation_not_confirmed/unknown；不根据ADB返回码认成功，不猜头部坐标，不重放沟通/发送。离线新增4方法覆盖丢首BACK、始终无变化、错误落地和多阶段共享次数，实机结果见新职位批次实施计划最新节。

2026-12-05通知间歇丢击修正：open_jobs在仍为消息页时最多3次通知点击，每次从最新XML重新核对唯一系统通知与标题坐标；首击后立即重读，未离页短等2秒再读，离页后进入既有5读/12秒落地核验且不再点旧通知。三次仍消息则notification_stale/unknown；该重试不适用于沟通或发送。新增临时回归覆盖首击丢失后通知下移、第二击成功，三次无变化停止，以及离页不再点通知；既有来源拒绝保持，实机结果见新职位批次实施计划最新节。

2026-12-05 17:38只读复验：通知进入综合列表后显式点唯一新职位tab，核验可见卡片后记NEW_NOTICE；综合列表返回消息按Activity逐页BACK核验。详情核验兼容公司简称/客户公司前缀；仅同一非空JD与不同来源字段证明品牌/工商差异时保留已核验品牌，不推导法人别名。实机通知导航成功，3职位打开、独立库详情保存、返回各3，最终jobs/new_notice；沟通、发送、业务LLM均0，整体工作流未测。6临时方法13场景和181既有测试通过，证据data/acceptance/20261205-173542-readonly-b95187；详细限制与失败历史见新职位批次实施计划“通知来源与详情身份字段修正”。

2026-12-05 后续坐标校准：此前“点击标题”仅为源码意图和XML推导，实际派发记录证明真实外层clickable行使内部目标未生效，派发整行中心 (540,695)。当前按后代 `cl_card_container/boss_job_card_view` 结构，从最新 XML 取公司矩形，参考 `enroll.open_item_step` company_bounds；实际已派发 (234,636)，但详情仍未打开。临时同点60ms输入通道也未打开，不加入生产自动降级。三次均为只读导航、各自独立留证，未沟通发送；完整结果见实施计划“公司区域与实际派发坐标校准”节。

上述当前结构修正的实机复验：列表读取 4 张可见卡、独立验收库存 1 条发现成功；首卡标题点击一次后 90 秒未打开详情，timeout/unknown 后保留列表现场。详情保存与返回未测，程序入口导航未测，沟通发送未执行；不得声称 B0/B1 整体通过。证据见新职位批次实施计划“手动列表现场校准”节。

2026-12-05 当前真机结构补充：`GeekInteractAllActivity` 标题“综合推荐”不代表普通推荐来源；`tv_tab_name` 不暴露选中状态时自动来源保持未知，仅继承此前已核验来源。当前手动到达的新职位标签由截图视觉核验，程序通知入口仍未验证。B1 支持 `recycler_view/cl_card_container/boss_job_card_view` 非 clickable 卡片，点击标题矩形并保留整卡可见性校验，避免移除按钮；临时回归完成，实机读取/打开/保存/返回待本次复验。

> 用途：依据参考项目的静态调研，将 BOSS 手机操作拆成可组合、可单独实机验证的业务动作，供用户审核后实施。本文不实现固定工作流，不复制旧项目的门禁和调度体系。

- 日期：2026-12-05；当前状态：B0导航、B1职位读取、B2沟通发送、B3会话读取及新职位批次有离线实现；本任务代码/临时检查完成，未实机验证；B4删除动作（`delete_conversation` + 第一层 `long_press`）已于 2026-12-08 离线实现，未实机删除验证，只读 dry-run 工作流仍保留。
- 需求：采集新 JD、发送消息、处理未读、自动回复、清理消息。
- 第一层依赖：`actions/device/`，接口说明见[设备原语模块指南](../actions/device/AGENTS.md)。D0–D3接口已在本集成分支，D3/D4及新增结果仍待最终统一审核。
- 本轮只读研究公开源码与目录说明，未读取参考项目 config、数据库、聊天、截图、个人事实和凭据；未操作手机。

## 1 调研结论与证据

参考根目录：本机旧项目工作树（不随仓库发布）。下列路径相对该目录；行号为本次读取版本，仅证明代码所采用的处理方式，不证明当前 BOSS 版本和本机现场仍相同。

| 观察 | 源码依据 | 新设计应保留的业务含义 |
|---|---|---|
| “新职位”有不止一个入口，通知点击也可能失效 | `scripts/jobs/batch.py:224–343`：消息列表“发布了新职位”、推荐页“新职位”Tab、加载与失效通知分支 | 指定入口并返回实际到达位置，不静默把普通推荐当作新职位 |
| 职位列表与详情字段不同，详情可能截断 | `scripts/jobs/enroll.py:107–142,188–263` | 摘要与JD详情分开，保留缺失字段与采集完整度 |
| 进入沟通不是简单发送文本 | `scripts/jobs/enroll.py:566–623,643–717`：立即/继续沟通、同HR新职位二次确认 | 开启沟通与文本发送分成两个动作，分别核验平台自动招呼 |
| 未读有筛选、数字与像素信号，系统通知不一定是HR | `scripts/core/message_list.py:146–174,297–347` | 未读真假未知分开，系统行分类，不能用角标消失证明业务已处理 |
| 当前屏聊天不能代表全部历史，消息有文本、卡片和方向 | `scripts/hr/chat.py:260–351,665–678` | 保留消息类型、方向及可见范围；不只提取最后一段文本 |
| 输入法切换会失焦；输入成功与发送成功不同 | `scripts/hr/actions.py:693–842` | 输入后核对全文，发送前重核目标，发送后寻找新增我方消息证据 |
| 删除包含行定位、菜单、点名确认及后验核对 | `scripts/hr/cleanup.py:369–466,635–728` | 删除动作与清理规则分开，当前视口行消失不单独证明删除成功 |
| 旧项目采用七天清理与拒绝例外 | `AGENTS.md:154–172`、`scripts/hr/cleanup.py:25,171–226` | 这是旧业务策略，不是本项目默认值；需要用户重新选择 |
| 旧工程还包含租约、Dispatch、审批、审计和固定轮次 | `scripts/AGENTS.md:44–58` | 不迁入第二层动作；仅复用现场经验，不依赖旧库或CLI |

尤其不直接采纳旧项目“删除后对方回复必定重现”等平台假设；实际效果需当前版本验证，文档不能把旧规则当平台保证。

## 2 边界：业务动作不是完整工作流

```mermaid
flowchart TD
    U[用户通过 Codex/OpenCode 定义 Python 工作流] --> B[BOSS业务动作]
    U --> D[外部决策：JD筛选/回复/清理规则]
    U --> R[最小本机记录：新旧判断/处理历史]
    B --> I[第一层设备接口]
    I --> P[Android BOSS]
    B -.同一trace.-> L[动作及设备调用日志]
```

- 第二层负责“到哪里、读什么、如何操作、怎么证明结果”，不内置先投递再回复或未读抢占的固定顺序。
- 自动回复=读取上下文→用户选择的决策函数生成回复→发送动作，不把LLM调用塞进发送函数。
- “新JD”先区分平台标为新发布与本机从未采集，两者不同。平台入口由动作提供；是否已采集由工作流依据本机历史判断。
- 清理候选资格属于工作流策略；动作只删除调用方明确指定的一个会话，不隐含七天、黑名单或未读保护政策。
- 后续猎聘复用设备接口及数据语义，不要求强行实现与BOSS完全相同的页面动作。本次不建设通用平台Protocol。

## 3 最小模块

建议实施时采用 `actions/boss/`，按需要逐个创建，不预建空文件：

| 文件 | 职责 |
|---|---|
| `actions.py` | 当前 `BossActions` 薄 facade、共享业务 trace 与超时入口；集成端单独维护 |
| `types.py` | `PageState`、`BossActionError`、来源/目标枚举及B1/B3共用的泛型 `ListPage[T]` |
| `navigation.py` | B0当前页识别、进入BOSS、消息/职位入口及新职位通知探测、明确返回目标 |
| `jobs.py` | B1职位列表/详情读取与身份核验 |
| `messages.py` | B2沟通入口、文本发送与结果核验；B3会话列表和当前聊天视口读取 |
| `cleanup.py` | B4单会话手机端删除与结果核验（2026-12-08 离线实现，未实机删除验证） |

对外可以提供绑定 `device` 的 `BossActions` 薄入口，不建动作注册器、插件或工作流解释器。每个动作共享一次运行trace，嵌套设备调用关联动作operation ID；不重复实现ADB。界面选择器是实现内部细节，不作为用户工作流参数。

## 4 通用调用合同

下表签名省略实例 `self`，均支持 `timeout_s`，具体时长由当前实机耗时确定，不照搬旧阈值。动作内部共享总预算，页面加载可在剩余预算内重读；发送、沟通确认和删除不因结果未知自动重试。

数据读取与导航返回具名类型，执行前失败使用 `BossActionError(reason, page, trace_id, operation_id, effect_may_have_occurred)`；底层设备异常保留原关联。已发起但业务结果不明的动作保留可能副作用，不伪装成未执行。

当前 `BossActions(device)` facade 暴露B0导航、B1职位读取、B2的 `start_conversation/send_text` 和B3会话读取动作；均由调用方传 `timeout_s`，内部模块helper通过 `deadline` 与 `operation_id` 共用预算并关联trace。职位和会话读取共享 `actions.boss.types.ListPage[T]`。

每个动作返回或可关联：实际页面、采集范围/实际结果、trace及operation ID。不要求所有类型套统一JSON信封，也不预建持久事件系统。

### 4.1 页面与对象

| 类型 | 最小字段及语义 |
|---|---|
| `PageState` | kind：主页/职位列表/职位详情/会话列表/聊天/弹窗/登录/未知；当前弹窗事实，不仅返回应用包名 |
| `JobRef` | platform=boss、可获得的稳定ID、title/company/recruiter、来源及定位线索；bounds仅当次定位，不当跨运行ID |
| `JobSummary` | ref、薪资/地点/经验学历等实际可见字段，缺失为None |
| `JobDetail` | ref、描述、要求、当前沟通按钮状态、已采字段/缺字段、是否展开/滚动及完整度依据 |
| `ConversationRef` | 稳定ID（如有）、联系人/公司/职位证据和定位线索；同一HR可能关联多个职位，不按职位名强行分成两个聊天 |
| `ConversationSummary` | ref、预览、原时间文案、可解析时间或范围、未读yes/no/unknown及 XML 依据、计数（如可得）、类型HR/系统/未知及分类依据、行定位依据 |
| `Message` | 可获得的ID、方向inbound/outbound/system/unknown、类型text/card/image/voice/unknown、内容或类型摘要、原时间与顺序 |
| `ListPage[T]` | items、当前视口标识、顶部/底部证据、是否变化、原始 `ui_xml` 与成功配对的截图字节；未遍历不声称全量，无变化也不等同到尾；证据字段 `compare=False`/`repr=False`，不进入相等性和日志 |
| `ConversationView` | ref、messages、读取范围、最新尾部是否可见、缺失/截断说明、用于回复的上下文引用 |
| `ActionResult` | status=performed/not_performed/unknown、实际效果、原因与证据引用、是否留下输入草稿或中间弹窗 |
| `ClickableCandidate` | 一次 UI 采集内可见、启用、`clickable=true` 且有有效边界的候选；`candidate_id` 只由当前 XML 身份（资源 ID，缺失时类名）与边界确定性派生，不透明、同次采集唯一、同节点重读可复现，并须满足 `UiCandidateId`（1–32、`^[a-z][a-z0-9_]*$`）；label 仅在子树只有一个可见文本时给出，同身份同边界重叠节点合并为 `ambiguous=True` 且不猜标签 |
| `RecoveryEvidence` | 一次动作内配对的新鲜 `PageState`、原始 XML、PNG 截图字节与有限 `ClickableCandidate` 元组；XML/图片只随结果返回，不写入 trace |
| `DialogAcknowledgmentResult` | 按候选 ID 确认“知道了/我知道了”弹窗后重读到的实际 `PageState` 及所用候选 ID |

无稳定ID时只提供可复核身份，重复或不完整时报告定位歧义；标题+公司不能自动证明永久唯一。内容哈希不等于消息ID，相同文字重复入站需保留次数与顺序，不能合成同一消息。

## 5 导航动作

| 接口 | 起点与内部步骤 | 完成依据/输出 |
|---|---|---|
| `inspect_page()` | 读前台、UI，必要时截图；不导航 | PageState，未知保持未知 |
| `enter_app()` | 任意前台→必要时启动BOSS→重读；已在BOSS不无故重启 | 到达的PageState，不承诺首页；登录/弹窗作为现场结果 |
| `open_messages()` | 外部前台仅启动一次BOSS并重读；已识别主页/列表按当前唯一消息Tab导航，聊天/详情按当前状态有界返回→重读 | 明确消息列表或确认空列表；主页入口歧义、登录/弹窗/未知BOSS页停止，不猜测；BACK一次不等于到达 |
| `open_jobs(source)` | 从真实新职位通知进入，或在已识别的新职位列表继续；推荐入口保持独立 | 列表及实际来源；无通知时在消息页返回 `no_notification` 标记，不改走推荐 |
| `return_to(target)` | target仅当前已实现的jobs/messages；根据当前页返回并核验 | 到达指定列表及当前视口，不承诺恢复原滚动位置 |

自动关闭弹窗只支持实机明确识别且语义确定的关闭动作，不随意点击“同意/允许”。未知弹窗返回现场；不把这个边界扩成额外用户审批体系。进入登录页时不读凭据或自动填写账号。

## 6 采集新 JD 与开启沟通

| 接口 | 操作内容 | 完成依据与现实分支 |
|---|---|---|
| `read_job_list()` | 读取当前可见职位卡片及可点击范围 | 返回ListPage；骨架加载、空列表和读取失败分开 |
| `scroll_jobs(direction)` | 在职位容器内滚动，再读列表 | 返回新ListPage；重叠项保留可去重依据，不能靠下标连续定位 |
| `open_job(ref)` | 按最新 XML 重定位唯一身份→点击公司区域或整卡→读详情核对 | 返回JobDetail或身份不符；招聘者“姓名 · 人才经纪人”与详情姓名归一，详情“客户公司：”标签剥离且代理机构标题不冒充公司；公司点击区域完整可见即可点，整卡截断但无独立点击区域时先滚动，不用旧坐标点；可选 `evidence_dir` 保存同次点击前后证据 |
| `read_job_detail()` | 读当前详情、必要时展开/滚动、合并重叠段 | 返回已采文本及完整度；不能保证全文时明确partial，不以按钮存在证明完整JD |
| `start_conversation(ref)` | 当前详情重核职位→立即/继续沟通→识别同HR新职位确认→核验聊天目标 | 返回ConversationRef、ActionResult及观察到的平台自动招呼/职位卡；列表缺字段时以已核验详情招聘者/职位/公司补齐联系人，聊天联系人须一致，均缺失则 `identity_unavailable` 不返回无联系人成功对象；进入已有聊天不等于新发消息 |

开启沟通可能自动发送平台招呼，属于外部副作用。没有用户文本参数，不偷偷附加固定话术或简历。`performed` 需明确表示“打开既有会话”还是“新建沟通/关联新职位”，不能统一当投递成功；同HR第二职位的自动招呼行为必须单独实测。

职位详情出现「该职位已关闭」或「停止招聘」时，B1 仍只读取并返回详情证据，不单独产出 `job_closed` 动作状态。新职位工作流在详情沟通入口缺失时先查当前 XML 的这两种明确文案，命中则记为跳过且不开始沟通；未命中才保留视觉审核回退，审核不明确仍按原合同暂停（`7c505bc`，工作流合成回归，批次未重跑）。这条规则属于工作流判定，不表示 `open_job` 或 `read_job_detail` 自身已分类职位状态。

“采集”的公开动作返回数据，不强制创建数据库。工作流使用最小本机记录保存JD原文及采集来源/时间、历史身份，决定何为“新”；本机保留内容与日志摘要分开，不将真实JD/聊天混入公共测试夹具。

## 7 未读、聊天和文本发送

| 接口 | 操作内容 | 输出与依据 |
|---|---|---|
| `set_conversation_filter(mode)` | mode=all/unread/read；打开筛选面板，核对状态项 selected，点击确定后用结果页 `tv_filter=取消筛选` 核验实际应用 | 返回带实际筛选状态与来源的 `ListPage`；人工录像离线回放完成，当前设备实机验收仍待执行 |
| `read_conversation_list(*, include_screenshot=True)` | 默认配对读取列表 XML 与截图；`include_screenshot=False` 时跳过截图、未读视觉证据降级为 `screenshot_skipped`；仅从 RecyclerView 内结构化会话行提取联系人、角标、预览、时间，不从筛选条件推导逐行未读或 HR 意图 | ListPage；会话行返回 `unread_evidence`、`kind_evidence`、`row_evidence` 与筛选来源，系统“新职位”通知不混成HR消息；`ui_xml` 保留原始 XML，截图仅在与 XML 根尺寸配对成功时附带；PNG 头/chunk 与解压长度先校验，像素由 Pillow 在首次需要角标像素时惰性解码；检测到的损坏/截断/不支持格式或惰性解码的过滤器、像素格式/尺寸异常归并为 `screenshot_invalid`，该行未读保持 unknown；无唯一 badge overlay 时不触发像素解码；`parse_conversation_list(page, xml, *, screenshot=None, screenshot_issue=None, filter_source=None)` 可从已取得证据重建同一视口，不访问设备 |
| `scroll_conversations(direction, *, swipe_count=1)` | 列表滚动并重读，按行内容签名核验变化；`swipe_count` 为 1–4 有界批量手势，连续执行后只读一个最终视口，非法次数零手势拒绝 | 新ListPage；返回 `changed`、可唯一核对的 `overlap_refs`/`overlap_complete` 和明确 XML 边界。无变化不自动等于列表到底，当前视口不声称全量；批量手势供快速归位最旧端，不得无界逐屏滚动 |
| `open_conversation(ref, *, listing=None)` | 重定位列表行→打开→核对聊天身份；传入 `listing` 时仅当前台仍为 BOSS 包、Activity 与列表相同且列表页为 MESSAGES 才复用行身份/bounds，否则回退完整列表读取；点击后有界读取，若两次均仍为原 Activity 的 MESSAGES，才重读列表、唯一重定位并最多补点一次，补点后按同样规则复读 | ConversationView；点击总数最多 2，若最终未确认 CHAT 返回 `navigation_not_confirmed` 且可能已有副作用，不重放未知/已变化页面；打开可能消耗未读角标，此副作用必须记录 |
| `read_conversation()` | 只读当前消息视口，区分方向/文本/卡片 | ConversationView，不伪称全历史或最新尾部 |
| `scroll_conversation(direction)` | 滚动聊天历史并重读，保留消息重叠依据 | 新ConversationView；拼接及取多少历史由工作流选择 |
| `send_text(ref, text, *, keyboard_package, verify_identity=True, replace_verified_draft_sha256=())` | 默认核对可见聊天联系人/公司；调用方显式传 `verify_identity=False` 时跳过展示身份核对；保留陌生草稿→准备输入法→输入并核对全文→点击一次→只读核验新增我方消息→恢复输入法；已核实未发送草稿 SHA-256 仅由调用方传入 | `SendTextResult` 分别报告发送、准备和恢复状态；同文历史不作为本轮发送证据；仅当现有草稿原文或去首尾空白后的 SHA-256 命中传入集合时，允许清空后重输，若与本次正文完全相同则按已核验草稿直接发送；其它初始现有草稿保持 `draft_present` 并在准备输入法之前零触碰。哈希需为小写 64 位十六进制，否则抛出 `ValueError`；动作不读业务库、不输出哈希或正文到 trace/stdout |

消息动作不替用户决定回复内容。发送前已有非本轮输入草稿时报告 `draft_present` 并保留，不自动清空用户草稿；工作流可明确决定处理方式，初版不另增草稿管理平台。

`replace_verified_draft_sha256` 是上述草稿保护的有证据例外：调用方负责依据业务库确认该哈希对应本系统此前自动输入且未发送的文本，动作层只校验哈希格式并与当前编辑框文本（原文及去首尾空白版本）比对。只有精确命中才使用 `replace_existing=True` 清空重输；哈希不匹配或来源未核实的草稿仍走 `draft_present`，不触碰输入框。业务库查证和哈希来源不属于 B2 动作。

输入法准备/恢复经第一层 `prepare_text_input/restore_text_input` 公共接口完成；会话保存原默认输入法和本次临时启用状态。BOSS动作不拼接ADB命令。发送结果、输入法准备与恢复结果分别报告。

发送核验比较前后我方消息序列、文本及发送状态；输入框变空不是充分证据，已有同文不能当新发。出现失败标记不能算送达；界面仅能证明本机显示已发送时，不宣称HR收到或阅读。点击后断连或无法唯一辨认新增消息返回unknown，后续只定向核对，不自动重发。

未读发现先保留待处理对象，再打开会话；回复是否已完成依据本机处理记录与手机证据，而不是角标。重新运行需找回“已打开但未处理”的对象，避免因角标消失漏消息；最小记录即可，不引入租约/Dispatch。

未读的 `True`/`False` 只来自明确行级未读/计数属性、语义明确的未读资源，或截图中与该行 `badge_view` 右上角小子控件边界配对的红色角标证据；任意数字、空白 badge、头像颜色和未标注行都不能证明未读/已读。缺图、像素区域裁切/错位、XML不完整或截图/视口尺寸不一致时保持 `None`。属性、计数和截图证据相互矛盾时也返回 `None`。`unread_evidence` 标出证据来源/冲突/无可见标记；`kind_evidence` 与 `row_evidence` 分别说明 HR/系统分类和行容器、稳定 ID、边界框等定位依据。`unread` 是页面事实，不代表 HR 意图。

会话列表滚动使用 `ListPage` 既有进展及边界字段：`changed` 比较内容签名而忽略仅坐标位移，`overlap_refs` 仅用两视口唯一稳定 ID 或完整身份字段匹配。`overlap_complete` 描述当前两屏身份可核对程度，不是全列表完成标记；`bottom_reached` 只在当前 XML 有明确行外边界标记时为真，无进展本身保持边界未知。2026-12-09 起 `scroll_conversations` 支持 `swipe_count`（默认 1，只接受 1–4 整数）：多次同向手势后只读取最终视口，changed/overlap 按调用前视口与最终视口计算；清理批次以每批 4 次 `down` 归位显式底部标记（约 30 天可见边界）再单遍向新删除。未实机校准前不读取或推断红色像素阈值。

2026-12-08 我方已读证据观察（离线回放用户指定的清理日期观察证据对，未实机复验）：当前 BOSS 版本的消息列表行结构为 `conversation_row > badge_view`（空 FrameLayout，恰好覆盖头像区域）+ 并列的 `iv_avatar`，行内没有可校准的右上角小角标子控件（无 `badge_overlay`/`unread_badge` 节点），行也不暴露 `unread` 等行级属性；`[已读]`/`[送达]`/`[新招呼]` 位于 `iv_msg_status`，是“我方发出的消息被对方送达/读取”的回执，不是“我方已读”，不得据此判我方已读。部分头像本身为明显红色（整头像高饱和红像素约 4.3k–5.5k），像素红色不具区分度；消息 tab 的未读数也不在 XML 文本中。离线回放结果：8 条 HR 行完整且时间均落在同一月日，全部因缺少可靠无未读证据保持 `unread=unknown`（`unread_evidence=badge_subcontrol_unavailable`），另 1 条系统订阅行为 `unsupported_kind`，清理候选 `eligible=0`。结论：本材料只能证明“缺少可读角标”，不能证明“我方已读”，按上文合同保持 unknown、不判读、不删除。可在正式“已读”筛选中建立的可靠合同：由 `set_conversation_filter("read")` 正式应用并用结果页 `tv_filter=取消筛选` 核验后，把整个筛选结果集视为“我方已读集合”（列表级合同，不逐行改写 `unread`）；该合同属于筛选/工作流层，需在筛选工作完成后单独实现与实机验收，不在逐行 `read_conversation_list` 内从筛选条件反推逐行未读。

## 8 清理消息：候选选择与删除动作分开

本设计暂将“清理消息”解释为**删除手机端会话**，不是撤回某一条消息，也不删除本机采集/处理历史。此解释及具体规则待用户审核。

当前已实现的是**只读 dry-run 子集**，尚无删除动作：

- 配置键 `MESSAGE_CLEANUP_DAYS`（默认 `7`，正整数，严格按 `Asia/Shanghai` 的 N 个 24 小时计截止）。
- 纯函数实现位于 `workflows/boss/message_cleanup.py`：`parse_conversation_time`（保守时间上界）、`cleanup_cutoff`、`is_cleanup_eligible`、`cleanup_identity`（稳定 ID 优先，否则类型/联系人/公司/职位完整组合）、`classify_cleanup_candidate`（候选优先级）。
- `run_message_cleanup(actions, *, deletion_days, dry_run=True, operation_id, timeout_s, now=None)` 只复用 B3 `open_messages` / `read_conversation_list` / `scroll_conversations` 做分页、跨屏去重和候选分类，输出脱敏计数；`deleted` 与 `unknown` 固定为 0，`not_performed` 等于 `eligible`。不删除、不写数据库、不保存证据、不切换或恢复筛选。
- 非 dry-run 在任何设备动作前返回 `reason=deletion_not_calibrated`。
- CLI `python -m cli workflow cleanup --serial SERIAL --dry-run` 输出单行脱敏 JSON；B3 列表时间文本已识别 `星期X`，但显示原文仍由纯函数转换为保守上界，不伪造成已确认 `datetime`。
- 2026-12-09 起正式删除批次 `run_message_cleanup_delete`（见消息清理实施计划 2.4f）不再应用“已读”筛选：先清除运行前已激活筛选并核验未筛选，再批量归位最旧端、单遍向较新方向删除；超期 HR 不论 unread 标志都可删，候选资格仍在工作流层判定，B4 动作本身不变。

| 接口 | 操作内容 | 结果 |
|---|---|---|
| `delete_conversation(ref)` | 回到消息列表→重新定位目标→长按行→菜单点“删除消息”→核对“温馨提示”确认框目标→确认一次→核对删除结果 | `DeleteConversationResult`；不按旧列表行号或仅联系人同名定位 |

### 8.1 B4 删除动作（2026-12-08 离线实现，未实机删除验证）

已按 2026-12-07 实机校准事实实现 `actions/boss/cleanup.py::delete_conversation` 和第一层 `long_press` 原语。校准事实：会话行长按约 850ms 弹出行内浮层，选项依次为“置顶消息”“删除消息”，浮层不显示身份；点“删除消息”出现“温馨提示”对话框，正文“确认删除与 <联系人> 的聊天吗？”，按钮“取消”“删除”；点取消可无损回退（列表像素与选择前一致）。2026-12-09 实机删除首条候选时，长按正确命中目标行、浮层高亮正确，但旧几何把内缩选项并集当外框而误报 `menu_identity_mismatch`。随后按“根节点 bounds 即外框”修正后重测仍返回同一错误：真实 Android hierarchy 是 `<hierarchy rotation=...>` 包装节点本身没有 `bounds`，弹出层外框落在首个 `FrameLayout` 子节点，故读 `root.attrib["bounds"]` 恒为 `None`。本轮改为在两菜单项的共同祖先里取离 hierarchy 最近且带有效 bounds 的节点作为外框；该实机重测仍为 0 删除，证据仅留本机，不提交截图/XML/真实身份，真实删除整体仍未实机验收。2026-12-09 进一步定位到后续 gate：长按后 `menu-foreground.json` 与长按前同包同 Activity（`.module.main.activity.MainActivity`），但 `menu-ui.xml` 只含弹出层、通用 `_classify_ui` 返回 `UNKNOWN`，旧的“必须是 `MESSAGES`”前置检查在几何验证前就拒绝，丢弃了可信浮层几何。现在把顺序改为“解析唯一菜单项 → surface 几何验证 → 最终页类型 gate”，并仅对同包同 Activity 的 overlay-only `UNKNOWN` 局部放行；其他页不放宽，仍未实机删除验证。

2026-12-09 正式实机 `message-cleanup-a69ce52c0d9d4bc18f4680317b6bd005` 已成功应用“已读”筛选、命中唯一菜单并打开 BOSS 确认框，但该确认框不含资源/class 含 `dialog` 的节点，通用 `_classify_ui` 仍判 `UNKNOWN`；B4 旧逻辑只接受 `PageKind.DIALOG`，因此返回 `confirmation_unavailable`、确认点击 0、删除 0，筛选恢复也 failed。本轮只在 B4 内新增严格识别的专有确认结构解析，不修改通用 `navigation._classify_ui`：唯一 `cl_container` 子树内必须含唯一 `tv_title=温馨提示`、唯一 `tv_content` 全文严格匹配 `确认删除与 <联系人> 的聊天吗？`（`fullmatch`，非子串）且归一后精确等于目标联系人、唯一 `ll_buttons` 内恰好一个可点击“取消”和一个可点击“删除”，标题/正文/按钮栏共同落在 `cl_container` 有限尺寸外框内（不能铺满整屏），且整棵容器内没有按钮栏外的额外取消/删除候选。`_dialog_verdict` 仍优先走标准 `navigation.dialog_roots`，无标准弹窗时才回退专有结构；`delete_conversation` 确认阶段仅当 `PageKind.UNKNOWN` 且前后 package 与 activity 完全相同、专有解析 `ok` 时才点击唯一删除，其余 UNKNOWN/其他 kind/前后台变化都零点击，结果保持 `not_performed`。该专有结构只是 B4 局部兼容分类器，通用把此类页面判为 UNKNOWN 的合同不变；本轮无真实设备/DB/LLM 操作，筛选恢复失败仍为 known follow-up。

**目标**：在消息列表按调用方给定的一个 `ConversationRef` 删除手机端会话，删除不可逆，因此必须唯一目标、单击一次、可证明成功或返回 unknown。

**允许**：
- 只删除调用方明确指定的一个会话，身份来自 `ConversationRef`（公司+联系人；无公司时依次联系人+职位、联系人+列表预览 SHA-256）。
- 当前页必须是消息列表；目标必须能在最新 XML 中唯一重定位。长按后浮层独占使通用 `_classify_ui` 返回 `UNKNOWN` 时，只有先在同一份最新浮层 XML 内验证唯一可点击“置顶消息/删除消息”且 surface 几何绑定到长按前行、再满足同一非空 `package` 与同一非空 `activity` 均与长按前完全一致，才局部放行该 overlay-only 页；其他 kind 或前台不同一律 `menu_identity_mismatch` 零点放弃。此处不修改通用页面 classifier。
- 确认阶段标准 `PageKind.DIALOG` 仍按原流程；BOSS 专有删除确认框不含 `dialog` 资源/class，通用判 `UNKNOWN`，B4 局部兼容解析仅在**同包同 Activity（均非空、与动作前完全一致）**、且严格命中“唯一 `cl_container` + 唯一 `tv_title=温馨提示` + 唯一 `tv_content` 全文严格匹配 `确认删除与 <目标联系人> 的聊天吗？` + 唯一 `ll_buttons` 内唯一可点击“取消/删除” + 共同落在有限尺寸 `cl_container` 外框内”时，才点击唯一删除按钮。这是 B4-local compatibility classifier，不把全局 `UNKNOWN` 改成 `DIALOG`；通用页面识别合同不变。

**禁止**：
- 不按旧列表行号或仅联系人同名定位；目标缺失、多匹配或身份歧义一律零点击放弃。
- 浮层缺删除项/多项/位置不符、确认框标题或正文不符、点名联系人与目标不符、取消/删除按钮缺失或重复、专有结构不唯一/按钮越出按钮栏/外框铺满整屏、前后 package 或 activity 变化，一律零点放弃（不点“取消”，保留现场）。
- 任一步无法唯一确认、超时、断连或页面无法解释 → unknown；绝不自动重试或第二次点击。

**已知限制**：
- `long_press` 用同点 `input swipe` 实现，属系统输入层原语；其自身尚未在本轮实机复验，仅依赖既有校准事实（约 850ms 出行内浮层）。
- 浮层不显示身份，只能以“新鲜 XML 中目标行仍唯一存在 + 删除项锚定该行”把浮层绑定到本次目标；若平台改为全屏菜单或改变删除项位置，需要重新校准。2026-12-09 实机校准进一步限定：真实 hierarchy 根节点 `<hierarchy rotation=...>` 没有 `bounds`，弹出层外框在首个 `FrameLayout` 子节点（实机例 `[540,825][955,1101]`，其内还有同 bounds 的重复 `FrameLayout`、`ll_list`、`cl_item` 及内缩 `tv_text`）。因此外框取“两菜单项共同祖先里离 hierarchy 最近且带有效 bounds 的节点”，不读根 `bounds`、不用两内缩菜单项并集；要求该外框完整包含两菜单项、宽度严格小于目标行宽（排除全屏容器）、长按点 x 落在外框内，且外框与长按前行矩形同水平带/纵向相交或邻近不超过一行高。最浅共同祖先是全屏容器、存在多义候选或共同祖先均无 bounds 时判 `menu_identity_mismatch` 零点击，不猜测。实机长按命中目标行 `[0,615][1080,825]`、press_x=540，选项 `cl_item` 左边界 557；唯一菜单项/唯一目标/邻接/确认核验合同不变。2026-12-09 补充：实机 `menu-ui.xml` 只剩弹出层节点、通用识别得 `UNKNOWN`，因此最终页类型 gate 在唯一菜单项与 surface 几何验证之后：`MESSAGES` 放行，`UNKNOWN` 仅当同包同 Activity（均非空、与长按前完全一致）放行；这只是 B4 overlay-only 菜单的局部例外，通用 `_classify_ui` 仍把此类页面判为 `UNKNOWN`。非 BOSS 前台时 `_read_page` 不返回 XML，收敛为 `page_unreadable`→`menu_close_unconfirmed`，不按 BACK、不点击。
- 删除后核验要求目标相邻会话至少一个仍在，能在过滤器/滚动导致暂时不可见时区分“目标消失”与“整列表变化”，但无法区分“目标与所有邻居同时被外部改动”。
- 每次点击后只重读一次，不做等待轮询；页面切换慢导致单次重读仍停在旧页时会保守返回 unknown（可能已生效），不重试。
- 候选资格（天数、未读/拒绝例外、是否包含未读）属于工作流策略，不在动作内判定；该动作未接入 workflows/cli/database。

**返回结构**：
```python
@dataclass(frozen=True)
class DeleteConversationResult:
    status: str            # deleted | not_performed | unknown
    reason: str | None
    target_key: str | None # 不可逆会话键，不含联系人文案
    page_before: PageState | None
    page_after: PageState | None
    before: RecoveryEvidence | None       # 动作前截图+XML+前台
    menu: RecoveryEvidence | None         # 长按后浮层证据
    confirmation: RecoveryEvidence | None  # “温馨提示”确认框证据
    after: RecoveryEvidence | None         # 删除后列表证据
    confirm_clicks: int                    # 0 或 1
    effect_may_have_occurred: bool         # 仅确认点击后未证明成功时为真
```

**facade 签名**：
```python
def delete_conversation(
    self,
    ref: ConversationRef,
    *,
    timeout_s: float,
    before: ListPage[ConversationSummary] | None = None,
) -> DeleteConversationResult:
    """按唯一身份长按并删除一个会话，确认一次后核验结果或返回未知。

    before 为调用方刚消费的列表视口；可用时用一次前台守卫替代阶段 1 的重复
    整页读取与截图，缺失或不可用时回退完整读取。
    """
```

**验证方式**：
- 离线：`tests/test_boss_cleanup.py` 覆盖唯一目标成功、目标缺失、重复身份、身份字段不足、浮层缺删除项/多项、确认框标题/正文/联系人/取消按钮/重复删除按钮不符、删除后目标仍在、删除后页面跳变、删除后重读失败、邻居锚点缺失，并断言零点击与 `confirm_clicks≤1`、不重试。浮层 fixture 采用真实层级：`<hierarchy>` 无 bounds、首个 `FrameLayout` 带外框、内嵌重复 `FrameLayout`/`ll_list`/`cl_item` 与内缩 `tv_text`，并断言删除项点击中心来自 `cl_item`；几何失败用例覆盖横向偏离、纵向过远、外框本身全屏、全屏 `FrameLayout` 祖先、菜单项越出外框、共同祖先全部缺 bounds，六者均零点击 + 一次 BACK + 不执行确认。2026-12-09 overlay-only UNKNOWN 回归：只含弹出层节点（无列表行/筛选）的实机形状 XML 经通用 classifier 判 `UNKNOWN`，在同包同 Activity、唯一 pin/delete 且 surface 几何通过时仍进入同联系人确认框并成功删除（断言 `result.menu.page.kind == UNKNOWN`）；Activity 不一致 `menu_identity_mismatch` 零点 + 一次 BACK，前台包不同 `menu_close_unconfirmed` 且不 BACK，UNKNOWN 下几何横向偏离/纵向过远/缺删除项/多项删除分别 `menu_identity_mismatch`/`menu_unavailable`/`menu_ambiguous` 零点 + 一次 BACK。
- 实机：尚未执行；需用户指定可删除目标并在授权下逐批实测长按/菜单/确认/删除后验。

2026-12-09 BOSS 专有删除确认框回归（`tests.test_boss_cleanup` 24→31 方法）：新增 fixture 把真实确认框改成 hierarchy 包装 → FrameLayout/LinearLayout/`cl_container` → `tv_title`/RecyclerView 包裹的 `tv_content`/`btn_container_view` › `ll_buttons` › 取消/删除按钮，并断言通用 `_classify_ui` 判 `UNKNOWN`；正例在浮层独占 UNKNOWN 后开确认框、同包同 Activity、精确联系人“张三”且唯一按钮时只点唯一删除（点击中心落在 `ll_buttons` 内删除按钮），后续目标消失+邻居保留 → `deleted`、`confirm_clicks=1`、`result.confirmation.page.kind == UNKNOWN`、不 BACK。负例覆盖：正文点名李四/张三丰/两条拼接（`contact_mismatch`/`body_missing`）、重复 title/重复 content/重复取消/重复删除/删除按钮在按钮栏外（`title_missing`/`body_missing`/`buttons_mismatch`）、`cl_container` 铺满整屏（`confirmation_identity_mismatch`）、Activity 改变（`confirmation_unavailable`）、包改变（`page_unreadable`）均 0 次确认点击且不删除；无 `cl_container`/`ll_buttons` 的通用 UNKNOWN 页 `confirmation_unavailable` 零点，防止把页面散落“删除”文案当弹窗。既有标准 `PageKind.DIALOG` fixture 路径继续通过（`test_standard_dialog_still_present_alongside_proprietary_path` 断言 `confirmation.page.kind == DIALOG`）。

2026-12-10 B4 `before` 复用合同：`delete_conversation` 新增可选关键字 `before: ListPage[ConversationSummary] | None`。当 `before.page` 是 `MESSAGES` 且 `ui_xml` 非空时，动作只调用一次 `get_foreground_app`，要求 `package == boss_package` 且 `activity == before.page.activity`，不符按 `not_performed/unsupported_page` 零点返回；通过后以 `before` 的 XML/截图作为动作前证据，跳过阶段 1 的 `_read_page` 与 `_capture`。`before` 缺失、页面类型不符或 XML 为空时保持原完整读取，不抛错；阶段 2–5 的重定位、长按、确认、删除后核验、点击次数与 unknown 合同不变。`BossActions` 另增加单实例屏幕尺寸缓存，`_tap_node`/`_long_press` 首次读取后复用；缓存不跨实例，不处理旋转，旋转后只会因越界报 `target_out_of_bounds` 零点失败。离线 `tests.test_boss_cleanup` 为 36 方法、全量 436 项通过；未实机。

参考工程使用列表行长按/菜单删除；本项目现已补第一层 `long_press(x, y, duration_ms)`，业务层不再自行拼 ADB 或把隐含零距离滑动当未声明接口。

删除后需重新识别列表、排除过滤/滚动变化导致的“暂时不可见”，核验目标确已删除；不能确认则 unknown，不连续盲删下条。保留本机历史，不承诺对方回复后必然重现。

工作流可从列表事实与本机记录选择候选：例如超过用户指定天数、明确拒绝、用户指定会话。旧项目“七天+拒绝例外”“满七天未读也删”等均不自动启用；本项目不自行添加相反的未读禁删门禁，具体选择由用户制定清理策略。

B4 删除动作（第 8.1 节，`delete_conversation` + 第一层 `long_press`）已于 2026-12-08 离线实现，覆盖菜单/确认框校准与删除后核验；尚未实机删除验证。只读 dry-run 的完整合同与当前观察见 `docs/BOSS直聘_消息清理工作流_实施计划.md`。

## 9 供 Codex/OpenCode 组合的方式

每个动作提供函数签名、前置页、输出、副作用、完成依据、已测版本及最小调用示例。Agent写普通Python组合，不先建设YAML解释器、可视化编辑器或固定轮次。

三类工作流只作组合示意，不是冻结执行顺序：

```text
新JD：进入BOSS → 指定新职位来源 → 逐屏读列表 → 按历史判断新旧
      → 打开新职位 → 采集JD → 用户决策 → 开启沟通 → 按需发送文本

回复：进入消息列表 → 未读筛选/遍历 → 先记待处理对象 → 打开读取
      → 补足上下文 → 用户选定模型/Agent生成回复 → send_text

清理：遍历列表 → 用户清理规则选择候选 → delete_conversation
```

自动回复的模型入口、个人事实、口吻及联系方式披露由用户工作流配置；不复制旧45意图、分档阈值、逐条oracle和生产provider配置。生成失败只影响该次决策，不能用固定占位话术悄悄替代。

最小处理记录需能区分：JD首次/重复发现、待处理会话/入站上下文、动作已完成/未完成/未知、删除记录。只有真实实现需要时再确定存储格式，避免用临时内存去重却声称支持跨运行防重复。

### 9.1 可组合工作流目录

以下是基于动作合同可设计的组合，不是已实现工作流，也不表示第二层动作已通过实机验收。用户可让Codex/OpenCode用普通Python创建或调整顺序、参数和决策函数，无需先建设工作流引擎。

| 工作流 | 动作组合与处理步骤 | 用户可定义的内容 |
|---|---|---|
| W1 新JD采集 | enter_app → open_jobs(source) → read_job_list → 按本机历史判断新旧 → open_job/read_job_detail → 保存 → return_to(jobs) → scroll_jobs继续 | 来源、数量、筛选条件、采集字段、是否接受partial；区分平台新发布与本机首次采集 |
| W2 JD筛选与主动沟通 | W1读取详情 → 用户规则/模型评估 → 不符合则记录跳过 → 符合则start_conversation → 核对平台自动招呼 → 按需send_text → 保存实际结果 | 岗位条件、个人事实、招呼与补充文本、采集/评估后是否执行沟通；进入会话不等于投递成功 |
| W3 未读消息采集 | open_messages → set_conversation_filter(unread) → read_conversation_list → 区分HR/系统/未知 → 先记待处理对象 → open_conversation/read_conversation → 保存上下文 → 返回并继续 | 读取数量与上下文范围、是否补读历史；不发送，打开消耗角标后仍能从记录找回 |
| W4 未读自动回复 | W3 → 必要时scroll_conversation补上下文 → 决策函数生成回复 → send_text(reply_to=上下文引用) → 核对结果并记录；context_changed则重读重新判断 | 回复范围、语气、可用事实、何时留给本人处理、决策入口；不静默用固定模板替代生成失败 |
| W5 指定会话跟进 | open_messages → 逐屏读取并定位指定ref → open_conversation/read_conversation → 判断跟进必要性 → send_text或跳过 → 保存 | 指定对象、跟进条件和文本；适合已读未回复、处理失败后核对，不依赖未读角标 |
| W6 会话清理 | open_messages → 明确筛选范围 → read_conversation_list/scroll_conversations → 用户规则选择候选 → delete_conversation逐条执行并核验 → 保留本机历史 | 时间、拒绝状态、指定对象、是否包含未读；可只输出候选不删除，不沿用旧七天默认 |
| W7 新职位通知处理 | open_messages → 识别系统新职位通知 → open_jobs(new_notice) → 采集JD与去重 → 按需组合W2 | 处理哪些通知、采集还是沟通；入口跳转与已读影响仍需当前版本实测 |
| W8 综合求职 | 按用户选定顺序组合W1–W7，例如未读回复→新JD采集及沟通→核对不明结果→清理→汇总 | 顺序、每段范围、发送/清理策略；示例不是内置固定轮次，不自动增加抢占、定时或并发 |

列表读取只返回当前视口，不承诺一次拿到所有职位或会话。W1/W3/W5/W6的跨屏遍历必须使用实际滚动、身份重叠和边界证据；找不到目标或未证明到底时报告未找到/未遍历完成，不能当作不存在或全量已处理。跨会话导航后需重新应用并核对期望筛选，不能依赖上一次界面状态。

### 9.2 组合所需的最小配套与验证

- **本机记录**：支撑新旧判断、待处理恢复与跨运行防重复；与原始内容保存、删除手机会话分开，unknown不能变成可直接重发。
- **用户规则与决策函数**：负责职位筛选、回复内容与清理资格；模型不是业务动作内部依赖，当前Agent和指定模型调用两种方式均不在本文冻结。
- **运行上下文**：传递绑定设备、参数、步骤结果与trace，形成运行→工作流步骤→业务动作→设备调用的关联。最小Python上下文即可，不建新的调度平台。
- **每条工作流交付**：可运行Python、目标/参数/副作用说明、实际运行命令、实机业务结果、trace及未测项。失败后先观察当前现场，不从头盲目重放外部动作。
- **建议落地顺序**：先W1只采集并输出，再W2；未读读取W3通过后增加W4；清理候选与删除W6独立验证，最后按需要组合W8。W5/W7在对应动作具备后加入，不作为所有工作流开工前置。

本目录不是新增业务需求的自动授权：全文采集、稳定身份、生成回复、发送证明及删除后验仍须按第10节实机验证，未验证处明确标注，不用工作流组合掩盖动作缺口。

## 10 分批实机验证建议

| 批次 | 交付与真实验证 |
|---|---|
| B0 导航 | 从其他应用、BOSS列表/详情分别进入；验证目标页、返回、登录/弹窗现象 |
| B1 JD | 分别验证新职位入口与普通推荐区别，采3条不同详情，至少一条展开/滚动；重开与跨屏重复、字段缺失不误标新 |
| B2 沟通与发送 | 一条新沟通及已有沟通分支；核对平台自动招呼；发送用户认可文本，验证输入法恢复、同文历史、重复运行和不明结果 |
| B3 未读与回复 | 真实数字/红点未读、系统通知、同文入站、上下文新增；实测打开消耗角标后记录仍可恢复；完成一条实际自动回复 |
| B4 清理 | 用户指定可删除目标，实测菜单/长按、点名与删除后验；同名目标、过滤变化不能误删；本机历史保持 |

先确认目标和动作合同，再实施每批最小路径；自动检查以实机遇到的问题补回归，不用mock当完成。真实发送和删除对象需纳入用户明确的工作流范围，不因为本次文档调研获得执行许可。连续测试或逐批审核按用户届时指令，不再发明额外审批系统。

## 11 待用户审核的决策

本节保留 2026-12-05 初始方案的决策问题；后续已有动作实现、工作流策略或验收状态以文档前部当前合同及各自实施计划为准。本节不构成手机执行授权或完整工作流验收结论。

1. **新JD含义**：平台“新职位”、本机首次发现，还是两者都采？入口是否允许工作流明确选择推荐/搜索等其他来源？
2. **顶部入口**：B2/B3 已有独立的发简历、换微信、换电话单次点击及真实确认/取消动作；它们不等同于文本发送、对方接受或联系方式交换完成，调用范围与是否执行仍由相应工作流和用户授权决定。
3. **自动回复方式**：由当前Codex/OpenCode在运行中决策，还是普通Python工作流调用选定模型？动作接口不绑定两者之一。
4. **清理含义和策略**：是否删除手机会话？根据哪些条件选择，可否清理未读，以及天数与拒绝例外均由用户决定，不继承旧默认。
5. **优先级**：建议先B0/B1验证采集，再B2文本发送，然后B3回复、B4清理；若未读回复更紧急可调整，接口不固定顺序。

2026-12-05本任务实现后，B0导航、B1职位读取、B2沟通发送、B3会话读取及BOSS新职位批次均有代码和离线检查，尚未实机验证；B3自动回复未实现，B4仅实现只读 dry-run（无删除动作）。不得据离线检查认定实机通过；当前合同及限制见第15节。本任务未创建通用工作流引擎或新业务数据库，未修改参考项目。

## 12 当前手机与历史日志交叉审核（2026-12-04）

### 12.1 当前手机观察

已通过第一层接口实际启动BOSS：启动后恢复为聊天Activity，而非首页；未取得启动前该会话的未读基线，不能保证启动未影响已读状态。BACK后到消息列表。消息筛选实际有全部/未读/已读三项，未读结果中出现“发布了新职位”通知；已恢复全部筛选。职位页本次出现推荐/附近，未见独立新职位Tab；当前视口4张职位卡片，实际打开2条详情并返回，其中1条做短滚动，但没有证明JD全文完整。

本次没有开启沟通、发送、删除或主动打开会话，不构成这些能力的当前版本通过。应用版本未取得、稳定对象ID和列表边界未验证。最终停在职位推荐列表；已停止手机调用。

本机详细报告与证据：`data/evidence/boss-audit-2026-12-04/review-report.md`（相对本机工作树，Git 忽略）及同目录 manifest。原始UI/PNG仅在本机，不提交内容。

据此修订接口语义：

- `enter_app` 必须记录恢复页面及可能的已读副作用，不保证首页。
- `open_jobs(new_notice)` 需记录通知类型及潜在已读影响；new_tab未找到时返回入口未验证/不可用，不降级为推荐后仍称新职位。
- `set_conversation_filter` 的mode扩为all/unread/read；返回实际选中态，不将未读筛选行默认归为HR。
- `read_job_detail` 输出采集范围和完整度依据；本次只支持“采到文本”，不能标完整JD通过。

### 12.2 历史日志的核对方式

经用户授权，只读参考项目 `data/operations.log`，先核对 `scripts/core/operation_log.py:17–50` 的元数据字段与 `scripts/core/obs.py:120–150` 的脱敏归档方式，再仅输出动作/阶段/状态/关联ID；未输出旧日志可能包含的title、company、message、evidence等原文字段，未读取业务数据库、凭据或模型配置。本轮没有手机调用，不重新发送或删除。

逐行解析发现3条不可解析记录，跳过并保留这一完整性限制；不将缺行视为动作未执行。老日志同时存在event和type两类事件，关联时分别识别，不能只读取event漏掉事务阶段。

| 动作 | 核对到的历史证据 | 可以支持与不能支持的结论 |
|---|---|---|
| 文本发送 | `2026-12-01T08:08:09.396+00:00` observation `f946a1d71f7843afb509beb3b7625435`，action=send_text、business_action=reply、effect=effective；对应 `screenshots/2026-12-01/transaction-1a69282c/01-send_text-effects.jsonl` 及同前缀before/after XML均存在，指纹不同、节点结构变化，文字为摘要 | 有历史执行及前后归档证据，支持“先输入核对再发送后观察”的分解；归档正文已哈希，无法独立证明精确发送文本、接收人、方向或HR送达，不将effective标签直接当独立成功证明 |
| 单会话删除 | transaction `bfe0c5f4d53540ff8027403e9531d8d9`，日志403024/403033/403042/403051行依次为candidate_verified、delete_menu_verified、delete_confirmation_verified、delete_verified；403052–403053结束记录completed。时间为2026-11-30T12:21:42–55 UTC | 同一事务存在候选→菜单→确认→后验的完整事件链，不能仅依据结束completed。仍为程序自述，本轮未独立检查删除前后目标身份/列表原始证据，不证明当前版本菜单相同或删除后回复必重现 |
| 开启沟通 | 历史出现continue_tap_start、continue_chat_confirmed、continue_unconfirmed及后续resource_share_sent | 支持区分点击、确认进入聊天、后续发送及未确认分支；本轮未将各类事件跨对象拼接为一条成功链，不能证明每次进入均自动发送招呼 |
| JD采集 | capture_saved、partial_detail_kept、incomplete_job_kept_and_skipped等事件存在 | 支持完整度与采集成功分开，不能把保存成功等同全文完整；无需读取真实JD原文验证此设计边界 |
| 未读处理 | unread_filter_applied、unread_chat_opened、unread_filter_failed/entry_absent等事件存在 | 支持筛选失效与已打开仍待处理等分支；不证明未读全量无遗漏或已打开即已回复 |
| 输入法恢复 | 存在input_method_restore_failed历史事件 | 发送结果与输入法恢复结果必须分别报告，不能恢复失败后重复发送，也不能隐藏环境未恢复 |

`changed_at_target` 不是第二份独立证据：`obs.py:53–61` 允许调用方expected=true时直接赋该值，发送代码 `hr/actions.py:815–823` 则以相同文本节点数量增加判断效果。因此新增我方文本、方向、目标和状态核对仍需保留，不能用“页面变了”替代。历史截图目录名或operation日志也没有可靠应用版本标识，不能推断与当前手机同版本。

### 12.3 审核结论

设计方向可保留：读取与执行分开、开启沟通与发送分开、清理规则与单条删除分开。历史执行元数据补足了发送/删除动作步骤的依据，**没有把它们升级为本项目已经实现或当前版本实机通过**。

实施时新增两项结果事实：`send_text` 分别报告正文提交、发送观察与输入法恢复；`delete_conversation` 分别记录菜单、确认目标与删除后核验。普通metadata trace继续不写聊天原文，必要现场内容仅本机保存。应用版本、长按入口和输入法准备/恢复仍属明确依赖，不为了补证据建设审计平台或重演真实副作用。

当前结论：文档经当前手机局部观察与历史日志交叉审核后待用户审核；发送/沟通/删除当前版本尚未实测，自动回复质量与用户清理策略未验收。

## 13 B0 导航离线实施状态（2026-12-04）

当前 `actions/boss/` 对外合同为 `BossActions(device)`：`inspect_page(*, timeout_s)`、`enter_app(*, timeout_s)`、`open_messages(*, timeout_s)`、`open_jobs(source, *, timeout_s)` 和 `return_to(target, *, timeout_s)`。每次 B0 调用共享一次调用方预算；BOSS、D1/D2设备操作与ADB子命令通过同一 trace 的父子operation ID关联。`PageState`不保留页面正文，trace只记录页面类别和来源。

离线识别目前用包名 `com.hpbr.bosszhipin`、消息筛选标签、聊天输入控件、详情词和推荐/薪资组合做保守分类；这些规则只针对合成 XML 调通，包名及真实控件布局未由本任务实机确认。

| B0 动作/分支 | 当前离线实现 | 尚待实机确认或明确不支持 |
|---|---|---|
| `inspect_page` | 识别已实现的消息、聊天、职位详情、推荐列表、登录、弹窗标记；无法分类则返回unknown | 标记与当前版本真实UI是否匹配尚待实测 |
| `enter_app` | 非BOSS前台启动BOSS并重读；已在BOSS时不无故重启，返回实际页而不承诺首页 | 启动后的实际恢复页及登录/弹窗状态尚待实测 |
| `open_messages` | 对已识别聊天/详情最多回退一次并复读；从已识别列表按当前XML点名入口，变化后复读核验 | 页面识别与入口坐标当前版本尚待实测 |
| `open_jobs(recommended)` | 只在可识别推荐列表时返回source=`recommended`；按最新XML点名职位入口后核验 | 推荐页入口与薪资/标题特征尚待实测；不能代表平台新发布或本机首次采集 |
| `open_jobs(new_notice)` | 探测唯一新职位系统通知，打开后重读核验列表；无通知返回 `no_notification` 标记 | 真实通知行结构、点击入口和失效场景待实机验证 |
| `open_jobs(new_tab)` | 明确不支持，不转为推荐来源 | 不以该入口冒称通知来源 |
| `return_to(jobs/messages)` | 从已识别列表直接返回；从聊天/详情单次BACK后复读，再按新页面定位 | 目标入口/效果尚待实机确认；未知页、登录页、弹窗不盲点 |

上述数字是2026-12-04历史检查快照，不含本任务新增场景。当前离线结果与实机限制见第15节。

## 14 B1职位读取与B3会话读取离线实施状态（2026-12-05）

| 动作 | 当前实现与可验证结果 | 明确限制与待实机确认 |
|---|---|---|
| B1 `read_job_list` / `scroll_jobs` | 读取当前可见职位卡；空、加载和无证据状态区分；`down`浏览后续并手指上滑；返回视口变化及可唯一匹配的重叠身份 | 页面容器、资源ID、实际来源和边界证据尚未实机核验；unknown source不冒称新职位 |
| B1 `open_job` / `read_job_detail` | 依当前列表身份重新定位，打开后比对详情字段；详情最多采两次视口并尝试合并重叠段，结果始终 `partial` | 字段选择器、坐标、详情滚动和完整JD范围尚未实机核验；稳定ID缺失时依可见字段，重复/不足以确认则失败 |
| B3 `set_conversation_filter` | 按当前筛选文本定位一次并复读 selected/checked 状态；未确认时说明点击效果可能已发生 | 当前版本筛选控件结构尚未实机核验 |
| B3 `read_conversation_list` / `scroll_conversations` | 返回当前会话视口；未读 XML 证据区分 true/false/unknown 并记录来源；HR/系统/unknown 各自附分类依据；行保留定位依据；滚动返回内容变化、唯一身份重叠和显式边界证据；`down`浏览后续并手指上滑 | 当前 XML 资源及字段语义、角标和列表边界尚未实机校准；不读取未校准的红色像素阈值，不将筛选条件推断成每行未读，不把无进展/局部视口报告为全列表完成 |
| B3 `open_conversation` | 以新读取的列表身份重定位；拒绝歧义、系统或unknown行；打开后要求聊天头部的显式会话ID或可比对身份字段，随后才返回附带原ref的视口 | 页面跳转和头部身份可见性尚未实机核验；点击后若头部身份缺失/不符，返回identity_unavailable/identity_mismatch并标记可能副作用，不伪装成功 |
| B3 `read_conversation` / `scroll_conversation` | 仅返回当前消息视口；正文不参与方向/载体分类；重叠与context引用为不含明文的摘要指纹；down浏览后续并手指上滑 | 方向、消息类型、尾部标记和跨屏重叠尚未实机核验；不代表完整历史或已读/回复完成 |

本节记录2026-12-05较早的B1/B3检查状态；B2和新职位批次的当前状态见第15节。

2026-12-07 补充：`open_conversation`/`read_conversation` 在列表引用带稳定 ID、但聊天页 XML 未暴露该 ID 时，允许使用明确可见的联系人与公司字段及可选的职位字段做严格回退核验；任一明确字段缺失或不匹配仍返回 `identity_unavailable`/`identity_mismatch`，不会因为“看起来像同一会话”而接受。该回退只用于当前聊天页身份复核，不改变列表去重或发送前目标新鲜度合同。

## 15 B0/B2 与新职位批次当前实施状态（2026-12-05）

| 动作 | 当前离线合同 | 未验证事项 |
|---|---|---|
| B0 `open_jobs(new_notice)` | 从主页、推荐、详情、聊天或外部应用导航到消息页探测通知；可在已识别的新职位列表继续；只打开真实“发布了新职位”通知并复读核验来源；找不到时返回带 `no_notification` 标记的消息页；不将 `recommended` 当作新职位 | 当前版本通知行、跳转及失效场景 |
| B2 `start_conversation(ref)` | 从职位详情核对标题/公司/招聘者；区分新沟通与已有会话；识别“温馨提示/是否就新职位继续沟通/沟通新职位”或已沟通过确认文案并只点击唯一明确控件（无 dialog 资源时按 cl_container 专有结构识别）；点击继续沟通后先显示旧会话再异步弹框时，收尾前有界复查一次；进入聊天后再核对联系人、公司和职位，列表缺字段时用已核验详情招聘者补齐联系人，聊天联系人须一致，均缺失则不返回无联系人成功对象；保留发送前可见消息 | 按钮文案、二次确认与会话身份在当前手机版本的实际结构 |
| B2 `send_text(ref, text)` | 重核聊天身份；遇到已有草稿即停止且保留；准备第一层输入法会话；输入后验证完整文本并记录最新消息序列基线；发送按钮只点击一次；用基线尾部之后唯一新增我方同文消息、保序与同文次数、输入已消耗及发送状态综合核验；稳定 ID 是辅助证据，无 ID/新时间时也可通过完整基线及最新尾部/其他消息锚点核验，歧义仍 unknown；恢复输入法单独报告且预留 5 秒总截止预算 | 中文键盘效果、发送按钮资源、消息 ID/时间和发送状态标记 |
| BOSS 新职位批次 | `workflows.boss.new_jobs` 串接新职位列表、SQLite 七表、固定招呼（画像覆盖或通用默认句）、沟通、发送、完成记录、列表返回、额度和冷却；不运行逐职位适配度 LLM，不检查未读 | 当前手机完整批次尚未验证 |

配置默认值为 `BATCH_SIZE=5`、`DAILY_JOB_LIMIT=10`、`JOB_COOLDOWN_MINUTES=30`。CLI `python -m cli workflow new-jobs --serial SERIAL` 无需格式开关并始终输出单行 JSON；固定招呼不调用 LLM，不要求 `.env` 的 `LLM_*` 键，默认使用通用句，可由本机画像 `new_job_greeting` 覆盖；画像缺失或非法时回退默认句继续，不阻断批次。旧通用 `workflows/decision.py` 与 `handlers.py` 保留，未引入批次表或通用引擎。

当前代码/临时检查完成，未实机验证。项目动作测试扩展于现有 `tests/test_boss_navigation.py`、`tests/test_boss_messages.py` 和 `tests/test_device_text_input.py`；完整批次/SQLite/假设备/假 HTTP/额度/日界/unknown/CLI 临时检查位于忽略目录 `data/tmp_checks/test_boss_new_jobs_offline.py`。执行命令为 `python -m unittest data.tmp_checks.test_boss_new_jobs_offline -v`；完整现有测试为 `python -m unittest discover -s tests -v`。离线结果不代表B0/B2或批次在实机通过。


2026-12-05 用户授权只读业务实机复验暴露通知标题包含匹配不一致：发现允许前缀，点击定位原先要求完全相等。已统一为包含“发布了新职位”的标题定位，仍要求唯一通知/唯一标题坐标，并核验 new_notice 落地；不降级推荐。临时回归脚本见新职位批次实施计划第 16 节。沟通和发送尚未实机验证。
# 2026-12-05 当前会话输入校准补充

19:41固定招呼单条实机sent，新增我方正文匹配消息1条并显示送达。发送控件在chat_functions内与非空编辑框同排、mEmotionView右侧，唯一无ID clickable ImageView经截图确认纸飞机；按最新XML边界定位，空/占位不使用此识别。显式resume_verified_draft=True仅续接调用方已确认未发送的全文相同草稿，不再次输入，默认草稿保护不变。19:37输入成功、未识别发送控件时发送点击0，修正后只点击发送1次，未重发；完整记录见实施计划，整体工作流未验收通过。

后续时序修正：发送前D3确认ADB输入连接，B2读回完整输入；仍空/占位时在发送前只重试输入一次，先显式清空，未知非空草稿不清空。全文失败绝不点发送，发送点击最多一次，新增消息未知不重试。输入框bounds每次由当前XML读取；就绪等待、输入重试及恢复共用调用截止时间。

B2识别BOSS EditText中完整已校准占位提示为空输入，显式hint也按提示处理；提示特征但不能明确识别的文本返回unknown，真实草稿仍保留。真实聊天文字气泡以mRecycleView内tv_content_text和同容器iv_avatar相对位置确定正文与方向，头像、送达状态、工具控件不再冒充消息正文。发送前仍核验完整输入，输入后最新基线、有序新增我方消息、状态和输入消耗共同核验，unknown不重试。

19:18实际输入全文核验失败，发送控件未点击，输入法已恢复，最终仍聊天页；发送及整体工作流未通过，证据见新职位实施计划。


## 16 B3未读筛选与列表视觉核验（2026-12-06）

生产筛选按页面状态机执行：由唯一 tv_filter=筛选 打开面板；以唯一 ll_options/tv_option_name 控件定位「未读」，复核当前选中状态（selected 只证明选择，不代表应用）；点击唯一 btn_confirm=确定 后返回消息列表，并要求唯一 tv_filter=取消筛选 证明结果已应用。取消筛选按运行前状态决定：原先已有筛选就保留；原先无筛选时只在最新 XML 唯一定位 tv_filter=取消筛选 后点击一次，并验证它变为「筛选」。动作未知或页面不匹配时不重复点击。

列表每个视口的 XML 与截图紧邻采集。会话行必须位于唯一 RecyclerView 中，有单一 tv_name、可点击/行资源身份和有效行 bounds；列表外可点击标题/工具栏、系统通知、重复父子容器不被误作会话。未读只采用明确行级语义属性，或 XML 角标容器的右上角 overlay 子节点在同一截图行边界内显示的红色像素；badge_view 空节点、普通数字、头像颜色、未标注的微小红点、边界截断/偏移及截图失败均不生成未读结论。冲突保持 unknown。filter_source 随返回页和滚动视口保留，不能用已进入未读筛选代替行级角标证据。

本机 data/acceptance/manual-unread-20261206-130025/ 人工素材以本地程序处理，没有输出聊天正文或把原始截图/XML加入仓库。脱敏回放确认筛选面板选项、确认后的「取消筛选」、独立取消后的「筛选」状态一致；用户标记的两条正例均识别为未读，未标记顶行保持 unknown。另有一份 cancel-state 口述 JSON 标注原列表 unfiltered，但配套 view.xml 的 tv_filter 实际显示「取消筛选」；该标签与控件冲突，因此不用于确定页面状态，取消行为以独立前后控件证据为准。回放命令只输出匿名行数、类型、未读布尔和证据码，可在本机运行 python -m data.tmp_checks.manual_unread_replay（脚本位于忽略目录，不提交）。自动测试验证筛选/恢复点击数量、RecyclerView 行范围、合成红角标与截图失败边界。此结果仅为离线校准；后续需手机空闲且经用户确认后验证筛选应用、实际列表滚动/返回后的 XML-截图对应、一次取消与原状态恢复，再按项目阶段验收报告实机结果。
综合列表点击职位时，以已核验卡片内的公司控件作为点击区域。该控件完整露出时即可点击，卡片边缘贴近视口不会触发额外拖动。

## 17 恢复取证与单步弹窗确认（2026-12-07，离线实现，未实机验证）

**目标**：为未读 HR 工作流的异常恢复提供同一时刻、可复核的页面/XML/截图证据，并只开放一个语义明确、可独立验证的弹窗确认步骤；不把恢复扩大成任意坐标、键盘、文本输入、发送、删除或宽泛导航。

**功能**：
- `capture_recovery_evidence(*, timeout_s)`：在一次业务动作内读取当前前台与页面、原始 UI XML、PNG 截图，并仅从该 XML 提取可见、启用、`clickable=true` 且边界有效的候选。
- `acknowledge_dialog(candidate_id, *, timeout_s, expected_label=None)`：只接受一个候选 ID，重新读取当前 UI，要求页面为 `PageKind.DIALOG`，仅在真实最外层弹窗子树内重算候选，排除聊天消息内嵌卡片与底层同名按钮。程序只对“知道了/我知道了/关闭/关闭弹窗”绑定关闭或知悉语义，并要求弹窗内此类目标唯一；`expected_label` 非空时还要求最新 XML 中同 ID 候选标签完全一致，语义变化返回 `candidate_semantics_changed`。点击后重读页面。

**允许**：
- 候选只来自当前 XML 的 `text`/`content-desc`/`content_description`、`resource-id`、`class`、`clickable`、`enabled`、`visible-to-user` 和 `bounds`；截图与 XML 在同一动作内配对返回。
- 弹窗确认仅限程序绑定为关闭/知悉语义的可见标签（“知道了/我知道了/关闭/关闭弹窗”），且在弹窗子树内所有此类目标按新鲜原始节点计数总数为 1；候选按“XML 身份 + bounds”分组，同组多个可点击节点合并为一个 `ambiguous=True` 候选，但唯一性判断不得先过滤这些歧义组。模型只能选择 `role=dialog_dismiss` 的候选；删除、提交、通用“确定”等未绑定语义即使唯一也不点击。
- 唯一性按新鲜弹窗原始节点直接计算：同一 `dialog_root` 下两个确认节点即使同资源同边界被折叠为一个歧义候选，也必须与其它位置的确认节点一起计入；混合情况下即使选中非歧义候选也返回 `candidate_ambiguous` 且点击 0 次。
- 聊天消息流 `ll_card_view`/`ll_more_button_view`/`ll_two_button_view` 子树先整体排除，再识别真实弹窗；卡片内的 `tv_dialog_btn_left/right` 不构成弹窗页面或弹窗候选。卡片与真实外层提醒并存时页面仍为 `DIALOG`，确认动作仍只落在真实弹窗外层。
- 候选 ID 与已合并 `UiCandidateId` 合同对齐（1–32 字符、`^[a-z][a-z0-9_]*$`）；不符合该合同的外部文本在写 trace 前直接拒绝，不进入日志参数。
- 点击前重读并重新计算候选，不复用旧边界；点击后重读页面，结果未知时保留 `effect_may_have_occurred=True`。

**禁止**：
- 不接受调用方直接给坐标、文本、按键或 shell 命令；不提供任意点击、输入、发送、删除或宽泛导航恢复。
- 不在非 `PageKind.DIALOG` 页面点击；不对标签含糊、多目标、陈旧、`ambiguous=True`、语义未绑定或无法从当前 XML 重现的候选点击。删除、提交、通用“确定”等文案即使唯一也拒绝。
- 不点击聊天 Activity 底层与弹窗确认按钮同名的控件；确认目标必须位于最外层真实弹窗子树内，聊天消息内嵌卡片整棵子树不参与弹窗识别或候选。
- 不缓存或复用旧 XML/截图/候选作为下一次动作依据，不把 XML 或图片字节写入 trace。
- 不因弹窗确认成功就宣称未读工作流完成、HR 已回复或消息已读。

**已知限制**：
- 候选 ID 由“当前 XML 身份 + 边界”派生：控件身份或位置变化后旧 ID 即失效并返回 `candidate_stale`；同身份同边界的多个节点合并为一个 `ambiguous=True` 候选，确认动作返回 `candidate_ambiguous` 且点击 0 次。若同一弹窗还另有位置不同的确认节点，原始节点总数为 2 以上，选中任一候选项（包括折叠后的非歧义候选）都必须拒绝，不能以“过滤歧义后只剩一个”通过。
- 候选 label 只在可点击节点子树恰好一个可见文本时生成；容器同时含标题和按钮文本时保持无标签，按 `candidate_unsupported` 拒绝，避免猜测按钮位置。
- 弹窗容器按资源 ID 或类名包含 `dialog` 识别；若真实防骗弹窗未暴露该特征，会保持非弹窗页面并拒绝确认。2026-12-07 补充：聊天消息内嵌卡片的 `tv_dialog_btn_left/right` 也含 `dialog`，现已通过排除消息卡片子树避免误判；该修正只有合成 XML 用例，尚未在真实手机版本确认。弹窗文案、按钮是否可点击、页面识别资源与截图解码尚未在真实手机版本校准，当前只以合成 XML/设备用例验证。
- 点击后页面若无法重读，只能报告 unknown 和可能副作用，不自动重放；是否已被用户手动关闭也需现场证据判断。

**验证方式**：
- 离线：`python -m unittest discover -s tests -v`。`tests/test_boss_navigation.py` 的 `BossRecoveryEvidenceTests` 覆盖配对证据、候选 ID 可复现且唯一并符合 `UiCandidateId`、XML/截图不入 trace、唯一目标单次点击并重读、陈旧/歧义/非确认标签/非弹窗在点击前拒绝、同身份同边界重叠候选点击 0 次、同一弹窗内“折叠歧义组 + 另一个独立确认节点”的混合情况点击 0 次、聊天 Activity 上方防骗弹窗识别且只点击弹窗内按钮（底层同名按钮返回 stale 且 0 次点击）、关闭语义单次点击、通用确定与同 ID/bounds 语义变化零点、非合同候选 ID 在写 trace 前拒绝，以及点击后读取失败的 unknown 与设备操作关联。2026-12-07 追加：仅聊天内嵌卡片保持 `CHAT` 且弹窗候选为空；卡片与真实外层提醒并存时为 `DIALOG`，只点击外层关闭，卡片按钮返回 `candidate_stale`，输入框与业务按钮零点击。
- 实机（待执行，需用户确认且手机空闲）：先只读截取真实弹窗 XML/截图，核对候选与标签；再验证唯一“知道了”目标或真实唯一提醒控件的单次点击、弹窗消失/页面重读、旧候选失效和读取失败时现场保留。实机未通过前不宣称该动作或恢复设计通过。

**facade 签名**：
```python
def capture_recovery_evidence(self, *, timeout_s: float) -> RecoveryEvidence:
    """采集当前页面、原始 XML、截图与仅由 XML 推导的可点击候选。"""

def acknowledge_dialog(
    self, candidate_id: str, *, timeout_s: float,
    expected_label: str | None = None,
) -> DialogAcknowledgmentResult:
    """按新鲜弹窗内唯一关闭/知悉目标点击一次，并复核选中语义。"""
```

**数据返回结构**：
```python
@dataclass(frozen=True)
class ClickableCandidate:
    candidate_id: str
    label: str | None
    bounds: tuple[int, int, int, int]
    resource_id: str | None = None
    class_name: str | None = None
    ambiguous: bool = False

@dataclass(frozen=True)
class RecoveryEvidence:
    page: PageState
    ui_xml: str
    screenshot: bytes
    candidates: tuple[ClickableCandidate, ...]

@dataclass(frozen=True)
class DialogAcknowledgmentResult:
    candidate_id: str
    page: PageState
```

错误原因至少包括：`unsupported_page`（当前无法作为 BOSS 证据采集）、`not_dialog_page`、`candidate_stale`、`candidate_ambiguous`、`candidate_unsupported`，以及点击后读取失败时设备层原因加可能副作用；不符合 `UiCandidateId` 的候选 ID 在 facade 写 trace 前直接抛 `ValueError`。以上均为离线合同，不构成本轮手机执行授权。

## 18 聊天顶部入口单次点击与取消预览（2026-12-07，离线实现，未实机验证）

**目标**：为当前聊天顶部工具栏的“发简历/换微信/换电话”入口提供一次可复核的独立点击，并给协调端一个只按明确取消关闭入口预览的正式路径；不确认交换、不二次发送、不点消息卡片、不并入日常未读自动处理。

**功能**：
- `tap_chat_shortcut(action, *, timeout_s)`：只接受 `resume|wechat|phone`，对应精确标签 `发简历|换微信|换电话`。当前页必须是 `ChatRoomActivity` 的 `CHAT`；在同一份最新 XML 中只找资源 ID 后缀 `mTextView` 且标签完全相等的节点，并排除 `mRecycleView`/`recyclerview`/`ll_card_view` 等消息流子树中的同名标签。标签本身可不可点击；只点击与标签同 bounds 的最近可点击祖先，父节点不可点击、上一级同 bounds 可点击才执行一次点击。
- `cancel_chat_shortcut(*, timeout_s, expected_conversation=None)`：当前页为 `DIALOG` 时只选择“取消/关闭/暂不/以后再说/不了”的明确取消候选；多个取消返回 `cancel_ambiguous`，没有取消返回 `cancel_unavailable`，已回到 `CHAT` 返回 `already_closed`，都不猜测或点击确认/交换/发送。点击后要求回到聊天页，并用可选不可逆 `conversation_key` 或前后聊天明确字段核对原会话。
- 正式 CLI：`python -m cli workflow chat-shortcut --serial SERIAL --action resume|wechat|phone|cancel [--expect-conversation KEY]`。命令不打开数据库、不调用 LLM，stdout 始终为单行 JSON。

**允许**：
- 点击前后各采集一份页面、原始 XML 和截图；只在 BOSS 页面内采集，离开 BOSS 后不截图。
- 返回 `status`、`action`、`clicks`、`identity`、`conversation_key`、页面类型和证据相对引用；会话键由联系人/公司/职位的明确字段派生为不可逆短哈希。
- 点击后出现真实弹窗记 `preview_opened`；仍在聊天页记 `click_unconfirmed`；离开聊天页记 `page_changed`。

**禁止**：
- 不点击确认/交换/发送/删除等业务按钮；不在 `DIALOG` 中猜测取消位置，没有明确取消就零点击。
- 不点击聊天消息内嵌卡片中的同名入口；不按标签包含、坐标或索引猜测顶部入口。
- 点击后结果不明、仍在聊天页或证据读取失败时只保留一次点击事实，不自动重放。
- 不把一次人工确认电话/微信当成未来默认授权；入口若直接发起请求，只按实际页面原样报告。

**已知限制**：
- 顶部入口依赖资源 ID 后缀 `mTextView` 和同 bounds 可点击祖先；真实版本若改用其它资源或让标签本身可点击但祖先 bounds 不同，会保持零点击并返回 `shortcut_not_clickable`/`shortcut_unavailable`。
- 聊天页身份字段缺失时 `conversation_key` 可能为空，取消后只能报告 `identity_unavailable`，不能宣称已核对原会话。
- 点击后仍停留聊天页无法区分“点击未生效”和“入口已直接发起请求但无弹窗”，统一记 `click_unconfirmed`，由人工查看证据判断。
- 实机脱敏观察（2026-12-07，来自协调端）：顶部“发简历”第一次点击后仍在聊天页；用户再次明确指示单击后顶部简历图标出现勾选、内嵌附件请求的同意/拒绝按钮变灰，没有二次确认，仍未验证对方收件；“换电话”出现交换电话确认弹窗，经用户单独确认一次后同一会话顶部显示请求中；“换微信”出现独立交换微信确认框，经用户再次单独确认后返回同一聊天页，电话和微信两个顶部入口均显示请求中，等待对方，不等同于交换完成。顶部三图标按原始 1080x2400 截图裁剪验收为电话灰色时钟+请求中、微信灰色时钟+请求中、发简历青绿色圆底白色对勾；XML 仅补证，通用 `mStatusView` 存在不能判定三项均打勾。该确认是一次人工操作，不构成未来默认授权；正式 CLI 的三入口串行复验仍待执行。

**验证方式**：
- 离线：`python -m unittest discover -s tests -v`。`tests/test_boss_navigation.py` 的 `BossChatShortcutTests` 覆盖顶部与下方卡片同名时只点顶部、同 bounds 可点击祖先、非聊天页/缺失/重复标签零点击、点击后无变化只保留一次点击、离开聊天页原样报告、明确取消单次点击并核对原会话、会话键不符不宣称关闭、已回到聊天或没有明确取消时零点击；`tests/test_cli/test_workflow.py` 覆盖命令参数、路由和单行脱敏 JSON。
- 实机（待执行）：在用户确认且手机空闲时，由协调端先只读核对当前聊天与顶部入口，再串行执行单个入口；每次保留前后截图/XML/前台，失败或 unknown 不重放。

**facade 签名**：
```python
def tap_chat_shortcut(self, action: str, *, timeout_s: float) -> ChatShortcutResult:
    """在当前聊天顶部工具栏按精确标签单次点击一个入口。"""

def cancel_chat_shortcut(
    self, *, timeout_s: float, expected_conversation: str | None = None,
) -> ChatShortcutResult:
    """按当前页面显式取消入口预览一次，或确认已回到原聊天。"""
```

**数据返回结构**：

## B2/B3 聊天顶部动作（发简历、换微信、换电话）

**目标**：在已核验的 HR 聊天页按精确标签进入一个顶部业务入口，并在真实确认框中按唯一确定语义确认一次；供未读正式工作流在非拒绝会话中执行一次性动作。

**功能**：

- `tap_chat_shortcut(action, *, timeout_s)`：`action` 取 `resume`/`wechat`/`phone`，只在 `ChatRoomActivity` 顶部按消息流以外唯一可见 `mTextView` 精确标签 `发简历/换微信/换电话` 定位；点击优先落在同一入口按钮内唯一 `mIconView` 图标中心，其次标签中心，最后按钮容器中心，只点击一次。
- `confirm_chat_shortcut(action, *, timeout_s)`：只在 `PageKind.DIALOG` 且最外层真实弹窗内存在唯一、程序已绑定的确认语义时点击一次。resume 确认识别「确定发送附件简历吗」和跨境同意文案「确定与对方交换简历吗？」；动作仍只点唯一「确认」并核验返回聊天，重复/缺失目标不猜测点击。
- `cancel_chat_shortcut(*, timeout_s, expected_conversation=None)`：只按 `取消/关闭/暂不/以后再说/不了` 取消预览。

**允许**：精确可见标签、同边界 clickable 祖先；真实弹窗内唯一确定语义。**禁止**：坐标猜测、包含/模糊匹配、点击消息流内嵌卡片里的同名按钮、把内嵌卡当弹窗、把“确定/发送/提交”等未绑定语义用于弹窗恢复级关闭。

**已知限制**：未绑定或缺少确认候选时零点并保留 `confirm_unavailable`，多个确认候选或候选歧义时零点并保留 `confirm_ambiguous`；点击入口后无弹窗或页面未变化时只记录 `click_unconfirmed`/`preview_opened`，不重放。`resume_already_sent` 还识别「您的附件简历…已发送给Boss/已发送给对方」的明确成功系统行；包含「请求」的请求行（如「附件简历请求已发送」）不算已发送。跨境弹窗及成功系统行有实机观察依据并有合成回归，但对应动作尚待正式流程实机复验；顶部工具栏像素状态不由通用 `mStatusView` 单独证明。

**验证方式**：

- 合成单元测试：内嵌卡保持 CHAT、卡片按钮非弹窗候选、真实外层弹窗仍 DIALOG、顶部标签定位与歧义拒绝（`tests/test_boss_navigation.py`）。
- 未读图合成端到端（工作树外）：`tap → confirm` 各一次、已有对勾/请求中零点、未知不重放。
- 实机：未执行；由协调端后续通过正式 CLI 在真实会话中验收。

继续沟通确认是 `start_conversation` 的独立分支：提示可能没有 dialog 资源，需同时满足 `cl_container`、唯一 `tv_title=温馨提示`、正文含「继续沟通」、`ll_buttons` 及唯一取消/沟通按钮才分类为真实 DIALOG；点击沟通后若先到旧会话，动作最多等待 0.8 秒再复查一次迟到弹窗，只在唯一明确时确认一次。其余页面或未知文案保留现场，不重复沟通点击。此规则有合成 XML 与迟到弹窗序列回归，实机批次曾因原缺口暂停且未重放，不表示完整批次通过。

**facade 签名**：

```python
def tap_chat_shortcut(self, action: str, *, timeout_s: float) -> ChatShortcutResult
def confirm_chat_shortcut(self, action: str, *, timeout_s: float) -> ChatShortcutResult
def cancel_chat_shortcut(self, *, timeout_s: float, expected_conversation: str | None = None) -> ChatShortcutResult
```

**数据返回结构**：

```python
@dataclass(frozen=True)
class ChatShortcutResult:
    action: str
    status: str
    reason: str | None
    clicks: int
    page_before: PageState
    page_after: PageState | None
    before: RecoveryEvidence | None
    after: RecoveryEvidence | None
    conversation_key: str | None = None
    identity: str | None = None
```

以上均为离线合同，不构成本轮手机执行授权。

## 未读筛选入口与列表滚动

B3 在消息列表区分右上角筛选按钮缺失和点击后面板未确认。前者通过 `ListPage.status_evidence` 交给工作流按视口滚动查找；后者保留现场。按钮存在时依次核验未读选项、选中状态、确认按钮以及筛选生效后的列表。

## B3 只读定位消息 locate_message（2026-12-10，离线实现，未实机验证）

**目标**：让上层在当前聊天页按身份、上下文或消息内容只读定位一条已渲染的消息并拿到结构化结论，用于核对“某条消息是否仍在视口”“按消息 ID/正文核对历史”，不引入第二套“查询/搜索”命名，也不触发任何点击或滚动。

**功能**：
- `locate_message(*, timeout_s, ref=None, message_key=None, content=None) -> MessageLocation` 只读当前聊天视口：先读取当前页面，必须是 `PageKind.CHAT`，否则返回 `status="unsupported_page"` 且零点击；`ref` 非空时按既有 `_verify_chat_identity` 核对会话身份，不符返回 `status="identity_mismatch"`（或 `identity_unavailable`）。
- 查找优先级 `message_key` > `content`：`message_key` 按消息显式 ID 裁剪后精确匹配；`content` 按消息正文裁剪后完全相等匹配（不是子串）。二者都为空时只证明页面/身份，返回 `status="found"` 且 `message=None`。
- 唯一命中返回 `status="found"` 与该条 `Message`、`matched_count=1`、`target_key`（查找目标脱敏短哈希）；多条命中返回 `status="ambiguous"` 并给出 `matched_count`，不挑一条；未命中返回 `status="not_found"`。

**允许**：
- 只读取一次当前页面并解析既有 `ConversationView` 消息序列；复用既有身份核对、方向/类型/时间/顺序解析。
- 返回 `status`、`page`、`message`、`matched_count`、`target_key`；正文只随 `message.content` 返回，`target_key` 为不可逆短哈希。
- trace 只记录是否携带 `ref`/`message_key`/`content` 与结论，不写正文或原始条件文本。

**禁止**：
- 不点击、不滚动、不发送、不写库；非聊天页或身份不符时零点击。
- 不做子串/模糊/正则匹配，不按索引或坐标猜测；`content` 命中多条时不挑一条。
- 不猜测、不滚动重试、不重复读取；不新增独立“查询/搜索”命名或动作。

**已知限制**：
- 只覆盖当前聊天视口内已渲染的消息，不翻历史、不滚动补读；不在视口内的消息返回 `not_found`。
- `message_key` 依赖聊天 XML 暴露的消息显式 ID（`message-id`/`data-id` 等），真机普通文字气泡可能无 ID，此时以 `content` 正文匹配为准。
- 正文匹配用裁剪后整段完全相等，消息正文由多个可见标签拼接（如多行）时，单段 `content` 参数可能不命中。
- 本轮为离线合成验证，真实 BOSS 聊天页 ID 暴露、正文拼接与视口范围尚未实机校准。

**验证方式**：
- 离线：`python -m unittest discover -s tests -q`；`tests/test_boss_messages.py` 新增 3 方法覆盖：按 `message_key`/`content` 唯一命中、子串不命中；相同正文多条 `ambiguous` 且给 `matched_count`；缺失 `not_found`；非聊天页 `unsupported_page` 且零点击；`ref` 身份不符 `identity_mismatch`；空条件只证明页面/身份（`found` + `message=None`）。
- 实机（待执行）：在用户确认且手机空闲时，由协调端先只读核对当前聊天，再用正式调用定位目标；失败或 unknown 不重放、不滚动。

**facade 签名**：
```python
def locate_message(
    self, *, timeout_s: float,
    ref: ConversationRef | None = None,
    message_key: str | None = None,
    content: str | None = None,
) -> MessageLocation:
    """在当前聊天视口只读定位一条消息，不点击、不滚动、不发送。"""
```

**数据返回结构**：
```python
@dataclass(frozen=True)
class MessageLocation:
    status: str
    page: PageState | None
    message: Message | None
    matched_count: int = 0
    target_key: str | None = None
```

以上为离线合同，不构成本轮手机执行授权。

## B3 只读定位会话 locate_conversation（2026-12-10，离线实现，未实机验证）

**目标**：已有 `locate_message` 只能在“当前聊天页”定位一条消息；本动作把“在消息列表里按会话身份找出并报告某一行”落到 B3 动作层，供上层在不打开会话的前提下核对“某会话是否仍在列表、最近一页是否还能看到它”。它与聊天内 `locate_message` 分工：`locate_conversation` 定位“列表行”，`locate_message` 定位“聊天视口内的消息”，二者都只读、不引入“查询/搜索”命名。

**功能**：
- `BossActions.locate_conversation(ref, *, timeout_s) -> ConversationLocation` 只读消息列表：不点击、不打开、不发送、不写库、不猜坐标。
- 先读取一次当前列表：非 `PageKind.MESSAGES` 返回 `status="unsupported_page"`，且不开始翻页。
- 只从 `ListPage.items` 用既有 `matches_conversation_ref` 判定身份。当前视口唯一命中返回 `status="found"`（`summary` 为该行 `ConversationSummary`、`matched_count=1`、`scans=0`）；同页多行命中返回 `status="ambiguous"` 并给 `matched_count`，不挑一条。
- 当前页未命中时先用 `scroll_conversations("up", before=当前视口)` 向较新方向逐页查找，命中、`top_reached`、无进展（`viewport_id` 重复或 `changed` 为假）或预算耗尽即止；再向较旧方向（`down`，`bottom_reached`）做同样查找。
- 全程只读；未命中返回 `status="not_found"`。预算不足返回 `not_found` 且 `budget_exhausted=True`，不越界派发动作。`scans` 记录实际滚动次数。

**允许**：
- 只读列表并复用既有 `matches_conversation_ref`/`conversation_identity`；`scroll_conversations` 允许传入刚读到的 `before` 以免重复读取。
- 返回 `status`、`page`、`summary`、`matched_count`、`scans`、`budget_exhausted`；不含聊天正文。
- trace 只记录 `status`/`matched_count`/`scans`，不写联系人/公司/正文。

**禁止**：
- 不点击、不长按、不输入、不打开会话、不发送、不删除、不写库。
- 非消息页不得开始翻页；同页多行命中不得挑一条，不得按索引/坐标/模糊正则猜测。
- 不新增独立“查询/搜索”命名或动作；不调用 LLM、不连库、不操作手机。

**已知限制**：
- 只覆盖可从 `ListPage.items` 判定的身份：`conversation_identity` 需要公司+联系人，或无公司时联系人+职位，或联系人+列表预览哈希；字段缺失的行不会被误合并。
- 翻页边界依赖当前 XML 的明确行外标记（`top_reached`/`bottom_reached`）；标记缺失时靠 `viewport_id` 重复或 `changed` 为假判定无进展。
- 列表底部 30 天历史边界尚未实机证明：`locate_conversation` 不会越过列表已暴露的末端，更早历史是否可找到取决于平台可见范围。
- 本轮为离线合成验证，真实 BOSS 列表行身份字段、边界标记与翻页行为尚未实机校准。

**验证方式**：
- 离线：`python -m unittest discover -s tests -q`；`tests/test_boss_messages.py` 新增 6 方法覆盖：当前页唯一命中（零滚动/零点击）；首屏未命中向上翻一页命中；向上到顶后转向向下翻一页命中；到底未命中 `not_found`；同页两行同身份 `ambiguous` 且 `matched_count=2`；非消息页 `unsupported_page` 且零滚动。每个用例都断言设备调用无 `tap`/`long_press`/`input_text`/`prepare_text_input`。
- 实机（待执行）：在用户确认且手机空闲时，由协调端先只读核对当前消息列表，再用正式调用定位目标；不打开会话、不重放。

**facade 签名**：
```python
def locate_conversation(
    self, ref: ConversationRef, *, timeout_s: float,
) -> ConversationLocation:
    """在消息列表按会话身份只读定位唯一一行，不点击、不打开、不发送。"""
```

**数据返回结构**：
```python
@dataclass(frozen=True)
class ConversationLocation:
    status: str
    page: PageState | None
    summary: ConversationSummary | None = None
    matched_count: int = 0
    scans: int = 0
    budget_exhausted: bool = False
```

以上为离线合同，不构成本轮手机执行授权。

## 发送前身份核对（2026-12-09）

**目标**：解决真机未读回复在同一联系人/公司的聊天页被 `identity_mismatch` 拒绝的问题。聊天页头部只有 `tv_title` 联系人和 `tv_sub_title`（形如“公司 · HRM”），没有 `tv_position_name` 等职位字段；按列表行职位文本拦截会导致聊天页不显示职位时永远无法发送。

**功能与规则**：

- `send_text` 新增 `verify_identity: bool = True` 关键字参数。
- 默认 `verify_identity=True`（`new_jobs` 固定招呼路径）：行为与既有版本完全一致——先 `_verify_chat_identity` 核对聊天身份（稳定会话 ID 或联系人+公司），再要求列表行职位文本出现在页面标签中，缺失或不同按 `identity_mismatch` 拒绝。此为 2026-12-09 当时合同，后续当前规则见下项。
- 未读回复路径 `verify_identity=False`：职位只是列表/展示元数据，不参与聊天身份核对；联系人、公司、职位与列表行不同不拦截发送。同一会话由工作流以发送前上下文一致保证：目标消息键相同且有序消息序列（`_same_context`）未变化，否则返回 False 不发送。
- 后续合同更新：直接调用 `send_text` 默认 `verify_identity=True`，以联系人+公司核对可见聊天身份，不依赖稳定会话 ID，也不要求职位文本出现在聊天页；职位是展示元数据。聊天页只显示联系人、公司不可见时可按已核验联系人通过，公司字段明确冲突仍拒绝。聊天副标题为「猎头/人才经纪人/代理机构」等代理角色时，职位卡中的公司是客户公司，不作为会话公司回退核对；联系人仍须一致。`new_jobs` 和未读回复工作流当前都显式传 `verify_identity=False`，由各自已核验的打开/目标上下文负责身份关联，跳过该展示身份比对。
- 两种口径下均保留的机械安全条件：当前页必须是 CHAT（`unsupported_page`/`chat_changed`）、输入框唯一（`message_input_unavailable`）、占位无法判读（`input_placeholder_ambiguous`）、已有陌生草稿（`draft_present`）、输入后全文不一致（`input_text_unconfirmed`）、发送控件不可定位（`send_control_unavailable`）、发送预算不足（`send_restore_budget_unavailable`）、发送前审核拒绝（`input_review_rejected`）、发送失败/发送中状态与新增出站消息核验不变。

**facade 签名**：

```python
def send_text(
    self, ref: ConversationRef, text: str, *, keyboard_package: str, timeout_s: float,
    resume_verified_draft: bool = False, before_send: Callable[[], bool] | None = None,
    on_input_verified: Callable[[], bool] | None = None, verify_identity: bool = True,
    replace_verified_draft_sha256: tuple[str, ...] = (),
) -> SendTextResult
```

**验证方式**：`tests/test_boss_messages.py` 离线合成回归——新增 `verify_identity=False` 用例覆盖联系人/公司/职位全不同仍 `performed` 且新增 1 条出站；默认口径联系人不同仍 `identity_mismatch` 且零点击零输入。实机复验以未读工作流实施计划为准。

**已知限制**：代理角色及聊天头部身份规则为离线合成回归，猎头会话实机 XML 已离线复核；发送与完整工作流仍按相应工作流实施计划实机验收，不因身份字段单项核对而视为通过。

## 回复占位符识别与兜底发送核验（2026-12-09）

**目标**：修复真机未读回复发现的两个 B2 缺陷。一是聊天输入框为空时界面显示占位提示“回复消息”，`_input_value` 未把它识别为空，`send_text` 在空输入上误报 `draft_present`，导致正式未读回复无法发出。二是真机发送后动作返回 `unknown / new_outbound_identity_unconfirmed`，但只读复核确认聊天里恰好新增一条全文完全一致的我方出站、输入框已恢复占位，应判为 `performed`。

**功能与规则**：

- `_input_value` 对 `editText_with_scrollbar` 的完整占位集合新增“回复消息”，只按整段相等识别为空。包含“回复消息”但另有内容的真实草稿仍返回原文，由既有草稿保护拒绝；已实测的“介绍自己回复率更高哦~”等集合与提示特征歧义返回 `None` 的规则不变。
- `send_text` 在 `len(additions) == 1` 分支保留全部严格条件，另加兜底 `performed`（代码内 `exact_tail_outbound`）。唯一新增文本出站（方向/类型过滤已在 additions 中完成）同时满足：
  - `(message.content or "") == text` 全文完全一致，不是仅包含其中一行；
  - `index == len(after_view.messages) - 1`，即位于最新尾部；
  - `input_consumed` 为真，输入框为空或已恢复占位；
  - `delivery_state == "clear"`，无发送失败/发送中标记；
  - `after_view.latest_tail_visible is not False`；
  - 该消息 ID 未在发送前出现过（`not same_id_seen`，防止把旧消息重分类为新发送）。
- 满足时置 `send_status="performed"`、`new_outbound_count=1`，不要求 `fresh_id`、`sequence_evidence`、`baseline_tail` 或 `added_indexes == {index}` 全部成立：同屏多出一行非出站（回执/系统提示）或多行新增时仍可确认。
- 既有失败（`send_failed`）、发送中（`send_pending_unconfirmed`）、多条同文歧义（`new_outbound_message_ambiguous`）、超时未确认（`new_outbound_message_unconfirmed`）与历史同文、旧 ID 状态变化等 unknown 分支全部保留；`send_dispatched` 后仍绝不重试点击。

**facade 签名**：不变，`send_text(self, ref, text, *, keyboard_package, timeout_s, ...) -> SendTextResult`。

**验证方式**：`tests/test_boss_messages.py` 离线合成回归新增两个用例。占位符用例断言真机占位“回复消息”不再报 `draft_present`，完成一次发送并返回 `performed`、`new_outbound_messages=1`，同时断言“回复消息，您好”与普通草稿仍 `draft_present` 且零点击零输入。兜底用例构造无 message id 的全文一致出站并额外新增一行非出站行（使 `added_indexes == {index}` 不成立）、输入框为空，断言 `performed`、`new_outbound_messages=1`；负例为同样新增但输入框未清空，保持 `unknown` 且不计数。两个用例在移除对应修正后分别失败。

**已知限制**：本修正仅离线验证；真实发送仍由协调端执行，未在本 Task 内操作手机或 ADB。兜底口径以“整段正文完全一致 + 输入框已清空 + 尾部可见”为凭据，不区分平台是否回显时间戳或投递回执；若输入框因输入法或页面刷新短暂保留同文文本，会按 `input_consumed` 不成立保持 `unknown`，不会误判成功。

## 2026-12-10 会话身份合同更新

`ConversationRef` 删除 `stable_id`，新增 `message_id` 保存消息列表 `tv_msg` 预览原文的 SHA-256。会话定位、匹配、重叠与删除均用公司+联系人；无公司时用联系人+预览哈希。职位仅作展示字段，不参与会话身份或发送核对。聊天消息的 `Message.message_id` 仍是独立的消息证据字段，与会话引用的预览哈希区分；历史平台会话 ID 优先及职位匹配描述由本节覆盖。当前仅完成代码变更，未运行测试，未实机验证。

2026-12-12 补充并取代上述无公司回退：`conversation_identity` 在公司缺失时先使用联系人+职位，再使用联系人+预览哈希；公司存在时仍使用公司+联系人，职位不参与该组合。职位在这一特定无公司分支属于身份回退字段。

## B3 会话行点击区域推导（2026-12-10，离线实现，未实机验证）

**背景（实机失败）**：`unread-reply` 实机运行中 `open_conversation` 点击后 60 秒仍停在消息列表并超时。证据显示目标行文本节点 `tv_name` 的 `bounds=[228,955][371,1014]`，点击其中心 `(299,984)` 无效；同一行改点屏幕水平中心 `(540,995)`（同 y）立即进入聊天页。说明输入注入正常，问题在点击点落在 BOSS 不视为“打开会话”的窄文本区域。旧逻辑在行容器缺 `bounds` 时用 `_first_bounds(row)` 取子树第一个带 `bounds` 的节点（头像/姓名文本），窄区域中心即落在此。

**推导规则**：`parse_conversation_list` 新增 `_row_bounds(row, viewport_bounds)`，用于 `ConversationSummary.bounds`、`complete_row` 高度/可见性判断和 `open_conversation` 点击点：

1. 行容器自身有 `bounds` 且宽度覆盖列表视口（`RecyclerView` 宽度）时，直接采用；
2. 行容器缺少 `bounds`，或自身 `bounds` 只覆盖行内窄控件时，横向取已知 `RecyclerView` 视口左右边界，纵向取行子树所有可见 `bounds` 的最小顶到最大底，构造整行区域；
3. 无视口且无容器 `bounds` 时，横向退化为子树最宽左右边界。

`_row_candidates` 同步允许“恰好一个 `tv_name`/系统行且带行资源 id 或 `clickable`”但缺 `bounds` 的容器成为行，由上述推导补齐几何，避免继续下沉到窄子控件；点击前仍按最新 XML 重定位、唯一身份和页面校验不变，`open_conversation` 取推导后 `bounds` 中心。

**验证**：`python -m unittest discover -s tests -q` 与 `python -m unittest discover -s tests/test_workflows -q` 全绿。`tests/test_boss_messages.py` 新增 2 方法（含 2 个 subTest）：行容器缺 `bounds` 和窄 `bounds` 两种情况下推导 `bounds==(0,955,1080,1066)`、完整行判断成立、`open_conversation` 实际点击 `(540,1010)`；完整行 `bounds` 保持原值 `(0,370,1080,555)`，纵向越出视口的推导行 `unread_evidence="row_incomplete_or_clipped"`。既有列表解析、身份与滚动用例不回归。

**已知限制**：本轮仅离线合成回归，未操作手机、ADB 或真实模型，未实机复验。真实列表行结构若视口节点缺失 `bounds` 或行内控件几何与合成样本差异较大，仍需以配对截图/XML 复核。

## B3 会话定位/打开的设备读取优化（2026-12-10，离线实现，未实机验证）

**背景（实机耗时）**：`unread-reply` 实机 `locate` 约 20–24 秒、`open` 约 15 秒。一次定位整页读取并截图，打开时又重复读一次列表，点击后还反复 `dump` 轮询；真机单次页面读取约 3 秒。本优化只减少动作层设备读取次数，不改身份、页面与唯一性合同。

**include_screenshot**：`read_conversation_list(..., include_screenshot: bool = True)` 与内部 `_read_list_snapshot(..., include_screenshot=True)` 新增可选开关。默认 `True` 保持成对读取 XML 与截图；`False` 时跳过 `screenshot` 读取，`ListPage.screenshot` 为 `None`，未读视觉证据按既有“截图不可用”路径降级为 `screenshot_issue="screenshot_skipped"`（行 `unread_evidence="screenshot_skipped"`、`unread=None`），列表解析、行身份与筛选来源仍完整，不抛错。

**listing 复用**：`open_conversation(actions, ref, *, deadline, operation_id, listing=None)` 新增可选 `listing`。传入时只做一次前台新鲜度核对：`foreground.package == boss_package`、`foreground.activity == listing.page.activity`、`listing.page.kind == MESSAGES` 同时成立才复用；核对只读一次前台，不 `dump`、不截图。通过则直接用 `listing` 的行身份与 `bounds` 定位并点击中心，不再整页读取/截图；任一条件不满足或未传入时回退原 `_read_list_snapshot` 完整读取，行为不变。

**点击后有界核对**：`_read_after_open_effect` 先等待约 1.0 秒读一次页面，页面相对点击前已变化（`PageState` 不同）则立即返回并按既有页面/身份校验继续；仍为原页面时再等待约 1.5 秒读第二次，最多 2 次读取。两次仍未变化时返回最后页面，交由既有 `navigation_not_confirmed` 错误路径并保留 `effect_may_have_occurred=True`；读取/超时错误仍按既有错误码及可能副作用处理。点击次数仍只有一次，身份重定位、页面类型校验、唯一性判定与 unknown 不重放均不变。

**验证**：`python -m unittest discover -s tests -q`（488 项）与 `python -m unittest discover -s tests/test_workflows -q`（102 项）全绿，`git diff --check` 无错。`tests/test_boss_messages.py` 新增 4 个测试方法（含 3 个 subTest 场景），用合成假设备断言调用次数：`include_screenshot=False` 时零 `screenshot` 调用、列表仍解析、未读证据降级为 `screenshot_skipped` 而默认仍成对读取并判 `badge_subcontrol_unavailable`；传入新鲜 `listing` 时点击前无第二次整页读取（dump 仅多出点击后一次）、只点一次、不重复截图；前台 `Activity` 变化时回退完整读取（多一次 dump）；点击后首读即 CHAT 只读一次、MESSAGES→CHAT 读两次后成功、两次仍 MESSAGES 走 `navigation_not_confirmed` 且只读两次。原有用例不回归。

**已知限制**：本轮仅离线合成回归，未操作手机、ADB 或真实模型，未连接真实库，未实机验收。真实页面跳转耗时若明显大于两次等待窗口，仍会走 `navigation_not_confirmed`（保留现场，不重放）；`listing` 复用的新鲜度核对只比较包名与 `Activity`，`Activity` 相同但列表内容已变时仍按传入行身份/`bounds` 点击，由点击后聊天身份核验兜底。

## B3 `open_conversation` 丢失点击的一次有界重试（2026-12-11，离线实现，未实机验证）

**规则**：第一次点击后，现有两次有界读页都必须确认仍是点击前的 `PageKind.MESSAGES` 且 Activity 完全一致，才重新读取一份最新列表。最新读取仍须是同 Activity 的消息列表；随后使用同一 `ConversationRef` 唯一定位目标行，目标缺失/歧义或行不可点击时按既有错误返回、不补点。通过这些检查后允许再点击一次，并再次执行现有两次有界读页核对；总点击最多两次，仍未进入 `CHAT` 返回 `navigation_not_confirmed` 且 `effect_may_have_occurred=True`。

第一次点击后观察到 `CHAT`、`DIALOG` 或其他页面时不重试，保持既有页面/身份校验及错误行为。重试过程中遇到页面读取错误或非消息列表不点击；unknown 结果不重放。传入 `listing` 的既有新鲜度核对与复用行为不变；补点前仅额外读取一次最新列表以确认行位置，避免使用可能已移动的旧 bounds。

**验证**：合成假设备覆盖第一次点击无效、重定位后第二次点击进入 `CHAT` 且身份核验通过；两次点击无效时只点击两次并返回 `navigation_not_confirmed`；首次确认读到 `DIALOG` 时只点击一次；最新列表目标歧义或缺失时只点击一次并分别返回 `target_ambiguous`/`target_unavailable`。断言设备读页、等待和点击次数。本轮未操作手机、ADB、真实模型或正式库，未实机验证。

## B3 未读列表截图角标像素读取性能优化（2026-12-17，离线实现，未实机验证）

**背景（真机日志）**：2026-12-16 真机未读日志中 `boss.read_conversation_list` 含截图一次约 9.25 秒；`screenshot` 子操作结束后约 5.73 秒无设备操作，耗时集中在本地纯 Python 像素解析：`_red_pixels` 只统计一个面积不超过 4096 的角标区域，却通过 `_PngFrame.rows` 触发整张 1080x2400 RGBA 帧的逐字节 unfilter。

**实现**：`actions/boss/messages.py` 保留 PNG 头/chunk 校验与 IDAT zlib 解压长度校验，仍只接受 8 位 RGB/RGBA、非交错 PNG；不再手写逐字节 unfilter，改为 `_PngFrame` 持有原始 PNG 字节，首次访问 `rows` 时经 `_decode_png_rows` 调用既有运行时依赖 Pillow 一次性解码并缓存逐行字节。Pillow 解析异常、像素格式/尺寸不符或非法行过滤器统一转换为 `ValueError`，由既有路径收敛为 `screenshot_invalid`；损坏、截断、不支持格式仍在列表解析阶段收敛，不向外泄漏解析异常。无唯一 badge overlay 或 XML 明确标记的路径不访问 `rows`，因此不触发 Pillow 像素解码。红像素阈值、区域越界/面积判定、行身份/筛选/未读三态判定、证据字符串、配对尺寸校验与日志隐私合同不变；`_PngFrame` 的 width/height/channels 与 `rows` 行访问行为保持不变。

**验证**：`python -m unittest tests.test_boss_messages -v` 与 `python -m unittest discover -s tests -q`。`tests/test_boss_messages.py` 更新懒解码 monkeypatch 边界为 `_decode_png_rows`，新增合成 PNG 行过滤器 0–4 逐行字节与红像素计数等价用例，并扩展损坏/截断/不支持 PNG 的 `screenshot_invalid` 场景。本机忽略目录外合成 1080x2400 混合行过滤器 PNG 对比（同一角标区域 `(149,522,193,566)`，角标红像素 1936/1936 一致）：旧纯 Python unfilter 加红像素统计约 1.51s，新 Pillow 惰性解码加红像素统计约 0.022s。该对比为合成样例与单次本机耗时，不代表真机整体耗时；未操作真实手机、ADB、正式库、真实 LLM 或发送真实消息，未实机验收。
