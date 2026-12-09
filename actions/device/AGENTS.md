# actions/device/ 目录指南

## 目录职责

承载 actions 内部的 Android ADB 设备原语（原第一层设备接口），供 `actions/boss` 等业务动作调用，不再作为独立顶层包。提供设备发现与显式绑定、结构化错误、JSONL trace、只读 doctor，以及读取、基础操作、文本输入与输入法恢复的设备原语和共用 ADB transport 基线。原顶层 `device/` 包已取消，实现整体并入本目录。

## 当前结构

- `interface.py`：设备原语公共数据类型、`Device` 协议、配置和错误类型。
- `android_adb.py`：使用参数数组执行 ADB，解析设备清单、按 serial 查询状态，并提供绑定目标的共享 transport 和设备原语 facade 委托入口。
- `read.py`：前台、屏幕尺寸、UI XML 与 PNG 截图读取。
- `actions.py`：应用启动、点击、滑动、原地长按（`long_press`）和基础按键动作。
- `text_input.py`：文本提交，以及 `InputMethodSession` 的准备/恢复接口；使用 ADBKeyBoard 时验证安装、记录原默认项、临时启用/选择并按会话恢复。`input_text` 不负责聚焦或发送，只有显式replace_existing才清空本轮待重试输入。
- `trace.py`：为每次运行写入被忽略的 `data/logs/` JSONL 追踪日志；`TraceContext` 暴露只读 `available`/`error`，创建或首次写入失败时记稳定原因码（`trace_create_failed`/`trace_write_failed`）且不抛错；`trace_unavailable_marker()` 把 trace 或错误的不可用状态整理为决策 JSON 的 `device_trace` 标记。
- `doctor.py`：只读检查 ADB 版本、连接清单和可选绑定目标；`Adjustment("set_adb_path", path)` / `apply_adjustment` 返回新局部配置（不执行候选文件、不持久化），`verify` 只复验具名读取，动作返回 unverified。
- `__init__.py`：公共导出。
- `AGENTS.md`：本目录职责和文件索引。
- `CLAUDE.md`：仅转引本文件。

## 入口与接口

`actions/boss` 内部使用 `from ..device.interface import ...`；其他模块使用 `from actions.device import ...` 或 `from actions.device.interface import ...`。

ADBKeyBoard input_text不查询mServedView或焦点，不把DecorView当作输入失败；文本输入原语仅提交广播，真实文本成功由业务层XML全文核验。B2按最新编辑框bounds点中心，首轮等待800ms，若读回仍为空/占位则等待400ms再输入一次，最多两次输入、发送只一次，始终共享调用方预算与恢复预留。仅显式replace_existing=True在广播前清空本轮已确认空输入；设备区域不自动聚焦、重试或发送。设备既有连接轮询测试改为DecorView/查询超时不阻断单次广播，以及显式清空顺序；保留原载荷/隐私/派发超时断言。

实机限制补充（2026-12-05）：`tap` 传输返回仅证明命令完成；曾出现真实 `adb -s <绑定设备> shell input tap x y` 返回0且输出为空，但同一动作时段 InputDispatcher 新增输入注入失败。截图/UI导航结果必须单独核验，不能用 doctor ok 或命令退出0声称触摸已到达应用；未确定该系统拦截的具体原因，未更改系统设置。证据见新职位批次实施计划“系统输入注入失败的关联证据”节。

设备原语 facade 方法还接受可选的 `parent_operation_id`，供业务动作将设备操作挂到自己的 trace 操作下；输入法准备/恢复使用同一父操作关联，ADB 子命令仍挂在对应设备操作下。

