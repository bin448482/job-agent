# 自动工作编排

`auto plan` 根据本机业务库和设备状态给出只读下一步建议；`auto run` 手动启动一次 supervisor，串行调用现有未读、新职位和清理工作流。

```mermaid
flowchart TD
    PLAN[auto plan 读取状态] --> PLAN_DEVICE{设备可用}
    PLAN_DEVICE -->|否| PLAN_RESULT[只输出停止建议，不执行]
    PLAN_DEVICE -->|是| PRIORITY{未读优先，其次职位，再清理}
    PRIORITY --> PLAN_RESULT[只输出建议，不执行]
    RUN[auto run 启动] --> RECONCILE[只读核对特定旧未决项]
    RECONCILE --> DEVICE{设备在线}
    DEVICE -->|否| STOP[停止运行]
    DEVICE -->|是| NIGHT{是否处于夜间}
    NIGHT -->|是| SELECT_NIGHT{未读或清理待处理}
    NIGHT -->|否| SELECT{选择下一项}
    SELECT_NIGHT -->|有未读| UNREAD[运行未读工作流]
    SELECT_NIGHT -->|无未读但清理待处理| CLEAN[运行清理工作流]
    SELECT_NIGHT -->|都没有| IDLE[空闲或结束]
    SELECT -->|未读| UNREAD
    SELECT -->|新职位| JOBS[运行新职位工作流]
    SELECT -->|清理| CLEAN
    SELECT -->|无任务| IDLE
    UNREAD --> RESULT{结果含 unknown 或未核实副作用}
    JOBS --> RESULT
    CLEAN --> RESULT
    RESULT -->|是| QUARANTINE[隔离对应动作并切换只读]
    QUARANTINE --> DRY[仅允许 cleanup dry-run]
    RESULT -->|否| NIGHT
```

夜间策略只暂停新职位；设备掉线停止运行。未读没有整批总时限，新职位和清理受各自超时约束。

```powershell
python -m cli auto plan --serial SERIAL
python -m cli auto run --serial SERIAL
python -m cli auto run --serial SERIAL --dry-run
```

调度优先级为未读消息、新职位、清理、空闲。计划命令不执行任务；运行命令可能回复、发送招呼或删除手机端会话，并继承各工作流的默认授权与限制。`--dry-run` 强制只读。夜间策略会暂停新职位，未读与清理仍按调度规则处理。

设备掉线会停止运行。若某个工作流返回 unknown 或可能已产生但未核实的副作用，supervisor 会隔离该动作并切换只读；后续只允许运行 `cleanup --dry-run`。只读计划不会自动收敛未知结果；正式运行前 supervisor 可对特定旧未决项做只读核对。未读任务没有整批总时限，也没有子进程硬超时；新职位与清理仍受工作流超时限制。自动运行整体尚未通过实机验收；执行前应查看各工作流页面，特别是默认开启的未读五类授权动作，以及清理的删除边界。
