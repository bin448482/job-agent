# 数据库模型与只读查询参考

数据库是仓库现有 SQLite 七表；schema 和公共查询以 database/schema.sql、database/models.py、database/queries.py 为准。此页不提供针对正式业务库的写入或验收脚本。

## 数据模型

| 表 | 用途 |
| --- | --- |
| jobs | 职位主记录 |
| job_listing_aliases | 职位列表别名 |
| job_discoveries | 职位发现记录 |
| hr_conversations | HR 会话及待处理状态 |
| hr_messages | 有方向和类型的会话消息 |
| operation_records | 工作流运行记录 |
| workflow_decisions | 工作流决定、授权和结果 |

只读汇总视图为 vw_operation_summary；运行明细保存在 operation_records.run_detail，trace_entries 固定为 0。

## 查询入口与源码边界

CLI 提供 jobs 查询命令及 --db 参数，但当前 cli/commands/query.py 使用 open_db 的默认参数。database.queries.open_db 默认允许创建并初始化数据库，因此该命令不能视为对既有业务库的严格只读入口；本 skill 不建议用它检查正式业务库。历史 `vw_pending_conversations` 与对应查询 API 已下线，不提供“待处理会话”查询。

database.queries 提供 list_jobs 和 get_operation_summary 等查询函数。连接、事务和 insert/update/delete 接口服务于业务模块及合成单元测试。此处仅用于理解源码合同，不提供可直接操作真实设备或正式数据的脚本。

不要把 open_db 默认建库/初始化参数、SQL、insert/update/delete 或 workflow 写入 API 作为执行验收或处理正式业务库的入口。离线测试只使用临时数据库。正式业务库只应由已审核并明确规定现有库打开方式的业务流程访问；若缺少这样的入口，不要以内部 API 补建。
