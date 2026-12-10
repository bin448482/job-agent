# BOSS actions 源码/API 只读参考

此页帮助阅读 actions/boss/ 的公共合同，不是设备操作指南。以下签名仅供源码开发和单元测试说明；真实设备、沟通、发送及验收都必须从正式 workflow CLI 执行。

## Facade 合同

公共 facade 位于 actions/boss/actions.py。常用方法的当前签名：

~~~text
inspect_page(*, timeout_s: float) -> PageState
enter_app(*, timeout_s: float) -> PageState
open_messages(*, timeout_s: float) -> PageState
open_jobs(source: JobsSource | str, *, timeout_s: float) -> PageState
return_to(target: NavigationTarget | str, *, timeout_s: float) -> PageState

read_job_list(*, timeout_s: float) -> ListPage[JobSummary]
scroll_jobs(direction: str, *, timeout_s: float) -> ListPage[JobSummary]
open_job(ref: JobRef, *, timeout_s: float) -> JobDetail
read_job_detail(*, timeout_s: float) -> JobDetail
start_conversation(ref: JobRef, *, timeout_s: float) -> ConversationStartResult

set_conversation_filter(mode: ConversationFilterMode | str, *, timeout_s: float) -> ListPage[ConversationSummary]
restore_conversation_filter(*, original_active: bool, timeout_s: float) -> ListPage[ConversationSummary]
read_conversation_list(*, timeout_s: float) -> ListPage[ConversationSummary]
scroll_conversations(direction: str, *, timeout_s: float) -> ListPage[ConversationSummary]
open_conversation(ref: ConversationRef | str, *, timeout_s: float) -> ConversationView
read_conversation(*, timeout_s: float, expected_ref: ConversationRef | None = None) -> ConversationView
scroll_conversation(direction: str, *, timeout_s: float, expected_ref: ConversationRef | None = None) -> ConversationView

send_text(ref: ConversationRef, text: str, *, keyboard_package: str, timeout_s: float, resume_verified_draft: bool = False) -> SendTextResult
~~~

open_jobs 的来源合同包含 new_notice、new_tab、recommended；不能仅凭来源枚举推断具体现场已验证。职位和会话列表结果都保留当前视口范围，不代表完整列表或完整 JD。

## 动作与结果

- B0 导航与 B1 职位读取由 navigation.py 和 jobs.py 实现。
- B2 沟通与文本发送由 messages.py 实现。send_text 会核验会话与输入文本、只点击一次发送，并返回发送核验和输入法恢复状态；这是可能产生真实副作用的内部 API。
- B3 会话读取、筛选、身份和未读证据也由 messages.py 实现。
- B4 `delete_conversation` 位于 cleanup.py / `BossActions` facade，是会删除 BOSS 会话的内部 API，可能产生真实副作用。只能经正式 `python -m cli workflow cleanup --serial SERIAL --delete` 批次使用；该动作及批次已有合成回归，但真实删除尚未实机验收。
- ConversationView 和 SendTextResult 不代表工作流决策、数据库审计或实机验收完成；这些由 workflows/ 和正式 CLI 负责。
- 点击、沟通或发送异常若结果 unknown，依据工作流计划保留现场并停止重放。

B4 删除动作自身不判断保留天数、未读状态或候选资格，也不是验收入口。`--dry-run` 不会调用删除；源码签名和动作合同只用于阅读实现，不要直接调用内部 API 操作设备或删除数据。

源码文件：actions/boss/actions.py、actions/boss/jobs.py、actions/boss/messages.py、actions/boss/types.py。BOSS 实机校准和阶段状态见根目录引用的实施计划。
