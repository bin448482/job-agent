# job-agent

跨平台求职投递辅助工具（BOSS 直聘、猎聘，后续可扩展）。

**状态：第一层 D0–D4 实机补测完成，新增结果待最终统一审核；B0 导航、B1 职位读取与 B3 会话读取已离线实现，尚未由本次集成实机验证。** D0–D2 既有人工通过保留；D1桌面读取、D2 ENTER、D3中文/混合文本及D4最终闭环均有实测记录。B0目前只支持识别推荐职位列表、进入消息列表、进入应用及返回已识别列表；新通知和新Tab来源明确未支持。B1只采集当前可见职位卡片与有限详情，不证明JD完整；B3只读会话列表和当前聊天视口，不发送消息。B2沟通发送与B4清理未实现。

## 定位

最新全量自动检查：162 个测试方法全部通过，其中包含配置 9 个、B0 14 个、B1 8 个、B3 15 个；新增检查仅使用合成数据和 mock，不代替实机验证。本机第一层证据及限制见[设备接口计划](docs/设备操作_第一层接口_实施计划.md)。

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
from config import load_settings
from device import AndroidAdbDevice, TraceContext, list_devices

settings = load_settings()
adb_config = settings.to_adb_config()
trace = TraceContext.create(log_dir=settings.trace_log_dir)
devices = list_devices(config=adb_config, trace=trace)
device = AndroidAdbDevice(devices[0].serial, config=adb_config, trace=trace)
state = device.get_state()
```

## 配置

本机配置放在仓库根目录的 `.env`，由 `config/` 读取；程序不读取系统环境变量。首次使用：

```powershell
Copy-Item .env.example .env
```

可配置 ADB 路径、BOSS 包名、ADBKeyBoard 包名、数据库路径、trace 目录、默认超时，以及预留的 LLM 项。完整键表见 [config/AGENTS.md](config/AGENTS.md)。`.env` 已被 `.gitignore` 忽略，不要提交真实值；未知键或非法值会直接报错，避免拼写错误静默生效。

运行自动检查：`python -m unittest discover -s tests -v`。追踪日志保存在被忽略的 `data/logs/`。

## 新用户快速开始

首次使用时，在仓库根目录先运行只读环境检查：

```powershell
python -m cli doctor check
```

脚本或其他工具需要读取结果时，使用 JSON 输出：

```powershell
python -m cli doctor check --json
```

检查报告 Python、仓库目录、配置、ADB、设备、数据库、trace 目录和核心模块状态。发现可由项目自动处理的本地初始化问题后，可运行：

```powershell
python -m cli doctor fix
```

修复命令执行允许的本地初始化步骤，然后再次检查环境；文本和 JSON 输出使用相同结果及退出码：0 表示通过，1 表示普通检查失败，2 表示配置错误。两个命令都支持 `--json`。doctor 不会安装 Python/ADB、安装应用、切换输入法，或覆盖已有配置和数据库。

黄金测试集目前未建立：unittest 覆盖设备接口、doctor 检查/修复及 CLI JSON 契约，但业务行为仍未定义。前身项目的 Promptfoo 案例评测记忆与授权决策，不能作为本项目的预期结果直接复用；后续测试数据应使用合成内容，并在相应功能范围明确后再定义。
