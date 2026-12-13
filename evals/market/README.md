# Job Supervisor 市场管线评测

`tests/testdata/market_golden.json` 是仅含虚构数据的长期黄金集：20 条职位需求抽取案例、6 份画像标签映射案例，以及使用全体抽取案例和 `profile-01` 的确定性管线案例。标签必须来自 `llm/skill_taxonomy.json` 的 v0 词表；引用必须是 JD 原文片段，画像映射必须引用当前案例已有的 `fact_id`。

## 评分与门槛

抽取评分包含标签 precision/recall/F1、must/nice 类型准确率、声明的可选字段准确率、原文引用合法率、forbidden 标签违规数和 unmapped precision/recall。画像评分包含标签 precision/recall/F1、strength 准确率、fact_id 覆盖和合法率。管线评分调用生产 `aggregate_tags`、`cooccurrence`、`gap_matrix`，比较 top tags、P0 与 P1。

硬门槛：模型结构符合生产 schema、JD 引用合法率 100%、fact_id 合法率 100%、forbidden 标签违规为 0。软门槛：抽取 precision/recall ≥ 0.80、must/nice ≥ 0.85、可选字段 ≥ 0.80、unmapped precision/recall ≥ 0.70；画像 precision/recall、strength 与 P0/P1 F1 均 ≥ 0.80。三轮中至少两轮同时通过所有门槛。语义失败退出码为 1，持续 `llm_*` 基础设施错误退出码为 2，通过为 0；基础设施错误不伪装成语义失败。

## 命令

离线校验不读配置文件、不联网、不写 `data/`：

```text
python evals/market/validate_offline.py
python -m unittest tests.test_market.test_eval_scoring -v
```

真实 LLM 评测由协调端在合并后执行，默认三轮：

```text
python evals/market/run_eval.py --project-root <project-root> --env-file <project-root>/.env --rounds 3
```

只在需要检查合成请求/结构化输出时加 `--diagnose`。摘要和 stdout 只包含案例 ID、指标、状态及稳定错误码；诊断文件仅包含合成输入与模型结构化输出。结果写入被忽略的 `data/evals/market/<UTC>/`。

黄金集、离线测试和真实 LLM 评测均不读取真实画像、真实 JD、聊天或业务库，也不访问设备。评测结果只衡量当前合成样例和模型输出，不代表真实样本池质量、业务流程或实机验收。
