"""验证未读动作与消息清理大文件拆分后兼容入口、纯 helper 与无重复定义。"""

from __future__ import annotations

import ast
import hashlib
import json
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from actions.boss.messages import ConversationKind, ConversationRef, ConversationSummary
from workflows.boss import message_cleanup, message_cleanup_helpers
from workflows.boss.unread import nodes_actions, nodes_actions_helpers

# 清理大文件移入内部模块的全部 helper/常量/数据模型；原模块仅重新导出。
MOVED_CLEANUP_SYMBOLS = (
    "SHANGHAI",
    "STATUSES",
    "ConversationTime",
    "_BUDGET_TIMEOUT_TOLERANCE_S",
    "_CONTINUITY_SWIPE_FRACTION",
    "_DATE_RE",
    "_EXACT_TIME_RE",
    "_MONTH_DAY_RE",
    "_RELATIVE_TIME_RE",
    "_SEEK_OLDEST_SWIPES_PER_BATCH",
    "_STATUS_RANK",
    "_DeleteState",
    "_ScanState",
    "_WEEKDAYS",
    "_WEEKDAY_RE",
    "_after_view",
    "_classify_delete_candidate",
    "_consume_confirmed",
    "_consume_page",
    "_day_end",
    "_delete_failure",
    "_delete_final_status",
    "_delete_result",
    "_evidence_run_id",
    "_failure",
    "_filter_state_reason",
    "_freeze_identity",
    "_is_budget_timeout",
    "_is_messages_page",
    "_merge_status",
    "_normalized_field",
    "_observe_filter",
    "_record_outcome",
    "_reference_identity",
    "_relative_time",
    "_result",
    "_scan_identity",
    "_shanghai_time",
    "classify_cleanup_candidate",
    "cleanup_cutoff",
    "cleanup_identity",
    "is_cleanup_eligible",
    "parse_conversation_time",
)
# 未读动作大文件移入内部模块的纯判定/解析/分类 helper。
MOVED_ACTION_HELPERS = (
    "decision_context_digest",
    "review_capture_ref",
    "review_entry_states",
    "review_payload",
    "structural_top_confirmed",
    "top_action_state_result",
    "top_action_unknown_result",
    "top_entries_determinate",
    "top_entry_result_entries",
    "top_entry_states",
    "unconfirmed_top_entries_result",
)
# 仓库内现有测试与 CLI 直接引用的入口/符号合同。
REFERENCED_CLEANUP_SYMBOLS = (
    "SHANGHAI",
    "ConversationTime",
    "classify_cleanup_candidate",
    "cleanup_cutoff",
    "cleanup_identity",
    "is_cleanup_eligible",
    "parse_conversation_time",
    "run_message_cleanup",
    "run_message_cleanup_delete",
    "_reserve_and_delete",
)
# 现有测试通过 patch.object(nodes_actions, ...) 替换的模块级符号。
PATCHED_ACTION_SYMBOLS = (
    "capture_frame",
    "classify_top_entry_labels",
    "review_stage",
    "run_top_entry_review",
    "_read_message_list",
    "_recast",
    "_ref_from_state",
)
REFERENCED_ACTION_METHODS = (
    "decide",
    "resume_action",
    "wechat_action",
    "phone_action",
    "review_top_entries_parallel",
    "review_top_entries",
    "confirm_top_entries",
    "_decision_result",
    "_review_capture_ref",
    "_review_payload",
    "_structural_top_confirmed",
    "_continue_unconfirmed_top_entries",
    "_load_saved_frame_local",
)


def _top_level_names(path: Path) -> set[str]:
    """收集模块顶层定义的函数、类与常量名，用于检查重复定义。"""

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


def _imported_names(path: Path) -> set[str]:
    """收集模块通过 import/from-import 绑定的名字，供兼容导出核对。"""

    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name != "*":
                    names.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.asname or alias.name.split(".")[0])
    return names


def _summary(
    *,
    timestamp: str = "2026/11/30",
    unread: bool | None = False,
    contact: str | None = "Synthetic Contact",
    company: str | None = "Synthetic Company",
    kind: ConversationKind = ConversationKind.HR,
) -> ConversationSummary:
    """构造不含真实内容的会话摘要供纯分类 helper 验证。"""

    return ConversationSummary(
        ref=ConversationRef(
            message_id="synthetic-message-id",
            contact=contact,
            company=company,
            job="Synthetic Job",
        ),
        preview="synthetic preview",
        timestamp_text=timestamp,
        timestamp=timestamp,
        unread=unread,
        kind=kind,
    )


