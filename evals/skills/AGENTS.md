# skills 评估目录索引

本目录保存 skill 指令的合成黄金集评估骨架。`resume-interview/`、`job-agent-quick-reference/` 与 `job-supervisor/` 各含 11 个案例。Job Supervisor 案例按 skill 当前说明校准缓存刷新、筛选参数、抽取失败分母/错误码及隐私措辞，逐案 rubric 应由对应 SKILL.md 推出。`run_skill_eval.py` 执行三轮无缓存、关闭 telemetry/sharing 的 Promptfoo 评估，按硬断言、rubric 最低通过数、三轮失败交集和 provider 基础设施状态判定门槛，并对基础设施错误轮次最多重试一次；显式 `--diagnose` 会把合成回答、rubric 理由及失败断言写入忽略目录；`skill_provider.py` 读取 skill 全文并调用项目 `.env` 的业务模型，发送 `User-Agent: job-agent/1.0`；`judge_provider.py` 复用 `evals/promptfoo/judge_provider.py`；两者经 `_support.py` 对超时、传输错误、429 和 5xx 最多重试一次，并只记录稳定错误码；`validate_offline.py` 逐个加载已提交案例，支持 `--skill <id>`，并用临时 fixture 和本地假服务验证 schema、请求投影与瞬时错误重试；`common.py` 负责案例和路径约束；`README.md` 记录门槛、schema、命令和隐私边界；`prompt.txt` 只投影 skill ID 与用户消息。

结果只能写入所选项目根目录被忽略的 `data/evals/skills/`，不得提交。`--diagnose` 将纯合成模型回答、rubric 理由和失败断言写入各次尝试的 `diagnostics.json`，只供本机分析；摘要与仓库评测记录不得包含回答或理由原文。基础设施失败不加入语义失败集合。评估不读取真实画像、聊天、业务库或设备；业务模型请求不含 `expected`、`rubric`、`case_id` 等案例元数据。
