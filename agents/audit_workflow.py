"""基于 LangGraph 的确定性外勤审计工作流。"""

import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from agents.anomaly import (
    detect_complex_anomalies,
    detect_deterministic_anomalies,
    detect_history_anomalies,
    merge_anomalies,
)
from agents.geo import geocode_pair, route_mileage_data
from agents.report import build_audit_report, review_audit_report, save_report
from agents.router import RouteDecision, route_request
from agents.tools import compare_mileage, extract_trip_data
from config import VERIFY_CONFIG


class AuditState(TypedDict, total=False):
    """四阶段审计及反思修复所需的显式状态。"""

    user_input: str
    file_path: str
    meta: dict[str, Any]
    records: list[dict[str, Any]]
    anomalies: list[dict[str, Any]]
    history_result: dict[str, Any]
    deterministic_anomalies: list[dict[str, Any]]
    llm_anomalies: list[dict[str, Any]]
    report: str
    report_path: str
    review_issues: list[str]
    review_passed: bool
    repair_count: int
    progress_message: str
    history_progress_message: str
    deterministic_progress_message: str
    llm_progress_message: str
    error: str


def create_initial_state(user_input: str, decision: RouteDecision | None = None) -> AuditState:
    """根据确定性路由结果创建审计初始状态。"""
    decision = decision or route_request(user_input)
    if decision.mode != "audit" or not decision.file_paths:
        raise ValueError("审计工作流需要支持的上传报告")
    return {
        "user_input": user_input,
        "file_path": decision.file_paths[0],
        "meta": {},
        "records": [],
        "anomalies": [],
        "history_result": {},
        "deterministic_anomalies": [],
        "llm_anomalies": [],
        "report": "",
        "report_path": "",
        "review_issues": [],
        "review_passed": False,
        "repair_count": 0,
        "progress_message": "审计工作流已启动",
        "error": "",
    }


def parse_document_node(state: AuditState) -> dict[str, Any]:
    """第一阶段：解析文档，结构缺失时调用当前配置模型做 JSON 回退提取。"""
    file_path = state["file_path"]
    raw_result = extract_trip_data.invoke({"file_path": file_path})
    try:
        parsed = json.loads(raw_result)
    except json.JSONDecodeError:
        parsed = {"meta": {"parse_errors": ["解析器返回了无效 JSON"]}, "records": []}

    meta = parsed.get("meta") or {}
    meta["file_path"] = file_path
    records = parsed.get("records") or []
    raw_preview = parsed.get("raw_text_preview", "")
    if not records and raw_preview:
        fallback_records = _llm_extract_records(raw_preview)
        if fallback_records:
            records = fallback_records
            meta["record_count"] = len(records)
            meta["parse_method"] = "llm_fallback"
            meta.setdefault("parse_errors", []).append("结构化解析失败，已使用智能提取方式补充解析")

    normalized = [_normalize_record(record, index) for index, record in enumerate(records)]
    parse_errors = meta.get("parse_errors") or []
    detail = str(parse_errors[-1]) if parse_errors else "文档未提取到可核验的结构化行程记录"
    error = "" if normalized else detail
    return {
        "meta": meta,
        "records": normalized,
        "progress_message": (
            f"文档解析完成：{len(normalized)} 条记录"
            if normalized else f"文档解析未完成：{detail}"
        ),
        "error": error,
    }


def geo_verification_node(state: AuditState) -> dict[str, Any]:
    """第二阶段：并行执行起终点编码、路线规划和三色里程判定。"""
    records = state.get("records") or []
    if not records:
        return {"records": [], "progress_message": "地理核验跳过：没有有效记录"}

    max_workers = min(8, max(1, len(records)))
    with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="geo-record") as executor:
        verified_records = list(executor.map(_verify_record_geo, records))
    verified_count = sum(
        1 for record in verified_records if (record.get("route") or {}).get("status") == "success"
    )
    return {
        "records": verified_records,
        "progress_message": f"地理核验完成：{verified_count}/{len(records)} 条取得高德实测路线",
    }


def history_anomaly_detection_node(state: AuditState) -> dict[str, Any]:
    """第三阶段分支：查询历史记忆并检测地点和里程模式。"""
    records = state.get("records") or []
    result = detect_history_anomalies(
        records,
        VERIFY_CONFIG["regular_location_threshold"],
    ) if records else {"checks": {}, "anomalies": []}
    return {
        "history_result": result,
        "history_progress_message": f"历史模式检测完成：{len(result.get('anomalies', []))} 项",
    }


