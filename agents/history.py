"""外勤历史记录的确定性解析与模式统计。"""

import os
import re
from typing import Any


_PROJECT_ROOT = os.path.dirname(os.path.dirname(__file__))
_MEMORY_PATH = os.path.join(_PROJECT_ROOT, "data", "memory.md")


def analyze_historical_pattern(employee: str, location: str, regular_threshold: int) -> dict[str, Any]:
    """按员工和路线终点统计历史访问次数与平均里程。"""
    entries = _load_trip_entries()
    matched = []
    normalized_location = _normalize_location(location)

    for entry in entries:
        if entry.get("employee") != employee:
            continue
        destination = _route_destination(entry.get("route", ""))
        if not _locations_match(normalized_location, _normalize_location(destination)):
            continue
        matched.append(entry)

    mileages = [entry["mileage"] for entry in matched if entry.get("mileage") is not None]
    historical_count = len(matched)
    observed_count = historical_count + 1
    average_mileage = round(sum(mileages) / len(mileages), 1) if mileages else 0

    return {
        "employee": employee,
        "location": location,
        "visit_count": observed_count,
        "historical_visit_count": historical_count,
        "is_regular": observed_count >= regular_threshold,
        "historical_mileage_avg": average_mileage,
        "first_seen": matched[0].get("title") if matched else None,
        "patterns": [
            {
                "title": entry.get("title", ""),
                "route": entry.get("route", ""),
                "mileage": entry.get("mileage", 0),
            }
            for entry in matched[:5]
        ],
        "note": "常规地点" if observed_count >= regular_threshold else "首次或低频访问地点，需关注",
    }


def _load_trip_entries() -> list[dict[str, Any]]:
    """从运行时记忆文件读取结构化外勤记录。"""
    if not os.path.isfile(_MEMORY_PATH):
        return []

    with open(_MEMORY_PATH, "r", encoding="utf-8") as file:
        content = file.read()

    entries = []
    for section in re.split(r"\n(?=### )", content):
        if not section.startswith("### ") or "外勤记录" not in section:
            continue
        title = section.splitlines()[0].removeprefix("### ").strip()
        employee = _extract_field(section, "员工")
        route = _extract_field(section, "路线")
        mileage_text = _extract_field(section, "里程")
        mileage_match = re.search(r"\d+(?:\.\d+)?", mileage_text)
        entries.append({
            "title": title,
            "employee": employee,
            "route": route,
            "mileage": float(mileage_match.group()) if mileage_match else None,
        })
    return entries


def _extract_field(section: str, field_name: str) -> str:
    """提取 Markdown 记录中的粗体字段。"""
    match = re.search(rf"^- \*\*{re.escape(field_name)}\*\*:\s*(.+)$", section, re.MULTILINE)
    return match.group(1).strip() if match else ""


def _route_destination(route: str) -> str:
    """从路线文本中提取终点。"""
    parts = re.split(r"→|->|至", route, maxsplit=1)
    return parts[-1].strip() if parts else route.strip()


def _normalize_location(location: str) -> str:
    """去除常见地址后缀与空白，便于包含关系匹配。"""
    normalized = re.sub(r"\s+", "", location.lower())
    return re.sub(r"(科技园|产业园|工业园|市|区|县|镇|街道)$", "", normalized)


def _locations_match(left: str, right: str) -> bool:
    """允许历史地点是当前详细地址的稳定前缀或子串。"""
    if not left or not right:
        return False
    return left in right or right in left
