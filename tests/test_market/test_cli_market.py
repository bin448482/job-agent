"""验证正式 market analyze 编排只使用临时库和合成模型响应。"""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from config import Settings
from tests.support.database import initialized_db
from cli.commands.market import market_analyze, market_verify_html


class MarketCliTests(unittest.TestCase):
    """以临时业务库、画像和 fake transport 覆盖 CLI 成功与阻断路径。"""

    def setUp(self) -> None:
        """创建隔离的 SQLite、数据输出和虚构画像。"""
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db = self.root / "synthetic.sqlite3"
        self.conn = initialized_db(self.db)
        self.profile = self.root / "profile.json"
        self.profile.write_text(json.dumps({
            "schema_version": 1,
            "source": {"kind": "fact_list_markdown", "revision": 1},
            "identity": {"disclosure": "虚构示例身份", "first_reply_order": "answer_then_disclose"},
            "keeps_contact": False,
            "facts": [{"id": "fake_fact", "topic": "虚构技能", "text": "虚构经历描述",
                       "handling": "answerable", "source_revision": 1, "section": "skill"}],
        }), encoding="utf-8")
        for index in range(20):
            stamp = f"2026-01-{(index % 28) + 1:02d}T12:00:00+08:00"
            self.conn.execute(
                """INSERT INTO jobs (dedupe_key, platform, title, company, location, salary,
                   detail_text, first_seen_at, last_seen_at) VALUES (?, 'boss', ?, ?, ?, NULL, ?, ?, ?)""",
                (f"fake-{index}", "虚构后端岗位", "虚构机构", "虚构地区", "虚构要求" * 20, stamp, stamp),
            )
        self.conn.commit()
        self.settings = Settings(db_path=str(self.db), llm_base_url="https://example.invalid/v1",
                                 llm_model="synthetic", llm_api_key="synthetic-key")
        self.args = type("Args", (), {"db": str(self.db), "profile": str(self.profile), "title_contains": [],
                                      "platform": None, "since": None, "until": None,
                                      "location_contains": None, "max_jobs": None, "out": str(self.root / "reports"),
                                      "refresh_extractions": False, "probe_llm": False,
                                      "html_style": "default"})()

    def tearDown(self) -> None:
        """关闭合成 SQLite 并清理临时文件。"""
        self.conn.close()
        self.temp.cleanup()

    @staticmethod
    def envelope(content: str) -> bytes:
        """把模型正文包进标准 choices 封套。"""

        return json.dumps({"choices": [{"message": {"content": content}}]}).encode("utf-8")

    @staticmethod
    def sse(content: str) -> bytes:
        """把模型正文包成单块 SSE 增量，模拟流式页面生成。"""

        event = json.dumps({"choices": [{"delta": {"content": content}}]}, ensure_ascii=False)
        return ("data: " + event + "\n\ndata: [DONE]\n\n").encode("utf-8")

    @classmethod
    def model_html_page(cls, body: bytes) -> str:
        """按摘要生成最小可校验页面，模拟模型自己设计的 HTML 输出。"""

        request = json.loads(body)
        text = request["messages"][1]["content"]
        brief = json.loads(text[text.index("{"):])
        sections = ("0. 样本说明", "1. 需求分布", "2. 常见组合", "3. 时间变化",
                    "4. 薪资 / 级别 / 领域", "5. 你的位置", "6. 优先补强",
                    "7. 简历调整方向", "8. 局限与下一步")
        return ("<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\"><title>虚构报告</title>"
                "<style>body{font-family:sans-serif}</style></head><body>"
                + "".join(f"<h2>{name}</h2>" for name in sections)
                + f"<pre>{json.dumps(brief, ensure_ascii=False)}</pre></body></html>")

    def transport_for(self, *, failures: int = 0, extraction_count: int = 20):
        """返回固定抽取、画像映射与页面设计的 OpenAI-compatible 合成响应。"""
        calls = {"count": 0}

        def transport(_url, _headers, body, _timeout):
            """按请求内容区分页面设计调用，其余按调用序号返回合成抽取/映射。"""
            if "统计摘要如下" in body.decode("utf-8", "ignore"):
                return 200, self.sse(self.model_html_page(body))
            calls["count"] += 1
            if calls["count"] <= failures:
                return 503, b"{}"
            value = ({"requirements": [{"tag": "backend_api", "type": "must", "evidence_quote": "虚构要求"}]}
                     if calls["count"] <= extraction_count else {"tags": []})
            return 200, self.envelope(json.dumps(value, ensure_ascii=False))
        return transport

    def invoke(self, *, transport=None, data_root=None, enforce_ignored=False) -> tuple[int, dict[str, object], str]:
        """执行命令并捕获仅用于断言的标准输出。"""
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = market_analyze(self.args, settings=self.settings,
                                  transport=transport or self.transport_for(), now=datetime(2026, 2, 1, 12),
                                  enforce_ignored=enforce_ignored,
                                  data_root=data_root or self.root / "data")
        line = output.getvalue().strip()
        return code, json.loads(line), line

    def test_success_writes_report_artifacts_and_redacts_stdout(self) -> None:
        """批量分析可写 Markdown/HTML 报告与运行产物，stdout 不包含职位和画像正文。"""
        code, payload, line = self.invoke(transport=self.transport_for(), data_root=self.root / "data")
        self.assertEqual(code, 0)
        self.assertEqual(payload["status"], "ok")
        self.assertTrue((Path(self.args.out) / Path(str(payload["report"])).name).is_file())
        html_path = Path(self.args.out) / Path(str(payload["report_html"])).name
        self.assertEqual(html_path.suffix, ".html")
        self.assertEqual(payload["html_style"], "default")
        self.assertIsNone(payload["html_style_error"])
        html = html_path.read_text(encoding="utf-8")
        self.assertTrue(html.startswith("<!DOCTYPE html>"))
        self.assertIn("1. 需求分布", html)
        self.assertNotIn("虚构要求", html)
        self.assertNotIn("虚构经历描述", html)
        run_dir = self.root / "data" / "market" / str(payload["run_id"])
        self.assertTrue(all((run_dir / name).is_file() for name in (
            "corpus.jsonl", "extractions.jsonl", "stats.json", "profile_tags.json", "gaps.json")))
        self.assertNotIn("虚构要求", line)
        self.assertNotIn("虚构经历描述", line)

    def test_html_style_omitted_uses_program_template(self) -> None:
        """未传 --html-style 时走程序模板，不调用页面模型、不写摘要或目标路径。"""
        fields = ("db", "profile", "title_contains", "platform", "since", "until",
                  "location_contains", "max_jobs", "out", "refresh_extractions", "probe_llm")
        self.args = type("Args", (), {name: getattr(self.args, name) for name in fields})()
        base = self.transport_for()

        def transport(url, headers, body, timeout):
            """拒绝页面设计调用，其余合成抽取和映射请求正常返回。"""
            if "统计摘要如下" in body.decode("utf-8", "ignore"):
                raise AssertionError("default 模式不得调用页面设计模型")
            return base(url, headers, body, timeout)

        code, payload, _ = self.invoke(transport=transport)
        self.assertEqual((code, payload["html_style"], payload["html_style_error"]), (0, "default", None))
        self.assertIsNone(payload["html_brief"])
        self.assertIsNone(payload["html_target"])
        self.assertFalse(list(Path(self.args.out).glob("*.brief.json")))
        html = (Path(self.args.out) / Path(str(payload["report_html"])).name).read_text(encoding="utf-8")
        self.assertTrue(html.startswith("<!DOCTYPE html>"))
        self.assertIn("<svg", html)
        self.assertIn("后端接口", html)
        self.assertIn('<h2 id="s2">2. 常见组合</h2>', html)
        self.assertNotIn("<script", html)

    def test_model_html_falls_back_when_output_invalid(self) -> None:
        """模型页面不合格时回退程序模板并披露稳定原因。"""
        self.args.html_style = "model"
        base = self.transport_for()

        def transport(url, headers, body, timeout):
            """页面设计请求返回不合格页面，其余请求沿用合成响应。"""
            if "统计摘要如下" in body.decode("utf-8", "ignore"):
                return 200, self.sse("<html><body>缺少必需内容</body></html>")
            return base(url, headers, body, timeout)

        code, payload, _ = self.invoke(transport=transport)
        self.assertEqual(code, 0)
        self.assertEqual((payload["html_style"], payload["html_style_error"]),
                         ("fallback", "html_not_document"))
        html = (Path(self.args.out) / Path(str(payload["report_html"])).name).read_text(encoding="utf-8")
        self.assertIn("<svg", html)

    def test_agent_style_returns_brief_and_defers_html(self) -> None:
        """agent 模式写摘要与目标路径，不调用页面模型也不落 HTML。"""
        self.args.html_style = "agent"
        base = self.transport_for()

        def transport(url, headers, body, timeout):
            """页面设计请求在 agent 模式下不应出现。"""
            if "统计摘要如下" in body.decode("utf-8", "ignore"):
                raise AssertionError("agent 模式不得调用页面设计模型")
            return base(url, headers, body, timeout)

        code, payload, _ = self.invoke(transport=transport)
        self.assertEqual(code, 0)
        self.assertEqual((payload["html_style"], payload["html_style_error"]), ("agent", None))
        self.assertIsNone(payload["report_html"])
        target = Path(self.args.out) / Path(str(payload["html_target"])).name
        self.assertEqual(target.suffix, ".html")
        self.assertFalse(target.exists())
        brief = json.loads(
            (Path(self.args.out) / Path(str(payload["html_brief"])).name).read_text(encoding="utf-8"))
        self.assertIn("tags", brief)
        self.assertIn("gaps", brief)
        self.assertIn("glossary", brief)
        self.assertIn("display", brief)
        self.assertIn("pair_insights", brief)

    def test_html_verify_accepts_valid_page_and_rejects_incomplete_page(self) -> None:
        """外部页面按摘要校验：完整页面通过，缺章节返回稳定原因。"""
        self.args.html_style = "agent"
        code, payload, _ = self.invoke()
        self.assertEqual(code, 0)
        brief_path = Path(self.args.out) / Path(str(payload["html_brief"])).name
        target = Path(self.args.out) / Path(str(payload["html_target"])).name
        brief = json.loads(brief_path.read_text(encoding="utf-8"))
        sections = ("0. 样本说明", "1. 需求分布", "2. 常见组合", "3. 时间变化",
                    "4. 薪资 / 级别 / 领域", "5. 你的位置", "6. 优先补强",
                    "7. 简历调整方向", "8. 局限与下一步")
        facts = [str(brief["meta"][name]) for name in (
            "jobs_total", "jobs_used", "extraction_succeeded", "extraction_failed",
            "empty_text", "duplicates_removed", "high_demand_threshold")]
        facts += [item["tag"] for item in brief["tags"]]
        facts += [item["pair"] for item in brief["pairs"]]
        facts += [item["tag"] for item in brief["gaps"]] + [item["priority"] for item in brief["gaps"]]
        page = ("<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\"></head><body>"
                + "".join(f"<h2>{name}</h2>" for name in sections)
                + "<p>" + " ".join(facts) + "</p></body></html>")
        target.write_text(page, encoding="utf-8")
        args = type("Args", (), {"brief": str(brief_path), "html": str(target)})()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            verified = market_verify_html(args)
        result = json.loads(output.getvalue().strip())
        self.assertEqual((verified, result["status"], result["reason"]), (0, "ok", None))
        target.write_text(page.replace("<h2>1. 需求分布</h2>", ""), encoding="utf-8")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            rejected = market_verify_html(args)
        result = json.loads(output.getvalue().strip())
        self.assertEqual((rejected, result["status"], result["reason"]),
                         (1, "invalid", "html_missing_section"))

    def test_subthreshold_extraction_failure_is_disclosed_and_excluded_from_counts(self) -> None:
        """低于失败门槛的抽取失败会进入披露，但不参与成功标签数或趋势。"""
        code, payload, line = self.invoke(transport=self.transport_for(failures=1), data_root=self.root / "data")
        self.assertEqual(code, 0)
        self.assertEqual(payload["failed_jobs"], 1)
        self.assertEqual(payload["error_codes"], ["llm_http_error"])
        self.assertEqual(len(payload["error_codes"]), len(set(payload["error_codes"])))
        self.assertEqual(json.loads(line)["failed_jobs"], 1)
        report = (Path(self.args.out) / Path(str(payload["report"])).name).read_text(encoding="utf-8")
        self.assertIn("抽取成功 19，抽取失败 1", report)
        self.assertIn("llm_http_error", report)
        self.assertIn("时间桶只统计抽取成功的岗位", report)
        run_dir = self.root / "data" / "market" / str(payload["run_id"])
        stats = json.loads((run_dir / "stats.json").read_text(encoding="utf-8"))
        self.assertEqual(stats["extraction"]["succeeded"], 19)
        self.assertEqual(stats["extraction"]["failed_jobs"], 1)
        demand = next(item for item in stats["tags"] if item["tag"] == "backend_api")
        self.assertEqual(demand["job_count"], 19)
        self.assertEqual(demand["share"], 0.95)
        extractions = [json.loads(row) for row in (run_dir / "extractions.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(extractions), 19)

    def test_insufficient_sample_and_missing_database(self) -> None:
        """不足样本和缺失数据库分别返回稳定错误且不生成报告。"""
        self.conn.execute("DELETE FROM jobs")
        self.conn.commit()
        code, payload, _ = self.invoke()
        self.assertEqual((code, payload["error_codes"]), (1, ["insufficient_sample"]))
        self.args.db = str(self.root / "missing.sqlite3")
        code, payload, _ = self.invoke()
        self.assertEqual((code, payload["error_codes"]), (1, ["database_unavailable"]))
        self.assertFalse((self.root / "missing.sqlite3").exists())

    def test_invalid_filter_is_a_parameter_error(self) -> None:
        """非法 ISO 筛选值返回参数错误退出码，不访问模型。"""
        self.args.since = "not-an-iso-date"
        code, payload, _ = self.invoke()
        self.assertEqual((code, payload["error_codes"]), (2, ["invalid_time_filter"]))

    def test_single_job_uses_single_report_and_never_market_tables(self) -> None:
        """单条有效样本使用单 JD 模板而不产生统计 JSON。"""
        self.conn.execute("DELETE FROM jobs WHERE id > 1")
        self.conn.commit()
        transport = self.transport_for(extraction_count=1)
        code, payload, _ = self.invoke(transport=transport)
        self.assertEqual(code, 0)
        report = (Path(self.args.out) / Path(str(payload["report"])).name).read_text(encoding="utf-8")
        self.assertIn("JD 要求清单", report)
        self.assertNotIn("需求分布", report)
        self.assertIsNone(payload["report_html"])
        run_dir = self.root / "data" / "market" / str(payload["run_id"])
        self.assertTrue((run_dir / "stats.json").is_file())
        self.assertTrue((run_dir / "profile_tags.json").is_file())
        self.assertTrue((run_dir / "gaps.json").is_file())

    def test_extraction_failure_threshold_and_profile_missing(self) -> None:
        """达到百分之十抽取失败阈值阻断报告，画像缺失返回稳定码。"""
        code, payload, _ = self.invoke(transport=self.transport_for(failures=2))
        self.assertEqual((code, payload["error_codes"]), (1, ["extraction_failed", "llm_http_error"]))
        self.args.profile = str(self.root / "absent-profile.json")
        code, payload, _ = self.invoke()
        self.assertEqual((code, payload["error_codes"]), (2, ["profile_missing"]))

    def test_report_ignore_guard_blocks_output(self) -> None:
        """生产忽略检查失败时不写报告或运行目录。"""
        code, payload, _ = self.invoke(transport=self.transport_for(), enforce_ignored=True)
        self.assertEqual((code, payload["error_codes"]), (1, ["report_path_not_ignored"]))
        self.assertFalse((self.root / "reports").exists())

    def mapping_transport(self, *, invalid_maps: int):
        """为每个虚构 JD 返回有效抽取，并按次数返回画像映射与页面设计结果。"""
        calls = {"extract": 0, "map": 0, "html": 0}

        def transport(_url, _headers, body, _timeout):
            """依据请求任务字段区分抽取、画像映射与页面设计调用。"""
            if "统计摘要如下" in body.decode("utf-8", "ignore"):
                calls["html"] += 1
                return 200, self.sse(self.model_html_page(body))
            request = json.loads(body)
            user_content = request["messages"][1]["content"]
            if isinstance(user_content, list):
                user_content = user_content[0]["text"]
            if '"jd_text"' in user_content:
                calls["extract"] += 1
                value = {"requirements": [{"tag": "backend_api", "type": "must", "evidence_quote": "虚构要求"}]}
            else:
                calls["map"] += 1
                value = ({"tags": [{"tag": "backend_api", "fact_ids": ["unknown_fact"], "strength": "strong"}]}
                         if calls["map"] <= invalid_maps else
                         {"tags": [{"tag": "backend_api", "fact_ids": ["fake_fact"], "strength": "strong"}]})
            return 200, self.envelope(json.dumps(value, ensure_ascii=False))

        return transport, calls

    def test_extractions_are_cached_before_profile_mapping_failure(self) -> None:
        """画像映射连续失败后仍保留抽取缓存，后续运行只重试映射。"""
        self.args.html_style = "model"
        transport, calls = self.mapping_transport(invalid_maps=2)
        data_root = self.root / "data"
        code, payload, _ = self.invoke(transport=transport, data_root=data_root)
        self.assertEqual((code, payload["error_codes"], payload["insufficient_reasons"]),
                         (1, ["profile_tag_map_failed"], ["profile_tag_map_invalid"]))
        cache_path = data_root / "market" / "cache" / "extractions.jsonl"
        cached = [json.loads(row) for row in cache_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(cached), 20)
        self.assertEqual(calls, {"extract": 20, "map": 2, "html": 0})

        transport, calls = self.mapping_transport(invalid_maps=0)
        code, payload, _ = self.invoke(transport=transport, data_root=data_root)
        self.assertEqual((code, payload["status"]), (0, "ok"))
        self.assertEqual(calls, {"extract": 0, "map": 1, "html": 1})

    def test_profile_map_cache_hit_refresh_and_independent_extraction_refresh(self) -> None:
        """画像映射复用、显式刷新及抽取刷新各自只影响对应缓存。"""
        self.args.html_style = "model"
        data_root = self.root / "data"
        transport, calls = self.mapping_transport(invalid_maps=0)
        code, payload, _ = self.invoke(transport=transport, data_root=data_root)
        self.assertEqual((code, payload["profile_map_source"]), (0, "fresh"))
        cache_path = data_root / "market" / "cache" / "profile_tags.jsonl"
        record = json.loads(cache_path.read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(record["generated_at"], "2026-02-01T12:00:00")
        self.assertEqual(record["profile_revision"], payload["profile_revision"])
        self.assertEqual(record["taxonomy_version"], payload["taxonomy_version"])
        self.assertEqual(record["entries_hash"], "sha256:" + record["cache_key"].rsplit(":", 1)[-1])
        self.assertEqual(calls, {"extract": 20, "map": 1, "html": 1})

        transport, calls = self.mapping_transport(invalid_maps=0)
        code, payload, _ = self.invoke(transport=transport, data_root=data_root)
        report = (Path(self.args.out) / Path(str(payload["report"])).name).read_text(encoding="utf-8")
        self.assertEqual((code, payload["profile_map_source"], calls), (0, "cache", {"extract": 0, "map": 0, "html": 1}))
        self.assertIn("画像映射：缓存命中", report)

        self.args.refresh_extractions = True
        transport, calls = self.mapping_transport(invalid_maps=0)
        code, payload, _ = self.invoke(transport=transport, data_root=data_root)
        self.assertEqual((code, payload["profile_map_source"], calls), (0, "cache", {"extract": 20, "map": 0, "html": 1}))
        self.args.refresh_extractions = False

        self.args.refresh_profile_map = True
        transport, calls = self.mapping_transport(invalid_maps=0)
        code, payload, _ = self.invoke(transport=transport, data_root=data_root)
        self.assertEqual((code, payload["profile_map_source"], calls), (0, "fresh", {"extract": 0, "map": 1, "html": 1}))
        self.assertEqual(payload["profile_revision"], 1)
        self.assertEqual(payload["taxonomy_version"], "v0")

    def test_profile_content_change_invalidates_map_and_failure_preserves_cache(self) -> None:
        """画像事实变化触发重映射，刷新失败保留原缓存且不写新报告。"""
        data_root = self.root / "data"
        transport, _ = self.mapping_transport(invalid_maps=0)
        code, _, _ = self.invoke(transport=transport, data_root=data_root)
        self.assertEqual(code, 0)
        cache_path = data_root / "market" / "cache" / "profile_tags.jsonl"
        previous_cache = cache_path.read_bytes()
        profile_data = json.loads(self.profile.read_text(encoding="utf-8"))
        profile_data["facts"][0]["text"] = "更新后的虚构经历描述"
        self.profile.write_text(json.dumps(profile_data), encoding="utf-8")
        transport, calls = self.mapping_transport(invalid_maps=0)
        code, payload, _ = self.invoke(transport=transport, data_root=data_root)
        self.assertEqual((code, payload["profile_map_source"], calls["map"]), (0, "fresh", 1))
        refreshed_cache = cache_path.read_bytes()
        self.assertNotEqual(previous_cache, refreshed_cache)

        self.args.refresh_profile_map = True
        self.args.out = str(self.root / "failed-reports")
        transport, calls = self.mapping_transport(invalid_maps=2)
        code, payload, _ = self.invoke(transport=transport, data_root=data_root)
        self.assertEqual((code, payload["error_codes"], calls["map"]),
                         (1, ["profile_tag_map_failed"], 2))
        self.assertEqual(cache_path.read_bytes(), refreshed_cache)
        self.assertFalse(list(Path(self.args.out).glob("*.md")))

    def test_profile_mapping_retries_once_and_fails_without_report_after_second_error(self) -> None:
        """映射无效响应只重试一次，重试成功或失败均保持边界。"""
        transport, calls = self.mapping_transport(invalid_maps=1)
        code, payload, _ = self.invoke(transport=transport)
        self.assertEqual((code, payload["status"]), (0, "ok"))
        self.assertEqual(calls["map"], 2)

        failing_transport, failing_calls = self.mapping_transport(invalid_maps=2)
        self.args.out = str(self.root / "failed-reports")
        code, payload, _ = self.invoke(transport=failing_transport, data_root=self.root / "other-data")
        self.assertEqual((code, payload["error_codes"], payload["insufficient_reasons"]),
                         (1, ["profile_tag_map_failed"], ["profile_tag_map_invalid"]))
        self.assertEqual(failing_calls["map"], 2)
        self.assertFalse(list(Path(self.args.out).glob("*.md")))


if __name__ == "__main__":
    unittest.main()
