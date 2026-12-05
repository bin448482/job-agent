# workflows 目录索引

本目录保留通用决定管线，并新增独立的 BOSS 新职位批次工作流、SQLite 记录和招呼生成适配。

- `decision.py`：工作流决定与结果数据类型、同步/异步执行管线，以及审计数据库 Protocol。
- `handlers.py`：CLI 与 Orca worker 可调用的未读 HR、新职位工作流入口。
- `context.py`：批次共享 SQLite 连接、唯一 operation ID 和单调时钟预算。
- `records.py`：使用现有 SQLite 九表读写职位、别名、发现、会话、消息、决定和操作终态。
- `llm.py`：校验现有 OpenAI 兼容配置并从职位事实生成一条招呼；不回退固定话术。
- `boss/`：BOSS 专属工作流；入口与索引见 `boss/AGENTS.md`。
- `__init__.py`：公开通用与 BOSS 工作流主要类型和入口。
- `CLAUDE.md`：转引本目录指南。

新增、删除或改名本目录文件时，同步更新本索引；代码接口或约束改变时也应更新对应说明。

既有通用管线继续通过 `WorkflowDatabase` Protocol 与动作工厂运行；新 BOSS 批次直接接收 `BossActions` 和 SQLite 连接，不改写旧文件或测试。它只用既有九表，不创建批次表或新增调度引擎。

审计写入失败会出现在 `WorkflowResult.errors` 中，已授权动作仍继续执行；调用方应检查整体 `status`，并按需修复或补记审计数据。

## 当前状态

`workflows.boss.new_jobs.run_new_job_batch` 实现唯一的 BOSS 新职位批次；状态、临时验证和实机限制见 `docs/BOSS直聘_新职位批次工作流_实施计划.md`。通用决定管线保留原状，本次不实现跨平台通用流程。

## 开发与验收

- 工作流开发期的单元测试作为临时本地文件，不保存到项目中，也不作为项目测试文件提交。
- 临时测试只用于开发期定位问题；工作流是否通过只以实机验证结果判断，离线或 mock 检查全绿不算通过。
- 每个工作流先完成实机验证，再报告实际结果、失败项和未测项；未实机验证前不得标记为完成。
