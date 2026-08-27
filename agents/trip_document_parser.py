"""把通用文档抽取结果转换为外勤行程记录。"""

from __future__ import annotations

import csv
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from agents.document_parser import DocumentParseError, ExtractedTable, extract_document


TRIP_FIELD_PATTERNS = {
    "employee_name": ("员工姓名", "申请人", "报销人", "姓名", "员工", "employee", "name"),
    "trip_date": ("出行日期", "出差日期", "发生日期", "日期", "tripdate", "date"),
    "departure_time": ("出发时间", "出发时刻", "开始时间", "departuretime", "time"),
    "origin": ("出发地点", "出发地址", "出发地", "起点", "origin", "from"),
    "destination": ("到达地点", "目的地址", "目的地", "终点", "destination", "to"),
    "reported_mileage": ("申报里程", "公里数", "行驶里程", "里程", "距离", "mileage", "distance", "km"),
    "trip_purpose": ("出行目的", "出差事由", "外勤事由", "拜访事项", "事由", "目的", "purpose", "reason"),
    "vehicle_plate": ("车牌号码", "车牌号", "车牌", "车辆", "plate", "vehicle"),
}
_REQUIRED_FIELDS = ("employee_name", "trip_date", "origin", "destination")
_MAX_HEADER_SCAN_ROWS = 20


def parse_trip_document(file_path: str) -> dict[str, Any]:
    """解析一份外勤报告并返回稳定的结构化字典。"""
    resolved = _resolve_file_path(file_path)
    parse_time = datetime.now().strftime("%Y-%m-%d %H:%M")
    try:
        extraction = extract_document(resolved)
    except DocumentParseError as exc:
        return {
            "meta": {
                "file_name": os.path.basename(resolved),
                "parse_time": parse_time,
                "record_count": 0,
                "parse_method": "failed",
                "parse_errors": [exc.user_message],
                "error_code": exc.code,
            },
            "records": [],
        }

    tables = list(extraction.tables)
    tables.extend(_text_table_candidates(extraction.text))
    records: list[dict[str, Any]] = []
    sources: list[str] = []
    for table in tables:
        table_records = _records_from_table(table.rows)
        if table_records:
            records.extend(table_records)
            sources.append(table.source)

    records = _deduplicate_records(records)
    parse_errors: list[str] = []
    for index, record in enumerate(records):
        record["record_id"] = (
            f"{record.get('employee_name', 'unknown')}_"
            f"{record.get('trip_date', 'unknown')}_{index}"
        )
        missing = [field for field in _REQUIRED_FIELDS if not record.get(field)]
        if missing:
            parse_errors.append(f"第 {index + 1} 条记录缺少字段：{', '.join(missing)}")

    parse_method = extraction.method if records else "fallback_text"
    if not records:
        parse_errors.append("未识别到结构化行程表，已准备从报告正文进行智能提取")
    meta = {
        "file_name": extraction.file_name,
        "parse_time": parse_time,
        "record_count": len(records),
        "parse_method": parse_method,
        "source_format": extraction.suffix,
        "table_count": len(extraction.tables),
        "record_sources": sources,
        "warnings": extraction.warnings,
        "parse_errors": parse_errors,
    }
    result: dict[str, Any] = {"meta": meta, "records": records}
    if not records and extraction.text.strip():
        result["raw_text_preview"] = extraction.text[:10000]
    return result


def _resolve_file_path(file_path: str) -> str:
    """兼容上传目录中的安全文件名。"""
    if os.path.isfile(file_path):
        return os.path.abspath(file_path)
    upload_dir = Path(__file__).resolve().parent.parent / "storage" / "uploads"
    candidate = upload_dir / os.path.basename(file_path)
    if candidate.is_file():
        return str(candidate)
    return os.path.abspath(file_path)


