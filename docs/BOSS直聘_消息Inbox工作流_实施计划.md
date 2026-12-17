# BOSS直聘消息 Inbox 工作流

## 定位与状态

Inbox 是未读 HR 采集结果的本地待办读模型，支持只读清单与详情、设备只读核对、单条人工文本回复和关闭待办。T1–T7 已离线实施；T8 实机部分执行，正向核对和真实发送未完成；T9 export/apply 未实施。

## 现行合同

- `unread-messages` 是设备未读采集入口；Inbox 不自行扫描未读。`inbox list/show/dismiss` 只访问本地库；`inbox verify` 只定位和读取；`inbox reply` 是唯一显式发送入口。
- `verify` 重新核验手机端会话、目标入站及出站差异。`verified` 只表示核对成功，不授权发送；`missing` 仅在完整扫描后成立；预算耗尽为 `unverified`，重复候选为 `ambiguous`，新入站为 `superseded`。失败/不确定证据只更新 verification 展示依据，不伪造消息或覆盖 action 终态。
- `reply` 每次调用都重新 verify，全文输入核验后单击一次并检查新出站。成功后最新入站对应待办为 `answered`，更早入站待办为 `superseded`；`unknown` 不重放、不结清。
- `dismiss` 只关闭指定 pending 待办，不发送。可按待办主键精确关闭同一会话较早待办；不能批量或跨会话关闭。
- 人工已答复只有在目标入站之后、唯一关联到同一聊天的完整可读 outbound 证据才可核验；内容相同本身不足以证明已答复。
- 身份为公司与联系人；无公司时依次为联系人与职位、联系人与列表预览 SHA-256；有公司时职位不参与身份。清理工作流跳过存在 pending 待办的会话。
- CLI 对设备工作流使用同机 serial 级互斥；busy 即 `device_busy`，锁只覆盖同一主机。
- `inbox reconcile` 只处理 `reconcile` 且 `unknown_action_type=unread_resume` 的待办：按保存身份只读打开会话，读取顶部 `发简历/请求中/已发送/已查看` 标签与简历系统行；`executable` 收敛为 `not_performed`，`requested/done/系统已发送` 收敛为 `performed`，完整扫描后不存在收敛为 `superseded`；歧义、预算耗尽或标签未知保持 `blocked/unknown`。记录层以单事务更新 graph_action、pending followup 和 unread_discovery，保留原记录与审计，不发送、不删除。`--all` 采用串行设备取证保存 XML、`ThreadPoolExecutor` 有界并行纯 XML 判定、按输入顺序串行写回，`superseded` 同步写回；`auto run` 正常模式进入未读前发现此类待办时会自动执行一次只读 `inbox reconcile --all --max-seconds 0`，整批不设总时效且子进程不设硬超时，每条会话取证仍受单目标 90 秒设备调用上限约束。仍不调用 LLM；纯截图型 unknown 的可视核对仍未覆盖。

## 2026-12-17 已核实失败自动草稿的安全替换

- 新职位的 `send_text` 决定值在 `sha256`、`characters` 外保存 `conversation_key`。新职位、未读回复和 Inbox `reply` 均从业务库取得该会话已核实的自动草稿哈希；来源仅限本系统自动输入且明确未发送的记录（职位 `send_text` 为 `failed` 且 `action_taken=0`，或未读回复输入已尝试但对应回复尚未 `performed`）。
- `actions/boss/messages.py::send_text` 只有在输入框当前草稿的 SHA-256 精确命中允许集合时才清空并重输（先执行 `ADB_CLEAR_TEXT`）；正文相同的已核实草稿可直接复用发送。其它用户草稿或未知哈希仍返回 `draft_present` 并保持不触碰。该修复已有合成/内存库回归，未实机复验。

## 限制与未完成事项

- T8 实机：doctor、采集、list/show、保守 verify、reply 拦截和 dismiss 已执行；正向 verify 与真实发送未达成。曾发现 `resume_pending` 的 identity mismatch 会阻塞整批；相关修复仍需实机复验。
- 2026-12-13 `inbox reconcile` 离线实施并实机核对两条 12-12 的 `unread_resume` unknown，均收敛为 `not_performed`，清空 unknown discovery、pending followup 和 unknown graph_action；随后 `auto run` 进入未读处理，在聊天页暂停于 `top_entries_not_confirmed`（顶部入口未确认），零发送、零删除，现场保留。
- `reconcile` 仅覆盖 `unread_resume`；其它 unknown 动作类型仍按原 pending 合同处理。
- T9 export/apply 未实施。不同主机之间不提供设备排他。
- 未读状态不是可靠数据库标志；Inbox 是已采集数据的本地投影，不是手机实时镜像。

## 决策记录

- Inbox 查询不碰设备；核对只读，只有显式 reply 发送。
- `unknown` 保持待核对状态，不重放、不关闭。
- 生命周期状态落在既有 `workflow_decisions`，不新增业务表。

## 历史记录

逐字历史快照：[Inbox 工作流历史记录](_archive/BOSS直聘_消息Inbox工作流_实施计划-history.md)。
