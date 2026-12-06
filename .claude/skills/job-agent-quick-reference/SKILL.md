---
name: Job-Agent 快速参考
description: job-agent 正式 CLI 使用入口、工作流边界，以及 BOSS actions 和数据库的源码只读参考。
metadata:
  opencode/autoinvoke: true
---

# Job-Agent 快速参考

查找 job-agent 的正式 CLI、工作流约束，以及 BOSS action 和数据库接口的源码级说明。工作流以仓库当前 CLI、根目录和模块 AGENTS.md、实施计划为准；本 skill 不定义新入口。

## 正式程序边界

任何需要操作真实设备、执行业务工作流、调用模型或改变正式业务数据的操作，都必须从仓库根目录的正式 CLI 启动。不要编写或运行直接导入内部 workflow、device、BossActions 或数据库写入 API 的实机验收脚本。

内部 Python API 只用于源码开发说明和单元测试；测试使用 mock 设备、合成输入和临时数据库。不要把 RunContext、BossActions 实例化、open_db、SQL 或直接 workflow 函数调用写成真实设备、真实数据库或验收入口。

## 标准入口

在 job-agent 仓库根目录运行：

~~~text
python -m cli doctor check
python -m cli doctor check --workflow unread-messages --json
python -m cli workflow new-jobs --serial SERIAL [--manual]
python -m cli workflow unread-messages --serial SERIAL [--max-seconds N] [--authorize-replies]
~~~

doctor 是环境检查入口。普通 check 默认执行未读工作流共享预检；例行检查不调用模型，只有显式传入 --probe-llm 才发送合成连通性请求。unread-messages 会在构建设备前运行共享预检，并要求打开已存在且 schema 完整的数据库。

`unread-messages` 还可用 `--db EXISTING_DB` 为本次运行指定一个**已存在**的 SQLite 数据库；该文件仍须通过完整性及 schema 校验。此参数只支持未读工作流，不能用于 `new-jobs`。不指定时仍读取项目 `.env` 中的 `DB_PATH`。

~~~text
python -m cli workflow unread-messages --serial SERIAL [--max-seconds N] [--authorize-replies] [--db EXISTING_DB]
~~~

new-jobs 始终保留每日额度限制；--manual 表示本次人工确认，只绕过批次冷却。unread-messages 默认不授权发送；--authorize-replies 授权本次策略允许的批量文本回复，不会逐条询问。两种工作流输出脱敏单行 JSON。

## 实机验证

实机操作前通知协调端，并确认用户已确认设备可用。先使用正式 doctor 入口检查，再使用上述 workflow CLI 执行；不要以单元测试、mock 或临时脚本替代正式入口或实机证据。

沟通、发送或删除结果为 unknown 时保留现场和审计状态，不重放操作。实机未验证的行为保持未验收，不根据离线结果宣称工作流通过。

工作流离线检查放在本机忽略目录，不提交可执行验收脚本。纯合成且符合项目约定的长期黄金数据另按根目录 AGENTS.md 处理。

## 按需参考

- [doctor 环境检查与修复](references/doctor.md)
- [BOSS action 源码/API 只读参考](references/boss-actions.md)
- [数据库模型、查询实现与 CLI 边界](references/database.md)
- [项目分层、测试和实机验证约定](references/development-conventions.md)
