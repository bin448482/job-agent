"""验证 actions.boss.messages 拆包后旧符号仍可从兼容包导入且没有重复实现。"""

from __future__ import annotations

import ast
import importlib
import pathlib
import time
import unittest

from actions.boss import messages
from actions.boss.types import ListPage


_SUBMODULE_FILES = {
    "__init__.py",
    "models.py",
    "png.py",
    "identity.py",
    "list_parser.py",
    "runtime.py",
    "filters.py",
    "listing.py",
    "chat.py",
    "send.py",
    "locate.py",
}

_LEGACY_EXPORTS = [
    "ConversationFilterMode",
    "chat_input_draft_sha256",
    "ConversationFilter",
    "ConversationKind",
    "ConversationRef",
    "ConversationSummary",
    "ListPage",
    "Message",
    "MessageDirection",
    "MessageType",
    "ConversationView",
    "open_conversation",
    "read_conversation",
    "locate_message",
    "locate_conversation",
    "read_conversation_list",
    "scroll_conversation",
    "scroll_conversations",
    "set_conversation_filter",
    "restore_conversation_filter",
]

_EXTERNAL_SYMBOLS = (
    "ConversationFilter",
    "ConversationFilterMode",
    "ConversationKind",
    "ConversationRef",
    "ConversationStartResult",
    "ConversationSummary",
    "ConversationView",
    "Message",
    "MessageDirection",
    "MessageType",
    "SendTextResult",
    "parse_conversation_list",
    "set_conversation_filter",
    "read_conversation_list",
    "restore_conversation_filter",
    "scroll_conversations",
    "conversation_identity",
    "matches_conversation_ref",
    "start_conversation",
    "chat_input_draft_sha256",
    "send_text",
    "open_conversation",
    "read_conversation",
    "locate_message",
    "locate_conversation",
    "scroll_conversation",
    "ListPage",
    "_is_selected",
    "_option_node",
    "_resource_suffix",
    "_verify_chat_identity",
    "_view_from_xml",
    "_company_from_subtitle",
    "_decode_png",
    "_decode_png_rows",
    "_error",
    "_header_text",
    "_list_page",
    "_mark_ambiguity",
    "_parse_bounds",
    "_read_list_snapshot",
    "_read_page",
    "_red_pixels",
    "_remaining",
    "_row_candidates",
    "_short_key",
    "_summary_from_row",
    "_swipe",
    "_tap_node",
    "_tree",
    "_FILTER_APPLY_MAX_READS",
    "_FILTER_APPLY_POLL_INTERVAL",
    "_FILTER_PANEL_WAIT_SECONDS",
    "time",
)

_CALLABLES = (
    "parse_conversation_list",
    "set_conversation_filter",
    "read_conversation_list",
    "restore_conversation_filter",
    "scroll_conversations",
    "conversation_identity",
    "matches_conversation_ref",
    "start_conversation",
    "chat_input_draft_sha256",
    "send_text",
    "open_conversation",
    "read_conversation",
    "locate_message",
    "locate_conversation",
    "scroll_conversation",
    "_is_selected",
    "_option_node",
    "_resource_suffix",
    "_verify_chat_identity",
    "_view_from_xml",
    "_company_from_subtitle",
    "_decode_png",
    "_decode_png_rows",
    "_error",
    "_header_text",
    "_list_page",
    "_mark_ambiguity",
    "_parse_bounds",
    "_read_list_snapshot",
    "_read_page",
    "_red_pixels",
    "_remaining",
    "_row_candidates",
    "_short_key",
    "_summary_from_row",
    "_swipe",
    "_tap_node",
    "_tree",
)


class BossMessagesPackageCompatTests(unittest.TestCase):
    """确认旧单体已删除、兼容包可导入且各职责子模块只定义一次符号。"""

    def test_legacy_module_replaced_by_expected_package(self) -> None:
        """actions.boss.messages 必须是包，旧 messages.py 已删除且子模块集合符合拆分结果。"""

        self.assertTrue(hasattr(messages, "__path__"))
        init_file = pathlib.Path(messages.__file__)
        self.assertEqual(init_file.name, "__init__.py")
        package_dir = init_file.parent
        self.assertFalse((package_dir.parent / "messages.py").exists())
        actual_files = {path.name for path in package_dir.glob("*.py")}
        self.assertEqual(actual_files, _SUBMODULE_FILES)

    def test_legacy_symbols_and_patch_anchors_stay_importable(self) -> None:
        """原公开契约、被引用 helper 与测试 patch 目标均从兼容包可访问。"""

        self.assertEqual(messages.__all__, _LEGACY_EXPORTS)
        for name in _EXTERNAL_SYMBOLS:
            with self.subTest(symbol=name):
                self.assertTrue(hasattr(messages, name), name)
        for name in _CALLABLES:
            with self.subTest(callable=name):
                self.assertTrue(callable(getattr(messages, name)), name)
        self.assertIs(messages.time, time)
        self.assertIs(messages.ListPage, ListPage)
        self.assertIs(messages.ConversationFilter, messages.ConversationFilterMode)
        self.assertEqual(messages.ConversationKind.HR.value, "hr")
        self.assertEqual(messages.ConversationRef(contact="合成联系人").contact, "合成联系人")

    def test_each_defined_symbol_has_single_submodule_implementation(self) -> None:
        """每个包内定义的函数/类只出现在一个子模块，且兼容包导出的对象与定义同源。"""

        package_dir = pathlib.Path(messages.__file__).parent
        definitions: dict[str, str] = {}
        for path in sorted(package_dir.glob("*.py")):
            if path.name == "__init__.py":
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in tree.body:
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    continue
                with self.subTest(symbol=node.name):
                    self.assertNotIn(
                        node.name, definitions,
                        f"{node.name} 同时定义于 {definitions.get(node.name)} 与 {path.name}",
                    )
                definitions[node.name] = path.name[:-3]

        self.assertGreater(len(definitions), 80)
        for name, module_name in definitions.items():
            module = importlib.import_module(f"actions.boss.messages.{module_name}")
            with self.subTest(reexport=name):
                self.assertIs(getattr(messages, name), getattr(module, name))
                self.assertEqual(
                    getattr(getattr(messages, name), "__module__", None),
                    f"actions.boss.messages.{module_name}",
                )


if __name__ == "__main__":
    unittest.main()
