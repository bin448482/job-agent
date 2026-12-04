"""验证 BOSS 页面识别、共享 trace 与动作失败合同。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from boss import BossActions, PageKind
from device.interface import ForegroundApp
from device.trace import TraceContext


class _FakeDevice:
    """提供纯内存的 D1 读取结果和父操作记录。"""

    def __init__(self, trace: TraceContext, ui_xml: str, package: str = "com.hpbr.bosszhipin") -> None:
        """保存合成页面和测试用 trace。"""

        self.trace = trace
        self.device_alias = "device-test"
        self.ui_xml = ui_xml
        self.package = package
        self.parents: list[str | None] = []

    def get_foreground_app(
        self, *, timeout_s: float, parent_operation_id: str | None = None
    ) -> ForegroundApp:
        """返回合成前台并记录导航动作的父 ID。"""

        self.parents.append(parent_operation_id)
        return ForegroundApp(self.package, ".MainActivity")

    def dump_ui(self, *, timeout_s: float, parent_operation_id: str | None = None) -> str:
        """返回合成 UI XML 并记录导航动作的父 ID。"""

        self.parents.append(parent_operation_id)
        return self.ui_xml


class BossNavigationBaselineTests(unittest.TestCase):
    """覆盖 B0 公共合同的离线页面识别和日志关联。"""

    def test_inspect_page_classifies_detail_without_retaining_page_text(self) -> None:
        """职位详情识别返回稳定标记而不保留职位正文，并关联 D1 子操作。"""

        xml = (
            '<hierarchy><node text="职位描述"/><node text="任职要求"/>'
            '<node text="薪资 20-30K"/><node text="公司与职位测试原文"/>'
            "</hierarchy>"
        )
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("boss_baseline", log_dir=log_dir)
            device = _FakeDevice(trace, xml)
            page = BossActions(device).inspect_page(timeout_s=2.0)
            records = [
                json.loads(line)
                for line in Path(trace.log_path).read_text(encoding="utf-8").splitlines()
            ]

        self.assertEqual(page.kind, PageKind.JOB_DETAIL)
        self.assertEqual(page.markers, ("job_detail_marker",))
        self.assertEqual(device.parents, ["op-1", "op-1"])
        self.assertNotIn("公司与职位测试原文", repr(page))
        self.assertNotIn("公司与职位测试原文", repr(records))
        self.assertEqual(
            [record["operation"] for record in records if record["event"] == "start"],
            ["boss.inspect_page"],
        )


if __name__ == "__main__":
    unittest.main()
