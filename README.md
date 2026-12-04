# job-agent

跨平台求职投递辅助工具（BOSS 直聘、猎聘，后续可扩展）。

**状态：第一层实机补测完成，新增结果待最终统一审核。** D0–D2 既有人工通过保留；D1 桌面读取、D2 ENTER 与 D3 中文/混合字符、emoji、700 字、追加及选区替换已实测，D4 在 D3 后最后复验成功。换行在设置单行框转为空格；横屏未旋转、历史前台冲突未复现未定位。默认 adb_input 在讯飞中文模式不保证原文，需显式 method="adb_keyboard" 并预先激活已有 ADBKeyBoard；接口不自动切换输入法。已恢复原默认讯飞、启用清单不变，无软件安装，手机调用停止。BOSS第二层动作正在启动，尚未实现。

## 定位

最新连续测试：36 个测试方法、79 个显式场景全部通过；本机证据及 trace 见[设备接口计划](docs/设备操作_第一层接口_实施计划.md)。本次沿用连续授权，一般用户使用手机时仍需提前通知。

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
