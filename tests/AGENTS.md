# tests/ 目录指南

## 目录职责

承载 D0 设备接口的标准库 unittest，验证命令构造、状态映射、显式绑定、结构化错误、trace 关联和 doctor 只读诊断边界。

## 当前结构

- `test_device_d0.py`：D0 自动检查。
- `AGENTS.md`：本目录索引。
- `CLAUDE.md`：仅转引本文件。

## 验证方式

在仓库根目录运行 `python -m unittest discover -s tests -v`；测试使用合成 ADB 输出，不代替实际手机验证。

## 已知限制

测试不证明手机物理断连重连、业务页面状态或人工审核结论。

## 同步维护要求

新增、删除或移动测试文件时同步更新本索引及根目录 `AGENTS.md`。
