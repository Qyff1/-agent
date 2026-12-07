"""基于结构化证据生成和复核外勤审计报告。"""

import os
import re
from collections import Counter, defaultdict
from datetime import datetime
from typing import Any


_PROJECT_ROOT = os.path.dirname(os.path.dirname(__file__))
_OUTPUT_DIR = os.path.join(_PROJECT_ROOT, "storage", "outputs")
_BANNED_UNVERIFIED_CLAIMS = (
    "实际约",
    "实际里程约",
    "一般超过",
    "通常超过",
    "根据地理常识",
    "物理上不可能",
    "公司政策",
    "审批规定",
)


def build_audit_report(findings: dict[str, Any]) -> str:
    """只使用结构化工具证据生成完整 Markdown 报告。"""
    meta = findings.get("meta") or {}
    records = findings.get("records") or []
    anomalies = findings.get("anomalies") or []
    anomalies_by_record = defaultdict(list)
    for anomaly in anomalies:
        anomalies_by_record[str(anomaly.get("record_id", ""))].append(anomaly)

    risk_by_record = {
        str(record.get("record_id", "unknown")): _record_risk(
            anomalies_by_record.get(str(record.get("record_id", "unknown")), [])
        )
        for record in records
    }
    risk_counts = Counter(risk_by_record.values())
    unverified_count = sum(
        1 for record in records if (record.get("route") or {}).get("status") != "success"
    )
    overall = "🔴 高风险" if risk_counts["red"] else (
        "🟡 中风险" if risk_counts["yellow"] else "🟢 低风险"
    )

    lines = [
        "# 🔍 外勤行程核验审计报告",
        "",
        "## 一、审计概览",
        "",
        f"- 源文件：`{_safe(meta.get('file_name') or meta.get('file_path') or '未知')}`",
        f"- 生成时间：{datetime.now():%Y-%m-%d %H:%M}",
        f"- 记录总数：{len(records)}",
        f"- 整体风险：{overall}",
        f"- 风险统计：🔴 {risk_counts['red']} / 🟡 {risk_counts['yellow']} / 🟢 {risk_counts['green']}",
        f"- 地理未核验：⚪ {unverified_count}",
        "",
    ]
    if unverified_count:
        lines.extend([
            "> ⚠️ 高德地理数据未覆盖全部记录。未成功取得地图证据的记录只展示申报里程，禁止作实际里程偏差结论。",
            "",
        ])

    lines.extend([
        "## 二、逐条核验结果",
        "",
        "| 记录ID | 员工 | 日期/时间 | 路线 | 申报km | 实测km | 偏差 | 历史 | 风险 |",
        "|---|---|---|---|---:|---:|---:|---|---|",
    ])
    for record in records:
        record_id = str(record.get("record_id", "unknown"))
        route = record.get("route") or {}
        comparison = record.get("mileage_comparison") or {}
        history = record.get("historical_check") or {}
        verified = route.get("status") == "success" and _number(route.get("distance_km")) > 0
        actual_text = f"{_number(route.get('distance_km')):.1f}" if verified else "未核验"
        deviation_text = (
            f"{_number(comparison.get('discrepancy_pct')):.1f}%"
            if verified and comparison.get("status") in {"green", "yellow", "red"}
            else "未判定"
        )
        if history.get("skipped"):
            history_text = "未核验"
        elif history:
            history_text = (
                f"{history.get('historical_visit_count', 0)}次 / "
                f"均值{_number(history.get('historical_mileage_avg')):.1f}km"
            )
        else:
            history_text = "无"
        risk_text = {"red": "🔴", "yellow": "🟡", "green": "🟢"}[risk_by_record[record_id]]
        lines.append(
            "| {record_id} | {employee} | {date} {time} | {origin} → {destination} | {reported:.1f} | "
            "{actual} | {deviation} | {history} | {risk} |".format(
                record_id=_safe(record_id),
                employee=_safe(record.get("employee_name", "")),
                date=_safe(record.get("trip_date", "")),
                time=_safe(record.get("departure_time", "")),
                origin=_safe(record.get("origin", "")),
                destination=_safe(record.get("destination", "")),
                reported=_number(record.get("reported_mileage")),
                actual=actual_text,
                deviation=deviation_text,
                history=_safe(history_text),
                risk=risk_text,
            )
        )

    lines.extend(["", "## 三、异常证据", ""])
    if not anomalies:
        lines.append("未发现有确定证据支持的异常。")
    else:
        for anomaly in anomalies:
            confidence = _number(anomaly.get("confidence"))
            marker = "🔴" if confidence >= 0.8 else ("🟡" if confidence >= 0.5 else "🟢")
            related = anomaly.get("related_record_ids") or []
            related_text = f"；关联记录：{', '.join(map(str, related))}" if related else ""
            lines.append(
                f"- {marker} **{_safe(anomaly.get('record_id'))} / {_safe(anomaly.get('type'))}** "
                f"（置信度 {confidence:.0%}，来源 `{_safe(anomaly.get('source'))}`）："
                f"{_safe(anomaly.get('description'))}。证据：{_safe(anomaly.get('evidence'))}{_safe(related_text)}"
            )

    lines.extend([
        "",
        "## 四、处置建议",
        "",
        "- 🔴 高风险记录：暂停自动通过，交由人工复核原始凭证和业务证明。",
        "- 🟡 中风险记录：补充导航、通行或审批证据后再处理。",
        "- ⚪ 地理未核验记录：高德服务恢复后重新执行地理和里程核验。",
        "- 🟢 低风险仅表示当前结构化规则未发现高置信度异常，不替代财务终审。",
        "",
        "## 五、系统说明",
        "",
        "本报告由确定性工作流生成。地图实测、历史统计、规则检测和 LLM 跨记录复核均保留来源标记；"
        "LLM 结论未经确定性证据支持时不会转化为实测里程或时间冲突。",
    ])
    return "\n".join(lines)


