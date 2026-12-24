# 项目分层与验证约定

完整合同以根目录 `AGENTS.md`、相关模块 `AGENTS.md` 和实施计划为准。源码只读参考不能代替正式入口。

## 模块索引

| 模块 | 职责 |
| --- | --- |
| `actions/device/` | ADB 设备原语、绑定、错误与 trace |
| `actions/boss/` | BOSS 导航、职位、会话、聊天顶部动作和清理动作 |
| `workflows/` | 工作流编排、决定、持久化与审计 |
| `cli/` | 正式命令入口：doctor、query、inbox、profile、market、auto、workflow |
| `doctor/` | 只读环境诊断与受支持的本地修复 |
| `database/` | SQLite schema、模型、事务和查询 |
| `llm/` | 决策/画像合同、客户端、预检与受限抽取 |
| `market/` | Job Supervisor 样本池、聚合与报告 |
| `config/` | `.env` 配置读取、默认值和校验 |

修改模块时同步维护对应目录 `AGENTS.md`。修改 skill 时同步 `skills/`、`.claude/skills/` 和 `.agents/skills/`。

## 验证与实机边界

- 离线自动检查：`python -m unittest discover -s tests -v`。
- Skill 合成案例离线检查：`python evals/skills/validate_offline.py --skill job-agent-quick-reference`。
- 工作流离线检查放本机忽略目录，不提交可执行验收脚本。
- 实机操作前先通知协调端；确认设备可用不能代替通知。先运行正式 doctor，再运行对应正式 workflow CLI。
- 验收通过以确定性验收门禁为准（工作流合同测试、固定页面回放、直连手机设备层测试、离线合成黄金集）；真实 BOSS 手机运行只作现场观察/发布冒烟/问题发现，不作为验收通过必要条件；不把离线或 mock 结果冒称为“真机通过”。
- unknown 副作用结果保留现场，不重放；测试只用合成数据、mock 和临时数据库，不读取真实画像、聊天、凭据或 `data/`。