class CleanupHelpersSplitTests(unittest.TestCase):
    """确认 message_cleanup 的纯 helper 已迁入内部模块且旧入口兼容。"""

    def test_helpers_defined_once_in_internal_module(self) -> None:
        """所有迁移 helper 只在 helper 模块定义一份，旧模块不再保留定义。"""

        helper_path = Path(message_cleanup_helpers.__file__)
        old_path = Path(message_cleanup.__file__)
        helper_names = _top_level_names(helper_path)
        old_names = _top_level_names(old_path)
        for name in MOVED_CLEANUP_SYMBOLS:
            self.assertIn(name, helper_names, name)
            self.assertNotIn(name, old_names, name)

    def test_legacy_module_re_exports_same_helper_objects(self) -> None:
        """旧模块只重新导入同一 helper 对象，模块属性与原引用保持可用。"""

        old_imports = _imported_names(Path(message_cleanup.__file__))
        for name in MOVED_CLEANUP_SYMBOLS:
            self.assertIn(name, old_imports, name)
            self.assertIs(getattr(message_cleanup, name), getattr(message_cleanup_helpers, name), name)

    def test_referenced_cleanup_symbols_remain_callable_or_available(self) -> None:
        """现有调用与测试引用的清理入口和公开 helper 仍可导入并保持可调用性。"""

        self.assertTrue(callable(message_cleanup.run_message_cleanup))
        self.assertTrue(callable(message_cleanup.run_message_cleanup_delete))
        self.assertTrue(callable(message_cleanup._reserve_and_delete))
        for name in REFERENCED_CLEANUP_SYMBOLS:
            self.assertTrue(hasattr(message_cleanup, name), name)
        self.assertEqual(
            message_cleanup.__all__,
            [
                "ConversationTime",
                "SHANGHAI",
                "classify_cleanup_candidate",
                "cleanup_cutoff",
                "cleanup_identity",
                "is_cleanup_eligible",
                "parse_conversation_time",
                "run_message_cleanup",
                "run_message_cleanup_delete",
            ],
        )

    def test_pure_cleanup_helpers_work_from_legacy_import(self) -> None:
        """时间解析、严格 cutoff、身份归一与候选分类经兼容入口仍得到原结果。"""

        now = datetime(2026, 12, 8, 10, 0, tzinfo=message_cleanup.SHANGHAI)
        cutoff = message_cleanup.cleanup_cutoff(now, 7)
        self.assertEqual(cutoff, now - timedelta(days=7))

        parsed = message_cleanup.parse_conversation_time("2026/11/30", now=now)
        self.assertEqual(parsed.precision, "day")
        self.assertEqual(parsed.evidence, "absolute_date")
        self.assertTrue(message_cleanup.is_cleanup_eligible(parsed, cutoff))

        summary = _summary()
        self.assertEqual(
            message_cleanup.cleanup_identity(summary),
            ("fields", "Synthetic Company", "Synthetic Contact"),
        )
        self.assertEqual(
            message_cleanup.classify_cleanup_candidate(summary, now=now, cutoff=cutoff),
            "eligible",
        )
        self.assertEqual(
            message_cleanup.classify_cleanup_candidate(
                _summary(unread=True), now=now, cutoff=cutoff,
            ),
            "pending_unread",
        )


