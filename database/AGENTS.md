# database/ 目录指南

## 目录职责

提供 job-agent 的 SQLite 数据模型、表结构、事务和查询接口，供动作与工作流模块复用。

## 当前结构

- `models.py`：9 个核心实体的 dataclass 与序列化方法。
- `queries.py`：连接、事务、模型 CRUD、职位与视图查询；新增只读 Inbox 查询 `list_inbox_items`、`get_inbox_item`、`pending_followups_for_conversation`、`has_pending_followup_for_ref`，以九表现有记录推导状态并分离列表/详情正文投影；`open_db(create=False)` 通过 SQLite `mode=rw` 只打开已存在文件。
- `schema.sql`：9 张表和 2 个视图的 SQLite DDL；`workflow_decisions.subject_type` 允许 `capture`，供独立聊天快照记录使用。
- `__init__.py`：公共模型与函数导出。
- `AGENTS.md`：本目录索引。
- `CLAUDE.md`：转引本文件。

## 验证方式

在仓库根目录运行 `python -m unittest discover -s tests/test_database -v`，并使用 `sqlite3 :memory: < database/schema.sql` 验证 DDL（若系统安装 sqlite3 CLI）。

## 已知限制

`workflow_decisions.subject_key` 按设计是动态关联，数据库不会对其执行跨表外键校验；JSON 字段也由调用方负责验证。`subject_type=capture` 是本轮新增的 CHECK 枚举值；用旧 schema 建立的既有业务库不会自动迁移，未读工作流到达设备动作前会停止（底层原因码 `hr_capture_schema_unsupported`），需先按新 schema 重建或迁移 `workflow_decisions` 约束。

## 同步维护要求

修改表字段、视图或公共查询接口时，同步更新本文件和对应测试。Inbox 查询仅操作现有表；列表不返回正文，详情按精确 item/conversation 键定位，清理身份查询要求公司+联系人或联系人+预览哈希完整匹配。`open_db` 默认仍允许显式建库/初始化；处理已有业务库的入口可用 `initialize=False, create=False` 阻止隐式建库。

## 2026-12-10 Inbox 查询实现

`queries.py` 实现 T1 的四个 Inbox 只读查询和 `InboxQueryError.reason` 稳定错误码，不增加 schema 或公共包导出。独立合成 SQLite 检查通过 24 项断言，覆盖投影脱敏、pending 列表与详情正文、`needs_review/holding_sent/reconcile/missing/superseded/closed/auto_replied/no_reply` 状态、时间/状态/needs-review/limit/operation 筛选、最近观察时间、无公司同名会话不合并、精确清理身份与不完整身份拒绝；初次检查发现已记录的等待话术出站被误判为外部回复，现按 `outbound_message_key` 排除并复验通过。临时检查脚本留在忽略的 `data/tmp_checks/`，未提交；未连接实机、正式库或真实素材。