从 `actions.device` 导入 `AdbConfig`、`TraceContext`、`list_devices`、`AndroidAdbDevice`、`diagnose`、阶段数据类型和错误类。共享命令 helper `_run_device_command(operation, args, *, timeout_s, started_at=None, parent_operation_id=None, minimum_runtime_s=0.0, output="text", may_have_side_effects=False)` 自动绑定实例 serial，只接受 argv 参数；`output` 为 `"text"` 返回 `str`、`"bytes"` 返回 `bytes`。`timeout_s` 是 facade 调用总预算；多命令方法在入口记录一个 `time.monotonic()` 并向每次 helper 调用传入相同的 `started_at` 与公共操作 `parent_operation_id`，helper 自动使用剩余预算。滑动还传入 `minimum_runtime_s=duration_ms / 1000`，不足以完成动作时在派发前超时。读取/操作公共操作有独立 start/end trace ID，所有 ADB 子命令作为其子事件；命令成功但后续解析或业务输出校验失败时，公共操作仍记录 failed 并在结构化异常上返回该 operation ID，底层 ADB 命令结果保留为独立成功/失败记录。日志不记录原始参数或输出正文。副作用命令一经派发后发生超时、非零退出或业务输出拒绝，`effect_may_have_occurred` 为 true；超时预算耗尽或其他派发前错误保持 false。UI dump 会在设备临时目录创建 XML 并尝试删除，因此这两条命令均标记可能有副作用；读取 XML 文件和截图查询仍为只读。该 helper 是设备原语层的内部协作接口，不作为业务层任意 ADB 命令入口。

读取原语 `read.py` 实现 `get_foreground_app(device, *, timeout_s=5.0, parent_operation_id=None)`、`get_screen_size(device, *, timeout_s=5.0, parent_operation_id=None)`、`dump_ui(device, *, timeout_s=5.0, parent_operation_id=None)`、`screenshot(device, *, timeout_s=5.0, parent_operation_id=None)`；操作原语 `actions.py` 实现 `launch_app(device, package, *, timeout_s=5.0, parent_operation_id=None)`、`tap(device, x, y, *, timeout_s=5.0, parent_operation_id=None)`、`swipe(device, x1, y1, x2, y2, duration_ms, *, timeout_s=5.0, parent_operation_id=None)`、`long_press(device, x, y, duration_ms, *, timeout_s=5.0, parent_operation_id=None)`、`press_key(device, key, *, timeout_s=5.0, parent_operation_id=None)`；文本输入原语 `text_input.py` 实现 `input_text(...)`、`prepare_input_method(...)` 和 `restore_input_method(...)`，均通过 `AndroidAdbDevice` 同名 facade 对业务层公开。准备/恢复会记录原输入法和本次临时启用状态，发送动作仍需另行核验正文与发送结果；键盘包名由 `.env` 的 `ADB_KEYBOARD_PACKAGE` 提供。共享 protocol、transport、facade、导出和指南由集成端维护。

`long_press(x, y, duration_ms, *, timeout_s=5.0, parent_operation_id=None)`（2026-12-08 新增，离线实现，未实机验证）：显式声明“原地按住”的 D2 操作原语，业务层不自行拼 ADB 或把隐含零距离滑动当未声明接口。校验 x/y 为非负整数、`duration_ms` 为正整数（不把 bool 当整数）、`timeout_s` 为正数；trace 记为 `long_press`，底层用同点 `adb shell input swipe x y x y duration_ms` 实现，并传入 `minimum_runtime_s=duration_ms / 1000`，剩余预算不足以完成该时长时在派发前超时。该命令一旦派发即标记 `may_have_side_effects=True`，派发后超时或非零退出保持 `effect_may_have_occurred=True`；不缩短时长、不自动重试。当前 BOSS 会话行长按约 850ms 弹出行内浮层（“置顶消息/删除消息”）为 2026-12-07 实机校准事实；`long_press` 本身尚未在本轮实机复验。

## 扩展规范

新增或修改设备原语层（actions/device）接口时，严格按以下流程执行，不跳过任何步骤。

### 扩展决策（4步流程）

#### 1. 确认扩展点属性

明确写下：
- **新增功能**：例如"获取当前屏幕文本"、"设备旋转"、"多点触控"、"获取 logcat"
- **阶段分类**：判断属于 D0（发现）、D1（读取）、D2（操作）、D3（文本输入）还是 D4（综合验证）
- **边界**：只支持什么，不支持什么（例如"不支持过期窗口的文本"、"不支持长文本 > 1MB"）

#### 2. 检查依赖链

**停下来问自己：**
- 这个新功能是否依赖其他阶段尚未实现的能力？
  - 若是 → **停止**，列出需要的下层支撑，提交给协调
  - 若否 → 继续
  
