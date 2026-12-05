# cli 模块索引

## 目录职责

`cli/` 是 job-agent 的命令行接口模块，提供本地开发和测试的 CLI 工具。

## 文件结构

- `__init__.py`: 导出主函数 `main()`
- `__main__.py`: 支持 `python -m cli` 的入口点
- `main.py`: 命令路由和参数解析（argparse）
- `commands/`: 子命令实现模块
  - `__init__.py`: 导出所有子命令处理器
  - `doctor.py`: 诊断工具（ADB、数据库、工作流）
  - `query.py`: 数据查询工具
  - `workflow.py`: 工作流执行工具

## 命令接口

### doctor（诊断工具）
```
python -m cli doctor [status|adb|database|workflow] [--format text|json]
```
调用 `doctor` 模块的诊断函数，输出诊断报告。ADB 路径与默认超时读取 `.env`（`ADB_PATH`、`DEFAULT_TIMEOUT_S`）。

### query（数据查询）
```
python -m cli query jobs [--limit N] [--platform PLATFORM] [--format text|json]
python -m cli query conversations [--platform PLATFORM] [--format text|json]
```
调用 `database.queries` 中的查询函数，格式化输出表格或 JSON。`--db` 省略时使用 `.env` 的 `DB_PATH`。

### workflow（工作流执行）
```
python -m cli workflow WORKFLOW_ID [--format text|json]
```
调用 `workflows.handlers` 中的工作流函数，显示执行结果。

## 依赖

- `doctor` 模块（医生诊断）
- `database` 模块（数据库查询）
- `workflows.handlers` 模块（工作流执行）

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

- 依赖模块（doctor、database、workflows）仍在实现中；未实现时 CLI 返回友好错误信息
- 表格格式输出有默认列宽限制（max_width=100 字符），超长内容会被截断
- 工作流执行结果格式取决于 workflows.handlers 模块返回的类型
