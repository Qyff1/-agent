"""文档问答、审查解释和澄清分支的统一事件服务。"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from typing import Any

from agents.audit_qa import answer_audit_question
from agents.audit_service import workflow_event
from agents.document_parser import DocumentParseError
from agents.document_qa import answer_document_request, prepare_document
from agents.router import RouteDecision
from agents.workflow_view import AUDIT_NODE_IDS


_AUDIT_TASK_NODES = [node for node in AUDIT_NODE_IDS if node != "parse_document"]


async def stream_context_response_events(
    route: RouteDecision,
    user_input: str,
    history: list[dict[str, Any]],
) -> AsyncIterator[dict[str, Any]]:
    """按语义路由执行非审查分支，并输出与前端一致的真实状态事件。"""
    if route.mode == "document":
        async for event in _stream_document_response(route, user_input, history):
            yield event
        return
    if route.mode == "explain":
        async for event in _stream_audit_explanation(user_input, history):
            yield event
        return
    if route.mode == "clarify":
        async for event in _stream_clarification(route):
            yield event
        return
    raise ValueError(f"不支持的上下文响应模式：{route.mode}")


async def _stream_document_response(
    route: RouteDecision,
    user_input: str,
    history: list[dict[str, Any]],
) -> AsyncIterator[dict[str, Any]]:
    """真实解析报告后完成总结、翻译或内容问答。"""
    started_at = time.monotonic()
    yield workflow_event(
        "router",
        "completed",
        "已理解为报告内容处理，不启动完整审查",
        elapsed_ms=0,
        activate_nodes=["parse_document"],
        skip_nodes=_AUDIT_TASK_NODES,
        active_edges=["router-audit"],
        reset=True,
    )
    try:
        document = prepare_document(route.file_paths[0])
    except DocumentParseError as error:
        yield workflow_event(
            "parse_document",
            "failed",
            error.user_message,
            elapsed_ms=round((time.monotonic() - started_at) * 1000),
            complete_edges=["router-audit"],
            skip_nodes=["direct_llm", "response_done"],
        )
        yield {"type": "error", "content": error.user_message}
        return

    yield workflow_event(
        "parse_document",
        "completed",
        "报告内容提取完成，正在理解用户要求",
        elapsed_ms=round((time.monotonic() - started_at) * 1000),
        activate_nodes=["direct_llm"],
        active_edges=["parse-direct"],
        complete_edges=["router-audit"],
    )
    answer_started_at = time.monotonic()
    answer = await answer_document_request(user_input, document, history)
    yield {"type": "response", "content": answer}
    yield workflow_event(
        "direct_llm",
        "completed",
        "报告内容回答完成",
        elapsed_ms=round((time.monotonic() - answer_started_at) * 1000),
        activate_nodes=["response_done"],
        active_edges=["direct-done"],
        complete_edges=["parse-direct"],
    )
    yield workflow_event(
        "response_done",
        "completed",
        "文档回答已交付",
        elapsed_ms=0,
        complete_edges=["direct-done"],
    )


async def _stream_audit_explanation(
    user_input: str,
    history: list[dict[str, Any]],
) -> AsyncIterator[dict[str, Any]]:
    """解读已有报告，不重新执行任何审查节点。"""
    started_at = time.monotonic()
    yield workflow_event(
        "router",
        "completed",
        "已理解为对现有审查结果的追问，不重新执行任务",
        elapsed_ms=0,
        activate_nodes=["direct_llm"],
        skip_nodes=AUDIT_NODE_IDS,
        active_edges=["router-direct"],
        reset=True,
    )
    answer = await answer_audit_question(user_input, history)
    yield {"type": "response", "content": answer}
    yield workflow_event(
        "direct_llm",
        "completed",
        "已有审查结果解释完成",
        elapsed_ms=round((time.monotonic() - started_at) * 1000),
        activate_nodes=["response_done"],
        active_edges=["direct-done"],
        complete_edges=["router-direct"],
    )
    yield workflow_event(
        "response_done",
        "completed",
        "审查结果解释已交付",
        elapsed_ms=0,
        complete_edges=["direct-done"],
    )


async def _stream_clarification(route: RouteDecision) -> AsyncIterator[dict[str, Any]]:
    """意图不明确时先确认，不擅自执行报告任务。"""
    answer = build_clarification_response(route)
    yield workflow_event(
        "router",
        "completed",
        "当前要求不足以授权执行任务，先确认处理方式",
        elapsed_ms=0,
        activate_nodes=["direct_llm"],
        skip_nodes=AUDIT_NODE_IDS,
        active_edges=["router-direct"],
        reset=True,
    )
    yield {"type": "response", "content": answer}
    yield workflow_event(
        "direct_llm",
        "completed",
        "已向用户确认下一步处理方式",
        elapsed_ms=0,
        activate_nodes=["response_done"],
        active_edges=["direct-done"],
        complete_edges=["router-direct"],
    )
    yield workflow_event(
        "response_done",
        "completed",
        "等待用户明确下一步要求",
        elapsed_ms=0,
        complete_edges=["direct-done"],
    )


def build_clarification_response(route: RouteDecision) -> str:
    """给出与当前上下文匹配的非执行式确认。"""
    if route.file_paths:
        return (
            "我已经关联到你上传的报告，但不会在意图不明确时自动执行审查。"
            "你可以直接说“开始审查”来运行完整流程，也可以说“只总结报告”、"
            "“翻译报告”，或者直接询问已有审查结果。"
        )
    return "我还不能确定你希望执行什么操作，请直接说明是要审查报告、处理文档，还是咨询审查规则。"
