# device/ 目录指南

## 目录职责

承载第一层设备接口的标准库实现：D0 设备发现与显式绑定、结构化错误、JSONL trace 和只读 doctor；并提供 D1-D3 的 facade 调用签名与共用 ADB transport 基线。

## 当前结构

- `interface.py`：D0-D3 公共数据类型、`Device` 协议、配置和错误类型。
- `android_adb.py`：使用参数数组执行 ADB，解析设备清单、按 serial 查询状态，并提供绑定目标的共享 transport 和 D1-D3 facade 委托入口。
- `trace.py`：为每次运行写入被忽略的 `data/logs/` JSONL 追踪日志。
- `doctor.py`：只读检查 ADB 版本、连接清单和可选绑定目标。
- `__init__.py`：公共导出。
- `AGENTS.md`：本目录职责和文件索引。
- `CLAUDE.md`：仅转引本文件。

## 入口与接口

从 `device` 导入 `AdbConfig`、`TraceContext`、`list_devices`、`AndroidAdbDevice`、`diagnose`、阶段数据类型和错误类。共享命令 helper `_run_device_command(operation, args, *, timeout_s, started_at=None, output="text", may_have_side_effects=False)` 自动绑定实例 serial，只接受 argv 参数；`output` 为 `"text"` 返回 `str`、`"bytes"` 返回 `bytes`。`timeout_s` 是 facade 调用总预算；多命令方法在入口记录一个 `time.monotonic()` 并向每次 helper 调用传入相同的 `started_at` 和 `timeout_s`，helper 自动使用剩余预算。helper 为每次公开操作及其 ADB 子命令写关联 trace，不记录原始参数或输入正文。副作用命令一经派发后发生超时或非零退出，错误和 trace 的 `effect_may_have_occurred` 为 true；超时预算耗尽或其他派发前错误保持 false。该 helper 是设备阶段模块的内部协作接口，不作为业务层任意 ADB 命令入口。

D1 的 `read.py` 实现 `get_foreground_app(device, *, timeout_s=5.0)`、`get_screen_size(device, *, timeout_s=5.0)`、`dump_ui(device, *, timeout_s=5.0)`、`screenshot(device, *, timeout_s=5.0)`；D2 的 `actions.py` 实现 `launch_app(device, package, *, timeout_s=5.0)`、`tap(device, x, y, *, timeout_s=5.0)`、`swipe(device, x1, y1, x2, y2, duration_ms, *, timeout_s=5.0)`、`press_key(device, key, *, timeout_s=5.0)`；D3 的 `text_input.py` 实现 `input_text(device, text, *, timeout_s=5.0)`。这些模块文件函数由 `AndroidAdbDevice` 同名 facade 方法委托调用；阶段 worker 只新增或维护各自模块和相关测试，不改共享 transport、协议、facade、导出或目录指南。

## 验证方式

在仓库根目录运行 `python -m unittest discover -s tests -v`，并按计划只读执行 `adb version`、`adb devices -l` 和绑定设备状态查询。

## 已知限制

Windows + USB 单台设备的连接、用户拔线后的 disconnected 和用户重连后的原绑定 ready 已实测；离线/未授权状态未出现。D0 人工审核已通过；D1-D3 的业务能力、实机验证和阶段审核尚未完成，D4 未开始。

## 同步维护要求

新增、删除或移动本目录文件时同步更新本索引及根目录 `AGENTS.md`；接口、验证命令或限制变化时同步更新本文件。