- 这个功能在下层（D1-D3）中是否有已知限制（如中文输入、特殊符号）？
  - 若有 → 在设计文档里明确标注该限制，不隐瞒
  - 若无 → 继续

#### 3. 更新设计文档

在 `docs/设备操作_第一层接口_实施计划.md` 中新增或修改对应阶段的章节：

```markdown
## D<N> 新功能名称

**目标**：解决什么问题

**功能**：具体能做什么

**边界**：
- 支持场景
- 不支持场景

**已知限制**：
- 硬约束是什么（例如"不支持超过 1MB 的文本"）
- 依赖下层的某些限制（例如"依赖 D2 的点击，若点击在某设备失效则本功能也失效"）
- 其他已测试的缺陷或不足

**验证方式**：
- 单元测试怎样验证（例如"mock ADB 响应，验证解析逻辑"）
- 集成测试怎样验证（例如"整合 D1-D2，验证联动"）
- 实机验证怎样做（例如"连接真实设备，验证与真实 UI 匹配"）

**facade 签名**：
```python
def new_function(device, param1, param2, *, timeout_s=5.0, parent_operation_id=None):
    """说明：输入、输出、业务含义、可能抛出的异常。"""
```
```

同时更新本文件（actions/device/AGENTS.md）的「当前结构」和「已知限制」部分，确保索引和约束保持一致。

#### 4. 实施与验证（顺序严格）

**步骤 1：写设计文档** ✓ 已完成上一步

**步骤 2：在对应模块实施代码**
- 若是 D1 → 修改或扩展 `read.py`
- 若是 D2 → 修改或扩展 `actions.py`
- 若是 D3 → 修改或扩展 `text_input.py`
- 若是 D0 或 D4 → 修改或扩展 `android_adb.py` 或 `interface.py`

**代码规范：**
- 文件顶部注释说明用途
- 每个新方法必须有 docstring：说明功能、参数、返回值、可能异常
- 信任边界上加输入校验（例如参数范围、类型检查）
- 避免推测性抽象；不添加"以后可能需要"的参数或配置
- 结构化异常明确说明错误原因，使用项目已定义的异常类

**步骤 3：写测试**
- 新增独立功能 → 新建测试文件 `tests/test_device_d<n>.py` 或扩展已有测试文件
- 修改已有功能 → 复用/更新现有测试用例，不默认新增
- 单个改动 1-2 行 → 可保留可运行验证说明（见项目根 AGENTS.md 第三部分）
- 测试只用 mock 或合成数据，不操作真实设备

**步骤 4：自动检查**
```powershell
python -m unittest discover -s tests -v
```
- 所有测试必须通过
- 若失败，修复代码或测试，再次运行直到全绿

**步骤 5：实机验证**
- **必须**真的操作真实设备或模拟器
- 通知用户并得到明确确认后再操作（见项目根 AGENTS.md 第五节"本项目阶段验收约定"）
- 验证项：
  - 新功能是否工作（例如获取到的文本是否准确）
  - 是否有已知限制文档未提及的缺陷（例如某输入法下中文输入失败）
  - 副作用是否符合预期（例如创建临时文件是否被正确删除）
  - 超时、错误处理是否按预期
- 实机失败 → **不宣称完成**，保留现场，报告具体失败项和日志

**步骤 6：合并与记录**
- 实机验证通过 → 更新 AGENTS.md 中该功能的「已知限制」和「验证方式」
- 合并到 base branch（通常是 main）
- 若合并后需复验 → 再跑一遍 `python -m unittest` 确保合并后仍绿

### 禁止事项（违反即回滚）

| ❌ 不要做 | ✓ 改为这样做 |
|---------|----------|
| 实施时才发现依赖的下层未实现 | 实施前检查完整依赖链，停下来提问 |
| 单测通过就宣称完成 | 实机验证通过才算完成 |
| 在代码里埋 `TODO` / `FIXME` | 在设计文档里明确标注「已知限制」或「待后续」 |
| 假设某个限制「以后可能消失」 | 明确写在文档和代码注释里，不预留额外逻辑 |
| 自行补全范围、扩大功能 | 权衡不清时停下来提问，不要静默补全 |
| 实机失败但宣称成功 | 保留现场，报告具体失败项和环境 |

