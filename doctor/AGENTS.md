# doctor/ 模块指南

## 职责

只读环境检查与安全的本地初始化修复：Python、仓库根、`.env`、ADB、设备、数据库文件/schema/权限、trace 目录、核心模块导入，以及默认包含的未读 HR 共享预检。doctor 不安装 Python/ADB、不修改 PATH、不安装手机应用、不切换输入法、不覆盖已有配置或数据库。

## 目录结构

- `__init__.py`：导出 `CheckResult`、`DoctorSettings`、`run_checks`、`run_fixes`、`exit_code_for` 和运行期诊断接口。
- `checks.py`：只读环境检查、未读 HR 共享预检及结果/退出码模型。核心模块导入检查使用 `actions.device`，业务库结构由初始化脚本的只读校验函数核对。
- `adb_check.py`：把 `doctor adb`/`doctor status` 的 ADB 报告适配到 `checks.py` 的只读二进制、server endpoint 和唯一设备合同；不启动 server，不回显序列号。
- `database_check.py`：数据库诊断占位报告；真实文件/schema/权限检查以 `doctor check` 为准。
- `workflow_check.py`：工作流追踪诊断占位报告；真实工作流状态以业务表查询和运行记录为准。
- `fixer.py`：幂等常规修复，以及未读工作流缺失模板初始化（空事实画像、不覆盖已有文件）。
- `runtime.py`：按阶段、稳定错误码、副作用可能性和本轮次数对白名单运行期读取故障分类；不执行检查、ADB/UI 命令或修复。
- `monitor.py`：`doctor monitor` 只读观察器；读取 `workflows.monitor.Journal` 写入的 `data/logs/monitor/<operation_id>.jsonl`，按 operation ID 或 `--latest`（不区分 workflow）选择一次运行，汇总阶段、活跃节点/分支、在途 LLM、最近步骤、耗时分布、并行时间线与错误。统一归约输出八类字段：`health`、`activity`、`progress`、`workflow_summary`、`primary_issue`、`issues`、`basis`、`next_action`；四个工作流按 `SUMMARY_COUNTS` 白名单归约。`activity` 由 node/phase/step/action/llm 的成对事件归一，未闭合活动优先；清理的 `open_messages`、`filter_apply`、`seek_oldest`、`scan.screen`、`reserve`、`delete.start`、`delete.result`、`guard.stop` 作为单次点事件映射为 `step` 活动，重复出现的 `candidate` 不计入活动。清理诊断按有效 action 短哈希去重 `candidate`，并将候选分类、`delete.start`/`delete.result` 终态与 summary 中的 eligible/deleted/not_performed/unknown/scan_complete/audit_failed 计数交叉核对；身份不完整候选逐行计数，审计汇总不等于逐目标审计独立核验。文本按五段输出：健康、活动、进度、工作流摘要、首要问题/依据/下一步。保留最近步骤 `reason`/`count`、无 node 时阶段回退、耗时与原因分布；`--follow` 实时刷新、运行结束退出，`--stop-request` 只写停止哨兵。只读，不写业务库、不操作设备、不调用模型，输出不含正文/姓名/身份哈希/证据路径/本机路径/凭据。

跨工作流运行摘要与各工作流业务归约的统一方案见 `docs/工作流运行监控诊断实施方案.md`；阶段 A 通用合同、四工作流归约与 summaries 已实现并经离线合成回归，未做实机验收。观察器只读取脱敏 journal，不将归约结论当作设备事实或业务验收结果。
- `AGENTS.md`：本目录索引。
- `CLAUDE.md`：仅转引本文件。

## 入口与接口

```python
from doctor import DoctorSettings, run_checks, run_fixes, exit_code_for

report = run_checks(DoctorSettings(project_root=...))
fix_report = run_fixes(DoctorSettings(project_root=...))

from doctor import diagnose_runtime_fault
diagnosis = diagnose_runtime_fault(
    stage="read_conversation_list", reason="timeout",
    effect_may_have_occurred=False, attempts=0,
)
```

未读工作流只在明确的无副作用消息列表读取故障上使用该分类器，并最多重采一次前台/列表状态。运行期分类器不是 `doctor check` 或 `doctor fix` 的别名；不会调用现有 ADB server、数据库初始化或模板修复器。

CLI：

```bash
python -m cli doctor check
python -m cli doctor check --json
python -m cli doctor fix
python -m cli doctor adb --format json
python -m cli doctor check --workflow unread-messages [--profile PATH] --json
python -m cli doctor check --workflow unread-messages --no-probe-llm --json
python -m cli doctor check --probe-llm --json
python -m cli doctor fix --workflow unread-messages --json
python -m cli doctor monitor [--operation ID | --latest] [--follow] [--format text|json] [--summary] [--stop-request] [--steps N]
```

