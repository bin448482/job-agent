---
name: job-agent-quick-reference
description: job-agent 项目的快速参考，覆盖 BOSS B0-B3 业务动作、doctor 环境检查与安全修复、数据库模型和查询接口。用户询问 BOSS 动作、职位/会话读取、doctor check/fix、环境诊断、数据库表或查询时使用。
metadata:
  opencode/autoinvoke: "true"
  display_name: "Job-Agent 快速参考"
---

# Job-Agent 快速参考

按主题加载详细参考，避免一次读入全部内容。

## 先看这里

| 需求 | 参考 |
|---|---|
| BOSS 页面导航、职位读取、会话读取 | [`references/boss-actions.md`](references/boss-actions.md) |
| 数据库表、模型、查询示例 | [`references/database.md`](references/database.md) |
| doctor 检查项、修复顺序、退出码、排障 | [`references/doctor.md`](references/doctor.md) |
| 分层职责、实机验证、扩展与避坑 | [`references/development-conventions.md`](references/development-conventions.md) |

## 最常用命令

在仓库根目录运行：

```bash
# 环境体检（只读）
python -m cli doctor check
python -m cli doctor check --json

# 安全修复后自动复验
python -m cli doctor fix

# 自动测试
python -m unittest discover -s tests -v
```

skill 自带脚本（自动定位仓库根）：

```bash
python skills/job-agent-quick-reference/scripts/doctor.py check
python skills/job-agent-quick-reference/scripts/doctor.py check --json
python skills/job-agent-quick-reference/scripts/doctor.py fix
```

## doctor 速查

- 退出码：`0` 正常、`1` 有阻塞错误、`2` 配置错误（优先）。
- 状态：`PASS` / `WARN` / `ERROR` / `CONFIG_ERROR` / `SKIP`；`SKIP` 不等于通过。
- `check` 只读：不创建文件、不启动 ADB server、不写设备。
- `fix` 只做：缺失 `.env`、目录、空数据库初始化、`adb start-server`；不覆盖已有数据、不装应用、不切输入法。
- 详细检查项和排障见 [`references/doctor.md`](references/doctor.md)。

## 项目边界

- `device/` 提供 D0–D3 设备接口；`actions/boss/` 提供 B0–B3。
- B2 发送消息、B4 清理未实现。
- B0 仅 `recommended` 来源；`new_notice` / `new_tab` 未实现。
- B1/B3 只读当前视口，不自动翻页，不声称完整 JD。
- doctor 的数据库 schema 检查不自动迁移；失败时先备份再人工处理。

## 高频避坑

| 容易错 | 正确做法 |
|---|---|
| 单元测试通过就认为完成 | 涉及手机的动作必须实机验证并获用户确认 |
| 把 `SKIP` 当通过 | 依赖缺失时明确报告未验证 |
| 直接手写 SQL | 通过 `database.queries` 接口 |
| 决策和执行混在一起 | 先建未授权 `WorkflowDecision`，授权后再执行 |
| 让 doctor 自动装 ADB/应用/输入法 | doctor 只检测并给人工步骤 |
| 覆盖已有 `.env` 或数据库 | `doctor fix` 只补缺失项，不覆盖 |

## 需要更多信息时

- 扩展流程：见 [`references/development-conventions.md`](references/development-conventions.md)。
- 设备接口与实机限制：`docs/设备操作_第一层接口_实施计划.md`。
- BOSS 动作设计：`docs/BOSS直聘_第二层业务动作_设计说明.md`。
- doctor 设计：`docs/doctor_design.md`。
- skill 维护：`docs/Skill管理与Agent配置指南.md`。
