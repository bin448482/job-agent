# 新职位批次

新职位批次从 BOSS 新职位列表读取职位，记录会话，并按配置发送固定招呼。

```mermaid
flowchart TD
    START[启动批次] --> LOAD[读取配置与固定招呼]
    LOAD --> RECOVER{存在遗留 unknown conversation_start?}
    RECOVER -->|是| CHECKREC[只读核对决定/操作/职位身份与现场建议层]
    CHECKREC -->|证据不符或失败| KEEP[保持 unknown 零写库并继续扫描]
    KEEP --> GATE
    CHECKREC -->|唯一关闭并回详情| CONVERGE[原子收敛 not_performed/跳过并保留审计]
    CONVERGE --> GATE
    RECOVER -->|否| GATE[检查冷却与自然日日限]
    GATE -->|不满足| END[收尾并返回结果]
    GATE -->|允许| LIST[读取当前职位列表]
    LIST --> NEXT{还有候选职位}
    NEXT -->|没有| END
    NEXT -->|有| DUP{职位已完成/需对账/不匹配/重复跳过}
    DUP -->|是| LIST
    DUP -->|否| BUDGET{剩余预算不高于 60 秒}
    BUDGET -->|是| END
    BUDGET -->|否| DUPKEY{目标会话已由其它职位核验或正在处理?}
    DUPKEY -->|是| SKIPDUP[记 job_duplicate 跳过且不打开/开聊/发送]
    SKIPDUP --> LIST
    DUPKEY -->|否| OPEN[最新证据唯一定位并打开]
    OPEN --> CHECK{页面与身份可确认}
    CHECK -->|否或 unknown| STOP[暂停并保留审计]
    CHECK -->|职位已关闭| LIST
    CHECK -->|会话重复| SKIPDUP
    CHECK -->|是| CONTACT[开始沟通并登记会话]
    CONTACT --> MISMATCH{出现“与职位要求不匹配”建议层?}
    MISMATCH -->|唯一关闭并回详情| SKIP[conversation_start=not_performed 并跳过该职位]
    SKIP --> LIST
    MISMATCH -->|否| SEND[核验招呼全文后单次发送]
    MISMATCH -->|结构歧义或关闭未证实| STOP
    SEND --> RESULT{发送结果}
    RESULT -->|已核验| DONE[记录职位完成]
    RESULT -->|unknown| STOP
    DONE --> LIST
```

已完成、需对账、不匹配或重复会话已跳过的职位会跳过并继续扫描；unknown 不重放。剩余预算不高于 60 秒时不再打开下一职位。批次入口会先尽力核对并安全收敛当前现场的遗留 unknown `conversation_start`（见下节）；恢复失败不阻塞批次，扫描时按待核对跳过该职位并继续其它职位。不同 `job_id` 若映射到同一 `conversation_key` 且该会话已有其它职位核验招呼或仍由其它职位处理，重复职位记为 `job_duplicate`（`not_performed`，原因 `duplicate_greeting_already_verified`/`duplicate_job_conversation`）并跳过，不重复开聊或发送；开聊后才发现同会话已有核验招呼时也在创建 `send_text` 前停止发送并安全跳过，不产生新的 `send_text=unknown`。

入口：

```powershell
python -m cli workflow new-jobs --serial SERIAL
```

命令会操作真实设备并可能开始沟通、发送招呼。stdout 为单行 JSON。新职位批次不调用 LLM，也不要求 `LLM_*` 配置；固定招呼默认明确说明是求职者本人独立开发的求职智能体、非 BOSS 直聘官方功能并附个人主页 `www.miidea.top`（不含 GitHub 项目链接；项目实现链接保留在 HR 回复后的身份披露句中），可由本机画像的 `new_job_greeting` 覆盖。默认批次大小为 5、自然日上限为 10、冷却为 30 分钟；`--manual` 只跳过冷却，不跳过日限。可选 `--evidence-dir DIR` 将打开职位前后的诊断证据写到本机目录。结果 JSON 额外提供 `skipped_mismatch`（不匹配建议层或已标记跳过职位数）、`skipped_duplicate`（重复会话已跳过职位数）、`skipped_role_mismatch`（岗位方向明确不匹配跳过数）、`skipped_role_uncertain`（岗位方向不确定保守跳过数）与 `recovered_conversation_start`（本批收敛的遗留 unknown 数）。

## 行为边界

