# 消息清理

消息清理支持只读扫描和正式删除，运行时必须明确选择一种模式：

```powershell
python -m cli workflow cleanup --serial SERIAL --dry-run
python -m cli workflow cleanup --serial SERIAL --delete
```

默认保留期为 `MESSAGE_CLEANUP_DAYS=7`，按连续的 N 个 24 小时计算。dry-run 只读扫描并输出汇总，不删除或写业务库。delete 会清除并核验已有列表筛选，再从可确认的最旧端向较新方向扫描；仅删除时间严格早于 cutoff、身份完整唯一的 HR 会话。未读状态不豁免符合条件的会话；系统会跳过时间、身份或分类不确定的候选，以及有 pending Inbox 待办的会话。

每项删除先写本地审计，再执行一次手机端删除。审计失败不执行；结果为 `unknown` 或明确未删除时停止整批，不重试。手机端会话被删后，本地消息和会话记录保留。扫描只有明确确认列表底部和顶部才算完整；到达约 30 天可见底部不证明更早历史已覆盖。

正式删除尚未完成实机验收，底部历史边界也未确认。离线回归不代表真实删除通过。
