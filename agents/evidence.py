"""审计结果持久化前的确定性证据门禁。"""

import re


_AUDIT_SCOPE_PATTERN = re.compile(r"外勤|审计|核验|异常|行程")
_UNVERIFIED_PATTERN = re.compile(
    r"高德.{0,8}不可用|地图.{0,8}不可用|mcp.{0,8}不可用|"
    r"未核验|降级模式|地理常识|估算|实际里程约|参考里程",
    re.IGNORECASE,
)


def get_persistence_rejection(title: str, content: str, scope: str) -> str | None:
    """审计类内容含未核验信号时返回拒绝原因，普通知识不受影响。"""
    audit_context = " ".join((title, scope))
    if not _AUDIT_SCOPE_PATTERN.search(audit_context):
        return None

    match = _UNVERIFIED_PATTERN.search(content)
    if match is None:
        return None
    return f"内容包含未核验证据标志“{match.group(0)}”，不得写入长期记忆或知识库"
