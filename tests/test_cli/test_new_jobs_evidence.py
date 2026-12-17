"""验证正式 new-jobs CLI 的 --evidence-dir 能传到 B1 open_job 并留下配对取证。"""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from actions.boss import BossActions
from actions.boss.messages import ConversationRef, ConversationStartResult, SendTextResult
from actions.boss.types import BossActionError, JobsSource, PageKind, PageState
from cli.commands.new_jobs import new_jobs_command
from config.settings import Settings
from actions.device.interface import DeviceState, ForegroundApp, ScreenSize
from actions.device.trace import TraceContext


_PACKAGE = "com.hpbr.bosszhipin"
_RID = f"{_PACKAGE}:id/"


def _text_node(resource_id: str, text: str, *, bounds: str | None = None) -> str:
    """构造不含真实资料的合成显示节点。"""

    bounds_attr = f' bounds="{bounds}"' if bounds else ""
    return (
        f'<node class="android.widget.TextView" resource-id="{_RID}{resource_id}" '
        f'text="{text}"{bounds_attr}/>'
    )


def _list_xml() -> str:
    """构造可识别的新职位列表，含真机卡片外层结构与公司点击区域。"""

    return (
        '<hierarchy>'
        f'<node resource-id="{_RID}tv_tab_name" text="新职位"/>'
        f'<node class="androidx.recyclerview.widget.RecyclerView" resource-id="{_RID}recycler_view" '
        'scrollable="true" bounds="[0,100][1080,2218]">'
        '<node class="android.widget.LinearLayout" clickable="true" bounds="[0,200][1080,700]">'
        f'<node resource-id="{_RID}cl_card_container"/>'
        f'<node resource-id="{_RID}boss_job_card_view"/>'
        f'{_text_node("tv_position_name", "合成职位")}'
        f'{_text_node("tv_salary_statue", "20-30K")}'
        f'{_text_node("tv_company_name", "合成公司", bounds="[40,260][500,320]")}'
        f'{_text_node("tv_employer", "合成招聘者")}'
        '</node></node></hierarchy>'
    )


def _detail_xml(*, description: str, include_title: bool = True) -> str:
    """构造合成详情页，仅用于验证取证配对，不代表真实 JD。"""

    title = _text_node("tv_job_name", "合成职位") if include_title else ""
    return (
        '<hierarchy>'
        f'<node class="androidx.recyclerview.widget.RecyclerView" resource-id="{_RID}rv_list" '
        'scrollable="true" bounds="[0,0][1080,2165]">'
        + title
        + _text_node("tv_job_salary", "20-30K")
        + _text_node("tv_com_name", "合成公司")
        + _text_node("tv_required_location", "合成地点")
        + _text_node("tv_required_work_exp", "合成经验")
        + _text_node("tv_required_degree", "合成学历")
        + _text_node("tv_boss_name", "合成招聘者")
        + _text_node("tv_description", description)
        + '</node><node resource-id="' + _RID + 'btn_chat" text="立即沟通"/></hierarchy>'
    )


