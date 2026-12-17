# BOSS直聘 聊天顶部入口工作流 实施计划

## 一、范围与边界

本工作流只处理**当前已打开的 BOSS 聊天页**顶部工具栏入口：

- `resume`：`发简历`
- `wechat`：`换微信`
- `phone`：`换电话`
- `cancel`：仅按当前页面明确取消关闭入口预览

不属于日常未读 HR 自动批次；本独立入口不打开数据库、不调用 LLM、不点消息卡片、不二次发送。`confirm-*` 只在当前页面已是与目标动作绑定的真实确认弹窗时点击一次，用于完成该次交换/简历确认。协调端在实机串行操作时使用本命令，每次只执行一个动作。

## 二、正式命令

```powershell
python -m cli workflow chat-shortcut --serial SERIAL --action resume
python -m cli workflow chat-shortcut --serial SERIAL --action confirm-resume
python -m cli workflow chat-shortcut --serial SERIAL --action wechat
python -m cli workflow chat-shortcut --serial SERIAL --action confirm-wechat
python -m cli workflow chat-shortcut --serial SERIAL --action phone
python -m cli workflow chat-shortcut --serial SERIAL --action confirm-phone
python -m cli workflow chat-shortcut --serial SERIAL --action cancel --expect-conversation KEY
```

`KEY` 取自前一次入口点击输出中的 `conversation_key`，用于取消后核对是否回到原会话。省略该参数时仍会尝试用关闭前后的明确聊天字段自核对；字段不可用则只报告 `closed_unverified`。

输出始终是单行 JSON，只有页面类型、点击次数、身份状态、不可逆会话键和证据相对引用，不包含聊天正文、控件标签、联系人或公司。证据写入本项目本机忽略目录的 `data/` 下，不提交。

## 三、行为合同

### 3.1 顶部入口点击

1. 读取最新前台与 UI，要求当前页为 `ChatRoomActivity` 的 `CHAT`。
2. 只接受资源 ID 后缀 `mTextView` 且标签完全等于目标入口的节点。
3. 排除 `mRecycleView`/`recyclerview`/`ll_card_view`/`ll_more_button_view`/`ll_two_button_view` 消息流子树中的同名标签，避免把下方聊天卡片当成顶部入口。
4. 标签父节点可不可点击均可；只点击与标签 bounds 完全相同的最近可点击祖先。找不到时零点击并返回 `shortcut_not_clickable`。
5. 点击前采集页面/XML/截图；点击一次后重新读取页面并采集证据。
6. 结果：
   - 出现真实弹窗：`preview_opened`
   - 仍在聊天页：`click_unconfirmed`
   - 离开聊天页：`page_changed`

### 3.2 取消预览

1. 当前页已是 `CHAT`：`already_closed`，零点击，按可用字段核对身份。
2. 当前页为 `DIALOG`：只从真实最外层弹窗内寻找明确取消标签（`取消/关闭/暂不/以后再说/不了`）。
3. 多个取消：`cancel_ambiguous`；没有取消：`cancel_unavailable`；两者均零点击，不点确认/交换/发送。
4. 唯一取消：点击一次，重新读取页面并要求回到 `CHAT`。
5. 身份：
   - 提供 `--expect-conversation KEY` 时，关闭后会话键必须相等。
   - 未提供时，比较关闭前可用的聊天字段与关闭后字段；关闭前字段缺失但关闭后字段可用时报告 `closed` 且身份为 `unchecked`。
   - 关闭后字段缺失或与期望不等：`closed_unverified`，不宣称已回到原会话。

### 3.3 确认弹窗

