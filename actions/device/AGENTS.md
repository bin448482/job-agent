# actions/device/ 目录指南

## 目录职责

承载 actions 内部的 Android ADB 设备原语（原第一层设备接口），供 `actions/boss` 等业务动作调用，不再作为独立顶层包。提供设备发现与显式绑定、结构化错误、JSONL trace、只读 doctor，以及读取、基础操作、文本输入与输入法恢复的设备原语和共用 ADB transport 基线。原顶层 `device/` 包已取消，实现整体并入本目录。

## 当前结构

- `interface.py`：设备原语公共数据类型、`Device` 协议、配置和错误类型。
- `android_adb.py`：使用参数数组执行 ADB，解析设备清单、按 serial 查询状态，并提供绑定目标的共享 transport 和设备原语 facade 委托入口。
- `read.py`：前台、屏幕尺寸、UI XML 与 PNG 截图读取。
- `actions.py`：应用启动、点击、滑动、原地长按（`long_press`）和基础按键动作。
- `text_input.py`：文本提交，以及 `InputMethodSession` 的准备/恢复接口；使用 ADBKeyBoard 时验证安装、记录原默认项、临时启用/选择并按会话恢复；恢复后只读查询 `dumpsys input_method` 的 `mInputShown` 状态，仅在明确 `true` 时发送一次 BACK 收起键盘（隐藏或输出缺失/冲突不按键，避免误触返回离开会话）。`input_text` 不负责聚焦或发送，只有显式replace_existing才清空本轮待重试输入。
- `trace.py`：为每次运行写入被忽略的 `data/logs/` JSONL 追踪日志；`TraceContext` 暴露只读 `available`/`error`，创建或首次写入失败时记稳定原因码（`trace_create_failed`/`trace_write_failed`）且不抛错；`trace_unavailable_marker()` 把 trace 或错误的不可用状态整理为决策 JSON 的 `device_trace` 标记。
- `doctor.py`：只读检查 ADB 版本、连接清单和可选绑定目标；`Adjustment("set_adb_path", path)` / `apply_adjustment` 返回新局部配置（不执行候选文件、不持久化），`verify` 只复验具名读取，动作返回 unverified。
- `__init__.py`：公共导出。
- `AGENTS.md`：本目录职责和文件索引。
- `CLAUDE.md`：仅转引本文件。

## 入口与接口

`actions/boss` 内部使用 `from ..device.interface import ...`；其他模块使用 `from actions.device import ...` 或 `from actions.device.interface import ...`。

ADBKeyBoard input_text不查询mServedView或焦点，不把DecorView当作输入失败；文本输入原语仅提交广播，真实文本成功由业务层XML全文核验。B2按最新编辑框bounds点中心，首轮等待800ms，若读回仍为空/占位则等待400ms再输入一次，最多两次输入、发送只一次，始终共享调用方预算与恢复预留。仅显式replace_existing=True在广播前清空本轮已确认空输入；设备区域不自动聚焦、重试或发送。设备既有连接轮询测试改为DecorView/查询超时不阻断单次广播，以及显式清空顺序；保留原载荷/隐私/派发超时断言。

`tap` 传输返回只证明命令完成；退出 0/空输出也可能伴随系统输入注入失败。必须另以截图/XML/导航结果核验，不能用 doctor ok 或命令成功声称触摸到达应用，不据此归因系统权限或更改系统设置。

设备原语 facade 方法还接受可选的 `parent_operation_id`，供业务动作将设备操作挂到自己的 trace 操作下；输入法准备/恢复使用同一父操作关联，ADB 子命令仍挂在对应设备操作下。

