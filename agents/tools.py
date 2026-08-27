"""
工具定义模块
包含通用工具 + 外勤行程核验专用工具
每个工具使用 @tool 装饰器注册
"""
import os
import json
import re
from datetime import datetime
from typing import Dict, Any

from langchain.tools import tool
import requests
import docx
from docx.shared import RGBColor, Pt
from docx.oxml.ns import qn

from agents.document_parser import DocumentParseError, SUPPORTED_DOCUMENT_EXTENSIONS, extract_document
from agents.trip_document_parser import parse_trip_document

# ============================================================
# 路径常量
# ============================================================
_UPLOAD_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'storage', 'uploads')
_PROJECT_ROOT = os.path.dirname(os.path.dirname(__file__))
_OUTPUT_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'storage', 'outputs')

os.makedirs(_OUTPUT_DIR, exist_ok=True)


# ============================================================
# 通用工具
# ============================================================

@tool
def web_search(query: str, count: int = 10) -> str:
    """
    使用 Bocha Web Search API 进行网页搜索。

    参数:
    - query: 搜索关键词
    - count: 返回的搜索结果数量（默认10）

    返回:
    - 搜索结果的详细信息
    """
    BOCHA_API_KEY = os.getenv("BOCHA_API_KEY", "")
    url = 'https://api.bochaai.com/v1/web-search'
    headers = {
        'Authorization': f'Bearer {BOCHA_API_KEY}',
        'Content-Type': 'application/json'
    }
    data = {"query": query, "freshness": "noLimit", "summary": True, "count": count}

    response = requests.post(url, headers=headers, json=data)
    if response.status_code != 200:
        return f"搜索API请求失败，状态码: {response.status_code}"

    json_response = response.json()
    try:
        if json_response["code"] != 200 or not json_response["data"]:
            return f"搜索失败: {json_response.get('msg', '未知错误')}"

        webpages = json_response["data"]["webPages"]["value"]
        if not webpages:
            return "未找到相关结果。"

        formatted_results = ""
        for idx, page in enumerate(webpages, start=1):
            formatted_results += (
                f"引用: {idx}\n"
                f"标题: {page['name']}\n"
                f"URL: {page['url']}\n"
                f"摘要: {page['summary']}\n"
                f"网站名称: {page['siteName']}\n"
                f"发布时间: {page['dateLastCrawled']}\n\n"
            )
        return formatted_results.strip()
    except Exception as e:
        return f"搜索结果解析失败: {str(e)}"


@tool
def search_knowledge(query: str) -> str:
    """
    使用 RAG 语义搜索本地知识库 (knowledge.md) 和对话记忆 (memory.md)。
    当遇到不确定的问题时，**必须先调用此工具**查找本地知识。

    参数:
    - query: 搜索查询语句

    返回:
    - 知识库中语义相关的条目内容及来源
    """
    try:
        from agents.rag import get_rag
        rag = get_rag()
        result = rag.search(query, top_k=5)
        return result['formatted']
    except ImportError:
        knowledge_path = os.path.join(_PROJECT_ROOT, "data", "knowledge.md")
        memory_path = os.path.join(_PROJECT_ROOT, "data", "memory.md")
        parts = []
        for path, label in [(knowledge_path, "知识库"), (memory_path, "对话记忆")]:
            if os.path.exists(path):
                with open(path, 'r', encoding='utf-8') as f:
                    content = f.read()[:2000]
                parts.append(f"## {label}\n{content}")
        return '\n\n'.join(parts) if parts else "本地知识库和记忆中暂无内容。"
    except Exception as e:
        return f"知识库搜索失败: {str(e)}"


