# actions/ 目录指南

## 目录职责

承载各招聘平台的业务动作实现，按平台分包，并内置供平台动作调用的设备原语层。设备原语已由原独立设备接口包并入 `actions/device/`，不再作为独立顶层包；工作流编排、模型决策和持久化不在本目录。

## 当前结构

- `__init__.py`：声明本包用途，不导出平台实现。
- `boss/`：BOSS 直聘业务动作（B0 导航、B1 职位读取、B2 沟通发送及“与职位要求不匹配”建议层只关闭跳过/遗留现场恢复、B3 会话读取含消息明确送达状态 `delivery_status` 解析及经核验的未读筛选/恢复、聊天顶部入口单次点击/取消与消息流内嵌附件请求卡唯一「同意」单次点击）；相邻动作可通过可选 `before=` 证据在前台包/Activity/页面与语义守卫通过后复用新鲜 XML/截图，任一失效回退完整读取；文件索引见 `boss/AGENTS.md`。
- `actions/device/`：actions 内部的 Android ADB 设备原语（原第一层设备接口），提供设备发现/绑定、读取、基础操作、文本输入与输入法恢复、JSONL trace 和只读诊断；文件索引见 `actions/device/AGENTS.md`。
- `AGENTS.md`：本目录职责与索引。
- `CLAUDE.md`：仅通过 `@AGENTS.md` 引用本指南。

## 入口与接口

平台包各自定义对外 facade，本目录不提供跨平台的统一 Protocol 或工厂。BOSS 的公共入口是 `actions.boss.BossActions(device)`，签名与限制见 `boss/AGENTS.md`。设备原语入口为 `from actions.device import AdbConfig, AndroidAdbDevice, TraceContext, list_devices` 与 `from actions.device.interface import ...`；`actions/boss` 内部使用 `from ..device.interface import ...`。设备原语能力与限制见 `actions/device/AGENTS.md`。

## 开发页面动作：一个 worker 操作录屏，另一个 worker 实现工作流

1. **操作 worker 先自己做。** 协调端说明本轮要验证的动作，用户确认手机可用后，由操作 worker 独占设备。先记录起始页面并开始录屏，再按真实界面逐步操作。每次操作前后在稳定视口保存截图和 UI XML，核对实际变化，记录如何恢复原状。一次设备授权覆盖约定范围内的步骤，不要求用户逐步代点；用户在用手机时先用已有材料离线分析。
2. **只有具体步骤走不通，才请用户演示。** 操作 worker 先说明尝试了什么、停在哪一屏、还缺什么证据。需要用户辨认控件、标注状态或亲自演示时，确认录屏后一次只请用户做一个动作，收到“好了”再采集结果。已验证的步骤不要求重录；沟通、发送或删除结果未知时保留现场，不请用户重复执行。
3. **把可复核的步骤交给实现 worker。** 操作 worker 给出本机证据路径，逐步列明“起始状态 → 如何定位控件 → 操作 → 成功判据”，并标出失败尝试、未知项和恢复步骤。例如选中「未读」后出现 `selected=true` 仅证明已选择；点「确定」回到列表、`tv_filter` 显示「取消筛选」才证明已应用。取消后核验同一控件变回「筛选」。视觉判断尽量记录已确认的正反例；未标注、被裁切或无法对齐的行保持未知，空 `badge_view` 不证明未读。
4. **实现 worker 将步骤接入正式程序。** 根据交接证据，在 `actions/` 实现按当前页面定位和核验的业务动作，不硬编码录屏坐标；在 `workflows/` 复用这些动作完成业务顺序、持久化和恢复。先用本机材料回放、用合成样例做回归，再由协调端安排通过正式 CLI 串行实机验收。首次录屏走通，只证明操作路径可行，不代表程序已通过验收。

录像、截图、UI XML 和真实标注只保存在本机 Git 忽略的 `data/acceptance/`；worker 之间传本机路径和脱敏结论，不把原始素材写进任务消息或提交到仓库。

## 已知限制

猎聘尚未实现；只有真实开始实现猎聘时才创建 `liepin/` 和对应指南，不预建空占位。BOSS 新职位和未读工作流直接依赖 `actions.boss.BossActions`；旧通用 `workflows/handlers.py`/`ActionFactory` 管线已移除。工作流状态见 `workflows/AGENTS.md` 和新职位批次实施计划。

## 验证方式

在仓库根目录运行 `python -m unittest discover -s tests -v`。

## 同步维护要求

新增、删除、改名或移动本目录文件、平台子包或设备原语文件时，同步更新本文件、对应平台或设备子目录的 `AGENTS.md` 与根目录 `AGENTS.md` 索引。
