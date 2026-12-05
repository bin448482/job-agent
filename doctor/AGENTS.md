# doctor/ 模块 - 诊断工具集

## 一、模块用途

提供 ADB、数据库、工作流/trace 的诊断工具集。支持独立运行、CLI 本地测试和未来集成。

## 二、文件索引

- `__init__.py`：导出诊断报告类型和主要函数。
- `adb_check.py`：ADB 版本、连接、设备列表诊断（DiagnosisCheck、DiagnosisReport、diagnose_adb）。
- `database_check.py`：数据库连接、表结构、关键查询诊断（DatabaseReport、diagnose_database）。
- `workflow_check.py`：工作流追踪链路诊断（WorkflowReport、diagnose_workflow）。
- `AGENTS.md`：本目录索引（此文件）。
- `CLAUDE.md`：指向本 AGENTS.md。

## 三、公开接口

### ADB 诊断

```python
from doctor.adb_check import DiagnosisCheck, DiagnosisReport, diagnose_adb

report = diagnose_adb(timeout_s=5.0, adb_path="adb")
# report.operation_id: 诊断操作 ID
# report.checks: 诊断检查结果元组
# report.timestamp: 执行耗时（秒）
```

### 数据库诊断

```python
from doctor.database_check import DatabaseReport, diagnose_database

report = diagnose_database(
    connection_string="sqlite:///test.db",
    timeout_s=5.0,
)
# report.status: "ok", "warning" 或 "failed"
# report.checks: 诊断检查结果元组
```

### 工作流诊断

```python
from doctor.workflow_check import WorkflowReport, diagnose_workflow

report = diagnose_workflow(
    operation_id="op-123",
    trace_log_path="/path/to/trace.jsonl",
    timeout_s=5.0,
)
# report.status: "ok", "incomplete" 或 "not_found"
# report.chain: 工作流链路检查结果元组
```

## 四、实现约束与设计

- **独立性**：诊断工具可独立运行，不需要完整的 database 实现。
- **占位实现**：数据库和工作流诊断当前为占位实现，实际连接需要后续补充。
- **脱敏输出**：所有诊断报告仅包含脱敏的诊断信息，不暴露敏感数据。
- **超时保护**：所有诊断函数支持 timeout_s 参数，默认 5 秒。

## 五、测试

单元测试位于 `tests/test_doctor/`，包括：
- `test_adb_check.py`：ADB 诊断单元测试（10 个测试）
- `test_database_check.py`：数据库诊断单元测试（8 个测试）
- `test_workflow_check.py`：工作流诊断单元测试（10 个测试）

运行测试：
```bash
python -m unittest discover -s tests/test_doctor -v
```

## 六、已知限制

- 2026-12-05 单次职位导航实验证实：真实 ADB 子进程返回0、stdout/stderr为空时，InputDispatcher 仍可能同时新增 `Input event injection ... failed`。当前 doctor 不检查该注入结果；ADB/连接/绑定 ok 不等于触摸成功，更不等于业务导航成功。只读实验和脱敏argv证据见新职位批次实施计划“系统输入注入失败的关联证据”节；具体系统拦截原因未确定，不自动改系统设置。

- 实机排障执行根指南第五节的证据流程。现有 `device.diagnose` 能只读检查 ADB、设备清单、绑定状态并关联 trace；页面判断需另存截图/XML/前台状态并人工或视觉交叉核对，当前没有自动页面诊断能力。

- 数据库诊断当前为占位实现，实际连接需依赖数据库模块。
- 工作流追踪链路检查依赖 trace 日志和工作流决策记录，当前为占位实现。
- ADB 诊断依赖 adb 命令行工具，需确保 adb 在 PATH 中可用。

## 七、模块维护

- 新增诊断工具时，同步更新 `__init__.py` 导出列表。
- 修改诊断报告结构时，同步更新相应测试。
- 保持占位实现的清晰标记，便于后续补充实现。