@tool
def save_memory(title: str, content: str, memory_type: str = "其他") -> str:
    """
    将重要信息保存到项目记忆文件 memory.md 中，用于跨对话记忆持久化。

    参数:
    - title: 记忆标题
    - content: 记忆内容
    - memory_type: 记忆类型（偏好/决策/问题/代码/其他/外勤记录）

    返回:
    - 保存成功或失败的提示信息
    """
    memory_path = os.path.join(_PROJECT_ROOT, "data", "memory.md")
    if not os.path.exists(memory_path):
        return f"记忆文件不存在: {memory_path}"

    from agents.evidence import get_persistence_rejection
    rejection = get_persistence_rejection(title, content, memory_type)
    if rejection:
        return f"拒绝保存记忆: {rejection}"

    date_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    entry = (
        f"\n### [{datetime.now().strftime('%Y-%m-%d')}] {title}\n"
        f"- **类型**: {memory_type}\n"
        f"- **时间**: {date_str}\n"
        f"- **内容**: {content}\n"
    )

    try:
        with open(memory_path, "r", encoding="utf-8") as f:
            existing = f.read()
        if f"[{datetime.now().strftime('%Y-%m-%d')}] {title}" in existing:
            return f"记忆已存在: {title}"

        with open(memory_path, "a", encoding="utf-8") as f:
            f.write(entry)

        try:
            from agents.rag import get_rag
            rag = get_rag()
            rag.add_entry(
                text=entry,
                title=f"[{datetime.now().strftime('%Y-%m-%d')}] {title}",
                source_type="memory",
                metadata={"type_name": memory_type}
            )
        except Exception:
            pass

        return f"记忆已保存: {title}\n类型: {memory_type}\n内容预览: {content[:100]}..."
    except Exception as e:
        return f"保存记忆失败: {str(e)}"


@tool
def save_knowledge(title: str, content: str, category: str = "通用", tags: str = "") -> str:
    """
    将知识点保存到项目知识库文件 knowledge.md 中。

    参数:
    - title: 知识标题
    - content: 知识内容
    - category: 知识分类（如 审计规则/外勤政策/异常模式）
    - tags: 标签，逗号分隔

    返回:
    - 保存成功或失败的提示信息
    """
    knowledge_path = os.path.join(_PROJECT_ROOT, "data", "knowledge.md")
    if not os.path.exists(knowledge_path):
        return f"知识库文件不存在: {knowledge_path}"

    from agents.evidence import get_persistence_rejection
    rejection = get_persistence_rejection(title, content, category)
    if rejection:
        return f"拒绝保存知识: {rejection}"

    date_str = datetime.now().strftime("%Y-%m-%d")
    tags_str = tags if tags else category
    entry = (
        f"\n### [{category}] {title}\n"
        f"- **标签**: {tags_str}\n"
        f"- **内容**: {content}\n"
        f"- **来源**: 审计系统自动记录\n"
        f"- **更新**: {date_str}\n"
    )

    try:
        with open(knowledge_path, "r", encoding="utf-8") as f:
            existing = f.read()
        if f"[{category}] {title}" in existing:
            return f"知识条目已存在: {title}"

        with open(knowledge_path, "a", encoding="utf-8") as f:
            f.write(entry)

        try:
            from agents.rag import get_rag
            rag = get_rag()
            rag.add_entry(
                text=entry,
                title=f"[{category}] {title}",
                source_type="knowledge",
                metadata={"category": category, "tags": tags_str}
            )
        except Exception:
            pass

        return f"知识已保存: [{category}] {title}"
    except Exception as e:
        return f"保存知识失败: {str(e)}"


@tool
def read_local_file(file_path: str) -> str:
    """
    读取本地文件内容。支持 Word、Excel、PDF、演示文稿、文本和图片报告。

    参数:
    - file_path: 文件的绝对路径

    返回:
    - 提取后的文件文字内容 | 失败返回业务可读的错误字符串
    """
    if not os.path.exists(file_path):
        alt_path = os.path.join(_UPLOAD_DIR, os.path.basename(file_path))
        if os.path.exists(alt_path):
            file_path = alt_path
        else:
            if os.path.isdir(_UPLOAD_DIR):
                for f in os.listdir(_UPLOAD_DIR):
                    if file_path in f or f.endswith(file_path):
                        file_path = os.path.join(_UPLOAD_DIR, f)
                        break
                else:
                    return "读取文件失败：文件不存在"
            else:
                return "读取文件失败：文件不存在"

    try:
        suffix = os.path.splitext(file_path)[-1].lower()
        if suffix not in SUPPORTED_DOCUMENT_EXTENSIONS:
            return f"读取文件失败：暂不支持 {suffix or '无扩展名'} 格式"
        extraction = extract_document(file_path)
        content = extraction.text
        is_memory_file = os.path.basename(file_path) == "memory.md"
        max_len = 10000 if is_memory_file else 5000
        if len(content) > max_len:
            content = content[:max_len] + "\n...内容过长，已截断"
        return content.strip()
    except DocumentParseError as e:
        return f"读取文件失败：{e.user_message}"
    except Exception as e:
        return "读取文件失败：文档内容提取过程中发生异常"


