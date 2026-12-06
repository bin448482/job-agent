# Doctor 环境检查与修复

本文是 `job-agent-quick-reference` skill 的 doctor 详细参考。`SKILL.md` 只保留触发条件和最短路径，本文按需加载。

## 用途

doctor 负责本机环境体检和可安全自动执行的修复。它不安装 Python/ADB、不修改 PATH、不安装手机应用、不切换输入法、不重建数据库、不访问网络。

相关实现（路径相对仓库根）：

- 检查：`doctor/checks.py`
- 修复：`doctor/fixer.py`
- CLI：`cli/commands/doctor.py`
- 设计：`docs/doctor_design.md`

## 命令

在仓库根目录运行：

```bash
python -m cli doctor check          # 只读检查
python -m cli doctor check --json   # 稳定 JSON 输出
python -m cli doctor fix            # 安全修复，然后复验
python -m cli doctor check --workflow unread-messages --json  # 指定未读工作流共享预检
python -m cli doctor fix --workflow unread-messages --json    # 只初始化该工作流缺失模板
python -m cli doctor check --probe-llm --json                  # 显式发送一次合成 LLM 探针
```

也可使用 skill 自带脚本：

```bash
python skills/job-agent-quick-reference/scripts/doctor.py check
python skills/job-agent-quick-reference/scripts/doctor.py check --json
python skills/job-agent-quick-reference/scripts/doctor.py fix
```

脚本会自动定位仓库根目录；在 skill 副本目录中运行时同样可用。

## 退出码

| 退出码 | 状态 | 含义 |
|---|---|---|
| `0` | `ok` | 无 `ERROR` / `CONFIG_ERROR`，允许 `WARN` / `SKIP` |
| `1` | `fail` | 至少一项 `ERROR` |
| `2` | `config_error` | 至少一项 `CONFIG_ERROR`，优先级高于普通失败 |

单项状态为 `PASS`、`WARN`、`ERROR`、`CONFIG_ERROR`、`SKIP`。`SKIP` 表示依赖缺失、无法执行，不等于通过。

## 环境检查与工作流预检

| ID | 检查内容 | 常见修复或人工步骤 |
|---|---|---|
| `host.python` | Python 版本和解释器路径 | 安装/切换 Python；doctor 不自动处理 |
| `repo.cwd` | 当前目录与仓库根一致 | 切换到仓库根目录 |
| `config.env` | `.env` 存在、可解析、必需键齐全 | `doctor fix` 仅在缺失时生成 |
| `adb.binary` | `adb` 可执行文件与版本 | 安装 Platform-Tools、设置 `.env` 的 `ADB_PATH` 或加入 PATH |
| `adb.server` | ADB server 是否可达 | `doctor fix` 可执行 `adb start-server` |
| `adb.devices` | 是否存在唯一可用设备 | 解锁手机、确认 USB 调试授权；处理 `unauthorized` / `offline` |
| `adb.app` | 配置的 BOSS 包是否安装 | 人工安装 BOSS；doctor 不自动安装 |
| `adb.ime` | 显式组件与默认输入法一致；默认入口则按 `ADB_KEYBOARD_PACKAGE` 验证唯一注册组件 | 安装/启用配置包；不要求改变默认输入法 |
| `database.file` | 数据库文件存在且可读 | `doctor fix` 可初始化空库 |
| `database.schema` | 表/视图与当前 schema 一致 | 不自动迁移；备份后人工处理 |
| `database.writable` | 数据库及父目录可写 | 修复文件权限；doctor 不改 ACL |
| `trace.directory` | trace 目录存在且可写 | `doctor fix` 可创建目录 |
| `smoke.imports` | 核心模块（doctor、cli、device）可导入 | 检查分支/目录是否完整、是否在仓库根运行 |
| `workflow.unread_messages` | 复用 `llm.preflight.check_llm_preflight()` 检查 `.env` 中 LLM 配置、Pydantic v2、提示词、画像及其 Git 忽略状态；画像无可答事实不阻断 | 按稳定阻断码补齐配置；不显示画像/密钥，不执行网络或模型探针 |
| `evals.node` / `evals.promptfoo` | 可选评估工具状态；缺失为 `SKIP` | 仅评估时安装 Node.js 和 promptfoo |
| `workflow.llm_probe` | 默认 `SKIP`；只在 `doctor check --probe-llm` 发出一次固定合成请求 | 核对 LLM 配置；探针不读取画像或会话内容 |

普通 `doctor check` 默认包含未读 HR 预检和可选 Node/promptfoo 状态；`--workflow unread-messages` 在报告中标明工作流。doctor 在加载共享预检前独立报告 Pydantic 缺失，因此仍能输出完整环境报告。模型探针默认不发请求，必须显式传 `--probe-llm`。`new-jobs` 不依赖此工作流预检。

## 修复顺序

`doctor fix` 按以下顺序执行，每步幂等，失败后停止有依赖的后续步骤，最后再跑一次只读检查：

1. 生成缺失的 `.env`（不覆盖已有文件）。
2. 创建配置所需的 trace 和数据库父目录。
3. 初始化缺失的数据库；已有数据库不覆盖、不清空、不自动迁移。
4. ADB 可执行且 server 未运行时启动 `adb start-server`；不杀死已有 server。
5. 重新执行 `doctor check` 并输出最终结果。

不删除已生成的 `.env`、目录或数据库；不停止已启动的 ADB server。

`doctor fix --workflow unread-messages` 使用 `.env.example` 创建缺失 `.env`，并从画像模板创建 `facts: []` 的缺失 `profile.local.json`，创建缺失的提示词与 `data/evals/` 目录。已有文件只报告保留，不覆盖；此专用修复不初始化数据库或执行 ADB 修复，重复运行幂等。

## JSON 契约

`--json` 在 stdout 输出单个 JSON 文档，不夹杂进度文本：

```json
{
  "schema_version": "1",
  "command": "doctor check",
  "status": "ok",
  "exit_code": 0,
  "platform": "Windows",
  "checks": [
    {
      "id": "host.python",
      "category": "host",
      "status": "PASS",
      "summary": "Python 3.13",
      "remediation": null
    }
  ]
}
```

文本和 JSON 使用同一结果对象，退出码必须一致。输出不得包含 `.env` 值、设备序列号或凭据。

## 常见问题

- **`config.env` 报 CONFIG_ERROR**：确认在仓库根运行；首次使用可 `Copy-Item .env.example .env`，或运行 `doctor fix` 生成缺失模板。
- **`adb.binary` 失败**：先确认 `adb version` 可用；不可用时安装 Android SDK Platform-Tools，并在 `.env` 设置绝对路径。
- **`adb.devices` 为 `unauthorized`**：解锁手机，重新插拔 USB，在手机上确认 RSA 调试授权。
- **`adb.devices` 为 `offline`**：重新插拔或重启 ADB server；仍失败时检查 USB 模式/驱动。
- **多台设备**：当前工作流期望唯一可用设备；先只保留一台在线设备。
- **`database.schema` 失败**：不要重建或覆盖；先备份数据库，再按 `docs/doctor_design.md` 处理。
- **`smoke.imports` 失败**：确认当前分支包含所需模块，并在仓库根运行。

## 边界

- `check` 只读，不创建文件、不启动 server、不写设备。
- `fix` 只做本机初始化与 ADB server 启动，不触碰手机数据。
- 设备授权、应用安装、输入法切换只能人工完成，doctor 只给步骤。
