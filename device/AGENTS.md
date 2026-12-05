# device/ 目录指南

## 目录职责

承载第一层设备接口的标准库实现：D0 设备发现与显式绑定、结构化错误、JSONL trace 和只读 doctor；并提供 D1-D3 的 facade 调用签名与共用 ADB transport 基线。

## 当前结构

- `interface.py`：D0-D3 公共数据类型、`Device` 协议、配置和错误类型。
- `android_adb.py`：使用参数数组执行 ADB，解析设备清单、按 serial 查询状态，并提供绑定目标的共享 transport 和 D1-D3 facade 委托入口。
- `read.py`：D1 前台、屏幕尺寸、UI XML 与 PNG 截图读取。
- `actions.py`：D2 应用启动、点击、滑动和基础按键动作。
- `text_input.py`：D3 显式 method="adb_input"（兼容默认）或 "adb_keyboard"（UTF-8/Base64，依赖当前已激活 ADBKeyBoard）；不安装、切换、聚焦、清空或发送。
- `trace.py`：为每次运行写入被忽略的 `data/logs/` JSONL 追踪日志。
- `doctor.py`：只读检查 ADB 版本、连接清单和可选绑定目标；`Adjustment("set_adb_path", path)` / `apply_adjustment` 返回新局部配置（不执行候选文件、不持久化），`verify` 只复验具名读取，动作返回 unverified。
- `__init__.py`：公共导出。
- `AGENTS.md`：本目录职责和文件索引。
- `CLAUDE.md`：仅转引本文件。

## 入口与接口

D1–D3 facade 方法还接受可选的 `parent_operation_id`，供业务动作将设备操作挂到自己的 trace 操作下；ADB 子命令仍挂在对应设备操作下。

从 `device` 导入 `AdbConfig`、`TraceContext`、`list_devices`、`AndroidAdbDevice`、`diagnose`、阶段数据类型和错误类。共享命令 helper `_run_device_command(operation, args, *, timeout_s, started_at=None, parent_operation_id=None, minimum_runtime_s=0.0, output="text", may_have_side_effects=False)` 自动绑定实例 serial，只接受 argv 参数；`output` 为 `"text"` 返回 `str`、`"bytes"` 返回 `bytes`。`timeout_s` 是 facade 调用总预算；多命令方法在入口记录一个 `time.monotonic()` 并向每次 helper 调用传入相同的 `started_at` 与公共操作 `parent_operation_id`，helper 自动使用剩余预算。滑动还传入 `minimum_runtime_s=duration_ms / 1000`，不足以完成动作时在派发前超时。D1/D2 公共操作有独立 start/end trace ID，所有 ADB 子命令作为其子事件；命令成功但后续解析或业务输出校验失败时，公共操作仍记录 failed 并在结构化异常上返回该 operation ID，底层 ADB 命令结果保留为独立成功/失败记录。日志不记录原始参数或输出正文。副作用命令一经派发后发生超时、非零退出或业务输出拒绝，`effect_may_have_occurred` 为 true；超时预算耗尽或其他派发前错误保持 false。D1 的 UI dump 会在设备临时目录创建 XML 并尝试删除，因此这两条命令均标记可能有副作用；读取 XML 文件和截图查询仍为只读。该 helper 是设备阶段模块的内部协作接口，不作为业务层任意 ADB 命令入口。

D1 的 `read.py` 实现 `get_foreground_app(device, *, timeout_s=5.0, parent_operation_id=None)`、`get_screen_size(device, *, timeout_s=5.0, parent_operation_id=None)`、`dump_ui(device, *, timeout_s=5.0, parent_operation_id=None)`、`screenshot(device, *, timeout_s=5.0, parent_operation_id=None)`；D2 的 `actions.py` 实现 `launch_app(device, package, *, timeout_s=5.0, parent_operation_id=None)`、`tap(device, x, y, *, timeout_s=5.0, parent_operation_id=None)`、`swipe(device, x1, y1, x2, y2, duration_ms, *, timeout_s=5.0, parent_operation_id=None)`、`press_key(device, key, *, timeout_s=5.0, parent_operation_id=None)`；D3 的 `text_input.py` 实现 `input_text(device, text, *, method="adb_input", keyboard_package=ADB_KEYBOARD_PACKAGE, timeout_s=5.0, parent_operation_id=None)`；`keyboard_package` 默认为 `com.android.adbkeyboard`，可由 `.env` 的 `ADB_KEYBOARD_PACKAGE` 提供。这些实现由 `AndroidAdbDevice` 同名 facade 委托。共享 protocol、transport、facade、导出和指南由单一集成端维护；worker仅修改其阶段模块和对应测试。

## 验证方式

在仓库根目录运行 `python -m unittest discover -s tests -v`，并按计划只读执行 `adb version`、`adb devices -l` 和绑定设备状态查询。

## 已知限制

D0–D2 既有人工通过保留；D1 桌面读取、D2 ENTER 与 D3 中文/混合字符、emoji、700 字、追加及选区替换已实测，D4 在 D3 后最后复验成功，新增结果待最终统一审核。换行在设置单行框转为空格；横屏未旋转、历史前台冲突未复现未定位。默认 adb_input 在讯飞中文模式不保证原文，需显式 method="adb_keyboard" 并预先激活已有 ADBKeyBoard；接口不自动切换输入法。已恢复原默认讯飞、启用清单不变，无软件安装，手机调用停止。

输入范围：adb_input 仅接受可打印 ASCII 且拒绝字面 %s，真实效果受当前输入法影响。adb_keyboard 接受有效 UTF-8 文本（含换行/tab），派发前拒绝 NUL、其他 C0/DEL 控制码及孤立代理项；无任意长度承诺、自动分块或重试。广播完成不等于提交成功，调用方须核对真实控件；空焦点可能静默无效。派发失败/超时保留副作用未知及公共/命令 trace 关联，日志不保存正文或 Base64。

验证命令：`python -m unittest discover -s tests -v`；36 方法/79 显式场景，均为 mock。真实范围、原输入法恢复和本机证据见设备计划最新节。
