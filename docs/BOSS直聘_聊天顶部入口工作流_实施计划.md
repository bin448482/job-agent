# BOSS直聘 聊天顶部入口工作流 实施计划

## 一、范围与边界

本工作流只处理**当前已打开的 BOSS 聊天页**顶部工具栏入口：

- `resume`：`发简历`
- `wechat`：`换微信`
- `phone`：`换电话`
- `cancel`：仅按当前页面明确取消关闭入口预览

不属于日常未读 HR 自动批次，不打开数据库，不调用 LLM，不确认交换/发送/删除，不点消息卡片，不二次发送。协调端在实机串行操作时使用本命令，每次只执行一个动作。

## 二、正式命令

```powershell
python -m cli workflow chat-shortcut --serial SERIAL --action resume
python -m cli workflow chat-shortcut --serial SERIAL --action wechat
python -m cli workflow chat-shortcut --serial SERIAL --action phone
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
   - 未提供时，比较关闭前可用的聊天字段与关闭后字段。
   - 缺失或不等：`closed_unverified`，不宣称已回到原会话。

## 四、实机脱敏观察（2026-12-07，协调端提供）

以下为协调端在真实手机上的脱敏步骤与状态，仅用于记录，不代表本任务执行了实机操作，也不构成未来默认授权：

1. 顶部“发简历”点击后仍在聊天页，附件发送未核实。
2. “换电话”出现交换电话确认弹窗；本次用户明确确认一次后，同一会话顶部显示请求中。
3. “换微信”出现独立交换微信确认框；用户随后单独确认一次，返回同一聊天页，电话和微信两个顶部入口均显示请求中，等待对方。
4. 上述确认是一次人工操作，不等同于电话/微信已交换完成，也不能作为未来自动确认的默认授权。
5. 证据由协调端保存在本机；本任务未读取真实证据、未操作手机、未保存真实 XML/聊天。

## 五、离线实现与验证（2026-12-07）

已实现：

- `actions/boss/shortcuts.py`：顶部 `mTextView` 精确标签、消息流同名排除、同 bounds 可点击祖先、单次点击、明确取消、会话键核对和前后证据配对。
- `actions/boss/actions.py`：`tap_chat_shortcut` / `cancel_chat_shortcut` facade。
- `workflows/boss/chat_shortcut.py`：保存前后页面/XML/截图到忽略目录并生成脱敏摘要，不依赖数据库或 LLM。
- `cli/commands/chat_shortcut.py` 与 `cli/main.py`：`chat-shortcut` 正式命令、`--action`、`--expect-conversation`、单行 JSON。

离线验证：

```powershell
python -m unittest discover -s tests -v
```

`tests/test_boss_navigation.py` 的 `BossChatShortcutTests` 覆盖顶部与下方卡片同名、同 bounds 可点击祖先、错误页面/缺失/重复标签零点击、点击后无变化只保留一次点击、离开聊天页原样报告、明确取消单次点击并核对原会话、会话键不符不宣称关闭、已回到聊天或没有明确取消时零点击。`tests/test_cli/test_workflow.py` 覆盖命令参数、路由和单行脱敏 JSON。

## 六、待实机与未测项

- 正式 CLI 在真实当前聊天的三个入口串行执行。
- 入口点击后弹窗的真实取消/安全返回路径。
- 顶部入口在真实版本是否均以 `mTextView` 暴露、标签是否完全等于“发简历/换微信/换电话”。
- 发简历入口是否实际发送附件或仅打开选择界面。
- 取消后真实聊天身份字段是否足以稳定核对原会话。
- 本工作流未接入自动未读批次，也未改变既有发送/确认授权。