`doctor adb` 只复用共享只读检查并报告 `adb.binary`、`adb.server`、`adb.devices`；server 探测不启动服务，无设备/多设备/`unauthorized`/`offline` 均为失败。

`doctor check` 默认包含未读 HR 共享预检及 Node/promptfoo 可选状态；后两项缺失只报 `SKIP`。`--workflow unread-messages` 在 JSON 中标出目标工作流。未读预检直接调用 `llm.preflight.check_llm_preflight()`，从当前项目根目录读取 `.env`、画像和提示词；Pydantic 缺失时仍输出完整 doctor 报告及阻断原因。默认 IME 检查按 `ADB_KEYBOARD_PACKAGE` 核验唯一注册组件，不要求它成为用户默认输入法；显式组件仍按默认输入法比对。`doctor check --workflow unread-messages` 默认执行共享 `llm.preflight.probe_llm_connectivity` 合成探针，`--no-probe-llm` 显式关闭，`--probe-llm` 显式开启；未指定 workflow 的检查默认不探测。`run_doctor(probe_llm=None)` 按 workflow 默认，False/True 表示显式关闭/开启。`doctor fix` 默认不探测且拒绝开启探针。探针只发固定合成 payload，请求正文不含画像事实、聊天正文、联系人或凭据；默认超时取 15 秒和 `LLM_TIMEOUT_S` 的较小值，不修改全局设置、不重试、不使用备用模型兜底。失败摘要只含稳定错误码（例如 `llm_http_error`、`llm_timeout`、`llm_transport_error`、`llm_probe_invalid`），不返回响应正文。工作流集成方传入其 `.env` 对应的 `Settings`、画像路径、项目根和提示词目录调用同一函数，勿复制预检规则。`doctor fix --workflow unread-messages` 只创建缺失的 `.env`/空事实画像模板及提示词/评估目录，保留已有文件；不会执行常规数据库或 ADB 修复。`doctor check/fix --profile PATH`（2026-12-11）把自定义画像路径穿线到既有 `DoctorSettings.workflow_profile_path`，供共享预检与模板初始化使用；缺省仍为默认 `llm/profile/profile.local.json`。

## 约束

- `check` 只读：不创建文件、不启动 ADB server、不写设备。
- `fix` 只做本地初始化和 ADB server 启动；每步幂等，不删除已生成文件，不停止已有 server。
- 运行期分类器纯计算，只返回稳定分类和最多一个动作建议；实际只读状态重采由未读工作流按白名单显式调用。
- 已有数据库不覆盖、不清空、不自动迁移；schema 不兼容时停止并报告。
- 输出不得包含 `.env` 值、设备序列号或凭据。
- 默认冒烟导入仅检查当前分支存在的 `doctor`、`cli`、`device`；配置/数据库模块存在时由调用方追加。

## 验证方式

在仓库根目录运行：

```bash
python -m unittest discover -s tests -v
python -m cli doctor check --json
```

自动检查使用合成输入，不替代实机验证。

## 已知限制

2026-12-09 monitor 显示补齐：`build_report` 的 `recent_steps` 增加 `reason`/`count`，`current_stage` 在无 node 事件时回退到最近有意义事件（`scan.screen count=N`/`candidate`/`delete.start` 等），头部新增 `elapsed_ms`/`last_event_age_ms`，并新增 `reason_distribution`（按 `(event,status,reason)` 汇总候选事件，文本最多 6 行）。只读消费现有 `workflows.monitor` 字段，不改事件格式、`--follow` 间隔或退出条件（仍以 `run.end` 退出）；输出仍不含正文/姓名/路径。

2026-12-09 无窗口 adb：`checks.py` 的 `_execute` 统一为 adb 子进程增加 `creationflags=CREATE_NO_WINDOW`（仅 Windows，`_adb_subprocess_kwargs()` 提供），`doctor check`/`doctor adb` 的 adb 调用不再闪出控制台窗口；命令参数、超时、返回结果与退出码不变。`fixer.py` 的 `start-server` 自动修复仍直接调用 `_effective_runner`，未在本次允许范围内修改。

- `doctor check` 按当前工作目录加载 `.env`；配置解析错误只报告稳定错误信息，不回显值。
- 应用安装、USB 授权、IME 切换只能人工完成。
- 运行期分类器不自动修复配置/依赖、设备授权、IME、数据库/schema、身份或新鲜度问题，也不重放沟通、输入或发送。
- 合并后仍须复验；doctor 结果不替代阶段验收。

## 同步维护要求

新增、删除、改名或移动本目录文件时，同步更新本文件、根目录 `AGENTS.md` 和 `tests/AGENTS.md`；修改检查项或退出码规则时同步更新本文件与 skill 的 `references/doctor.md`。
