"""运行期 Doctor 故障分类器测试。"""

import unittest

from doctor.runtime import RuntimeDiagnosis, diagnose_runtime_fault


class TestDiagnoseRuntimeFault(unittest.TestCase):
    """验证只有已知无副作用的消息列表读取失败允许一次重检。"""

    def test_known_side_effect_free_read_failures_are_recoverable(self):
        """timeout 与 invalid_page 在首次、无副作用时返回唯一重检动作。"""

        for reason in ("timeout", "invalid_page"):
            with self.subTest(reason=reason):
                diagnosis = diagnose_runtime_fault(
                    stage="read_conversation_list",
                    reason=reason,
                    effect_may_have_occurred=False,
                    attempts=0,
                )
                self.assertEqual(diagnosis.classification, "recoverable_read_failure")
                self.assertEqual(diagnosis.recovery_action, "reread_messages_state")
                self.assertEqual(diagnosis.reason, reason)

    def test_side_effects_block_recovery(self):
        """可能已产生副作用的错误绝不自动重检。"""

        diagnosis = diagnose_runtime_fault(
            stage="read_conversation_list",
            reason="timeout",
            effect_may_have_occurred=True,
            attempts=0,
        )
        self.assertEqual(diagnosis.classification, "stop_without_replay")
        self.assertIsNone(diagnosis.recovery_action)

    def test_attempt_budget_is_single_use(self):
        """本轮已尝试过恢复时不再给出第二次动作。"""

        diagnosis = diagnose_runtime_fault(
            stage="read_conversation_list",
            reason="invalid_page",
            effect_may_have_occurred=False,
            attempts=1,
        )
        self.assertEqual(diagnosis.classification, "stop_without_replay")
        self.assertIsNone(diagnosis.recovery_action)

    def test_other_stages_and_reasons_stop_without_replay(self):
        """未知阶段或错误码不进入白名单。"""

        cases = (
            ("send_message", "timeout"),
            ("read_conversation_list", "identity_mismatch"),
            ("read_conversation_list", "navigation_unknown"),
            ("open_conversation", "invalid_page"),
        )
        for stage, reason in cases:
            with self.subTest(stage=stage, reason=reason):
                diagnosis = diagnose_runtime_fault(
                    stage=stage,
                    reason=reason,
                    effect_may_have_occurred=False,
                    attempts=0,
                )
                self.assertEqual(diagnosis.classification, "stop_without_replay")
                self.assertIsNone(diagnosis.recovery_action)

    def test_diagnosis_serializes_to_stable_codes(self):
        """序列化结果只包含稳定分类字段。"""

        diagnosis = RuntimeDiagnosis("stop_without_replay", None, "timeout")
        self.assertEqual(
            diagnosis.to_dict(),
            {"classification": "stop_without_replay", "recovery_action": None, "reason": "timeout"},
        )


if __name__ == "__main__":
    unittest.main()
