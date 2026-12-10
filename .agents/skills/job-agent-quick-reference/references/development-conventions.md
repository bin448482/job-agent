# 项目开发与验证约定

本页是项目规则的快捷索引；完整合同以根目录 AGENTS.md、受影响模块 AGENTS.md 和对应实施计划为准。

## 模块职责

| 模块 | 职责 |
| --- | --- |
| actions/device/ | ADB 设备原语、绑定状态、结构化错误和 trace |
| actions/boss/ | BOSS 导航、职位读取、会话读取与沟通动作 |
| database/ | SQLite schema、数据模型和查询接口 |
| doctor/ | 环境检查与支持的本地修复 |
| workflows/ | 工作流决策、编排、持久化和审计；含 BOSS 消息清理 dry-run 与正式删除批次 |
| cli/ | 正式命令入口与结构化结果；含 cleanup 和 chat-shortcut 专用入口 |

跨模块改动时同步维护各受影响目录的 AGENTS.md。技能改动还要同步 skills/、.claude/skills/ 和 .agents/skills/ 三份入口。

## 验证边界

- 项目离线检查：在仓库根目录运行 python -m unittest discover -s tests -v。
- promptfoo 离线结构检查：运行 python evals/promptfoo/validate_offline.py。
- 工作流临时离线验证使用本机忽略位置；不提交工作流可执行检查脚本。
- 离线和 mock 结果不能证明工作流通过；工作流验收以实施计划规定的实机证据为准。
- 实机测试前通知协调端，并获得用户对设备可用的确认；通过正式 CLI 运行工作流。
- 沟通、发送或删除状态 unknown 时保留现场，不重放。

只读技术参考可以解释内部接口，但任何实际设备、工作流或正式数据库操作都使用正式 CLI。测试使用合成数据、mock 和临时数据库，不读取本机真实画像、聊天、凭据或 data/ 内容。
