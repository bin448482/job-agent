# tests 模块索引

## 目录职责

`tests/` 是 job-agent 的测试套件目录。

## 文件结构

- `test_cli/`: CLI 单元和集成测试
  - `__init__.py`: 测试包初始化
  - `test_main.py`: 参数解析和主函数测试
  - `test_doctor.py`: 医生命令测试
  - `test_query.py`: 查询命令测试
  - `test_workflow.py`: 工作流命令测试
  - `test_integration.py`: 完整 CLI 集成测试

## 测试命令

```bash
# 运行所有 CLI 测试
python -m unittest discover -s tests/test_cli -v

# 运行特定测试文件
python -m unittest tests.test_cli.test_main -v

# 运行特定测试类
python -m unittest tests.test_cli.test_main.TestArgumentParser -v

# 运行特定测试方法
python -m unittest tests.test_cli.test_main.TestArgumentParser.test_doctor_command_default -v
```

## 测试覆盖

| 文件 | 覆盖范围 | 用例数 |
|------|---------|--------|
| test_main.py | 参数解析、主函数 | 15 |
| test_doctor.py | 诊断命令、报告格式化 | 12 |
| test_query.py | 查询命令、表格格式 | 11 |
| test_workflow.py | 工作流执行、结果格式 | 10 |
| test_integration.py | 完整 CLI 工作流 | 6 |
| **总计** | **CLI 完整功能** | **52** |

## 测试技术

- 使用 `unittest` 框架
- 使用 `unittest.mock` 进行依赖模块模拟
- 使用 `subprocess` 进行集成测试
- 使用 `io.StringIO` 捕获输出进行断言

## 已知限制

- 测试使用模拟对象代替真实依赖（doctor、database、workflows）
- 集成测试可能返回友好错误提示，不能完全验证实际功能