从 `actions.device` 导入 `AdbConfig`、`TraceContext`、`list_devices`、`AndroidAdbDevice`、`diagnose`、阶段数据类型和错误类。共享命令 helper `_run_device_command(operation, args, *, timeout_s, started_at=None, parent_operation_id=None, minimum_runtime_s=0.0, output="text", may_have_side_effects=False)` 自动绑定实例 serial，只接受 argv 参数；`output` 为 `"text"` 返回 `str`、`"bytes"` 返回 `bytes`。`timeout_s` 是 facade 调用总预算；多命令方法在入口记录一个 `time.monotonic()` 并向每次 helper 调用传入相同的 `started_at` 与公共操作 `parent_operation_id`，helper 自动使用剩余预算。滑动还传入 `minimum_runtime_s=duration_ms / 1000`，不足以完成动作时在派发前超时。读取/操作公共操作有独立 start/end trace ID，所有 ADB 子命令作为其子事件；命令成功但后续解析或业务输出校验失败时，公共操作仍记录 failed 并在结构化异常上返回该 operation ID，底层 ADB 命令结果保留为独立成功/失败记录。日志不记录原始参数或输出正文。副作用命令一经派发后发生超时、非零退出或业务输出拒绝，`effect_may_have_occurred` 为 true；超时预算耗尽或其他派发前错误保持 false。UI dump 会在设备临时目录创建 XML 并尝试删除，因此这两条命令均标记可能有副作用；读取 XML 文件和截图查询仍为只读。该 helper 是设备原语层的内部协作接口，不作为业务层任意 ADB 命令入口。

读取原语 `read.py` 实现 `get_foreground_app(device, *, timeout_s=5.0, parent_operation_id=None)`、`get_screen_size(device, *, timeout_s=5.0, parent_operation_id=None)`、`dump_ui(device, *, timeout_s=5.0, parent_operation_id=None)`、`screenshot(device, *, timeout_s=5.0, parent_operation_id=None)`；操作原语 `actions.py` 实现 `launch_app(device, package, *, timeout_s=5.0, parent_operation_id=None)`、`tap(device, x, y, *, timeout_s=5.0, parent_operation_id=None)`、`swipe(device, x1, y1, x2, y2, duration_ms, *, timeout_s=5.0, parent_operation_id=None)`、`long_press(device, x, y, duration_ms, *, timeout_s=5.0, parent_operation_id=None)`、`press_key(device, key, *, timeout_s=5.0, parent_operation_id=None)`；文本输入原语 `text_input.py` 实现 `input_text(...)`、`prepare_input_method(...)` 和 `restore_input_method(...)`，均通过 `AndroidAdbDevice` 同名 facade 对业务层公开。准备/恢复会记录原输入法和本次临时启用状态，发送动作仍需另行核验正文与发送结果；键盘包名由 `.env` 的 `ADB_KEYBOARD_PACKAGE` 提供。共享 protocol、transport、facade、导出和指南由集成端维护。

`long_press(x, y, duration_ms, *, timeout_s=5.0, parent_operation_id=None)` 是显式原地按住原语；业务层不得自行拼 ADB。x/y 为非负整数、duration_ms 为正整数（拒绝 bool），timeout_s 为正数；底层同点 swipe，trace 为 long_press，minimum_runtime_s 为 duration_ms/1000。预算不足在派发前超时；派发后超时或非零退出保留 effect_may_have_occurred=True，不缩短时长、不自动重试。BOSS 行菜单约 850ms 是已有校准值，该原语新增实现未实机复验。

2026-12-27 输入法恢复后安全收起键盘（离线实施，未实机）：`restore_input_method`（`restore_text_input` facade）在恢复默认输入法并撤销临时键盘后，预算充足时短暂等待并只读执行 `shell dumpsys input_method`，仅当唯一明确 `mInputShown=true` 时以 `shell input keyevent BACK` 发送一次收起动作；`mInputShown=false`、缺失、冲突或其余不可解析输出均不按键，避免键盘已隐藏时 BACK 退出会话。恢复仍只报告原输入法恢复状态，未知键盘状态不伪造隐藏成功；对应动作层聊天滚动另按消息视口限制落点并在回复核对中确认输入框为空。仅合成设备命令回归，未操作真实手机。

