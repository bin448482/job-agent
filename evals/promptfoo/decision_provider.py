"""Promptfoo provider：把合成会话交给生产 HR 决策适配器。"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict
from pathlib import Path
from pydantic import ValidationError

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from _support import (
    build_profile,
    build_view,
    discover_project_root,
    get_case_id,
    project_settings,
    record_call,
)

root = str(discover_project_root())
while root in sys.path:
    sys.path.remove(root)
sys.path.insert(0, root)


def call_api(prompt, options, context):
    """构造纯合成聊天视口并调用主树 `decide_hr_intent`，对瞬时传输错误最多重试一次。"""

    case_id = get_case_id(context, prompt)
    try:
        from llm.client import _urllib_transport
        from llm.schemas import HrDecisionOutput
        from workflows.boss.hr_decision import decide_hr_intent

        case = json.loads(prompt)
        validation_fields: list[str] = []

        def diagnostic_transport(url, headers, body, timeout_s):
            """捕获模型响应于内存中诊断枚举字段，绝不写出原始值。"""

            status, raw = _urllib_transport(url, headers, body, timeout_s)
            try:
                envelope = json.loads(raw.decode("utf-8"))
                candidate = json.loads(envelope["choices"][0]["message"]["content"])
                HrDecisionOutput.model_validate(candidate)
            except ValidationError as error:
                validation_fields.extend(sorted({str(part) for issue in error.errors() for part in issue.get("loc", ())}))
            except (KeyError, IndexError, TypeError, UnicodeDecodeError, ValueError):
                pass
            return status, raw

        view = build_view(case)
        profile = build_profile(case)
        settings = project_settings()
        result = None
        for attempt in range(2):
            result = decide_hr_intent(
                view,
                profile,
                settings,
                disclosure_status=case.get("disclosure_status", "unknown"),
                target_message_key=case["target_message_key"],
                transport=diagnostic_transport,
            )
            if result.valid or result.error_code != "llm_transport_error":
                break
        if not result.valid:
            status = "adapter_" + str(result.error_code or "invalid")
            if result.error_code == "model_enum_invalid" and validation_fields:
                status += "_fields_" + "-".join(validation_fields)
            record_call("decision_provider", case_id, status)
            output = {"error_code": result.error_code or "adapter_invalid"}
        else:
            record_call("decision_provider", case_id, "ok")
            output = asdict(result.decision)
        return {"output": json.dumps(output, ensure_ascii=False, separators=(",", ":"))}
    except Exception as error:
        record_call("decision_provider", case_id, "exception_" + type(error).__name__)
        raise RuntimeError("decision_provider_failed:" + type(error).__name__) from None
