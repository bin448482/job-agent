"""验证共享 SQLite schema validator 与 doctor 数据库诊断。"""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from doctor.database_check import diagnose_database
from scripts.init_database import SCHEMA_PATH, validate_schema, validate_schema_report


class DatabaseCheckTests(unittest.TestCase):
    """使用合成临时库验证数据库结构和时间格式诊断。"""

    def _database(self, directory: str) -> Path:
        """在测试临时目录中创建完整的共享 schema 数据库。"""
        path = Path(directory) / "synthetic.sqlite3"
        with closing(sqlite3.connect(path)) as connection:
            connection.execute("PRAGMA foreign_keys = OFF")
            connection.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        return path

    def test_new_schema_passes(self) -> None:
        """空的新 schema 是有效的，所有已知时间列计数为零。"""
        with tempfile.TemporaryDirectory() as directory:
            path = self._database(directory)
            report = validate_schema_report(path)
            self.assertTrue(validate_schema(path))
            self.assertTrue(report["valid"])
            self.assertEqual(report["reason_codes"], [])
            self.assertTrue(all(value["legacy_space_count"] == 0 for value in report["timestamp_formats"].values()))

    def test_mixed_legacy_and_local_timestamps_fail(self) -> None:
        """同一时间列混有旧空格时间和 +08:00 ISO 时间时返回稳定错误码。"""
        with tempfile.TemporaryDirectory() as directory:
            path = self._database(directory)
            with closing(sqlite3.connect(path)) as connection:
                connection.executemany(
                    "INSERT INTO job_discoveries(job_id, discovered_at, source) VALUES(1, ?, 'test')",
                    (("2026-12-11 09:00:00",), ("2026-12-11T09:00:00+08:00",)),
                )
                connection.commit()
            report = validate_schema_report(path)
            self.assertFalse(validate_schema(path))
            self.assertIn("timestamp_format_mixed", report["reason_codes"])
            self.assertEqual(report["timestamp_formats"]["job_discoveries.discovered_at"], {
                "legacy_space_count": 1,
                "local_iso_0800_count": 1,
            })

    def test_missing_table_and_index_fail(self) -> None:
        """缺少正式表或索引时 validator 拒绝该 schema。"""
        with tempfile.TemporaryDirectory() as directory:
            path = self._database(directory)
            with closing(sqlite3.connect(path)) as connection:
                connection.execute("DROP TABLE workflow_decisions")
                connection.execute("DROP INDEX idx_hr_messages_direction")
                connection.commit()
            report = validate_schema_report(path)
            self.assertFalse(report["valid"])
            missing = {(item["type"], item["name"]) for item in report["missing_objects"]}
            self.assertIn(("table", "workflow_decisions"), missing)
            self.assertIn(("index", "idx_hr_messages_direction"), missing)

    def test_identity_index_must_be_unique_and_partial(self) -> None:
        """同名身份索引若缺唯一或部分属性也必须被拒绝。"""
        with tempfile.TemporaryDirectory() as directory:
            path = self._database(directory)
            with closing(sqlite3.connect(path)) as connection:
                connection.execute("DROP INDEX ux_hr_conversations_identity")
                connection.execute(
                    "CREATE INDEX ux_hr_conversations_identity "
                    "ON hr_conversations(platform, contact_name, company)"
                )
                connection.commit()
            report = validate_schema_report(path)
            self.assertFalse(report["valid"])
            self.assertIn("identity_index_invalid", report["reason_codes"])

    def test_database_check_passes_complete_schema(self) -> None:
        """doctor 数据库报告对完整合成库给出 ok。"""
        with tempfile.TemporaryDirectory() as directory:
            report = diagnose_database(str(self._database(directory)))
            self.assertEqual(report.status, "ok")
            self.assertTrue(all(check["status"] == "ok" for check in report.checks))
            self.assertIn("table_workflow_decisions", {check["name"] for check in report.checks})
            self.assertIn("view_vw_operation_summary", {check["name"] for check in report.checks})

    def test_database_check_fails_incomplete_schema(self) -> None:
        """doctor 数据库报告对缺失 schema 对象给出 failed。"""
        with tempfile.TemporaryDirectory() as directory:
            path = self._database(directory)
            with closing(sqlite3.connect(path)) as connection:
                connection.execute("DROP INDEX ux_hr_conversations_identity")
                connection.commit()
            report = diagnose_database(str(path))
            checks = {check["name"]: check for check in report.checks}
            self.assertEqual(report.status, "failed")
            self.assertEqual(checks["index_ux_hr_conversations_identity"]["status"], "failed")
            self.assertEqual(checks["index_idx_hr_messages_direction"]["status"], "ok")


if __name__ == "__main__":
    unittest.main()
