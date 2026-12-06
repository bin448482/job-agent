# cli/commands 目录指南

## 目录职责

提供 `python -m cli` 的命令处理器。新职位和未读 HR 命令负责加载已解析配置、检查各自启动合同、绑定调用方给出的设备 serial 和格式化状态 JSON；业务顺序分别由工作流模块实现。

## 文件索引

- `doctor.py`：环境 doctor check/fix、未读 HR 共享预检与设备/数据库/工作流诊断命令；`doctor adb`/`status` 的 ADB 诊断复用共享只读二进制、server 和唯一设备合同，不启动 server。
- `query.py`：只读 SQLite 职位/会话查询命令。
- `workflow.py`：保留通用工作流命令，并将 `new-jobs` 和 `unread-messages` 路由到专用处理器；数据库路径覆盖仅用于后者。
- `new_jobs.py`：LLM 配置前置校验、临时连接/trace 资源及 `new-jobs` 单行 JSON 输出。
- `unread_messages.py`：普通决策模式先执行 LLM/profile/prompt 共享预检；`--capture-only` 跳过模型预检和画像加载。两种模式均只打开并校验既有 SQLite 业务库，再构建设备资源运行 `unread-messages`；失败不隐式建库。工作流返回脱敏运行期恢复摘要；CLI 不自行调用 `doctor fix`。
- `__init__.py`：按需导出 doctor、query 和通用 workflow 处理器，隔离各命令的运行时依赖。
- `AGENTS.md`：本目录索引和 CLI 输出约束。
- `CLAUDE.md`：仅包含 `@AGENTS.md`。

## 运行合同

`python -m cli workflow new-jobs --serial SERIAL [--max-seconds N] [--manual]` 使用 `.env` 文件配置，不读取系统环境变量；命令始终输出单行 JSON，无需 `--format` 开关。`--manual`将人工确认授权传给批次入口，仅绕过冷却，日限和unknown暂停保持；默认仍遵守冷却。固定文案不请求LLM，保留配置校验；缺少有效配置时不得创建数据库连接、设备对象或调用设备；输出不得包含职位/消息正文、HTTP 原始响应或 Authorization。

`python -m cli workflow unread-messages --serial SERIAL [--max-seconds N] [--authorize-replies] [--db PATH] [--max-conversations N] [--capture-only]` 的普通决策模式复用 doctor 的 `check_llm_preflight()`，预检失败不得打开数据库或创建设备；`--capture-only` 明确绕过模型/profile预检与加载，业务路径不调用意图或等待适配器。两种模式均以 `open_db(settings.db_path, initialize=False, create=False)` 打开并校验既有业务库，失败时不创建文件、不构建设备。`--db` 只在本次进程内覆盖未读命令的 `Settings.db_path`，不读取额外配置文件；指定库必须已存在、`quick_check` 通过且包含完整九表。其他 workflow（包括 `new-jobs`）传入 `--db` 时明确拒绝。`--max-conversations N` 必须是正整数，范围计入被确认的 pending 恢复和新未读会话；缺省不限制并维持原有行为。达到上限后立即结束扫描并执行原筛选恢复。`--capture-only` 只筛选、登记 pending、打开已核验未读 HR 会话并采集证据，不执行语义判断、草稿/等待话术生成或发送；结果含模式、会话上限、采集数和未做意图判定标记。unknown导航/未读/身份/采集结果不会扩大范围。发送授权只由普通决策模式的 `--authorize-replies` 使用，`decision_pending` 永不构成发送授权。结果始终为单行 JSON；离线测试不构成实机验收。

本目录不运行真实设备/API 验证；批次完整离线检查位于忽略的本机临时目录。

`doctor check` 使用 `llm.preflight.check_llm_preflight()` 的共享合同；需要接入未读工作流预检的编排入口也应直接复用该函数，传入同一项目的已解析 `Settings`、profile 路径、仓库根、prompt 目录和 `.env` 路径。缺少 Pydantic 时，doctor 仍能输出其他环境检查并报告该依赖阻断；这条预检不会应用于 `new-jobs`。
