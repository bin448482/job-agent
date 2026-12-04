# actions/ 目录指南

为 workflows 提供平台无关业务动作协议。当前仅交付协议和结果类型，尚无 BOSS/猎聘运行时实现。

## 文件索引

- `common.py`：泛型 `JobAction`、`HRAction` 协议，以及 `ActionResult` 和 `ActionError`。
- `__init__.py`：导出以上四个公共类型。
- `AGENTS.md`：职责、接口、验证和限制说明。
- `CLAUDE.md`：转引本文件。

## 接口与约束

动作实例具有 `platform` 字段。所有动作接受调用方的 `operation_id` 及秒单位 `timeout_s`，返回 `ActionResult`；`ok` 由是否含有 `error` 决定。错误包含稳定 `code`、说明、操作 ID 及 `effect_may_have_occurred`，用于表达操作可能已经生效但未能确认的情况。失败结果可携带部分数据。协议本身不执行设备调用、校验或持久化。

职位接口为 `search_jobs(query)`、`read_job_detail(job_id)`、`claim_job(job_id)`；会话接口为 `list_pending_conversations()`、`read_messages(conversation_key)`、`send_reply(conversation_key, text)`。列表和消息读取范围仅为当前可见内容，不承诺全量。泛型参数等待数据库模型确定后绑定，不在动作层复制数据库模型。

## 当前限制与后续集成条件

此交付经协调端调整，只定义公共合同。当前 worktree 无 `device`、`database` 或 `workflows` 实现；尚不能创建平台动作或调用工厂。数据库 models/queries 的实际签名、workflow_decision 契约、`claim_job` 语义和两平台页面定位依据明确后，再提供平台实现、工厂和模拟测试。协议签名届时应与消费方一起核对，不代表已有 workflow_decision 兼容性验证。运行时采用正常包导入，禁止硬编码本机其他 worktree 路径。

## 验证与维护

本次使用标准库直接检查公共导入、成功结果、带部分数据的失败结果和副作用不确定标记。平台单元测试目录尚未创建，原定命令 `python -m unittest discover -s tests/test_actions -v` 待业务实现时提供。

增删文件、实现平台动作或改变接口时同步更新本索引。新增平台目录时创建相应 AGENTS.md 和仅含 `@AGENTS.md` 的 CLAUDE.md。根目录索引由协调端集成时更新。