class _FakeDevice:
    """用内存合成页面模拟一次 CLI 读取、点击和详情滚动，不连接手机。"""

    def __init__(self, log_dir: str, pages: list[str], activities: list[str]) -> None:
        """保存页面序列、合成 trace 和调用记录。"""

        self.trace = TraceContext.create("cli_evidence_test", log_dir=log_dir)
        self.device_alias = "synthetic-device"
        self.pages = pages
        self.activities = activities
        self.index = 0
        self.calls: list[tuple[str, tuple[object, ...]]] = []

    def _advance(self) -> None:
        """进入下一张合成页面；末尾保持不变。"""

        self.index = min(self.index + 1, len(self.pages) - 1)

    def get_state(self, *, timeout_s: float = 5.0) -> DeviceState:
        """返回合成设备为 ready。"""

        self.calls.append(("state", (timeout_s,)))
        return DeviceState.READY

    def get_foreground_app(
        self, *, timeout_s: float = 5.0, parent_operation_id: str | None = None
    ) -> ForegroundApp:
        """返回当前合成 BOSS Activity。"""

        self.calls.append(("foreground", (timeout_s,)))
        return ForegroundApp(_PACKAGE, self.activities[self.index])

    def dump_ui(self, *, timeout_s: float = 5.0, parent_operation_id: str | None = None) -> str:
        """返回当前合成 XML。"""

        self.calls.append(("dump_ui", (timeout_s,)))
        return self.pages[self.index]

    def get_screen_size(
        self, *, timeout_s: float = 5.0, parent_operation_id: str | None = None
    ) -> ScreenSize:
        """返回合成屏幕尺寸。"""

        self.calls.append(("screen_size", (timeout_s,)))
        return ScreenSize(1080, 2400)

    def screenshot(
        self, *, timeout_s: float = 5.0, parent_operation_id: str | None = None
    ) -> bytes:
        """返回合成 PNG 字节。"""

        self.calls.append(("screenshot", (timeout_s,)))
        return b"\x89PNG\r\n\x1a\nsynthetic"

    def tap(
        self, x: int, y: int, *, timeout_s: float = 5.0,
        parent_operation_id: str | None = None,
    ) -> None:
        """记录点击并进入合成详情页。"""

        self.calls.append(("tap", (x, y, timeout_s)))
        self._advance()

    def swipe(
        self, x1: int, y1: int, x2: int, y2: int, duration_ms: int, *,
        timeout_s: float = 5.0, parent_operation_id: str | None = None,
    ) -> None:
        """记录详情滚动并切换到下一个合成视口。"""

        self.calls.append(("swipe", (x1, y1, x2, y2, duration_ms)))
        self._advance()


