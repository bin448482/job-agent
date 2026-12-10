# Doctor 环境检查与修复

本页说明正式 doctor CLI 的用途和边界；仓库实现与 doctor/AGENTS.md、cli/AGENTS.md 不一致时，以当前代码和模块索引为准。

## 正式命令

在仓库根目录运行：

~~~text
python -m cli doctor check
python -m cli doctor check --json
python -m cli doctor check --workflow unread-messages --json
python -m cli doctor fix
python -m cli doctor fix --workflow unread-messages --json
~~~

check 执行只读环境检查，并默认报告未读 HR 共享预检及可选 Node/promptfoo 状态。普通检查不调用模型；--probe-llm 仅在显式请求时发送固定合成连通性探针。

fix 会执行 doctor 支持的本地修复并复查。fix --workflow unread-messages 只补齐缺失的未读工作流模板与目录，不覆盖已有文件、不初始化数据库，也不执行 ADB 操作。

## 运行观察器

~~~text
python -m cli doctor monitor [--operation ID | --latest] [--follow] [--summary] [--stop-request] [--steps N]
~~~

`doctor monitor` 读取 `data/logs/monitor/*.jsonl`，按 `--operation ID` 或 `--latest` 选择一次运行，显示阶段、活跃节点/分支、在途 LLM 调用、最近步骤、耗时和错误。`--follow` 边运行边刷新并在进程结束后退出；`--summary` 显示阶段与并行分支耗时分布；`--stop-request` 写入停止哨兵，请求运行中的工作流在后续节点边界停止。观察器不写业务库、不操作设备、不调用模型；停止请求只写哨兵，不直接中断当前动作。

## 脚本边界

scripts/doctor.py 是可选的兼容包装器，最终仍以仓库根目录运行 python -m cli doctor。它不是另一套 doctor 实现。skill 中没有手机验收脚本或直接调用设备原语/workflow API 的脚本。

doctor 的其余检查项、退出码和结果字段以 doctor/AGENTS.md 与 cli/AGENTS.md 为准。设备解锁、登录、系统授权和业务操作不由 doctor 自动完成。
