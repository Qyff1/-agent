"""
Flask 主应用 - 企业外勤核验智能Agent后端
提供前端页面服务和 REST API 接口
"""

from flask import Flask, request, jsonify, send_file, send_from_directory, Response, stream_with_context
from flask_cors import CORS
from werkzeug.utils import secure_filename
import os
import json
import time
import uuid
import queue
import threading

from agents.chat import ChatManager, RateLimitError
from agents.tools import TOOLS
from agents.mcp_services import get_all_mcp_services
from agents.skills import get_all_skills, detect_skill
from agents.llm_client import llm
from agents.audit_service import stream_audit_events, workflow_event
from agents.context_response_service import stream_context_response_events
from agents.output_safety import sanitize_user_visible_text
from agents.router import route_request_with_context
from agents.workflow_view import AUDIT_NODE_IDS, get_workflow_definition
import asyncio

from config import load_api_config

app = Flask(__name__, static_folder='static')
CORS(app)

# 初始化聊天管理器
chat_manager = ChatManager()

# ============================================================
# 文件上传配置
# ============================================================
UPLOAD_FOLDER = os.path.join(os.path.dirname(__file__), 'storage', 'uploads')
REPORT_FOLDER = os.path.join(os.path.dirname(__file__), 'storage', 'outputs')
ALLOWED_EXTENSIONS = {
    'txt', 'md', 'json', 'csv', 'py', 'log', 'html', 'xml', 'yaml', 'yml',
    'jpg', 'jpeg', 'png', 'gif', 'webp', 'bmp', 'svg',
    'docx', 'pdf', 'xlsx', 'xls', 'pptx', 'tif', 'tiff'
}
MAX_FILE_SIZE = 50 * 1024 * 1024  # 50MB

# 面向业务界面展示的审查能力，不暴露内部函数名与参数结构。
AUDIT_CAPABILITY_DEFINITIONS = (
    {
        'id': 'intent_understanding',
        'display_name': '上下文意图理解',
        'description': '结合对话判断应执行、解释、处理文档、普通回答还是先向用户确认。',
        'required': set(),
    },
    {
        'id': 'audit_explanation',
        'display_name': '审查结果智能解读',
        'description': '基于已有审查证据解释风险原因、规则依据和后续处理建议，不重复执行任务。',
        'required': set(),
    },
    {
        'id': 'report_parsing',
        'display_name': '报告解析',
        'description': '解析 Word、Excel、PDF、图片等员工报告，提取日期、地点、里程和出行目的。',
        'required': {'read_local_file', 'extract_trip_data'},
    },
    {
        'id': 'location_verification',
        'display_name': '地点核验',
        'description': '标准化起终点信息并核验地点有效性。',
        'required': {'geocode_address'},
    },
    {
        'id': 'mileage_verification',
        'display_name': '里程核验',
        'description': '取得驾车路线里程并比对员工申报值。',
        'required': {'calculate_route_mileage', 'compare_mileage'},
    },
    {
        'id': 'history_review',
        'display_name': '历史模式复核',
        'description': '检查陌生地点、同路线里程变化和历史基线。',
        'required': {'check_historical_patterns'},
    },
    {
        'id': 'policy_review',
        'display_name': '制度规则核对',
        'description': '依据公司制度和审查规则判断异常风险。',
        'required': {'search_knowledge'},
    },
    {
        'id': 'report_delivery',
        'display_name': '审查报告交付',
        'description': '汇总证据、异常、风险等级与处理建议。',
        'required': {'generate_audit_report'},
    },
)

SKILL_PUBLIC_DEFINITIONS = {
    'anomaly-detector': ('异常检测', '检查陌生地点、里程变化、时间冲突等异常。'),
    'document-parser': ('外勤报告解析', '解析员工提交的外勤报告并提取结构化行程记录。'),
    'geo-verifier': ('地理信息核验', '核验地址、驾车路线、实际里程和申报偏差。'),
    'knowledge': ('知识库查询', '审查过程中按需查询公司制度与历史审查依据。'),
    'memory': ('历史记录管理', '审查过程中按需读取经过验证的历史外勤记录。'),
    'report-generator': ('审查报告生成', '汇总证据、风险等级和处理建议并生成审查报告。'),
    'translation': ('多语言转换', '按需转换报告中的多语言内容。'),
}

os.makedirs(UPLOAD_FOLDER, exist_ok=True)
os.makedirs(REPORT_FOLDER, exist_ok=True)


def allowed_file(filename: str) -> bool:
    """检查文件扩展名是否在允许列表中"""
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


# ============================================================
# 页面路由
# ============================================================

