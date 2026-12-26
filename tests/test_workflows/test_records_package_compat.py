"""验证 workflows.records 拆分为包后的兼容 facade、引用符号与无重复实现。"""

from __future__ import annotations

import ast
import importlib
import unittest
from pathlib import Path

import workflows
import workflows.records as records

# 仓库内通过 `from workflows.records import ...` 或 `records.<name>` 引用的可调用符号。
REFERENCED_CALLABLES = (
    "GraphActionHold",
    "GraphActionLease",
    "RecordError",
    "VerifiedOutbound",
    "_identity_payload",
    "_listing_alias_key",
    "_same_verified_outbound",
    "acquire_device_hold",
    "acquire_graph_action_hold",
    "boss_conversation_key",
    "capture_conversation_key",
    "commit_hr_capture",
    "completed_at_local_day",
    "confirm_hr_followup_reply_not_sent",
    "confirm_hr_followup_reply_sent",
    "conversation_already_answered",
    "conversation_last_message_answered",
    "converge_unknown_conversation_start",
    "conversation_start_recovery_status",
    "cooldown_remaining_seconds",
    "create_decision",
    "create_hr_operation",
    "create_operation",
    "ensure_root_operation",
    "finalize_operation",
    "finish_decision",
    "finish_unread_discovery",
    "graph_action_counts",
    "graph_action_frame_reference",
    "hr_evidence",
    "hr_reply_state",
    "job_decision_state",
    "known_auto_draft_hashes",
    "latest_graph_action_states",
    "latest_hr_reply",
    "latest_outbound_for_message",
    "latest_root_graph_action",
    "latest_unread_checkpoint",
    "latest_unread_checkpoint_any",
    "load_hr_capture",
    "load_hr_decision_material",
    "mark_followup_superseded",
    "mark_graph_action_inflight",
    "pending_hr_followup_count",
    "pending_operation_ids",
    "previous_hr_decision",
    "reconcile_hr_reply_unknown",
    "reconcile_pending_followups_after_outbound",
    "reconcile_unknown_unread_action",
    "reconcile_unknown_unread_reply_send",
    "reconcile_unknown_unread_resume",
    "record_graph_action_result",
    "record_hr_followup_reply_result",
    "record_hr_followup_verification",
    "record_hr_reply_result",
    "record_message_cleanup_result",
    "register_boss_hr",
    "require_hr_capture_schema",
    "reserve_graph_action",
    "reserve_hr_followup_reply",
    "reserve_hr_reply",
    "reserve_message_cleanup",
    "resolve_hr_followup",
    "resolve_unknown_followup",
    "resolve_unread_checkpoint",
    "save_conversation_start",
    "save_hr_capture",
    "save_hr_decision",
    "save_hr_followup",
    "save_job_detail",
    "save_job_discovery",
    "save_rejected_delete",
    "save_sent_greeting",
    "save_unknown_action_followup",
    "save_unread_checkpoint",
    "save_unread_observation",
    "save_visual_review",
    "unknown_conversation_start_decisions",
    "unknown_reply_send_reply_text",
    "unresolved_job_decisions",
    "unresolved_unread_discoveries",
)
REFERENCED_VALUES = (
    "GRAPH_ACTION_DECISION",
    "JOB_MATCH_SKIP_REASON",
    "HR_WORKFLOW_ID",
    "REJECTED_DELETE_DECISION",
    "UNREAD_TOP_ENTRY_ACTION_TYPES",
    "WORKFLOW_ID",
)


def _top_level_names(path: Path) -> set[str]:
    """收集子模块顶层定义的函数、类与常量名，用于检查兼容 re-export 与重复定义。"""

    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    names.add(target.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


class RecordsPackageCompatTests(unittest.TestCase):
    """确认拆包后的兼容入口与子模块结构保持仓库原有引用合同。"""

    def test_facade_is_package_and_legacy_module_removed(self) -> None:
        """workflows.records 应为包 facade，且仓库中不再存在旧单体文件。"""

        self.assertTrue(hasattr(records, "__path__"))
        self.assertEqual(Path(records.__file__).name, "__init__.py")
        legacy_module = Path(workflows.__file__).resolve().parent / "records.py"
        self.assertFalse(legacy_module.exists())
        self.assertIs(importlib.import_module("workflows.records"), records)

    def test_referenced_symbols_exist_and_remain_callable(self) -> None:
        """仓库内被引用或 patch 的原符号仍可从兼容入口访问且可调用性不变。"""

        for name in REFERENCED_VALUES:
            self.assertTrue(hasattr(records, name), name)
        for name in REFERENCED_CALLABLES:
            self.assertTrue(callable(getattr(records, name, None)), name)

    def test_submodule_symbols_are_re_exported_without_duplicates(self) -> None:
        """每个子模块顶层符号都由 facade 原样导出，且不存在跨模块重复定义。"""

        package_dir = Path(records.__file__).resolve().parent
        module_paths = [
            path for path in sorted(package_dir.glob("*.py"))
            if path.name != "__init__.py"
        ]
        self.assertTrue(module_paths)
        owners: dict[str, str] = {}
        for path in module_paths:
            module = importlib.import_module(f"workflows.records.{path.stem}")
            for name in _top_level_names(path):
                self.assertNotIn(
                    name, owners, f"{name} 同时在 {owners.get(name)} 与 {path.name} 定义"
                )
                owners[name] = path.name
                self.assertIs(getattr(records, name), getattr(module, name), name)