class ActionsHelpersSplitTests(unittest.TestCase):
    """确认 nodes_actions 的纯 helper 已迁入内部模块且旧入口与 patch 合同兼容。"""

    def test_helpers_defined_once_in_internal_module(self) -> None:
        """动作 helper 只在内部模块定义，旧模块顶层不再复制这些函数。"""

        helper_names = _top_level_names(Path(nodes_actions_helpers.__file__))
        old_names = _top_level_names(Path(nodes_actions.__file__))
        for name in MOVED_ACTION_HELPERS:
            self.assertIn(name, helper_names, name)
            self.assertNotIn(name, old_names, name)
        self.assertEqual(old_names, {"_UnreadActionNodes"})

    def test_legacy_module_re_exports_same_helper_objects(self) -> None:
        """旧模块导入同一 helper 对象，过往 from nodes_actions import 的入口不变。"""

        old_imports = _imported_names(Path(nodes_actions.__file__))
        for name in MOVED_ACTION_HELPERS:
            self.assertIn(name, old_imports, name)
            self.assertIs(getattr(nodes_actions, name), getattr(nodes_actions_helpers, name), name)

    def test_referenced_action_symbols_and_entry_methods_remain_available(self) -> None:
        """测试直接 patch 的模块级名字与节点入口方法仍然存在且可调用。"""

        for name in PATCHED_ACTION_SYMBOLS:
            self.assertTrue(hasattr(nodes_actions, name), name)
        node_class = nodes_actions._UnreadActionNodes
        for name in REFERENCED_ACTION_METHODS:
            self.assertTrue(callable(getattr(node_class, name, None)), name)
        descriptor = node_class.__dict__.get("_review_payload")
        self.assertIsInstance(descriptor, staticmethod)
        self.assertIs(descriptor.__func__, nodes_actions_helpers.review_payload)

    def test_pure_action_helpers_produce_expected_values(self) -> None:
        """纯摘要、审核引用、payload 与入口状态整理 helper 输出保持原形。"""

        capture = {"messages": ["synthetic"], "scope": "viewport"}
        digest = nodes_actions_helpers.decision_context_digest(capture, None)
        self.assertEqual(len(digest), 64)
        self.assertEqual(digest, nodes_actions_helpers.decision_context_digest(capture, {}))
        prefetched = nodes_actions_helpers.decision_context_digest(
            capture, {"material": {"job_context": "synthetic"}},
        )
        self.assertEqual(
            prefetched,
            hashlib.sha256(
                json.dumps(
                    [
                        None, ["synthetic"], "viewport", None, None, None,
                        {"job_context": "synthetic"},
                    ],
                    sort_keys=True,
                ).encode()
            ).hexdigest(),
        )

        ref = nodes_actions_helpers.review_capture_ref(
            "op-1234567890", 3, "unread_top_entries", "entry_check", "top_entries:conv",
        )
        label_digest = hashlib.sha256(b"top_entries:conv").hexdigest()[:16]
        self.assertEqual(
            ref, f"op-1234567890:{label_digest}:unread_top_entries:entry_check:3",
        )

        result = SimpleNamespace(
            status="ok", route="proceed", reason=None,
            frames=((0, 1),), image_bytes=12,
            observation=SimpleNamespace(observed_page="chat", identity="synthetic"),
        )
        self.assertEqual(
            nodes_actions_helpers.review_payload(
                review_point="unread_resume", stage="existing_check",
                label="resume:conv", result=result,
            ),
            {
                "review_point": "unread_resume",
                "stage": "existing_check",
                "label": "resume:conv",
                "status": "ok",
                "route": "proceed",
                "reason": None,
                "frames": [[0, 1]],
                "image_bytes": 12,
                "observed_page": "chat",
                "identity": "synthetic",
            },
        )

        labels = {"resume": "executable", "wechat": "requested", "phone": "unknown"}
        self.assertTrue(nodes_actions_helpers.top_entries_determinate(
            {"resume": "executable", "wechat": "requested", "phone": "done"},
        ))
        self.assertFalse(nodes_actions_helpers.top_entries_determinate(labels))
        states = nodes_actions_helpers.top_entry_states(
            {"resume": "executable", "wechat": "requested"},
        )
        self.assertEqual(
            states,
            {
                "resume": {
                    "status": "executable", "route": "proceed",
                    "action": "execute", "control_state": "enabled",
                },
                "wechat": {
                    "status": "requested", "route": "skip",
                    "action": "skip", "control_state": "requested",
                },
            },
        )
        self.assertEqual(
            nodes_actions_helpers.top_entry_result_entries(states),
            {"resume": "executable", "wechat": "requested"},
        )

        entries = (
            SimpleNamespace(
                control_key="resume", status="executable", route="proceed",
                action="execute", control_state="enabled",
            ),
            SimpleNamespace(
                control_key="phone", status="done", route="skip",
                action="skip", control_state="done",
            ),
        )
        self.assertEqual(
            nodes_actions_helpers.review_entry_states(entries),
            {
                "resume": {
                    "status": "executable", "route": "proceed",
                    "action": "execute", "control_state": "enabled",
                },
                "phone": {
                    "status": "done", "route": "skip",
                    "action": "skip", "control_state": "done",
                },
            },
        )
        self.assertEqual(
            nodes_actions_helpers.unconfirmed_top_entries_result("wechat"),
            {
                "stage": "wechat_action", "wechat_state": "unknown",
                "skip_conversation": True, "preserve_pending": True,
                "pending_finish_result": "needs_review",
            },
        )
        self.assertEqual(
            nodes_actions_helpers.top_action_state_result("resume", "performed"),
            {"stage": "resume_action", "resume_state": "performed"},
        )
        self.assertEqual(
            nodes_actions_helpers.top_action_unknown_result("phone"),
            {
                "stage": "phone_action", "phone_state": "unknown",
                "skip_conversation": True, "pending_finish_result": "unknown",
            },
        )

    def test_node_methods_delegate_to_helpers_and_keep_patch_hooks(self) -> None:
        """节点方法委托同一 helper，且 classify_top_entry_labels 仍按模块级 patch 生效。"""

        runtime = SimpleNamespace(
            ctx=SimpleNamespace(operation_id="op-1234567890"),
            visual=SimpleNamespace(sequence=4),
        )
        node = nodes_actions._UnreadActionNodes(runtime)

        self.assertEqual(
            node._review_capture_ref("unread_resume", "existing_check", "resume:conv"),
            nodes_actions_helpers.review_capture_ref(
                "op-1234567890", 4, "unread_resume", "existing_check", "resume:conv",
            ),
        )
        self.assertEqual(
            node._continue_unconfirmed_top_entries({}, "phone"),
            nodes_actions_helpers.unconfirmed_top_entries_result("phone"),
        )

        frame = SimpleNamespace(ui_xml="<synthetic-chat/>")
        labels = {"resume": "executable", "wechat": "requested", "phone": "done"}
        with patch.object(nodes_actions, "classify_top_entry_labels", return_value=labels) as classify:
            self.assertTrue(node._structural_top_confirmed(
                {"resume_state": "performed"}, frame,
            ))
            self.assertFalse(node._structural_top_confirmed(
                {"resume_state": "not_performed"}, frame,
            ))
            self.assertTrue(classify.call_args_list)


if __name__ == "__main__":
    unittest.main()
