# doctor/ 模块指南

## 职责

只读环境检查与安全的本地初始化修复：Python、仓库根、配置、ADB、设备、数据库文件/schema/权限、trace 目录和核心模块导入。doctor 不安装 Python/ADB、不修改 PATH、不安装手机应用、不切换输入法、不覆盖已有配置或数据库。

## 目录结构

- `__init__.py`：导出 `CheckResult`、`DoctorSettings`、`run_checks`、`run_fixes`、`exit_code_for` 等公共接口。
- `checks.py`：13 项只读检查及结果/退出码模型。
- `fixer.py`：幂等修复流程（缺失 `.env`、目录、数据库初始化、ADB server 启动）。
- `AGENTS.md`：本目录索引。
- `CLAUDE.md`：仅转引本文件。

## 入口与接口

```python
from doctor import DoctorSettings, run_checks, run_fixes, exit_code_for

report = run_checks(DoctorSettings(project_root=...))
fix_report = run_fixes(DoctorSettings(project_root=...))
```

CLI：

```bash
python -m cli doctor check
python -m cli doctor check --json
python -m cli doctor fix
```

## 约束

- `check` 只读：不创建文件、不启动 ADB server、不写设备。
- `fix` 只做本地初始化和 ADB server 启动；每步幂等，不删除已生成文件，不停止已有 server。
- 已有数据库不覆盖、不清空、不自动迁移；schema 不兼容时停止并报告。
- 输出不得包含 `.env` 值、设备序列号或凭据。
- 默认冒烟导入仅检查当前分支存在的 `doctor`、`cli`、`device`；配置/数据库模块存在时由调用方追加。

## 验证方式

在仓库根目录运行：

```bash
python -m unittest discover -s tests -v
python -m cli doctor check --json
```

自动检查使用合成输入，不替代实机验证。

## 已知限制

- 当前 main 分支没有 `config`、`database` 初始化模块；doctor 的配置/数据库项会如实报告 `CONFIG_ERROR`。
- 应用安装、USB 授权、IME 切换只能人工完成。
- 合并后仍须复验；doctor 结果不替代阶段验收。

## 同步维护要求

新增、删除、改名或移动本目录文件时，同步更新本文件、根目录 `AGENTS.md` 和 `tests/AGENTS.md`；修改检查项或退出码规则时同步更新 `docs/doctor_design.md` 与 skill 的 `references/doctor.md`。