@app.route('/')
def index():
    """返回前端主页面"""
    return send_file('static/index.html')


# ============================================================
# 会话管理 API

# ============================================================

@app.route('/api/create_session', methods=['POST'])
def create_session():
    """创建新的对话会话，返回 session_id"""
    session_id = str(uuid.uuid4())
    chat_manager.create_conversation(session_id)
    return jsonify({'session_id': session_id})


@app.route('/api/clear_session', methods=['POST'])
def clear_session():
    """清空指定会话的对话历史"""
    data = request.json or {}
    session_id = data.get('session_id')
    if session_id:
        chat_manager.clear_conversation(session_id)
    return jsonify({'success': True})


# ============================================================
# 聊天 API
# ============================================================

@app.route('/api/chat', methods=['POST'])
def chat():
    """
    发送消息并获取 AI 回复
    请求体: { "session_id": "...", "message": "..." }
    响应:   { "response": "..." }
    """
    data = request.json or {}
    session_id = data.get('session_id')
    message = data.get('message')

    if not session_id or not message:
        return jsonify({'error': '缺少必要参数 session_id 或 message'}), 400

    try:
        response = asyncio.run(chat_manager.chat(session_id, message))
        return jsonify({'response': response})
    except RateLimitError as e:
        return jsonify({'error': str(e), 'retry_after': '请稍等几秒后重试'}), 429
    except Exception as e:
        app.logger.error("聊天请求处理失败：%s", e)
        return jsonify({'error': '请求处理失败，请稍后重试。'}), 500


# ============================================================
# 审查能力、数据服务和流程信息 API（供前端面板展示）
# ============================================================

@app.route('/api/tools', methods=['GET'])
def list_tools():
    """返回业务能力及启用状态，不暴露内部函数名和参数结构。"""
    try:
        registered_names = {getattr(tool, 'name', '') for tool in TOOLS}
        capabilities = [
            {
                'id': item['id'],
                'display_name': item['display_name'],
                'description': item['description'],
                'enabled': item['required'].issubset(registered_names),
            }
            for item in AUDIT_CAPABILITY_DEFINITIONS
        ]
        return jsonify({'tools': capabilities, 'total': len(capabilities)})
    except Exception as e:
        app.logger.error("审查能力状态读取失败：%s", e)
        return jsonify({'error': '审查能力状态暂不可用', 'tools': []}), 500


@app.route('/api/mcp_services', methods=['GET'])
def list_mcp_services():
    """返回数据服务的业务描述和启用状态。"""
    try:
        services = get_all_mcp_services()
        public_services = [
            {
                'display_name': service.get('display_name', '外部数据服务'),
                'description': service.get('description', '为外勤审查提供外部核验数据。'),
                'enabled': bool(service.get('enabled')),
            }
            for service in services
        ]
        return jsonify({'mcp_services': public_services, 'total': len(public_services)})
    except Exception as e:
        app.logger.error("数据服务状态读取失败：%s", e)
        return jsonify({'error': '数据服务状态暂不可用', 'mcp_services': []}), 500


@app.route('/api/skills', methods=['GET'])
def list_skills():
    """返回审查流程的业务名称和启用状态。"""
    try:
        skills = get_all_skills()
        workflow_only_names = {'knowledge', 'memory'}
        public_skills = []
        for skill in skills:
            display_name, description = SKILL_PUBLIC_DEFINITIONS.get(
                skill.get('name'),
                ('审查流程', '处理外勤审查任务。'),
            )
            if skill.get('enabled'):
                status = 'enabled'
                status_text = '可直接触发'
            elif skill.get('name') in workflow_only_names:
                status = 'workflow'
                status_text = '流程内使用'
            else:
                status = 'disabled'
                status_text = '未启用'
            public_skills.append({
                'display_name': display_name,
                'description': description,
                'status': status,
                'status_text': status_text,
            })
        return jsonify({'skills': public_skills, 'total': len(public_skills)})
    except Exception as e:
        app.logger.error("审查流程状态读取失败：%s", e)
        return jsonify({'error': '审查流程状态暂不可用', 'skills': []}), 500


@app.route('/api/model_info', methods=['GET'])
def model_info():
    """只返回智能审查服务的运行状态。"""
    try:
        config = load_api_config('openai')
        return jsonify({
            'service_status': 'ready' if config.get('model_name') and config.get('api_key') else 'incomplete',
            'role_name': '企业外勤审查员工',
            'description': '智能审查服务已连接，可执行报告解析、异常核验和报告生成。',
        })
    except Exception as e:
        app.logger.error("智能审查服务状态读取失败：%s", e)
        return jsonify({'error': '智能审查服务状态暂不可用'}), 500


