# BOSS 新职位批次工作流实施计划

## 2026-12-07 B2 会话联系人缺失修正

### 现象与合成复现

正式 CLI 实机前三次 verified send 返回成功；第 4 次 `open_job` 成功、`start_conversation` 返回 chats 页面成功，但随后 `records.save_conversation_start` 以 `conversation_contact_unavailable` 停止，固定招呼未派发。

用虚构值合成复现：列表引用只有 `title/company`，缺少 `recruiter`；已核验详情有 `tv_boss_name=林青`；聊天页只有公司副标题、没有联系人字段。修正前：

1. `start_conversation` 的聊天身份期望仍用 `ref.recruiter`（列表值，None），`_verify_chat_identity` 跳过空联系人，只比较公司；公司匹配后返回 `ConversationStartResult`，其 `ref.contact` 仍为 None。
2. `records.save_conversation_start` 的 `if not ref.contact` 防御触发 `conversation_contact_unavailable`，沟通已点击但无法落库。
3. 同一缺口还会接受聊天页与已核验详情不同的联系人：期望联系人为空时不做比较，错误联系人被当成成功对象；这不是唯一身份合同。

### 最小修正

- `actions/boss/messages.py::start_conversation`：使用 `_restore_detail_identity` 返回的已核验详情字段补齐身份基准：
  - `verified_recruiter = detail_fields["recruiter"] or ref.recruiter`，`job = detail_fields["title"] or ref.title`，`company = detail_fields["company"] or ref.company`。
  - 聊天身份期望使用 `verified_recruiter`；聊天页若显示联系人则必须与其一致，不同即 `identity_mismatch`（effect=true）。
  - 聊天联系人和详情招聘者都没有时，在返回前报 `identity_unavailable`（effect=true），不得返回无联系人“成功”对象。
  - 最终会话引用使用解析后的联系人和已核验 title/company。
- `records.save_conversation_start` 的 `conversation_contact_unavailable` 保留为持久化安全网；工作流既有 unknown 处理不变：沟通点击后出现身份错误仍把 conversation_start 决定记为 unknown、暂停且不重放。历史 unknown 决定不被修改或清除。
- 未修改 `_verify_chat_identity` 的唯一性阈值：联系人存在时仍要求一致，公司仍允许简称/全称互含；不因列表缺字段而放宽。

### 验证

- `python -m unittest tests.test_boss_messages -v`：40 方法通过。新增：
  - `test_start_conversation_resolves_contact_from_verified_detail_or_chat`：列表缺 recruiter、详情 recruiter 存在；聊天无联系人或有同人联系人时均返回 `contact=林青`，不再返回 None。
  - `test_start_conversation_rejects_contact_less_success_without_verified_recruiter`：列表/详情/聊天都没有联系人时报 `identity_unavailable`、effect=true，点击沟通一次后停止，不返回成功对象。
  - `test_start_conversation_rejects_chat_contact_different_from_verified_detail`：聊天联系人 `周岚` 与已核验详情 `林青` 不一致时报 `identity_mismatch`、effect=true。
- 修正前同一合成用例分别得到 `contact=None`、无异常成功、以及错误联系人成功；修正后全部符合上述合同。
- `python -m unittest discover -s tests -q`：220 tests OK。
- `git diff --check` 通过；仅离线合成测试，未操作手机、未连接真实库、未使用真实素材。

### 未覆盖边界

- 本轮未实机复验，也未读取旧 unknown 决定或真实库；历史 unknown 决定保持原状并继续阻止自动重放。
- 聊天页联系人字段的资源 ID 未扩展；若真实聊天页把联系人放在其他字段，已核验详情招聘者仍作为兜底，联系人仍须一致才视为唯一。
- 若详情和列表都没有招聘者、聊天页也没有联系人，B2 现在会安全失败而非落库；是否可从其他明确字段恢复需新的现场证据。

## 2026-12-07 人才经纪人角色与客户公司标签身份修正

### 复现与具体冲突字段

点击前后证据已确认点中正确职位，身份失败来自列表与详情对同一招聘者角色、客户公司的读取差异。用虚构值复现：

- 列表：`tv_position_name=合成职位甲`、`tv_employer=林青 · 人才经纪人`、`tv_company_name=星海客户公司`。
- 详情：`tv_job_name=合成职位甲`、`tv_boss_name=林青`、`tv_boss_title=代理机构 • 人才经纪人`、`tv_com_name=客户公司：星海客户公司`。

修正前有两个具体冲突：

1. **招聘者角色未被识别**：`_ROLE_WORDS` 没有“人才经纪人”，列表引用保留 `林青 · 人才经纪人`，详情 `tv_boss_name` 为 `林青`，`_identity_match` 对 recruiter 精确比较后返回 `identity_mismatch`。
2. **代理机构标题被当成客户公司**：详情缺少 `tv_com_name` 时，`_detail_values` 从 `tv_boss_title` 前段取公司，只排除了“猎头”，会把 `代理机构` 写入 company；滚动后出现 `tv_com_name` 时，`_read_detail` 的保留品牌分支又会用该值覆盖真正的客户公司。详情 `tv_com_name` 的 `客户公司：` 标签此前也未剥离，返回的是带标签文本。

### 最小修正

- `actions/boss/jobs.py`：`_ROLE_WORDS` 增加“人才经纪人”，列表/详情共用 `_normalize_recruiter` 去掉角色段。
- 新增 `_normalize_company`：只剥离明确的 `客户公司：`/`客户公司:` 标签并返回实际客户公司名，其它公司文本保持原样；列表 `tv_company_name` 与详情 `tv_com_name` 共用。
- `tv_boss_title` 公司回退仅在标题角色不是代理机构/人才经纪人/猎头时使用；中介方前缀不再作为客户公司。
- 滚动后保留已核验品牌的既有分支增加 `before.company` 非空条件，避免用“未知/代理机构”覆盖滚动后读到的客户公司。
- `actions/boss/messages.py`：聊天副标题“公司 · 角色”解析排除 `代理机构`/`人才经纪人`，避免把中介方当公司。B2 `start_conversation` 继续调用 `jobs._restore_detail_identity` 与同一 `_detail_values`/`_identity_match`，因此沟通前与 B1 共用相同身份语义。
- 真不同的客户公司（如 `客户公司：另一家客户公司`）或不同联系人（如 `周岚`）仍在点击沟通前返回 `identity_mismatch`，不因角色/标签规范化而放宽。

### 验证

- `python -m unittest tests.test_boss_jobs -v`：20 方法通过。新增：
  - `test_open_job_accepts_client_company_label_and_agency_recruiter_role`：虚构角色/客户公司标签结构，修正前 recruiter 冲突导致 `identity_mismatch`，修正后打开成功且 `company=星海客户公司`、`recruiter=林青`。
  - `test_read_job_detail_does_not_use_agency_header_as_company`：缺少 `tv_com_name` 时 `detail.ref.company` 不再是 `代理机构`，滚动后为客户公司。
  - `test_open_job_still_rejects_different_client_company_and_contact`：不同客户公司/不同联系人仍拒绝，单次点击后停止。
- `python -m unittest tests.test_boss_messages -v`：37 方法通过。新增：
  - `test_start_conversation_shares_agency_role_and_client_company_semantics`：B2 沟通前接受同一角色/客户公司语义，进入 `new_contact`，联系人/公司归一。
  - `test_start_conversation_rejects_different_agency_contact_or_client_company`：不同联系人/客户公司在点击沟通前拒绝。
- `python -m unittest discover -s tests -q`：217 tests OK。
- 本轮未操作手机、未读取真实文件；全部为虚构值与合成 XML。

### 未覆盖边界

- 只处理已观察到的“人才经纪人”角色和“客户公司：”标签；其他中介角色文案或公司标签仍需现场证据后再扩展，不按实例姓名硬编码。
- `tv_boss_title` 的前缀是否始终是中介方取决于角色段；未观察到的新版式不能据本规则推断客户公司。
- 尚未实机复验本修正；整体批次是否通过仍以实机结果为准。

## 2026-12-07 刷新候选点击定位与同次点击取证（open_job）

### 根因与可复现行为

列表刷新后存在两类失败，B1 的合成 XML 可分别复现：

1. **点击区域贴边被判为整卡不可见**：`_fully_visible_card` 原先把 `card.bounds`（整行）与列表视口比较，并要求上下各留 4px。综合列表的真实卡片行较高，行底被视口下缘截断时，即使实际点击目标 `tv_company_name` 已完整可见，也会触发滚动；滚动后列表可能刷新或位移，随后按旧视口重定位失败，表现为 `job_not_visible`。
2. **刷新后候选消失导致整批暂停**：刷新后的列表不再包含候选身份时，`open_job` 正确返回无副作用的 `job_not_visible`，但批次把它当作全局错误暂停；多次运行重复出现同类暂停。
3. **详情身份误判来自错误点击而非放宽核验**：当点击坐标与当前 XML 不一致而进入相邻职位详情时，严格详情身份核对会返回 `identity_mismatch` 并标记 `effect_may_have_occurred=true`；这是安全合同生效。本次不放宽标题/公司/招聘者比对，只减少错误点击与无谓滚动。

### 最小修正

- `actions/boss/jobs.py::_fully_visible_card`：有独立公司控件时用 `card.target_bounds` 参与可见性判断；公司点击区域完整位于列表视口内即直接点击，整卡被截断不再触发多余滚动。无独立点击区域（`target_bounds is None`）仍按整卡可见性。目标仍须唯一身份匹配且点击区域横向位于容器内。
- `workflows/boss/new_jobs.py`：新增 `vanished_ids`。仅当 `BossActionError.reason == "job_not_visible"` 且 `effect_may_have_occurred is False` 时，把该职位 ID 记入本批次跳过集合并 `continue` 重读列表；可能已点击的错误、`identity_mismatch`/`identity_conflict`、导航未知及其他错误仍立即暂停。该 ID 只在本次运行跳过，不改写职位事实或决定。
- `actions/boss/jobs.py::open_job` 新增可选 `evidence_dir`：按本次操作 ID 和点击次数（`attempt1`/`attempt2`）写入点击前列表 XML、截图、卡片/公司矩形、实际点击点、点击后详情 XML/截图与标注 HTML。取证读取失败只登记，不改变定位、点击或身份核验；未传入时不增加设备读取或文件。

### 取证路径

正式 CLI 原先只有 JSONL trace，没有同次点击的截图/XML/坐标配对。现在：

```powershell
python -m cli workflow new-jobs --serial SERIAL --manual --evidence-dir data/acceptance/<批次目录>
```

- 每个文件以 B1 `open_job` 的操作 ID 和 `attemptN` 命名，重试可区分；JSON 同时记录 `operation_id`、`attempt`、身份字段、`card_bounds`、`target_bounds`、`container_bounds`、`tap`、`screen_size`、页面类别/Activity 和最终 `outcome`。
- `*-before.html` 在点击前截图上叠加整卡（蓝）、公司点击区域（绿）和实际点击点十字（红），坐标按屏幕像素直接定位。
- 目录约定放在忽略的 `data/acceptance`；默认不传 `--evidence-dir` 时不产生任何取证文件或额外截图读取。
- 该路径用于下一次实机复验配对“点击前 XML/截图 + 目标矩形/点击点 + 点击后详情 XML/截图”；本轮未操作手机，真实设备上的身份冲突根因仍以配对证据为准，不按猜测修改匹配规则。

### 离线验证

- `python -m unittest tests.test_boss_jobs -v`：17 方法通过，新增覆盖：
  - `test_open_job_clicks_visible_company_target_on_clipped_row_without_scroll`：行被视口下缘截断、公司区域完整可见，点击前无 swipe，点击点为公司中心。
  - `test_open_job_relocates_refreshed_candidate_to_current_bounds`：旧视口引用 + 刷新插入新卡，按最新 XML 点击新坐标。
  - `test_open_job_reports_vanished_candidate_without_tapping`：刷新后候选不唯一匹配，返回 `job_not_visible`、无副作用、零点击。
  - `test_open_job_rejects_detail_with_different_identity_fields`：详情标题/公司/招聘者任一明确不同仍 `identity_mismatch`，单次点击、可能副作用保留。
  - `test_open_job_accepts_detail_company_full_name_for_list_abbreviation`：列表简称被详情全称包含时仍成功。
  - `test_open_job_writes_paired_click_evidence_when_requested`：按操作 ID/attempt 生成前后 XML、截图、标注 HTML 与坐标 JSON。
- `python -m unittest tests.test_cli.test_new_jobs_evidence -v`：1 方法通过，使用合成设备运行正式 `new_jobs_command`，证明 `--evidence-dir` 从 CLI 参数经 `run_new_job_batch` 进入 `BossActions.open_job`，最终由 B1 写出 `{operation_id}-attempt1` 前后 XML/截图、矩形、点击点、标注 HTML 和结果 JSON；点击点为公司矩形中心 (270,290)，批次在后续沟通前按无副作用身份错误暂停。
- `python -m unittest discover -s tests -q`：整合本地 main 后 212 tests OK（含 `tests.test_cli.test_main` 的 `--evidence-dir` 参数解析和上述 CLI 端到端用例）。
- 临时（ignored）`python -m unittest data.tmp_checks.test_job_vanish_continue -v`：1 方法通过，验证第一候选 `job_not_visible` 后只在本批次跳过，第二次 `open_job` 选择第二候选；后续 `identity_mismatch` 仍暂停。
- `git diff --check` 通过。

### main 整合与共存核对

- 基准：本任务开始时子目录分支 HEAD `8148a34`，本地 main `8d68822`，落后 49 个提交；整合过程中 main 又追加 `da8f816 docs: document unread workflow recovery design`，最终以 `da8f816` 为基准。先在保留分支 `backup/boss-card-fix-pre-main-20261207` 提交 `87e9450` 保全原改动，再从 `8d68822` 建立 `bin448482/boss-job-card-fix-main`、cherry-pick 后 rebase 到 `da8f816`，解决文档并发冲突，得到任务提交 `25f11d9`；main 历史完整保留（0 behind、2 ahead，`main` 是 HEAD 祖先）。
- 新版未读工作流/CLI、`llm/`、doctor 与既有测试随 main 保留；整合后全量 212 tests OK。
- 主目录未提交的 6 个文件未写入。只读核对：将 `git -C 主目录 diff HEAD` 在临时 worktree 上 `git apply --3way` 时，第二层设计说明干净应用；其余 5 个文件仅在已由本提交包含的相同语义段落/注释上产生冲突（措辞差异），无内容丢失。主目录可丢弃这些已被包含的代码/文档 hunk，只保留干净应用的设计说明改动。

