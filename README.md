# job-agent

跨平台求职投递辅助工具（BOSS 直聘、猎聘，后续可扩展）。

**状态：D0 已审核通过；D1 只读实机验证完成、待人工审核；D2 已实现待实机；D3 中文未完成** —— D1 前台、尺寸、UI XML 和 PNG 截图读取已在本轮授权的系统设置页完成实机验证；启动设置仅为本次 D1 现场准备，不代表 D2 通过。D2 基础动作（启动、点击、滑动、按键）尚未实机验证或审核。D3 目前仅支持 ASCII 文本，中文与字面 `%s` 尚不支持，输入方案待用户选择。D1-D3 代码按依赖并行，手机实测串行且逐阶段人工审核，D4 最后实施；后续实机时段仍须由协调端提前通知并由用户确认手机可用。BOSS/猎聘业务尚未开始。

## 定位

帮助个人求职者减少跨平台重复投递操作。

## 开发纪律（针对前身的失败教训）

前身项目 `job-application-openagent` 因治理复杂度失控（里程碑堡垒、逐条 oracle、多层授权与凭证体系）导致维护熵增、难以继续。本项目刻意反向约束：

- 一个明确目标，最小垂直切片优先。
- 每个增量必须能运行、能验证，验证通过才继续。
- 不做推测性抽象；文档保持最小，不写"以后可能用到"的规则。
- 决策前先暴露权衡；不确定就停下来提问。

## 本机开发环境

当前目标环境使用 Python 3.13；设备接口仅使用标准库。Windows PowerShell 下可创建并启用被 Git 忽略的虚拟环境：

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python --version
```

ADB 是独立的 Android SDK Platform-Tools，不安装到 Python 虚拟环境中。确认 `adb` 可从 PATH 找到，并检查设备连接状态：

```powershell
adb version
adb devices -l
adb get-state
```

D0 的公共调用示例（仅展示导入和调用接口；实际调用会访问 ADB）：

```python
from device import AdbConfig, AndroidAdbDevice, TraceContext, list_devices

config = AdbConfig(adb_path="adb")
trace = TraceContext.create()
devices = list_devices(config=config, trace=trace)
device = AndroidAdbDevice(devices[0].serial, config=config, trace=trace)
state = device.get_state()
```

运行自动检查：`python -m unittest discover -s tests -v`。追踪日志保存在被忽略的 `data/logs/`。

黄金测试集目前未建立：现有 D0 unittest 覆盖设备接口，但 CLI/JSON 契约与业务行为尚未定义。前身项目的 Promptfoo 案例评测记忆与授权决策，不能作为本项目的预期结果直接复用；后续测试数据应使用合成内容，并在相应功能范围明确后再定义。
