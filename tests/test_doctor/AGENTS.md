# tests/test_doctor/ 目录 - 医生模块测试

## 一、目录用途

包含医生模块（doctor/）的单元测试。使用标准库 unittest 框架，支持 mocking 和 isolated 环境测试。

## 二、文件索引

- `__init__.py`：测试包声明。
- `test_adb_check.py`：ADB 诊断工具单元测试（10 个测试）。
- `test_database_check.py`：数据库诊断工具单元测试（8 个测试）。
- `test_workflow_check.py`：工作流诊断工具单元测试（10 个测试）。
- `AGENTS.md`：本目录索引（此文件）。
- `CLAUDE.md`：指向本 AGENTS.md。

## 三、测试覆盖

- **数据类测试**：验证 DiagnosisCheck、DiagnosisReport 等数据类的创建和冻结属性。
- **诊断函数测试**：验证 diagnose_adb、diagnose_database、diagnose_workflow 的正常流程和错误处理。
- **Mock 测试**：使用 unittest.mock 模拟 subprocess 调用，测试 ADB 命令的成功、失败和超时场景。

## 四、运行测试

```bash
# 运行所有医生模块测试
python -m unittest discover -s tests/test_doctor -v

# 运行特定测试文件
python -m unittest tests.test_doctor.test_adb_check -v

# 运行特定测试类
python -m unittest tests.test_doctor.test_adb_check.TestDiagnoseAdb -v

# 运行特定测试方法
python -m unittest tests.test_doctor.test_adb_check.TestDiagnoseAdb.test_diagnose_adb_success -v
```

## 五、测试统计

- 总计：28 个测试
- ADB 诊断：10 个测试
- 数据库诊断：8 个测试
- 工作流诊断：10 个测试

所有测试 通过（PASSED）。

## 六、已知限制

- 数据库和工作流诊断当前为占位实现，测试主要验证接口和参数，实际连接测试需后续补充。
- ADB 测试使用 mock，实际环境测试需手动验证 adb 命令可用性。
