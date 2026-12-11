# 工作流测试目录索引

2026-12-11 顶部入口与事实校验回归：`test_workflows.py` 新增 `ExchangeEntryTests` 3 方法覆盖入口点击生效/丢失补点/两次仍可操作记 unknown，`FactGroundingTests` 2 方法覆盖复述会话内项目名与拒绝事实/会话外实体及数字，`UnreadReplyEntryTests` 新增 3 方法覆盖目标模式从首页/职位/职位详情先导航到消息列表。无删除或改写既有断言；未实机。

2026-12-11 在 `UnreadReplyEntryTests` 新增 3 个方法、7 个场景（成功采集的新/旧恢复状态两种、审核 hold 一种、设备错误/unknown/身份/busy 四种）；复用真实采集与内存库，验证成功后进入三路审核、hold 审计后暂停且零正式消息、受限恢复及 journal/结果字段。既有目标图启动方法增加真实 SQLite 检查点残留恢复状态的续跑回归，覆盖重新识页前清除控制状态；无删除测试或弱化断言。新增用例补足此前只测采集入口、未测图状态合并路由的缺口；未实机。

2026-12-11 更新 `test_workflows.py` 的 `UnreadReplyEntryTests`：新增 6 个方法、11 个参数场景，覆盖目标 CHAT 匹配直接读取（零打开/返回）、两种身份失败返回列表后打开、MESSAGES 打开、DIALOG 既有恢复、批量两种起点仍先打开，以及普通/unknown（含身份原因但可能已发生副作用）读取错误不重开。复用现有测试类、内存 SQLite 与合成动作，补齐此前未覆盖的已打开目标采集入口；无删除或改写既有测试。

本目录通过 Python 标准库 unittest 验证 workflows 模块的入口、决定校验、授权、审计与错误处理。

- `test_workflows.py`：工作流调用、同步/异步执行、授权及审计失败场景。
- `CLAUDE.md`：转引本目录指南。

新增、删除或改名测试文件时，同步更新本索引。运行命令：`python -m unittest discover -s tests/test_workflows -v`。

2026-12-11 更新 `test_workflows.py`：新增受限设备恢复白名单接受/拒绝覆盖，以及 unknown 动作 Inbox 待办按动作类型幂等复用回归；当前方法计数以 unittest 输出为准。

2026-12-10 更新 `test_workflows.py`：披露 unknown 按 not_disclosed 的合成决策、已读目标引用加载与目标图路由、附件/联系方式固定确认触发条件均有回归覆盖；新增测试方法 5 个。未读批量原有图路径测试继续保留。
