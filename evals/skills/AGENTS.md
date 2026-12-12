# skills 评估目录索引

本目录保存 skill 指令的合成黄金集评估骨架，不包含具体 skill 案例。`run_skill_eval.py` 生成关闭缓存、telemetry、sharing 且串行执行的 Promptfoo 配置；`skill_provider.py` 读取 skill 全文并调用项目 `.env` 的业务模型；`judge_provider.py` 复用 `evals/promptfoo/judge_provider.py`；`validate_offline.py` 用临时 fixture 和本地假服务验证 schema 与请求投影；`common.py` 负责案例和路径约束；`README.md` 记录 schema、命令和隐私边界；`prompt.txt` 只投影 skill ID 与用户消息。

结果只能写入所选项目根目录被忽略的 `data/evals/skills/`，不得提交。评估不读取真实画像、聊天、业务库或设备；业务模型请求不含 `expected`、`rubric`、`case_id` 等案例元数据。
