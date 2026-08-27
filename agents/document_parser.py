"""面向外勤审查的通用本地文档内容抽取。"""

from __future__ import annotations

import csv
import json
import os
import re
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree


TEXT_EXTENSIONS = {".txt", ".md", ".json", ".log", ".html", ".xml", ".yaml", ".yml"}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
SUPPORTED_DOCUMENT_EXTENSIONS = (
    TEXT_EXTENSIONS
    | IMAGE_EXTENSIONS
    | {".docx", ".xlsx", ".xls", ".csv", ".pdf", ".pptx"}
)

_TEXT_ENCODINGS = ("utf-8-sig", "utf-8", "gb18030", "gbk", "cp1252")
_MAX_FILE_BYTES = int(os.getenv("DOCUMENT_MAX_FILE_BYTES", str(50 * 1024 * 1024)))
_MAX_TEXT_CHARS = int(os.getenv("DOCUMENT_MAX_TEXT_CHARS", "30000"))
_MAX_TABLE_ROWS = int(os.getenv("DOCUMENT_MAX_TABLE_ROWS", "5000"))
_MAX_TABLE_COLUMNS = int(os.getenv("DOCUMENT_MAX_TABLE_COLUMNS", "120"))
_MAX_PDF_PAGES = int(os.getenv("DOCUMENT_MAX_PDF_PAGES", "30"))
_OCR_DPI = int(os.getenv("DOCUMENT_OCR_DPI", "220"))
_MAX_OCR_IMAGE_BYTES = int(os.getenv("DOCUMENT_MAX_OCR_IMAGE_BYTES", str(25 * 1024 * 1024)))


@dataclass
class ExtractedTable:
    """保存一个表格及其在原文档中的来源。"""

    source: str
    rows: list[list[str]]


@dataclass
class DocumentExtraction:
    """文档抽取结果，不携带模型推断。"""

    file_name: str
    suffix: str
    method: str
    text: str = ""
    tables: list[ExtractedTable] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class DocumentParseError(RuntimeError):
    """对业务层提供稳定且不暴露内部实现的解析错误。"""

    def __init__(self, code: str, user_message: str):
        super().__init__(user_message)
        self.code = code
        self.user_message = user_message


def extract_document(file_path: str) -> DocumentExtraction:
    """按文件类型抽取正文和表格，并在必要时使用本地 OCR。"""
    path = Path(file_path)
    if not path.is_file():
        raise DocumentParseError("file_not_found", "上传的报告文件不存在或已被移除")
    size = path.stat().st_size
    if size <= 0:
        raise DocumentParseError("empty_file", "上传的报告文件为空")
    if size > _MAX_FILE_BYTES:
        raise DocumentParseError("file_too_large", "报告文件超过 50MB，无法解析")

    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_DOCUMENT_EXTENSIONS:
        raise DocumentParseError("unsupported_format", f"暂不支持 {suffix or '无扩展名'} 格式的报告")

    if suffix == ".docx":
        result = _extract_docx(path)
    elif suffix == ".xlsx":
        result = _extract_xlsx(path)
    elif suffix == ".xls":
        result = _extract_xls(path)
    elif suffix == ".csv":
        result = _extract_csv(path)
    elif suffix == ".pdf":
        result = _extract_pdf(path)
    elif suffix == ".pptx":
        result = _extract_pptx(path)
    elif suffix in IMAGE_EXTENSIONS:
        result = _extract_image(path)
    else:
        result = _extract_text(path)

    result.text = _truncate_text(result.text, result.warnings)
    if not result.text.strip() and not result.tables:
        raise DocumentParseError("no_content", "报告中没有提取到可识别的文字或表格内容")
    return result


