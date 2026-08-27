"""审计工作流的同步结果与 SSE 实时节点事件适配层。"""

import os
import time
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import quote

from agents.audit_workflow import audit_graph, create_initial_state
from agents.router import RouteDecision


NODE_LABELS = {
    "parse_document": "解析并规范化文档",
    "geo_verification": "地图地理与里程核验",
    "history_anomaly_detection": "历史模式检测",
    "deterministic_anomaly_detection": "确定性规则检测",
    "llm_anomaly_detection": "跨记录智能复核",
    "merge_anomalies": "三路异常融合去重",
    "report_generation": "确定性报告生成",
    "review_report": "证据边界反思复核",
    "repair_report": "报告确定性修复",
}

PROGRESS_FIELDS = {
    "history_anomaly_detection": "history_progress_message",
    "deterministic_anomaly_detection": "deterministic_progress_message",
    "llm_anomaly_detection": "llm_progress_message",
}

ANOMALY_BRANCHES = {
    "history_anomaly_detection",
    "deterministic_anomaly_detection",
    "llm_anomaly_detection",
}


def workflow_event(
    node: str,
    status: str,
    text: str,
    *,
    elapsed_ms: int | None = None,
    activate_nodes: list[str] | None = None,
    skip_nodes: list[str] | None = None,
    active_edges: list[str] | None = None,
    complete_edges: list[str] | None = None,
    reset: bool = False,
) -> dict[str, Any]:
    """构造前端流程画布可直接消费的统一状态事件。"""
    return {
        "type": "status",
        "content": "workflow_progress",
        "node": node,
        "status": status,
        "text": text,
        "elapsed_ms": elapsed_ms,
        "activate_nodes": activate_nodes or [],
        "skip_nodes": skip_nodes or [],
        "active_edges": active_edges or [],
        "complete_edges": complete_edges or [],
        "reset": reset,
    }


async def run_audit(user_input: str, decision: RouteDecision | None = None) -> dict[str, Any]:
    """执行完整确定性审计并返回最终状态。"""
    return await audit_graph.ainvoke(create_initial_state(user_input, decision))


async def stream_audit_events(
    user_input: str,
    decision: RouteDecision | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """把真实 LangGraph 更新转换为开始、完成、失败和分支事件。"""
    accumulated: dict[str, Any] = dict(create_initial_state(user_input, decision))
    started_at = {"parse_document": time.monotonic()}
    completed_branches: set[str] = set()
    review_from_repair = False
    repair_used = False

    yield workflow_event(
        "router",
        "completed",
        "已识别外勤报告和审查要求，进入审查流程",
        elapsed_ms=0,
        activate_nodes=["parse_document"],
        skip_nodes=["direct_llm"],
        active_edges=["router-audit"],
        reset=True,
    )

    async for chunk in audit_graph.astream(accumulated, stream_mode="updates"):
        for node_name, update in chunk.items():
            if not isinstance(update, dict):
                continue
            accumulated.update(update)
            elapsed_ms = round((time.monotonic() - started_at.get(node_name, time.monotonic())) * 1000)
            progress_field = PROGRESS_FIELDS.get(node_name, "progress_message")
            text = str(update.get(progress_field) or f"{NODE_LABELS.get(node_name, node_name)}完成")
            event_kwargs: dict[str, Any] = {}
            node_status = "failed" if update.get("error") else "completed"

            if node_name == "parse_document":
                if update.get("error"):
                    event_kwargs = {
                        "skip_nodes": [
                            "geo_verification",
                            "history_anomaly_detection",
                            "deterministic_anomaly_detection",
                            "llm_anomaly_detection",
                            "merge_anomalies",
                            "report_generation",
                            "review_report",
                            "repair_report",
                            "response_done",
                        ],
                        "complete_edges": ["router-audit"],
                    }
                else:
                    event_kwargs = {
                        "activate_nodes": ["geo_verification"],
                        "active_edges": ["parse-geo"],
                        "complete_edges": ["router-audit"],
                    }
                    started_at["geo_verification"] = time.monotonic()
            elif node_name == "geo_verification":
                branches = sorted(ANOMALY_BRANCHES)
                event_kwargs = {
                    "activate_nodes": branches,
                    "active_edges": ["geo-history", "geo-rules", "geo-llm"],
                    "complete_edges": ["parse-geo"],
                }
                branch_started = time.monotonic()
                for branch in branches:
                    started_at[branch] = branch_started
            elif node_name in ANOMALY_BRANCHES:
                completed_branches.add(node_name)
                incoming_edge = {
                    "history_anomaly_detection": "geo-history",
                    "deterministic_anomaly_detection": "geo-rules",
                    "llm_anomaly_detection": "geo-llm",
                }[node_name]
                event_kwargs = {"complete_edges": [incoming_edge]}
                if completed_branches == ANOMALY_BRANCHES:
                    event_kwargs.update({
                        "activate_nodes": ["merge_anomalies"],
                        "active_edges": ["history-merge", "rules-merge", "llm-merge"],
                    })
                    started_at["merge_anomalies"] = time.monotonic()
            elif node_name == "merge_anomalies":
                event_kwargs = {
                    "activate_nodes": ["report_generation"],
                    "active_edges": ["merge-report"],
                    "complete_edges": ["history-merge", "rules-merge", "llm-merge"],
                }
                started_at["report_generation"] = time.monotonic()
            elif node_name == "report_generation":
                event_kwargs = {
                    "activate_nodes": ["review_report"],
                    "active_edges": ["report-review"],
                    "complete_edges": ["merge-report"],
                }
                started_at["review_report"] = time.monotonic()
            elif node_name == "review_report" and update.get("review_issues"):
                node_status = "failed"
                repair_used = True
                event_kwargs = {
                    "activate_nodes": ["repair_report"],
                    "active_edges": ["review-repair"],
                    "complete_edges": ["repair-review" if review_from_repair else "report-review"],
                }
                started_at["repair_report"] = time.monotonic()
            elif node_name == "repair_report":
                review_from_repair = True
                event_kwargs = {
                    "activate_nodes": ["review_report"],
                    "active_edges": ["repair-review"],
                    "complete_edges": ["review-repair"],
                }
                started_at["review_report"] = time.monotonic()
            elif node_name == "review_report":
                event_kwargs = {
                    "activate_nodes": ["response_done"],
                    "active_edges": ["review-done"],
                    "complete_edges": ["repair-review" if review_from_repair else "report-review"],
                    "skip_nodes": [] if repair_used else ["repair_report"],
                }
                started_at["response_done"] = time.monotonic()

            yield workflow_event(
                node_name,
                node_status,
                text,
                elapsed_ms=elapsed_ms,
                **event_kwargs,
            )

    report = str(accumulated.get("report", ""))
    if not report:
        raise RuntimeError(accumulated.get("error") or "审计工作流未生成报告")
    if not accumulated.get("review_passed"):
        raise RuntimeError("审计报告反思复核未通过，已停止交付")

    report_name = os.path.basename(str(accumulated.get("report_path", "")))
    yield workflow_event(
        "response_done",
        "completed",
        "审计报告已通过复核并完成交付",
        elapsed_ms=round((time.monotonic() - started_at.get("response_done", time.monotonic())) * 1000),
        complete_edges=["review-done"],
    )
    yield {
        "type": "response",
        "content": report,
        "report_path": accumulated.get("report_path", ""),
        "report_url": f"/api/reports/{quote(report_name)}" if report_name else "",
        "review_passed": True,
    }