@app.route('/api/workflow_graph', methods=['GET'])
def workflow_graph():
    """返回与真实执行代码一致的流程节点和条件边。"""
    return jsonify(get_workflow_definition())


# ============================================================
# 文件上传 API
# ============================================================

@app.route('/api/upload_file', methods=['POST'])
def upload_file():
    """
    上传文件接口，支持拖拽上传
    返回服务器端文件路径供 read_local_file 工具使用
    """
    if 'file' not in request.files:
        return jsonify({'error': '没有找到文件'}), 400

    file = request.files['file']
    if file.filename == '':
        return jsonify({'error': '文件名为空'}), 400

    if not allowed_file(file.filename):
        return jsonify({'error': f'不支持的文件类型，支持: {", ".join(sorted(ALLOWED_EXTENSIONS))}'}), 400

    # 检查文件大小
    file.seek(0, os.SEEK_END)
    file_size = file.tell()
    file.seek(0)
    if file_size > MAX_FILE_SIZE:
        return jsonify({'error': f'文件大小超过限制 ({MAX_FILE_SIZE // 1024 // 1024}MB)'}), 400

    original_filename = file.filename
    suffix = original_filename.rsplit('.', 1)[1].lower() if '.' in original_filename else ''
    original_stem = original_filename.rsplit('.', 1)[0]
    safe_stem = secure_filename(original_stem) or 'upload'
    filename = f"{safe_stem}.{suffix}"
    # 添加时间戳避免文件名冲突
    unique_filename = f"{int(time.time() * 1000)}_{filename}"
    filepath = os.path.join(UPLOAD_FOLDER, unique_filename)
    file.save(filepath)

    return jsonify({
        'success': True,
        'file_path': filepath,
        'file_name': filename,
        'file_size': file_size,
        'file_type': suffix,
    })


@app.route('/api/reports/<path:filename>', methods=['GET'])
def download_report(filename):
    """下载审计工作流生成的 Markdown 报告。"""
    if filename != os.path.basename(filename) or not filename.lower().endswith('.md'):
        return jsonify({'error': '无效的报告文件名'}), 400
    return send_from_directory(REPORT_FOLDER, filename, as_attachment=True)


# ============================================================
# 知识库 API
# ============================================================

@app.route('/api/knowledge', methods=['GET'])
def list_knowledge():
    """解析 knowledge.md 并返回结构化知识条目列表"""
    import re

    knowledge_path = os.path.join(os.path.dirname(__file__), 'data', 'knowledge.md')
    if not os.path.exists(knowledge_path):
        return jsonify({'entries': [], 'total': 0})

    try:
        with open(knowledge_path, 'r', encoding='utf-8') as f:
            content = f.read()
    except Exception as e:
        return jsonify({'error': str(e), 'entries': []}), 500

    # 解析知识条目: ### [分类] 标题\n- **标签**: ...\n- **内容**: ...\n- **来源**: ...\n- **更新**: ...
    entries = []
    pattern = r'###\s*\[([^\]]+)\]\s*(.+?)\n- \*\*标签\*\*:\s*(.+?)\n- \*\*内容\*\*:\s*([\s\S]*?)(?:\n- \*\*来源\*\*:\s*(.+?))?\n- \*\*更新\*\*:\s*(.+?)\n'
    for match in re.finditer(pattern, content):
        entries.append({
            'category': match.group(1).strip(),
            'title': match.group(2).strip(),
            'tags': match.group(3).strip(),
            'content': match.group(4).strip().replace('\n- ', '\n'),
            'source': match.group(5).strip() if match.group(5) else '未知',
            'updated': match.group(6).strip(),
        })

    # 附加 RAG 状态
    rag_status = {}
    try:
        from agents.rag import get_rag
        rag = get_rag()
        rag_status = rag.get_stats()
    except Exception:
        rag_status = {'status': '未初始化', 'total_indexed': 0}

    return jsonify({'entries': entries, 'total': len(entries), 'rag': rag_status})


