# tests/test_doctor/ 目录 - 医生模块测试

## 一、目录用途

包含医生模块（doctor/）的单元测试。使用标准库 unittest 框架，支持 mocking 和 isolated 环境测试。

## 二、文件索引

- `__init__.py`：测试包声明。
- `test_adb_check.py`：ADB 诊断工具单元测试（15 个测试）；断言独立诊断复用只读二进制/server/唯一设备合同，无设备不再报 ok；另含无窗口 adb 回归（设备传输与 doctor `_execute` 在 Windows 分支带 `CREATE_NO_WINDOW`，非 Windows 分支不带；doctor 平台参数使用隔离的平台名断言，可在 POSIX/Windows 宿主运行）。
- `test_runtime.py`：运行期故障分类器单元测试（5 个测试）；覆盖唯一允许的列表重检、副作用/次数/阶段/错误码阻断及序列化。
- `test_database_check.py`：数据库 schema 诊断测试；使用共享 `tests/support/database.py::initialized_db` 快速创建当前 schema 的显式临时 SQLite 路径，验证完整 schema、混合时间戳、缺表/索引、身份索引属性及 doctor 报告通过/失败；断言后仍以真实 `sqlite3.connect` 做 DROP/写入/负例检查。
- `AGENTS.md`：本目录索引（此文件）。
- `CLAUDE.md`：指向本 AGENTS.md。

## 三、测试覆盖

- **数据类测试**：验证 DiagnosisCheck、DiagnosisReport 等数据类的创建和冻结属性。
- **诊断函数测试**：验证 diagnose_adb 与 diagnose_database 的正常流程和错误处理。
- **数据库诊断测试**：验证初始化 schema 通过、时间格式混存失败、缺表/索引或身份索引属性不符时失败，以及 database_check 合格/不合格报告；测试不调用正式 doctor 入口，不加载 `.env` 或真实数据库。
- **共享合同测试**：adb 诊断通过注入 runner 与合成 `CheckResult` 验证二进制、server、唯一设备三段的成功、缺失、超时、多设备和未授权状态。
- **运行期分类测试**：验证仅无副作用首次 `timeout`/`invalid_page` 列表读取可重检一次，其余阶段、错误码和副作用均停止。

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

- 总计：26 个测试
- ADB 诊断：15 个测试
- 运行期分类：5 个测试
- 数据库诊断：6 个测试

所有测试 通过（PASSED）。

## 六、已知限制

- ADB 测试使用注入 runner 和合成 `CheckResult`，不连接真实设备；实际环境仍以 `python -m cli doctor adb` 和实机验证为准。
- `doctor/workflow_check.py` 仍为占位诊断；数据库诊断使用合成临时 SQLite 库，不连接真实业务库。
