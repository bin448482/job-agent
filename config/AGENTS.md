# config/ 目录指南

`LLM_FALLBACK_MODEL` 默认为空，只用于未读工作流顶部三入口最终视觉确认失败后的那一次模型重试；不配置时仍使用 `LLM_MODEL`。配置只从本机 `.env` 加载。

## 目录职责

提供 `.env` 驱动的运行配置。只读取 `.env` 文件，不读取系统环境变量；不访问设备、数据库或网络。

## 当前结构

- `env.py`：解析 `.env` 文本（注释、空行、`export `、成对引号），重复键/非法行/非法键名报错。
- `settings.py`：`Settings` 配置对象、默认值 `DEFAULTS`、`load_settings()` 校验与 `to_adb_config()`。
- `__init__.py`：公共导出。
- `AGENTS.md`：本目录职责与索引。
- `CLAUDE.md`：仅通过 `@AGENTS.md` 引用本指南。

## 入口与接口

```python
from config import load_settings

settings = load_settings()              # 读取仓库根目录 .env；不存在时用默认值
settings = load_settings("other.env")   # 读取指定文件
device_config = settings.to_adb_config()
```

| 键 | 默认 | 用途 |
|---|---|---|
| `ADB_PATH` | `adb` | ADB 可执行文件命令名或路径 |
| `BOSS_PACKAGE` | `com.hpbr.bosszhipin` | BOSS 应用包名 |
| `ADB_KEYBOARD_PACKAGE` | `com.android.adbkeyboard` | ADBKeyBoard 输入法包名 |
| `DB_PATH` | `data/job_agent.sqlite3` | SQLite 路径 |
| `TRACE_LOG_DIR` | `data/logs` | trace 日志目录 |
| `DEFAULT_TIMEOUT_S` | `5` | 设备/诊断默认超时（秒） |
| `BATCH_SIZE` | `5` | BOSS 单批次目标沟通职位数 |
| `DAILY_JOB_LIMIT` | `10` | 本机自然日内成功完成职位额度 |
| `JOB_COOLDOWN_MINUTES` | `30` | 完成批次或有完成的时间预算停止后的冷却 |
| `MESSAGE_CLEANUP_DAYS` | `7` | 消息清理保留天数；正整数天，严格按 N 个 24 小时计算截止时间 |
| `VISUAL_REVIEW_MODE` | `fallback` | 未读工作流视觉审核策略：`fallback` 仅当结构结论未知/歧义时才调用模型，`always` 全量调用（回退用）；其他值在加载时报错 |
| `LLM_BASE_URL` / `LLM_MODEL` / `LLM_FALLBACK_MODEL` / `LLM_API_KEY` / `LLM_TIMEOUT_S` | 空 / 空 / 空 / 空 / `60` | 未读 HR 语义判断和视觉审核使用的 OpenAI 兼容接口；备用模型仅用于顶部入口最终确认的单次重试。新职位固定招呼不调用 LLM |
| `LLM_GRADER_BASE_URL` / `LLM_GRADER_MODEL` / `LLM_GRADER_API_KEY` | 空 | promptfoo 可选独立评分接口；未配置时由评估端回退到 `LLM_*` |

## 约束

- 未知键、空必填值、非正数或非数字超时都会抛出 `ConfigError`，避免拼写错误静默生效。
- 错误消息只包含键名和行号，不回显值或密钥。
- `.env.example` 提交到仓库，`.env` 由 `.gitignore` 忽略，禁止提交真实值。
- 配置对象是不可变 dataclass；需要不同配置时显式传入，不读取进程环境变量。

## 验证方式

在仓库根目录运行 `python -m unittest tests.test_config -v`。

## 同步维护要求

新增或删除配置键时，同步更新 `DEFAULTS`、`.env.example`、本文件和根目录 `AGENTS.md`；改变读取来源或优先级时先与用户确认。
