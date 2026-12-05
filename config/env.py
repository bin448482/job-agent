"""解析仓库根目录 .env 文件，只读取文件内容，不读取系统环境变量。"""

from __future__ import annotations

import re
from pathlib import Path


class ConfigError(Exception):
    """表示 .env 内容或配置值无法使用；消息中只含键名和行号，不回显值。"""


_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def parse_env(text: str, *, source: str = ".env") -> dict[str, str]:
    """把 .env 文本解析为键值对。

    支持空行、`#` 注释、可选 `export ` 前缀和成对引号；不支持多行值和转义，
    遇到重复键、非法键名或缺少 `=` 的行直接报错，避免拼写错误被静默忽略。
    """

    values: dict[str, str] = {}
    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        if "=" not in line:
            raise ConfigError(f"{source}:{line_number}: 需要 KEY=VALUE 形式")
        key, value = line.split("=", 1)
        key = key.strip()
        if not _KEY.match(key):
            raise ConfigError(f"{source}:{line_number}: 键名不合法")
        if key in values:
            raise ConfigError(f"{source}:{line_number}: 重复的键 {key}")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        values[key] = value
    return values


def read_env_file(path: Path) -> dict[str, str]:
    """读取 .env 文件；文件不存在时返回空映射，其他读取错误原样抛出。"""

    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    return parse_env(text, source=str(path))
