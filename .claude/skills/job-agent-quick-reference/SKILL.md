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
python -m cli workflow new-jobs --serial SERIAL [--max-seconds N] [--manual] [--evidence-dir DIR]
python -m cli workflow unread-messages --serial SERIAL [--max-seconds N] [--authorize-replies] [--authorize-resume] [--authorize-wechat] [--authorize-phone] [--db PATH] [--max-conversations N]
python -m cli workflow chat-shortcut --serial SERIAL --action resume|confirm-resume|wechat|phone|cancel [--expect-conversation KEY] [--max-seconds N]
python -m cli workflow cleanup --serial SERIAL (--dry-run | --delete) [--max-seconds N]
~~~

doctor 是环境检查入口。普通 check 默认执行未读工作流共享预检；未指定工作流的例行检查不调用模型；未读工作流检查默认发送固定合成探针，可通过 --no-probe-llm 关闭。

首次使用且尚无本机画像时，按此顺序操作：先从仓库根目录运行正式 `doctor check` 检查环境，再由相邻的 `resume-interview` skill 初始化画像并整理、确认资料，最后回到本快速参考通过对应正式 workflow CLI 开始业务操作（例如 `python -m cli workflow new-jobs`）。不要根据示例编造个人资料；暂时没有资料时仍说明完整的候选生成、确认、写回、渲染和预检后续步骤。

`new-jobs` 的 `--manual` 表示本次已人工确认，只绕过冷却，日限仍生效。可选 `--evidence-dir DIR` 保存 `open_job` 同次点击前后的截图/XML、目标矩形和点击点，建议放在忽略的 `data/acceptance` 下；默认不启用。

`unread-messages` 在构建设备前运行共享预检，并要求打开已存在且 schema 完整的数据库。`--db PATH` 只为本次运行指定已存在且通过完整性及 schema 校验的 SQLite 数据库；省略时读取 `.env` 的 `DB_PATH`。`--max-conversations N` 限制本次最多打开/采集的会话数，必须为正整数，省略时不限制。`--authorize-replies`、`--authorize-resume`、`--authorize-wechat`、`--authorize-phone` 分别授权文本回复、发简历、换微信、换电话，彼此独立；省略某项时不执行对应动作。

`chat-shortcut` 是当前聊天顶部入口的独立单次工作流，不读数据库、不调用 LLM、不并入未读批次。回答 `chat-shortcut` 的使用问题时，明确说明它不并入未读批次。`--action resume|wechat|phone` 点击对应顶部入口；`confirm-resume` 确认当前附件简历预览；`cancel` 关闭当前预览。`--expect-conversation KEY` 仅允许与 `cancel` 同用，用于关闭后核对原会话。

`cleanup` 必须显式二选一：`--dry-run` 只读扫描，`--delete` 运行正式删除批次；省略二者返回 `mode_required`，同时提供返回 `dry_run_delete_conflict`。B4 删除动作已接入正式批次并有合成回归，但真实删除尚未实机验收。

## 实机验证

回答实机验收流程时，第一步必须明确写出“实机操作前通知协调端”；用户确认设备可用不能替代这项通知。随后先使用正式 doctor 入口检查，再使用上述 workflow CLI 执行；不要以单元测试、mock 或临时脚本替代正式入口或实机证据。

实机验收记录逐项写明：对应的正式 CLI 入口、该入口是否实际运行、实机运行结果和验收状态。例如：“入口：`python -m cli workflow new-jobs`；运行状态：未运行；验收状态：未验收。”若尚未实机运行，明确记为未运行、未验收；不得把计划命令写成已执行，也不得写成通过。

沟通、发送或删除结果为 unknown 时保留现场和审计状态，不重放操作。实机未验证的行为保持未验收，不根据离线结果宣称工作流通过。

工作流离线检查放在本机忽略目录，不提交可执行验收脚本。纯合成且符合项目约定的长期黄金数据另按根目录 AGENTS.md 处理。

## 按需参考

- [doctor 环境检查与修复](references/doctor.md)
- [BOSS action 源码/API 只读参考](references/boss-actions.md)
- [数据库模型、查询实现与 CLI 边界](references/database.md)
- [项目分层、测试和实机验证约定](references/development-conventions.md)