### 未覆盖边界

- 本轮未操作真实手机，未用配对证据确认真机 `identity_mismatch` 的具体字段来源；不宣称批次通过。
- `evidence_dir` 会在点击前额外执行一次截图读取，属于诊断模式；默认关闭，实机复验需确认其不改变点击时序。
- `job_not_visible` 的跳过只在本批次生效；若列表持续刷新导致候选反复移动，批次可能继续跳过并在后续候选终止，不把该职位记为已处理或不存在。
- 公司控件是否始终是安全点击区域、详情身份字段在真实刷新中的差异，仍需下一次实机配对证据校准。

## 2026-12-05 底部截断卡片先滚动露出再点击（open_job）

本次最小改动：`open_job` 点击前用 `_fully_visible_card` 按身份重定位卡片，并以可滚动视口（rv_list）为可见范围，若卡片触及/越过视口上沿或下沿（含 4px 余量）判为未完整可见，则向下/向上滚动最多 3 次并重读核验，完整落入视口后才点击；仍不可见则报 `target_not_fully_visible` 不点击。点击后 3 秒内未进入详情（可能点击被 MIUI 输入注入偶发丢弃）则重读列表按身份重定位再点一次，仍不进入报 `detail_not_confirmed`。真机证据：`data/acceptance/20261205-210003-manual-batch-bb68bf` 中 job6 卡片 `cl_card_container=[22,2189][1058,2356]` 被 `recycler_view` 视口底(2356)截断导致 `open_job` timeout；同批 job7 在该修复下成功打开并发送。

离线验证：`python -m unittest discover -s tests -q` 184 tests OK；新增 `test_open_job_scrolls_clipped_bottom_card_into_view_before_tap` 覆盖底部截断先滚动露出再点击（1 次 swipe、1 次 tap、详情打开）。`git diff --check` 通过。


## 2026-12-05 沟通前详情回顶部复核与单职位复验

本次最小改动：B2 `start_conversation` 若当前详情身份缺字段/不匹配，沿最新XML的 `rv_list` 滚动容器向顶部滚动，最多5次，视口不变则停止；每次重读页面，仍须匹配原引用的全部职位/公司/招聘者字段，沿用B1已定义的公司简称全称兼容，不缩减为只比公司。顶部可直接完整核验时零滚动。B1不增加采集后无条件回顶部动作，B2自行恢复沟通所需状态，避免扩大采集路径。不能恢复到可核验身份时仍拒绝，不因底部沟通条固定可见而绕过校验。

离线验证：`python -m unittest discover -s tests -v` 181 tests OK；`python -m unittest data.tmp_checks.test_detail_top_recovery data.tmp_checks.test_notice_tab_landing data.tmp_checks.test_detail_company_roles -v` 12方法、25明确场景OK，其中新增4方法8场景覆盖JD缺字段恢复、多次滚动、顶部不滚动、公司简称/全称、不同职位/公司/招聘者拒绝、视口不变仍缺身份拒绝。输出 `data/tmp_checks/detail_top_existing_output.txt`、`data/tmp_checks/detail_top_temporary_output.txt`；未改已跟踪测试，临时脚本被忽略，`git diff --check`通过。

复跑前只读检查上次operation `2680392a5ce14936ba2cce084fd5db6c`：paused、action_count=0，conversation_start=failed/action_taken=0；pending_operation_ids和unresolved_job_decisions均空，无需更改历史记录。运行 `python -m data.tmp_checks.boss_single_send_live`，本次 **blocked/draft_present**：通知入口成功、jobs_visible/opened/saved=4/1/1，真实LLM调用1次成功，详情从下部恢复完整身份并核验成功，点击一次立即沟通并验证聊天身份，contacts_started=1/new_contact。send_text调用1次，但在输入法准备/输入/发送之前以draft_present返回effect=false，因此本轮LLM招呼未输入、发送控件点击0、greetings_sent=0。没有第2职位、未读处理、删除或自动重试，最终chat、`.chat.single.activity.ChatRoomActivity`，保留新沟通副作用现场。

正式库 `D:/0-development/orca/workspaces/job-agent/boss-new-job-batch/data/job_agent.sqlite3`，前后jobs/discoveries/conversations/messages=1/1/0/0→1/2/1/19。canonical职位已正确复用，没有新建第二职位；本次临时脚本继续使用records.save_job_discovery，现有语义按新operation保存发现，因此实际增加1条新运行发现，未达到任务希望复验不增加发现的口径，未删除/改写历史。19条均为conversation_start解析器的visible_at_conversation_start候选保存（12 image/7 text，全部direction=unknown），不是19条真实消息或本轮发送，0条new_outbound_verified；对照截图可见解析器将部分UI控件也作为候选的风险，真实消息容器与方向仍需校准，本任务未扩展修正。当前unresolved_job_decisions=1，本次已performed但未完成的沟通决定会阻止自动重跑，不能将其关闭后再次点击沟通。

证据 `data/acceptance/20261205-181224-single-send-d61f16`：`result.json`、doctor、各阶段图像/XML、`04-before-input.png/xml`、`send-1.xml`、`99-final.png/xml` 和 `device-9d3d476a18bf4dd681cb7f3d449ba4ff.jsonl`。已实际查看99-final截图，显示沟通后平台可见的已送达我方招呼（不是本次LLM文本，因为尚未输入/点击发送）、职位卡和底部灰色输入提示；XML EditText有11字符非空text，未暴露hint/hint-text/showing-hint，focused=false，导致现有草稿检查误阻塞的证据明确，但本次不清空字段、不硬编码将该文案当空、不重试发送。此前B0和身份失败与本轮结果独立保留；本轮B2进入会话已验证，输入法/本轮文本发送核验及整体工作流仍未通过。

## 2026-12-05 通知落地切换竞态修复及单职位复验

### 用户恢复BOSS并明确继续后的18:03单职位实测

协调端确认用户已切回BOSS并明确继续，运行 `python -m data.tmp_checks.boss_single_send_live`，本次结果 **blocked/identity_mismatch，未发送**。设备及绑定ready，程序先返回消息列表，再由通知入口和新职位tab核验成功；jobs_visible/opened/saved=4/1/1，真实配置LLM调用1次且成功返回非空招呼。`start_conversation` 在点击沟通之前的详情身份检查失败，`effect_may_have_occurred=false`；contacts_started=0、send_calls=0、greetings_sent=0，没有输入招呼或点击发送。没有处理第2职位或回复未读，未重试失败动作，最终保留job_detail、`.geekjd.activity.BossJobPagerActivity`。

正式库为 `D:/0-development/orca/workspaces/job-agent/boss-new-job-batch/data/job_agent.sqlite3`，本次前后 jobs/discoveries/conversations/messages 从0/0/0/0变为1/1/0/0；运行与失败沟通意图均已持久化，未记职位完成。证据目录 `data/acceptance/20261205-180328-single-send-a79880`，含 `00-initial`、`01-messages`、`02-new-jobs`、`03-detail`、`99-final` 图像/XML、doctor、前台元数据、result及 `device-5545448a978d4358bd16e23bca3900af.jsonl`；stdout只有状态计数/原因/路径，无招呼、职位正文或密钥。已实际查看 `02-new-jobs.png` 及 `99-final.png`，前者为新职位tab卡片，后者为详情下方公司与地图区域、底部沟通按钮仍在。

仅检查已保存XML发现：B1有限滚动后当前详情视口不再包含 `_detail_values` 所读的职位标题/招聘者字段，公司字段与列表存在包含关系；B2直接在该滚动后视口重核身份，因此返回identity_mismatch，不能据此说打开了错误职位，也不能绕过身份断言发送。trace证实 open_jobs/read_job_list/open_job均ok，start_conversation失败，完全没有send_text动作。本轮只修复并实证B0竞态，B2滚动后身份复核缺口另待协调端决定修正复验，真实发送/输入法恢复与整体工作流尚未通过。没有调用其他APP、修改系统设置、合并或释放worktree。

18:01本次复跑 `python -m data.tmp_checks.boss_single_send_live` 实际结果 **blocked/unexpected_initial_page**：唯一ready及绑定ready，但前台Activity `.ui.LauncherUI` 不属于BOSS，initial/final均unknown。本次未导航、未读取职位、未打开/保存、未调用真实LLM、未沟通/发送，计数均0；未连接业务库，故本次库计数未读取，不写为0。未截图或dump其他APP内容，证据目录 `data/acceptance/20261205-180112-single-send-80f5a2` 保存doctor、前台元数据、result及 `device-154158cd7db5419cbaa84bc5cd9b2495.jsonl`；没有本次BOSS截图/XML。未自行切换其他应用，等待协调端确认恢复BOSS后继续，未将此阻挡说成修复失败或发送unknown。上一轮正式库已存在，路径仍为当前worktree `data/job_agent.sqlite3`。

此前source_mismatch只依据通知点击后首帧前台Activity/来源，前台读取与UI dump跨越切换可能不同步。只读对照参考 `scripts/jobs/batch.py::_wait_for_new_job_list` 后，将本项目通知落地改为最多5轮、约12秒、间隔最多3秒且始终受调用方剩余预算约束的UI重读；不再用GeekInteractAllActivity作为唯一分支门槛。只在通知已点击的路径寻找唯一可点击新职位tab，最多点击一次，再核验可见卡片；保留既有独立“新职位”列表标签合同、无通知与多通知拒绝，纯推荐卡片不可冒充。标签缺失/歧义、稳定消息页或未加载卡片仍报告失败，不重放通知点击。

离线命令 `python -m unittest discover -s tests -v`（181测试OK），`python -m unittest data.tmp_checks.test_notice_tab_landing data.tmp_checks.test_detail_company_roles -v`（8方法、17明确场景OK），输出分别 `data/tmp_checks/notice_race_existing_output.txt`、`data/tmp_checks/notice_race_temporary_output.txt`；`git diff --check`通过。临时新增两方法四场景验证瞬时推荐/非interact帧随后稳定成功、稳定纯推荐及消息页拒绝；既有无通知、多通知拒绝与详情身份检查保留，未新增已跟踪工作流测试。真实单职位复验结果随后追加，不能把修复或离线全绿写成工作流通过。

## 2026-12-05 单职位真实发送授权后的配置预检

### 配置补齐后的本次真实执行：入口来源核验失败，未发送

协调端随后在当前worktree提供 `.env` 并明确正式库为 `settings.db_path=data/job_agent.sqlite3`，允许首次创建；仍由 `load_settings()` 读取，未复制或输出配置内容。执行 `python -m data.tmp_checks.boss_single_send_live`，唯一设备ready、绑定ready，doctor留存；先从当前列表返回消息页成功，再点击新职位通知，但 `open_jobs(new_notice)` 返回 `source_mismatch / effect_may_have_occurred=true`。这是本次导航未知，**发送结果为blocked（未派发）**，不是发送unknown：jobs_visible/opened/saved=0/0/0，真实LLM调用=否，沟通=0，send_calls=0，发送控件点击=0。按本次任何unknown保留现场约束停止，没有重试入口或处理第2职位。

本次正式库绝对路径 `D:/0-development/orca/workspaces/job-agent/boss-new-job-batch/data/job_agent.sqlite3`，首次创建；执行前后 jobs/job_discoveries/hr_conversations/hr_messages 均0，记录1条本次operation的paused终态，没有伪造职位/会话/消息。最终 `jobs`、Activity `.module.main.activity.GeekInteractAllActivity`，未赋予已核验new_notice来源。已实际查看 `data/acceptance/send-preflight-view/initial.png` 和本次 `99-final.png`：图像可见特殊职位列表及新职位tab，通知打开后的卡片有变化；不据截图反推程序来源合同通过。trace确认 open_messages成功、open_jobs来源核验unknown，没有start_conversation/send_text。失败发生在通知落地后的来源判断，确切瞬时页面变化原因未定，不据历史输入注入日志归因权限。

新证据目录 `data/acceptance/20261205-175308-single-send-58cbea` 含 `result.json`、`doctor.local.json`、`00-initial.png/xml`、`01-messages.png/xml`、`99-final.png/xml`、前台元数据及 `device-02930fb131ca436fa7004e7a7cecdfa6.jsonl`。result中的status=unknown描述导航副作用不明，不是消息已尝试发送；本段明确区分。本次脚本仅在忽略目录，禁止未授权自动复跑；生产代码未修改，发送/LLM/输入法恢复及整体工作流仍未实测通过。配置阻塞的历史记录如下，未覆盖为当前状态。

用户授权仅1个新职位真实招呼，要求配置LLM与正式项目库。基线 `a4ab480`，本次实际结果为 **blocked / llm_config_missing**，没有进入设备阶段；真实LLM未调用、沟通与发送未点击，jobs_visible/opened/saved均为0。最终页面未观察，未据历史截图推断当前页面，没有新截图/XML。

`load_settings()`确认当前worker根目录无 `.env`，LLM地址、模型、密钥均为空；默认 `settings.db_path` 解析到 `D:/0-development/orca/workspaces/job-agent/boss-new-job-batch/data/job_agent.sqlite3`，文件不存在。向协调端询问配置路径后收到协调端已停止、需自行判断的系统消息；只读 `git worktree list --porcelain` 确认主工作区 `D:/0-development/works/job-agent`，再经 `load_settings(主工作区/.env)` 确认同样无配置，默认主工作区库 `D:/0-development/works/job-agent/data/job_agent.sqlite3` 也不存在。本次没有读取其他项目配置、复制凭据、猜测库位置或创建空正式库，库 jobs/discoveries/conversations/messages 计数均为未读取（不能写成0）。

可复跑命令 `python -m data.tmp_checks.boss_single_send_preflight`，仅做配置存在性/LLM校验和库路径存在性检查；输出与记录不含配置值、聊天或职位正文。证据为忽略目录 `data/acceptance/20261205-175016-single-send-preflight/result.json`，临时脚本也被忽略。本次仅文档变更，未修改生产行为；需要现有有效配置文件位置及正式库相对路径基准后才能继续已授权单职位实测，不以隔离库或固定话术替代。此前只读通知入口与3职位采集结果保持独立，发送及整体工作流尚未实机验证通过。

