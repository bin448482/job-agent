# GitHub Actions 工作流索引

- `ci.yml`：每次 push、pull_request 及手动触发时运行 Ruff 基础检查与 skill 三副本只读一致性检查、密钥扫描，以及 Python 3.13 的 Windows/Ubuntu unittest。Lint job 在 Ubuntu 执行一次 Ruff，并追加只读 `python scripts/sync_skills.py --check`（仅标准库，比较 `skills/` 与 `.claude/skills/`、`.agents/skills/` 的文件列表与内容哈希，不写文件；有差异非零退出）。Secrets job 在 Ubuntu 上以官方 gitleaks-action 全历史扫描（`fetch-depth: 0`），配置为根目录 `.gitleaks.toml`（扩展默认规则，仅窄放行 `tests/`、`skills/` 及镜像目录中虚构值的合成业务键赋值 `conversation_key`/`target_key`/`dedupe_key`/`subject_key`，路径与行内容须同时命中）；个人账户无需 `GITLEAKS_LICENSE`，配置路径由 `GITLEAKS_CONFIG` 显式指向。Tests job 在双系统依次运行：根 `python -m unittest discover -s tests -v`（当前基线 1148 收集，缺本机回放语料 47 skip，本地与 CI 同一根入口）、纯合成加固层 `python -m unittest discover -s tests/test_hardening -v`（23 方法，根发现已覆盖，此步显式固化该层且不读 `data/`、`.env` 或网络）、以及三条不读 `.env`、不联网模型的离线校验（`evals/promptfoo/validate_offline.py`、`evals/market/validate_offline.py`、`evals/skills/validate_offline.py`）。`tests/test_test_discovery.py` 守卫要求含 `test_*.py` 的子目录具备 `__init__.py`，防止根 discovery 静默漏收。
- `AGENTS.md`：本目录职责、运行合同及维护要求。
- `CLAUDE.md`：仅引用本目录 AGENTS.md。

CI 从 `requirements-dev.txt` 安装依赖，Ruff 版本与根目录 `pyproject.toml` 一致；不加载本机 `.env`、真实画像、业务库或回放语料。测试使用既有合成夹具及临时库，缺语料或 catalog 不可用时沿用既有 skip，详细 unittest 输出显示原因和数量；skip 不算覆盖通过。CI 是确定性验收门禁的子集，包含 Ruff、skill 一致性、gitleaks、根 unittest、合成 hardening 层与三条离线合成黄金集校验（均不读 `.env`、不访问网络模型）；仍不运行本机 `replay_gate.py`、不读本机 `.env`/语料/画像/数据库，也不代表直连手机设备层测试；完整门禁见 [测试验收体系说明](../../docs/job-agent_测试验收体系_说明.md)。

本地验证命令与 CI 使用同一根测试入口：`python -m ruff check .`、`python scripts/sync_skills.py --check`、`python -m unittest discover -s tests -v`、`python -m unittest discover -s tests/test_hardening -v`、`python evals/promptfoo/validate_offline.py`、`python evals/market/validate_offline.py`、`python evals/skills/validate_offline.py`；密钥扫描本机复验（需自备 gitleaks 二进制）为 `gitleaks detect --source . --config .gitleaks.toml --redact`。本机回放仍运行 `python scripts/replay_gate.py`。

本阶段不执行全仓格式化或格式门禁。新增、删除或改名工作流时同步本索引、上层索引和根目录索引；修改触发条件、检查范围或测试命令时同步 README.md 与 `CONTRIBUTING.md`。云端实际执行结果须在推送后确认，不据本地验证宣称 Actions 已通过。