# ============================================================
# 外勤行程核验专用工具
# ============================================================

@tool
def extract_trip_data(file_path: str) -> str:
    """
    解析外勤报告文档，提取结构化行程数据。

    参数:
    - file_path: 文档文件的绝对路径

    返回:
    - JSON格式的行程数据，包含 meta 和 records
    """
    return json.dumps(parse_trip_document(file_path), ensure_ascii=False, indent=2)


@tool
def geocode_address(address: str) -> str:
    """
    使用高德地图MCP将地址转换为坐标和标准化名称。

    参数:
    - address: 原始地址字符串

    返回:
    - JSON: {original, standardized, lng, lat, adcode, status}
    """
    import json as _json
    from agents.geo import geocode_address_data

    # 统一委托给带 LRU、REST、MCP 降级的地理服务。
    return _json.dumps(geocode_address_data(address), ensure_ascii=False, indent=2)


@tool
def calculate_route_mileage(origin: str, destination: str) -> str:
    """
    使用高德地图计算两地之间的真实驾车里程和预计时间。

    参数:
    - origin: 出发地地址
    - destination: 目的地地址

    返回:
    - JSON: {origin, destination, distance_km, duration_min, route_summary, status}
    """
    import json as _json
    from agents.geo import route_mileage_data

    # 统一委托给带 LRU、REST、MCP 降级的路线服务。
    return _json.dumps(route_mileage_data(origin, destination), ensure_ascii=False, indent=2)


@tool
def compare_mileage(reported: float, actual: float) -> str:
    """
    比对申报里程与实际里程，计算偏差并给出状态标记。

    参数:
    - reported: 申报里程（公里）
    - actual: 高德地图实际里程（公里）

    返回:
    - JSON: {reported, actual, discrepancy_km, discrepancy_pct, status, over_reported}
    """
    import json as _json
    from config import VERIFY_CONFIG

    if actual <= 0:
        return _json.dumps({
            "reported_km": reported,
            "actual_km": actual,
            "discrepancy_km": reported,
            "discrepancy_pct": 100.0,
            "status": "unverified",
            "over_reported": True,
            "note": "实际里程为0或无效，无法比对"
        }, ensure_ascii=False, indent=2)

    threshold = VERIFY_CONFIG.get("mileage_threshold_pct", 15)
    warn_pct = VERIFY_CONFIG.get("mileage_warn_pct", 5)

    discrepancy = reported - actual
    pct = abs(discrepancy) / actual * 100

    if pct > threshold:
        status = "red"
    elif pct > warn_pct:
        status = "yellow"
    else:
        status = "green"

    return _json.dumps({
        "reported_km": reported,
        "actual_km": actual,
        "discrepancy_km": round(discrepancy, 1),
        "discrepancy_pct": round(pct, 2),
        "status": status,
        "over_reported": discrepancy > 0
    }, ensure_ascii=False, indent=2)


@tool
def check_historical_patterns(employee: str, location: str) -> str:
    """
    查询员工历史出行模式，检测是否为常规行程。

    参数:
    - employee: 员工姓名
    - location: 目的地地址

    返回:
    - JSON: {employee, location, visit_count, is_regular, historical_mileage_avg, patterns}
    """
    import json as _json

    try:
        from agents.history import analyze_historical_pattern
        from config import VERIFY_CONFIG

        result = analyze_historical_pattern(
            employee=employee,
            location=location,
            regular_threshold=VERIFY_CONFIG.get("regular_location_threshold", 3),
        )
        return _json.dumps(result, ensure_ascii=False, indent=2)
    except Exception as e:
        return _json.dumps({
            "employee": employee, "location": location,
            "visit_count": 0, "is_regular": False,
            "error": str(e)
        }, ensure_ascii=False, indent=2)