## 2026-12-05 通知来源与详情身份字段修正

协调端独立实测已证实raw adb及本项目device.tap可打开通知和职位详情；停止主机ADB对照线。不能把此前无跳转或历史单条注入日志扩展为本次系统权限根因。真实入口缺陷是通知落地“综合推荐”容器时来源误判/拒绝，以及新职位标签不暴露selected，不能仅凭该页标题决定RECOMMENDED。

最小B0修正：仅在唯一“发布了新职位”通知点击进入GeekInteractAllActivity后，定位唯一tv_tab_name“新职位”的明确可点击祖先，按本次XML中心单击一次；最多5读/约12秒等待可见职位卡，然后记录NEW_NOTICE。无唯一标签报new_job_tab_unavailable，选中后无卡报job_list_not_loaded；纯推荐流、无通知、通知失效等原边界保留。独立页面识别不制造来源。该综合列表无底部消息tab，因此从它返回消息使用一次BACK并核验；详情起点先回列表再回消息，每段独立核验。

首次修正实机目录 `data/acceptance/20261205-172623-readonly-ea35ff`，通知/标签实际坐标分别(515,563)/(539,331)，program_navigation_success=true，jobs_visible=4、opened=1、saved=1、returns=1。第二职位identity_conflict，最终停详情，未继续导航。独立库jobs/discoveries=2、conversations/messages=0；当前视觉实际查看01-new-notice-list.png、job-1-detail.png及99-final.png，确认入口/详情均已生效，不再认定输入失败。此前 `172511-readonly-fd18f4` 仅起点返回target_unavailable、没有触摸，与成功入口分开记录。

只读再采当前详情，`data/acceptance/20261205-173006-manual-list-2e6f29/current.png/xml`已实际看图。对比第二职位发现、tap-4.xml及99-final.xml：标题、雇主品牌、招聘者在列表与打开详情均一致；冲突仅为滚动后tv_com_name工商名与滚动前tv_boss_title品牌不互含，JD非空且完全相同。最小修正仅在这两个明确不同来源字段及相同JD锚点成立时，保留已核验雇主品牌，不推导品牌/法人别名；JD改变或显式公司字段冲突仍拒绝。

随后 `data/acceptance/20261205-173247-readonly-6a27d4` 再次入口成功、opened/saved/returns各1，第二职位遇到另一identity_mismatch。只读已保存图树核对：标题/招聘者完全相同，详情公司含“客户公司”前缀，完整包含列表公司；当前视觉实际查看99-final.png，未误开相邻卡。落实已有公司简称/全称兼容规则于详情初始核验，不更改列表候选唯一匹配，不忽略招聘者冲突。`173146-readonly-0535a0` 为中间详情起点两段返回缺口的失败记录，未发送；各失败现场和独立验收库完整保留。

临时离线命令 `python -m unittest data.tmp_checks.test_notice_tab_landing data.tmp_checks.test_detail_company_roles -v`，6方法、13参数场景（通知8、身份5）覆盖真实XML、通知后明确tab、缺/重复tab、无卡、列表/详情起点返回、品牌与工商字段、不同JD、显式公司冲突、客户公司前缀及不同招聘者。脚本、SQLite与证据均在ignored data；181现有测试通过，输出data/tmp_checks/notice_identity_unittest_output.txt；不提交工作流测试。实机可复跑脚本 `python -m data.tmp_checks.boss_readonly_device_acceptance` 只读load_settings、使用独立SQLite，每次输入后留图树，最多3职位，绝不沟通发送或调用业务LLM。

最终只读实机复验 `data/acceptance/20261205-173542-readonly-b95187/result.json`：status=read_only_checked、reason=readonly_collection_complete、program_navigation_success=true、jobs_visible=4、jobs_opened=3、jobs_saved=3、returns_verified=3。独立acceptance.sqlite3核对jobs=3/discoveries=3，有非空详情3条，conversations/messages=0；operation纯采集completed=0，不计批次成功。最终jobs/new_notice，Activity=GeekInteractAllActivity；当前视觉实际查看该目录99-final.png及job-3-detail.png，确认最终新职位标签及第三详情。完整每步PNG/XML与trace device-548fedf076d9482d95cef87bc4d607ef.jsonl保留；实际导航tap为通知(515,563)、标签(539,331)、三张按实时身份重定位的公司区域(234,636)/(234,1185)/(143,1734)，不是复用历史坐标。列表返回后内容可变化，open_job仍重新读取并匹配职位身份。

本阶段仅“通知导航→读取→3职位打开/保存/返回”实测成功，尚待协调端/用户验收；沟通、发送、真实业务LLM及整体工作流均未测，不宣称整体通过。合理限制：品牌保留依赖相同非空JD锚点，不凭该证据建立跨公司别名；详情范围仍partial，不宣称已抓全文；无稳定ID时依赖已唯一重定位的标题/公司/招聘者，证据不足仍unknown。未更改系统设置、正式业务库、参考项目、真实.env或模型配置；不合并、不释放、不回收，保留现场等待下一阶段发送授权。

## 2026-12-05 消息页通知单击与主机ADB对照

实机仍未通过。用户指出同一手机在参考项目可以运行，因此历史单条输入注入失败不能直接归因为系统权限，也不构成要求用户修改安全设置的依据。本轮未改权限、系统设置、生产代码、真实.env或模型配置，未启动参考业务流程；沟通、发送、业务LLM均为0。

只读doctor、截图、XML和前台采集确认当前已为MainActivity/messages，不再是此前GeekInteractAllActivity职位列表。当前视觉实际查看 `data/acceptance/20261205-170423-manual-list-216c4b/current.png`：新职位通知在消息列表第一行；标题tv_name bounds=(228,534,802,593)，中心(515,563)，标题clickable=false/enabled=true，父行bounds=(0,489,1080,700)、clickable=true/enabled=true。未见可见覆盖层；XML只有一个窗口根，标题中心覆盖的clickable节点仅父行，但这不能证明事件分发或排除不可见拦截。详细脱敏结构见同目录notification_geometry.json。历史(234,636)是职位列表公司节点坐标，并非通知点击坐标；当前该点在通知摘要区域和父行内、标题外，不能跨页面比较后宣称已找到历史根因。现有通知定位helper对此真实XML返回((515,563),)，无需改成固定坐标。

协调端明确授权一次通知验证后，再采集 `data/acceptance/20261205-170646-manual-list-15328a/current.png` 并实际看图确认消息页。执行 `python -m data.tmp_checks.boss_notice_probe`，证据 `data/acceptance/20261205-170733-notice-probe-3dca62`：按该次最新XML重新定位标题中心，仅一次 `adb -s <bound_serial> shell input tap 515 563`，UTC09:07:46.570339–09:07:46.797530，serial_matches=true、shell=false、returncode=0、stdout/stderr长度均0。等待6秒后保存after.png/xml及前台，当前视觉实际查看after.png，仍MainActivity/messages；系统输入日志差集0、新增注入失败0。没有新失败日志不等于注入成功，不能确认触摸已命中或到达BOSS；本次通知入口导航失败，未循环点击。before/after图树、result.json及device-eed830b15792498a9777fa07f016bdec.jsonl完整保留；详情打开、详情入库、返回均未测。

只读逐行比较参考scripts/core/adb.py的run_adb/_run_transport/select_device/tap_bounds与本项目device/actions.py、android_adb.py：默认输入均为argv数组 `adb -s serial shell input tap x y`，无显式display覆盖、无shell字符串转义；参考显式UTF-8、check=True，本项目默认文本解码、check=False后自行检查退出码，不能据此解释本次ASCII且返回0的输入差异。参考可选60ms同点swipe不是默认自动降级，本轮不再执行无差异A/B重复点击。公开scripts定向搜索未发现ADB路径或PATH修改；未读取参考私有配置、凭据、模型配置、业务库。

可复跑主机检查 `python -m data.tmp_checks.compare_adb_host`，只执行主机version，无设备命令；证据 `data/acceptance/20261205-170955-host-compare/result.json`。本项目load_settings().adb_path与参考公开默认adb分别在各自cwd执行，实际Installed as均为 `D:/0-development/Android/Sdk/platform-tools/adb.exe`，版本1.0.41 / 36.0.0-13206524，SHA-256均为1e1c2280b90b3f01ad84cd8df4858b1b1995012814f3ca8893bcc3ba3848edec。当前PATH还发现scrcpy附带ADB，但本轮解析未选它；本进程无ADB_SERVER_SOCKET、ANDROID_ADB_SERVER_PORT、ANDROID_SERIAL、ADB_VENDOR_KEYS覆盖项（不输出环境值）。这是当前Windows/Python3.13进程的同环境对照，尚不知道用户所称参考项目正常运行会话的真实环境，不能冒称已排除所有运行环境差异。

当前连接/绑定、只读取证和单次命令派发成功；通知业务导航失败，未确认根因，整体工作流未通过。最终现场保留消息列表，未进入其他应用；未新增跟踪工作流测试，仅文档更新，git diff --check通过。需下一步以参考正常运行会话的实际ADB路径/启动环境作进一步对照，或另行明确授权具体实验；不凭未证实原因修补代码，不合并、释放或回收worktree。

## 2026-12-05 用户“再试试”后的独立单次复验

用户再次授权仅只读职位导航，worker保持自己的9d4c607基线和干净工作区，未同步协调端主工作区变化、未丢弃代码。重读任务指南后运行现有doctor和新截图/XML/前台取证：`python -m data.tmp_checks.boss_transport_forensics`，目录 `data/acceptance/20261205-164440-transport-c434d9`；唯一ready设备、绑定匹配，doctor的ADB/连接/绑定三项ok，前台仍GeekInteractAllActivity。当前视觉实际查看该目录before.png，确认明确新职位列表、未锁屏；有效尺寸及PNG仍1080×2400。历史注入失败计数177仅作历史背景，不作为此次点击结果。

随后按本轮最新XML的公司节点重新定位，执行一次 `python -m data.tmp_checks.boss_injection_probe`，目录 `data/acceptance/20261205-164524-injection-probe-07054b`。最新公司bounds再次恰好为[55,610][413,662]，点(234,636)是重新解析结果而非使用旧坐标。真实子进程审计UTC 08:45:35.688303–08:45:35.901422，argv为 `adb -s <bound_serial> shell input tap 234 636`，serial_matches=true、shell=false、returncode=0、stdout_length=0、stderr_length=0；只有一次触摸。

立即保存after.png/xml/前台，当前视觉实际查看该after.png，仍同一职位列表；前后XML的职位字段和bounds一致，rotation均0。此次输入系统日志差集为0、新增注入失败数0，和历史08:38实验新增1条失败不同；不把此前失败当作本次结果，也不把没有新日志当作注入成功证明。实际结果仍是点击未观察到详情导航；没有成功打开详情，因此没有继续其他职位、详情保存或返回，也未触及正式业务库、系统权限/设置、沟通、发送、其他应用或业务LLM。

本轮成功项为设备连接/绑定、只读取证和一次实际命令派发；失败项为详情导航未确认，未测项为详情保存/返回、程序通知入口和整体工作流。最终现场保留jobs/source=null，人工新职位来源由截图独立记录。证据result.json及trace `device-4af76027b6ff4160b28833b9af445c41.jsonl` 均在上述新目录，与历史证据不覆盖。仅更新记录，没有新增生产修正或工作流测试，未重复无关单测，git diff --check通过；不合并、释放或回收worktree。

## 2026-12-05 系统输入注入失败的关联证据

阶段仍未通过。继续只读诊断，未换坐标盲点、未改系统设置、未沟通发送或调用业务LLM；本轮没有详情打开/保存/返回成功，不能宣称开发交付即实机通过。

逐行只读比较参考 core/adb.py run_adb（87起）、tap_bounds（249起）与本项目 device/actions.py tap（98起）、android_adb.py _run_adb（113起）/绑定transport（401起）：两者最终均用参数数组 `adb -s serial shell input tap x y`，无shell字符串拼接；参考显式encoding=UTF-8，本项目文本模式默认解码，此差异不改变本轮ASCII输入命令。本项目绑定serial来自唯一ready清单；原先trace的调用层计数和ADB退出0均不足以证明注入已生效。

新增本机临时只读取证脚本 `python -m data.tmp_checks.boss_transport_forensics` 在真正 subprocess.run 外围原样审计argv、shell、完成状态，仅把serial脱敏，不打印配置值；已有读取仍复用绑定设备接口。首轮证据 `data/acceptance/20261205-163539-transport-1c43bb`：doctor三项ok，绑定与选择一致；UTC 08:35:39.581–08:35:45.497 夹拍before.png / current.xml / after.png，前后同GeekInteractAllActivity，PNG与有效screen均1080×2400，当前视觉已查看两幅截图，确认同一新职位列表与XML区域，无可见遮挡；截图含状态栏时间变化，不假称同一毫秒。输入相关系统tag日志有176条历史注入失败，尚不以历史计数证明本轮动作失败；未存放日志正文。第二轮目录 `20261205-163632-transport-4bd9a8` 只读提取脱敏原因 `Input event injection from identity=redacted failed`。

在上述发现后执行一次明确职位导航关联实验：`python -m data.tmp_checks.boss_injection_probe`，证据目录 `data/acceptance/20261205-163755-injection-probe-1b9bd6`。最新XML结构定位公司bounds [55,610][413,662]，整卡/屏幕范围校验通过，实际点 (234,636)，未使用固定职位标题或历史bounds；不是多坐标试探。真实subprocess审计记录UTC 08:38:10.748988–08:38:10.930984，argv `adb -s <bound_serial> shell input tap 234 636`、serial_matches=true、shell=false、returncode=0、stdout_length=0、stderr_length=0。before/after截图、XML、前台分别留存，after.png已由当前视觉查看，仍同新职位列表。

该次触摸前后对输入系统tag的带epoch日志做本地差集（不清空日志、不改设置）：恰好新增1行，恰好1行 `Input event injection from identity=redacted failed`，期间脚本只派发一次触摸；结果与真实命令时间窗口关联。说明本轮输入在系统注入层报告失败，不是仅BOSS目标跳转未确认；目前未确定更具体的拦截原因，不断言必为某个权限开关。历史注入失败也可能包含其他时段，不能逐条归因于本项目。

