# device/ 目录指南

## 目录职责

承载第一层设备接口的标准库实现：D0 设备发现与显式绑定、结构化错误、JSONL trace 和只读 doctor；并提供 D1-D3 的 facade 调用签名与共用 ADB transport 基线。

## 当前结构

- `interface.py`：D0-D3 公共数据类型、`Device` 协议、配置和错误类型。
- `android_adb.py`：使用参数数组执行 ADB，解析设备清单、按 serial 查询状态，并提供绑定目标的共享 transport 和 D1-D3 facade 委托入口。
- `read.py`：D1 前台、屏幕尺寸、UI XML 与 PNG 截图读取。
- `actions.py`：D2 应用启动、点击、滑动和基础按键动作。
- `text_input.py`：D3 当前仅支持可安全表示的 ASCII 文本输入；中文与字面 `%s` 未实现。ADBKeyBoard UTF-8/Base64 候选仅完成主机侧源码检查与方案设计，未添加输入方式参数，待用户选择后实现。
- `trace.py`：为每次运行写入被忽略的 `data/logs/` JSONL 追踪日志。
- `doctor.py`：只读检查 ADB 版本、连接清单和可选绑定目标；`Adjustment("set_adb_path", path)` / `apply_adjustment` 返回新局部配置（不执行候选文件、不持久化），`verify` 只复验具名读取，动作返回 unverified。
- `__init__.py`：公共导出。
- `AGENTS.md`：本目录职责和文件索引。
- `CLAUDE.md`：仅转引本文件。

## 入口与接口

从 `device` 导入 `AdbConfig`、`TraceContext`、`list_devices`、`AndroidAdbDevice`、`diagnose`、阶段数据类型和错误类。共享命令 helper `_run_device_command(operation, args, *, timeout_s, started_at=None, parent_operation_id=None, minimum_runtime_s=0.0, output="text", may_have_side_effects=False)` 自动绑定实例 serial，只接受 argv 参数；`output` 为 `"text"` 返回 `str`、`"bytes"` 返回 `bytes`。`timeout_s` 是 facade 调用总预算；多命令方法在入口记录一个 `time.monotonic()` 并向每次 helper 调用传入相同的 `started_at` 与公共操作 `parent_operation_id`，helper 自动使用剩余预算。滑动还传入 `minimum_runtime_s=duration_ms / 1000`，不足以完成动作时在派发前超时。D1/D2 公共操作有独立 start/end trace ID，所有 ADB 子命令作为其子事件；命令成功但后续解析或业务输出校验失败时，公共操作仍记录 failed 并在结构化异常上返回该 operation ID，底层 ADB 命令结果保留为独立成功/失败记录。日志不记录原始参数或输出正文。副作用命令一经派发后发生超时、非零退出或业务输出拒绝，`effect_may_have_occurred` 为 true；超时预算耗尽或其他派发前错误保持 false。D1 的 UI dump 会在设备临时目录创建 XML 并尝试删除，因此这两条命令均标记可能有副作用；读取 XML 文件和截图查询仍为只读。该 helper 是设备阶段模块的内部协作接口，不作为业务层任意 ADB 命令入口。

D1 的 `read.py` 实现 `get_foreground_app(device, *, timeout_s=5.0)`、`get_screen_size(device, *, timeout_s=5.0)`、`dump_ui(device, *, timeout_s=5.0)`、`screenshot(device, *, timeout_s=5.0)`；D2 的 `actions.py` 实现 `launch_app(device, package, *, timeout_s=5.0)`、`tap(device, x, y, *, timeout_s=5.0)`、`swipe(device, x1, y1, x2, y2, duration_ms, *, timeout_s=5.0)`、`press_key(device, key, *, timeout_s=5.0)`；D3 的 `text_input.py` 实现 `input_text(device, text, *, timeout_s=5.0)`。这些模块文件函数由 `AndroidAdbDevice` 同名 facade 方法委托调用；阶段 worker 只新增或维护各自模块和相关测试，不改共享 transport、协议、facade、导出或目录指南。

## 验证方式

在仓库根目录运行 `python -m unittest discover -s tests -v`，并按计划只读执行 `adb version`、`adb devices -l` 和绑定设备状态查询。

## 已知限制

Windows + USB 单台设备的 D0 连接、断连和原绑定重连已实测且人工审核通过。D1 前台、尺寸、UI XML 与 PNG 读取已在本轮用户授权的系统设置页完成实机验证，用户在收到结果后本轮表示继续，按根指南第五节确认通过；横屏与第二应用仍未测。D2 已实测设置启动、点击进入显示与亮度子页、滑动、BACK 返回、HOME 回桌面及重新启动设置；ENTER 未找到明确安全焦点，未派发；用户收到 D2 结果后明确回复“继续下一阶段”，按根指南第五节人工验收通过；D3 仅有 ASCII 输入路径，中文和字面 `%s` 未实现、尚未实机验证或审核。后续实机查询、截图、启动或操作须等协调端提前通知并由用户确认手机可用。本轮未执行 D3 或安装/切换输入法；D4 doctor 局部路径调整与只读 verify 已实现，设备闭环因断连未完成，设备复验最后实施。手机调用已停止。

## 同步维护要求

连续测试补充：本次用户已授权独占串行完成第一层剩余验证、最终统一审核，不逐步确认。现场设备由 ready 变为 disconnected，手机调用已停止；已有 ADBKeyBoard 已安装启用但当前默认讯飞，未得到切换答复，未切换。D1 前台冲突未能在断连后采集原始 dumpsys，未做推测修复；D2 ENTER、D3 中文、D4 设备复验仍待完成。doctor 新增路径调整与只读 verify 已通过自动检查，但设备端闭环未测。

doctor 导出 `Adjustment`、`AdjustmentResult`、`VerificationResult`、`apply_adjustment`、`verify`。`apply_adjustment(adjustment, *, config, trace, failed_operation_id=None)` 关联失败 ID；仅 set_adb_path 具名实现，路径必须是现有可执行文件，失败返回原配置，未知调整返回 needs_user_action。`verify(device, operation, *, timeout_s=5.0)` 使用绑定 AndroidAdbDevice 的 trace，支持五种读取，断开记 failed、无前台记 unverified，所有动作不执行；不重试、不自动选择设备、不重放原动作。

新增、删除或移动本目录文件时同步更新本索引及根目录 `AGENTS.md`；接口、验证命令或限制变化时同步更新本文件。

最新重连现场：原绑定 ready；桌面第二应用、ENTER 组合状态/焦点效果、D4 原设备公共路径及五项只读复验均完成并待最终统一审核。横屏尝试设置未旋转，方向策略已恢复；历史前台冲突未复现未定位。当前讯飞中文模式下 ASCII 不保持原文，D3 中文仍未测，未安装或切换输入法；手机调用停止。先前中断记录为历史状态，详情见设备计划最新节。