@tool
def generate_audit_report(findings_json: str) -> str:
    """
    汇总所有核验结果，生成结构化Markdown审计报告。

    参数:
    - findings_json: JSON字符串，包含所有核验步骤的输出

    返回:
    - Markdown格式的完整审计报告
    """
    import json as _json

    try:
        findings = _json.loads(findings_json) if isinstance(findings_json, str) else findings_json
    except _json.JSONDecodeError:
        return f"# 审计报告生成失败\n\n无法解析输入数据，请检查JSON格式。\n\n原始输入:\n```\n{findings_json[:500]}\n```"

    from agents.report import build_audit_report

    # 报告由统一的确定性生成器输出，避免模型和工具模板不一致。
    return build_audit_report(findings)


@tool
def annotate_document(file_path: str, issues_json: str) -> str:
    """
    对原始 docx 文档添加高亮标注，标记异常行程数据。

    参数:
    - file_path: 原始 docx 文件路径
    - issues_json: JSON字符串，异常项列表 [{record_id, field, status, note}]

    返回:
    - 标注后的文件保存路径
    """
    import json as _json
    import shutil

    try:
        issues = _json.loads(issues_json) if isinstance(issues_json, str) else issues_json
    except _json.JSONDecodeError:
        return f"标注失败: 无法解析异常数据 JSON"

    if not os.path.exists(file_path):
        alt = os.path.join(_UPLOAD_DIR, os.path.basename(file_path))
        if os.path.exists(alt):
            file_path = alt
        else:
            return f"标注失败: 文件不存在 {file_path}"

    if not file_path.lower().endswith(".docx"):
        return "标注失败: 仅支持 docx 格式文件的标注"

    try:
        # 复制文件到输出目录
        base_name = os.path.splitext(os.path.basename(file_path))[0]
        output_name = f"{base_name}_audited_{datetime.now().strftime('%Y%m%d_%H%M%S')}.docx"
        output_path = os.path.join(_OUTPUT_DIR, output_name)
        shutil.copy2(file_path, output_path)

        # 打开副本进行标注
        doc_obj = docx.Document(output_path)

        for issue in issues:
            status = issue.get("status", "yellow")
            note = issue.get("note", "")
            highlight_color = "RED" if status == "red" else "YELLOW"

            # 在文档末尾添加审计批注页
            doc_obj.add_paragraph("─" * 40)
            p = doc_obj.add_paragraph()
            run = p.add_run(f"[审计标注] ")
            run.bold = True
            run.font.size = Pt(10)

            label_run = p.add_run(
                f"记录: {issue.get('record_id', '?')} | "
                f"字段: {issue.get('field', '?')} | "
                f"状态: {status.upper()} | "
                f"说明: {note}"
            )
            label_run.font.size = Pt(10)
            if status == "red":
                label_run.font.color.rgb = RGBColor(255, 0, 0)
            else:
                label_run.font.color.rgb = RGBColor(255, 165, 0)

        doc_obj.save(output_path)
        return _json.dumps({
            "success": True,
            "output_path": output_path,
            "output_name": output_name,
            "issues_annotated": len(issues),
            "note": "已在新文件中添加审计批注（文末），原始文件未修改"
        }, ensure_ascii=False, indent=2)

    except Exception as e:
        return f"标注文档失败: {str(e)}"


# ============================================================
# 工具注册表
# ============================================================
TOOLS = [
    # 通用工具
    search_knowledge,
    web_search,
    read_local_file,
    save_memory,
    save_knowledge,
    # 外勤核验专用工具
    extract_trip_data,
    geocode_address,
    calculate_route_mileage,
    compare_mileage,
    check_historical_patterns,
    generate_audit_report,
    annotate_document,
]


def get_tools_metadata() -> list:
    """获取所有已注册工具的元数据信息（供前端展示）"""
    metadata = []
    for t in TOOLS:
        name = getattr(t, 'name', str(t))
        description = getattr(t, 'description', "无描述")
        short_desc = description.split('\n')[0] if description else "无描述"

        args_schema_str = "无参数"
        args_schema = getattr(t, 'args_schema', None)
        if args_schema:
            try:
                args_schema_str = str(args_schema.schema())
            except Exception:
                args_schema_str = "无法解析参数"

        metadata.append({
            "name": name,
            "description": short_desc,
            "full_description": description,
            "args_schema": args_schema_str,
        })
    return metadata
