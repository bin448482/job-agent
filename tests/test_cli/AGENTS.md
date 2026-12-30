# tests/test_cli/ 目录指南

本目录使用标准库 unittest 和合成输入维护 CLI 参数、路由、输出、退出码与业务装配合同（共 266 个测试方法）；已通过 `__init__.py` 纳入根 `python -m unittest discover -s tests -v`。全部测试使用临时七表库、替身设备/动作与合成 XML，不读取真实画像或 `.env`，不操作真实设备或模型。

## 文件索引

- `__init__.py`：声明测试包，供根 discovery 递归发现。
- `_runner.py`：在隔离的临时目录中运行真实 CLI，供多个 CLI 测试共享。
- `_cleanup_helpers.py`：消息清理测试共享的合成设备动作、列表页/证据构造辅助。
- `test_main.py`（39）：参数解析与主入口；含 Inbox `dismiss --followup-id`/`--note`/`--reason` 参数、`inbox reply --confirmed-replace-draft` 默认关闭/显式开启/帮助/verify 拒绝、授权开关来源快照与各类错误退出码。
- `test_doctor.py`（17）：doctor CLI 子命令、JSON 契约、退出码与未读预检/探针开关；promptfoo 安装夹具同时提供 POSIX/Windows 命令名，不调用可执行文件。
- `test_query.py`（10）：`query jobs` 命令与表格格式化；历史 pending 会话视图已下线。
- `test_workflow_command.py`（13）：工作流结果格式化与命令分派（单行 JSON、operation_id 注入、serial 设备锁、参数互斥/拒绝、退出码）。
- `test_unread_workflow.py`（18）：未读工作流参数、`--db` 既有库覆盖（quick_check + 七表）、五类授权开关透传/关闭与 `--max-seconds 0` 无总时效、`unread-reply --conversation` 目标入口参数/输出。
- `test_cleanup_workflow.py`（7）：消息清理只读 dry-run 扫描与 `cleanup --dry-run` 命令（模式互斥、过滤/边界/计数与脱敏输出）。
- `test_cleanup_delete.py`（32）：消息清理正式删除批次与命令（先清除筛选、最旧端显式 bottom_reached、相邻视口重叠、先审计后删除、not_performed/unknown 停止且不重放、预算保留已删计数、证据写忽略目录、短列表缺筛选控件按未筛选正常删除、其他工作流专属参数拒绝）。
- `test_chat_shortcut.py`（5）：`chat-shortcut` 命令参数、单次点击/确认/取消与脱敏输出。
- `test_auto.py`（58）：只读 `auto plan` 参数、优先级与纯策略；supervisor 离线循环（unknown 隔离/只读、设备断开、冷却等待、预算续跑）、未读非完成结果（含 `list_coverage_unproven`）保持优先/有界重试/`unread_incomplete` halted 停机、A/B/C/unknown/device 分类（含持续 `unsupported_page` 仍归 C、额度超额钳制为 0、最近清理记录与 24h 到期边界、`device` 原因码、`unknown`+可重试、`blocked`+非可重试、`completed` 与 `failed` 默认 `unknown`、`needs_review(device)`/false 断言）、`auto run` 结果归类/夜间窗口/CLI 命令构造/`--max-seconds 0`/preflight 触发（含 unknown 人工回复自动只读收敛命令/摘要与失败不阻塞 supervisor、真实 _CliExecutor+CLI+BossActions+合成设备路径成功收敛、预算/阻塞剩余统计）/halted/journal 审计/运行级审核项幂等与本地 ISO 时间戳；使用临时库、替身与假执行器。
- `test_inbox_local.py`（8）：`inbox supplement`（只更新本次 answers 项、旧 answerable/needs_human/internal_only/指针事实原样保留、mixed confirmed/unconfirmed、空既有 answerable、非法答案/权限/写失败回滚）、`dismiss --followup-id`、`review:<id>` 审核项投影/脱敏/幂等关闭。
- `test_inbox_reply.py`（12）：`TestInboxReplyConversationScope`（旧消息键/会话键入口回退为会话级回复 `followup_ids=()`，仅显式 flag 传入 `confirmed_replace_draft`）与 `TestInboxReconcileReplyCLI`（缺确认拒绝、两确认模式互斥拒绝、显式未发出/已发送正式收敛与重复幂等、未发出模式发现未记录出站拒绝而不误切已发送分支、收敛后同会话重试；自动 `--auto-verify-sent` 单条与 `--all` 批量收敛输出 `auto_verified_sent` 计数与自动来源审计、重复幂等、模式冲突/显式 `--all`/批量无目标拒绝；`--max-seconds 0` 真实 `BossActions`+合成设备动作路径单条/批量成功与缺送达/发送中/失败安全；多目标 `return_to` 失败保留结果、预算耗尽逐项报告剩余目标）。
- `test_inbox_verify.py`（9）：`TestInboxVerifyUnknownAction`（顶部入口 unknown 只读收敛、证据不足保持 pending、真实回复预占护栏）与 `TestInboxVerifyUnknownSend`（0 匹配/唯一匹配/多匹配/文案不一致/目标不可见/尾部未证明/身份不符、幂等 `already_closed`）。
- `test_inbox_reconcile.py`（15）：顶部 resume 状态分类、三项记录原子收敛、批量串行取证/并行 XML 判定/顺序保持、激活筛选清除与条件恢复、筛选控件存在但状态未知阻断、重复收敛幂等、旧 operation 已关闭仍可收敛。
- `test_integration.py`（7）：CLI 集成合同。
- `test_profile.py`（14）：`profile init/import/apply/render/pending` 合成全链路、CLI 确认事实到 HR LLM 请求的端到端投影、`--profile` 路由与未读批次 `pending_fact_questions` 提示、`profile init` 默认披露含项目实现链接且旧链接不再出现、自定义披露原样保留、`profile apply` 保留顶层虚构占位 `preferences` 与身份/披露/招呼/薪资/`keeps_contact` 字段；临时目录位于忽略的 `data/` 下。仓外路径/未忽略路径/正确忽略路径与完整 init/import/apply/render 端到端链路仍跑真实 Git 检查；仅验证内容变换、确认、渲染与抽取的用例通过 `_synthetic_root` 对明确指定的临时工作区根内路径提供受限已忽略判定，根外未知路径回退真实 `git check-ignore`，不全局伪造已忽略。
- `test_new_jobs_evidence.py`（2）：正式 `new-jobs` CLI 的 `--evidence-dir` 传到 B1 `open_job` 并留下同次点击前后配对取证。
- `AGENTS.md`：目录索引和约束。
- `CLAUDE.md`：仅通过 `@AGENTS.md` 转引本文件。

