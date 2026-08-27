"""完整文档解析层的本地回归测试。"""

import json
import os
import tempfile
import unittest
from unittest.mock import patch

from agents.document_parser import _has_meaningful_text
from agents.document_qa import answer_document_request, prepare_document
from agents.trip_document_parser import parse_trip_document


class DocumentParserTests(unittest.TestCase):
    """覆盖多表、编码、降级和安全错误边界。"""

    def test_xlsx_finds_header_after_title_on_second_sheet(self):
        """Excel 标题行和非活动工作表不应阻断行程识别。"""
        import openpyxl

        workbook = openpyxl.Workbook()
        workbook.active.title = "说明"
        workbook.active.append(["外勤报销说明"])
        sheet = workbook.create_sheet("八月外勤")
        sheet.append(["2026 年八月外勤明细"])
        sheet.append([])
        sheet.append(["员工姓名", "出行日期", "出发地", "目的地", "申报里程", "出行目的"])
        sheet.append(["李四", "2026-08-20", "广州", "佛山", "36.5 km", "现场盘点"])
        handle = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
        handle.close()
        try:
            workbook.save(handle.name)
            result = parse_trip_document(handle.name)
        finally:
            workbook.close()
            os.remove(handle.name)
        self.assertEqual(result["meta"]["record_count"], 1)
        self.assertEqual(result["records"][0]["employee_name"], "李四")
        self.assertEqual(result["records"][0]["reported_mileage"], 36.5)

    def test_csv_preserves_quoted_comma_and_gb18030(self):
        """CSV 引号内逗号和中文编码必须被正确保留。"""
        content = (
            '员工姓名,日期,出发地,目的地,申报里程,出行目的\n'
            '王五,2026-08-21,"广州市,天河区",深圳市,120,"客户拜访,验收"\n'
        )
        handle = tempfile.NamedTemporaryFile(suffix=".csv", delete=False)
        handle.write(content.encode("gb18030"))
        handle.close()
        try:
            result = parse_trip_document(handle.name)
        finally:
            os.remove(handle.name)
        self.assertEqual(result["meta"]["record_count"], 1)
        self.assertEqual(result["records"][0]["origin"], "广州市,天河区")
        self.assertEqual(result["records"][0]["trip_purpose"], "客户拜访,验收")

    def test_json_record_array_becomes_trip_table(self):
        """常见 JSON 记录数组应直接转换为外勤记录。"""
        payload = [{
            "员工姓名": "赵六",
            "日期": "2026-08-22",
            "出发地": "杭州",
            "目的地": "宁波",
            "里程": 155,
        }]
        handle = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
        handle.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        handle.close()
        try:
            result = parse_trip_document(handle.name)
        finally:
            os.remove(handle.name)
        self.assertEqual(result["meta"]["record_count"], 1)
        self.assertEqual(result["records"][0]["destination"], "宁波")

    def test_pdf_text_layer_becomes_trip_record(self):
        """带文字层的 PDF 应直接解析，不应无故进入 OCR。"""
        import pymupdf

        path = tempfile.mktemp(suffix=".pdf")
        document = pymupdf.open()
        page = document.new_page()
        page.insert_text((50, 50), "Employee,Date,Origin,Destination,Mileage,Purpose")
        page.insert_text((50, 70), "Alice,2026-08-20,Guangzhou,Shenzhen,140,Client visit")
        document.save(path)
        document.close()
        try:
            result = parse_trip_document(path)
        finally:
            os.remove(path)
        self.assertEqual(result["meta"]["parse_method"], "pdf_text")
        self.assertEqual(result["meta"]["record_count"], 1)
        self.assertEqual(result["records"][0]["employee_name"], "Alice")

    def test_blank_pdf_falls_back_to_local_ocr(self):
        """空文字层 PDF 应转入本地 OCR 并继续统一字段解析。"""
        import pymupdf

        path = tempfile.mktemp(suffix=".pdf")
        document = pymupdf.open()
        document.new_page()
        document.save(path)
        document.close()
        ocr_text = (
            "员工姓名,日期,出发地,目的地,申报里程\n"
            "孙八,2026-08-24,南京,无锡,180"
        )
        try:
            with patch("agents.document_parser._extract_pdf_ocr", return_value=(ocr_text, 1)):
                result = parse_trip_document(path)
        finally:
            os.remove(path)
        self.assertEqual(result["meta"]["parse_method"], "pdf_ocr")
        self.assertEqual(result["meta"]["record_count"], 1)

    def test_pptx_table_becomes_trip_record(self):
        """演示文稿中的表格也应进入相同的外勤字段解析。"""
        from pptx import Presentation
        from pptx.util import Inches

        path = tempfile.mktemp(suffix=".pptx")
        presentation = Presentation()
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        table = slide.shapes.add_table(2, 5, Inches(1), Inches(1), Inches(8), Inches(2)).table
        for column, value in enumerate(("员工姓名", "日期", "出发地", "目的地", "申报里程")):
            table.cell(0, column).text = value
        for column, value in enumerate(("钱九", "2026-08-25", "成都", "重庆", "310")):
            table.cell(1, column).text = value
        presentation.save(path)
        try:
            result = parse_trip_document(path)
        finally:
            os.remove(path)
        self.assertEqual(result["meta"]["record_count"], 1)
        self.assertEqual(result["records"][0]["destination"], "重庆")

    def test_docx_paragraphs_are_kept_for_intelligent_fallback(self):
        """无表格 Word 必须保留正文，不能误报为未接入解析器。"""
        from docx import Document

        path = tempfile.mktemp(suffix=".docx")
        document = Document()
        document.add_paragraph("员工陈十于 2026-08-26 从武汉前往长沙进行设备巡检。")
        document.save(path)
        try:
            result = parse_trip_document(path)
        finally:
            os.remove(path)
        self.assertEqual(result["meta"]["parse_method"], "fallback_text")
        self.assertIn("设备巡检", result["raw_text_preview"])
        self.assertNotIn("未接入", json.dumps(result, ensure_ascii=False))

    def test_document_question_uses_extracted_content_without_path(self):
        """文档问答只能接收真实抽取内容，不能接收服务器绝对路径。"""
        import asyncio
        from types import SimpleNamespace

        from docx import Document

        path = tempfile.mktemp(suffix=".docx")
        source = Document()
        source.add_paragraph("员工李四前往佛山执行仓库盘点。")
        source.save(path)
        captured = {}

        def answer(messages):
            captured["messages"] = messages
            return SimpleNamespace(content="报告主要内容是李四前往佛山进行仓库盘点。")

        try:
            document = prepare_document(path)
            result = asyncio.run(answer_document_request("只总结一下", document, invoke=answer))
        finally:
            os.remove(path)
        prompt = str(captured["messages"])
        self.assertIn("仓库盘点", prompt)
        self.assertNotIn(path, prompt)
        self.assertIn("李四", result)

    def test_image_uses_local_ocr_text(self):
        """图片报告应把 OCR 结果交给统一行程解析。"""
        handle = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
        handle.write(b"not-a-real-image")
        handle.close()
        ocr_text = (
            "员工姓名\t日期\t出发地\t目的地\t申报里程\n"
            "周七\t2026-08-23\t上海\t苏州\t92"
        )
        try:
            with patch("agents.document_parser._get_ocr_engine", return_value=object()), \
                    patch("agents.document_parser._ocr_image_text", return_value=ocr_text):
                result = parse_trip_document(handle.name)
        finally:
            os.remove(handle.name)
        self.assertEqual(result["meta"]["record_count"], 1)
        self.assertEqual(result["meta"]["parse_method"], "image_ocr")

    def test_corrupt_docx_returns_safe_business_error(self):
        """损坏文件的提示不得暴露内部工具、路径或参数。"""
        handle = tempfile.NamedTemporaryFile(suffix=".docx", delete=False)
        handle.write(b"broken")
        handle.close()
        try:
            result = parse_trip_document(handle.name)
        finally:
            os.remove(handle.name)
        serialized = json.dumps(result, ensure_ascii=False)
        self.assertEqual(result["meta"]["parse_method"], "failed")
        self.assertNotIn("read_local_file", serialized)
        self.assertNotIn("file_path", serialized)
        self.assertNotIn(handle.name, serialized)

    def test_text_quality_rejects_encoded_identifier(self):
        """长编码标识不能被误认为 PDF 的有效文字层。"""
        self.assertFalse(_has_meaningful_text("QmFzZTY0RW5jb2RlZElkZW50aWZpZXIxMjM0NTY="))
        self.assertTrue(_has_meaningful_text("员工张三于 2026-08-20 从广州前往深圳拜访客户。"))


if __name__ == "__main__":
    unittest.main()
