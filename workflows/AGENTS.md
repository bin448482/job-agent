# workflows 目录索引

本目录实现通用求职工作流入口、外部决定校验、授权检查、动作调度和审计适配。

- `decision.py`：工作流决定与结果数据类型、同步/异步执行管线，以及审计数据库 Protocol。
- `handlers.py`：CLI 与 Orca worker 可调用的未读 HR、新职位工作流入口。
- `__init__.py`：公开工作流类型和主要入口。
- `CLAUDE.md`：转引本目录指南。

新增、删除或改名本目录文件时，同步更新本索引；代码接口或约束改变时也应更新对应说明。

数据库通过 `WorkflowDatabase` Protocol 注入，需要实现 `record_workflow_decision(record)` 和 `record_operation(record)`；动作工厂接收动作名并返回可调用对象。当前 actions 包已提供 BOSS 业务动作，但尚未接入本工作流的 ActionFactory；database/models.py 是否可直接使用由消费方核对。

审计写入失败会出现在 `WorkflowResult.errors` 中，已授权动作仍继续执行；调用方应检查整体 `status`，并按需修复或补记审计数据。

## 当前状态

当前目录仍是未接入 `BossActions` 的通用决定管线，`cli/commands/workflow.py` 的导入也与 `handlers.py` 不一致。新职位批次工作流的实施计划见 `docs/BOSS直聘_新职位批次工作流_实施计划.md`；当前只开发这一个 BOSS 工作流，不做跨平台通用工作流。

## 开发与验收

- 工作流开发期的单元测试作为临时本地文件，不保存到项目中，也不作为项目测试文件提交。
- 临时测试只用于开发期定位问题；工作流是否通过只以实机验证结果判断，离线或 mock 检查全绿不算通过。
- 每个工作流先完成实机验证，再报告实际结果、失败项和未测项；未实机验证前不得标记为完成。
