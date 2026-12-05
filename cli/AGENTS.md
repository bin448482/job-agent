# cli/ 目录指南

## 目录职责

承载项目命令行入口和子命令实现。

## 当前结构

- `main.py`：解析顶层命令并分派 doctor。
- `__main__.py`：支持 `python -m cli`。
- `commands/doctor.py`：实现 `doctor check`、`doctor fix` 及文本/JSON 输出。
- `commands/`：CLI 子命令目录，索引见 `commands/AGENTS.md`。

## 验证方式

在仓库根目录运行 `python -m unittest discover -s tests -v`；CLI 示例为 `python -m cli doctor check --json`。

## 已知限制

doctor 使用 `doctor` 模块提供的设置默认值；项目没有配置模块时，检查会按设计报告配置错误。

## 同步维护要求

新增、删除或移动 CLI 文件时同步更新本索引及 `commands/AGENTS.md`。

\n