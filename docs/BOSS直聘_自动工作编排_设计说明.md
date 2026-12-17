# 自动工作编排

`auto plan` 根据本机业务库和设备状态给出只读下一步建议；`auto run` 手动启动一次 supervisor，串行调用现有未读、新职位和清理工作流。

```powershell
python -m cli auto plan --serial SERIAL
python -m cli auto run --serial SERIAL
python -m cli auto run --serial SERIAL --dry-run
```

调度优先级为未读消息、新职位、清理、空闲。计划命令不执行任务；运行命令可能回复、发送招呼或删除手机端会话，并继承各工作流的默认授权与限制。`--dry-run` 强制只读。夜间策略会暂停新职位，未读与清理仍按调度规则处理。

设备掉线会停止运行。若某个工作流返回 unknown 或可能已产生但未核实的副作用，supervisor 会隔离该动作并切换只读；后续只允许运行 `cleanup --dry-run`。只读计划不会自动收敛未知结果；正式运行前 supervisor 可对特定旧未决项做只读核对。未读任务没有整批总时限，也没有子进程硬超时；新职位与清理仍受工作流超时限制。自动运行整体尚未通过实机验收；执行前应查看各工作流页面，特别是默认开启的未读五类授权动作，以及清理的删除边界。
