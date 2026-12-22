# Doctor 环境检查与修复

本文是正式 doctor CLI 的参考。命令实现见 `cli/commands/doctor.py`，参数路由见 `cli/main.py`；检查能力与限制见 `doctor/AGENTS.md`。

## 命令

```text
python -m cli doctor {status|adb|database|workflow|check|fix} [--format text|json] [--workflow unread-messages] [--profile PATH] [--probe-llm|--no-probe-llm]
```

`status` 查看诊断状态；`adb`、`database`、`workflow` 分别诊断设备、数据库和工作流。`check` 运行只读环境检查，`fix` 运行受支持的本地修复。`--json` 是 `--format json` 的兼容形式。参数帮助可用 `python -m cli doctor check --help` 查看，不读取 `.env`。

## LLM 探针

探针有三种状态：

- `check --workflow unread-messages`：默认发送一次固定合成连通性探针；`--no-probe-llm` 关闭。
- 未指定 workflow：默认不探针；只有显式 `--probe-llm` 才发送一次探针。
- `fix`：不允许开启探针（`--probe-llm` 会被拒绝）。

普通 check 仍会报告未读共享预检项；这不等于发送探针，预检项本身只做本地核对。探针使用固定合成内容，不包含业务聊天、画像或凭据。默认输出为多行文本，`--json`/`--format json` 才输出单行结构化结果；退出码以 `cli/commands/doctor.py` 与 `doctor/checks.py` 的 `exit_code_for` 为准：有 CONFIG_ERROR 返回 2，有 ERROR 返回 1，其余返回 0（可含 SKIP）。

## 修复与脚本

`fix --workflow unread-messages` 只补缺失模板和目录，不覆盖已有文件，不初始化数据库，也不执行设备工作流。`skills/job-agent-quick-reference/scripts/doctor.py` 是兼容包装器：只解析 `check/fix`、JSON、仓库路径，并将额外 doctor 参数转发给仓库根目录的 `python -m cli doctor`；它不实现诊断、不扩成工作流或设备入口。

实机工作流须从正式 workflow CLI 启动。设备解锁、登录、系统授权和业务操作不由 doctor 自动完成。