def deterministic_anomaly_detection_node(state: AuditState) -> dict[str, Any]:
    """第三阶段分支：执行里程、时间、重复和单日总量规则。"""
    records = state.get("records") or []
    anomalies = detect_deterministic_anomalies(records) if records else []
    return {
        "deterministic_anomalies": anomalies,
        "deterministic_progress_message": f"确定性规则检测完成：{len(anomalies)} 项",
    }


def llm_anomaly_detection_node(state: AuditState) -> dict[str, Any]:
    """第三阶段分支：使用 MiniMax 单次批量复核跨记录关系。"""
    records = state.get("records") or []
    anomalies = detect_complex_anomalies(records) if records else []
    return {
        "llm_anomalies": anomalies,
        "llm_progress_message": f"跨记录智能复核完成：{len(anomalies)} 项",
    }


def merge_anomalies_node(state: AuditState) -> dict[str, Any]:
    """第三阶段汇合：补充历史检查并融合三路异常。"""
    records = deepcopy(state.get("records") or [])
    history_result = state.get("history_result") or {"checks": {}, "anomalies": []}
    checks = history_result.get("checks", {})
    for record in records:
        record["historical_check"] = checks.get(str(record.get("record_id", "")), {})
    anomalies = merge_anomalies(
        history_result.get("anomalies", []),
        state.get("deterministic_anomalies") or [],
        state.get("llm_anomalies") or [],
    )
    return {
        "records": records,
        "anomalies": anomalies,
        "progress_message": f"三路异常融合完成：去重后 {len(anomalies)} 项",
    }


def report_generation_node(state: AuditState) -> dict[str, Any]:
    """第四阶段：从结构化状态确定性生成报告。"""
    report = build_audit_report({
        "meta": state.get("meta", {}),
        "records": state.get("records", []),
        "anomalies": state.get("anomalies", []),
    })
    return {"report": report, "progress_message": "结构化审计报告已生成"}


def review_report_node(state: AuditState) -> dict[str, Any]:
    """反思节点：检查报告覆盖率和未经验证的推断。"""
    issues = review_audit_report(state.get("report", ""), state.get("records", []))
    result: dict[str, Any] = {
        "review_issues": issues,
        "review_passed": not issues,
        "progress_message": "报告复核通过" if not issues else f"报告复核发现 {len(issues)} 项问题",
    }
    if not issues:
        result["report_path"] = save_report(state.get("report", ""), state.get("file_path", "audit"))
    return result


def repair_report_node(state: AuditState) -> dict[str, Any]:
    """修复节点：丢弃有问题文本并从可信结构化状态重新生成。"""
    repaired = build_audit_report({
        "meta": state.get("meta", {}),
        "records": state.get("records", []),
        "anomalies": state.get("anomalies", []),
    })
    return {
        "report": repaired,
        "repair_count": int(state.get("repair_count", 0)) + 1,
        "progress_message": "报告已按结构化证据修复，准备再次复核",
    }


def _after_review(state: AuditState) -> str:
    """复核失败时最多进入一次修复循环。"""
    if state.get("review_issues") and int(state.get("repair_count", 0)) < 1:
        return "repair_report"
    return END


def _after_parse(state: AuditState) -> str:
    """没有结构化记录时停止后续核验，避免生成空报告。"""
    return "geo_verification" if state.get("records") else END


def build_audit_graph():
    """构建并编译确定性审计 DAG。"""
    graph = StateGraph(AuditState)
    graph.add_node("parse_document", parse_document_node)
    graph.add_node("geo_verification", geo_verification_node)
    graph.add_node("history_anomaly_detection", history_anomaly_detection_node)
    graph.add_node("deterministic_anomaly_detection", deterministic_anomaly_detection_node)
    graph.add_node("llm_anomaly_detection", llm_anomaly_detection_node)
    graph.add_node("merge_anomalies", merge_anomalies_node)
    graph.add_node("report_generation", report_generation_node)
    graph.add_node("review_report", review_report_node)
    graph.add_node("repair_report", repair_report_node)
    graph.add_edge(START, "parse_document")
    graph.add_conditional_edges("parse_document", _after_parse, ["geo_verification", END])
    anomaly_branches = [
        "history_anomaly_detection",
        "deterministic_anomaly_detection",
        "llm_anomaly_detection",
    ]
    for branch in anomaly_branches:
        graph.add_edge("geo_verification", branch)
    graph.add_edge(anomaly_branches, "merge_anomalies")
    graph.add_edge("merge_anomalies", "report_generation")
    graph.add_edge("report_generation", "review_report")
    graph.add_conditional_edges("review_report", _after_review, ["repair_report", END])
    graph.add_edge("repair_report", "review_report")
    return graph.compile()


