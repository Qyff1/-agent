"""普通问答、文档理解与外勤审计的混合语义路由。"""

import inspect
import json
import os
import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Iterable

from agents.document_parser import SUPPORTED_DOCUMENT_EXTENSIONS


AUDIT_KEYWORDS = (
    "审查",
    "审核",
    "核验",
    "审计",
    "复核",
    "查验",
    "检查",
    "分析",
    "全流程",
    "一键审核",
    "audit",
)
EXPLICIT_AUDIT_PHRASES = (
    "开始审查",
    "开始审核",
    "开始核验",
    "执行审查",
    "执行审核",
    "执行核验",
    "重新审查",
    "重新审核",
    "重新核验",
    "审查这份",
    "审核这份",
    "核验这份",
    "分析这份外勤报告",
    "执行全流程",
    "一键审核",
    "生成审计报告",
)
DOCUMENT_ONLY_KEYWORDS = (
    "仅总结",
    "只总结",
    "总结一下",
    "概括一下",
    "翻译",
    "提取原文",
    "提取文字",
    "读取内容",
    "内容是什么",
    "转成表格",
    "转为表格",
)
CONTINUATION_KEYWORDS = (
    "开始吧",
    "开始",
    "继续",
    "接着",
    "执行吧",
    "处理吧",
    "就这样",
    "好的",
    "可以",
    "行",
)
NEGATED_AUDIT_PHRASES = (
    "不要审查",
    "不用审查",
    "无需审查",
    "不需要审查",
    "先不审查",
    "不要审核",
    "不用审核",
    "无需审核",
    "不要核验",
    "不用核验",
)
AUDIT_RESULT_MARKERS = (
    "外勤行程核验审计报告",
    "审计概览",
    "逐条核验结果",
    "整体风险",
)
QUESTION_MARKERS = (
    "为什么",
    "为何",
    "什么原因",
    "怎么判断",
    "如何判断",
    "依据是什么",
    "依据",
    "哪些",
    "哪几",
    "是什么意思",
    "怎么处理",
    "怎么办",
    "解释",
    "说明一下",
)
AMBIGUOUS_ACTION_PHRASES = (
    "帮我看看",
    "看一下",
    "看看这个",
    "处理一下",
    "弄一下",
    "这个怎么样",
)
AUDIT_FILE_EXTENSIONS = set(SUPPORTED_DOCUMENT_EXTENSIONS)
_EXTENSION_PATTERN = "|".join(
    sorted((re.escape(extension.lstrip(".")) for extension in AUDIT_FILE_EXTENSIONS), key=len, reverse=True)
)
_UPLOAD_MARKER = re.compile(r"\[用户上传的文件路径:\s*(.+?)\]", re.IGNORECASE)
_ABSOLUTE_FILE = re.compile(
    rf"(?:[A-Za-z]:\\[^\r\n\]]+?\.(?:{_EXTENSION_PATTERN})|/[^\r\n\]]+?\.(?:{_EXTENSION_PATTERN}))",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class RouteDecision:
    """保存路由模式、关联文件和可解释原因。"""

    mode: str
    file_paths: tuple[str, ...]
    reason: str
    confidence: float = 1.0
    source: str = "rule"


def extract_uploaded_file_paths(user_input: str) -> tuple[str, ...]:
    """从前端上传标记或绝对路径中提取支持的审计文件。"""
    if not user_input:
        return ()

    candidates = []
    marker_match = _UPLOAD_MARKER.search(user_input)
    if marker_match:
        marker_text = marker_match.group(1)
        candidates.extend(_ABSOLUTE_FILE.findall(marker_text))
    candidates.extend(_ABSOLUTE_FILE.findall(user_input))

    unique_paths = []
    seen = set()
    for candidate in candidates:
        path = candidate.strip().strip('"\'')
        if os.path.splitext(path)[1].lower() not in AUDIT_FILE_EXTENSIONS:
            continue
        normalized = os.path.normcase(os.path.abspath(path))
        if normalized in seen:
            continue
        seen.add(normalized)
        unique_paths.append(os.path.abspath(path))
    return tuple(unique_paths)


def route_request(user_input: str) -> RouteDecision:
    """提供不依赖模型的保守路由，未获明确授权时不执行审查。"""
    lowered = (user_input or "").lower()
    file_paths = extract_uploaded_file_paths(user_input)

    if file_paths:
        if any(keyword in lowered for keyword in DOCUMENT_ONLY_KEYWORDS):
            return RouteDecision("document", file_paths, "明确要求进行非审查文档处理")
        if _has_explicit_audit_command(lowered) and not _looks_like_question(user_input):
            return RouteDecision("audit", file_paths, "明确授权执行外勤审查")
        return RouteDecision("clarify", file_paths, "已收到报告，但尚未获得明确执行授权")
    if any(keyword in lowered for keyword in AUDIT_KEYWORDS):
        return RouteDecision("chat", (), "命中审计关键词但未检测到支持的文件")
    return RouteDecision("chat", (), "未检测到待审查的报告")


async def route_request_with_context(
    user_input: str,
    history: Iterable[dict[str, Any]] = (),
    *,
    invoke: Callable[[list[dict[str, str]]], Any | Awaitable[Any]] | None = None,
) -> RouteDecision:
    """结合最近对话和附件元数据判断真实意图，失败时按岗位规则降级。"""
    history_items = list(history)
    current_paths = extract_uploaded_file_paths(user_input)
    historical_paths = _recent_uploaded_file_paths(history_items)
    file_paths = current_paths or historical_paths
    lowered = (user_input or "").lower()
    has_audit_result = _has_completed_audit(history_items)
    explicit_audit = _has_explicit_audit_command(lowered)
    asks_question = _looks_like_question(user_input)
    is_ambiguous = _looks_ambiguous_request(user_input)

    if not file_paths and not has_audit_result:
        return route_request(user_input)
    if any(keyword in lowered for keyword in DOCUMENT_ONLY_KEYWORDS):
        return RouteDecision("document", file_paths, "明确要求进行非审查文档处理", 1.0, "rule")
    if explicit_audit and file_paths and not asks_question:
        return RouteDecision("audit", file_paths, "明确授权执行外勤审查", 1.0, "rule")

    messages = _semantic_router_messages(
        user_input,
        history_items,
        file_paths,
        has_audit_result=has_audit_result,
    )
    try:
        if invoke is None:
            from agents.llm_client import llm

            response = await llm.ainvoke(messages)
        else:
            response = invoke(messages)
            if inspect.isawaitable(response):
                response = await response
        intent, confidence, reason = _parse_semantic_decision(_response_text(response))
        if intent == "audit" and asks_question:
            intent = "explain" if has_audit_result else "clarify"
            reason = "当前是询问语气，未视为执行授权"
            confidence = max(confidence, 0.9)
        elif intent == "audit" and is_ambiguous and not explicit_audit:
            intent = "clarify"
            reason = "当前表达未明确授权执行审查"
            confidence = max(confidence, 0.9)
        if intent in {"audit", "document"} and not file_paths:
            intent = "clarify"
            reason = "当前会话没有可执行的报告文件"
            confidence = max(confidence, 0.8)
        if intent == "explain" and not has_audit_result:
            intent = "clarify"
            reason = "当前会话尚无可解释的审查结果"
            confidence = max(confidence, 0.8)
        if confidence < 0.65:
            return _fallback_with_file_context(
                user_input,
                current_paths,
                historical_paths,
                history_items,
                has_audit_result,
            )
        return RouteDecision(intent, file_paths, reason, confidence, "semantic")
    except Exception:
        return _fallback_with_file_context(
            user_input,
            current_paths,
            historical_paths,
            history_items,
            has_audit_result,
        )


def redact_file_references(text: str) -> str:
    """在送入意图模型前移除服务器路径，仅保留“已上传报告”语义。"""
    value = _UPLOAD_MARKER.sub("[已上传报告]", text or "")
    return _ABSOLUTE_FILE.sub("[已上传报告]", value)


def _recent_uploaded_file_paths(history: list[dict[str, Any]]) -> tuple[str, ...]:
    """从最近几轮对话中恢复用户已经上传的报告。"""
    for message in reversed(history[-8:]):
        if str(message.get("role", "")) != "user":
            continue
        paths = extract_uploaded_file_paths(str(message.get("content", "")))
        if paths:
            return paths
    return ()


def _semantic_router_messages(
    user_input: str,
    history: list[dict[str, Any]],
    file_paths: tuple[str, ...],
    *,
    has_audit_result: bool,
) -> list[dict[str, str]]:
    """构建只包含安全元数据和短对话上下文的分类消息。"""
    recent_lines = []
    for message in history[-6:]:
        role = "用户" if str(message.get("role", "")) == "user" else "审查员工"
        content = redact_file_references(str(message.get("content", ""))).strip()
        if content:
            recent_lines.append(f"{role}：{content[:1200]}")
    file_names = "、".join(os.path.basename(path) for path in file_paths) or "无"
    context = "\n".join(recent_lines) or "无"
    current = redact_file_references(user_input).strip()
    system_prompt = (
        "你是企业外勤审查系统的意图分类器，只判断用户下一步要走哪条真实流程。"
        "必须结合最近对话理解‘开始吧、继续、好的’等承接语。"
        "可选 intent 只有 audit、explain、document、chat、clarify："
        "audit 表示用户明确要求现在执行或重新执行解析、地图核验、异常检测和报告生成；"
        "explain 表示用户在询问已经生成的审查结果，例如为什么是高风险、依据是什么、哪些记录异常；"
        "document 表示用户明确只想总结、翻译、摘录或询问文档内容，不执行审查；"
        "chat 表示与报告或审查结果无关的普通岗位咨询；"
        "clarify 表示只有上传动作、表达模糊，或是否执行任务尚不明确，需要先向用户确认。"
        "疑问句不是执行授权。只要是在追问已有结果，就必须选 explain，绝不能选 audit。"
        "报告刚上传但用户没有明确要求执行时，应选 clarify；"
        "只有明确命令或结合上下文可以确定为对已约定任务的确认时，才能选 audit。"
        "只输出单个 JSON 对象，不要输出 Markdown 或解释，格式为："
        '{"intent":"explain","confidence":0.95,"reason":"简短原因"}'
    )
    user_prompt = (
        f"最近对话：\n{context}\n\n"
        f"当前关联报告：{file_names}\n"
        f"当前会话已有已完成审查结果：{'是' if has_audit_result else '否'}\n"
        f"当前用户消息：{current or '无文字，仅上传了报告'}"
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


def _response_text(response: Any) -> str:
    """兼容模型文本响应和常见内容块。"""
    content = getattr(response, "content", response)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(item.get("text", "")) if isinstance(item, dict) else str(item)
            for item in content
        )
    return str(content or "")


def _parse_semantic_decision(raw_text: str) -> tuple[str, float, str]:
    """从模型回复中读取受限分类结果。"""
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text.strip(), flags=re.IGNORECASE)
    start = text.find("{")
    if start < 0:
        raise ValueError("意图分类结果缺少 JSON")
    payload, _ = json.JSONDecoder().raw_decode(text[start:])
    intent = str(payload.get("intent", "")).strip().lower()
    if intent not in {"audit", "explain", "document", "chat", "clarify"}:
        raise ValueError("意图分类结果超出允许范围")
    confidence = max(0.0, min(1.0, float(payload.get("confidence", 0))))
    reason = re.sub(r"[\r\n]+", " ", str(payload.get("reason", "语义理解完成"))).strip()[:80]
    return intent, confidence, reason or "语义理解完成"