完整元数据与脱敏argv在result.json，trace为device-2c3438e664df4b74ba98ed4721c0c3c0.jsonl。最终jobs/source=null（新实例不冒称自动核验new_notice），人工截图来源仍单独记录，程序通知入口未测；未更改生产代码，没有理由重复全量单测，文档diff检查通过。当前需协调端与用户推进系统侧输入检查，若涉及新增权限或设置必须先明确授权，不自行启用USB安全调试、触摸可视化或其他系统开关；等待期间不继续试点。

## 2026-12-05 公司区域与实际派发坐标校准

状态：代码/临时检查完成；列表读取和发现保存实测成功，详情打开失败，详情保存/返回、程序通知入口与整体工作流仍未通过；未执行沟通、发送或真实业务 LLM。用户允许在新证据基础上复验只读导航，沟通/发送/删除 unknown 不重放的规则不扩大为禁止常规导航复验。

本轮先只读 doctor，ADB/连接/绑定均 ok；当前视觉实际查看 `data/acceptance/20261205-162117-manual-list-903b1a/current.png`，确认仍为人工到达的新职位标签，没有遮挡公司区域的可见浮层；Activity 为 GeekInteractAllActivity，XML rotation=0。首次验收脚本只继承人工截图来源，不声称程序通知入口成功。

只读源码依据：参考 `scripts/jobs/enroll.py` 的 visible_job_cards 107、company_bounds 137、listing_viewport 166、card_fully_visible 177、open_item_step 385/408；每次最新 XML 按资源ID读取 clickable 祖先内字段，卡片完整可见后点击公司矩形。参考 `scripts/core/uitree.py` get_bounds 9/descendants 17/clickable_text 31 及 core/message_list.py parse_message_list 297 提供边界、祖先和消息行定位；`scripts/jobs/batch.py` return_to_list 155、_navigate_to_job_tab 208、通知标题 296–313 表明返回后重读、底部导航点明确祖先、通知点标题避开头像死区。未复制旧架构、凭据或业务库，也未重试通知。

实际坐标记录纠正此前报告：此前“标题中心 (388,521)”只是代码意图与 XML 推导，不能认为已派发。真实 `recycler_view` 直接子节点是无resource-id的 clickable LinearLayout，其内才是非 clickable cl_card_container；先前只匹配行自身ID，target_bounds 未生效，实际点整行中心 (540,695)。首次本轮验收 `data/acceptance/20261205-162212-company-readonly-90c09e/result.json` 记录了该值，tap-1.png/xml 与前后截图证实没有进入详情。

最小修正只把当前结构识别改为查行后代，并按当前公司节点取目标；仍每次用职位身份重定位唯一当前卡片，保留整卡可见性和详情身份断言，不固定标题或索引，不复用旧 bounds。修正后 `data/acceptance/20261205-162513-company-readonly-0e6840/result.json` 记录真实公司中心 (234,636)，tap-1.png/xml（已由当前视觉查看）仍原列表，90秒 timeout。随后仅在临时脚本按参考 core/adb.py tap_bounds 249 的同点60ms swipe 通道诊断同一结构定位公司区域，`data/acceptance/20261205-162730-company-event-7e560c` 的 tap-1.png/xml（已由当前视觉查看）仍原列表，30秒 timeout；未堆叠不同坐标试探，未把该通道写入生产或增加自动重试。

三次独立验收库各 jobs=1/discoveries=1、conversations=0/messages=0、completed=0；各读到4卡（3完整、1底部不完整），打开/详情保存/返回均0。每次只有一次明确导航输入，首次和第二次 trace 的 tap 公共层/内部层各记录一次，不是两次点击；第三次是一次同点 swipe。动作后立即截图/XML，随后只读观察。trace 分别为 device-50d06edcbd8e4681956444d08fd8431b.jsonl、device-bde0ddb3e44941ad857798ed962a085a.jsonl、device-e4f010437673489aa624fcecc63816f7.jsonl。ADB输入返回0、stdout/stderr为空，不能把这当作业务导航成功。

视口诊断仅观察现有 get_screen_size 的 wm size/dumpsys input 结果：物理、逻辑、截图尺寸均1080×2400，displayId=0、orientation=0、logicalFrame=physicalFrame；DispatchEnabled=true、DispatchFrozen=false，未发现缩放/旋转不一致证据。不据此宣称触摸已被BOSS接收或不存在不可见拦截。最后只读doctor三项ok，前台仍原Activity，最终证据 `data/acceptance/20261205-163033-manual-list-f7666c/current.png/xml`；新actions实例 source=null，本轮new_notice仅为已记录人工截图来源继承。剩余无跳转根因未证实，不宣称通知失效或工作流通过。

可复跑离线回归：`python -m unittest data.tmp_checks.test_manual_list_structure -v`，3方法通过，来源3参数场景、动态标题3参数场景及保存真机XML结构回放，验证实际公司目标而非行中心；181现有测试通过，输出 `data/tmp_checks/company_target_unittest_output.txt`，git diff --check通过。只读实机脚本为 `python -m data.tmp_checks.boss_company_readonly_acceptance`；临时事件诊断为 `python -m data.tmp_checks.boss_event_readonly_acceptance`；运行必须重新核对当前截图来源，脚本所记录人工来源不是跨会话自动证明。证据和临时测试均被data忽略，不新增跟踪工作流测试，不修改真实.env或模型配置，不合并或回收。

## 2026-12-05 手动列表现场校准与只读实测补充

状态：代码/临时检查完成；只读列表读取与发现保存已实测，详情打开失败，发送与整体工作流未实机验证。用户手动进入列表，不代表程序入口导航成功。

截图视觉确认前台 `GeekInteractAllActivity`、“综合推荐”标题下“新职位”标签选中；XML 标签 selected/checked 均为 false，标题中“推荐”导致旧分类误认 recommended，旧 B1 只识别 rv_list/clickable 行而不支持现场的 recycler_view/cl_card_container/boss_job_card_view。修正后该页面识别为 jobs，来源不凭标签存在猜测；仅继承已核验来源。本次临时脚本显式记录人工进入及截图核验来源，不添加自动入口成功记录。卡片读取支持现场结构，标题矩形作点击目标，整卡可见性及身份核验保留。

旧通知 XML 推导标题中心为 (515,563)，在旧截图通知标题区域内；当前首卡标题 XML 推导中心为 (388,521)。trace 未记录坐标，以上是源码和保存 XML 推导值，不冒称实际注入坐标证据。旧通知点击未跳转的根因尚未证实，不认定通知失效；本次没有退出列表或重试通知。

只读 doctor 的 ADB/连接/绑定三项均 ok；截图、XML、前台状态在 `data/acceptance/20261205-161137-manual-list-4e76ee`，修正后失败现场及再诊断在 `data/acceptance/20261205-161652-manual-list-0a686c`。两次截图经当前视觉能力与 XML 交叉核对，均为新职位标签，截图仅作证据。

复验命令：`python -m data.tmp_checks.boss_manual_readonly_acceptance`，临时脚本使用 load_settings 与绑定设备，独立库和完整 trace 在 `data/acceptance/20261205-161435-manual-readonly-6a9a47`。结果：4 张当前可见卡片（含 1 张底部不完整卡片）；首卡发现入库 jobs=1/discoveries=1；标题点击一次后 90 秒未观察到详情，timeout/effect_may_have_occurred=true；详情打开/详情保存/返回核验均为 0，随后停止并保留现场。最终 jobs/new_notice 是本次人工截图来源的继承值；新实例自动识别 jobs/source=null，未把普通推荐冒称新职位。`99-final.png/xml` 与 `result.json` 保存实际结果；trace 为 `device-cc429ab080fc4527aeb12594d4fad188.jsonl`，同一次 tap 在公共操作和内部命令各有一层记录，不是两次点击。无 swipe、输入法准备、输入、沟通、发送或 LLM；验收库 conversations/messages=0。纯发现保存不算批次成功，completed=0。

临时匿名结构回归命令 `python -m unittest data.tmp_checks.test_manual_list_structure -v`：2 方法、来源标签 3 个参数场景通过；验证来源不猜测、非 clickable 卡片读取与仅点击标题。全量 `python -m unittest discover -s tests -v` 为 181 tests OK，输出 `data/tmp_checks/manual_list_unittest_output.txt`；`git diff --check` 通过。代码提交 f7ad838；证据和脚本全部在 ignored data，不新增跟踪工作流测试。程序通知导航、详情打开/保存/返回、沟通发送和整体工作流仍未通过，不合并或回收 worktree。

> 用途：实现参考项目 `skills/handle-new-job-batch` 对应的 BOSS 一次性新职位批次。流程是：导航到新职位列表，依次打开新职位，保存职位记录，开启沟通并发送招呼，处理完或安全停止后关闭批次。只做这一个工作流。

- 日期：2026-12-05
- 状态：代码/临时检查完成，未实机验证。
- 参考：只读 `D:/0-development/works/android-job-application/skills/handle-new-job-batch`、`scripts/job_search/runner.py`、`scripts/jobs/batch.py`、`scripts/jobs/enroll.py` 和 `scripts/jobs/batch_store.py`。
- 平台：BOSS 专属。
- 依赖：D0–D3、B0 导航、B1 职位读取；本任务已补 B0 新职位通知入口与 B2 沟通/发送离线实现。
- 测试规则：开发期单元测试作为临时本地文件，不提交到项目；工作流是否通过只以实机验证结果判断。

## 1 范围

一次调用对应一次新职位突发批次：

```text
前置检查 → 探测新职位通知 → 打开新职位列表
→ 依次读取职位卡片、打开详情、保存记录
→ 取得固定招呼 → 点击沟通 → 发送招呼 → 核验
→ 返回列表继续，直到目标完成、列表到底或安全停止
→ 关闭批次并报告
```

明确不做：

- 不逐职位做“是否投递”的 LLM 评估。参考实现里 `new_job` 模式没有这一步；推荐卡选择属于另一条推荐流程。
- 不扫描/回复未读 HR，不清理会话，不做定时或跨平台通用流程。
- 不做逐职位招呼模板；批次发送一条通用固定招呼（可由本机画像 `new_job_greeting` 覆盖），不调用 LLM。
- 结果未知时不重试同一职位或同一批次。

## 2 参考实现的真实流程

| 参考位置 | 实际行为 |
|---|---|
| `job_search.runner._run_jobs` | 检查授权、冷却、额度、残留批次后调用 `jobs` 阶段 |
| `jobs.batch.run_job_stage` | `probe_new_job_notification`：只在消息列表只读查找“发布了新职位”；没有就 `skipped/no_notification` |
| `jobs.batch.run_batch` | 新建批次，循环读取职位列表；没有卡片时打开通知或兜底职位 Tab |
| `jobs.enroll.open_item_step` | 点击完整可见的职位卡片，打开详情并写入待采集记录 |
| `jobs.enroll.capture_step` | 保存 `jobs`、列表别名和职位发现；已沟通/已投递/等价职位会跳过 |
| `jobs.enroll.continue_step` | 重核详情身份，点击“继续沟通/立即沟通”，确认进入聊天后发送资源正文 |
| `jobs.batch_store.complete_job` | 沟通和发送确认后原子登记完成、更新批次计数；达到目标写冷却 |
| `jobs.batch._monitored_batch` | 安全停止时关闭批次；需要人工核对时保留活动批次，不盲关 |
| `jobs.copy.resource` | LLM 只负责生成并校验招呼/资源正文，不决定是否打开职位 |

关键结论：**没有“逐个职位评估是否合适”的步骤**。批次按列表顺序处理新职位，只有去重、已沟通、已投递、黑名单、身份不符、设备异常等分支会跳过或停止。

参考实现还在每完成 2 个职位后做一次只读未读角标检查，发现新未读就安全让位。该检查属于未读流程的交叉行为，本工作流暂不纳入；如需要，再单独加回并实机验证。

## 3 当前能力与缺口

| 能力 | 当前状态 | 影响 |
|---|---|---|
| D0–D3 设备接口 | 已实现，部分实机验证 | 可使用 |
| B0 导航/打开消息 | 已实现并只读冒烟 | 可使用 |
| B0 新职位通知入口 | 已实现通知探测、来源核验、列表内续跑和 `no_notification` 识别；仅离线检查 | 真实通知控件与入口跳转待实机验证 |
| B1 职位列表/详情 | 已实现并只读冒烟 | 可使用 |
| B2 开启沟通/发送 | 已实现详情/会话核对、真实新职位确认文案、单次文本发送、输入后消息序列基线及失败/发送中状态检查；仅离线检查 | 真实输入法、控件、消息 ID/时间证据及发送状态标记待实机验证 |
| 数据库 | 表结构可用 | 可直接记录 |
| 固定招呼 | 使用通用默认句，可由本机画像 `new_job_greeting` 覆盖；不调用 LLM，也不要求 `LLM_*` 配置 | 仅离线 CLI 检查；真实发送未在本轮验证 |

完整工作流代码已补齐上述缺口；代码与离线临时检查完成，仍须协调端独立验收并后续实机验证。

## 4 主流程

```mermaid
flowchart TD
    A[开始] --> B{设备/配置/额度/冷却}
    B -- 不通过 --> S[skipped<br/>不创建批次]
    B -- 通过 --> C[只读探测新职位通知]
    C -- 无通知 --> S2[skipped / no_notification]
    C -- 有通知 --> D[打开新职位列表]
    D --> E[读取当前视口卡片并登记发现]
    E --> F{还有未访问卡片?}
    F -- 否 --> R{滚动后列表变化?}
    R -- 是 --> E
    R -- 否 --> Z[关闭批次 / no_more_jobs]
    F -- 是 --> G[打开职位详情]
    G --> H[保存职位、别名、发现]
    H --> I{详情身份一致?}
    I -- 否 --> P[paused<br/>保留现场]
    I -- 是 --> J[取得固定招呼]
    J -- 文案校验失败 --> P
    J -- 通过 --> K[点击继续/立即沟通]
    K --> L{确认进入目标聊天?}
    L -- 否 --> P
    L -- 是 --> M[发送招呼]
    M --> N{发送结果核验}
    N -- 未知 --> P
    N -- 成功 --> O[登记完成并返回列表]
    O --> O2{达到批次目标?}
    O2 -- 是 --> Q[completed<br/>写冷却并关闭]
    O2 -- 否 --> E
    P --> T[保留批次现场<br/>不自动重试]
    S --> U[输出报告]
    S2 --> U
    Z --> U
    Q --> U
    T --> U
```

