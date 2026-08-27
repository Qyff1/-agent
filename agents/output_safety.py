"""清理面向用户的文本，避免内部调用协议和服务器路径泄露。"""

import json
import re
from typing import Any


_INTERNAL_TOOL_LABELS = {
    "read_local_file": "读取报告内容",
    "extract_trip_data": "解析行程数据",
    "geocode_address": "核验地点信息",
    "calculate_route_mileage": "核验驾车里程",
    "compare_mileage": "比对申报里程",
    "check_historical_patterns": "检查历史异常",
    "search_knowledge": "核对制度规则",
    "generate_audit_report": "生成审查报告",
    "annotate_document": "标注原始报告",
    "save_memory": "保存审查结论",
}

_CALL_MARKER_RE = re.compile(
    r"\[(?:tool|function)\s*call\]|\[工具调用\]",
    re.IGNORECASE,
)
_TAGGED_CALL_RE = re.compile(
    r"<(?:tool_call|function_call)>.*?</(?:tool_call|function_call)>",
    re.IGNORECASE | re.DOTALL,
)
_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.IGNORECASE | re.DOTALL)
_WINDOWS_PATH_RE = re.compile(r"\b[A-Za-z]:(?:\\\\|\\)[^\r\n\"'<>|]+")
_UNIX_FILE_PATH_RE = re.compile(
    r"(?<![\w:])/(?:home|tmp|var|opt|Users)/[^\s\]\[\"'<>|]+",
    re.IGNORECASE,
)


def _coerce_text(content: Any) -> str:
    """兼容模型返回的字符串或文本块列表。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "".join(parts)
    return str(content or "")


def _find_json_end(text: str, start: int) -> int | None:
    """从左花括号开始寻找带字符串转义处理的 JSON 结束位置。"""
    if start >= len(text) or text[start] != "{":
        return None

    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue

        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index + 1
    return None


def _strip_marked_call_blocks(text: str) -> str:
    """删除带调用标记的 JSON 载荷，支持嵌套参数对象。"""
    while True:
        marker = _CALL_MARKER_RE.search(text)
        if not marker:
            return text

        cursor = marker.end()
        while cursor < len(text) and text[cursor].isspace():
            cursor += 1

        if text.startswith("```", cursor):
            line_end = text.find("\n", cursor)
            cursor = line_end + 1 if line_end != -1 else cursor + 3
            while cursor < len(text) and text[cursor].isspace():
                cursor += 1

        payload_end = _find_json_end(text, cursor)
        if payload_end is None:
            line_end = text.find("\n", marker.end())
            payload_end = len(text) if line_end == -1 else line_end + 1
        else:
            cursor = payload_end
            while cursor < len(text) and text[cursor].isspace():
                cursor += 1
            if text.startswith("```", cursor):
                payload_end = cursor + 3

        text = f"{text[:marker.start()].rstrip()}\n{text[payload_end:].lstrip()}"


def _strip_unmarked_internal_json(text: str) -> str:
    """删除没有调用标记、但明确包含内部名称和参数的纯 JSON 响应。"""
    stripped = text.strip()
    if not (stripped.startswith("{") and stripped.endswith("}")):
        return text
    try:
        payload = json.loads(stripped)
    except (TypeError, ValueError, json.JSONDecodeError):
        return text
    if not isinstance(payload, dict):
        return text
    name = str(payload.get("name", ""))
    if name in _INTERNAL_TOOL_LABELS and "arguments" in payload:
        return ""
    return text


def _strip_internal_code_fence(match: re.Match[str]) -> str:
    """仅移除包含内部调用字段的代码块，保留普通代码示例。"""
    body = match.group(1)
    has_protocol_fields = '"arguments"' in body and '"name"' in body
    has_internal_name = any(name in body for name in _INTERNAL_TOOL_LABELS)
    return "" if has_protocol_fields and has_internal_name else match.group(0)


def sanitize_user_visible_text(content: Any) -> str:
    """返回适合展示给用户的业务文本，不包含内部协议、参数或绝对路径。"""
    text = _coerce_text(content)
    text = _TAGGED_CALL_RE.sub("", text)
    text = _strip_marked_call_blocks(text)
    text = _CODE_FENCE_RE.sub(_strip_internal_code_fence, text)
    text = _strip_unmarked_internal_json(text)

    for internal_name, business_label in _INTERNAL_TOOL_LABELS.items():
        escaped_name = re.escape(internal_name)
        text = re.sub(
            rf"首先\s*(?:调用|使用)\s*`?{escaped_name}`?(?:\s*工具)?",
            f"首先{business_label}",
            text,
            flags=re.IGNORECASE,
        )
        text = re.sub(
            rf"(?:调用|使用)\s*`?{escaped_name}`?(?:\s*工具)?",
            business_label,
            text,
            flags=re.IGNORECASE,
        )
        text = re.sub(
            rf"(?<![\w-])`?{escaped_name}`?(?![\w-])",
            business_label,
            text,
            flags=re.IGNORECASE,
        )

    text = _WINDOWS_PATH_RE.sub("已上传文件", text)
    text = _UNIX_FILE_PATH_RE.sub("已上传文件", text)
    text = re.sub(r"读取报告内容\s*查看文件内容", "读取报告内容", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
