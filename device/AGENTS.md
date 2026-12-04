# device/ 目录指南

## 目录职责

承载第一层设备接口 D0 的标准库实现：ADB 配置、设备发现与显式绑定状态查询、结构化错误、JSONL trace，以及只读 doctor 诊断。

## 当前结构

- `interface.py`：D0 数据类型、`Device` 协议、配置和错误类型。
- `android_adb.py`：使用参数数组执行 ADB，解析设备清单并按 serial 查询状态。
- `trace.py`：为每次运行写入被忽略的 `data/logs/` JSONL 追踪日志。
- `doctor.py`：只读检查 ADB 版本、连接清单和可选绑定目标。
- `__init__.py`：公共导出。
- `AGENTS.md`：本目录职责和文件索引。
- `CLAUDE.md`：仅转引本文件。

## 入口与接口

从 `device` 导入 `AdbConfig`、`TraceContext`、`list_devices`、`AndroidAdbDevice`、`diagnose` 及 D0 数据类型和错误类。D0 不提供启动应用、UI、截图、输入或通用 ADB 命令逃生接口。

## 验证方式

在仓库根目录运行 `python -m unittest discover -s tests -v`，并按计划只读执行 `adb version`、`adb devices -l` 和绑定设备状态查询。

## 已知限制

Windows + USB 单台设备的连接、用户拔线后的 disconnected 和用户重连后的原绑定 ready 已实测；离线/未授权状态未出现，D0 人工审核待用户决定。D1-D4 能力尚未实现。

## 同步维护要求

新增、删除或移动本目录文件时同步更新本索引及根目录 `AGENTS.md`；接口、验证命令或限制变化时同步更新本文件。
