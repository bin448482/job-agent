"""ADB 诊断工具测试。"""

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from doctor.adb_check import DiagnosisCheck, DiagnosisReport, diagnose_adb
from doctor.checks import CheckResult


def _completed(command, returncode, stdout, stderr=""):
    """构造与共享检查接口一致的合成命令结果。"""

    return subprocess.CompletedProcess(command, returncode, stdout, stderr)


class TestDiagnosisCheck(unittest.TestCase):
    """测试 DiagnosisCheck 数据类。"""

    def test_create_ok_check(self):
        """测试创建成功诊断。"""
        check = DiagnosisCheck(
            name="adb.binary",
            status="ok",
            evidence="Android Debug Bridge version 1.0.41",
        )
        self.assertEqual(check.name, "adb.binary")
        self.assertEqual(check.status, "ok")
        self.assertIsNone(check.reason)

    def test_create_failed_check(self):
        """测试创建失败诊断。"""
        check = DiagnosisCheck(
            name="adb.binary",
            status="failed",
            evidence="ADB version query failed",
            reason="command not found",
        )
        self.assertEqual(check.status, "failed")
        self.assertEqual(check.reason, "command not found")

    def test_check_is_frozen(self):
        """测试诊断检查是不可变的。"""
        check = DiagnosisCheck(
            name="adb.binary",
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
            DiagnosisCheck("adb.binary", "ok", "version 1.0.41"),
            DiagnosisCheck("adb.devices", "ok", "1 usable device"),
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
    """测试 ADB 诊断复用共享只读检查合同。"""

    def setUp(self):
        """为需要真实文件的检查准备临时 adb 可执行文件。"""

        self._directory = tempfile.TemporaryDirectory()
        self.addCleanup(self._directory.cleanup)
        self.adb_path = Path(self._directory.name) / "adb"
        self.adb_path.touch()

    def _run_with(self, *results):
        """记录诊断期间派发的命令，并按顺序返回合成结果。"""

        calls = []

        def runner(command, **_kwargs):
            calls.append(command)
            return results[len(calls) - 1]

        return runner, calls

    def test_diagnose_adb_success(self):
        """ADB 版本、server 和唯一设备均通过时报告三项 ok。"""

        runner, calls = self._run_with(
            _completed(["adb", "version"], 0, "Android Debug Bridge version 1.0.41"),
            _completed(
                ["adb", "devices", "-l"],
                0,
                "List of devices attached\n"
                "emulator-5554 device product:sdk_google_phone transport_id:1",
            ),
        )
        server = CheckResult("adb.server", "PASS", "server responding", category="adb")

        with mock.patch("doctor.adb_check.check_adb_server", return_value=server):
            report = diagnose_adb(adb_path=self.adb_path, runner=runner, environ={})

        self.assertEqual([check.name for check in report.checks], ["adb.binary", "adb.server", "adb.devices"])
        self.assertEqual({check.status for check in report.checks}, {"ok"})
        self.assertEqual(len(calls), 2)

    def test_diagnose_adb_version_failed(self):
        """二进制失败时下游 server 与设备检查明确失败，不误报为 ok。"""

        runner, calls = self._run_with(
            _completed(["adb", "version"], 1, "", "adb: command not found"),
        )

        report = diagnose_adb(adb_path=self.adb_path, runner=runner, environ={})

        self.assertEqual(report.checks[0].status, "failed")
        self.assertEqual(report.checks[1].status, "failed")
        self.assertEqual(report.checks[2].status, "failed")
        self.assertEqual(len(calls), 1)

    def test_diagnose_adb_no_devices(self):
        """命令成功但没有可用设备时必须报告 failed，而不是 ok。"""

        runner, _calls = self._run_with(
            _completed(["adb", "version"], 0, "Android Debug Bridge version 1.0.41"),
            _completed(["adb", "devices", "-l"], 0, "List of devices attached\n"),
        )
        server = CheckResult("adb.server", "PASS", "server responding", category="adb")

        with mock.patch("doctor.adb_check.check_adb_server", return_value=server):
            report = diagnose_adb(adb_path=self.adb_path, runner=runner, environ={})

        self.assertEqual(report.checks[2].name, "adb.devices")
        self.assertEqual(report.checks[2].status, "failed")
        self.assertIn("No ADB devices", report.checks[2].evidence)

    def test_diagnose_adb_rejects_multiple_or_unready_devices(self):
        """多个可用设备或 unauthorized 设备都不满足唯一可用设备合同。"""

        cases = {
            "multiple": (
                "List of devices attached\n"
                "device-a device\n"
                "device-b device\n",
                "2 usable devices",
            ),
            "unauthorized": (
                "List of devices attached\n"
                "device-a unauthorized\n",
                "non-ready device states",
            ),
        }
        for label, (device_output, expected) in cases.items():
            with self.subTest(case=label):
                runner, _calls = self._run_with(
                    _completed(["adb", "version"], 0, "Android Debug Bridge version 1.0.41"),
                    _completed(["adb", "devices", "-l"], 0, device_output),
                )
                server = CheckResult("adb.server", "PASS", "server responding", category="adb")
                with mock.patch("doctor.adb_check.check_adb_server", return_value=server):
                    report = diagnose_adb(adb_path=self.adb_path, runner=runner, environ={})
                self.assertEqual(report.checks[2].status, "failed")
                self.assertIn(expected, report.checks[2].evidence)

    def test_diagnose_adb_timeout(self):
        """版本查询超时按失败报告。"""

        def runner(command, **_kwargs):
            raise subprocess.TimeoutExpired(command, 5.0)

        report = diagnose_adb(timeout_s=5.0, adb_path=self.adb_path, runner=runner, environ={})

        self.assertEqual(report.checks[0].status, "failed")

    def test_diagnose_adb_not_found(self):
        """ADB 命令不存在时不执行任何命令并按失败报告。"""

        calls = []

        def runner(command, **_kwargs):
            calls.append(command)
            return _completed(command, 0, "")

        missing = Path(self._directory.name) / "missing-adb"
        report = diagnose_adb(adb_path=missing, runner=runner, environ={})

        self.assertEqual(report.checks[0].status, "failed")
        self.assertEqual(report.checks[1].status, "failed")
        self.assertEqual(report.checks[2].status, "failed")
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
