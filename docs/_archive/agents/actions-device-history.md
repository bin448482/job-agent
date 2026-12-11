# actions/device/AGENTS.md 历史原文

来源：`actions/device/AGENTS.md`。以下为正文精简时被删除或替换区间的逐字原文（含原空行及旧合同），按原行号顺序保存；章节整体重整时包含旧索引/模板。现行规则以来源正文为准，旧记录不构成执行授权或当前验收结论。

## 来源行 26–26：## 入口与接口

实机限制补充（2026-12-05）：`tap` 传输返回仅证明命令完成；曾出现真实 `adb -s <绑定设备> shell input tap x y` 返回0且输出为空，但同一动作时段 InputDispatcher 新增输入注入失败。截图/UI导航结果必须单独核验，不能用 doctor ok 或命令退出0声称触摸已到达应用；未确定该系统拦截的具体原因，未更改系统设置。证据见新职位批次实施计划“系统输入注入失败的关联证据”节。

## 来源行 34–34：## 入口与接口

`long_press(x, y, duration_ms, *, timeout_s=5.0, parent_operation_id=None)`（2026-12-08 新增，离线实现，未实机验证）：显式声明“原地按住”的 D2 操作原语，业务层不自行拼 ADB 或把隐含零距离滑动当未声明接口。校验 x/y 为非负整数、`duration_ms` 为正整数（不把 bool 当整数）、`timeout_s` 为正数；trace 记为 `long_press`，底层用同点 `adb shell input swipe x y x y duration_ms` 实现，并传入 `minimum_runtime_s=duration_ms / 1000`，剩余预算不足以完成该时长时在派发前超时。该命令一旦派发即标记 `may_have_side_effects=True`，派发后超时或非零退出保持 `effect_may_have_occurred=True`；不缩短时长、不自动重试。当前 BOSS 会话行长按约 850ms 弹出行内浮层（“置顶消息/删除消息”）为 2026-12-07 实机校准事实；`long_press` 本身尚未在本轮实机复验。

## 来源行 36–36：## 扩展规范

## 扩展规范

## 来源行 38–38：## 扩展规范

新增或修改设备原语层（actions/device）接口时，严格按以下流程执行，不跳过任何步骤。

## 来源行 40–40：### 扩展决策（4步流程）

### 扩展决策（4步流程）

## 来源行 42–148：### 扩展决策（4步流程）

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

在本文件记录对应阶段的设计与验证说明：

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

## 来源行 156–156：## 已知限制

2026-12-09 无窗口 adb 子进程（离线实现，未实机）：`android_adb.py` 新增 `_adb_subprocess_kwargs()`，在 `os.name == "nt"` 时为 `subprocess.run` 增加 `creationflags=CREATE_NO_WINDOW`（常量缺失时回退 `0x08000000`），其他平台返回空字典。`_run_adb` 的命令参数、`shell=False`、`capture_output`、超时、trace 字段、输出解析和错误语义均不变。`doctor/checks.py` 的 `_execute` 同样应用该参数以抑制 `doctor check` 的 adb 调用闪窗，返回/退出码不变；`doctor/fixer.py` 的 `start-server` 自动修复仍直接调用 `_effective_runner`，本次未在其允许范围外修改。合成回归 `tests/test_doctor/test_adb_check.py` 覆盖两处 Windows/非 Windows 分支，全量 388 tests 通过；本机实机不再闪窗仍以真实设备调用确认。

## 来源行 158–160：## 已知限制

2026-12-09 trace 不可用标记（P0-2 离线实现，未实机）：`TraceContext.create` 日志目录/文件创建失败置 `available=False`、`error="trace_create_failed"`；首次 `record` 写入失败置 `error="trace_write_failed"`。两者都只打印一次 stderr 后静默降级，动作照常返回原结果，不抛错、不重试、不阻断。`DeviceError` 新增向后兼容的 `trace_available`（默认 true）/`trace_error`（默认 None），由 `android_adb` 在 `_device_operation`、`_run_device_command`、`get_state`、`list_devices` 的错误出口按当前 trace 填入；`BossActionError` 同样携带并在 `BossActions._run_action` 的 DeviceError→BossActionError 映射与既有 BossActionError 出口透传。`error` 只含稳定原因码，不含路径或异常正文。工作流侧见 `workflows/AGENTS.md`。

2026-12-05 20:58移除mServedView硬等待，B2最新XML输入框点击后等800ms广播、全文核验，空占位最多再等400ms输入一次，发送只一次。实机job3续接sent1，后续job4/job5各sent1并返回列表成功，本轮固定招呼新增outbound共3，IME均restored、LLM0；job6打开详情timeout/导航unknown立即停止，未沟通发送。续跑visible/opened/saved=4/2/3、contacts/greetings=2/2、skipped_completed/reconciliation=3/0，正式库合计3/5/3/4→6/9/5/9、verified固定招呼总5、unknown消息0、今日completed5、integrity ok。最终新职位列表GeekInteractAllActivity，证据data/acceptance/20261205-205855-resume-job3-87aed6与20261205-210003-manual-batch-bb68bf；183既有及6临时方法通过，整体批次未通过，保留现场不重试。

## 来源行 166–166：## 已知限制

验证命令：`python -m unittest discover -s tests -v`；36 方法/79 显式场景，均为 mock。真实范围、原输入法恢复和本机证据见设备计划最新节。
