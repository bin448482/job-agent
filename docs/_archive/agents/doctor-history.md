# doctor/AGENTS.md 历史原文

来源：`doctor/AGENTS.md`。以下为正文精简时被删除或替换区间的逐字原文（含原空行及旧合同），按原行号顺序保存；章节整体重整时包含旧索引/模板。现行规则以来源正文为准，旧记录不构成执行授权或当前验收结论。

## 来源行 2–3：# doctor/ 模块指南


2026-12-11 已删除运行观察器；本模块继续提供环境检查、修复及 ADB/数据库/工作流诊断。

## 来源行 54–54：## 入口与接口

`doctor check` 默认包含未读 HR 共享预检及 Node/promptfoo 可选状态；后两项缺失只报 `SKIP`。`--workflow unread-messages` 在 JSON 中标出目标工作流。未读预检直接调用 `llm.preflight.check_llm_preflight()`，从当前项目根目录读取 `.env`、画像和提示词；Pydantic 缺失时仍输出完整 doctor 报告及阻断原因。默认 IME 检查按 `ADB_KEYBOARD_PACKAGE` 核验唯一注册组件，不要求它成为用户默认输入法；显式组件仍按默认输入法比对。`doctor check --workflow unread-messages` 默认执行共享 `llm.preflight.probe_llm_connectivity` 合成探针，`--no-probe-llm` 显式关闭，`--probe-llm` 显式开启；未指定 workflow 的检查默认不探测。`run_doctor(probe_llm=None)` 按 workflow 默认，False/True 表示显式关闭/开启。`doctor fix` 默认不探测且拒绝开启探针。探针只发固定合成 payload，请求正文不含画像事实、聊天正文、联系人或凭据；默认超时取 15 秒和 `LLM_TIMEOUT_S` 的较小值，不修改全局设置、不重试、不使用备用模型兜底。失败摘要只含稳定错误码（例如 `llm_http_error`、`llm_timeout`、`llm_transport_error`、`llm_probe_invalid`），不返回响应正文。工作流集成方传入其 `.env` 对应的 `Settings`、画像路径、项目根和提示词目录调用同一函数，勿复制预检规则。`doctor fix --workflow unread-messages` 只创建缺失的 `.env`/空事实画像模板及提示词/评估目录，保留已有文件；不会执行常规数据库或 ADB 修复。`doctor check/fix --profile PATH`（2026-12-11）把自定义画像路径穿线到既有 `DoctorSettings.workflow_profile_path`，供共享预检与模板初始化使用；缺省仍为默认 `llm/profile/profile.local.json`。

## 来源行 63–63：## 约束

- 默认冒烟导入仅检查当前分支存在的 `doctor`、`cli`、`device`；配置/数据库模块存在时由调用方追加。

## 来源行 79–79：## 已知限制

2026-12-09 无窗口 adb：`checks.py` 的 `_execute` 统一为 adb 子进程增加 `creationflags=CREATE_NO_WINDOW`（仅 Windows，`_adb_subprocess_kwargs()` 提供），`doctor check`/`doctor adb` 的 adb 调用不再闪出控制台窗口；命令参数、超时、返回结果与退出码不变。`fixer.py` 的 `start-server` 自动修复仍直接调用 `_effective_runner`，未在本次允许范围内修改。