audit_graph = build_audit_graph()


def _verify_record_geo(record: dict[str, Any]) -> dict[str, Any]:
    """核验单条记录并保持异常隔离。"""
    verified = deepcopy(record)
    origin = str(record.get("origin", ""))
    destination = str(record.get("destination", ""))
    try:
        origin_geo, destination_geo = geocode_pair(origin, destination)
        route = route_mileage_data(
            origin,
            destination,
            str(origin_geo.get("location", "")),
            str(destination_geo.get("location", "")),
        )
        verified["geo_origin"] = origin_geo
        verified["geo_destination"] = destination_geo
        verified["route"] = route
        if route.get("status") == "success" and float(route.get("distance_km", 0) or 0) > 0:
            comparison_raw = compare_mileage.invoke({
                "reported": float(record.get("reported_mileage", 0) or 0),
                "actual": float(route.get("distance_km", 0)),
            })
            verified["mileage_comparison"] = json.loads(comparison_raw)
        else:
            verified["mileage_comparison"] = {
                "reported_km": float(record.get("reported_mileage", 0) or 0),
                "actual_km": 0,
                "discrepancy_km": None,
                "discrepancy_pct": None,
                "status": "unverified",
            }
    except Exception as error:
        verified["geo_origin"] = {"status": "error", "error": str(error)}
        verified["geo_destination"] = {"status": "error", "error": str(error)}
        verified["route"] = {"status": "amap_unavailable", "distance_km": 0, "duration_min": 0}
        verified["mileage_comparison"] = {
            "reported_km": float(record.get("reported_mileage", 0) or 0),
            "actual_km": 0,
            "discrepancy_km": None,
            "discrepancy_pct": None,
            "status": "unverified",
        }
    return verified


def _llm_extract_records(raw_text: str) -> list[dict[str, Any]]:
    """调用 MiniMax 将非结构化文本回退提取为行程 JSON。"""
    from agents.llm_client import llm

    prompt = (
        "从下面外勤文本提取行程，只输出严格 JSON 对象，不得补充原文没有的数据。"
        "格式：{\"records\":[{\"employee_name\":\"\",\"trip_date\":\"YYYY-MM-DD\","
        "\"departure_time\":\"HH:MM\",\"origin\":\"\",\"destination\":\"\","
        "\"reported_mileage\":0,\"trip_purpose\":\"\",\"vehicle_plate\":\"\"}]}。\n原文："
        + raw_text[:6000]
    )
    try:
        response = llm.invoke(prompt)
        content = response.content if isinstance(response.content, str) else json.dumps(response.content, ensure_ascii=False)
        payload = _extract_json(content)
        records = payload.get("records", []) if isinstance(payload, dict) else []
        return [record for record in records if isinstance(record, dict)]
    except Exception:
        return []


def _extract_json(text: str) -> dict[str, Any]:
    """从可能带代码块的模型响应中提取 JSON。"""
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


def _normalize_record(record: dict[str, Any], index: int) -> dict[str, Any]:
    """统一字段类型并补充稳定记录标识。"""
    normalized = dict(record)
    employee = str(normalized.get("employee_name", "unknown")).strip() or "unknown"
    trip_date = str(normalized.get("trip_date", "unknown")).strip() or "unknown"
    normalized["employee_name"] = employee
    normalized["trip_date"] = _normalize_date(trip_date)
    normalized["departure_time"] = _normalize_time(normalized.get("departure_time", ""))
    normalized["origin"] = str(normalized.get("origin", "")).strip()
    normalized["destination"] = str(normalized.get("destination", "")).strip()
    try:
        normalized["reported_mileage"] = float(normalized.get("reported_mileage", 0) or 0)
    except (TypeError, ValueError):
        normalized["reported_mileage"] = 0.0
    normalized["record_id"] = str(
        normalized.get("record_id") or f"{employee}_{trip_date}_{index}"
    )
    return normalized


def _normalize_date(value: Any) -> str:
    """把常见 Word、Excel 日期表示统一为 YYYY-MM-DD。"""
    text = str(value or "").strip()
    for pattern in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d", "%Y年%m月%d日"):
        try:
            return datetime.strptime(text, pattern).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return text


def _normalize_time(value: Any) -> str:
    """把常见 Word、Excel 时间表示统一为 HH:MM。"""
    text = str(value or "").strip()
    for pattern in ("%H:%M", "%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, pattern).strftime("%H:%M")
        except ValueError:
            continue
    return text
