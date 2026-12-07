"""外勤异常的三路检测与确定性融合。"""

import json
import re
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Callable

from agents.history import analyze_historical_pattern


UNVERIFIED_CLAIM_PATTERNS = (
    "实际约",
    "通常超过",
    "一般超过",
    "地理常识",
    "物理上不可能",
    "公司政策",
    "审批规定",
)


def detect_history_anomalies(records: list[dict[str, Any]], regular_threshold: int) -> dict[str, Any]:
    """检测陌生地点和申报里程相对历史基线的突变。"""
    checks = {}
    anomalies = []
    for record in records:
        record_id = record.get("record_id", "unknown")
        destination = str(record.get("destination", "")).strip()
        if not destination:
            # 目的地缺失时不存在可比较的历史地点，交给报告标记为未核验。
            checks[record_id] = {"skipped": "missing_destination"}
            continue
        check = analyze_historical_pattern(
            employee=str(record.get("employee_name", "")),
            location=destination,
            regular_threshold=regular_threshold,
        )
        checks[record_id] = check
        historical_count = int(check.get("historical_visit_count", 0))
        if historical_count == 0:
            anomalies.append(_anomaly(
                record_id,
                "new_location",
                "该员工历史记录中未出现此目的地",
                0.55,
                f"历史匹配次数={historical_count}",
                "history",
            ))

        historical_average = float(check.get("historical_mileage_avg", 0) or 0)
        reported = _number(record.get("reported_mileage"))
        if historical_average > 0 and reported > 0:
            deviation = abs(reported - historical_average) / historical_average * 100
            if deviation > 20:
                confidence = min(0.85, 0.55 + deviation / 200)
                anomalies.append(_anomaly(
                    record_id,
                    "history_mileage_jump",
                    "本次申报里程相对同路线历史均值变化超过 20%",
                    confidence,
                    f"申报={reported:.1f}km，历史均值={historical_average:.1f}km，偏差={deviation:.1f}%",
                    "history",
                ))
    return {"checks": checks, "anomalies": anomalies}