## 验证方式

在仓库根目录运行 `python -m unittest discover -s tests -v`，并按计划只读执行 `adb version`、`adb devices -l` 和绑定设备状态查询。

## 已知限制

2026-12-09 无窗口 adb 子进程（离线实现，未实机）：`android_adb.py` 新增 `_adb_subprocess_kwargs()`，在 `os.name == "nt"` 时为 `subprocess.run` 增加 `creationflags=CREATE_NO_WINDOW`（常量缺失时回退 `0x08000000`），其他平台返回空字典。`_run_adb` 的命令参数、`shell=False`、`capture_output`、超时、trace 字段、输出解析和错误语义均不变。`doctor/checks.py` 的 `_execute` 同样应用该参数以抑制 `doctor check` 的 adb 调用闪窗，返回/退出码不变；`doctor/fixer.py` 的 `start-server` 自动修复仍直接调用 `_effective_runner`，本次未在其允许范围外修改。合成回归 `tests/test_doctor/test_adb_check.py` 覆盖两处 Windows/非 Windows 分支，全量 388 tests 通过；本机实机不再闪窗仍以真实设备调用确认。

2026-12-09 trace 不可用标记（P0-2 离线实现，未实机）：`TraceContext.create` 日志目录/文件创建失败置 `available=False`、`error="trace_create_failed"`；首次 `record` 写入失败置 `error="trace_write_failed"`。两者都只打印一次 stderr 后静默降级，动作照常返回原结果，不抛错、不重试、不阻断。`DeviceError` 新增向后兼容的 `trace_available`（默认 true）/`trace_error`（默认 None），由 `android_adb` 在 `_device_operation`、`_run_device_command`、`get_state`、`list_devices` 的错误出口按当前 trace 填入；`BossActionError` 同样携带并在 `BossActions._run_action` 的 DeviceError→BossActionError 映射与既有 BossActionError 出口透传。`error` 只含稳定原因码，不含路径或异常正文。工作流侧见 `workflows/AGENTS.md`。

2026-12-05 20:58移除mServedView硬等待，B2最新XML输入框点击后等800ms广播、全文核验，空占位最多再等400ms输入一次，发送只一次。实机job3续接sent1，后续job4/job5各sent1并返回列表成功，本轮固定招呼新增outbound共3，IME均restored、LLM0；job6打开详情timeout/导航unknown立即停止，未沟通发送。续跑visible/opened/saved=4/2/3、contacts/greetings=2/2、skipped_completed/reconciliation=3/0，正式库合计3/5/3/4→6/9/5/9、verified固定招呼总5、unknown消息0、今日completed5、integrity ok。最终新职位列表GeekInteractAllActivity，证据data/acceptance/20261205-205855-resume-job3-87aed6与20261205-210003-manual-batch-bb68bf；183既有及6临时方法通过，整体批次未通过，保留现场不重试。

D0–D2 既有人工通过保留；D1 桌面读取、D2 ENTER 与 D3 中文/混合字符、emoji、700 字、追加及选区替换已实测，D4 在 D3 后最后复验成功，新增结果待最终统一审核。换行在设置单行框转为空格；横屏未旋转、历史前台冲突未复现未定位。默认 adb_input 在讯飞中文模式不保证原文，需显式 method="adb_keyboard" 并预先激活已有 ADBKeyBoard；接口不自动切换输入法。已恢复原默认讯飞、启用清单不变，无软件安装，手机调用停止。

输入范围：adb_input 仅接受可打印 ASCII 且拒绝字面 %s，真实效果受当前输入法影响。adb_keyboard 接受有效 UTF-8 文本（含换行/tab），派发前拒绝 NUL、其他 C0/DEL 控制码及孤立代理项；无任意长度承诺、自动分块或重试。广播完成不等于提交成功，调用方须核对真实控件；空焦点可能静默无效。派发失败/超时保留副作用未知及公共/命令 trace 关联，日志不保存正文或 Base64。

验证命令：`python -m unittest discover -s tests -v`；36 方法/79 显式场景，均为 mock。真实范围、原输入法恢复和本机证据见设备计划最新节。
