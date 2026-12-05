"""数据库诊断工具测试。"""

import unittest

from doctor.database_check import DatabaseReport, diagnose_database


class TestDatabaseReport(unittest.TestCase):
    """测试 DatabaseReport 数据类。"""

    def test_create_report(self):
        """测试创建数据库报告。"""
        checks = ({"name": "database_connection", "status": "ok"},)
        report = DatabaseReport(
            operation_id="db-diag-123",
            status="ok",
            checks=checks,
            timestamp=0.5,
        )
        self.assertEqual(report.status, "ok")
        self.assertEqual(len(report.checks), 1)

    def test_report_is_frozen(self):
        """测试报告是不可变的。"""
        report = DatabaseReport(
            operation_id="db-diag-123",
            status="ok",
            checks=(),
            timestamp=0.5,
        )
        with self.assertRaises(AttributeError):
            report.status = "failed"


class TestDiagnoseDatabase(unittest.TestCase):
    """测试数据库诊断函数。"""

    def test_diagnose_no_connection_string(self):
        """测试无连接字符串的情况。"""
        report = diagnose_database(connection_string=None)

        self.assertEqual(report.status, "warning")
        self.assertEqual(report.checks[0]["name"], "database_connection")
        self.assertEqual(report.checks[0]["status"], "skipped")

    def test_diagnose_with_connection_string(self):
        """测试有连接字符串的诊断。"""
        report = diagnose_database(connection_string="sqlite:///test.db")

        self.assertIsNotNone(report.operation_id)
        self.assertGreater(len(report.checks), 0)
        # 至少应该有连接检查和表检查
        check_names = {c["name"] for c in report.checks}
        self.assertIn("database_connection", check_names)

    def test_diagnose_includes_critical_tables(self):
        """测试诊断包含关键表。"""
        report = diagnose_database(connection_string="sqlite:///test.db")

        check_names = {c["name"] for c in report.checks}
        self.assertIn("table_conversations", check_names)
        self.assertIn("table_operations", check_names)
        self.assertIn("table_trace_records", check_names)

    def test_diagnose_includes_critical_views(self):
        """测试诊断包含关键视图。"""
        report = diagnose_database(connection_string="sqlite:///test.db")

        check_names = {c["name"] for c in report.checks}
        self.assertIn("view_vw_pending_conversations", check_names)

    def test_diagnose_timeout_parameter(self):
        """测试超时参数。"""
        report = diagnose_database(
            connection_string="sqlite:///test.db",
            timeout_s=10.0,
        )
        self.assertIsNotNone(report)

    def test_diagnose_operation_id_format(self):
        """测试操作 ID 格式。"""
        report = diagnose_database(connection_string="sqlite:///test.db")

        self.assertTrue(report.operation_id.startswith("db-diag-"))


if __name__ == "__main__":
    unittest.main()
