# cli 模块索引

## 目录职责

`cli/` 是 job-agent 的命令行接口模块，提供本地开发和测试的 CLI 工具。

## 文件结构

- `__init__.py`: 导出主函数 `main()`
- `__main__.py`: 支持 `python -m cli` 的入口点
- `main.py`: 命令路由和参数解析（argparse）
- `commands/`: 子命令实现模块
  - `__init__.py`: 导出 doctor、query 和通用 workflow 处理器
  - `doctor.py`: 诊断工具（ADB、数据库、工作流）
  - `query.py`: 数据查询工具
  - `workflow.py`: 保留通用工作流入口，并路由新职位批次命令
  - `new_jobs.py`: BOSS 新职位批次专用 CLI，LLM 配置缺失时不创建设备或访问数据库
  - `AGENTS.md`: 子命令目录索引与公共约束
  - `CLAUDE.md`: 仅通过 `@AGENTS.md` 转引子命令指南

## 命令接口

### doctor（诊断工具）
```
python -m cli doctor [status|adb|database|workflow|check|fix] [--format text|json] [--workflow unread-messages] [--probe-llm]
```
调用 `doctor` 模块的诊断函数，输出诊断报告。`check` 默认包含未读 HR 共享预检和 Node/promptfoo 可选状态；`--workflow unread-messages` 显示目标工作流；`fix --workflow unread-messages` 只初始化缺失的工作流模板和目录。check/fix 以当前工作目录为项目根读取 `.env`，不会依赖主仓库配置。ADB 命令、绝对路径或项目根相对路径读取 `.env` 的 `ADB_PATH`；默认 IME 按 `ADB_KEYBOARD_PACKAGE` 检查唯一注册组件，不要求改变设备默认输入法。`doctor check --probe-llm` 才发送一次不含画像事实的合成连通性探针，默认零请求。

### query（数据查询）
```
python -m cli query jobs [--limit N] [--platform PLATFORM] [--format text|json]
python -m cli query conversations [--platform PLATFORM] [--format text|json]
```
调用 `database.queries` 中的查询函数，格式化输出表格或 JSON。`--db` 省略时使用 `.env` 的 `DB_PATH`。

### workflow（工作流执行）
```
python -m cli workflow WORKFLOW_ID [--format text|json]
python -m cli workflow new-jobs --serial SERIAL [--max-seconds N] [--manual]
```
通用工作流调用 `workflows.handlers`；`new-jobs` 从 `.env` 读配置并运行 BOSS 新职位批次，始终输出单行 JSON，不需要额外格式开关，也不输出招呼正文或密钥。缺少 LLM 配置时在设备构造和数据库访问前结束。`--help` 不读取 `.env`。

`--manual`表示用户已确认本次批次，只跳过冷却；省略时自动模式仍执行冷却，日限始终执行。固定文案不请求LLM，保留配置校验。

## 依赖

- `doctor` 模块（医生诊断）
- `database` 模块（数据库查询）
- `workflows.handlers` 模块（保留的通用工作流执行）
- `workflows.boss.new_jobs` 模块（BOSS 新职位批次）

当依赖模块不可用时，CLI 会优雅地返回错误信息。

## 测试

```bash
python -m unittest discover -s tests/test_cli -v
```

覆盖范围：
- 命令行参数解析（test_main.py）
- 医生命令功能（test_doctor.py）
- 查询命令功能（test_query.py）
- 工作流命令功能（test_workflow.py）
- 完整 CLI 集成（test_integration.py）

## 已知限制

- 新职位 CLI 有意只接受 JSON 格式；设备及输入法结果以状态码报告
- 表格格式输出有默认列宽限制（max_width=100 字符），超长内容会被截断
- 工作流执行结果格式取决于 workflows.handlers 模块返回的类型
