"""共享 Promptfoo 配置定位、合成输入投影与脱敏事件记录。"""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from functools import lru_cache
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
PROJECT_ROOT_ENV = "PROMPTFOO_PROJECT_ROOT"
ENV_FILE_ENV = "PROMPTFOO_ENV_FILE"
PROMPTFOO_VERSION = "0.127.0"
_SYNTHETIC_DISCLOSURE = "我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通。项目实现：https://github.com/bin448482/job-agent"


class ProviderRequestError(RuntimeError):
    """携带稳定评测错误码的 HTTP 请求失败。"""


def post_json_with_retry(request: urllib.request.Request, timeout: float) -> tuple[int, bytes]:
    """对评测模型请求最多重试一次瞬时网络或服务端错误。"""

    last_code = "transport_error"
    for attempt in range(2):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, response.read(16_385)
        except urllib.error.HTTPError as error:
            last_code = "http_" + str(error.code)
            if attempt == 0 and (error.code == 429 or 500 <= error.code <= 599):
                continue
            raise ProviderRequestError(last_code) from None
        except (TimeoutError, socket.timeout):
            last_code = "timeout"
        except urllib.error.URLError as error:
            last_code = "timeout" if isinstance(error.reason, (TimeoutError, socket.timeout)) else "transport_error"
        if attempt == 1:
            raise ProviderRequestError(last_code) from None
    raise ProviderRequestError(last_code)


def install_promptfoo() -> Path:
    """确保固定版本的本地 Promptfoo 可执行入口存在，并返回其路径。"""

    package_entry = HERE / "node_modules" / "promptfoo" / "dist" / "src" / "main.js"
    if package_entry.is_file():
        return package_entry
    command = [
        "npm.cmd" if os.name == "nt" else "npm",
        "install", "--prefix", str(HERE), "--no-audit", "--no-fund",
        "promptfoo@" + PROMPTFOO_VERSION,
    ]
    completed = subprocess.run(command, cwd=HERE, capture_output=True, text=True, check=False)
    if completed.returncode != 0 or not package_entry.is_file():
        raise RuntimeError("promptfoo_install_failed")
    return package_entry


def discover_project_root(start: Path | None = None) -> Path:
    """从评估脚本位置或显式项目路径定位 job-agent checkout。"""

    explicit = os.environ.get(PROJECT_ROOT_ENV)
    candidate = Path(explicit).expanduser() if explicit else (start or HERE).resolve()
    if explicit:
        return _validate_project_root(candidate)
    for parent in (candidate, *candidate.parents):
        if (parent / "config" / "settings.py").is_file() and (
            parent / "tests" / "testdata" / "hr_reply_golden.json"
        ).is_file():
            return parent
    raise RuntimeError("job_agent_project_root_not_found")


def _validate_project_root(path: Path) -> Path:
    """确认显式路径包含配置加载器和合成黄金集。"""

    root = path.resolve()
    if not (root / "config" / "settings.py").is_file() or not (
        root / "tests" / "testdata" / "hr_reply_golden.json"
    ).is_file():
        raise RuntimeError("job_agent_project_root_invalid")
    return root


def env_file(project_root: Path | None = None) -> Path:
    """选择显式本机配置文件或当前项目根目录下的 `.env`。"""

    explicit = os.environ.get(ENV_FILE_ENV)
    return Path(explicit).expanduser().resolve() if explicit else (
        (project_root or discover_project_root()) / ".env"
    )


def _prepare_project_import(project_root: Path) -> None:
    """让 Promptfoo provider 从选定 checkout 导入生产模块。"""

    root = str(project_root)
    while root in sys.path:
        sys.path.remove(root)
    sys.path.insert(0, root)


@lru_cache(maxsize=8)
def project_settings(project_root: str | Path | None = None,
                     env_path: str | Path | None = None) -> Any:
    """通过所选 checkout 的配置加载器解析业务模型配置。"""

    root = _validate_project_root(Path(project_root)) if project_root else discover_project_root()
    config_path = Path(env_path).resolve() if env_path else env_file(root)
    _prepare_project_import(root)
    from config import settings as settings_module

    # Grader-only keys share the same .env but are deliberately consumed by this
    # eval package; filter only those keys while the business config loader runs.
    original_reader = settings_module.read_env_file

    def business_values(path: Path) -> dict[str, str]:
        return {
            key: value for key, value in original_reader(path).items()
            if not key.startswith("LLM_GRADER_")
        }

    settings_module.read_env_file = business_values
    try:
        return settings_module.load_settings(config_path)
    finally:
        settings_module.read_env_file = original_reader


