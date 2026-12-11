"""Markdown 简历确定性解析为候选 ResumeData 的合成合同测试。"""

import unittest

from llm.resume_import import parse_resume_markdown, section_for_heading


class ResumeImportTests(unittest.TestCase):
    """标题合同、稳定键、顺序与联系方式拒绝的解析测试。"""

    def test_section_mapping_prefers_project_over_experience(self):
        """项目经历应归 project 而非泛化的 experience。"""

        self.assertEqual(section_for_heading("项目经历"), "project")
        self.assertEqual(section_for_heading("工作经历"), "experience")
        self.assertEqual(section_for_heading("教育背景"), "education")
        self.assertEqual(section_for_heading("专业技能"), "skill")
        self.assertEqual(section_for_heading("荣誉奖项"), "award")
        self.assertEqual(section_for_heading("随便标题"), "other")

    def test_parses_headings_lists_paragraphs_and_continuations(self):
        """列表项、缩进续行与段落按标题合同拆条并赋予板块内顺序。"""

        data = parse_resume_markdown(
            "# 求职目标\n"
            "后端开发，关注服务稳定性。\n\n"
            "## 工作经历\n"
            "- 示例公司甲：负责订单服务。\n"
            "  参与缓存改造。\n"
            "- 示例公司乙：负责支付对账。\n\n"
            "## 项目\n"
            "- 示例项目乙：做效率优化。\n"
        )

        self.assertEqual(
            [(entry.section, entry.order) for entry in data.entries],
            [("summary", 0), ("experience", 0), ("experience", 1), ("project", 0)],
        )
        self.assertIn("参与缓存改造。", data.entries[1].text)
        self.assertTrue(all(entry.id.startswith("imp_") for entry in data.entries))
        self.assertEqual(data.revision, 0)

    def test_stable_ids_and_duplicate_text_suffix(self):
        """同输入可复现稳定键，同板块同文本重复时追加序号。"""

        text = "## 技能\n- 示例技能甲\n- 示例技能甲\n"
        first = parse_resume_markdown(text)
        second = parse_resume_markdown(text)

        self.assertEqual([e.id for e in first.entries], [e.id for e in second.entries])
        self.assertTrue(first.entries[1].id.endswith("_2"))

    def test_empty_text_yields_no_entries(self):
        """空输入得到空候选，不抛合同错误。"""

        self.assertEqual(parse_resume_markdown("").entries, [])

    def test_contact_text_is_rejected(self):
        """含手机号的条目被 ResumeEntry 合同拒绝，不静默清洗。"""

        with self.assertRaises(Exception):
            parse_resume_markdown("## 其他\n- 联系电话 13812345678\n")

    def test_too_many_entries_rejected(self):
        """超过 500 条上限以稳定值错误拒绝整批。"""

        text = "## 其他\n" + "".join(f"- 条目{i}\n" for i in range(501))
        with self.assertRaisesRegex(ValueError, "resume_import_too_many_entries"):
            parse_resume_markdown(text)


if __name__ == "__main__":
    unittest.main()
