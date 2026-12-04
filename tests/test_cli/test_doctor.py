"""医生命令单元测试。"""

import argparse
import json
import unittest
from io import StringIO
from unittest.mock import MagicMock, patch

from cli.commands.doctor import _format_report, _report_to_dict, doctor_command


class MockDiagnosisCheck:
    """模拟诊断检查结果。"""

    def __init__(self, name: str, status: str, evidence: str, reason: str = None):
        self.name = name
        self.status = status
        self.evidence = evidence
        self.reason = reason


class MockDiagnosisReport:
    """模拟诊断报告。"""

    def __init__(self, operation_id: str, checks: list, timestamp: float):
        self.operation_id = operation_id
        self.checks = tuple(checks)
        self.timestamp = timestamp


class MockDatabaseReport:
    """模拟数据库诊断报告。"""

    def __init__(self, is_ok: bool):
        self.is_ok = is_ok
        self.operation_id = "db-diag-123"
        self.timestamp = 0.5


class TestReportFormatting(unittest.TestCase):
    """诊断报告格式化测试。"""

    def setUp(self):
        self.check1 = MockDiagnosisCheck("adb_host", "ok", "Android Debug Bridge version 1.0.41")
        self.check2 = MockDiagnosisCheck("adb_connection", "failed", "device not connected", "No USB device")
        self.report = MockDiagnosisReport("adb-diag-123", [self.check1, self.check2], 0.5)

    def test_report_to_dict_conversion(self):
        """测试报告转换为字典（处理类对象）。"""
        result = _report_to_dict(self.report)
        # _report_to_dict 应该返回字典或原始对象
        # 对于无 __dataclass_fields__ 的对象，它返回原始对象
        self.assertIsNotNone(result)
        self.assertTrue(hasattr(result, "operation_id") or isinstance(result, dict))

    def test_text_format_contains_operation_id(self):
        """测试文本格式包含操作 ID。"""
        formatted = _format_report(self.report, "text")
        self.assertIn("Operation ID", formatted)
        self.assertIn("adb-diag-123", formatted)

    def test_text_format_contains_checks(self):
        """测试文本格式包含检查结果。"""
        formatted = _format_report(self.report, "text")
        self.assertIn("adb_host", formatted)
        self.assertIn("adb_connection", formatted)

    def test_json_format_valid(self):
        """测试 JSON 格式有效性（使用数据类模拟）。"""
        from dataclasses import dataclass

        @dataclass(frozen=True)
        class RealDiagnosisCheck:
            name: str
            status: str
            evidence: str
            reason: str = None

        @dataclass(frozen=True)
        class RealDiagnosisReport:
            operation_id: str
            checks: tuple
            timestamp: float

        check = RealDiagnosisCheck("test", "ok", "test evidence")
        report = RealDiagnosisReport("test-123", (check,), 0.5)

        formatted = _format_report(report, "json")
        result = json.loads(formatted)
        self.assertIn("operation_id", result)
        self.assertEqual(result["operation_id"], "test-123")


class TestDoctorCommand(unittest.TestCase):
    """医生命令执行测试。"""

    def test_doctor_adb_success(self):
        """测试 ADB 诊断成功。"""
        mock_report = MockDiagnosisReport("adb-123", [self.check_ok("adb_host"), self.check_ok("adb_connection")], 0.5)

        with patch("cli.commands.doctor.diagnose_adb", return_value=mock_report):
            with patch("sys.stdout", new_callable=StringIO):
                args = argparse.Namespace(subcommand="adb", format="text")
                result = doctor_command(args)
                self.assertEqual(result, 0)

    def test_doctor_adb_failure(self):
        """测试 ADB 诊断失败。"""
        mock_report = MockDiagnosisReport("adb-123", [self.check_failed("adb_host")], 0.5)

        with patch("cli.commands.doctor.diagnose_adb", return_value=mock_report):
            with patch("sys.stdout", new_callable=StringIO):
                args = argparse.Namespace(subcommand="adb", format="text")
                result = doctor_command(args)
                self.assertEqual(result, 1)

    def test_doctor_database_success(self):
        """测试数据库诊断成功。"""
        mock_report = MockDatabaseReport(is_ok=True)

        with patch("cli.commands.doctor.diagnose_database", return_value=mock_report):
            with patch("sys.stdout", new_callable=StringIO):
                args = argparse.Namespace(subcommand="database", format="text")
                result = doctor_command(args)
                self.assertEqual(result, 0)

    def test_doctor_database_failure(self):
        """测试数据库诊断失败。"""
        mock_report = MockDatabaseReport(is_ok=False)

        with patch("cli.commands.doctor.diagnose_database", return_value=mock_report):
            with patch("sys.stdout", new_callable=StringIO):
                args = argparse.Namespace(subcommand="database", format="text")
                result = doctor_command(args)
                self.assertEqual(result, 1)

    def test_doctor_module_unavailable(self):
        """测试 doctor 模块不可用。"""
        with patch("cli.commands.doctor.diagnose_adb", None):
            with patch("sys.stderr", new_callable=StringIO):
                args = argparse.Namespace(subcommand="adb", format="text")
                result = doctor_command(args)
                self.assertEqual(result, 1)

    @staticmethod
    def check_ok(name: str) -> MockDiagnosisCheck:
        """创建通过的检查。"""
        return MockDiagnosisCheck(name, "ok", f"{name} is ok")

    @staticmethod
    def check_failed(name: str) -> MockDiagnosisCheck:
        """创建失败的检查。"""
        return MockDiagnosisCheck(name, "failed", f"{name} failed", "error details")


if __name__ == "__main__":
    unittest.main()
