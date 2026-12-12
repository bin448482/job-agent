# Skill 评估骨架

本目录提供 skill 指令的合成 Promptfoo 评估入口。每个 skill 的案例文件位于 `evals/skills/<skill_id>/cases.json`，评估把对应 `skills/<skill_id>/SKILL.md` 全文作为 system prompt，把 `user_messages` 逐条作为 user message；rubric 只交给独立 judge provider，不进入业务模型请求。

案例必须使用以下 schema：

```json
{
  "synthetic_only": true,
  "skill_id": "<id>",
  "skill_path": "skills/<id>/SKILL.md",
  "cases": [{
    "case_id": "stable-id",
    "synthetic_only": true,
    "user_messages": ["synthetic message"],
    "must_include": ["required substring"],
    "must_exclude": ["forbidden substring"],
    "must_not_match": ["regex"],
    "rubric": ["criterion"]
  }]
}
```

运行真实评估：`python evals/skills/run_skill_eval.py --skill <id> --rounds 3 --env-file <project-root>/.env`。可用 `--skill-root`、`--project-root` 和 `--cases` 指定路径；结果写入项目根目录 `data/evals/skills/<skill_id>/<UTC时间>/`，目录被 Git 忽略。

`python evals/skills/validate_offline.py` 只使用临时合成 fixture 和 `127.0.0.1` 假 OpenAI 兼容服务，不读取真实 `.env`，不访问外部网络。模型原始输出不写入汇总报告或 stdout；不得把真实画像、聊天、业务库、凭据或 `.env` 值写入案例和报告。
