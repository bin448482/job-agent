# 数据库模型与只读查询参考

数据库 schema 与查询以 `database/schema.sql`、`database/models.py`、`database/queries.py` 为准。业务库是七张表、一个汇总视图；本页只说明读取边界，不提供写入或验收脚本。

## 当前 schema

七表为 `jobs`、`job_listing_aliases`、`job_discoveries`、`hr_conversations`、`hr_messages`、`operation_records`、`workflow_decisions`。唯一视图为 `vw_operation_summary`；运行明细在 `operation_records.run_detail`，`trace_entries` 固定为 0。历史 `vw_pending_conversations` 和对应查询 API 已下线。

## query jobs

```text
python -m cli query jobs [--db PATH] [--limit N] [--platform PLATFORM] [--format text|json]
```

`cli/commands/query.py` 显式以 `initialize=False, create=False` 打开既有数据库，并执行 `PRAGMA query_only = ON`。省略 `--db` 时使用 `.env` 的 `DB_PATH`。该命令只查询职位，不创建或初始化数据库。

## 源码边界

`database.queries` 还提供业务流程使用的连接、事务、CRUD 和 Inbox 查询接口。它们不是实机入口；不要直接调用写入 API 或 SQL 操作正式业务库。其他正式 CLI 的数据库副作用以各自命令合同为准。
