"""验证只读岗位语料筛选、统计、预检与 JSONL 输出。"""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from database import list_jobs as database_list_jobs
from tests.support.database import initialized_db
from market.corpus import CorpusFilter, CorpusResult, preflight, select_corpus, to_jsonl


class CorpusTests(unittest.TestCase):
    """使用临时 SQLite 数据库验证语料层边界和稳定输出。"""

    def setUp(self) -> None:
        """创建独立临时库并初始化项目 schema。"""
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "synthetic.sqlite3"
        self.conn = initialized_db(self.db_path)

    def tearDown(self) -> None:
        """关闭临时库并清理合成测试目录。"""
        self.conn.close()
        self.temp_dir.cleanup()

    def add_job(self, *, title: str, day: int, detail: str | None, dedupe: str,
                platform: str = "boss", location: str = "虚构地区甲") -> int:
        """插入一条完全虚构的职位样本并返回其主键。"""
        stamp = f"2026-01-{day:02d}T12:00:00+08:00"
        cursor = self.conn.execute(
            """INSERT INTO jobs (dedupe_key, platform, title, company, location, salary,
                      detail_text, first_seen_at, last_seen_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (dedupe, platform, title, "虚构机构甲", location, "虚构区间", detail, stamp, stamp),
        )
        self.conn.commit()
        return int(cursor.lastrowid)

    def test_filters_union_platform_location_and_date_range(self) -> None:
        """多个标题词按并集匹配，并叠加平台、地区和日期范围。"""
        self.add_job(title="虚构后端工程师", day=10, detail="虚构内容" * 15, dedupe="a", location="虚构地区乙")
        self.add_job(title="虚构数据工程师", day=11, detail="虚构内容" * 15, dedupe="b", location="虚构地区乙")
        self.add_job(title="虚构测试工程师", day=12, detail="虚构内容" * 15, dedupe="c", location="虚构地区乙")
        self.add_job(title="虚构后端工程师", day=13, detail="虚构内容" * 15, dedupe="d", platform="liepin", location="虚构地区乙")
        self.add_job(title="虚构后端工程师", day=14, detail="虚构内容" * 12, dedupe="e", location="虚构地区甲")
        result = select_corpus(self.db_path, CorpusFilter(
            title_contains=("后端", "数据"), platform="boss", since="2026-01-10",
            until="2026-01-12", location_contains="地区乙",
        ))
        self.assertEqual([item.title for item in result.records], ["虚构数据工程师", "虚构后端工程师"])

    def test_dedupes_and_counts_empty_or_short_text(self) -> None:
        """同 dedupe_key 只保留排序靠前项，空白及短文本计数后排除。"""
        self.add_job(title="虚构岗位甲", day=10, detail="足够长度" * 8, dedupe="same")
        self.add_job(title="虚构岗位丙", day=12, detail="   ", dedupe="empty")
        self.add_job(title="虚构岗位丁", day=13, detail="短", dedupe="short")
        original_list_jobs = database_list_jobs

        def with_duplicate(conn: sqlite3.Connection, **kwargs: object) -> list[dict[str, object]]:
            """为 DB 唯一键合同增加一行查询层重复，以验证语料去重逻辑。"""
            rows = original_list_jobs(conn, **kwargs)
            duplicate = dict(next(row for row in rows if row["dedupe_key"] == "same"))
            duplicate.update({"id": 100, "first_seen_at": "2026-01-11T12:00:00+08:00",
                              "last_seen_at": "2026-01-11T12:00:00+08:00", "title": "虚构重复岗位"})
            rows.append(duplicate)
            return rows

        with patch("market.corpus.list_jobs", side_effect=with_duplicate):
            result = select_corpus(self.db_path, CorpusFilter(min_text_chars=20))
        self.assertEqual(result.jobs_total, 4)
        self.assertEqual(result.duplicates_removed, 1)
        self.assertEqual(result.jobs_empty_text, 2)
        self.assertEqual(result.jobs_used, 1)
        self.assertEqual(result.records[0].title, "虚构重复岗位")

    def test_max_jobs_and_deterministic_order(self) -> None:
        """max_jobs 在排序与去重后限制输出，时间倒序且同时间主键升序。"""
        first = self.add_job(title="虚构岗位甲", day=15, detail="岗位描述" * 15, dedupe="a")
        second = self.add_job(title="虚构岗位乙", day=15, detail="岗位描述" * 15, dedupe="b")
        self.add_job(title="虚构岗位丙", day=14, detail="岗位描述" * 15, dedupe="c")
        result = select_corpus(self.db_path, CorpusFilter(max_jobs=2))
        self.assertEqual([record.job_id for record in result.records], [first, second])

    def test_preflight_statuses(self) -> None:
        """空池和不足二十条为 insufficient，一条为 single，二十条为 ok。"""
        empty = select_corpus(self.db_path, CorpusFilter())
        self.assertEqual(preflight(empty).status, "insufficient")
        single_record = self._result_with_count(1)
        self.assertEqual(preflight(single_record).status, "single")
        self.assertEqual(preflight(self._result_with_count(20)).status, "ok")

    def _result_with_count(self, count: int) -> CorpusResult:
        """构造指定规模的纯合成语料以覆盖阈值分支。"""
        from market.corpus import CorpusRecord
        records = tuple(CorpusRecord(i, str(i), "boss", "虚构岗位", "虚构机构", "虚构地区",
                         "虚构区间", f"2026-01-{(i % 28) + 1:02d}", "2026-01-01", "虚构描述" * 20)
                       for i in range(count))
        return CorpusResult(records, count, count, 0, 0, {"start": None, "end": None}, {}, CorpusFilter(), ())

    def test_database_is_read_only_and_missing_file_is_not_created(self) -> None:
        """查询开启 SQLite query_only，缺失数据库返回稳定错误且不创建文件。"""
        def read_and_probe(conn: sqlite3.Connection, **kwargs: object) -> list[dict[str, object]]:
            """验证语料查询连接已启用 query_only 且 SQLite 拒绝写入。"""
            self.assertEqual(conn.execute("PRAGMA query_only").fetchone()[0], 1)
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("INSERT INTO jobs (dedupe_key, title) VALUES ('forbidden', '虚构岗位')")
            return database_list_jobs(conn, **kwargs)

        with patch("market.corpus.list_jobs", side_effect=read_and_probe):
            result = select_corpus(self.db_path, CorpusFilter())
        self.assertIsNone(result.error)
        missing = Path(self.temp_dir.name) / "missing.sqlite3"
        unavailable = select_corpus(missing, CorpusFilter())
        self.assertEqual(unavailable.error, "database_unavailable")
        self.assertFalse(missing.exists())

    def test_jsonl_fields_and_order(self) -> None:
        """JSONL 每行字段顺序与 7.1 契约一致，重复序列化结果稳定。"""
        self.add_job(title="虚构后端工程师", day=10, detail="岗位描述" * 15, dedupe="a")
        result = select_corpus(self.db_path, CorpusFilter())
        output = to_jsonl(result)
        self.assertEqual(output, to_jsonl(result))
        parsed = json.loads(output.splitlines()[0])
        self.assertEqual(list(parsed), ["job_id", "dedupe_key", "platform", "title", "company", "location",
                                        "salary", "first_seen_at", "last_seen_at", "detail_text"])


if __name__ == "__main__":
    unittest.main()