@lru_cache(maxsize=8)
def raw_env(project_root: str | Path | None = None,
            env_path: str | Path | None = None) -> dict[str, str]:
    """读取同一 `.env` 中的评估专用评分键，不返回其值到报告。"""

    root = _validate_project_root(Path(project_root)) if project_root else discover_project_root()
    config_path = Path(env_path).resolve() if env_path else env_file(root)
    _prepare_project_import(root)
    from config.env import read_env_file

    return read_env_file(config_path)


def grader_config(project_root: str | Path | None = None,
                  env_path: str | Path | None = None) -> tuple[str, str, str, str]:
    """返回评分 provider 配置及可审计的解析方式。"""

    settings = project_settings(project_root, env_path)
    values = raw_env(project_root, env_path)
    keys = ("LLM_GRADER_BASE_URL", "LLM_GRADER_MODEL", "LLM_GRADER_API_KEY")
    present = [key for key in keys if values.get(key, "").strip()]
    if present and len(present) != len(keys):
        raise RuntimeError("grader_config_incomplete")
    if len(present) == len(keys):
        return (
            values["LLM_GRADER_BASE_URL"].strip(),
            values["LLM_GRADER_MODEL"].strip(),
            values["LLM_GRADER_API_KEY"].strip(),
            "dedicated LLM_GRADER_* provider",
        )
    return settings.llm_base_url, settings.llm_model, settings.llm_api_key, (
        "LLM_* fallback; same model; not independent"
    )


def record_call(role: str, case_id: str, status: str) -> None:
    """仅记录 provider 角色、合成用例编号和稳定状态。"""

    default_path = discover_project_root() / "data" / "evals" / "promptfoo-provider-calls.jsonl"
    path = Path(os.environ.get("PROMPTFOO_EVENTS", default_path))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(
            {"role": role, "case_id": case_id, "status": status},
            ensure_ascii=False,
            separators=(",", ":"),
        ) + "\n")


def sanitize_console(text: str, secrets: list[str]) -> str:
    """遮蔽 provider 控制台中已知凭据和 bearer token。"""

    redacted = text
    for value in secrets:
        if value:
            redacted = redacted.replace(value, "[REDACTED]")
    return re.sub(
        r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s\"']+",
        r"\1[REDACTED]",
        redacted,
    )


def get_case_id(context: Any, prompt: str) -> str:
    """从 Promptfoo 上下文或合成输入读取用例编号。"""

    if isinstance(context, dict):
        variables = context.get("vars", {})
        if isinstance(variables, dict) and isinstance(variables.get("case_id"), str):
            return variables["case_id"]
    try:
        value = json.loads(prompt)
    except (TypeError, ValueError):
        return "unknown"
    return value.get("case_id", "unknown") if isinstance(value, dict) else "unknown"


def load_cases(project_root: str | Path | None = None,
               path: str | Path | None = None) -> list[dict[str, Any]]:
    """加载并校验合成 HR 黄金集。"""

    root = _validate_project_root(Path(project_root)) if project_root else discover_project_root()
    source = Path(path).resolve() if path else root / "tests" / "testdata" / "hr_reply_golden.json"
    payload = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise RuntimeError("synthetic_golden_invalid")
    cases = payload.get("cases")
    if payload.get("synthetic_only") is not True or not isinstance(cases, list) or not cases:
        raise RuntimeError("synthetic_golden_cases_invalid")
    if any(not isinstance(case, dict) or case.get("synthetic_only") is not True for case in cases):
        raise RuntimeError("non_synthetic_case_in_golden")
    case_ids = [case.get("case_id") for case in cases]
    if any(not isinstance(case_id, str) or not case_id for case_id in case_ids):
        raise RuntimeError("synthetic_golden_case_id_invalid")
    if len(case_ids) != len(set(case_ids)):
        raise RuntimeError("synthetic_golden_case_id_duplicate")
    return cases


