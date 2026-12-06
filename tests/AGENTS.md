# tests/ 目录指南

## 目录职责

承载设备接口的标准库 unittest，验证 D0 状态映射、显式绑定、结构化错误、trace 和 doctor，以及 D1-D3 输出解析、参数边界、目标绑定、二进制输出、总超时和派发后副作用语义。

## 当前结构

- `test_device_d0.py`：D0 与共享 ADB transport 基线，doctor 局部路径调整的数据保全、失败关联及只读 verify 不重放动作的自动检查。
- `test_device_read.py`：D1 前台、旧版/命名视口尺寸解析及冲突拒绝、公共操作与 ADB 子命令结果区分、UI 临时文件清理及 PNG 字节传输检查。
- `test_device_actions.py`：D2 命令参数、副作用语义、启动失败 trace 关联与调用前输入校验。
- `test_device_text_input.py`：D3 ASCII 转义、UTF-8/Base64 精确载荷、字符边界、正文隐私、公共失败关联及副作用未知检查；不查询DecorView/连接超时仍广播、显式重试清空检查。旧连接硬等待期待已替换，保持原广播/隐私/副作用断言。
- `test_boss_navigation.py`：B0 页面识别、推荐/主页/详情/聊天/外部启动的真实通知路线、合成 UI 正文不回传、BOSS action trace 与父子设备操作关联。
- `test_boss_jobs.py`：B1职位视口字段、来源、方向滚动、身份重定位、partial详情及总预算。
- `test_boss_messages.py`：B2真实新职位确认、既有会话口径、发送前基线/旧消息状态/发送失败与发送中/恢复预算；B3会话筛选、系统通知、身份歧义、未读三态及来源、行分类依据、列表滚动进展/边界、消息视口及共享facade trace。
- `test_config.py`：.env 解析、默认值、覆盖值、非法键/值报错、可选 grader 键兼容，以及同名系统环境变量被忽略的约定。
- `test_cli/`：CLI 参数与 doctor/query/workflow JSON；doctor 覆盖共享未读预检、Pydantic 缺失时仍启动、IME 包注册核验、可选 Node/promptfoo 状态、显式合成 LLM 探针，以及空事实模板幂等创建和已有画像保护。
- `testdata/hr_reply_golden.json`：长期维护的纯合成 HR 意图黄金数据；不含真实聊天、个人资料、凭据或 `data/` 内容。四例曾写入的 `decision_pending` 从 `expected.response_mode` 移除，保留为案例策略注记，不属于生产模式枚举；此数据是工作流临时检查规则的精确例外，不是通过结论。
- `AGENTS.md`：本目录索引。
- `CLAUDE.md`：仅转引本文件。

## 验证方式

在仓库根目录运行 `python -m unittest discover -s tests -v`；测试使用合成 ADB 输出，不代替实际手机验证。

## 已知限制

B0为14个方法、25个场景；B1为10个方法、17个场景；B3为16个方法、29个场景；第一层36个方法、79个场景；另有 CLI、doctor 与配置检查。该计数是历史基线；2026-12-05 本次修正后的全量结果见新职位批次实施计划第 14 节。2026-12-05 已用真实手机完整跑通只读冒烟：导航、消息列表、筛选（全部/新招呼）、会话读取与滚动、职位列表滚动、JD 打开与详情读取；未验证真实发送与删除。`set_conversation_filter` 在节点不暴露 selected 时用 `filter_selection_unverified` 如实标注。

## 工作流测试约定

- 工作流开发期的单元测试作为临时本地文件，不加入本目录，也不提交到仓库。
- 纯合成且不含真实聊天、个人资料、凭据或 `data/` 内容的长期 HR 回复黄金数据，允许保存在 `testdata/` 并提交；可执行的工作流检查仍须作为临时本地文件，不得提交。
- 工作流是否通过以实机验证为准；临时测试和离线检查不能替代实机结论。

## 同步维护要求

新增、删除或移动测试文件时同步更新本索引及根目录 `AGENTS.md`。
