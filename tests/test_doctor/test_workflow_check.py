"""工作流诊断工具测试。"""

import unittest

from doctor.workflow_check import WorkflowReport, diagnose_workflow


class TestWorkflowReport(unittest.TestCase):
    """测试 WorkflowReport 数据类。"""

    def test_create_report(self):
        """测试创建工作流报告。"""
        chain = ({"event": "start", "status": "ok"},)
        report = WorkflowReport(
            operation_id="workflow-diag-123",
            workflow_id="op-456",
            status="ok",
            chain=chain,
            timestamp=0.5,
        )
        self.assertEqual(report.status, "ok")
        self.assertEqual(len(report.chain), 1)

    def test_report_is_frozen(self):
        """测试报告是不可变的。"""
        report = WorkflowReport(
            operation_id="workflow-diag-123",
            workflow_id=None,
            status="ok",
            chain=(),
            timestamp=0.5,
        )
        with self.assertRaises(AttributeError):
            report.status = "failed"


class TestDiagnoseWorkflow(unittest.TestCase):
    """测试工作流诊断函数。"""

    def test_diagnose_no_operation_id(self):
        """测试无操作 ID 的情况。"""
        report = diagnose_workflow(operation_id=None)

        self.assertEqual(report.status, "not_found")
        self.assertIsNone(report.workflow_id)

    def test_diagnose_with_operation_id(self):
        """测试有操作 ID 的诊断。"""
        report = diagnose_workflow(operation_id="op-123")

        self.assertIsNotNone(report.operation_id)
        self.assertEqual(report.workflow_id, "op-123")
        self.assertGreaterEqual(len(report.chain), 1)

    def test_diagnose_includes_workflow_decisions(self):
        """测试诊断包含工作流决策。"""
        report = diagnose_workflow(operation_id="op-123")

        event_names = {c["event"] for c in report.chain}
        self.assertIn("workflow_decisions", event_names)

    def test_diagnose_includes_operation_records(self):
        """测试诊断包含操作记录。"""
        report = diagnose_workflow(operation_id="op-123")

        event_names = {c["event"] for c in report.chain}
        self.assertIn("operation_records", event_names)

    def test_diagnose_with_trace_log_path(self):
        """测试带追踪日志路径的诊断。"""
        report = diagnose_workflow(
            operation_id="op-123",
            trace_log_path="/path/to/trace.jsonl",
        )

        self.assertIsNotNone(report)
        event_names = {c["event"] for c in report.chain}
        self.assertIn("trace_log_found", event_names)

    def test_diagnose_timeout_parameter(self):
        """测试超时参数。"""
        report = diagnose_workflow(
            operation_id="op-123",
            timeout_s=10.0,
        )
        self.assertIsNotNone(report)

    def test_diagnose_operation_id_format(self):
        """测试诊断操作 ID 格式。"""
        report = diagnose_workflow(operation_id="op-123")

        self.assertTrue(report.operation_id.startswith("workflow-diag-"))

    def test_diagnose_status_incomplete_or_ok(self):
        """测试状态为 incomplete 或 ok。"""
        report = diagnose_workflow(operation_id="op-123")

        self.assertIn(report.status, ["ok", "incomplete"])


if __name__ == "__main__":
    unittest.main()