def _match_field_name(value: Any) -> str | None:
    """把多语言、带换行或标点的表头映射到标准外勤字段。"""
    raw = str(value or "").lower()
    normalized = re.sub(r"[\s:：/\\()（）_\-.]+", "", raw)
    english_tokens = set(re.findall(r"[a-z]+", raw))
    if not normalized:
        return None
    for field_name, keywords in TRIP_FIELD_PATTERNS.items():
        for keyword in keywords:
            normalized_keyword = re.sub(r"[\s:：/\\()（）_\-.]+", "", keyword.lower())
            is_english = normalized_keyword.isascii() and normalized_keyword.isalpha()
            if is_english:
                matched = normalized == normalized_keyword or normalized_keyword in english_tokens
            else:
                matched = normalized_keyword in normalized
            if matched:
                return field_name
    return None


def _find_header(rows: list[list[str]]) -> tuple[int, dict[int, str]] | None:
    """在标题和说明行之后自动定位最可能的表头行。"""
    best: tuple[int, dict[int, str]] | None = None
    best_score = 0
    for row_index, row in enumerate(rows[:_MAX_HEADER_SCAN_ROWS]):
        header_map: dict[int, str] = {}
        used_fields: set[str] = set()
        for column_index, cell in enumerate(row):
            field_name = _match_field_name(cell)
            if field_name and field_name not in used_fields:
                header_map[column_index] = field_name
                used_fields.add(field_name)
        score = len(used_fields)
        if score > best_score:
            best_score = score
            best = (row_index, header_map)
    return best if best_score >= 3 else None


def _records_from_table(rows: list[list[str]]) -> list[dict[str, Any]]:
    """从任意表格中定位表头并读取其后的有效数据行。"""
    header = _find_header(rows)
    if not header:
        return []
    header_index, header_map = header
    records: list[dict[str, Any]] = []
    for row in rows[header_index + 1:]:
        record: dict[str, Any] = {}
        for column_index, field_name in header_map.items():
            if column_index >= len(row):
                continue
            value = str(row[column_index]).strip()
            if value:
                record[field_name] = value
        if "reported_mileage" in record:
            record["reported_mileage"] = _mileage_value(record["reported_mileage"])
        if _is_data_record(record):
            records.append(record)
    return records


def _is_data_record(record: dict[str, Any]) -> bool:
    """排除汇总行、说明行和重复表头。"""
    if len(record) < 3:
        return False
    combined = "".join(str(value) for value in record.values()).strip().lower()
    if any(marker in combined for marker in ("合计", "总计", "说明：", "备注：")):
        return False
    matched_values = sum(1 for value in record.values() if _match_field_name(value))
    return matched_values < max(2, len(record) // 2)


def _mileage_value(value: Any) -> float:
    """从带单位和千分位的文本中提取里程数值。"""
    match = re.search(r"-?\d[\d,]*(?:\.\d+)?", str(value or ""))
    if not match:
        return 0.0
    try:
        return float(match.group(0).replace(",", ""))
    except ValueError:
        return 0.0


def _text_table_candidates(text: str) -> list[ExtractedTable]:
    """从制表符、Markdown 表格或逗号分隔正文中恢复候选表格。"""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    candidates: list[ExtractedTable] = []
    for delimiter, label in (("\t", "正文制表符"), ("|", "正文表格"), (",", "正文逗号表格"), (";", "正文分号表格")):
        matching = [line for line in lines if delimiter in line]
        if len(matching) < 2:
            continue
        rows = []
        for line in matching:
            if delimiter == "|" and re.fullmatch(r"[|:\-\s]+", line):
                continue
            try:
                row = next(csv.reader([line], delimiter=delimiter))
            except csv.Error:
                continue
            if delimiter == "|":
                row = [cell for cell in row if cell.strip()]
            rows.append([cell.strip() for cell in row])
        if len(rows) >= 2:
            candidates.append(ExtractedTable(label, rows))
    return candidates


def _deduplicate_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """去除同时从原始表格和正文副本中识别到的重复记录。"""
    unique: list[dict[str, Any]] = []
    seen: set[tuple[str, ...]] = set()
    key_fields = (
        "employee_name",
        "trip_date",
        "departure_time",
        "origin",
        "destination",
        "reported_mileage",
        "trip_purpose",
        "vehicle_plate",
    )
    for record in records:
        key = tuple(str(record.get(field, "")).strip().lower() for field in key_fields)
        if key in seen:
            continue
        seen.add(key)
        unique.append(record)
    return unique
