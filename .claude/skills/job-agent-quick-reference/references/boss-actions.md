# BOSS actions 源码/API 只读参考

此页用于阅读 `actions/boss/` 实现，不是设备操作指南。以下 facade 是源码合同；真实设备与业务操作必须通过正式 CLI。

## `BossActions` facade

公共类在 `actions/boss/actions.py`。主要方法签名：

```text
inspect_page(*, timeout_s) -> PageState
read_page_snapshot(*, timeout_s) -> tuple[PageState, str | None]
enter_app(*, timeout_s) -> PageState
open_messages(*, timeout_s, before=None) -> PageState
open_jobs(source, *, timeout_s) -> PageState
return_to(target, *, timeout_s) -> PageState
read_job_list(*, timeout_s) -> ListPage[JobSummary]
scroll_jobs(direction, *, timeout_s) -> ListPage[JobSummary]
open_job(ref, *, timeout_s, evidence_dir=None) -> JobDetail
read_job_detail(*, timeout_s) -> JobDetail
start_conversation(ref, *, timeout_s) -> ConversationStartResult
set_conversation_filter(mode, *, timeout_s, before=None) -> ListPage[ConversationSummary]
restore_conversation_filter(*, original_active, timeout_s, before=None) -> ListPage[ConversationSummary]
read_conversation_list(*, timeout_s, include_screenshot=True) -> ListPage[ConversationSummary]
scroll_conversations(direction, *, timeout_s, before=None, swipe_count=1, swipe_fraction=None) -> ListPage[ConversationSummary]
open_conversation(ref, *, timeout_s, listing=None) -> ConversationView
read_conversation(*, timeout_s, expected_ref=None) -> ConversationView
scroll_conversation(direction, *, timeout_s, expected_ref=None) -> ConversationView
locate_message(*, timeout_s, ref=None, message_key=None, content=None) -> MessageLocation
locate_conversation(ref, *, timeout_s) -> ConversationLocation
capture_recovery_evidence(*, timeout_s) -> RecoveryEvidence
acknowledge_dialog(candidate_id, *, timeout_s, expected_label=None) -> DialogAcknowledgmentResult
tap_chat_shortcut(action, *, timeout_s) -> ChatShortcutResult
confirm_chat_shortcut(action, *, timeout_s) -> ChatShortcutResult
cancel_chat_shortcut(*, timeout_s, expected_conversation=None) -> ChatShortcutResult
delete_conversation(ref, *, timeout_s, before=None) -> DeleteConversationResult
send_text(ref, text, *, keyboard_package, timeout_s, resume_verified_draft=False, before_send=None, on_input_verified=None, verify_identity=True, replace_verified_draft_sha256=()) -> SendTextResult
```

可选复用参数 `before`、`listing` 允许上层传入刚读取的页面或列表，避免重复读取；`read_conversation_list` 的 `include_screenshot` 控制是否同时取视觉未读证据。`open_job` 的 `evidence_dir` 保存本机同次点击前后证据。`send_text` 默认核验会话身份；`before_send` 只用于 XML 输入歧义，`on_input_verified` 在点击发送前登记输入终态，`replace_verified_draft_sha256` 只替换上层已核实的旧草稿哈希。跳过身份核验须由上层明确传 `verify_identity=False`。

## 文件归属与边界

- `navigation.py`：B0 导航与页面读取；`jobs.py`：B1 职位列表、详情和打开。
- `messages/`（兼容包，子模块按职责拆分）：B2 文本发送、B3 会话列表/读取、筛选及定位。
- `shortcuts.py`：聊天顶部入口及确认/取消预览。
- `recovery.py`：恢复证据采集与弹窗确认。
- `cleanup.py`：B4 会话删除。
- `types.py`、`_xml.py`：共享结果类型和 XML 辅助逻辑。

`delete_conversation` 不判断保留天数、未读状态或候选资格；上层正式 cleanup 工作流负责资格筛选和先审计再删除。`send_text`、删除及顶部动作都可能产生设备副作用。结果 unknown 时保留现场，不重放。Facade、设备原语和动作模块只供源码理解及离线 mock 测试，不直接作为真实设备入口。
