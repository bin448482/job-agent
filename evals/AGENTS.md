# evals 目录索引

本目录保存开发期模型评估工具；正式评估仅用合成数据，结果和运行状态写入所选项目根目录下被忽略的 `data/evals/`，不进入运行时工作流。

- `promptfoo/`：基于 `tests/testdata/hr_reply_golden.json` 的 HR 决策正式评估（案例数从黄金集动态读取，当前 17 例），调用生产 `decide_hr_intent`，并使用独立 rubric provider；另含显式启用的本机历史语料导出器和非门槛诊断 runner。
- `AGENTS.md`：目录职责、隐私边界和结果路径说明。
- `CLAUDE.md`：只转引本目录指南。

正式评估默认从当前 checkout 定位项目根目录，也可通过命令参数显式选项目根目录与本机 `.env`。正式 runner 只读取合成黄金集；诊断 runner 只在显式启用时读取指定本地 JSON，不查询数据库或设备。评估输出必须留在被忽略的 `data/evals/`，不得提交或上传。新增评估目录时同步更新本索引。
