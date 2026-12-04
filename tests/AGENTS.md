# tests/ 目录指南

## 目录职责

承载设备接口的标准库 unittest，验证 D0 状态映射、显式绑定、结构化错误、trace 和 doctor，以及 D1-D3 输出解析、参数边界、目标绑定、二进制输出、总超时和派发后副作用语义。

## 当前结构

- `test_device_d0.py`：D0 与共享 ADB transport 基线，doctor 局部路径调整的数据保全、失败关联及只读 verify 不重放动作的自动检查。
- `test_device_read.py`：D1 前台、旧版/命名视口尺寸解析及冲突拒绝、公共操作与 ADB 子命令结果区分、UI 临时文件清理及 PNG 字节传输检查。
- `test_device_actions.py`：D2 命令参数、副作用语义、启动失败 trace 关联与调用前输入校验。
- `test_device_text_input.py`：D3 ASCII 转义、UTF-8/Base64 精确载荷、字符边界、正文隐私、公共失败关联及副作用未知检查。
- `test_boss_navigation.py`：B0 页面识别、合成 UI 正文不回传、BOSS action trace 与父子设备操作关联。
- `AGENTS.md`：本目录索引。
- `CLAUDE.md`：仅转引本文件。

## 验证方式

在仓库根目录运行 `python -m unittest discover -s tests -v`；测试使用合成 ADB 输出，不代替实际手机验证。

## 已知限制

新增 2 个独立测试方法覆盖此前不存在的 doctor 配置变更与复验边界，复用原 D0 文件；新增 14 个显式行为场景（调整 5、verify 9），全量 34 个方法、70 个场景。没有删除或弱化既有断言；这些合成检查不证明当前已断开的设备复验成功。

所有测试均使用合成 ADB 输出或 mock，不执行设备操作；不证明 D1-D3 的实机效果或人工审核结论。默认 ASCII 路径拒绝中文和字面 `%s`；显式 adb_keyboard 验证 UTF-8/Base64 载荷，不代表编辑器实际保真。新增 Unicode 用例覆盖独立传输；广播错误用例覆盖退出零但明确失败的缺口，原参数化扩展非法字符、双方案超时和未知方案，无删除或弱化断言。全套 36 方法/79 显式场景。

## 同步维护要求

新增、删除或移动测试文件时同步更新本索引及根目录 `AGENTS.md`。
