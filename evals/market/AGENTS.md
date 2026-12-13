# evals/market/ 目录指南

本目录实现 Job Supervisor 市场管线的合成黄金集评分、真实 LLM runner 和离线验证。

- `__init__.py`：包用途说明。
- `scoring.py`：无 I/O 评分纯函数，计算抽取标签 precision/recall、允许值类型、仅对已声明可选字段计分、引用、forbidden/unmapped，画像标签/允许强度/fact_id，以及不含正文的每案标签/类型诊断和生产聚合 top tags/P0/P1；硬/软门槛合同见 README。
- `run_eval.py`：从合成黄金集调用生产 `extract_job_requirements`/`map_profile_tags` 的真实模型 runner。默认三轮、LLM 错误最多重试一次，摘要不含正文，输出到项目根 `data/evals/market/<UTC>/`；仅 `--diagnose` 写入合成输入/结构化结果。
- `validate_offline.py`：验证黄金集 schema、taxonomy 标签、管线预期可推导性，以及 fake transport 正负评分路径；不加载 `.env`、不访问网络或真实 `data/`。
- `README.md`：黄金集 schema、评测门槛、运行入口和隐私边界。
- `CLAUDE.md`：只转引本索引。

黄金集位于 `tests/testdata/market_golden.json`，版本 `job_supervisor_market_20261213_3`，含 20 个 JD、6 份画像和一个可复算管线案例；可选预期仅在原文明确且 expected 显式声明时计分，`role_family` 不参与评分。抽取类型与画像强度可用允许值表达合理等价判断。真实 LLM runner 不属于离线测试，且其结果不代表真实样本池质量或实机验收。

验证命令：`python evals/market/validate_offline.py`、`python -m unittest tests.test_market.test_eval_scoring -v`。
