# 自动工作编排

`auto plan` 根据本机业务库和设备状态给出只读下一步建议；`auto run` 手动启动一次 supervisor，串行调用现有未读、新职位和清理工作流。

```mermaid
flowchart TD
    PLAN[auto plan 读取状态] --> PLAN_DEVICE{设备可用}
    PLAN_DEVICE -->|否| PLAN_RESULT[只输出停止建议，不执行]
    PLAN_DEVICE -->|是| PRIORITY{未读优先，其次职位，再清理}
    PRIORITY --> PLAN_RESULT[只输出建议，不执行]
    RUN[auto run 启动] --> RECONCILE[只读核对顶部入口 reconcile 待办]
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
    UNREAD --> UNREAD_STATE{未读结果}
    UNREAD_STATE -->|completed 或明确无未读| RESULT{结果含 unknown 或未核实副作用}
    UNREAD_STATE -->|partial/blocked 等未完成| RETRY[保持未读优先并有界重试]
    RETRY -->|重试耗尽| UNREAD_HALT[停止并报 unread_incomplete]
    RETRY -->|本轮继续| NIGHT
    JOBS --> RESULT
    CLEAN --> RESULT
    RESULT -->|是| QUARANTINE[隔离对应动作并切换只读]
    QUARANTINE --> DRY[仅允许 cleanup dry-run]
    RESULT -->|否| NIGHT
```

## RECONCILE 内部并行说明（新增图，原流程图保留）

```mermaid
flowchart TD
    ENTRY[auto run 未读前置阶段] --> CAPTURE[串行取证：逐条打开目标会话、保存 XML、返回列表]
    CAPTURE --> FANOUT{按目标 XML 分发判定}
    FANOUT --> JUDGE_A[纯本地规则 XML 判定]
    FANOUT --> JUDGE_B[纯本地规则 XML 判定]
    FANOUT --> JUDGE_MORE[其他 XML 判定，线程池最多并行 4 项]
    JUDGE_A --> JOIN[保序汇合：按输入顺序收集结果]
    JUDGE_B --> JOIN
    JUDGE_MORE --> JOIN
    JOIN --> WRITEBACK[串行写回本地记录]
    WRITEBACK --> RESUME[返回原流程图，继续设备检查与未读调度]
```

- 并行只发生在 reconcile 内部的 XML 判定阶段；该阶段只用本地规则，不访问设备、数据库或 LLM。
- 目标会话取证逐条串行进行；判定结果按输入顺序汇合，再串行写回本地记录。
- XML 判定完成的先后顺序不会改变写回顺序。
- 此处 reconcile 用于只读核对并收敛顶部入口 unknown（unread_resume 及 wechat/phone 入口/确认），不发送消息、不删除会话；核对结果会更新 graph_action/followup/discovery 记录。`auto run` 检测到任一顶部入口 `reconcile` 待办即运行该前置阶段；证据不足时仍保持 pending 并留下可操作原因，未读 admission 继续保守暂停，不重放副作用。
- 自动层的未读、新职位、清理工作流仍按优先级顺序调度；图中的扇出只表示 reconcile 内部判定并行，不表示多个工作流并行运行。

夜间策略只暂停新职位；设备掉线停止运行。未读没有整批总时限，新职位和清理受各自超时约束。

```powershell
python -m cli auto plan --serial SERIAL
python -m cli auto run --serial SERIAL
python -m cli auto run --serial SERIAL --dry-run
```

调度优先级为未读消息、新职位、清理、空闲。计划命令不执行任务；运行命令可能回复、发送招呼或删除手机端会话，并继承各工作流的默认授权与限制。`--dry-run` 强制只读。夜间策略会暂停新职位，未读与清理仍按调度规则处理。

设备掉线会停止运行。若某个工作流返回 unknown 或可能已产生但未核实的副作用，supervisor 会隔离该动作并切换只读；后续只允许运行 `cleanup --dry-run`，不会执行 `cleanup --delete` 或 `new_jobs`。只读计划不会自动收敛未知结果；正式运行前 supervisor 可对特定旧未决项做只读核对。未读任务没有整批总时限，也没有子进程硬超时；新职位与清理仍受工作流超时限制。

未读最高优先级只在未读工作流明确返回 `completed` 时释放：任何 `partial`（包括 `list_coverage_unproven`、`list_scroll_no_progress`、`unread_budget_exhausted` 等）或 `blocked` 等非完成结果都保持 `unread_pending`，在同一轮按有界重试（默认 `max_unread_retries=2`，即首次失败后最多再试 2 次）继续调用未读工作流；每次重试前仍由未读工作流自行执行身份、已消费、幂等和 unknown 不重放保护。重试耗尽后 supervisor 以 `stopped_reason=unread_incomplete` 停机、最后一步记录 `halted_reason=unread_retry_exhausted`，输出载荷与 journal 保留脱敏 `unread_incomplete`/`unread_retries`，`status=halted` 且退出码 1；期间不会把 `new_jobs` 或 `cleanup --delete` 提到未读之前，也不伪报 `completed`。未读结果保留 `partial/list_coverage_unproven` 的真实语义，并额外暴露脱敏 `coverage_unproven`/`observed_viewports`；`unread_remaining` 在无法读取设备时仍为 `null`，不把未证明的列表覆盖改写为完整。自动运行整体尚未通过实机验收；执行前应查看各工作流页面，特别是默认开启的未读五类授权动作，以及清理的删除边界。