## 扩展规范与同步维护

新增/修改接口必须依次完成：

1. 写明功能、D0 发现/D1 读取/D2 操作/D3 输入/D4 综合验证分类及支持/不支持边界。检查依赖是否实现及下层限制；尚未实现则停止并向协调列出支撑，限制写入设计，不理解时先确认。
2. 在本指南记录目标、功能、边界、硬限制/依赖限制/已知缺陷、单元/集成/实机验证方式与 facade 签名；同步当前结构和已知限制。
3. D1 改 read.py，D2 改 actions.py，D3 改 text_input.py，D0/D4 改 android_adb.py/interface.py。源文件用途注释、新方法 docstring（输入/输出/业务意义/异常）、信任边界校验、既有结构化异常必须齐全；不做推测抽象或扩展。
4. 独立功能新建或扩展既有合成/mock 检查，已有功能优先复用测试，1–2 行改动可说明可运行验证；不得操作真实设备。设备独立测试已按项目决定移除，当前集成验证入口见下节。
5. 自动检查全绿后，按根指南第五节先通知并获得用户确认，再实测真实设备/模拟器：功能、读取准确性、输入法限制、临时文件等副作用、超时/错误与文档漏项。失败保留现场并报告环境/失败/日志，不宣称完成。
6. 实机通过后更新限制与验证说明，再合并 base branch；合并后需要复验时再运行 unittest。

不得实施后才补查依赖、把单测当实机完成、在代码埋 TODO/FIXME（应记录设计限制/待后续）、假设限制以后消失而预留逻辑、自行扩大范围或实机失败却报成功；权衡不清先停下确认。新增、删除、改名、移动文件或修改接口/约束时同步本指南的职责、索引、合同、验证命令与限制。

## 验证方式

在仓库根目录运行 `python -m unittest discover -s tests -v`，并按计划只读执行 `adb version`、`adb devices -l` 和绑定设备状态查询。

## 已知限制

Windows 的 ADB subprocess.run 使用 CREATE_NO_WINDOW（常量缺失回退 0x08000000），其他平台不加该参数；argv、shell=False、输出捕获、超时、trace、解析与错误语义保持。doctor/checks.py 的 _execute 共用此规则；fixer.py 的 start-server 仍直接调用 runner，其无窗口行为未覆盖，实机闪窗改善仍待确认。

TraceContext 创建/首次写入失败分别置 available=False、error=trace_create_failed/trace_write_failed，只向 stderr 报一次后静默降级，不抛错、不重试、不阻断动作。DeviceError 与 BossActionError 按当前 trace 透传 trace_available/trace_error；error 只能是稳定原因码，不含路径或异常正文。工作流用 device_trace 标记该状态。

D0–D2 既有人工通过保留；D1 桌面读取、D2 ENTER 与 D3 中文/混合字符、emoji、700 字、追加及选区替换已实测，D4 在 D3 后最后复验成功，新增结果待最终统一审核。换行在设置单行框转为空格；横屏未旋转、历史前台冲突未复现未定位。默认 adb_input 在讯飞中文模式不保证原文，需显式 method="adb_keyboard" 并预先激活已有 ADBKeyBoard；接口不自动切换输入法。已恢复原默认讯飞、启用清单不变，无软件安装，手机调用停止。

输入范围：adb_input 仅接受可打印 ASCII 且拒绝字面 %s，真实效果受当前输入法影响。adb_keyboard 接受有效 UTF-8 文本（含换行/tab），派发前拒绝 NUL、其他 C0/DEL 控制码及孤立代理项；无任意长度承诺、自动分块或重试。广播完成不等于提交成功，调用方须核对真实控件；空焦点可能静默无效。派发失败/超时保留副作用未知及公共/命令 trace 关联，日志不保存正文或 Base64。

历史验证范围及原始基线仅留本机忽略归档；mock 全绿不替代实机结论。
