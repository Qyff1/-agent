"""前端流程画布使用的真实节点和执行边定义。"""

from typing import Any


WORKFLOW_NODES: list[dict[str, Any]] = [
    {
        "id": "router",
        "kind": "分流",
        "label": "识别请求类型",
        "description": "识别外勤审查请求和已上传的支持文件",
        "code_ref": "agents/router.py · route_request",
        "x": 450,
        "y": 24,
    },
    {
        "id": "direct_llm",
        "kind": "问答",
        "label": "理解、解释与回复",
        "description": "理解用户意图，解释已有审查结果，或完成岗位咨询与文档问答",
        "code_ref": "agents/chat.py · ChatManager.chat",
        "x": 135,
        "y": 150,
    },
    {
        "id": "parse_document",
        "kind": "解析",
        "label": "解析并规范化文档",
        "description": "读取正文与表格，文字层不足时使用本地 OCR，再规范化行程字段",
        "code_ref": "agents/audit_workflow.py · parse_document_node",
        "x": 450,
        "y": 142,
    },
    {
        "id": "geo_verification",
        "kind": "核验",
        "label": "地理与里程核验",
        "description": "核验起终点位置、驾车路线、里程和预计用时",
        "code_ref": "agents/audit_workflow.py · geo_verification_node",
        "x": 450,
        "y": 246,
    },
    {
        "id": "history_anomaly_detection",
        "kind": "并行",
        "label": "历史模式检测",
        "description": "目的地频次与同路线历史里程基线",
        "code_ref": "agents/audit_workflow.py · history_anomaly_detection_node",
        "x": 135,
        "y": 362,
    },
    {
        "id": "deterministic_anomaly_detection",
        "kind": "并行",
        "label": "确定性规则检测",
        "description": "里程偏差、时序冲突、重复与单日总量",
        "code_ref": "agents/audit_workflow.py · deterministic_anomaly_detection_node",
        "x": 450,
        "y": 362,
    },
    {
        "id": "llm_anomaly_detection",
        "kind": "并行",
        "label": "跨记录智能复核",
        "description": "单次批量检查字段矛盾和复杂关联",
        "code_ref": "agents/audit_workflow.py · llm_anomaly_detection_node",
        "x": 765,
        "y": 362,
    },
    {
        "id": "merge_anomalies",
        "kind": "汇总",
        "label": "三路异常融合去重",
        "description": "按记录、类型和关联记录去重并按置信度排序",
        "code_ref": "agents/audit_workflow.py · merge_anomalies_node",
        "x": 450,
        "y": 474,
    },
    {
        "id": "report_generation",
        "kind": "报告",
        "label": "确定性报告生成",
        "description": "从结构化证据构建完整 Markdown 审计报告",
        "code_ref": "agents/audit_workflow.py · report_generation_node",
        "x": 450,
        "y": 578,
    },
    {
        "id": "review_report",
        "kind": "复核",
        "label": "证据边界反思复核",
        "description": "检查覆盖率、未核验事实和报告结构",
        "code_ref": "agents/audit_workflow.py · review_report_node",
        "x": 450,
        "y": 682,
    },
    {
        "id": "repair_report",
        "kind": "修复",
        "label": "报告确定性修复",
        "description": "复核失败时丢弃问题文本并重新生成",
        "code_ref": "agents/audit_workflow.py · repair_report_node",
        "x": 765,
        "y": 682,
    },
    {
        "id": "response_done",
        "kind": "完成",
        "label": "响应与报告交付",
        "description": "审查报告已复核完成并可供下载",
        "code_ref": "app.py · sse_event('done')",
        "x": 135,
        "y": 578,
    },
]


WORKFLOW_EDGES: list[dict[str, str]] = [
    {"id": "router-direct", "source": "router", "target": "direct_llm", "label": "普通消息"},
    {"id": "router-audit", "source": "router", "target": "parse_document", "label": "报告任务"},
    {"id": "direct-done", "source": "direct_llm", "target": "response_done", "label": "岗位回复"},
    {"id": "parse-direct", "source": "parse_document", "target": "direct_llm", "label": "内容问答"},
    {"id": "parse-geo", "source": "parse_document", "target": "geo_verification", "label": "结构化记录"},
    {"id": "geo-history", "source": "geo_verification", "target": "history_anomaly_detection", "label": "并行"},
    {"id": "geo-rules", "source": "geo_verification", "target": "deterministic_anomaly_detection", "label": "并行"},
    {"id": "geo-llm", "source": "geo_verification", "target": "llm_anomaly_detection", "label": "并行"},
    {"id": "history-merge", "source": "history_anomaly_detection", "target": "merge_anomalies", "label": "历史异常"},
    {"id": "rules-merge", "source": "deterministic_anomaly_detection", "target": "merge_anomalies", "label": "规则异常"},
    {"id": "llm-merge", "source": "llm_anomaly_detection", "target": "merge_anomalies", "label": "智能复核"},
    {"id": "merge-report", "source": "merge_anomalies", "target": "report_generation", "label": "可信异常集"},
    {"id": "report-review", "source": "report_generation", "target": "review_report", "label": "完整报告"},
    {"id": "review-done", "source": "review_report", "target": "response_done", "label": "复核通过"},
    {"id": "review-repair", "source": "review_report", "target": "repair_report", "label": "发现问题"},
    {"id": "repair-review", "source": "repair_report", "target": "review_report", "label": "重新复核"},
]

AUDIT_NODE_IDS = [
    node["id"]
    for node in WORKFLOW_NODES
    if node["id"] not in {"router", "direct_llm", "response_done"}
]


def get_workflow_definition() -> dict[str, Any]:
    """返回流程画布尺寸、节点和真实执行边。"""
    return {
        "canvas": {"width": 900, "height": 800},
        "nodes": WORKFLOW_NODES,
        "edges": WORKFLOW_EDGES,
    }