## 5 步骤合同

通知来源、职位详情、开启沟通、发送招呼和返回列表的视觉判据见[两个工作流的 LLM 截图审核点](BOSS直聘_两个工作流的LLM截图审核点.md)第二节。

| 步骤 | 调用 | 成功依据 | 失败/停止 |
|---|---|---|---|
| 前置检查 | `get_state`、设备/配置检查、冷却/额度查询、残留批次核对 | 设备 ready、配置有效、允许运行 | `skipped` 或 `paused` |
| 探测通知 | `open_messages` → 只读识别“发布了新职位” | 找到唯一通知 | 无通知 `skipped/no_notification` |
| 打开列表 | 点击通知进入新职位列表 | 到达职位列表并读到卡片 | 入口失效或页面不符 → `paused` |
| 读列表 | B1 `read_job_list` / `scroll_jobs("down")` | 返回当前视口 | 空列表、骨架、连续无变化分别处理 |
| 选卡片 | 跳过已访问、已存在、已沟通/已投递卡片 | 找到下一个可打开卡片 | 无可处理卡片 → 滚动或关闭 |
| 开详情 | B1 `open_job(ref)` | 详情身份与卡片一致 | 打不开/身份不符 → `paused` |
| 保存 | 写 `jobs`、`job_listing_aliases`、`job_discoveries` | 事务成功 | 写库失败 → `paused`，不继续点击 |
| 取得固定招呼 | `compose_greeting(profile)` | 画像覆盖值或通用默认句，非空且单行 | 文案为空/跨行/超长 → `paused`，不开启沟通 |
| 开启沟通 | B2 `start_conversation(ref)` | 进入目标聊天，能看到“由你发起的沟通”、职位名、公司名 | 未确认 → `paused` |
| 发送招呼 | B2 `send_text(ref, greeting)` | 页面出现新增我方消息 | 结果未知 → `paused`，不重发 |
| 登记完成 | 写完成决定、更新批次计数 | 计数成功 | 失败 → `paused`，保留现场 |
| 返回列表 | `return_to("jobs")` | 看到职位卡片 | 回不到列表 → `paused` |
| 关闭批次 | 完成/安全停止时收尾 | 批次终态可核实 | 存在未核实动作时保留活动批次 |

## 6 批次状态与“关闭”

本工作流用一次 `operation_records` 运行作为批次记录，不新增 `batches`/`batch_jobs` 表：

| 状态 | 触发 | 是否写冷却 | 是否作废剩余名额 |
|---|---|---|---|
| `completed` | 完成数达到 `batch_size` | 是 | 否 |
| `closed` | `time_budget_reached`、`no_more_jobs` | 时间预算停止且已完成 >0 时是；列表到底不写 | 是 |
| `paused` | 身份不符、沟通/发送未知、设备异常、写库失败 | 否 | 否，保留现场 |
| `skipped` | 冷却中、额度耗尽、无通知、设备不可用或列表没有可沟通职位 | 否 | 不创建批次；有通知时仍会保存 `operation_records` 的 skipped 运行记录 |

- “关闭”指结束本次批次并作废剩余名额，不是关闭 BOSS 应用。
- 存在未发送确认、未核对沟通或未处理决定时，不关闭批次，返回 `paused`。
- 完成目标或有已完成职位时因时间预算关闭，按运行结束时刻冷却；列表到底、无通知、额度停止不写冷却。
- 每日额度按本机自然日统计已完成的沟通数。

## 7 数据记录

| 表 | 写入内容 |
|---|---|
| `jobs` | 职位标题、公司、薪资、地点、招聘者、JD 文本、详情完整度、来源、首次/最后发现 |
| `job_listing_aliases` | 列表卡片标题/公司到规范职位的别名 |
| `job_discoveries` | 每次运行发现，`(job_id, operation_id)` 去重 |
| `hr_conversations` | 沟通后的会话摘要，关联职位 |
| `hr_messages` | 会话开启时可见的消息观察和本轮核验发送的招呼分开记录；开启时观察不推断来源，本轮文本仅在新增我方消息核验后标记 `new_outbound_verified` |
| `workflow_decisions` | 每个职位的沟通/发送意图与结果：`pending` → `performed` / `unknown` |
| `operation_records` | 本次批次状态、完成数、错误和结束原因 |

- 打开职位前先写发现；点击沟通前先写 `pending` 决定，发送核验后再写结果。
- 沟通后页面可见的消息以 `conversation_start_message_observation` 保存，表示会话启动时观察到，不据此断言为批次前历史或平台自动招呼；本轮文本另以 `new_outbound_verified` 在发送后记录。
- 结果未知保留 `unknown`，下次运行先核对现场，不自动重发。
- trace 只写动作和设备调用关联，不写聊天正文。

## 8 额度、冷却与停止

| 参数 | 含义 |
|---|---|
| `batch_size` | 本批次目标完成职位数 |
| `daily_job_limit` | 本机自然日最多完成多少职位 |
| `cooldown_minutes` | 完成或安全停止后的冷却时长 |
| `max_seconds` | 本次运行总预算 |

已确认默认值：`BATCH_SIZE=5`、`DAILY_JOB_LIMIT=10`、`JOB_COOLDOWN_MINUTES=30`；CLI 总预算默认 600 秒，可由 `--max-seconds` 调整。每日额度按本机自然日成功完成数统计。

停止原因至少包括：

- `no_notification`：没有新职位通知，未创建批次；
- `no_more_jobs`：列表到底，关闭批次，不写冷却；
- `time_budget_reached`：时间预算耗尽，安全关闭；
- `daily_limit_reached`：额度耗尽，跳过；
- `needs_reconciliation`：存在未核对的沟通/预留；
- `needs_resource_share_review`：招呼发送结果未知；
- `identity_mismatch`：详情身份不符；
- `device_error`：设备断连、锁屏、多设备等。

## 9 结果与报告

单行 JSON 至少包含：

```json
{
  "operation_id": "32位小写十六进制",
  "workflow": "new_jobs",
  "status": "completed|skipped|paused|failed",
  "reason": "可选原因码",
  "jobs_seen": 0,
  "jobs_saved": 0,
  "duplicates_skipped": 0,
  "contacts_started": 0,
  "greetings_sent": 0,
  "input_method_results": [],
  "errors": [],
  "max_seconds": 600,
  "remaining_seconds": 0.0
}
```

- `jobs_saved` 只统计本次新插入成功的职位行；保存或采集成功不代表沟通完成。
- `contacts_started` 只统计真实新沟通（`new_contact` / `new_job_contact`）；打开已有聊天计为零。
- `greetings_sent` 只统计页面出现新增我方消息的发送。
- `input_method_results` 分别报告发送、输入法准备与恢复状态。
- 不报告“HR 已读”“简历已投递”等页面无法证明的事实。

## 10 模块与接口

```text
workflows/
  boss/
    __init__.py
    new_jobs.py     本工作流：run_new_job_batch + 结果类型
  records.py        职位、别名、发现、决定、运行收尾
  llm.py            固定招呼：画像覆盖或通用默认句
  context.py        RunContext：SQLite连接、预算、operation_id、动作超时
```

```python
def run_new_job_batch(
    ctx: RunContext,
    actions: BossActions,
    *,
    compose_greeting: Callable[[JobDetail], str],
    keyboard_package: str,
    batch_size: int,
    daily_job_limit: int,
    cooldown_minutes: int,
) -> NewJobBatchResult:
    """导航到新职位列表，依次保存职位、开启沟通并发送招呼，最后关闭批次。"""
```

- `compose_greeting` 与 `keyboard_package` 必须显式传入；CLI 已传入画像覆盖或通用默认句，不调用模型；批次仍校验文案非空、单行且不超过 500 字符，校验失败不点击沟通。
- 总预算与 SQLite 连接保存在 `RunContext`；设备动作通过 `BossActions` 公共 facade。
- 旧的 `workflows/decision.py`、`handlers.py` 通用管线保留，未删除或替换。
- CLI 为 `python -m cli workflow new-jobs --serial SERIAL [--max-seconds N]`；无需 `--format` 开关且始终输出单行 JSON。只读 `.env`；固定招呼不调用 LLM，不要求 `LLM_*` 配置，且画像缺失或非法时回退通用默认句继续；stdout 不含正文/密钥。
- 输入法恢复预留 5 秒，并受工作流总截止时间约束；发送和恢复状态独立报告，截止时间耗尽后不额外派发恢复命令。
- 职位详情规范化后通过现有 `job_listing_aliases` 关联回列表身份，薪资/地点变化不改变列表别名；具有同一明确会话 ID 的职位复用同一会话主键。

## 11 实施状态与后续实机步骤

| 阶段 | 内容 | 实机验证 |
|---|---|---|
| P0 | B0 新职位通知探测/打开；列表读取、详情保存、去重、返回列表 | 离线检查完成；待实机检查 |
| P1 | B2 开启沟通、发送招呼、确认聊天和新增我方消息 | 离线检查完成；待实机检查 |
| P2 | 固定招呼来源（画像覆盖或默认句）与批次组装 | 离线检查完成；待实机检查 |
| P3 | 批次完成/关闭/额度冷却与单行报告 | 临时 SQLite/假动作完整检查完成；待协调端独立验收 |

当前各项只代表代码与临时检查完成，不代表工作流通过。后续需协调端独立验收，随后由用户按约定进行实机核验。

## 12 验证

开发期临时检查位于 ignored 本机路径，不作为项目测试提交。可复跑命令：

```powershell
python -m unittest data.tmp_checks.test_boss_new_jobs_offline -v
```

检查文件：`data/tmp_checks/test_boss_new_jobs_offline.py`。现有动作/设备回归用例位于项目既有测试文件中；不新增项目工作流测试文件。

- 无通知、通知失效、列表骨架、连续无变化、到底；
- 已存在/已沟通/已投递/别名卡片跳过；
- 详情身份不符、写库失败、返回列表失败；
- 招呼文案为空、跨行或超长时不点击沟通；
- 沟通未确认、发送未知时停止且不重试；
- 额度/冷却边界、批次关闭与冷却写入。
- 画像缺失/非法时仍用默认句运行；CLI `--help` 不读取 `.env`，也不因缺少 `LLM_*` 提前结束。

实机通过标准：

1. 无通知 → `skipped/no_notification`，不创建批次。
2. 有通知 → 进入新职位列表，读到至少 3 个职位。
3. 每个新职位按顺序打开、保存，重复职位不重复沟通。
4. 招呼发送后能在页面找到新增我方消息。
5. 达到目标 → 批次完成并写冷却；列表到底 → 关闭批次。
6. 沟通/发送未知 → `paused`，保留现场，不重试、不换下一条。

实机验证尚未执行；当前用户已授权后续实机验证流程，但本任务不操作手机、不运行真实 ADB、不调用真实 LLM 或发送消息。离线/mock 全绿不算工作流通过。

## 13 已确认配置与当前结论

配置默认值为 `5 / 10 / 30`；固定招呼使用通用默认句，可由本机画像 `new_job_greeting` 覆盖，不调用 LLM，也不要求 `LLM_*` 配置，不做逐职位适配度评估；入口仅接受真实 `new_notice`，不将推荐列表当作新职位；旧通用管线保留。

临时完整检查通过情况及精确命令记在交付报告中。实机验证未执行，因此不声称工作流通过；后续实机需确认通知入口、职位身份、已有会话提示、输入法切换/恢复、发送后新增我方消息和列表返回。


## 14 独立审查修正与离线复跑（2026-12-05）

状态：代码/临时检查完成，未实机验证；本节结果仅为开发交付证据，仍待协调端独立验收。

| 审查项 | 修正与独立场景 |
|---|---|
| 通知导航 | `_navigate_to_list` 按 PageState 接收并重读 XML；推荐、主页、详情、聊天、外部启动五种起点均走通知路线 |
| 规范职位关联 | 从既有列表别名找 canonical 职位；公司简称→详情全称→新 operation 同卡片跳过；薪资/地点变化、后续缺 HR 字段不生成重复沟通；不同招聘者/稳定职位 ID 分开；多个候选缺 HR 时暂停 |
| 成功收尾 | batch_size=1 成功后核验 return_to(new_notice) 再关闭；unknown 不返回列表、不重试 |
| 沟通计数与确认 | 既有聊天 contacts_started=0、greetings_sent=1；真实“温馨提示/是否就新职位继续沟通/沟通新职位”确认及嵌套按钮去重 |
| 发送证据 | 输入全文核验后建立点击前基线；新增消息方向和尾部顺序核对（第 15 节已取消新 ID/时间硬前置）；旧同文滚入、旧 ID 状态变化、发送失败、发送中均不得 performed |
| CLI 与预算 | 无 --format 的缺配置路径仍单行 JSON 且不构建设备；动作预算至少 60 秒并受运行截止时间限制；发送预留恢复 5 秒，设备超期返回后不再派发恢复 |
| 会话复用 | 同一稳定会话跨两个职位保存并完成第二职位；先无会话 ID、后补 ID 仍复用原真实会话 |

可复跑命令与结果：

```powershell
python -m unittest discover -s tests -v
# 181 tests，OK
python -m unittest data.tmp_checks.test_boss_new_jobs_offline -v
# 16 tests，OK
python -m cli workflow new-jobs --help
# exit 0，不加载真实配置或构建设备
python -m compileall -q actions/boss workflows cli
# exit 0
git diff --check
# exit 0
```

临时脚本为 `data/tmp_checks/test_boss_new_jobs_offline.py`；输出留在同目录 `repair_unittest_output.txt` 与 `repair_offline_output.txt`，均被 Git 忽略。现有非工作流测试新增 7 个方法（导航 1 个方法覆盖 5 个起点、B2 6 个独立风险方法），未删除或跳过现有测试；发送 fixture 加入可验证消息 ID，延长原发送测试预算以容纳明确恢复预留，未减弱身份断言。无新增已跟踪工作流测试。

身份假设：无平台 ID 时，已验证的唯一列表名/公司别名及兼容已知 HR 可关联 canonical 职位；薪资/地点不作稳定身份。多个已知 HR 无法消歧，或原 HR 未知而新卡片出现具名 HR，均保留待核对，不能凭薪资地点合并。无稳定会话 ID 的会话复用和无新增 ID/时间的发送核验已按第 15 节修正；仅凭同名 HR 不足以合并，无法消歧的消息序列仍保留 unknown。

