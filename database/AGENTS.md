# database/ 目录指南

## 目录职责

提供 job-agent 的 SQLite 数据模型、表结构、事务和查询接口，供动作与工作流模块复用。

## 当前结构

- `models.py`：9 个核心实体的 dataclass 与序列化方法。
- `queries.py`：连接、事务、模型 CRUD、职位与视图查询；`open_db(create=False)` 通过 SQLite `mode=rw` 只打开已存在文件。
- `schema.sql`：9 张表和 2 个视图的 SQLite DDL；`workflow_decisions.subject_type` 允许 `capture`，供独立聊天快照记录使用。
- `__init__.py`：公共模型与函数导出。
- `AGENTS.md`：本目录索引。
- `CLAUDE.md`：转引本文件。

## 验证方式

在仓库根目录运行 `python -m unittest discover -s tests/test_database -v`，并使用 `sqlite3 :memory: < database/schema.sql` 验证 DDL（若系统安装 sqlite3 CLI）。

## 已知限制

`workflow_decisions.subject_key` 按设计是动态关联，数据库不会对其执行跨表外键校验；JSON 字段也由调用方负责验证。`subject_type=capture` 是本轮新增的 CHECK 枚举值；用旧 schema 建立的既有业务库不会自动迁移，未读工作流到达设备动作前会停止（底层原因码 `hr_capture_schema_unsupported`），需先按新 schema 重建或迁移 `workflow_decisions` 约束。

## 同步维护要求

修改表字段、视图或公共查询接口时，同步更新本文件和对应测试。`open_db` 默认仍允许显式建库/初始化；处理已有业务库的入口可用 `initialize=False, create=False` 阻止隐式建库。
