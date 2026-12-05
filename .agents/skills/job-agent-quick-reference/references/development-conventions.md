# 开发约定与扩展流程

本文是 `job-agent-quick-reference` skill 的项目约定参考。`SKILL.md` 只保留最容易踩坑的规则。

## 职责分层

| 层 | 职责 |
|---|---|
| `device/`（D0–D3） | ADB、设备发现/绑定、结构化错误、trace |
| `actions/boss/`（B0–B3） | 页面导航、职位读取、会话读取 |
| `database/` | 数据模型、持久化、查询 |
| `doctor/` | 环境检查与安全修复 |
| `workflows/` | 工作流决策、编排（当前未接入业务） |

## 验证规则

- 单元测试通过不等于完成；涉及手机的业务动作必须实机验证，并由用户确认。
- 工作流是否通过只以实机验证结果判断；离线/mock/临时测试全绿不算通过。
- 用户正常使用手机时，实机测试须提前通知并获得确认。
- 开发完成不等于阶段验收通过；每阶段先报告实测结果、失败项和未测项。

## 决策与执行分离

```text
WorkflowDecision 创建 → authorized=False（等待授权）
                  ↓
              授权检查 → authorized=True
                  ↓
            执行动作 → action_taken=True
                  ↓
          更新结果 → action_result="success"
```

## 新增 BOSS 动作

1. 检查下层依赖是否支持。
2. 更新设计文档与接口说明。
3. 实现代码。
4. 写/更新测试。
5. 实机验证并由用户确认。
6. 合并并记录结果。

## 新增数据模型

1. 在 `database/models.py` 定义 dataclass。
2. 在 `database/schema.sql` 添加表/索引。
3. 在 `database/queries.py` 添加查询接口。
4. 更新测试与 `database/AGENTS.md`。

## 常见错误

| 错误 | 正确做法 |
|---|---|
| 单测通过就认为完成 | 涉及设备的动作必须实机验证 |
| 在代码里埋 TODO | 在文档“已知限制”中记录 |
| 假设 B2 已实现 | 先查 `references/boss-actions.md` 的验证状态 |
| 直接手写 SQL | 通过 `database.queries` 接口 |
| 忘记追踪 | 同时写 `OperationRecord` 与 `TraceRecord` |
| 决策和执行混在一起 | 先建未授权决策，再授权、执行、回写结果 |

## 相关文档

- 扩展指南：[`../../../docs/扩展指南_快速参考.md`](../../../docs/扩展指南_快速参考.md)
- 设备接口计划：[`../../../docs/设备操作_第一层接口_实施计划.md`](../../../docs/设备操作_第一层接口_实施计划.md)
- BOSS 动作设计：[`../../../docs/BOSS直聘_第二层业务动作_设计说明.md`](../../../docs/BOSS直聘_第二层业务动作_设计说明.md)
- 项目规则：[`../../../AGENTS.md`](../../../AGENTS.md)
