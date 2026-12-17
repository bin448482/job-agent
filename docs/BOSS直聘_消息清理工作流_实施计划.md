# BOSS直聘消息清理工作流

## 定位与状态

按配置保留期扫描 BOSS 手机消息列表，并对严格超期且身份、类型、时间均可证明的 HR 会话执行手机端整会话删除。本机 SQLite 中的会话和消息历史保留。只读 `cleanup --dry-run` 与正式 `cleanup --delete` 已离线实现；B4 删除动作已合入并有合成回归，真实删除尚未完成实机验收。

## 现行合同

- CLI：`python -m cli workflow cleanup --serial SERIAL --dry-run` 或 `python -m cli workflow cleanup --serial SERIAL --delete`。必须且只能选择一种模式；缺省返回 `mode_required`。
- 保留期由 `.env` 的 `MESSAGE_CLEANUP_DAYS` 配置，默认 7 天，正整数，严格按 N 个 24 小时计算。
- `--max-seconds` 为本次清理共享的正整数预算，默认 600 秒；dry-run 预算耗尽时保留已确认计数并返回 `scan_complete=false`、`scan_reason=budget_exhausted`，不产生删除副作用；delete 预算耗尽时保留已删除计数并以 `stopped/partial` + `reason=budget_exhausted` 收尾，不重放后续删除。`auto run` 为 new-jobs/cleanup 子进程传入 `--workflow-timeout-s` 对应预算，并额外设置 `workflow_timeout_s+60` 秒硬超时；未读无总时效不改变清理约束。
- `--dry-run` 只读扫描并输出脱敏计数，不执行删除。`--delete` 清除运行前已有筛选并核验未筛选，不应用“已读”筛选，也不恢复原筛选；结束保持未筛选。最多每批 4 次向旧内容滚动后读取一个视口，只有显式底部标记才证明抵达当前可加载列表最旧端；无进展且无标记时零删除并停止。之后由旧向新单遍逐屏处理，删除后重读当前视口，本屏无候选才向新内容滚动；视口断档或缺少显式最新端标记时停止或报告 partial。
- 超期 HR 不论 unread 为 True、False 或 None 均可成为候选；dry-run 仍分别统计 `pending_unread` / `unread_unknown`，不改写原始未读事实。
- 系统/未知类型、活动时间未知、身份不完整或候选歧义均不删除。只删除 BOSS 手机上的整个会话，不撤回单条消息，不删除本机记录。
- 删除前写审计，删除后重读核验；`unknown` 立即停止且不重放。逐屏继续时删除一条后重读当前视口，无候选才向较新方向滚动。批次结束保持未筛选状态，不恢复运行前被清除的筛选。
- 同一会话身份为公司与联系人；无公司时依次使用联系人与职位、联系人与列表预览 SHA-256；有公司时职位不参与身份。清理跳过存在 pending Inbox 待办的目标。

## 限制与未完成事项

- 正式删除批次仍未实机验收；2026-12-10 有一次实机尝试误报 unknown（实际已删除），删除锚点扫描已修正但尚未重跑。
- 列表底部“30 天”历史边界尚未证明，不能声称覆盖全部历史。
- 只对当前可遍历并有证据的范围作结论；列表暂时不可见不等于已删除。

## 决策记录

- 用户确认超期 HR 会话无论未读状态均可删除；未知类型、时间或身份仍不删除。
- 删除的对象是手机端整个会话，本地历史和审计记录保留。
- dry-run 与 delete 必须显式二选一，未知结果不重放。

## 历史记录

逐字历史快照：[消息清理工作流历史记录](_archive/BOSS直聘_消息清理工作流_实施计划-history.md)。