- 点击前用最新列表证据唯一定位职位；职位已完成、需对账、不匹配已跳过、岗位方向已跳过或重复会话已跳过时跳过，避免重复发送。
- 职位身份按平台稳定 ID、已保存列表别名或无稳定 ID 时的同 title/company 职位复用；历史职位 `recruiter` 为空而当前卡片可解析招聘者时，唯一匹配候选（别名或 fallback）允许复用并补齐 `jobs.recruiter`，不为同一职位新建重复记录；多个兼容候选、空招聘者与其它招聘者冲突、或多个同 title/company 且招聘者冲突仍 `job_identity_ambiguous`，已存非空招聘者与当前不一致按 `job_recruiter_mismatch` 拒绝且不覆盖，更新 SQL 只补空不覆盖已有非空招聘者。仅合成内存 SQLite 回归，未实机复验。
- 岗位方向过滤：读取本机可选偏好（`profile.preferences` 与可选 `data/preferences.json` 字段级合并的优先/排除词项）与画像 `salary_floor_k`，在打开职位前按列表卡片标题/公司/薪资与 `role_fit` 分级过滤 mismatch（命中排除词且未命中优先词或低于薪资底线）与 uncertain（配置偏好但未命中优先词、混合命中、信息不足或无岗位上下文的纯请求卡）；打开详情后再按岗位职责/薪资/合同复核，非 matched 时在开始沟通/发送前安全跳过并写独立 `job_role_filter`（`not_performed`，原因 `role_mismatch`/`role_uncertain`、脱敏 `role_fit`/分类/阶段证据），不打开（卡片阶段）或仅打开详情后返回列表，不开始沟通/不发送/不产生 unknown；后续批次按 `skipped_role_mismatch`/`skipped_role_uncertain` 跳过。无本地偏好时中性默认不按行业岗位过滤；仅 matched 偏好岗位正常发送首页版固定招呼（含 `www.miidea.top`，不含 GitHub）。
- 批次用公司+联系人（缺公司依次联系人+职位、联系人+预览哈希）派生目标 `conversation_key`，并在打开前、详情后、开始沟通后发招呼前检查其它职位是否已在同一会话有已核验招呼（`job_completed` performed、`jobs.communication_note=conversation_and_greeting_verified`、同会话同文 `send_text` performed）或仍处于处理中（同会话 `send_text` pending/unknown 或活跃会话映射）。命中时以独立 `job_duplicate` 决定记录脱敏证据并跳过该职位，不打开、不开聊、不创建 `send_text`、不触发新增出站歧义；后续批次凭该决定不再重试。已有 `send_text=unknown` 的重复职位（例如同一会话已由前一个职位完成核验招呼后的重复 `job199`）在扫描时被识别为 `skipped_duplicate`，原 unknown 决定、原 operation 与审核项保持原样，不伪造成 performed/not_performed、不重放、不阻塞其它职位；如需关闭审核项由用户在确认根因后显式 dismiss。
- 明确的“该职位已关闭”或“停止招聘”页面可跳过该职位；无法确认关闭、页面来源或目标身份时暂停。
- 开始沟通前/点击后仅在 BOSS 职位详情/覆盖弹层页面检测“与职位要求不匹配”建议弹层，按唯一标题 `与职位要求不匹配`、含“建议完善简历/沟通其他职位”的唯一 `tv_desc`、唯一可点击有效 bounds 的 `iv_close` 识别；只点击 `iv_close`，禁止点击 `btn_go`/去补充/去完善等建议按钮，关闭后核验回到职位详情。该职位按可预期不匹配跳过：`conversation_start` 记 `not_performed`（`action_taken=0`，`decision_value.reason=job_match_suggestion`），不写 performed/unknown、不登记会话、不发送招呼、不推进顶部动作、不重试同职位，返回职位列表继续下一职位；后续批次看到 `skipped_mismatch` 只跳过。点击立即沟通成功进入聊天页（`CHAT`）时不把聊天消息卡片/关闭控件的 `tv_desc`/`tv_reason`/`btn_go`/`iv_close` 等通用字段当作建议层，继续既有成功路径获取会话引用并执行 `send_text` 发送首页版固定招呼（不含 GitHub 项目链接、含个人主页 `www.miidea.top`），核验后写 `send_text`/`job_completed`。弹层结构歧义、多个 `iv_close`、标题不符（且保留 `cl_match_sheet` 或建议说明标记等 overlay 独占字段）、关闭控件缺失/不可点击、真实普通 dialog、登录页或关闭后无法证明回到无弹层详情时保守失败/暂停（点击后 `effect_may_have_occurred=True` 记 unknown），不误点；普通聊天/详情/弹窗中只有通用字段时不误报。
- 批次入口对遗留 `conversation_start=unknown` 尽力做只读现场核对：先校验决定/operation/职位身份且不存在 performed/pending `conversation_start`、任何 `send_text`、`job_completed`、职位完成字段或关联 `hr_conversations` 冲突；仅当手机当前就在该职位详情、身份与职位记录一致、建议层结构完整可安全关闭时调用 `BossActions.recover_job_match_suggestion` 只点击唯一 `iv_close` 并复核回详情与身份，随后单事务把旧 unknown 收敛为 `not_performed`/跳过（保留旧 operation 终态、原 payload/`device_operation_id`、脱敏恢复证据与 transition，`recovered_conversation_start` 计数），同批继续处理下一职位。弹层不存在、页面/身份不符、证据不足、歧义、关闭未证实或记录冲突均保持原 unknown 记录零写库、不重放、不点击其它控件，但不整批暂停：继续正常打开列表扫描，在遇到该职位时按 needs_reconciliation 跳过（`skipped_reconciliation`）并继续处理其它新职位；设备非 READY/状态读取失败仍按原 device 合同 `skipped/device_*`，时间预算耗尽 `skipped/time_budget_reached`，设备级动作失败仍暂停。既有 pending operation 仍优先阻塞。
- 输入全文并核验后最多点击一次发送。结果为 `unknown` 时保留审计并停止，不重放。
- 启动沟通时登记会话；职位完成状态以已核验的动作结果为准，不用程序计数掩盖未决副作用。
- 剩余预算不高于 60 秒时，当前实现会在打开下一职位前收尾；该余量尚未实机校准。

