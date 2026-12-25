"""数据查询命令单元测试。"""

import argparse
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from io import StringIO
from pathlib import Path
from unittest.mock import MagicMock, patch

from database import Job, insert_job
from tests.support.database import initialized_db
from cli.commands.query import _format_table, query_command


class TestTableFormatting(unittest.TestCase):
    """表格格式化测试。"""

    def test_empty_rows(self):
        """测试空行集合。"""
        result = _format_table([])
        self.assertEqual(result, "No results.")

    def test_single_row(self):
        """测试单行表格。"""
        rows = [{"id": 1, "name": "Job A", "company": "Company X"}]
        result = _format_table(rows)
        self.assertIn("id", result)
        self.assertIn("name", result)
        self.assertIn("Job A", result)

    def test_multiple_rows(self):
        """测试多行表格。"""
        rows = [
            {"id": 1, "title": "Job A", "company": "Company X"},
            {"id": 2, "title": "Job B", "company": "Company Y"},
        ]
        result = _format_table(rows)
        self.assertIn("Job A", result)
        self.assertIn("Job B", result)
        self.assertIn("Company X", result)
        self.assertIn("Company Y", result)

    def test_column_header_present(self):
        """测试列标题存在。"""
        rows = [{"id": 1, "status": "active"}]
        result = _format_table(rows)
        lines = result.split("\n")
        self.assertGreaterEqual(len(lines), 2)  # 至少有标题和分隔符


class TestQueryCommand(unittest.TestCase):
    """查询命令测试。"""

    def _args(self, db_path):
        """Build the jobs query arguments used by filesystem-backed cases."""
        return argparse.Namespace(
            subcommand="jobs",
            pending=False,
            limit=10,
            platform=None,
            format="json",
            db=str(db_path),
        )

    @patch("cli.commands.query.list_jobs")
    @patch("cli.commands.query.open_db")
    def test_query_jobs(self, mock_open_db, mock_list_jobs):
        """测试查询职位。"""
        mock_conn = MagicMock()
        mock_open_db.return_value = mock_conn
        mock_list_jobs.return_value = [{"id": 1, "title": "Test Job"}]

        with patch("sys.stdout", new_callable=StringIO):
            args = argparse.Namespace(
                subcommand="jobs",
                pending=False,
                limit=10,
                platform=None,
                format="text",
                db=":memory:",
            )
            result = query_command(args)

        self.assertEqual(result, 0)
        mock_list_jobs.assert_called_once()
        mock_conn.close.assert_called_once()

    @patch("cli.commands.query.list_jobs")
    @patch("cli.commands.query.open_db")
    def test_query_jobs_with_platform_filter(self, mock_open_db, mock_list_jobs):
        """测试带平台过滤的职位查询。"""
        mock_conn = MagicMock()
        mock_open_db.return_value = mock_conn
        mock_list_jobs.return_value = [{"id": 1, "platform": "boss"}]

        with patch("sys.stdout", new_callable=StringIO):
            args = argparse.Namespace(
                subcommand="jobs",
                pending=False,
                limit=5,
                platform="boss",
                format="text",
                db=":memory:",
            )
            result = query_command(args)

        self.assertEqual(result, 0)
        # 验证过滤器传递正确
        call_args = mock_list_jobs.call_args
        self.assertIn("filters", call_args.kwargs)

    @patch("cli.commands.query.list_jobs")
    @patch("cli.commands.query.open_db")
    def test_query_jobs_json_format(self, mock_open_db, mock_list_jobs):
        """测试 JSON 格式输出。"""
        mock_conn = MagicMock()
        mock_open_db.return_value = mock_conn
        test_data = [{"id": 1, "title": "Job", "company": "Corp"}]
        mock_list_jobs.return_value = test_data

        with patch("sys.stdout", new_callable=StringIO) as mock_stdout:
            args = argparse.Namespace(
                subcommand="jobs",
                pending=False,
                limit=10,
                platform=None,
                format="json",
                db=":memory:",
            )
            result = query_command(args)

        self.assertEqual(result, 0)
        output = mock_stdout.getvalue()
        parsed = json.loads(output)
        self.assertEqual(parsed, test_data)

    @patch("cli.commands.query.open_db", side_effect=RuntimeError("DB error"))
    def test_query_db_open_error(self, mock_open_db):
        """测试数据库打开错误。"""
        with patch("sys.stderr", new_callable=StringIO):
            args = argparse.Namespace(
                subcommand="jobs",
                pending=False,
                limit=10,
                platform=None,
                format="text",
                db="nonexistent.db",
            )
            result = query_command(args)

        self.assertEqual(result, 1)

    def test_missing_empty_and_legacy_databases_are_not_modified(self):
        """Reject unusable databases without creating or adding their schema."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            missing_path = root / "missing.sqlite3"
            empty_path = root / "empty.sqlite3"
            legacy_path = root / "legacy.sqlite3"
            empty_path.touch()
            with closing(sqlite3.connect(legacy_path)) as connection:
                connection.execute("CREATE TABLE legacy_only (id INTEGER PRIMARY KEY)")
                connection.commit()

            for path, expected_tables in (
                (missing_path, None),
                (empty_path, []),
                (legacy_path, ["legacy_only"]),
            ):
                with self.subTest(path=path.name):
                    with patch("sys.stdout", new_callable=StringIO) as stdout, patch(
                        "sys.stderr", new_callable=StringIO
                    ) as stderr:
                        result = query_command(self._args(path))

                    self.assertEqual(result, 1)
                    self.assertEqual(stdout.getvalue(), "")
                    self.assertIn("Error", stderr.getvalue())
                    self.assertNotIn(str(path), stderr.getvalue())
                    self.assertEqual(path.exists(), path != missing_path)
                    if expected_tables is not None:
                        with closing(sqlite3.connect(path)) as connection:
                            tables = [
                                row[0]
                                for row in connection.execute(
                                    "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
                                )
                            ]
                        self.assertEqual(tables, expected_tables)

    def test_query_existing_database_json_output(self):
        """Keep JSON job output unchanged when reading a complete database."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "jobs.sqlite3"
            connection = initialized_db(path)
            try:
                insert_job(
                    connection,
                    Job(
                        dedupe_key="synthetic-job",
                        platform="boss",
                        title="Synthetic Job",
                        company="Example Corp",
                    ),
                )
                connection.commit()
            finally:
                connection.close()

            with patch("sys.stdout", new_callable=StringIO) as stdout, patch(
                "sys.stderr", new_callable=StringIO
            ) as stderr:
                result = query_command(self._args(path))

            self.assertEqual(result, 0)
            self.assertEqual(stderr.getvalue(), "")
            rows = json.loads(stdout.getvalue())
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["title"], "Synthetic Job")
            self.assertEqual(rows[0]["company"], "Example Corp")


if __name__ == "__main__":
    unittest.main()
