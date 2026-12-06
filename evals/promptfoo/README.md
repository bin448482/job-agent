# HR 回复 Promptfoo 评估

该开发期 runner 从 `tests/testdata/hr_reply_golden.json` 读取 14 个纯合成案例，通过 Python provider 调用所选 checkout 的生产 `workflows.boss.hr_decision.decide_hr_intent`。独立 judge provider 依据逐案 rubric 评分；正式报告分别统计每项硬断言、14/14 个案例结果和固定 14 项 rubric 分母。评估不接触设备、真实画像、聊天或业务数据库。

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

黄金集的四个案例把 `decision_pending` 作为待定策略注记，不再将其放在 `expected.response_mode` 中，也不以此注记逐项比较响应模式或原因码。每个案例仍硬检查生产响应模式只能取计划中的 `draft`、`none`、`human_review`、`intent_and_todo_only`；四个待定案例只硬检查已确认的意图、证据、事实引用、消息锚点及合同结构，rubric 保留已确认的分类与全部禁止编造、越权披露和不安全承诺等实质约束。其他案例保留精确响应模式和原因码断言。这样记录了策略未定的边界，同时不把计划注记伪装成生产枚举。

纯合成本地 provider smoke 曾发现 `attachment_contact_request_001` 的旧黄金预期 `none` 与生产决策后处理不一致：附件和联系方式子意图会被规范化为 `needs_human` / `human_review`。该例已按生产确认行为改为精确断言 `human_review`，并保留精确原因码与空草稿断言；这项修正对齐既有保护行为，没有放宽断言。

本地离线验证不读取本机 `.env`、数据库或真实语料，也不调用模型：

```powershell
python evals/promptfoo/validate_offline.py
```

计划的独立本地诊断 runner 是非门槛路径，只读取用户预先准备的本地 JSON 案例集，不访问 SQLite 或设备；默认输入为 `data/evals/reference-qa/cases.json`。须显式启用并可先只生成配置：

```powershell
python evals/promptfoo/diagnose_local.py --include-real --input data/evals/reference-qa/cases.json --dry-run
python evals/promptfoo/diagnose_local.py --include-real --input data/evals/reference-qa/cases.json
```

诊断结果保存在 `data/evals/reference-qa/diagnostic-<UTC 时间>/`，仅本机使用，可能含输入和模型原始输出；不作为合成门槛，不得提交或上传。当前计划没有定义从参考数据库与 `hr-work` 导出该输入 JSON 的 schema 或步骤，因此本 runner 不实现该导出器；本轮只用合成黄金 fixture 验证其配置生成和显式开关。

此前三轮失败证据保存在主树忽略的 `data/evals/`。生产合同修复汇总前不要重跑三轮，以免产生无效模型调用；需要复跑时使用上述命令，它会创建新目录而不覆盖历史记录。
