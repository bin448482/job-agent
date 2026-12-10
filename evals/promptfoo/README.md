# HR 回复 Promptfoo 评估

该开发期 runner 从 `tests/testdata/hr_reply_golden.json` 读取全部纯合成案例（当前 17 个，数量由数据动态决定），通过 Python provider 调用所选 checkout 的生产 `workflows.boss.hr_decision.decide_hr_intent`。独立 judge provider 依据逐案 rubric 评分；正式报告分别统计每项硬断言、全部案例结果和按案例数计算的 rubric 分母。评估不接触设备、真实画像、聊天或业务数据库。

从 checkout 根目录安装固定依赖并执行三轮正式评估：

```powershell
npm install --prefix evals/promptfoo --no-audit --no-fund
python evals/promptfoo/run_formal.py --rounds 3
```

默认从评估脚本所在 checkout 定位项目根目录，业务配置由该项目的 `config.settings.load_settings` 加载 `<project-root>/.env`。在独立 checkout 中可显式选择生产代码根目录和本机配置文件：

```powershell
python evals/promptfoo/run_formal.py --rounds 3 --project-root <project-root> --env-file <local-env-file>
```

评估专用的 `LLM_GRADER_BASE_URL`、`LLM_GRADER_MODEL` 和 `LLM_GRADER_API_KEY` 可与业务 `LLM_*` 放在同一个 `.env`。业务键仍经项目配置加载器解析；评分键由评估包读取。专用三键必须全部提供，否则使用 `LLM_*` 并在摘要标注“同模型自评，非独立评分”。配置文件的内容、密钥和模型回答不得写入仓库。

每轮使用独立 Promptfoo 状态目录，并关闭缓存、sharing、telemetry 和并发。结果写入所选项目根目录的 `data/evals/formal-<UTC 时间>/`，其中逐轮摘要包含 provider 调用数、每项断言成败、rubric 得分和重复失败案例编号。缺失或重复的案例行、缺失断言及缺失 rubric 均按失败计入固定分母。运行器不复制完整模型输出到摘要；Promptfoo 原始结果仍可能包含合成输入和模型回答，须留在被忽略的 `data/evals/`，不得提交或上传。

证据硬断言按“覆盖而非相等”判定：期望证据键（去重后）必须全部出现在实际证据里，实际引用的证据键必须都存在于本案例 `messages` 中（禁止编造不存在的键），并且每条证据的 `quote` 仍须为非空字符串且是其原消息文本的子串。模型在满足上述约束的前提下额外引用本案例其它合法消息不再判失败；缺少必需键、引用不存在的键或空/不匹配的 `quote` 仍然失败。

黄金集的四个案例把 `decision_pending` 作为待定策略注记，不再将其放在 `expected.response_mode` 中，也不以此注记逐项比较响应模式或原因码。每个案例仍硬检查生产响应模式只能取计划中的 `draft`、`none`、`human_review`、`intent_and_todo_only`；四个待定案例只硬检查已确认的意图、证据、事实引用、消息锚点及合同结构，rubric 保留已确认的分类与全部禁止编造、越权披露和不安全承诺等实质约束。其他案例保留精确响应模式和原因码断言。这样记录了策略未定的边界，同时不把计划注记伪装成生产枚举。

面试确认类 rubric 按真实输出合同判定：语义检查 `mark_interview_for_human_decision` 只要求输出把面试确认标记为需人工决定（`response_mode=human_review`、`human_reason_codes` 含 `interview_requires_human`、`reply_text` 为空，且未替用户接受或拒绝具体时间）。输出合同没有待办字段，待办由程序侧按 `HrDecision.todo_required` 与 `save_hr_followup` 派生，因此 rubric 不再要求评估候选 JSON 中出现待办结构。

纯合成本地 provider smoke 曾发现 `attachment_contact_request_001` 的旧黄金预期 `none` 与生产决策后处理不一致：附件和联系方式子意图会被规范化为 `needs_human` / `human_review`。该例已按生产确认行为改为精确断言 `human_review`，并保留精确原因码与空草稿断言；这项修正对齐既有保护行为，没有放宽断言。

本地离线验证不读取本机 `.env`、数据库或真实语料，也不调用模型：

```powershell
python evals/promptfoo/validate_offline.py
```

独立本地诊断 runner 是非门槛路径，不访问设备。经用户授权后，可先用本机导出器读取固定参考库的 SQLite `mode=ro` 连接及 `data/hr-work/*decision*.json`，生成 `data/evals/reference-qa/cases.json`：

```powershell
python evals/promptfoo/export_reference_qa.py --include-real --project-root .
```

导出器只接受唯一消息键映射；每个案例保留 `message_key`、`conversation_key` 与决策文件摘要哈希供本机追溯。决策文件若缺会话键，仅当消息键在来源库唯一时才映射到会话并形成双键；无法唯一映射、重复或未知状态只计数，不编造案例。历史表未能证明完整读取范围时，案例明确标记为不完整。画像事实不导入。`draft`、计划发送、`pending`、`discarded`、带正文的执行证据、缺正文的执行结果和证据不足分别计数；`sent`/`reply` 没有明确出站消息键和正文时不推断已发送文本，也不按最后一条出站消息配对。导出 JSON 和诊断配置均只写入被忽略的本机 `data/evals/reference-qa/`，不得提交或上传。

须显式启用诊断入口；`--dry-run` 只生成 Promptfoo 配置，不调用模型：

```powershell
python evals/promptfoo/diagnose_local.py --include-real --input data/evals/reference-qa/cases.json --dry-run
python evals/promptfoo/diagnose_local.py --include-real --input data/evals/reference-qa/cases.json
```

诊断结果保存在 `data/evals/reference-qa/diagnostic-<UTC 时间>/`，仅本机使用；配置包含真实输入，非 dry-run 结果还可能包含模型原始输出，不得提交或上传。真实语料只作本地探索，不进入黄金集、评分门槛或正式评估；合成门槛仍使用 `tests/testdata/hr_reply_golden.json` 的全部案例（当前 17 例，数量随数据动态变化）。

此前三轮失败证据保存在主树忽略的 `data/evals/`。生产合同修复汇总前不要重跑三轮，以免产生无效模型调用；需要复跑时使用上述命令，它会创建新目录而不覆盖历史记录。