本次只使用临时 SQLite、假设备和 127.0.0.1 假 HTTP，未操作手机、运行真实 ADB、调用真实 LLM、发送真实消息或读取真实 .env/业务库。实机仍需确认通知路线、详情与聊天身份、真实二次确认、消息状态/稳定标识可见性、输入法准备恢复耗时和成功返回列表。


## 15 无消息 ID 的发送核验与无会话 ID 的复用修正（2026-12-05）

状态：代码/临时检查完成，未实机验证；本节替代第 14 节中对新增消息 ID/新时间的硬前置及按职位拆分无 ID 会话的行为。

- 输入全文核验后、点击发送前建立最新基线，发送只点击一次；核对目标、我方方向、文本、输入已消耗、没有失败/发送中标记，以及基线尾锚点之后唯一新增的末尾消息。稳定 ID 只辅助核验，已有 ID 的状态变化不算新增。
- 无消息 ID/新时间时保留同文重复行，综合比较完整保序基线和同文出现次数，并结合其他消息锚点或明确最新尾部证据；若已确认最新尾部，允许顶部裁剪后保留连续基线尾段再追加。纯同文且缺少尾部证据、旧文滚入、输入前后已存在的消息、基线无法关联等真实歧义仍为 unknown，不能凭任意 count+1 判断成功。
- 同一联系人+公司为唯一已核验候选时，无会话 ID 也复用跨职位真实会话；新观察会话键不含 job_id。公司缺失不擦除已有公司事实。显式不同会话 ID 保留为不同会话；多个候选无法消歧时沟通决定为 unknown，停止发送且不返回列表。仅同名而无公司证据时不跨职位合并。

新增临时脚本 `data/tmp_checks/test_boss_evidence_refinement.py` 包含 7 个方法、14 个场景：无 ID/无新时间尾部新增、最新尾段裁剪、同分钟重复文本（有/无重复时间标签）、旧同文滚入、输入后发送前已出现旧文、纯同文缺少尾部证据、明确非最新视口、失败、发送中、输入未消耗、无 ID 跨职位唯一会话复用（含缺字段事实保留）、两个显式会话歧义及其工作流 unknown/不发送/不导航。未新增或修改已跟踪测试文件。

```powershell
python -m unittest discover -s tests -v
# 181 tests，OK
python -m unittest data.tmp_checks.test_boss_new_jobs_offline data.tmp_checks.test_boss_evidence_refinement -v
# 23 tests，OK（原 16 + 新 7）
python -m compileall -q actions/boss workflows
git diff --check
# 均 exit 0
```

输出保存在忽略目录 `data/tmp_checks/refinement_unittest_output.txt`、`data/tmp_checks/refinement_offline_output.txt`。本次无手机操作、真实 ADB、真实 API 或业务库访问；真实消息方向、尾部/序列可见性、发送状态标记及联系人/公司唯一证据仍待实机验证，离线通过不表示工作流验收通过。


## 16 首次只读业务实机尝试（2026-12-05）

基线为 `095df57138a27ccdbaeb6a43762e39941e95c333`。用户授权本次最多 3 个职位的通知导航、打开、读取和独立 SQLite 保存，不授权沟通按钮、发送或真实 LLM。初次尝试没有修改生产代码；解锁后复验暴露的标题定位缺陷及修正见下文。

实际设备发现为唯一 ready，绑定状态 ready；从未知前台启动 BOSS 后，`open_jobs(new_notice)` 返回 `unsupported_page`。最终页面为 unknown、来源未确认；已存 XML 显示 Android SystemUI 的 `keyguard_root_view` / `control_center_container`，没有 BOSS 业务控件。保持现场，未尝试解锁、关闭系统面板、导航推荐作为替代或执行其他业务操作。

| 项目 | 本轮事实 |
|---|---|
| 设备连接与绑定 | 成功 |
| 新职位通知入口 | 未通过，系统锁屏/面板结构阻挡，unsupported_page |
| 职位列表读取/打开/保存/返回 | 均未测；计数均为 0 |
| 独立验收库 | jobs/discoveries/conversations/messages 均为 0；不使用正式业务库 |
| 沟通按钮/输入法/发送/真实 LLM | 未执行 |
| 最终现场 | unknown，未确认 new_notice；保留现场 |

本机脚本 `data/tmp_checks/boss_readonly_device_acceptance.py`；本轮证据目录 `data/acceptance/20261205-155343-readonly-d8c4de`，含 `result.json`、`REPORT.md`、`99-final.xml`、`99-final.png`、`acceptance.sqlite3` 和 `device-5c08e238dade4a409abe64973b2d3d09.jsonl`。这些文件均被 Git 忽略；stdout 只有状态、计数、原因码和证据路径，不输出正文或凭据；真实 .env 仅由 load_settings 运行时读取，未复制。

复跑命令为 `python -m data.tmp_checks.boss_readonly_device_acceptance`；须用户解锁并收起系统面板后，在有效只读授权范围内继续。已向协调端报告阻挡，等待期间没有继续设备操作；随后收到用户已解锁并允许继续的回复，启动新 attempt，不覆盖初次证据。状态仍为“代码/临时检查完成，未实机验证”：此次只完成连接检查，业务只读路径和发送/整体工作流均未验收；后续发送仍须单独授权。


解锁后的第二次 attempt 目录为 `data/acceptance/20261205-155634-readonly-16a80a`；ready 绑定通过并到达 BOSS 消息页，但 `open_jobs(new_notice)` 返回 `notification_target_unavailable`，最终 messages，职位保存等计数仍为 0。现场 XML 表明通知标题带前缀，发现逻辑按包含“发布了新职位”识别，标题坐标 helper 却按全文相等匹配，因此未点击通知标题。最小修正将标题坐标 helper 统一为包含匹配，仍保留唯一通知、唯一坐标和落地来源核验；未改变沟通/发送逻辑。

修正前后用合成 XML 回归：`python -m unittest data.tmp_checks.test_boss_notice_title -v`，2 个临时方法覆盖带前后缀标题、两个候选不合并及完整通知路线；另既有导航 18 方法通过。临时脚本被 Git 忽略，不提交项目测试。代码和文档提交后再在已授权只读范围复验，复验结果追加本节。


标题定位修正提交 `eef0eef` 后第三次只读复验：证据目录 `data/acceptance/20261205-155848-readonly-f7df41`，初始 messages；通知标题已成功定位并派发一次点击，但 120 秒预算内未核验到页面变化，`timeout / effect_may_have_occurred=true`。最终仍 messages、source 未确认，随即停止，不重复点击、不导航替代来源。原因只能确认“点击后未观察到页面变化”，不能据此断言通知失效或成功打开。

本轮三个 attempt 互不覆盖；第三次 `00-initial.xml/png`、`99-final.xml/png`、`result.json`、`REPORT.md`、独立 `acceptance.sqlite3` 和 `device-4915608cda7f483c93cb8470ba1a5631.jsonl` 均留在上述忽略目录。职位可见/打开/保存/返回核验均为 0，独立库 jobs/discoveries/conversations/messages 均为 0；未点击立即沟通/继续沟通，未操作输入法、输入文本、发送消息或调用真实 LLM。已离线检查 trace 无相应动作。

最小修正的最终回归：`python -m unittest data.tmp_checks.test_boss_notice_title -v` 为 2 方法通过，现有导航 18 方法通过，全量 `python -m unittest discover -s tests -v` 为 181 tests OK（输出 `data/tmp_checks/readonly_fix_unittest_output.txt`），`git diff --check` 通过。本轮结果为设备连接/绑定成功、通知标题定位缺陷已修正，但新职位入口业务实机检查未通过；职位读取/保存/返回未测，沟通发送及整体工作流均未验收。保留现场与 worktree，下一步由协调端和用户决定；本次点击结果未知，不自动重跑。
# 2026-12-05 20:26 通知有界重试与真实批次部分成功

协调端对照实测证明同一通知标题坐标有时丢击、有时成功，且新会话插入会使通知下移；不再归因为固定死区。B0新增最多3次通知尝试：每次重新核验最新BOSS消息页中的唯一系统通知和标题bounds；点击后立即重读，仍消息则等2秒并再次重读，离开消息页立即进入既有5读/12秒落地轮询，不再点通知。三次仍消息报notification_stale/unknown；不改变沟通或发送零重试规则、来源校验和纯推荐拒绝。

新增3个临时方法覆盖首击丢失且标题下移后第二击成功（断言两次标题坐标不同）、始终消息页恰3次后unknown、已离消息页只有首个通知点击；既有临时陈旧通知断言随明确新重试合同改为3次，仍断言拒绝来源，未弱化失败边界。`python -m unittest data.tmp_checks.test_notice_tab_landing data.tmp_checks.test_boss_notice_title data.tmp_checks.test_manual_batch data.tmp_checks.test_skip_contacted_jobs -v`通过16方法，日志`data/tmp_checks/notice-retry-regression.log`；既有183方法通过，日志`data/tmp_checks/notice-retry-existing.log`。临时工作流检查均ignored不提交；git diff --check通过。

实际命令`python -m data.tmp_checks.boss_manual_batch_live --execute`；正式库`data/job_agent.sqlite3`、配置5/10/30、manual_authorized=True，今日completed原1。doctor与唯一ready检查通过，起点为GeekInteractAllActivity/jobs，先open_messages再通知路线。本次通知首击成功、再点新职位tab一次（trace导航tap总2），因此新增“丢击后重试”分支本轮未实际触发，不能声称其已实机覆盖；已实际查看`001-open_jobs-after.png`确认新职位tab和卡片。

| 职位（仅本机ID） | 发送结果 | 说明 |
| --- | --- | --- |
| job1 | skipped / completed | 未打开、未沟通、未发送 |
| job2 | sent / new_outbound_verified | 新沟通1、固定文案新增outbound1；send_text/job_completed均performed |

job2输入连接等待与全文核验后，实际input_text1、输入框tap1、发送tap1，IME prepared/restored。已实际查看`005-send_text-after.png`与最终`99-final.png`：固定智能体文案右侧气泡及送达可见。随后return_to仅BACK1，页面未离chat，约240秒动作预算耗尽而timeout/导航unknown；立即停止，未重试BACK、未重发、未继续下个职位。**批次paused/timeout，但该条发送sent，二者分开记录**。原result-original.json保留封装器误将return_to错误覆盖到职位发送状态的报告，result.json只校准报告字段：保留sent并把返回unknown放入独立return_to对象；未改设备动作或数据库。

实际计数jobs_visible/opened/saved=4/1/1、jobs_seen=2、contacts_started/greetings_sent=1/1、skipped_completed/skipped_reconciliation=1/0。正式库jobs/discoveries/conversations/messages从1/1/1/1变为2/3/2/3；发现3为原发现1+本次两职位各发现1，不是重复职位；消息3为两个new_outbound_verified（原1+本轮1）及一个方向明确的visible_at_conversation_start outbound（平台自动招呼），无unknown候选。今日completed=2，integrity_check=ok；LLM0，没有请求模型。operation=`8fd6123d582f49f6b603a94a4c839e27` paused，job2已完成事实保留，不因返回失败重发。

证据目录`data/acceptance/20261205-202050-manual-batch-f6dc1d`含00-initial/01-messages、各动作前后PNG/XML/前台、实际UI读取ui-*.xml、doctor、progress、result/result-original、db-metadata及`device-968c68cd056945078cda0fb18b4a20a2.jsonl`。最终chat / .chat.single.activity.ChatRoomActivity，现场保留。通知入口和首新职位发送成功，返回列表失败/unknown；后续4个新职位未测、needs_reconciliation跳过本轮未出现，整体工作流未通过，未合并/release。

# 2026-12-05 20:10 人工确认绕过冷却及正式批次实测

用户明确决定冷却只用于自动运行，人工确认后可立即运行；新增`run_new_job_batch(..., manual_authorized=False)`和CLI `python -m cli workflow new-jobs --serial SERIAL --manual`。只有人工明确确认时传True，跳过cooldown_remaining_seconds，不改配置/历史时间；默认/自动模式仍受配置30分钟冷却，自然日日限始终执行。未改变已completed/needs_reconciliation职位跳过、发送unknown立即停止、输入法恢复与新outbound核验。

临时离线验证`python -m unittest data.tmp_checks.test_manual_batch data.tmp_checks.test_skip_contacted_jobs -v`通过5方法：新增3方法验证人工模式不调用冷却检查可进入导航、默认与False均冷却阻断且零设备动作、人工模式达到日限仍零设备动作，并检查CLI人工开关默认False；既有2方法验证旧职位跳过/混合列表与来源丢失仍暂停。日志`data/tmp_checks/manual-batch-regression.log`。既有`python -m unittest discover -s tests -v`183方法通过，日志`data/tmp_checks/manual-existing-tests.log`；临时回归不提交，未修改既有测试期待。

先运行`python -m data.tmp_checks.boss_manual_batch_live`只读预检：唯一设备ready、doctor完成、实际当前页面已是messages（与任务描述当前聊天不同），没有锁屏或其他APP；已实际查看`data/acceptance/20261205-200823-manual-batch-47ef57/99-final.png`并对照XML，通知标题可见。正式库为`D:/0-development/orca/workspaces/job-agent/boss-new-job-batch/data/job_agent.sqlite3`，配置BATCH_SIZE=5/DAILY_JOB_LIMIT=10/JOB_COOLDOWN_MINUTES=30，今日completed=1。

实际执行一次`python -m data.tmp_checks.boss_manual_batch_live --execute`，经open_messages核验消息页后调用真实批次manual_authorized=True；operation=`484946ce168f48c098041bfdd808c99a`。结果**paused / timeout，通知导航unknown，发送blocked/未执行**。trace证明boss.open_jobs预算240秒，20:10:00通知tap仅1次（设备返回ok），但内部落地轮询于20:10:12超时，effect_may_have_occurred=true；最终依然messages，不能认定新职位入口成功或断言通知失效。未重试通知、未用推荐来源替代、未尝试第二目标。

