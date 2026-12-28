# 消息清理

消息清理支持只读扫描和正式删除，运行时必须明确选择一种模式：

```mermaid
flowchart TD
    START[选择清理模式] --> MODE{模式}
    MODE -->|dry-run| DRY[只读扫描并分类]
    DRY --> DRY_SCAN[向较旧方向连续扫描]
    DRY_SCAN --> SUMMARY[输出脱敏汇总，不改库或设备数据]
    MODE -->|delete| PREP[打开本地库并清除现有筛选]
    PREP --> FILTER{已确认未筛选}
    FILTER -->|否| STOP[停止，不删除]
    FILTER -->|是| OLDEST[从较旧方向寻找可确认最旧端]
    OLDEST --> SCAN[以小步重叠视口向较新方向扫描]
    SCAN --> CLASSIFY[按时间身份分类并检查 pending 保护]
    CLASSIFY -->|超期且身份唯一且无待办| AUDIT[先写删除审计]
    CLASSIFY -->|未超期或不确定或有待办| SKIP[记录跳过并继续]
    AUDIT -->|失败| STOP
    AUDIT -->|成功| DELETE[执行一次手机端删除]
    DELETE --> RESULT{删除结果}
    RESULT -->|已删除并核验| SCAN
    RESULT -->|unknown 或未执行| STOP
    SKIP --> SCAN
    SCAN --> MORE{仍有可扫描视口}
    MORE -->|是| SCROLL[滚动并核对相邻视口]
    SCROLL --> SCAN
    MORE -->|否| BOUNDARY{顶部与底部均已确认}
    BOUNDARY -->|否| PARTIAL[标记部分结果或边界未核实]
    BOUNDARY -->|是| COMPLETE[汇总完整扫描结果]
```

Dry-run 不删除、不写业务库；delete 遇到审计失败、unknown 或未执行会停止整批。

```powershell
python -m cli workflow cleanup --serial SERIAL --dry-run
python -m cli workflow cleanup --serial SERIAL --delete
```

默认保留期为 `MESSAGE_CLEANUP_DAYS=7`，按连续的 N 个 24 小时计算。dry-run 只读扫描并输出汇总，不删除或写业务库。delete 会清除并核验已有列表筛选，再从可确认的最旧端向较新方向扫描；列表为消息列表且存在 RecyclerView 但 XML 明确无筛选控件/容器时按未筛选（`filter_active=False`、保留 `filter_control_absent`）处理，不点筛选也不误报 `filter_unknown`；仅删除时间严格早于 cutoff、身份完整唯一的 HR 会话。未读状态不豁免符合条件的会话；系统会跳过时间、身份或分类不确定的候选，以及有 pending Inbox 待办的会话。

每项删除先写本地审计，再执行一次手机端删除。审计失败不执行；结果为 `unknown` 或明确未删除时停止整批，不重试。手机端会话被删后，本地消息和会话记录保留。扫描只有明确确认列表底部和顶部才算完整；到达约 30 天可见底部不证明更早历史已覆盖。

跨屏连续性遍历（dry-run 向下扫描与正式删除向较新方向）使用 `swipe_fraction=0.25` 的小步手势，目标是让相邻视口保留至少一行共同身份，避免整屏跨度把正常滚动误判为 `viewport_gap`；顶部归位与批量归位最旧端保持默认手势。相邻视口仍无法核对重叠时继续停止，不跳过缺口删除。该比例由合成合同测试覆盖，真实滚动重叠与耗时属于现场观察项，不作为验收通过前置条件。

`cleanup --delete` 已有真机现场实际删除超期会话记录（本机数据库记录保留）；真实列表覆盖、顶部未证明（`partial / top_not_verified`）与约 30 天边界属于现场观察项。模式互斥、筛选清除/恢复、视口重叠、先审计后删除、unknown 停止、pending 保护与结果字段由合成合同测试覆盖；测试体系与当前遗漏见 [测试验收体系说明](job-agent_测试验收体系_说明.md)。离线/合成结果不冒称为真机通过。