def _fallback_with_file_context(
    user_input: str,
    current_paths: tuple[str, ...],
    historical_paths: tuple[str, ...],
    history: list[dict[str, Any]],
    has_audit_result: bool,
) -> RouteDecision:
    """语义分类不可用时坚持“问题只解释、执行需授权”的保守原则。"""
    lowered = (user_input or "").lower()
    if any(phrase in lowered for phrase in NEGATED_AUDIT_PHRASES):
        return RouteDecision("clarify", current_paths or historical_paths, "检测到明确的暂不审查要求", 0.7, "fallback")
    if has_audit_result and _looks_like_question(user_input):
        return RouteDecision("explain", historical_paths, "识别为对已有审查结果的追问", 0.8, "fallback")
    if (
        _has_explicit_audit_command(lowered)
        and not _looks_like_question(user_input)
        and (current_paths or historical_paths)
    ):
        return RouteDecision("audit", current_paths or historical_paths, "检测到明确执行授权", 0.8, "fallback")
    if current_paths:
        return RouteDecision("clarify", current_paths, "已收到新报告，但执行意图尚不明确", 0.7, "fallback")
    if historical_paths and any(
        keyword in lowered for keyword in CONTINUATION_KEYWORDS
    ) and _history_invited_audit(history):
        return RouteDecision("audit", historical_paths, "识别为上一轮报告审查的承接指令", 0.6, "fallback")
    return RouteDecision("chat", (), "语义判断不可用，且当前没有新的审查指令", 0.5, "fallback")