| 本轮项目 | 实际结果 |
| --- | --- |
| 职位逐条结果 | 无；未进入列表，未读取目标，不伪造skipped |
| jobs_visible/opened/saved | 0/0/0 |
| contacts_started/greetings_sent | 0/0 |
| skipped_completed/skipped_reconciliation | 0/0（后续循环未测） |
| 正式库jobs/discoveries/conversations/messages | 1/1/1/1 → 1/1/1/1 |
| 今日completed | 1 → 1 |
| 真实LLM/输入/发送 | 均0；未切换输入法，无恢复动作需求 |
| 最终页面 | messages / .module.main.activity.MainActivity |

证据`data/acceptance/20261205-200942-manual-batch-19a90f`：00-initial、01-messages、001-open_jobs-error、99-final的PNG/XML/前台信息，实际动作读取的ui-*.xml、doctor.local.json、result.json和`device-13b0d747322d421da0990395b39bea32.jsonl`。已实际查看本轮99-final.png，确认最终消息列表；stdout只输出计数/原因/路径，不输出聊天或职位正文/凭据。脚本仅封装既有业务入口串行留证，无业务重试；保留导航unknown及paused操作供后续明确核对，不自动收尾。人工绕过冷却已离线验证，实机已进入导航所以未被冷却挡住；本轮职位处理及整体工作流仍未通过，保留worktree/dispatch、不合并/release。

# 2026-12-05 20:00 正式库候选清理与存储边界校准（纯DB）

按用户任务2授权，执行`python -m data.tmp_checks.cleanup_official_messages`，仅通过load_settings读取正式库路径，不连接设备、不调用LLM、不发送消息。写库前先用SQLite backup生成一致性副本，路径`data/job_agent-before-candidate-cleanup-20261205-200049-014439.sqlite3`；同名`.result.json`记录计数、删除明细、运行记录不变与完整性结果，均在Git忽略目录。正式库仍为`data/job_agent.sqlite3`，未替换为隔离库。

| 表 | 清理前 | 清理后 |
| --- | ---: | ---: |
| jobs | 1 | 1 |
| job_discoveries | 2 | 1 |
| hr_conversations | 1 | 1 |
| hr_messages | 20 | 1 |

records.cleanup_unconfirmed_observations在一个事务删除direction=unknown且已标注未确认的19条视图候选（ID1–19：12image、7text），保留唯一new_outbound_verified消息；平台默认招呼等未核验候选不伪造为真实消息。发现按discovered_at/id排序保留最早ID1、删除多余ID2。追加unconfirmed_observation_cleanup决定，包含删除ID、类型数量、保留发现ID、备份路径及用户授权原因；审计失败全部回滚。未改动operation_records或冷却，清理前后全部操作行逐字段相同，SQLite integrity_check=ok。

save_conversation_start只持久化明确inbound/outbound的消息；unknown/system继续可供视图观察，不进入正式hr_messages。没有删改已核验消息、没有静默重分类历史、没有重建运行或刷新操作计数。本次新增3个临时测试方法，分别验证合成职位/系统卡片、图片与方向不明文字不入正式表且唯一outbound入库1条，清理明细审计且保留已核验消息/操作记录，以及审计失败回滚。原有测试未修改，临时脚本/回归均位于ignored `data/tmp_checks/`，不提交工作流测试。

验证：`python -m unittest discover -s tests -v`通过183方法，日志`data/tmp_checks/cleanup-existing-tests.log`；`python -m unittest data.tmp_checks.test_message_cleanup data.tmp_checks.test_fixed_chat_resume data.tmp_checks.test_input_connection_retry data.tmp_checks.test_skip_contacted_jobs -v`通过14方法（本次新增3方法、既有临时11方法），日志`data/tmp_checks/cleanup-temporary-tests.log`。本次是授权DB清理完成，不新增手机或整体工作流通过结论，保留worktree/dispatch、不合并/release。

# 2026-12-05 19:18 固定智能体招呼与当前会话单次续接

## 2026-12-05 19:41 输入时序修正后单条真实发送成功

协调端此前独立测试确认ADBKeyBoard已正常选中，tap后约150ms输入连接尚未建立导致广播丢失，约700ms后可输入；测试文本已由协调端清空，未发送测试垃圾。本轮D3在广播前最多5秒、250ms间隔轮询mCurMethodId与mServedView EditText，或当前聚焦EditText；至少700ms且始终受原调用预算约束，未就绪不广播。B2按最新XML编辑框bounds点击，全文未出现且字段仍空/完整占位时，最多清空重试输入1次，未知非空草稿不覆盖；全文不符仍unknown且不点发送。

预检19:34手机键盘展开，职位标题被挤出视口，停止于job_identity_unavailable，无输入或发送；已实际看`data/acceptance/20261205-193437-fixed-current-chat-7454a5/00-before.png`。随后仅BACK关闭键盘，再读图树完整核验当前张女士/公司/产品经理职位，通过证据`data/acceptance/20261205-193608-fixed-current-chat-ef5e5f/99-final.png`，该图已实际查看，未重新导航或发起沟通。

实际命令`python -m data.tmp_checks.boss_single_send_live --current-chat`于19:37首次应用时序修正：正文一次输入后全文38字已核验，无需重试输入，但发送控件无ID/无文字，返回not_performed/send_control_unavailable、发送点击0，保留本轮完整固定文案草稿；输入法已恢复。已看`data/acceptance/20261205-193727-fixed-current-chat-e06139/99-final.png`，纸飞机可见；send-3.xml证明同一chat_functions输入栏内表情控件右侧唯一可点击无ID ImageView就是该图标。补充该结构定位，空/占位不启用，仍按最新bounds而非固定坐标。增加显式resume_verified_draft参数（默认False），只续接调用方确认自己输入且未点发送、全文完全相同的草稿，陌生草稿仍拒绝，不重输/清空本轮草稿。

最终命令`python -m data.tmp_checks.boss_single_send_live --current-chat --resume-draft`：**sent / new_outbound_verified**，发送固定文案“您好，我是求职智能体，代为与您沟通，更多信息见 www.miidea.top”。续接阶段零input_text、发送点击严格1次；19:37阶段只有输入框tap1/input_text1，没有发送，故两阶段合计实际发送点击仅1次。新增outbound1、正文全匹配、输入消耗、界面显示送达，prepare/restored均成功，LLM0；不处理第二职位、不回复未读、不清理。

最终已实际查看`data/acceptance/20261205-194108-fixed-current-chat-04efa6/99-final.png`，右侧新固定文案气泡与送达可见；最终`.chat.single.activity.ChatRoomActivity`。同目录含00-before/99-final PNG/XML、前台、doctor、send-*.xml、result.json和`device-5a27795aa5fd4f86b551f5d8ed46f422.jsonl`。所有前次失败证据保留。只读统计命令`python -m data.tmp_checks.report_fixed_send_metadata`验证19:37顶层send子动作[tap,input_text]、最终仅[tap]，并核实本轮send_text/job_completed均performed。

正式库`D:/0-development/orca/workspaces/job-agent/boss-new-job-batch/data/job_agent.sqlite3`最终jobs=1、job_discoveries=2（重复观察仍保留审计）、hr_conversations=1、hr_messages=20（19未确认观察候选+1 new_outbound_verified），unresolved=0，职位communication_note=conversation_and_greeting_verified。本轮operation=f9fd3bb67a17452d85e7b3251e63ebae完成。上轮9ad51ba8e4cb4104b88af507cff549e2的输入unknown已按用户明确核对无发送的授权通过records接口审计收尾，原unknown/action_taken及证据路径存input_attempt_audit；真正发送unknown不能用该接口收尾。19:37未点发送的failed决定原样保留，不冒称发送或完成。

离线验证：`python -m unittest discover -s tests -v`通过183方法（在现有D3测试扩展2个独立方法，原载荷/隐私/副作用断言保留）；日志`data/tmp_checks/input-ready-final-existing.log`。`python -m unittest data.tmp_checks.test_input_connection_retry data.tmp_checks.test_fixed_chat_resume data.tmp_checks.test_skip_contacted_jobs -v`通过11方法，覆盖连接丢失输入一次重试成功/耗尽、占位/真草稿、输入失败零发送、真实无ID发送控件、显式同文草稿续接/陌生草稿拒绝、审计边界和去重；日志`data/tmp_checks/input-ready-final-temporary.log`。工作流临时测试均在ignored目录，未新增tracked工作流测试；git diff --check通过。

状态：本条固定招呼发送及入库已实机核验；正常完整批次仍未验收通过，去重后续职位等场景未实机验证。手机停在当前会话，保留dispatch/worktree，不合并/release。

## 同轮追加：已沟通职位跳过后继续（仅离线）

按用户明确决定对齐参考continue_block_reason语义：completed与needs_reconciliation均在列表阶段跳过，不对该职位open_job/start_conversation/send_text，只有not_contacted可继续。移除沟通/发送职位级unresolved的整批预检暂停；全局pending operation、其他类型未解决决定、设备错误和source丢失仍保持原行为。本轮新遇unknown仍立即暂停保留现场，不因后续运行可跳过而当场继续。

结果增加skipped_completed与skipped_reconciliation，按本次运行唯一job_id计一次，duplicates_skipped为两者总和；成功发送职位再次在列表出现会计入completed跳过，重复卡片或再次滚入不重复增加该职位计数。unknown/pending原决定不改动、不重发。新增临时检查`data/tmp_checks/test_skip_contacted_jobs.py`：2方法，混合列表3种pending/unknown/performed分支全部仅打开全新职位，沟通/发送各一次，同批重复不重发且no_more_jobs完成；source丢失仍paused。无新增手机操作，实机跳过并处理下一职位未测。

最终离线命令`python -m unittest data.tmp_checks.test_fixed_chat_resume data.tmp_checks.test_skip_contacted_jobs data.tmp_checks.test_detail_top_recovery data.tmp_checks.test_notice_tab_landing data.tmp_checks.test_detail_company_roles -v`：19方法通过，输出`data/tmp_checks/fixed-and-skip-regression.log`；现有181方法通过，输出`data/tmp_checks/fixed-skip-existing-tests.log`。本次两项交付分开提交，保留所有实机unknown现场。

用户最新决定取代此前LLM生成策略：固定发送“您好，我是求职智能体，代为与您沟通，更多信息见 www.miidea.top”。compose_greeting保留签名和配置校验，不再发起HTTP/真实LLM请求；配置文件和模型设置未修改。

修正：完整已校准BOSS输入占位提示视为空输入；含提示特征但无法确定时unknown，真实草稿不覆盖。真实聊天文字消息限制在mRecycleView的tv_content_text气泡，依据同容器头像位置判断方向，送达状态不进入正文。records增加已授权未发续接审计：明确failed/action_taken=false才可收尾，保留已发起沟通事实；19条unknown方向视图候选标为unconfirmed_view_candidate，重复发现保留原始记录并在审计决定内列canonical及duplicate IDs，不删除真实历史、不伪造完成。

只读预检证据：`data/acceptance/20261205-191608-fixed-current-chat-bdd74d/00-before.png`及XML。已实际看图，与XML及正式库核对张女士、上海星光瀚澜智能科技、产品经理职位。仅续接当前会话，未重新导航或点击沟通。

真实尝试结果：**unknown / input_text_unconfirmed**。调用send_text一次，trace显示仅输入框tap一次及input_text一次；完整输入未出现在随后XML，未派发发送按钮点击。输入法prepared/restored；真实LLM调用0、新outbound0。已实际查看`data/acceptance/20261205-191814-fixed-current-chat-029173/99-final.png`，输入仍显示原灰提示，未重试、未处理第二职位。最终`.chat.single.activity.ChatRoomActivity`。本次未新增打开职位/发现/会话。

正式库`D:/0-development/orca/workspaces/job-agent/boss-new-job-batch/data/job_agent.sqlite3`：jobs=1、job_discoveries=2（1条重复观察已审计标注）、hr_conversations=1、hr_messages=19（全部未确认候选），new_outbound_verified=0。旧operation 85be02344c234ef6b9955ccc7445ef1d安全收尾保留contact performed；本轮9ad51ba8e4cb4104b88af507cff549e2为paused，unresolved=1，保留输入副作用未知现场，不自动重试。

本轮证据目录`data/acceptance/20261205-191814-fixed-current-chat-029173`包含00-before/99-final PNG/XML、前台、doctor、send-1至send-5.xml、result.json、`device-c08e22d1ae83495a8c369e5723dced72.jsonl`。后续send-4/5为留证与页面检查，不是重发。trace的ADB返回正常不证明输入生效，根因未确认。

可复跑离线回归：`python -m unittest data.tmp_checks.test_fixed_chat_resume -v`，5方法、输入提示5变体及未发审计3分支；固定文案不请求HTTP、真实XML方向/控件过滤、保留真实草稿、单次发送、SQLite审计均通过。现有181方法通过；完整最终复跑命令`python -m unittest discover -s tests -v`与`git diff --check`。临时脚本位于ignored `data/tmp_checks/`，无新增tracked工作流测试；`boss_current_fixed_send.py --send`属于本次实际执行命令，**不可自动再次运行**。

状态：代码/临时检查完成；本轮有限实机已执行但发送未通过，整体工作流未通过。保留worktree与现场，不合并、不release。


# 2026-12-05 20:35 BACK有界核验修正与真实批次停止

返回导航每次按前重读前台/XML，按后短等最多2秒核验PageState是否变化；未变化才重试，整个返回链最多4次BACK，聊天→详情→列表逐页核验。目标到达即停止；目标jobs却落到messages、切出BOSS或变为同类错误页面则navigation_wrong_page/unknown停止，不再盲按或点推荐入口；耗尽次数navigation_not_confirmed/unknown。设备退出码不代替页面核验，没有加入猜坐标或额外系统设置，沟通/发送unknown零重试保持。

临时新增4测试方法，覆盖首BACK丢失后第二次成功（messages/jobs两种目标）、始终无变化最多4次、回退过头至messages不继续按或点tab、聊天经详情返回共用预算。执行`python -m unittest data.tmp_checks.test_back_retry data.tmp_checks.test_notice_tab_landing data.tmp_checks.test_manual_batch data.tmp_checks.test_skip_contacted_jobs -v`，18方法通过；完整既有`python -m unittest discover -s tests -v`183方法通过。日志data/tmp_checks/back-retry-final-temporary.log及back-retry-final-existing.log；新增测试与实机脚本均仅在ignored data，不新增跟踪测试。