1. `confirm-resume`、`confirm-wechat`、`confirm-phone` 只接受当前页为真实 `DIALOG` 的最外层弹窗；消息流内嵌卡片的同名按钮不算确认目标。
2. 只接受程序绑定的明确确认标签（`确定/确认/确认交换`）；`confirm-resume` 还要求弹窗语义被识别为简历确认。候选必须唯一且可点击；缺失、重复或歧义时零点击并分别返回 `confirm_unavailable` 或 `confirm_ambiguous`。
3. 唯一确认按钮只点击一次，点击后重新读取页面并采集配对证据。返回聊天且关闭后身份字段可用时报告 `closed`；关闭后身份缺失或与关闭前不等时报告 `closed_unverified`（关闭前缺失但关闭后可用为 `unchecked`）；离开聊天报告 `page_changed`。点击已发生后不自动重放。

## 四、实机脱敏观察（2026-12-07，协调端提供）

以下为协调端在真实手机上的脱敏步骤与状态，仅用于记录，不代表本任务执行了实机操作，也不构成未来默认授权：

1. 顶部“发简历”第一次点击后仍在聊天页，附件发送未核实。
2. 用户随后再次明确指示点击“发简历”。本次单击后聊天页顶部简历图标出现勾选，内嵌附件请求的同意/拒绝按钮变灰；没有二次确认，未验证对方收件。
3. “换电话”出现交换电话确认弹窗；本次用户明确确认一次后，同一会话顶部显示请求中。
4. “换微信”出现独立交换微信确认框；用户随后单独确认一次，返回同一聊天页，电话和微信两个顶部入口均显示请求中，等待对方。
5. 上述确认是一次人工操作，不等同于电话/微信已交换完成，也不能作为未来自动确认的默认授权。
6. 用户明确要求截图验收三个图标。协调端重新截取原始 1080x2400 PNG 并按原像素裁剪顶部；自左至右真实视觉状态为：电话=灰色时钟+请求中，微信=灰色时钟+请求中，发简历=青绿色圆底白色对勾。XML 仅作补证，不能把通用 `mStatusView` 存在判定为三项打勾。
7. 证据由协调端保存在本机忽略目录；本任务未读取真实证据、未操作手机、未保存真实 XML/聊天。

## 五、离线实现与验证（基础实现 2026-12-07；截至 2026-12-17）

已实现：

- `actions/boss/shortcuts.py`：顶部 `mTextView` 精确标签、消息流同名排除、同 bounds 可点击祖先、单次点击、确认/取消候选绑定、会话键核对和前后证据配对。
- `actions/boss/actions.py`：`tap_chat_shortcut` / `confirm_chat_shortcut` / `cancel_chat_shortcut` facade。
- `workflows/boss/chat_shortcut.py`：保存前后页面/XML/截图到忽略目录并生成脱敏摘要，不依赖数据库或 LLM。
- `cli/commands/chat_shortcut.py` 与 `cli/main.py`：`chat-shortcut` 正式命令、`--action`、`--expect-conversation`、单行 JSON。

离线验证：

```powershell
python -m unittest discover -s tests -v
```

`tests/test_boss_navigation.py` 的 `BossChatShortcutTests` 覆盖顶部与下方卡片同名、同 bounds 可点击祖先、错误页面/缺失/重复标签零点击、点击后无变化只保留一次点击、离开聊天页原样报告、真实确认弹窗唯一点击（含跨境简历确认）、明确取消单次点击并核对原会话、会话键不符不宣称关闭、已回到聊天或没有明确取消时零点击。`tests/test_cli/test_workflow.py` 覆盖 `confirm-*`/取消参数、路由和单行脱敏 JSON。

## 六、待实机与未测项

- 正式 CLI 在真实当前聊天的三个入口串行执行。
- 入口点击后弹窗的真实取消/安全返回路径。
- 顶部入口在真实版本是否均以 `mTextView` 暴露、标签是否完全等于“发简历/换微信/换电话”。
- 发简历入口的真实附件发送仍未经对方收件验证；已观察单击后顶部出现勾选、内嵌附件请求按钮变灰且无二次确认。
- 顶部三个图标的状态验收必须以原始截图裁剪为准；XML 中的通用 `mStatusView` 只能补证，单独存在不能证明三项均已打勾。
- 取消后真实聊天身份字段是否足以稳定核对原会话。
- 本工作流未接入自动未读批次，也未改变既有发送/确认授权。
