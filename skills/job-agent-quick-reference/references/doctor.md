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

## 脚本边界

scripts/doctor.py 是可选的兼容包装器，最终仍以仓库根目录运行 python -m cli doctor。它不是另一套 doctor 实现。skill 中没有手机验收脚本或直接调用 device/workflow API 的脚本。

doctor 的其余检查项、退出码和结果字段以 doctor/AGENTS.md 与 cli/AGENTS.md 为准。设备解锁、登录、系统授权和业务操作不由 doctor 自动完成。
