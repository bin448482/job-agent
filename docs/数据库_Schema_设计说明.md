# 数据库 Schema 设计说明

> 当前版本（2026-12-17）：本文按 `database/schema.sql`、`database/models.py` 与 `database/queries.py` 描述。SQLite 业务 schema 为 7 张表、1 个视图；历史初版中规划但已删除的表、列和视图不属于当前合同。

## 一、表结构

### 1. 职位域

#### `jobs`

`id`（主键）、`dedupe_key`（非空唯一）、`platform`（`boss`/`liepin`）、`title`、`salary`、`company`、`location`、`recruiter`、`detail_text`、`first_seen_at`、`last_seen_at`、`last_opened_at`、`continue_clicked_at`、`communication_note`、`created_at`、`updated_at`。

平台职位 ID、详情完整度及来源类别不作为 `jobs` 列保存。职位列表别名与发现历史分别由下列两表承载。

#### `job_listing_aliases`

`alias_key`（主键）、`listing_title`、`listing_company`、`platform`、`job_id`（外键到 `jobs.id`，删除职位时级联）、`created_at`、`updated_at`。

#### `job_discoveries`

`id`（主键）、`job_id`（外键到 `jobs.id`，删除职位时级联）、`operation_id`（可空）、`discovered_at`、`source`、`created_at`。

### 2. HR 会话与消息域

#### `hr_conversations`

`conversation_key`（主键）、`platform`、`contact_name`、`company`（可空）、`position`（可空）、`recruiter_id`（可空）、`job_id`（可空外键到 `jobs.id`，删除职位时置空）、`created_at`、`updated_at`。

身份约定：有公司时以公司和联系人确定身份；无公司时依次使用联系人+职位、联系人+列表预览哈希派生确定性会话键。`ux_hr_conversations_identity` 是仅适用于有非空公司行的部分唯一索引；其表达式折叠联系人及公司内空白并保留大小写。无公司身份由键派生与登记时检查处理，不由该索引保证唯一。

#### `hr_messages`

`id`（主键）、`message_key`（非空唯一）、`conversation_key`（非空外键到会话，删除会话时级联）、`platform`、`direction`（`inbound`/`outbound`/`system`/`unknown`）、`message_type`（`text`/`card`/`image`/`voice`/`unknown`）、`content`（可空）、`classification`（可空）、`reason_code`（可空）、`observed_at`、`created_at`、`updated_at`。

消息表没有 `message_index`；顺序及投影按观察时间和记录 id 处理。

### 3. 工作流审计域

#### `operation_records`

`operation_id`（主键）、`platform`（可空）、`workflow_id`（可空）、`started_at`、`ended_at`（可空）、`action_count`、`decisions_count`、`final_status`（可空）、`final_reason`（可空）、`run_detail`（可空）、`created_at`。

#### `workflow_decisions`

`id`（主键）、`operation_id`（非空外键到 operation，删除 operation 时级联）、`workflow_id`（可空）、`decision_type`、`subject_type`、`subject_key`、`decision_value`（可空 JSON 文本）、`authorized`、`authorization_source`、`authorization_note`（可空）、`action_taken`、`action_result`（可空 JSON 文本）、`action_at`（可空）、`created_at`、`updated_at`。

`subject_type` 的允许值为 `conversation`、`job`、`message`、`capture`、`operation`。`subject_key` 是动态主体键，数据库不对它建立跨表外键。`authorization_source` 允许 `user_explicit`、`policy_default`、`none`；历史值只能按旧 `authorized`/`action_taken` 状态启发式回填，不能证明当时的命令行授权来源。具体迁移边界见 [剩余结构问题修复方案](数据库_剩余结构问题_修复方案.md)。

## 二、索引与视图

`database/schema.sql` 创建的显式索引：

- `jobs`：`idx_jobs_platform`、`idx_jobs_company`、`idx_jobs_first_seen`。
- `job_listing_aliases`：`idx_job_listing_aliases_job_id`。
- `job_discoveries`：`idx_job_discoveries_job_id`、`idx_job_discoveries_discovered_at`。
- `hr_conversations`：`idx_hr_conversations_platform`、`idx_hr_conversations_job_id`、`idx_hr_conversations_updated_at`、部分唯一索引 `ux_hr_conversations_identity`。
- `hr_messages`：`idx_hr_messages_conversation_key`、`idx_hr_messages_conversation_observed`、`idx_hr_messages_observed_at`、`idx_hr_messages_direction`。
- `operation_records`：`idx_operation_records_started_at`。
- `workflow_decisions`：`idx_workflow_decisions_operation_id`、`idx_workflow_decisions_subject`、`idx_workflow_decisions_decision_type`、`idx_workflow_decisions_type_subject`、`idx_workflow_decisions_type_result`。

唯一视图 `vw_operation_summary` 汇总决定数、已执行动作数和 operation 状态/明细。`trace_entries` 为固定的 0；设备调用 trace 记录在 JSONL，不写入业务表。Inbox 列表、详情及 pending 状态由 `database.queries` 投影，不存在 `vw_pending_conversations`。

## 三、时间、初始化与迁移

应用模型使用固定 `+08:00` 时钟（`LOCAL_TZ`、`now_local()`、`now_local_iso()`）。schema 中带默认值的时间列使用 `+08:00` ISO 文本；其余必填时间由调用方提供。旧库中遗留的 `CURRENT_TIMESTAMP` 空格格式值不会因 schema 更新自动改变，须通过已登记迁移规范化后，字符串排序合同才一致。

初始化入口：

```bash
python scripts/init_database.py --db <path>
```

既有库迁移入口：

```bash
python scripts/migrate_database.py --db <path>       # 只读预演
python scripts/migrate_database.py --db <path> --apply
```

迁移工具处理已登记的表结构、时间、消息键、BOSS 身份合并、主体键/授权来源回填和 operation 计数；`--apply` 先备份，在事务内执行并校验 schema、完整性和外键。已迁移且没有待处理项目时预演返回 `no_op`，不会重复备份。迁移只在临时数据库验证不代表真实业务库已迁移；本项目文档记录的第二批结构迁移未访问真实业务库。

## 四、边界

- `workflow_decisions.subject_key` 与 JSON 文本由应用层解释；SQLite 不校验动态主体是否存在，也不校验 JSON 业务语义。
- 迁移只覆盖脚本明确登记的旧结构和数据变换，不是通用迁移框架。
- schema / 查询合同的自动回归位于 `tests/test_database/`；目录说明列出对应离线命令。
- 此数据库文档不表示任何设备流程、真实业务数据或工作流通过实机验收。