def _has_explicit_audit_command(lowered: str) -> bool:
    """仅把明确的执行表达视为审查授权。"""
    if any(phrase in lowered for phrase in NEGATED_AUDIT_PHRASES):
        return False
    if any(phrase in lowered for phrase in EXPLICIT_AUDIT_PHRASES):
        return True
    return bool(re.search(r"(?:开始|执行|立即|重新).{0,8}(?:审查|审核|核验|审计)", lowered))


def _has_completed_audit(history: list[dict[str, Any]]) -> bool:
    """判断最近助手消息中是否已经存在完整审查报告。"""
    for message in reversed(history[-8:]):
        if str(message.get("role", "")) != "assistant":
            continue
        content = str(message.get("content", ""))
        if sum(marker in content for marker in AUDIT_RESULT_MARKERS) >= 2:
            return True
    return False


def _looks_like_question(user_input: str) -> bool:
    """识别针对结果的疑问和解释请求。"""
    text = (user_input or "").strip().lower()
    return (
        "?" in text
        or "？" in text
        or any(marker in text for marker in QUESTION_MARKERS)
        or bool(re.search(r"(?:吗|么|呢|是否|能否|可否|有没有|是不是|该不该)", text))
    )


def _looks_ambiguous_request(user_input: str) -> bool:
    """识别只表达“看看/处理”或仅上传文件、但没有说明目标的请求。"""
    text = redact_file_references(user_input).replace("[已上传报告]", "")
    text = re.sub(r"[\s，。！？、,.!?：:；;]+", "", text).lower()
    if not text:
        return True
    return any(phrase in text for phrase in AMBIGUOUS_ACTION_PHRASES)


def _history_invited_audit(history: list[dict[str, Any]]) -> bool:
    """只有上一轮明确在等待审查确认时，承接语才构成授权。"""
    for message in reversed(history[-3:]):
        if str(message.get("role", "")) != "assistant":
            continue
        content = str(message.get("content", ""))
        return any(phrase in content for phrase in ("是否开始审查", "确认后开始审查", "可以开始审查", "等待你确认"))
    return False