def _extract_docx(path: Path) -> DocumentExtraction:
    """读取 Word 正文、页眉页脚和全部表格，损坏时降级读取 XML。"""
    warnings: list[str] = []
    tables: list[ExtractedTable] = []
    text_parts: list[str] = []
    try:
        import docx

        document = docx.Document(str(path))
        text_parts.extend(paragraph.text.strip() for paragraph in document.paragraphs if paragraph.text.strip())
        for index, table in enumerate(document.tables, start=1):
            rows = _clean_rows([[cell.text for cell in row.cells] for row in table.rows])
            if rows:
                tables.append(ExtractedTable(f"表格 {index}", rows))
                text_parts.append(_rows_to_text(rows))

        seen_headers = set()
        for section in document.sections:
            for container in (section.header, section.footer):
                for paragraph in container.paragraphs:
                    value = paragraph.text.strip()
                    if value and value not in seen_headers:
                        seen_headers.add(value)
                        text_parts.append(value)
    except Exception:
        warnings.append("Word 标准结构读取失败，已改用兼容模式提取文字")

    if not text_parts:
        fallback_text = _extract_docx_xml(path)
        if fallback_text:
            text_parts.append(fallback_text)
    if not text_parts and not tables:
        raise DocumentParseError("docx_unreadable", "Word 报告无法读取，文件可能损坏或受到加密保护")
    return DocumentExtraction(path.name, ".docx", "docx", "\n".join(text_parts), tables, warnings)


def _extract_docx_xml(path: Path) -> str:
    """直接读取 DOCX 压缩包中的主要 XML 文字节点。"""
    try:
        with zipfile.ZipFile(path) as archive:
            names = [
                name for name in archive.namelist()
                if re.fullmatch(r"word/(document|header\d+|footer\d+|footnotes|endnotes|comments)\.xml", name)
            ]
            parts: list[str] = []
            for name in names:
                root = ElementTree.fromstring(archive.read(name))
                texts = [node.text or "" for node in root.iter() if node.tag.endswith("}t")]
                value = " ".join(text.strip() for text in texts if text.strip())
                if value:
                    parts.append(value)
            return "\n".join(parts)
    except (OSError, zipfile.BadZipFile, ElementTree.ParseError):
        return ""


def _extract_xlsx(path: Path) -> DocumentExtraction:
    """读取 Excel 的全部可见工作表，而不是只读取活动工作表。"""
    try:
        import openpyxl
    except ImportError as exc:
        raise DocumentParseError("xlsx_dependency_missing", "当前环境缺少 Excel 解析组件") from exc

    warnings: list[str] = []
    tables: list[ExtractedTable] = []
    text_parts: list[str] = []
    try:
        workbook = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
        for sheet in workbook.worksheets:
            if sheet.sheet_state != "visible":
                continue
            raw_rows = []
            for row_index, row in enumerate(sheet.iter_rows(values_only=True)):
                if row_index >= _MAX_TABLE_ROWS:
                    warnings.append(f"工作表“{sheet.title}”超过 {_MAX_TABLE_ROWS} 行，已截断")
                    break
                raw_rows.append([_cell_text(value) for value in row[:_MAX_TABLE_COLUMNS]])
            rows = _clean_rows(raw_rows)
            if rows:
                tables.append(ExtractedTable(f"工作表：{sheet.title}", rows))
                text_parts.append(f"【工作表：{sheet.title}】\n{_rows_to_text(rows)}")
        workbook.close()
    except Exception as exc:
        raise DocumentParseError("xlsx_unreadable", "Excel 报告无法读取，文件可能损坏或受到加密保护") from exc
    return DocumentExtraction(path.name, ".xlsx", "xlsx", "\n".join(text_parts), tables, warnings)


