"""定义由 .env 提供、带默认值和校验的运行配置。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

from .env import ConfigError, read_env_file

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ENV_FILE = REPO_ROOT / ".env"

DEFAULTS: dict[str, str] = {
    "ADB_PATH": "adb",
    "BOSS_PACKAGE": "com.hpbr.bosszhipin",
    "ADB_KEYBOARD_PACKAGE": "com.android.adbkeyboard",
    "DB_PATH": "data/job_agent.sqlite3",
    "TRACE_LOG_DIR": "data/logs",
    "DEFAULT_TIMEOUT_S": "5",
    "LLM_BASE_URL": "",
    "LLM_MODEL": "",
    "LLM_FALLBACK_MODEL": "",
    "LLM_API_KEY": "",
    "LLM_TIMEOUT_S": "60",
    "LLM_GRADER_BASE_URL": "",
    "LLM_GRADER_MODEL": "",
    "LLM_GRADER_API_KEY": "",
    "BATCH_SIZE": "5",
    "DAILY_JOB_LIMIT": "10",
    "JOB_COOLDOWN_MINUTES": "30",
    "MESSAGE_CLEANUP_DAYS": "7",
    "VISUAL_REVIEW_MODE": "fallback",
}

# 未读工作流视觉审核策略：fallback 仅在结构结论不确定时调用模型，always 全量调用。
VISUAL_REVIEW_MODES = ("fallback", "always")


@dataclass(frozen=True)
class Settings:
    """保存一次运行使用的配置值；默认值与未配置时的原行为一致。"""

    adb_path: str = DEFAULTS["ADB_PATH"]
    boss_package: str = DEFAULTS["BOSS_PACKAGE"]
    adb_keyboard_package: str = DEFAULTS["ADB_KEYBOARD_PACKAGE"]
    db_path: str = DEFAULTS["DB_PATH"]
    trace_log_dir: str = DEFAULTS["TRACE_LOG_DIR"]
    default_timeout_s: float = float(DEFAULTS["DEFAULT_TIMEOUT_S"])
    llm_base_url: str = DEFAULTS["LLM_BASE_URL"]
    llm_model: str = DEFAULTS["LLM_MODEL"]
    llm_fallback_model: str = DEFAULTS["LLM_FALLBACK_MODEL"]
    llm_api_key: str = DEFAULTS["LLM_API_KEY"]
    llm_timeout_s: float = float(DEFAULTS["LLM_TIMEOUT_S"])
    batch_size: int = int(DEFAULTS["BATCH_SIZE"])
    daily_job_limit: int = int(DEFAULTS["DAILY_JOB_LIMIT"])
    job_cooldown_minutes: int = int(DEFAULTS["JOB_COOLDOWN_MINUTES"])
    message_cleanup_days: int = int(DEFAULTS["MESSAGE_CLEANUP_DAYS"])
    visual_review_mode: str = DEFAULTS["VISUAL_REVIEW_MODE"]
    llm_grader_base_url: str = DEFAULTS["LLM_GRADER_BASE_URL"]
    llm_grader_model: str = DEFAULTS["LLM_GRADER_MODEL"]
    llm_grader_api_key: str = DEFAULTS["LLM_GRADER_API_KEY"]

    def to_adb_config(self):
        """构造设备层使用的 ADB 配置，避免各处重复传路径。"""

        from actions.device.interface import AdbConfig

        return AdbConfig(adb_path=self.adb_path)


def _text(values: dict[str, str], key: str) -> str:
    """读取必填文本值；空字符串视为未配置并报错。"""

    value = values[key].strip()
    if not value:
        raise ConfigError(f"配置项 {key} 不能为空")
    return value


def _positive_float(values: dict[str, str], key: str) -> float:
    """读取正数配置值，拒绝非数字、零、负数和无穷值。"""

    raw = values[key].strip()
    try:
        value = float(raw)
    except ValueError as error:
        raise ConfigError(f"配置项 {key} 必须是数字") from error
    if not math.isfinite(value) or value <= 0:
        raise ConfigError(f"配置项 {key} 必须是正的有限数字")
    return value


def _positive_int(values: dict[str, str], key: str) -> int:
    """读取正整数工作流参数，不接受小数或布尔文本。"""

    raw = values[key].strip()
    try:
        value = int(raw)
    except ValueError as error:
        raise ConfigError(f"配置项 {key} 必须是正整数") from error
    if value <= 0 or str(value) != raw:
        raise ConfigError(f"配置项 {key} 必须是正整数")
    return value


def _choice(values: dict[str, str], key: str, allowed: tuple[str, ...]) -> str:
    """读取枚举配置值；不在允许集合内时报出可选值，避免拼写错误静默生效。"""

    raw = values[key].strip()
    if raw not in allowed:
        raise ConfigError(
            f"配置项 {key} 必须是 {' / '.join(allowed)} 之一，实际为 {raw!r}"
        )
    return raw


def load_settings(env_file: str | Path | None = None) -> Settings:
    """读取指定 .env（默认仓库根目录 .env）并返回校验后的配置。

    文件不存在时使用默认值；未知键、重复键、非法行和非法值都抛出 ConfigError，
    避免拼写错误静默生效。系统环境变量不参与读取。
    """

    path = DEFAULT_ENV_FILE if env_file is None else Path(env_file)
    values = dict(DEFAULTS)
    values.update(read_env_file(path))
    unknown = sorted(set(values) - set(DEFAULTS))
    if unknown:
        raise ConfigError("未知配置项: " + ", ".join(unknown))
    return Settings(
        adb_path=_text(values, "ADB_PATH"),
        boss_package=_text(values, "BOSS_PACKAGE"),
        adb_keyboard_package=_text(values, "ADB_KEYBOARD_PACKAGE"),
        db_path=_text(values, "DB_PATH"),
        trace_log_dir=_text(values, "TRACE_LOG_DIR"),
        default_timeout_s=_positive_float(values, "DEFAULT_TIMEOUT_S"),
        llm_base_url=values["LLM_BASE_URL"].strip(),
        llm_model=values["LLM_MODEL"].strip(),
        llm_fallback_model=values["LLM_FALLBACK_MODEL"].strip(),
        llm_api_key=values["LLM_API_KEY"].strip(),
        llm_timeout_s=_positive_float(values, "LLM_TIMEOUT_S"),
        llm_grader_base_url=values["LLM_GRADER_BASE_URL"].strip(),
        llm_grader_model=values["LLM_GRADER_MODEL"].strip(),
        llm_grader_api_key=values["LLM_GRADER_API_KEY"].strip(),
        batch_size=_positive_int(values, "BATCH_SIZE"),
        daily_job_limit=_positive_int(values, "DAILY_JOB_LIMIT"),
        job_cooldown_minutes=_positive_int(values, "JOB_COOLDOWN_MINUTES"),
        message_cleanup_days=_positive_int(values, "MESSAGE_CLEANUP_DAYS"),
        visual_review_mode=_choice(values, "VISUAL_REVIEW_MODE", VISUAL_REVIEW_MODES),
    )
