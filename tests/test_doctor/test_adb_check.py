"""ADB 诊断工具测试。"""

import unittest
from unittest import mock

from doctor.adb_check import DiagnosisCheck, DiagnosisReport, diagnose_adb


class TestDiagnosisCheck(unittest.TestCase):
    """测试 DiagnosisCheck 数据类。"""

    def test_create_ok_check(self):
        """测试创建成功诊断。"""
        check = DiagnosisCheck(
            name="adb_host",
            status="ok",
            evidence="Android Debug Bridge version 1.0.41",
        )
        self.assertEqual(check.name, "adb_host")
        self.assertEqual(check.status, "ok")
        self.assertIsNone(check.reason)

    def test_create_failed_check(self):
        """测试创建失败诊断。"""
        check = DiagnosisCheck(
            name="adb_host",
            status="failed",
            evidence="ADB version query failed",
            reason="command not found",
        )
        self.assertEqual(check.status, "failed")
        self.assertEqual(check.reason, "command not found")

    def test_check_is_frozen(self):
        """测试诊断检查是不可变的。"""
        check = DiagnosisCheck(
            name="adb_host",
            status="ok",
            evidence="test",
        )
        with self.assertRaises(AttributeError):
            check.name = "other"


class TestDiagnosisReport(unittest.TestCase):
    """测试 DiagnosisReport 数据类。"""

    def test_create_report(self):
        """测试创建诊断报告。"""
        checks = (
            DiagnosisCheck("adb_host", "ok", "version 1.0.41"),
            DiagnosisCheck("adb_connection", "ok", "2 devices connected"),
        )
        report = DiagnosisReport(
            operation_id="adb-diag-123",
            checks=checks,
            timestamp=0.5,
        )
        self.assertEqual(len(report.checks), 2)
        self.assertEqual(report.operation_id, "adb-diag-123")

    def test_report_is_frozen(self):
        """测试报告是不可变的。"""
        report = DiagnosisReport(
            operation_id="adb-diag-123",
            checks=(),
            timestamp=0.5,
        )
        with self.assertRaises(AttributeError):
            report.operation_id = "other"


class TestDiagnoseAdb(unittest.TestCase):
    """测试 ADB 诊断函数。"""

    @mock.patch("doctor.adb_check.subprocess.run")
    def test_diagnose_adb_success(self, mock_run):
        """测试成功诊断 ADB。"""
        # 模拟 adb version
        version_result = mock.Mock()
        version_result.returncode = 0
        version_result.stdout = "Android Debug Bridge version 1.0.41\nVersion 33.0.1"
        version_result.stderr = ""

        # 模拟 adb devices -l
        devices_result = mock.Mock()
        devices_result.returncode = 0
        devices_result.stdout = "List of attached devices\nemulator-5554          device product:sdk_google_phone model:sdk_google_phone device:generic_x86 transport_id:1"
        devices_result.stderr = ""

        mock_run.side_effect = [version_result, devices_result]

        report = diagnose_adb(timeout_s=5.0)

        self.assertIsNotNone(report)
        self.assertEqual(len(report.checks), 2)
        self.assertEqual(report.checks[0].status, "ok")
        self.assertEqual(report.checks[0].name, "adb_host")
        self.assertEqual(report.checks[1].status, "ok")
        self.assertEqual(report.checks[1].name, "adb_connection")

    @mock.patch("doctor.adb_check.subprocess.run")
    def test_diagnose_adb_version_failed(self, mock_run):
        """测试 ADB 版本检查失败。"""
        version_result = mock.Mock()
        version_result.returncode = 1
        version_result.stdout = ""
        version_result.stderr = "adb: command not found"

        devices_result = mock.Mock()
        devices_result.returncode = 0
        devices_result.stdout = "List of attached devices\n"
        devices_result.stderr = ""

        mock_run.side_effect = [version_result, devices_result]

        report = diagnose_adb()

        self.assertEqual(report.checks[0].status, "failed")
        self.assertEqual(report.checks[1].status, "ok")

    @mock.patch("doctor.adb_check.subprocess.run")
    def test_diagnose_adb_no_devices(self, mock_run):
        """测试无设备连接的情况。"""
        version_result = mock.Mock()
        version_result.returncode = 0
        version_result.stdout = "Android Debug Bridge version 1.0.41"
        version_result.stderr = ""

        devices_result = mock.Mock()
        devices_result.returncode = 0
        devices_result.stdout = "List of attached devices\n"
        devices_result.stderr = ""

        mock_run.side_effect = [version_result, devices_result]

        report = diagnose_adb()

        self.assertEqual(report.checks[1].name, "adb_connection")
        self.assertIn("no devices", report.checks[1].evidence)

    @mock.patch("doctor.adb_check.subprocess.run")
    def test_diagnose_adb_timeout(self, mock_run):
        """测试超时处理。"""
        import subprocess

        mock_run.side_effect = subprocess.TimeoutExpired("adb", 5.0)

        report = diagnose_adb(timeout_s=5.0)

        self.assertEqual(report.checks[0].status, "failed")

    @mock.patch("doctor.adb_check.subprocess.run")
    def test_diagnose_adb_not_found(self, mock_run):
        """测试 ADB 命令不存在。"""
        mock_run.side_effect = FileNotFoundError("adb not found")

        report = diagnose_adb()

        self.assertEqual(report.checks[0].status, "failed")


if __name__ == "__main__":
    unittest.main()
