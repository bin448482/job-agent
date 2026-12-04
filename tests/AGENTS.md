# tests/ 目录指南

## 目录职责

承载设备接口的标准库 unittest，验证 D0 状态映射、显式绑定、结构化错误、trace 和 doctor，以及 D1-D3 输出解析、参数边界、目标绑定、二进制输出、总超时和派发后副作用语义。

## 当前结构

- `test_device_d0.py`：D0 与共享 ADB transport 基线，doctor 局部路径调整的数据保全、失败关联及只读 verify 不重放动作的自动检查。
- `test_device_read.py`：D1 前台、旧版/命名视口尺寸解析及冲突拒绝、公共操作与 ADB 子命令结果区分、UI 临时文件清理及 PNG 字节传输检查。
- `test_device_actions.py`：D2 命令参数、副作用语义、启动失败 trace 关联与调用前输入校验。
- `test_device_text_input.py`：D3 ASCII 转义、UTF-8/Base64 精确载荷、字符边界、正文隐私、公共失败关联及副作用未知检查。
- `test_boss_navigation.py`：B0 页面识别、合成 UI 正文不回传、BOSS action trace 与父子设备操作关联。
- `test_boss_jobs.py`：B1职位视口字段、来源、方向滚动、身份重定位、partial详情及总预算。
- `test_boss_messages.py`：B3会话筛选/未读、系统通知、身份歧义、消息视口、共享ListPage与facade trace。
- `AGENTS.md`：本目录索引。
- `CLAUDE.md`：仅转引本文件。

## 验证方式

在仓库根目录运行 `python -m unittest discover -s tests -v`；测试使用合成 ADB 输出，不代替实际手机验证。

## 已知限制

B0新增14个测试方法、25个场景；B1为8个方法、15个场景；B3为15个方法、28个场景；保留第一层36个方法、79个场景，当前全量为73个方法、147个显式场景。检查均使用合成页面、ADB输出或mock，不执行手机操作，不证明实机效果或人工审核结论。没有删除或弱化第一层断言。默认 adb_input 在讯飞中文模式不保证原文，adb_keyboard离线测试只证明UTF-8/Base64载荷，不证明编辑器现场保真。

## 同步维护要求

新增、删除或移动测试文件时同步更新本索引及根目录 `AGENTS.md`。
