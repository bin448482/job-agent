# 数据库 Schema 设计说明

本文说明公开仓库当前 SQLite 业务库的结构、边界和维护入口。事实来源是 [`database/schema.sql`](../database/schema.sql)、`database/models.py`、`database/queries.py` 与迁移脚本；当前结构为 **7 张表、1 个视图**。[ER 图](数据库_ER图.md)提供关系概览。

## 当前表结构

### 职位域

- `jobs`：`id`、唯一 `dedupe_key`、平台、职位标题、薪资、公司、地点、招聘人、详情文本、发现/打开/沟通时间及创建更新时间。平台职位 ID、详情完整度和来源类别不作为当前列保存。
- `job_listing_aliases`：列表展示标题/公司别名及 `job_id` 外键；删除职位时级联。
- `job_discoveries`：职位发现来源、时间和可选 `operation_id`；`job_id` 外键删除时级联。

### HR 会话与消息域

- `hr_conversations`：`conversation_key`、平台、联系人、可选公司/职位/招聘人 ID、可选 `job_id` 和时间字段。身份规则是有公司时使用公司+联系人；无公司时依次使用联系人+职位、联系人+列表预览摘要派生键。`ux_hr_conversations_identity` 只约束有公司行。
- `hr_messages`：唯一 `message_key`、所属会话、平台、方向、消息类型、可选正文/分类/原因和观察时间。没有 `message_index`，顺序按 `observed_at` 与行 id 处理；删除会话时消息级联删除。

### 工作流审计域

- `operation_records`：一次工作流运行的标识、工作流类型、开始/结束时间、动作/决定计数、终态、原因和 `run_detail`。
- `workflow_decisions`：运行决定的类型、动态主体（`subject_type`/`subject_key`）、决定值、授权状态、`authorization_source`、动作结果和时间。主体类型为 `conversation`、`job`、`message`、`capture` 或 `operation`；动态主体不是数据库外键，JSON 文本也由应用层解释。

## 索引、视图和外部数据

`schema.sql` 为职位、会话、消息、运行和决定字段建立查询索引，并创建部分唯一索引 `ux_hr_conversations_identity`。唯一视图 `vw_operation_summary` 汇总运行状态、决定数、动作数和 `run_detail`。Inbox 查询由 `database.queries` 从会话、消息和决定记录推导；当前不存在 `vw_pending_conversations`。

LangGraph 检查点存放在与业务库隔离的 `<业务库>.lg-checkpoints.sqlite3` 文件；设备 trace 写入本机 JSONL。两者都不改变七表 schema。

## 初始化与迁移

新库初始化：

```powershell
python scripts/init_database.py --db <path>
```

既有库先预演，再决定是否应用已登记迁移：

```powershell
python scripts/migrate_database.py --db <path>
python scripts/migrate_database.py --db <path> --apply
```

迁移脚本只处理明确登记的结构和数据变换，不是通用迁移框架。`--apply` 会先备份，在事务中重建需要变更的 SQLite 表并校验 schema、完整性和外键；执行前应确认没有工作流正在运行，失败时停止并使用备份恢复。迁移不会自动覆盖其它业务库，也不会因为更新 schema 文件而自动改变旧数据。仓库中的迁移验证使用临时库，不能据此推断 `data/` 下任何真实库已迁移。

## 数据与隐私边界

- `data/`、真实画像、真实聊天正文、设备取证和凭据只保留在本机，不能提交到公开仓库。
- `workflow_decisions.subject_key`、决定值和动作结果的业务语义由应用层校验；SQLite 不保证动态主体存在，也不验证 JSON 业务含义。
- 本文描述 schema 和离线工具，不代表真实设备操作、真实消息发送/删除或完整工作流已经通过实机验收。

数据库相关回归可按仓库测试说明运行 `python -m unittest discover -s tests -q`；测试结果仍需与实机验收分开解读。
