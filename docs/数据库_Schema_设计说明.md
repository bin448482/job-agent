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

- `operation_records`：一次工作流运行的标识、工作流类型、开始/结束时间、动作/决定计数、终态、原因和 `run_detail`。应用写入 `started_at`/`ended_at`/`created_at` 时统一显式生成本地 +08:00 ISO（包括 `auto run` 的运行级审核操作），不依赖旧库可能残留的 `CURRENT_TIMESTAMP` 默认值。未读暂停也会写 `final_status=paused` 与结束时间/原因供审计，并仍可被下一次根运行复用；仅已完成且非暂停的 operation 检查点线程进入回收范围。
- `workflow_decisions`：运行决定的类型、动态主体（`subject_type`/`subject_key`）、决定值、授权状态、`authorization_source`、动作结果和时间。主体类型为 `conversation`、`job`、`message`、`capture` 或 `operation`；动态主体不是数据库外键，JSON 文本也由应用层解释。

## 索引、视图和外部数据

`schema.sql` 为职位、会话、消息、运行和决定字段建立查询索引，并创建部分唯一索引 `ux_hr_conversations_identity`。唯一视图 `vw_operation_summary` 汇总运行状态、决定数、动作数和 `run_detail`。Inbox 查询由 `database.queries` 从会话、消息和决定记录推导；当前不存在 `vw_pending_conversations`。

LangGraph 检查点存放在与业务库隔离的 `<业务库>.lg-checkpoints.sqlite3` 文件；设备 trace 写入本机 JSONL。两者都不改变七表 schema。

```mermaid
flowchart LR
    DB["业务 SQLite：七张表与 vw_operation_summary"]
    CP["独立检查点 SQLite"]
    TRACE["本机设备调用 trace：JSONL"]
    LOCAL["忽略的本机数据：回放语料与 catalog"]
```

各节点表示独立存储边界，不表示跨文件外键或数据复制关系。`vw_operation_summary.trace_entries` 当前固定为 `0`，trace 内容本身不存入该视图或业务表。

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

迁移脚本只处理明确登记的结构和数据变换，不是通用迁移框架。`--apply` 会先备份，在事务中应用结构与数据变更并检查完整性、外键；提交后再校验 schema。执行前应确认没有工作流正在运行；事务内失败会回滚，提交后的 schema 校验失败时应停止使用并从备份恢复。迁移不会自动覆盖其它业务库，也不会因为更新 schema 文件而自动改变旧数据。仓库中的迁移验证使用临时库，不能据此推断 `data/` 下任何真实库已迁移。

```mermaid
flowchart TD
    START["选择数据库"] --> KIND{"新库还是既有库？"}
    KIND -->|"新库"| INIT["init_database.py 执行 schema.sql"]
    KIND -->|"既有库"| PLAN["migrate_database.py 默认只读预演"]
    PLAN --> APPLY{"需要应用已登记迁移？"}
    APPLY -->|"否"| END["结束，不写入"]
    APPLY -->|"是"| BACKUP["先备份数据库"]
    BACKUP --> TX["事务内应用结构与数据变更"]
    TX --> CHECK["事务内检查完整性与外键"]
    CHECK -->|"失败"| ROLLBACK["回滚事务"]
    CHECK -->|"通过"| COMMIT["提交事务"]
    COMMIT --> VALIDATE["提交后校验 schema"]
    VALIDATE -->|"有效"| END
    VALIDATE -->|"无效"| RESTORE["停止使用并从备份恢复"]
```

预演无变更时不会备份或写入。事务内检查失败会回滚；提交后的 schema 校验若失败，需停止使用并按备份恢复。

## 数据与隐私边界

- `data/`、真实画像、真实聊天正文、设备取证和凭据只保留在本机，不能提交到公开仓库。
- `workflow_decisions.subject_key`、决定值和动作结果的业务语义由应用层校验；SQLite 不保证动态主体存在，也不验证 JSON 业务含义。
- 本文描述 schema 和离线工具，不代表真实设备操作、真实消息发送/删除或工作流已经通过确定性验收或真机观察覆盖。

数据库相关回归可按仓库测试说明运行 `python -m unittest discover -s tests -q`；测试结果是确定性验收证据，需与真机现场观察记录分开解读。