def _extract_xls(path: Path) -> DocumentExtraction:
    """读取旧版 Excel 的全部工作表。"""
    try:
        import xlrd
    except ImportError as exc:
        raise DocumentParseError("xls_dependency_missing", "当前环境缺少旧版 Excel 解析组件") from exc

    warnings: list[str] = []
    tables: list[ExtractedTable] = []
    text_parts: list[str] = []
    try:
        workbook = xlrd.open_workbook(str(path), on_demand=True)
        for sheet in workbook.sheets():
            raw_rows = []
            limit = min(sheet.nrows, _MAX_TABLE_ROWS)
            for row_index in range(limit):
                raw_rows.append([_cell_text(value) for value in sheet.row_values(row_index)[:_MAX_TABLE_COLUMNS]])
            if sheet.nrows > limit:
                warnings.append(f"工作表“{sheet.name}”超过 {_MAX_TABLE_ROWS} 行，已截断")
            rows = _clean_rows(raw_rows)
            if rows:
                tables.append(ExtractedTable(f"工作表：{sheet.name}", rows))
                text_parts.append(f"【工作表：{sheet.name}】\n{_rows_to_text(rows)}")
        workbook.release_resources()
    except Exception as exc:
        raise DocumentParseError("xls_unreadable", "旧版 Excel 报告无法读取，文件可能损坏") from exc
    return DocumentExtraction(path.name, ".xls", "xls", "\n".join(text_parts), tables, warnings)


def _extract_csv(path: Path) -> DocumentExtraction:
    """按文件编码和分隔符读取 CSV，正确处理引号内的逗号。"""
    content, encoding = _read_text_with_encoding(path)
    try:
        dialect = csv.Sniffer().sniff(content[:8192], delimiters=",;\t|")
        reader = csv.reader(content.splitlines(), dialect)
    except csv.Error:
        reader = csv.reader(content.splitlines())
    rows = _clean_rows([list(row[:_MAX_TABLE_COLUMNS]) for row in reader][:_MAX_TABLE_ROWS])
    warnings = [] if encoding.startswith("utf") else [f"CSV 使用 {encoding} 编码读取"]
    tables = [ExtractedTable("CSV", rows)] if rows else []
    return DocumentExtraction(path.name, ".csv", "csv", content, tables, warnings)


def _extract_text(path: Path) -> DocumentExtraction:
    """读取常见文本文件，并将可用的 JSON 数组转换为表格。"""
    content, encoding = _read_text_with_encoding(path)
    warnings = [] if encoding.startswith("utf") else [f"文本使用 {encoding} 编码读取"]
    tables: list[ExtractedTable] = []
    if path.suffix.lower() == ".json":
        try:
            payload = json.loads(content)
            records = _find_json_record_list(payload)
            if records:
                headers = list(dict.fromkeys(key for record in records for key in record.keys()))
                rows = [headers] + [[_cell_text(record.get(key)) for key in headers] for record in records]
                tables.append(ExtractedTable("JSON 记录", _clean_rows(rows)))
                content = json.dumps(payload, ensure_ascii=False, indent=2)
        except json.JSONDecodeError:
            warnings.append("JSON 语法不完整，已按普通文本读取")
    return DocumentExtraction(path.name, path.suffix.lower(), "text", content, tables, warnings)


def _find_json_record_list(payload: Any) -> list[dict[str, Any]]:
    """从常见 JSON 包装结构中查找对象数组。"""
    if isinstance(payload, list) and payload and all(isinstance(item, dict) for item in payload):
        return payload
    if isinstance(payload, dict):
        for key in ("records", "data", "rows", "items"):
            value = payload.get(key)
            if isinstance(value, list) and value and all(isinstance(item, dict) for item in value):
                return value
    return []