@app.route('/api/knowledge/reindex', methods=['POST'])
def reindex_knowledge():
    """强制重建 RAG 向量索引"""
    try:
        from agents.rag import init_rag
        stats = init_rag(force=True)
        return jsonify({
            'success': True,
            'message': '索引重建完成',
            'knowledge_count': stats.get('knowledge', 0),
            'memory_count': stats.get('memory', 0),
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


# ============================================================
# 对话保存 API
# ============================================================

@app.route('/api/save_conversation', methods=['POST'])
def save_conversation():
    """
    保存当前对话摘要到 memory.md
    请求体: { "session_id": "...", "messages": [...] }
    """
    from datetime import datetime

    data = request.json or {}
    session_id = data.get('session_id', '')
    messages = data.get('messages', [])
    manual = data.get('manual') is True

    if not manual:
        return jsonify({'success': False, 'error': '仅允许用户主动保存对话'}), 400

    if not messages:
        return jsonify({'success': False, 'error': '对话内容为空'}), 400

    # 构建对话摘要
    summary_parts = []
    for msg in messages:
        role = msg.get('role', 'unknown')
        content = msg.get('content', '')
        # 截断过长的内容
        if len(content) > 300:
            content = content[:300] + '...'
        summary_parts.append(f"[{role}] {content}")

    conversation_text = '\n'.join(summary_parts)
    date_str = datetime.now().strftime('%Y-%m-%d %H:%M')

    # 写入 memory.md
    memory_path = os.path.join(os.path.dirname(__file__), 'data', 'memory.md')
    entry = (
        f"\n### [{datetime.now().strftime('%Y-%m-%d')}] 对话记录 - {date_str}\n"
        f"- **类型**: 对话存档\n"
        f"- **时间**: {date_str}\n"
        f"- **会话ID**: {session_id}\n"
        f"- **内容**:\n"
        f"```\n{conversation_text}\n```\n"
    )

    try:
        with open(memory_path, 'a', encoding='utf-8') as f:
            f.write(entry)
        return jsonify({'success': True, 'message': '对话已保存到 memory.md'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


# ============================================================
# 流式聊天 API (SSE)
# ============================================================

@app.route('/api/chat/stream', methods=['POST'])
def chat_stream():
    """
    流式聊天接口，使用 Server-Sent Events 实时推送 Agent 响应
    事件类型:
      - status:  状态更新 (thinking / tool_call / tool_done)
      - response: AI 回复内容
      - error:    错误信息
      - done:     流结束
    """
    data = request.json or {}
    session_id = data.get('session_id')
    message = data.get('message')

    if not session_id or not message:
        return jsonify({'error': '缺少必要参数 session_id 或 message'}), 400

    def generate():
        q = queue.Queue()
        loop = asyncio.new_event_loop()

        async def stream_agent():
            # QPS 限流检测函数（内联，避免跨模块依赖）
            def _is_qps_error(err):
                err_str = str(err).lower()
                return any(kw in err_str for kw in [
                    'cuqps', 'qps', 'exceeded', 'rate', 'throttle', 'quota', 'too many requests'
                ])

            try:
                def _queue_workflow(event):
                    event_data = {key: value for key, value in event.items() if key != "type"}
                    q.put(sse_event("status", event_data))

                # 确保会话存在
                if session_id not in chat_manager._conversations:
                    chat_manager.create_conversation(session_id)

                previous_history = list(chat_manager._conversations[session_id])
                # 记录用户消息
                chat_manager._add_message(session_id, "user", message)

                _queue_workflow(workflow_event(
                    "router",
                    "active",
                    "正在结合对话和已上传报告理解当前要求",
                    reset=True,
                ))
                route = await route_request_with_context(message, previous_history)
                if route.mode == "audit":
                    full_response = ""
                    async for event in stream_audit_events(message, route):
                        event_type = event.get("type", "status")
                        event_data = {key: value for key, value in event.items() if key != "type"}
                        if event_type == "response":
                            full_response += str(event_data.get("content", ""))
                        q.put(sse_event(event_type, event_data))
                    if full_response:
                        chat_manager._add_message(session_id, "assistant", full_response)
                    q.put(sse_event('done', {}))
                    return

                if route.mode in {"document", "explain", "clarify"}:
                    full_response = ""
                    async for event in stream_context_response_events(
                        route,
                        message,
                        previous_history,
                    ):
                        event_type = event.get("type", "status")
                        event_data = {key: value for key, value in event.items() if key != "type"}
                        if event_type == "response":
                            full_response += str(event_data.get("content", ""))
                        q.put(sse_event(event_type, event_data))
                    if full_response:
                        chat_manager._add_message(session_id, "assistant", full_response)
                    q.put(sse_event('done', {}))
                    return

                direct_started_at = time.monotonic()
                _queue_workflow(workflow_event(
                    "router",
                    "completed",
                    "当前请求无需启动报告审查流程，进入岗位问答",
                    elapsed_ms=0,
                    activate_nodes=["direct_llm"],
                    skip_nodes=AUDIT_NODE_IDS,
                    active_edges=["router-direct"],
                    reset=True,
                ))

                # 构建消息列表（含 Skill 提示词注入）
                state_messages = chat_manager._build_messages_with_skill(session_id, message, route)

                # 发送 Skill 触发状态通知
                matched_skill = detect_skill(message)
                if matched_skill:
                    q.put(sse_event('status', {
                        'content': 'skill_triggered',
                        'skill': matched_skill['display_name'],
                        'text': f'已触发技能: {matched_skill["display_name"]}'
                    }))

                # 发送开始状态
                q.put(sse_event('status', {'content': 'thinking', 'text': '正在理解您的请求...'}))

                full_response = ""

                # QPS 限流重试循环
                max_retries = 3
                retry_delay = 2.0
                last_error = None

                for attempt in range(max_retries + 1):
                    try:
                        attempt_response = ""
                        async for chunk in llm.astream(state_messages):
                            content = getattr(chunk, 'content', '')
                            if not content:
                                continue
                            content_str = content if isinstance(content, str) else str(content)
                            attempt_response += content_str
                        full_response = sanitize_user_visible_text(attempt_response)
                        if not full_response:
                            full_response = "请求已收到，请补充需要办理的具体外勤审查事项。"
                        q.put(sse_event('response', {'content': full_response}))
                        last_error = None
                        break  # 成功，退出重试循环

                    except Exception as e:
                        last_error = e
                        if _is_qps_error(e) and attempt < max_retries:
                            wait_time = retry_delay * (2 ** attempt)
                            q.put(sse_event('status', {
                                'content': 'retry',
                                'text': f'服务繁忙，{wait_time:.0f} 秒后重试（第 {attempt + 1}/{max_retries} 次）...'
                            }))
                            await asyncio.sleep(wait_time)
                        else:
                            break

                # 所有重试耗尽
                if last_error and _is_qps_error(last_error):
                    _queue_workflow(workflow_event(
                        "direct_llm",
                        "failed",
                        "岗位问答服务暂时繁忙",
                        elapsed_ms=round((time.monotonic() - direct_started_at) * 1000),
                        complete_edges=["router-direct"],
                    ))
                    q.put(sse_event('error', {
                        'content': '当前服务繁忙，请稍等几秒后重试。'
                    }))
                elif last_error:
                    app.logger.error("岗位问答处理失败：%s", last_error)
                    _queue_workflow(workflow_event(
                        "direct_llm",
                        "failed",
                        "岗位问答处理失败",
                        elapsed_ms=round((time.monotonic() - direct_started_at) * 1000),
                        complete_edges=["router-direct"],
                    ))
                    q.put(sse_event('error', {'content': '请求处理失败，请稍后重试。'}))

                if last_error is None:
                    _queue_workflow(workflow_event(
                        "direct_llm",
                        "completed",
                        "岗位问答回复完成",
                        elapsed_ms=round((time.monotonic() - direct_started_at) * 1000),
                        activate_nodes=["response_done"],
                        active_edges=["direct-done"],
                        complete_edges=["router-direct"],
                    ))
                    _queue_workflow(workflow_event(
                        "response_done",
                        "completed",
                        "普通对话响应已交付",
                        elapsed_ms=0,
                        complete_edges=["direct-done"],
                    ))

                # 记录 AI 完整回复
                if full_response:
                    chat_manager._add_message(session_id, "assistant", full_response)

                q.put(sse_event('done', {}))

            except Exception as e:
                q.put(sse_event('error', {'content': str(e)}))
            finally:
                q.put(None)  # 结束信号

        def run_async():
            asyncio.set_event_loop(loop)
            loop.run_until_complete(stream_agent())

        t = threading.Thread(target=run_async, daemon=True)
        t.start()

        while True:
            try:
                item = q.get(timeout=300)  # 5 分钟超时
                if item is None:
                    break
                yield item
            except queue.Empty:
                break

        t.join(timeout=5)
        loop.close()

    return Response(
        stream_with_context(generate()),
        mimetype='text/event-stream',
        headers={
            'Cache-Control': 'no-cache',
            'Connection': 'keep-alive',
            'X-Accel-Buffering': 'no',
        }
    )


def sse_event(event_type: str, data: dict) -> str:
    """构建 SSE 格式的事件数据"""
    payload = json.dumps({**data, 'type': event_type}, ensure_ascii=False)
    return f"data: {payload}\n\n"


# ============================================================
# 启动入口
# ============================================================

if __name__ == '__main__':
    debug_mode = os.getenv("FLASK_DEBUG", "false").lower() == "true"
    print('=' * 50)
    print('  企业外勤核验智能Agent服务已启动')
    print('  前端地址: http://localhost:5000')
    print('  Debug 模式:', '开启' if debug_mode else '关闭')
    print('=' * 50)
    app.run(host='0.0.0.0', port=5000, debug=debug_mode)