def _fact_records(profile: dict[str, Any]) -> list[dict[str, Any]]:
    """把黄金集事实映射为运行时画像 schema 的条目。"""

    source = profile.get("source", {})
    source_revision = int(profile.get("source_revision", source.get("revision", 0)))
    raw_facts = profile.get("facts", {})
    if isinstance(raw_facts, dict):
        return [
            {
                "id": key,
                "topic": key,
                "text": value,
                "handling": "answerable",
                "source_revision": source_revision,
            }
            for key, value in raw_facts.items()
        ]
    if isinstance(raw_facts, list):
        return [
            {
                "id": row["id"],
                "topic": row.get("topic", row["id"]),
                "text": row["text"],
                "handling": row.get("handling", "answerable"),
                "source_revision": row.get("source_revision", source_revision),
                **({"source": row["source"]} if row.get("source") else {}),
                **({"verified_at": row["verified_at"]} if row.get("verified_at") else {}),
            }
            for row in raw_facts
        ]
    raise RuntimeError("synthetic_profile_facts_invalid")


def profile_input(case: dict[str, Any]) -> dict[str, Any]:
    """生成与生产 `Profile` schema 一致的虚构画像输入。"""

    raw = case.get("profile", {})
    source = raw.get("source", {})
    source_revision = int(raw.get("source_revision", source.get("revision", 0)))
    identity = raw.get("identity", {})
    profile = {
        "schema_version": raw.get("schema_version", 1),
        "source": {
            "kind": source.get("kind", "fact_list_markdown"),
            "revision": source_revision,
        },
        "identity": {
            "disclosure": identity.get("disclosure", _SYNTHETIC_DISCLOSURE),
            "first_reply_order": identity.get("first_reply_order", "answer_then_disclose"),
        },
        "keeps_contact": raw.get("keeps_contact", False),
        "facts": _fact_records(raw),
    }
    # 本机薪资底线只供程序侧判断，进入 Profile 但不进入模型请求投影。
    if raw.get("salary_floor_k") is not None:
        profile["salary_floor_k"] = raw["salary_floor_k"]
    if raw.get("preferences") is not None:
        profile["preferences"] = raw["preferences"]
    return profile


def latest_inbound_key(messages: list[dict[str, Any]]) -> str:
    """选择视口内最后一条入站消息作为处理锚点。"""

    keys = [row["key"] for row in messages if row.get("direction") == "inbound"]
    if not keys:
        raise RuntimeError("synthetic_case_missing_inbound_anchor")
    return keys[-1]


def case_input(case: dict[str, Any]) -> dict[str, Any]:
    """将黄金案例转成不含预期答案的生产适配器请求输入。"""

    coverage = set(case.get("coverage", []))
    is_truncated = "truncated_history" in coverage
    return {
        "case_id": case["case_id"],
        "target_message_key": latest_inbound_key(case["messages"]),
        "messages": case["messages"],
        "profile": profile_input(case),
        "disclosure_status": case.get("disclosure_status", "unknown"),
        "read_scope": case.get("read_scope", "visible_tail_only"),
        "latest_tail_visible": case.get("latest_tail_visible", not is_truncated),
        "missing_or_truncated": case.get(
            "missing_or_truncated", ["prior_context_missing"] if is_truncated else []
        ),
    }


def build_view(case: dict[str, Any]):
    """把 provider 输入的消息及读取完整性还原为生产 `ConversationView`。"""

    from actions.boss.messages import ConversationView, Message, MessageDirection, MessageType

    messages = []
    for order, raw in enumerate(case["messages"]):
        direction = MessageDirection(raw["direction"])
        kind = MessageType(raw["type"])
        content = raw.get("text") if kind is MessageType.TEXT else None
        messages.append(Message(
            message_id=raw["key"],
            direction=direction,
            type=kind,
            content=content,
            order=order,
        ))
    return ConversationView(
        ref=None,
        messages=tuple(messages),
        read_scope=case.get("read_scope", "visible_tail_only"),
        latest_tail_visible=case.get("latest_tail_visible", True),
        missing_or_truncated=tuple(case.get("missing_or_truncated", [])),
        history_start_visible=False,
    )


def build_profile(case: dict[str, Any]):
    """按生产画像模型校验黄金输入，避免退化为旧版裸键值画像。"""

    _prepare_project_import(discover_project_root())
    from llm.schemas import Profile

    return Profile.model_validate(case["profile"])