def _extract_pdf(path: Path) -> DocumentExtraction:
    """优先读取 PDF 文字层，质量不足时逐页执行本地 OCR。"""
    text = ""
    try:
        import pymupdf as fitz

        with fitz.open(str(path)) as document:
            text = "\n".join(page.get_text("text") for page in document)
    except Exception:
        try:
            from pypdf import PdfReader

            reader = PdfReader(str(path))
            text = "\n".join(page.extract_text() or "" for page in reader.pages)
        except Exception as exc:
            raise DocumentParseError("pdf_unreadable", "PDF 报告无法读取，文件可能损坏或受到加密保护") from exc

    if _has_meaningful_text(text):
        return DocumentExtraction(path.name, ".pdf", "pdf_text", text)

    ocr_text, page_count = _extract_pdf_ocr(path)
    if not _has_meaningful_text(ocr_text):
        raise DocumentParseError("pdf_no_text", "PDF 中没有识别到有效文字，请上传清晰扫描件或原始文档")
    warnings = [f"PDF 文字层为空或质量不足，已对 {page_count} 页执行本地 OCR"]
    return DocumentExtraction(path.name, ".pdf", "pdf_ocr", ocr_text, warnings=warnings)


def _extract_pdf_ocr(path: Path) -> tuple[str, int]:
    """把 PDF 页面渲染为图片后执行 OCR。"""
    try:
        import pymupdf as fitz
    except ImportError as exc:
        raise DocumentParseError("pdf_ocr_dependency_missing", "扫描版 PDF 需要本地 OCR 组件才能解析") from exc

    engine = _get_ocr_engine()
    page_texts: list[str] = []
    try:
        with fitz.open(str(path)) as document, tempfile.TemporaryDirectory(prefix="field-audit-ocr-") as temp_dir:
            page_count = min(len(document), _MAX_PDF_PAGES)
            scale = _OCR_DPI / 72
            matrix = fitz.Matrix(scale, scale)
            for index in range(page_count):
                image_path = Path(temp_dir) / f"page-{index + 1}.png"
                document[index].get_pixmap(matrix=matrix, alpha=False).save(str(image_path))
                value = _ocr_image_text(image_path, engine)
                if value:
                    page_texts.append(f"【第 {index + 1} 页】\n{value}")
            return "\n".join(page_texts), page_count
    except DocumentParseError:
        raise
    except Exception as exc:
        raise DocumentParseError("pdf_ocr_failed", "扫描版 PDF 的文字识别失败") from exc


def _extract_image(path: Path) -> DocumentExtraction:
    """对图片报告执行本地 OCR。"""
    text = _ocr_image_text(path, _get_ocr_engine())
    if not _has_meaningful_text(text):
        raise DocumentParseError("image_no_text", "图片中没有识别到有效文字，请上传更清晰的报告图片")
    return DocumentExtraction(path.name, path.suffix.lower(), "image_ocr", text)


def _get_ocr_engine():
    """延迟初始化 OCR，避免非图片任务承担模型加载成本。"""
    try:
        from rapidocr_onnxruntime import RapidOCR

        return RapidOCR()
    except ImportError as exc:
        raise DocumentParseError("ocr_dependency_missing", "图片和扫描版 PDF 需要本地 OCR 组件才能解析") from exc


def _ocr_image_text(path: Path, engine) -> str:
    """兼容 RapidOCR 常见返回结构并输出按阅读顺序排列的文本。"""
    if path.stat().st_size > _MAX_OCR_IMAGE_BYTES:
        raise DocumentParseError("ocr_image_too_large", "单张待识别图片超过 25MB")
    try:
        result = engine(str(path))
    except Exception as exc:
        raise DocumentParseError("ocr_failed", "图片文字识别失败") from exc

    payload = result[0] if isinstance(result, tuple) else result
    lines: list[str] = []
    if isinstance(payload, list):
        for item in payload:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                text_value = item[1]
                if isinstance(text_value, (list, tuple)):
                    text_value = text_value[0] if text_value else ""
                if str(text_value).strip():
                    lines.append(str(text_value).strip())
            elif isinstance(item, str) and item.strip():
                lines.append(item.strip())
    elif isinstance(payload, dict):
        for key in ("rec_texts", "texts", "text"):
            values = payload.get(key)
            if isinstance(values, list):
                lines.extend(str(value).strip() for value in values if str(value).strip())
                break
            if isinstance(values, str) and values.strip():
                lines.append(values.strip())
                break
    return "\n".join(lines)


