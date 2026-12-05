# cli/commands/ 目录指南

## 目录职责

维护各 CLI 子命令的参数与输出契约。

## 当前结构

- `doctor.py`：实现环境检查与修复命令。
- `__init__.py`：子命令包入口。

## 入口与接口

通过 `python -m cli doctor check [--json]` 或 `python -m cli doctor fix [--json]` 调用。

## 验证方式

在仓库根目录运行 `python -m unittest discover -s tests -v`。

## 已知限制

检查项和修复步骤由根目录 `doctor/` 模块提供；本目录不复制配置或数据库 schema。

\n