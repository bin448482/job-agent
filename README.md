# job-agent

跨平台求职投递辅助工具（BOSS 直聘、猎聘，后续可扩展）。

**状态：D0–D2 已人工验收；D2 ENTER 未测保留；D3 中文方案待选择** —— 用户收到 D1 结果后表示“现在继续实施接下来流程，手机已经连接”，按根 AGENTS 第五节视为 D1 人工确认；D1 横屏和第二应用仍未测。D2 已在设置页确认启动、点击进入子页、滑动、BACK、HOME 与重新启动的实际效果，ENTER 缺少明确安全焦点，未发送按键。用户收到 D2 结果后回复“继续下一阶段”，按根指南第五节记录 D2 通过。D3 本轮完成主机侧方案检查，建议采用 ADBKeyBoard UTF-8/Base64 路径，待用户选择安装并临时切换方案；当前仍仅支持 ASCII，中文与字面 `%s` 尚不支持；本轮未调用手机、下载 APK 或安装/切换输入法，D3 实机与 D4 未执行。D4 的 doctor 调整闭环仍未完成并最后实施。详情与本机证据索引见[设备接口计划](docs/设备操作_第一层接口_实施计划.md)。后续手机时段仍须提前通知并确认可用；用户看到实机结果后表示继续下一阶段，即当前阶段人工通过。BOSS/猎聘业务尚未开始。

## 定位

最新连续测试：用户已授权自动串行完成剩余第一层验证，最终统一审核。现场发现 ADBKeyBoard 已安装启用，但切换选择未获答复，保持讯飞原输入法；随后原绑定设备变为 disconnected，已停止手机调用。doctor 局部 ADB 路径调整与只读 verify 已实现，34 个测试方法通过；D1 横屏/第二应用与前台冲突、D2 ENTER、D3 中文、D4 设备复验仍未完成，详细现场与 trace 见设备计划最新记录。本次无需逐步确认，一般手机正常使用时仍提前通知。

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