class NewJobsEvidenceCliTests(unittest.TestCase):
    """验证 CLI 参数、批次入口和 B1 取证文件按同一操作链对应。"""

    def test_unverified_send_pauses_and_records_trace_availability(self) -> None:
        """发送未确认时记录实际 trace 状态并暂停，避免未定义变量掩盖结果或重发。"""

        for status in ("not_performed", "unknown", "performed"):
            for trace_available in (True, False):
                with self.subTest(status=status, trace_available=trace_available), tempfile.TemporaryDirectory() as directory:
                    db_path = Path(directory) / "synthetic.sqlite3"
                    settings = Settings(db_path=str(db_path), trace_log_dir=directory)
                    device = _FakeDevice(
                        directory,
                        [_list_xml(), _detail_xml(description="合成描述")],
                        [".GeekInteractAllActivity", ".BossJobPagerActivity"],
                    )
                    if not trace_available:
                        device.trace = TraceContext("synthetic_unavailable", None)
                    page = PageState(PageKind.CHAT, package=_PACKAGE)
                    started = ConversationStartResult(
                        ConversationRef(contact="合成招聘者", company="合成公司"),
                        "new_contact", (), page,
                    )
                    sent = SendTextResult(status, None, 0, "not_needed", "not_needed", page)

                    def open_jobs(actions, source, *, timeout_s):
                        """直接进入合成新职位列表，沿用真实列表和详情解析。"""

                        actions._jobs_source = JobsSource.NEW_NOTICE
                        return PageState(PageKind.JOBS, package=_PACKAGE, source=JobsSource.NEW_NOTICE)

                    args = SimpleNamespace(
                        settings=settings, serial="synthetic", max_seconds=600,
                        manual=True, evidence_dir=None,
                    )
                    with (
                        patch("cli.commands.new_jobs._load_profile", return_value=None),
                        patch("cli.commands.new_jobs.AndroidAdbDevice", return_value=device),
                        patch.object(BossActions, "open_jobs", open_jobs),
                        patch.object(BossActions, "start_conversation", return_value=started),
                        patch.object(BossActions, "send_text", return_value=sent) as send,
                        patch("sys.stdout", new_callable=StringIO) as output,
                    ):
                        exit_code = new_jobs_command(args)
                    result = json.loads(output.getvalue())
                    self.assertEqual(exit_code, 1)
                    self.assertEqual(result["status"], "paused")
                    self.assertEqual(result["reason"], "send_not_verified")
                    self.assertEqual(result["greetings_sent"], 0)
                    send.assert_called_once()
                    with closing(sqlite3.connect(db_path)) as connection:
                        decision = connection.execute(
                            "SELECT action_result, decision_value FROM workflow_decisions WHERE decision_type = 'send_text'"
                        ).fetchone()
                    self.assertEqual(decision[0], "unknown" if status == "unknown" else "failed")
                    value = json.loads(decision[1])
                    if trace_available:
                        self.assertNotIn("device_trace", value)
                    else:
                        self.assertEqual(value["device_trace"], {
                            "available": False, "error": "trace_create_failed",
                        })

    def test_evidence_dir_reaches_open_job_and_writes_paired_attempt_files(self) -> None:
        """--evidence-dir 经正式 CLI 进入 open_job，并保存前后 XML/截图/矩形/点击点。"""

        with tempfile.TemporaryDirectory() as log_dir:
            settings = Settings(
                db_path=":memory:",
                trace_log_dir=log_dir,
                default_timeout_s=5.0,
                batch_size=5,
                daily_job_limit=10,
                job_cooldown_minutes=30,
            )
            args = SimpleNamespace(
                settings=settings,
                serial="synthetic",
                max_seconds=600,
                manual=True,
                evidence_dir=log_dir,
            )
            device = _FakeDevice(
                log_dir,
                [
                    _list_xml(),
                    _detail_xml(description="合成描述甲乙丙"),
                    _detail_xml(description="丙丁戊", include_title=False),
                ],
                [".GeekInteractAllActivity", ".BossJobPagerActivity", ".BossJobPagerActivity"],
            )

            def open_jobs(self, source, *, timeout_s):
                """替代通知导航，直接返回已核验的合成新职位列表来源。"""

                self._jobs_source = JobsSource.NEW_NOTICE
                return PageState(
                    PageKind.JOBS, package=_PACKAGE,
                    activity=".GeekInteractAllActivity", source=JobsSource.NEW_NOTICE,
                )

            def start_conversation(self, ref, *, timeout_s):
                """在 open_job 取证完成后以无副作用身份错误停止批次。"""

                raise BossActionError(
                    reason="identity_mismatch", page=None, trace_id=None,
                    operation_id="synthetic-start", effect_may_have_occurred=False,
                )

            with (
                patch("cli.commands.new_jobs._load_profile", return_value=None),
                patch("cli.commands.new_jobs.AndroidAdbDevice", return_value=device),
                patch.object(BossActions, "open_jobs", open_jobs),
                patch.object(BossActions, "start_conversation", start_conversation),
                patch("sys.stdout", new_callable=StringIO) as output,
            ):
                exit_code = new_jobs_command(args)

            result = json.loads(output.getvalue().strip())
            evidence_files = sorted(Path(log_dir).glob("*-attempt1.json"))

            self.assertEqual(exit_code, 1)
            self.assertEqual(result["status"], "paused")
            self.assertEqual(result["reason"], "identity_mismatch")
            self.assertEqual(result["jobs_saved"], 1)
            self.assertEqual(result["contacts_started"], 0)
            self.assertEqual(result["greetings_sent"], 0)
            self.assertEqual(len(evidence_files), 1)

            payload = json.loads(evidence_files[0].read_text(encoding="utf-8"))
            prefix = evidence_files[0].name.removesuffix(".json")
            evidence_dir = evidence_files[0].parent
            self.assertEqual(evidence_files[0].name, f"{payload['operation_id']}-attempt1.json")
            self.assertEqual(payload["attempt"], 1)
            self.assertEqual(payload["phase"], "after")
            self.assertEqual(payload["outcome"], "opened")
            self.assertEqual(payload["tap"], [270, 290])
            self.assertEqual(payload["card_bounds"], [0, 200, 1080, 700])
            self.assertEqual(payload["target_bounds"], [40, 260, 500, 320])
            self.assertEqual(payload["container_bounds"], [0, 100, 1080, 2218])
            self.assertTrue((evidence_dir / f"{prefix}-before.png").is_file())
            self.assertTrue((evidence_dir / f"{prefix}-after.png").is_file())
            before_xml = (evidence_dir / f"{prefix}-before.xml").read_text(encoding="utf-8")
            after_xml = (evidence_dir / f"{prefix}-after.xml").read_text(encoding="utf-8")
            self.assertIn("合成职位", before_xml)
            self.assertIn("合成描述甲乙丙", after_xml)
            annotation = (evidence_dir / f"{prefix}-before.html").read_text(encoding="utf-8")
            self.assertIn("left:270px", annotation)
            self.assertEqual([name for name, _ in device.calls].count("tap"), 1)


if __name__ == "__main__":
    unittest.main()
