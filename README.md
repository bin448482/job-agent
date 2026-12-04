# job-agent

跨平台求职投递辅助工具（BOSS 直聘、猎聘，后续可扩展）。

**状态：重启设计待评审** —— 仓库当前没有应用实现；[系统设计图](docs/BOSS直聘_实机优先系统设计图_设计说明.md)和[实机优先实施计划](docs/BOSS直聘_实机优先重启_实施计划.md)已给出最小模块与阶段建议，进入编码前需先确认范围。每阶段实机验证并经人工审核通过后才继续。

## 定位

帮助个人求职者减少跨平台重复投递操作。

## 开发纪律（针对前身的失败教训）

前身项目 `job-application-openagent` 因治理复杂度失控（里程碑堡垒、逐条 oracle、多层授权与凭证体系）导致维护熵增、难以继续。本项目刻意反向约束：

- 一个明确目标，最小垂直切片优先。
- 每个增量必须能运行、能验证，验证通过才继续。
- 不做推测性抽象；文档保持最小，不写"以后可能用到"的规则。
- 决策前先暴露权衡；不确定就停下来提问。

## 本机开发环境

当前目标环境使用 Python 3.13；项目尚无第三方依赖或应用代码。Windows PowerShell 下可创建并启用被 Git 忽略的虚拟环境：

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

黄金测试集目前未建立：本项目尚无已实现的行为或 CLI/JSON 契约可供测试。前身项目的 Promptfoo 案例评测记忆与授权决策，不能作为本项目的预期结果直接复用；后续测试数据应使用合成内容，并在首个功能范围明确后再定义。