def review_audit_report(report: str, records: list[dict[str, Any]]) -> list[str]:
    """检查报告覆盖率和未经验证的事实性表述。"""
    issues = []
    if not report.strip():
        return ["报告为空"]
    for record in records:
        record_id = str(record.get("record_id", ""))
        if record_id and record_id not in report:
            issues.append(f"缺少记录：{record_id}")
        route = record.get("route") or {}
        if route.get("status") != "success" and record_id:
            row = next((line for line in report.splitlines() if record_id in line and line.startswith("|")), "")
            if row and "未核验" not in row:
                issues.append(f"未核验记录被写成实测值：{record_id}")
    for phrase in _BANNED_UNVERIFIED_CLAIMS:
        if phrase in report:
            issues.append(f"包含未经验证的推断表述：{phrase}")
    if "## 二、逐条核验结果" not in report or "## 三、异常证据" not in report:
        issues.append("报告结构不完整")
    return issues


def save_report(report: str, source_path: str) -> str:
    """把最终报告保存为可下载的 Markdown 文件。"""
    os.makedirs(_OUTPUT_DIR, exist_ok=True)
    source_stem = os.path.splitext(os.path.basename(source_path))[0] or "audit"
    safe_stem = re.sub(r"[^a-zA-Z0-9一-鿿_-]", "_", source_stem)[:60]
    filename = f"audit_report_{safe_stem}_{datetime.now():%Y%m%d_%H%M%S}.md"
    output_path = os.path.join(_OUTPUT_DIR, filename)
    with open(output_path, "w", encoding="utf-8") as file:
        file.write(report)
    return output_path


def _record_risk(anomalies: list[dict[str, Any]]) -> str:
    """按最高置信度映射三色风险。"""
    highest = max((_number(item.get("confidence")) for item in anomalies), default=0)
    if highest >= 0.8:
        return "red"
    if highest >= 0.5:
        return "yellow"
    return "green"


def _safe(value: Any) -> str:
    """清理 Markdown 表格和换行字符。"""
    return str(value or "").replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _number(value: Any) -> float:
    """安全转换数值。"""
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0