def _extract_pptx(path: Path) -> DocumentExtraction:
    """读取演示文稿的文本框和表格。"""
    try:
        from pptx import Presentation
    except ImportError as exc:
        raise DocumentParseError("pptx_dependency_missing", "当前环境缺少演示文稿解析组件") from exc

    text_parts: list[str] = []
    tables: list[ExtractedTable] = []
    try:
        presentation = Presentation(str(path))
        for slide_index, slide in enumerate(presentation.slides, start=1):
            slide_parts: list[str] = []
            for shape in slide.shapes:
                if getattr(shape, "has_text_frame", False):
                    value = getattr(shape, "text", "").strip()
                    if value:
                        slide_parts.append(value)
                if getattr(shape, "has_table", False):
                    rows = _clean_rows([[cell.text for cell in row.cells] for row in shape.table.rows])
                    if rows:
                        tables.append(ExtractedTable(f"第 {slide_index} 页表格", rows))
                        slide_parts.append(_rows_to_text(rows))
            if slide_parts:
                text_parts.append(f"【第 {slide_index} 页】\n" + "\n".join(slide_parts))
    except Exception as exc:
        raise DocumentParseError("pptx_unreadable", "演示文稿无法读取，文件可能损坏") from exc
    return DocumentExtraction(path.name, ".pptx", "pptx", "\n".join(text_parts), tables)


def _read_text_with_encoding(path: Path) -> tuple[str, str]:
    """按国内常见编码顺序读取文本。"""
    for encoding in _TEXT_ENCODINGS:
        try:
            return path.read_text(encoding=encoding), encoding
        except UnicodeDecodeError:
            continue
        except OSError as exc:
            raise DocumentParseError("text_unreadable", "文本报告无法读取") from exc
    raise DocumentParseError("text_encoding_unknown", "无法识别报告的文字编码")


def _has_meaningful_text(text: str) -> bool:
    """过滤空文字层、重复编码标识和明显乱码。"""
    compact = re.sub(r"\s+", "", text or "")
    if len(compact) < 8:
        return False
    if re.fullmatch(r"[A-Za-z0-9+/=_-]{20,}", compact):
        return False
    printable = sum(character.isprintable() for character in compact)
    replacement = compact.count("�")
    useful = sum(character.isalnum() or "\u4e00" <= character <= "\u9fff" for character in compact)
    return printable / len(compact) >= 0.9 and replacement / len(compact) < 0.05 and useful / len(compact) >= 0.35


def _cell_text(value: Any) -> str:
    """将表格单元格值稳定转换为文本。"""
    if value is None:
        return ""
    if hasattr(value, "isoformat"):
        try:
            return value.isoformat(sep=" ")
        except TypeError:
            return value.isoformat()
    return str(value).strip()


def _clean_rows(rows: list[list[Any]]) -> list[list[str]]:
    """移除空行和行尾空单元格，同时限制表格规模。"""
    cleaned: list[list[str]] = []
    for raw_row in rows[:_MAX_TABLE_ROWS]:
        row = [_cell_text(value) for value in raw_row[:_MAX_TABLE_COLUMNS]]
        while row and not row[-1]:
            row.pop()
        if any(row):
            cleaned.append(row)
    return cleaned


def _rows_to_text(rows: list[list[str]]) -> str:
    """把表格转换成适合后续智能提取的制表符文本。"""
    return "\n".join("\t".join(row) for row in rows)


def _truncate_text(text: str, warnings: list[str]) -> str:
    """限制进入后续模型阶段的文本长度。"""
    if len(text) <= _MAX_TEXT_CHARS:
        return text
    warnings.append(f"抽取文字超过 {_MAX_TEXT_CHARS} 字，已保留前部内容")
    return text[:_MAX_TEXT_CHARS]
