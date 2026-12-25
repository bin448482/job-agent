# 贡献指南

感谢参与 job-agent。提交前请先读完本指南的本地检查与脱敏规范两节；
项目级规则与隐私要求以根目录 `AGENTS.md` 第六节为准，本指南从开源贡献者
的角度复述可执行部分，不替代该节。

## 本地开发与检查

需要 Python 3.13 与 Android SDK Platform-Tools（`adb`）。在仓库根目录：

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
Copy-Item .env.example .env
```

改完代码、提交前运行（与 CI 相同口径）：

```powershell
python -m ruff check .
python scripts/sync_skills.py --check
python -m unittest discover -s tests -v
python -m unittest discover -s tests/test_hardening -v
python evals/promptfoo/validate_offline.py
python evals/market/validate_offline.py
python evals/skills/validate_offline.py
```

- `ruff` 版本由 `pyproject.toml` 锁定为 `0.17.7`，必须使用项目 `.venv`
  里的解释器运行；全局 Python 自带的其它版本会因版本不匹配直接报错。
- CI（`.github/workflows/ci.yml`）在每次 push 和 pull request 时运行三组
  job 检查：Ruff 与只读 skill 一致性校验（Ubuntu，追加
  `python scripts/sync_skills.py --check`）、密钥扫描（gitleaks，见下）、
  unit test（Ubuntu 与 Windows 双系统，包含根 discovery、纯合成 hardening
  层 `tests/test_hardening`、以及三条不读 `.env`、不联网模型的离线校验：
  `evals/promptfoo/validate_offline.py`、`evals/market/validate_offline.py`、
  `evals/skills/validate_offline.py`）。根 discovery 已覆盖工作流、数据库、
  boss 消息与 CLI 等全部测试目录，无需另跑专项；缺语料的用例在 CI 中 skip，
  skip 不算覆盖通过；CI 不运行 `replay_gate.py`，也不能替代本机完整回放与
  直连手机设备层。
- 本机若有真实取证语料，可另行运行 `python scripts/replay_gate.py`
  做离线回放回归；它不进 CI。确定性验收以合同测试、回放与离线黄金集为准；真实 BOSS 手机运行只作现场观察，不冒称为“真机通过”，CI 不读 `.env`、真实画像或数据库。

## 脱敏规范

本项目是公开仓库，任何进入 Git 的内容都会公开。以下要求同样适用于
提交、pull request、Issue 正文与附件、截图、日志片段和示例数据。

**禁止提交的内容**

- 真实个人信息：真实姓名、手机号、微信号、邮箱、身份证号、银行卡号、
  住址、薪资数字；
- 真实业务内容：真实 HR 聊天正文、真实问答、真实简历、真实公司内部
  信息、真实截图与录音；
- 凭据与本机数据：`.env`、API key、token、cookie、私钥、数据库连接串，
  以及 `data/` 目录下的数据库、日志、验收证据、真实问答语料；
- 真实个人资料派生的事实清单或提示词注入样例。

提交前按根 `AGENTS.md` 第 6.2 节自查：`git status --short`、
`git diff --cached --name-only` 及暂存正文检查，重点搜索手机号、邮箱、
`api_key`、`token`、`secret`、`password`、`Authorization` 等模式；
`llm/profile/*.local.json`、`llm/profile/private/`、`data/` 应始终处于
忽略状态（`git check-ignore -v` 可验证）。

**示例一律虚构**

- 姓名、公司、项目、联系方式、数值和日期只能使用虚构值，例如
  `示例候选人`、`示例科技有限公司`、`138****0000`、
  `example@example.com`；长期合成黄金数据只允许放在
  `tests/testdata/`，且必须纯虚构，不含真实聊天或个人资料。
- 测试与技能文档中会出现 `conversation_key`、`target_key` 等合成业务键
  示例（会话标识哈希或固定短值，如 `0123456789abcdef`）。它们不是凭据；
  根目录 `.gitleaks.toml` 只对这几个键名的虚构值赋值做窄放行，真实
  凭据赋值仍会被 CI 的 gitleaks 扫描拦截。不要把真实密钥改名为这些键
  以绕过扫描。

**截图、日志与附件脱敏**

- 截图贴到 Issue/PR 前先打码：头像、姓名、手机号、微信号、公司全称、
  聊天正文、通知或弹窗中的身份信息都不保留原样。
- 日志与报错只摘录脱敏字段（状态码、错误码、计数、阶段名），不粘贴
  聊天正文、画像内容、绝对路径中的用户名或任何凭据。项目 trace 与 CLI
  输出本身只记录脱敏结论，报错引用时保持这一口径。
- 本机真实取证素材只存 Git 忽略的 `data/acceptance/`，不要把路径外露
  到公开 Issue 中当作可访问附件。

**发现疑似泄漏时**

1. 立即停止提交或推送，不要在 Issue/PR 里粘贴具体敏感值；
2. 向维护者报告文件路径与风险类型，由维护者决定清理、移出暂存区或
   轮换已泄漏的密钥（已进入历史的凭据必须轮换，改写历史由维护者协调）；
3. 处理完成后重新执行上述自查再继续。

CI 的密钥扫描通过只能说明未命中已知凭据模式，不替代上述人工检查。
