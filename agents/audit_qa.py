"""基于已完成审查报告的解释与追问能力。"""

from __future__ import annotations

import inspect
from typing import Any, Awaitable, Callable, Iterable

from agents.output_safety import sanitize_user_visible_text
from agents.router import AUDIT_RESULT_MARKERS, redact_file_references


_MAX_AUDIT_REPORT_CONTEXT = 18000


def find_latest_audit_report(history: Iterable[dict[str, Any]]) -> str:
    """从会话中取得最近一份已完成审查报告。"""
    for message in reversed(list(history)):
        if str(message.get("role", "")) != "assistant":
            continue
        content = str(message.get("content", ""))
        if sum(marker in content for marker in AUDIT_RESULT_MARKERS) >= 2:
            return content[:_MAX_AUDIT_REPORT_CONTEXT]
    return ""


async def answer_audit_question(
    user_input: str,
    history: Iterable[dict[str, Any]],
    *,
    invoke: Callable[[list[dict[str, str]]], Any | Awaitable[Any]] | None = None,
) -> str:
    """只解释已有报告，不重新执行文档、地图或异常检测。"""
    report = find_latest_audit_report(history)
    if not report:
        return "当前会话里还没有已完成的审查报告。你可以先上传报告并明确说“开始审查”。"

    messages = [
        {
            "role": "system",
            "content": (
                "你是企业外勤审查员工，当前只负责解释已经生成的审查报告。"
                "必须直接回答用户的问题，并引用报告中的具体记录、数值、规则或证据。"
                "不得重新执行审查，不得声称重新读取文件、调用地图或运行工具。"
                "报告没有提供的信息必须明确说无法从现有证据确定。"
                "要区分高风险触发原因、证据可信度和建议处置，不能把风险标记说成最终违规定性。"
                "不得展示内部函数名、参数或服务器路径。"
            ),
        },
        {
            "role": "user",
            "content": (
                f"用户追问：{redact_file_references(user_input)}\n\n"
                f"最近一次已完成审查报告：\n---\n{redact_file_references(report)}\n---"
            ),
        },
    ]
    if invoke is None:
        from agents.llm_client import llm

        response = await llm.ainvoke(messages)
    else:
        response = invoke(messages)
        if inspect.isawaitable(response):
            response = await response
    answer = sanitize_user_visible_text(getattr(response, "content", response))
    return answer or "现有报告已找到，但暂时没有生成可展示的解释。"