## 遗留 unknown 现场恢复用法

官方 CLI 不需要人工关弹层：保持手机停在出现“与职位要求不匹配”建议层的该职位详情页，重新运行同一入口即可自动核对、关闭并继续批次：

```powershell
python -m cli workflow new-jobs --serial SERIAL --max-seconds 180
```

若现场已不在该职位详情（例如手机停在首页、其它聊天或桌面）、建议层缺失/歧义、身份不符或数据库已有 performed/问候语/会话冲突，入口只尽力尝试恢复并保持原 unknown（例如 `job_match_suggestion_page_mismatch`、`unsupported_page`、`job_match_suggestion_identity_mismatch`、`job_match_suggestion_absent`、`job_match_suggestion_ambiguous`、`job_match_suggestion_close_unverified`、`conversation_start_already_performed`、`conversation_start_greeting_present`），不写库不改旧 operation 终态、不重放沟通/发送；随后批次仍继续打开新职位列表，扫描到该职位时自动按待核对跳过并处理其它职位（不会再点开该职位）。设备非 READY 或状态读取失败仍按原 device 合同返回 `skipped`/`device_*`。以上流程只使用合成 XML/PNG、内存/临时 SQLite 与替身验证，本次未操作真实手机或正式库。

### job191 / decision 1545 遗留 unknown 与聊天页现场预期（2026-12-26）

已确认的一次现场失败是点击立即沟通成功进入聊天页后，旧 after-effect 识别把聊天页通用字段误判为建议层，导致 `conversation_start` 记 unknown 且未执行后续 `send_text`；该问题已按上节修复并用合成聊天页/临时 SQLite/替身覆盖。已错误落库的 job191 / decision 1545 保持原 unknown 与旧 operation 原样，不自动补发、不重放、不删除，也不在本修复中自动收敛。

若手机当前仍停在聊天页，重跑 `new-jobs` 的预期是：入口仍会按既有恢复流程对 job190/job191 的遗留 unknown 只读核对，聊天页会使 `recover_job_match_suggestion` 以 `job_match_suggestion_page_mismatch` 等页面错误零点击失败，两条 unknown 记录零写库保持原样；随后正常打开新职位列表，扫描到 job190/job191 时按 `needs_reconciliation` 自动跳过（`skipped_reconciliation=2`），继续下一 eligible 职位；该职位若点击后进入含通用字段的聊天页应正常继续发送首页版新职位招呼并写 `send_text`/`job_completed`。如需清理 decision 1545，需要后续另行显式核对/处理（不能自动重放或把尚未发送的首页招呼当作已发送），不属于本次修复范围。

## 状态

新职位批次核心流程已有真机现场运行记录（跑通并发送固定招呼）。确定性验收以合成合同测试覆盖去重跳过、预算约束、草稿哈希替换、页面/身份/未知结果、不匹配建议层跳过与遗留 unknown 恢复等合同，真实职位状态只作现场观察；独立页面回放取决于本机语料。R3 正式评估未达门槛已按用户 2026-12-25 决定记录豁免（不等同通过）、R4 直连手机设备层已完成，当前验收状态（含 CI 云端待确认）以 [测试验收体系说明](job-agent_测试验收体系_说明.md) 为准；不把离线/合成结果冒称为真机通过，真实 BOSS 运行仅作现场观察。