def detect_deterministic_anomalies(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """执行不依赖模型的里程、时序、重复与单日总量检查。"""
    anomalies = []
    anomalies.extend(_detect_mileage_deviation(records))
    anomalies.extend(_detect_time_conflicts(records))
    anomalies.extend(_detect_duplicate_trips(records))
    anomalies.extend(_detect_daily_mileage(records))
    return anomalies


def detect_complex_anomalies(
    records: list[dict[str, Any]],
    invoke: Callable[[str], str] | None = None,
) -> list[dict[str, Any]]:
    """让 LLM 单次批量检查复杂跨记录关系，并对输出执行证据约束。"""
    if len(records) < 2:
        return []
    reduced_records = [
        {
            "record_id": record.get("record_id"),
            "employee_name": record.get("employee_name"),
            "trip_date": record.get("trip_date"),
            "departure_time": record.get("departure_time"),
            "origin": record.get("origin"),
            "destination": record.get("destination"),
            "reported_mileage": record.get("reported_mileage"),
            "trip_purpose": record.get("trip_purpose"),
            "vehicle_plate": record.get("vehicle_plate"),
            "verified_duration_min": (record.get("route") or {}).get("duration_min", 0),
            "route_status": (record.get("route") or {}).get("status", "unverified"),
        }
        for record in records
    ]
    prompt = (
        "你是跨记录异常复核器。只可根据给定字段寻找重复行程、字段矛盾或需人工复核的排期。"
        "不得使用地理常识估算距离或耗时，不得虚构公司政策。缺少已验证耗时时，不得断言物理上不可能，"
        "只能标记 schedule_review 且置信度不高于0.55。输出严格 JSON："
        '{"anomalies":[{"record_id":"...","related_record_ids":[],"type":"duplicate_trip|cross_record_conflict|schedule_review",'
        '"description":"...","confidence":0.0,"evidence":"明确字段证据"}]}。\n记录：'
        + json.dumps(reduced_records, ensure_ascii=False)
    )
    try:
        raw = invoke(prompt) if invoke else _invoke_model(prompt)
        payload = _extract_json_object(raw)
    except Exception:
        return []

    valid_ids = {str(record.get("record_id")) for record in records}
    records_by_id = {str(record.get("record_id")): record for record in records}
    verified_duration_ids = {
        str(record.get("record_id"))
        for record in records
        if (record.get("route") or {}).get("status") == "success"
        and _number((record.get("route") or {}).get("duration_min")) > 0
    }
    allowed_types = {"duplicate_trip", "cross_record_conflict", "schedule_review"}
    anomalies = []
    for item in payload.get("anomalies", []) if isinstance(payload, dict) else []:
        if not isinstance(item, dict):
            continue
        record_id = str(item.get("record_id", ""))
        anomaly_type = str(item.get("type", ""))
        evidence = str(item.get("evidence", "")).strip()
        description = str(item.get("description", "")).strip()
        if record_id not in valid_ids or anomaly_type not in allowed_types or not evidence or not description:
            continue
        if any(pattern in f"{description}{evidence}" for pattern in UNVERIFIED_CLAIM_PATTERNS):
            continue
        related = [str(value) for value in item.get("related_record_ids", []) if str(value) in valid_ids]
        # 重复与字段矛盾必须给出可核对的关联记录，否则只是模型的孤立判断。
        if anomaly_type in {"duplicate_trip", "cross_record_conflict"} and not related:
            continue
        if anomaly_type == "duplicate_trip" and not _same_trip_fields(records_by_id, record_id, related):
            continue
        confidence = min(1.0, max(0.0, _number(item.get("confidence"))))
        if anomaly_type == "schedule_review" and record_id not in verified_duration_ids:
            confidence = min(confidence, 0.55)
        anomaly = _anomaly(
            record_id,
            anomaly_type,
            description,
            confidence,
            evidence,
            "llm_batch",
        )
        anomaly["related_record_ids"] = related
        anomalies.append(anomaly)
    return anomalies


def merge_anomalies(*groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按记录、类型和关联记录去重，保留置信度最高的证据。"""
    merged = {}
    for group in groups:
        for anomaly in group:
            related = tuple(sorted(str(value) for value in anomaly.get("related_record_ids", [])))
            key = (str(anomaly.get("record_id", "")), str(anomaly.get("type", "")), related)
            current = merged.get(key)
            if current is None or _number(anomaly.get("confidence")) > _number(current.get("confidence")):
                merged[key] = anomaly
    return sorted(
        merged.values(),
        key=lambda item: (-_number(item.get("confidence")), str(item.get("record_id", "")), str(item.get("type", ""))),
    )


def _detect_mileage_deviation(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """根据已验证路线里程执行三色偏差检测。"""
    anomalies = []
    for record in records:
        comparison = record.get("mileage_comparison") or {}
        status = comparison.get("status")
        if status not in {"yellow", "red"}:
            continue
        confidence = 0.9 if status == "red" else 0.65
        anomalies.append(_anomaly(
            str(record.get("record_id", "unknown")),
            "verified_mileage_deviation",
            "申报里程与高德实测驾车里程存在偏差",
            confidence,
            f"申报={comparison.get('reported_km')}km，实测={comparison.get('actual_km')}km，偏差={comparison.get('discrepancy_pct')}%",
            "deterministic",
        ))
    return anomalies


def _detect_time_conflicts(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """仅在路线耗时已验证时计算同一员工的行程重叠。"""
    grouped = defaultdict(list)
    for record in records:
        route = record.get("route") or {}
        if route.get("status") != "success" or _number(route.get("duration_min")) <= 0:
            continue
        start = _parse_start(record)
        if start is None:
            continue
        grouped[(record.get("employee_name"), record.get("trip_date"))].append((start, record))

    anomalies = []
    for trips in grouped.values():
        trips.sort(key=lambda item: item[0])
        for index, (start, record) in enumerate(trips):
            duration = _number((record.get("route") or {}).get("duration_min"))
            end = start + timedelta(minutes=duration)
            for next_start, next_record in trips[index + 1:]:
                if next_start >= end:
                    break
                overlap = round((end - next_start).total_seconds() / 60, 1)
                anomaly = _anomaly(
                    str(record.get("record_id", "unknown")),
                    "time_conflict",
                    "已验证路线耗时与后续行程出发时间发生重叠",
                    0.95,
                    f"预计结束={end:%H:%M}，后续出发={next_start:%H:%M}，重叠={overlap}分钟",
                    "deterministic",
                )
                anomaly["related_record_ids"] = [str(next_record.get("record_id", "unknown"))]
                anomalies.append(anomaly)
    return anomalies


def _detect_duplicate_trips(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """检测关键字段完全一致的重复行程。"""
    seen = {}
    anomalies = []
    for record in records:
        key = tuple(str(record.get(field, "")).strip().lower() for field in (
            "employee_name", "trip_date", "departure_time", "origin", "destination", "vehicle_plate"
        ))
        if not all(key[:5]):
            continue
        if key not in seen:
            seen[key] = record
            continue
        first = seen[key]
        anomaly = _anomaly(
            str(record.get("record_id", "unknown")),
            "duplicate_trip",
            "员工、日期、时间、起终点和车辆均与另一条记录相同",
            0.95,
            f"重复记录={first.get('record_id')}",
            "deterministic",
        )
        anomaly["related_record_ids"] = [str(first.get("record_id", "unknown"))]
        anomalies.append(anomaly)
    return anomalies


def _detect_daily_mileage(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按员工和日期汇总已验证里程；无实测时只标记申报总量待复核。"""
    grouped = defaultdict(list)
    for record in records:
        grouped[(record.get("employee_name"), record.get("trip_date"))].append(record)
    anomalies = []
    for trips in grouped.values():
        verified = [
            _number((record.get("route") or {}).get("distance_km"))
            for record in trips
            if (record.get("route") or {}).get("status") == "success"
        ]
        if len(verified) == len(trips) and sum(verified) > 500:
            anomalies.append(_anomaly(
                str(trips[0].get("record_id", "unknown")),
                "excessive_daily_mileage",
                "同一员工单日已验证驾车里程超过 500km",
                0.75,
                f"高德实测合计={sum(verified):.1f}km",
                "deterministic",
            ))
            continue
        reported_total = sum(_number(record.get("reported_mileage")) for record in trips)
        if reported_total > 500:
            anomalies.append(_anomaly(
                str(trips[0].get("record_id", "unknown")),
                "reported_daily_mileage_review",
                "同一员工单日申报里程超过 500km，因地图不可用需人工核验",
                0.6,
                f"申报合计={reported_total:.1f}km，实际里程未核验",
                "deterministic",
            ))
    return anomalies


def _parse_start(record: dict[str, Any]) -> datetime | None:
    """解析行程日期和出发时间。"""
    try:
        return datetime.strptime(
            f"{record.get('trip_date', '')} {record.get('departure_time', '')}",
            "%Y-%m-%d %H:%M",
        )
    except (TypeError, ValueError):
        return None


def _invoke_model(prompt: str) -> str:
    """使用当前 MiniMax 配置执行一次批量复杂异常复核。"""
    from agents.llm_client import llm

    response = llm.invoke(prompt)
    content = response.content
    if isinstance(content, str):
        return content
    return json.dumps(content, ensure_ascii=False)


def _extract_json_object(text: str) -> dict[str, Any]:
    """从模型输出中提取首个完整 JSON 对象。"""
    if not isinstance(text, str):
        return {}
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.IGNORECASE)
    try:
        payload = json.loads(cleaned)
        return payload if isinstance(payload, dict) else {}
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start < 0 or end <= start:
            return {}
        try:
            payload = json.loads(cleaned[start:end + 1])
            return payload if isinstance(payload, dict) else {}
        except json.JSONDecodeError:
            return {}


_DUPLICATE_KEY_FIELDS = ("employee_name", "trip_date", "origin", "destination")


def _same_trip_fields(
    records_by_id: dict[str, dict[str, Any]],
    record_id: str,
    related_ids: list[str],
) -> bool:
    """重复行程必须能在员工、日期、起止地点上逐字段对上。"""
    primary = records_by_id.get(record_id)
    if not primary:
        return False
    for related_id in related_ids:
        other = records_by_id.get(related_id)
        if not other:
            return False
        for field in _DUPLICATE_KEY_FIELDS:
            if str(primary.get(field, "")).strip().lower() != str(other.get(field, "")).strip().lower():
                return False
    return True


def _anomaly(
    record_id: str,
    anomaly_type: str,
    description: str,
    confidence: float,
    evidence: str,
    source: str,
) -> dict[str, Any]:
    """构造统一异常结构。"""
    return {
        "record_id": record_id,
        "type": anomaly_type,
        "description": description,
        "confidence": round(float(confidence), 3),
        "evidence": evidence,
        "source": source,
        "related_record_ids": [],
    }


def _number(value: Any) -> float:
    """安全转换数值。"""
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0