## 现行合同

- 设备命令按去除首尾空白后的 serial 共用同机 OS 文件锁；忙时立即返回 `device_busy`（不等待、不抢占），锁不承诺跨主机。`--help` 不读取 `.env`。
- 设备命令默认 `--max-seconds` 90；`--max-seconds 0` 仅对未读与 `inbox reconcile` 表示整批无总时效（单目标取证仍 90 秒上限），负数仍拒绝。
- `new-jobs` 不接受 `--db`；`--dry-run`/`--delete` 仅用于 `cleanup`，其他工作流返回 `*_unsupported`；输出始终为脱敏单行 JSON，不打印聊天正文、凭据、绝对路径或联系人身份。`new-jobs` 入口自动对遗留 unknown `conversation_start` 做身份/冲突校验与现场核对恢复（成功关闭唯一建议层后原子收敛/跳过并继续批次；恢复失败保持 unknown 零写库不重放，不全局暂停，扫描跳过该职位继续其它职位；设备非 READY/读状态失败仍按 device 合同），结果新增 `skipped_mismatch`/`recovered_conversation_start` 计数；对应动作/工作流/记录层回归见 `tests/test_boss_messages/test_conversation_start.py` 与 `tests/test_workflows/test_new_jobs.py`。
- Inbox `verify/reply/reconcile/reconcile-reply` 复用 T3/T6 与既有生命周期；`unknown_send` 只读证据分流、`unknown_action` 顶部入口核对、`confirmed-not-sent`/`confirmed-sent` 显式互斥收敛（缺省/冲突参数错误、已发送经最新尾部向上多屏只读历史扫描唯一识别目标并只认唯一原文哈希匹配出站、拒绝零写库、重复幂等零设备读取）与 `filter_restore` 透传不得弱化；不发送/不重放/evidence 不足保持 pending 的断言保留。
- 临时七表库如仅需当前 schema 初始化，使用共享 `tests/support/database.py::initialized_db` 快速文件库夹具；`initialize=False`、缺库/空库/损坏库、旧 schema/迁移与真实 `python -m cli` 子进程入口合同保持原实现，不回退夹具。
- 合成验证不代替实机验收；工作流新增可执行检查按根目录约定仅留在本机忽略目录。

## 验证

根入口 `python -m unittest discover -s tests -v`（已覆盖本目录）；定向 `python -m unittest discover -s tests/test_cli -v`；单模块如 `python -m unittest tests.test_cli.test_main -v`。增删或移动文件时同步本索引和 `tests/AGENTS.md`。