本次运行`python -m data.tmp_checks.boss_manual_batch_live --execute --new-job-limit 3`，manual_authorized=True，正式配置batch_size/daily_job_limit/cooldown=5/10/30保持。任务同时写最多5新职位与处理job3-5，已向协调端询问范围但收到协调端停止未回答的系统通知，因此按具体job3-5取最多3新职位执行上限，未改生产默认配置；实际在首个新职位unknown停止，上限不影响本次发送数。唯一ready设备/绑定ready，先运行只读doctor；不调用LLM。

| 目标 | 本次结果 | 后续动作 |
|---|---|---|
| job1 | skipped/completed | 不打开、不沟通、不发送 |
| job2 | 本轮已读视口未出现 | 未操作，不能计入本轮skipped_completed |
| job3 | unknown/identity_mismatch，stage=start_conversation，effect=true | 沟通点击1次后停止；未调用send_text、未输入、未点击发送 |
| job4/5 | 未测 | 首个unknown后未继续 |

open_messages约22.9秒成功，共派发3次BACK，入口通知与新职位tab通过；这是本轮返回消息分支的实机验证，新增发送后的return_to(jobs)未到达、未测。计数jobs_visible/seen/opened/saved=3/2/1/1、confirmed contacts_started/greetings_sent=0/0、skipped_completed/reconciliation=1/0、duplicates_skipped=1。固定招呼新增verified outbound=0，但视觉实际查看99-final.png确认平台默认招呼显示送达且标注新发起沟通，所以有一次可见沟通副作用；程序contacts_started=0只表示未通过完整会话身份核验，不表示没有沟通。未准备或切换IME，无待恢复输入法会话；最终ChatRoomActivity，保留现场。

正式库data/job_agent.sqlite3，jobs/discoveries/conversations/messages=2/3/2/3→3/5/2/3，integrity_check=ok、unknown消息行0，今日completed仍2。新增发现分别是本轮再次观察completed job1及新job3，未清理历史；job3沟通后核验失败未写会话/消息/完成，conversation_start决定unknown/action_taken=1，保留needs_reconciliation，未安全收尾或重试。两条旧verified固定招呼及一条旧方向已核实outbound保持。

只读比对已保存XML与messages.py::_verify_chat_identity发现：当前tv_sub_title是角色标签而非公司，却被作为company与职位公司比较；截图也显示角色型副标题，职位卡有独立公司字段。此为本次identity_mismatch的具体证据线索，不放宽校验、不在unknown后修补重跑，交由下一授权任务处理。

证据data/acceptance/20261205-203518-manual-batch-28ba24：result.json、doctor、001-open_jobs-after.png/xml、99-final.png/xml、device-355f1037b5704db88dfb946c0dee78c2.jsonl。当前视觉实际查看上述入口截图与最终截图，XML/trace交叉核验；operation_id=9b0f642e481a4597912a710393c642c7。历史20:26的sent1独立保留，不冒认为本次发送；本次无固定招呼发送，完整批次仍未通过。不合并、不release、不回收worktree。


# 2026-12-05 20:50 聊天角色副标题解析与job3首次固定招呼续接

## 最小修正与离线结果

messages.py::_company_from_subtitle按·/•分段，仅剥离明确角色标签（招聘者/招聘经理/招聘HR/HR/BOSS/招聘专员/猎头/猎头顾问/招聘顾问）；纯角色返回无公司，不再与公司名冲突。没有角色分隔的真实公司名原样保留，不做任意子串删除；纯角色时_verify_chat_identity使用明确tv_company_name职位卡公司字段补证，头部存在真实不同公司仍拒绝，不以卡片覆盖冲突。沟通前联系人、职位、公司三项核验和发送后新增outbound核验保持。

`python -m unittest data.tmp_checks.test_chat_subtitle_roles -v`：2临时方法通过，含8种角色参数、4种公司匹配/冲突参数及真实公司含BOSS字样保留断言；分别验证公司+角色、纯角色+明确卡片公司匹配，以及头部/卡片真实公司冲突拒绝。`python -m unittest discover -s tests -v`：183既有方法通过，日志data/tmp_checks/chat-subtitle-existing.log；临时测试/续接脚本仅在ignored data，未新增跟踪测试。

## 本次真实执行与停止

仅续接授权job3当前聊天，未重新点击立即沟通。先运行`python -m data.tmp_checks.boss_resume_job3`只读预检，证据data/acceptance/20261205-205001-resume-job3-f663d7；唯一ready设备和绑定ready，doctor成功，当前视觉实际查看00-before.png，仍原job3聊天、纯角色副标题与明确职位卡及已送达平台默认招呼。新解析及库中job3引用核对联系人/公司/完整职位通过；输入为空占位，无已验证固定招呼，没有旧send_text决定，不是重发。只读预检未写库，3/5/2/3保持。

执行`python -m data.tmp_checks.boss_resume_job3 --send`，仍只在当前job3会话，固定文案来源compose_greeting、LLM调用0。用户授权本轮最多5条新固定招呼（job3计1），但本次首条在输入阶段失败即停止，所以累计新发送数0，未开启后续批次。动作send_text调用1，实际发送按钮点击0，返回send_result=not_performed、reason=timeout、新outbound=0、input_method_prepare=prepared、restore=restored。trace：12:51:07.893Z input_text开始，12:51:11.214Z read_input_connection超时，DeviceTimeoutError为ADB command exceeded its remaining timeout budget before dispatch，effect=false；本次输入连接等待预算约3.3秒耗尽，尚未到达ADB_INPUT_B64广播，不是发送后的unknown，不归因系统权限。最后XML字段仍占位、focused=false；当前视觉实际查看99-final.png确认原聊天，未出现固定文案。无重试输入/发送或后续职位动作，保留现场。

| 职位范围 | 本轮实际结果 |
|---|---|
| job1/job2 | 原状态completed；本轮未进入列表，不冒计实际跳过 |
| job3 | 既有沟通身份复核成功，首次固定招呼failed/timeout（not_performed），发送点击0、新固定招呼outbound0 |
| job4及后续 | 未测，首个输入超时后停止 |

正式库data/job_agent.sqlite3，jobs/discoveries/conversations/messages=3/5/2/3→3/5/3/4。新增会话1及消息1为已在界面送达的平台默认招呼（direction=outbound、classification=visible_at_conversation_start），不能计成本轮固定招呼；verified固定招呼本轮增量0，今日completed仍2，integrity_check=ok、unknown消息0。沿用原operation 9b0f642e481a4597912a710393c642c7，经records接口追加conversation_identity_reverified审计（原unknown/action_taken=true、前后证据路径、授权与此前未派发发送事实），再将原conversation_start核验结果记performed/action_taken=true；新增send_text决定failed/action_taken=false，未写job_completed，job3仍needs_reconciliation、unresolved=1，未静默抹去原unknown事实。未修改records生产代码或冷却。

证据data/acceptance/20261205-205050-resume-job3-0e184a，含result.json、doctor.local.json、00-before/01-send-before/99-final PNG/XML、send-001至send-006.xml及device-8e35d6bba6034a999c28d35beb80abf5.jsonl。最终ChatRoomActivity；本轮复核证明角色公司修正实机可用，但固定招呼和后续批次未通过；不合并、不release、不回收。历史已发两条固定招呼保持，未把平台默认招呼当本轮新发送。


# 2026-12-05 20:58 撤除输入连接硬门槛与真实续跑

D3删除_wait_input_connection，不再查询dumpsys input_method的mServedView/聚焦字段来阻断广播；正常ADBKeyBoard可报告DecorView，旧条件不能作为输入效果判断。B2按最新XML编辑框bounds点中心，等800ms再广播；全文读回仍明确空/占位时，只重试输入一次，按新bounds聚焦、等400ms后显式清空再广播。陌生非空草稿不覆盖，第二次仍不符unknown且零发送；完整文本、身份、新增outbound方向正文和送达核验不变，发送只点击一次。定长等待始终受原预算约束，输入法恢复预留保持；未修改系统权限或设置。

离线验证：原tests/test_device_text_input.py替换两条错误连接轮询期待为“DecorView/查询超时都不查询、只广播一次”和“显式输入清空先于广播”，去掉其余载荷/隐私/超时方法对已删除helper的mock，原实质断言保留。183既有测试通过（data/tmp_checks/input-settle-existing.log），临时6方法通过（data/tmp_checks/input-settle-temporary.log），含空占位首轮输入丢失→二轮全文出现才发送、始终不出现→unknown零发送、等待800/400ms断言及公司身份冲突；不新增跟踪工作流测试。

## job3当前会话首次固定招呼

只读预检data/acceptance/20261205-205755-resume-job3-ec91be：唯一ready设备/绑定、doctor、当前聊天身份和空占位核验通过，当前视觉实际查看00-before.png，仍job3会话、平台默认招呼存在而固定招呼不存在；正式库3/5/3/4未变。核对旧发送决定failed/action_taken=false，trace已确认此前输入连接超时发生在广播前，按用户新授权续接而非重发。

`python -m data.tmp_checks.boss_resume_job3 --send`：sent/new_outbound_verified1，固定文案“您好，我是求职智能体，代为与您沟通，更多信息见 www.miidea.top”，LLM0；输入全文读回后只点击一次发送，当前视觉实际查看99-final.png确认正文匹配新我方气泡且显示送达。证据data/acceptance/20261205-205855-resume-job3-87aed6，含00-before/01-send-before/99-final图树、发送实际读取XML与device-c19422bdb98648b09f9dc730d155650c.jsonl；没有read_input_connection调用。IME prepared/restored，正式库3/5/3/4→3/5/3/5，job3 job_completed已写、completed_today=3、unresolved=0；已有会话直接复用，不重复保存平台默认招呼。records追加续接核验审计保留旧结果，本轮未调用立即沟通，不伪造新增联系。

## 继续列表（剩余额度4）

执行`python -m data.tmp_checks.boss_manual_batch_live --execute --new-job-limit 4`，人工确认跳过冷却、正式配置BATCH_SIZE/日限/冷却=5/10/30不变，正式库data/job_agent.sqlite3。job3成功1条与续跑最多4条合计本轮上限5；依次跳过completed/needs_reconciliation，任何unknown停止，不重试消息、不调用LLM。续跑完整结果追加如下。


续跑最终status=paused/reason=timeout，job6 open_job返回effect=true的导航unknown，即刻停止，没有job6沟通/输入/发送，也没有额外重试导航。最后截图当前视觉实际查看99-final.png，仍新职位tab卡片，Activity GeekInteractAllActivity；不能因ADB命令退出成功而认定详情打开。前两职位发送后return_to均ok，证明本轮两次返回列表实机成功，后续打开不确认是独立失败。

| 职位 | 本轮结果 | 固定招呼新增 |
|---|---|---|
| job3 | 当前已沟通会话首次固定招呼sent，job_completed、IME restored | 1 |
| job1 | 续跑skipped/completed | 0 |
| job2 | 续跑已读视口未出现，原completed不动 | 0 |
| job4 | sent/new_outbound_verified、job_completed、返回列表ok、IME restored | 1 |
| job5 | sent/new_outbound_verified、job_completed、返回列表ok、IME restored | 1 |
| job6 | unknown/timeout，stage=open_job，仍列表，未沟通发送 | 0 |
| 其他后续 | 未测，unknown即停 | 0 |

续跑程序skipped_completed=3，实际是job1及本轮完成后又被列表观察的job4/job5，不能误报为job1/2/3均出现并被跳过；skipped_reconciliation=0。jobs_visible/seen/opened/saved=4/4/2/3，其中saved3为新发现job4/5/6，job6未打开详情；contacts_started/greetings_sent=2/2，仅指续跑，不包含job3的既有联系及本轮续发。合计本轮固定招呼3条，发送均单次核验成功，未达到5上限也未确认列表结束，停因导航unknown。无真实LLM或未读处理，未操作其他APP。

续跑库3/5/3/5→6/9/5/9，结合job3本轮开始库3/5/3/4，最终jobs/discoveries/conversations/messages=6/9/5/9。新增消息合计5：job3固定招呼1、job4/5各平台默认招呼观察1及已验证固定招呼1；本轮verified固定招呼新增3，总5，unknown方向正式消息0，今日completed从2至5，SQLite integrity_check=ok。job1至5均completed，job6 not_contacted；job6导航unknown保留在operation终态，没有伪造发送unknown/已沟通状态。发现新增4为同轮已存在job1再观察及job4/5/6，不做本任务以外清理。

续跑证据data/acceptance/20261205-210003-manual-batch-bb68bf：result.json、progress.json、doctor、逐动作PNG/XML与实际读取ui-*.xml、device-2e7570bf54a94dbb923cee67d3f81f86.jsonl，operation=15b20e9346a340a08b093b4aaa54f1eb。当前视觉实际查看005-send_text-after.png（job4新固定招呼送达）与99-final.png（新职位列表），job3已查看其99-final.png，不据未看图声称视觉核验全部图片。job5发送由全文/方向/新增气泡与trace程序核验，独立证据完整留存。本次仅修输入门槛与等待，不在job6 unknown后扩大修复、继续运行或重放；不合并/release/回收，整体工作流仍未通过。

# 2026-12-10 固定招呼改为画像覆盖与通用默认句

固定招呼不再硬编码在调用链中，也不再依赖 `LLM_BASE_URL`/`LLM_MODEL`/`LLM_API_KEY`：`workflows/llm.py` 改为 `DEFAULT_GREETING` 加 `compose_greeting(profile=None)`，`Profile` 新增可选 `new_job_greeting`（≤500 字符、strip 后非空、不含换行），CLI 在批次前读取本机 `llm/profile/profile.local.json` 并以其覆盖默认句。画像文件缺失、解析失败或未配置该字段时使用默认句“您好，我是个人求职智能体，代为与您沟通”继续批次，不新增对画像的硬依赖；`new-jobs` 不再执行 LLM 配置校验，也不再要求 `LLM_*`。批次仍对最终文案做 strip 非空、换行与长度校验。`llm/profile/profile.example.json`、各层 `AGENTS.md`、README 与 `.env.example` 已同步。本轮仅离线改动，未操作手机、未连接真实库、未调用 LLM；`python -m unittest discover -s tests` 全量 449 tests OK，画像取值/默认句/strip 与非法值拒绝另做一次性脚本核对，整体工作流是否通过仍以实机验收为准。
