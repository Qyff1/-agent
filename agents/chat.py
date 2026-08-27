"""
聊天管理器 - 管理多会话对话
每个会话拥有独立的对话历史
支持 Skills 技能自动检测与触发
"""

import asyncio
import logging
from typing import Dict, List, Optional

from agents.llm_client import llm
from agents.audit_qa import answer_audit_question
from agents.context_response_service import build_clarification_response
from agents.output_safety import sanitize_user_visible_text
from agents.prompt import SYSTEM_PROMPT
from agents.skills import detect_skill, detect_skill_chain, get_skill_prompt
from agents.document_qa import answer_document_request, prepare_document
from agents.router import route_request, route_request_with_context
from config import load_api_config

logger = logging.getLogger(__name__)
api_config = load_api_config(model_type='openai')

# 与 QPS 限流相关的错误关键词
_RATE_LIMIT_KEYWORDS = [
    'CUQPS', 'QPS', 'exceeded', 'limit', 'rate',
    'throttle', 'quota', 'too many requests', '429',
]


def _is_rate_limit_error(error: Exception) -> bool:
    """判断异常是否为 QPS 限流错误"""
    error_str = str(error).lower()
    return any(kw.lower() in error_str for kw in _RATE_LIMIT_KEYWORDS)


class RateLimitError(Exception):
    """QPS 限流异常（重试耗尽后抛出）"""
    pass


class ChatManager:
    """多会话聊天管理器"""

    def __init__(self):
        self._conversations: Dict[str, List[Dict]] = {}
        self._max_retries = api_config['max_retries']
        self._retry_delay = api_config['retry_delay']

    # ---- 会话生命周期管理 ----

    def create_conversation(self, conversation_id: str) -> None:
        """创建新会话，初始化对话历史"""
        if conversation_id not in self._conversations:
            self._conversations[conversation_id] = []

    def clear_conversation(self, conversation_id: str) -> None:
        """清空会话的对话历史"""
        if conversation_id in self._conversations:
            self._conversations[conversation_id] = []

    def get_conversation_history(self, conversation_id: str) -> List[Dict]:
        """获取会话的对话历史"""
        return self._conversations.get(conversation_id, [])

    # ---- 对话处理 ----

    async def chat(self, conversation_id: str, user_input: str) -> str:
        """
        处理用户输入并返回 AI 回复（含 QPS 限流重试）
        自动检测 Skills 触发关键词并应用对应的系统提示词
        """
        if conversation_id not in self._conversations:
            self.create_conversation(conversation_id)

        previous_history = list(self._conversations[conversation_id])
        # 记录用户原始消息
        self._add_message(conversation_id, "user", user_input)

        route = await route_request_with_context(user_input, previous_history)
        if route.mode == "audit":
            from agents.audit_service import run_audit

            result = await run_audit(user_input, route)
            ai_response = result.get("report", "")
            if not ai_response:
                raise RuntimeError(result.get("error") or "审计工作流未生成报告")
            self._add_message(conversation_id, "assistant", ai_response)
            return ai_response
        if route.mode == "document":
            document = prepare_document(route.file_paths[0])
            ai_response = await answer_document_request(
                user_input,
                document,
                previous_history,
            )
            self._add_message(conversation_id, "assistant", ai_response)
            return ai_response
        if route.mode == "explain":
            ai_response = await answer_audit_question(user_input, previous_history)
            self._add_message(conversation_id, "assistant", ai_response)
            return ai_response
        if route.mode == "clarify":
            ai_response = build_clarification_response(route)
            self._add_message(conversation_id, "assistant", ai_response)
            return ai_response

        # 构建消息列表（包含 skill 提示词注入）
        state_messages = self._build_messages_with_skill(conversation_id, user_input, route)

        # 带指数退避的重试调用
        last_error = None
        for attempt in range(self._max_retries + 1):
            try:
                response = await llm.ainvoke(state_messages)
                ai_response = sanitize_user_visible_text(response.content)
                if not ai_response:
                    ai_response = "请求已收到，请补充需要办理的具体外勤审查事项。"

                # 记录 AI 回复
                self._add_message(conversation_id, "assistant", ai_response)
                return ai_response

            except Exception as e:
                last_error = e
                if _is_rate_limit_error(e) and attempt < self._max_retries:
                    wait_time = self._retry_delay * (2 ** attempt)
                    logger.warning(
                        f"QPS 限流 (尝试 {attempt + 1}/{self._max_retries + 1})，"
                        f"{wait_time:.1f}s 后重试..."
                    )
                    await asyncio.sleep(wait_time)
                else:
                    break

        # 所有重试都失败，抛出明确的错误
        if _is_rate_limit_error(last_error):
            raise RateLimitError(
                f"当前服务繁忙（已重试 {self._max_retries} 次），请稍等几秒后重试。"
            )
        raise last_error

    def _build_messages_with_skill(
        self,
        conversation_id: str,
        user_input: str,
        route=None,
    ) -> List[Dict]:
        """
        构建消息列表，固定注入岗位系统提示词，并按需叠加 Skill 指令
        """
        state_messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        state_messages.extend([
            {"role": msg["role"], "content": msg["content"]}
            for msg in self._conversations[conversation_id]
        ])

        # 全流程请求优先注入连续执行约束，避免在阶段之间停下等待确认
        skill_chain = detect_skill_chain(user_input, self._conversations[conversation_id])
        route = route or route_request(user_input)
        if route.mode == "audit" and len(skill_chain) > 1:
            last_msg = state_messages[-1]
            if last_msg["role"] == "user":
                last_msg["content"] = (
                    "[系统指令 - 外勤核验全流程]\n"
                    f"按顺序连续执行以下阶段：{' → '.join(skill_chain)}。\n"
                    "用户已明确授权执行全流程。不得输出阶段性结果后停下询问确认；"
                    "必须在当前请求中继续到最终审计报告。地图服务不可用时标记‘未核验’，"
                    "跳过里程偏差判定并继续历史检测与报告生成，严禁估算实际里程。\n\n"
                    f"---\n用户消息: {last_msg['content']}"
                )
        elif len(skill_chain) <= 1:
            matched_skill = detect_skill(user_input)
            if matched_skill:
                skill_prompt = get_skill_prompt(matched_skill)
                if skill_prompt:
                    # 将技能提示词注入到最后一条用户消息的前面
                    last_msg = state_messages[-1]
                    if last_msg["role"] == "user":
                        last_msg["content"] = (
                            f"[系统指令 - {matched_skill['display_name']}]\n"
                            f"{skill_prompt}\n\n"
                            f"---\n"
                            f"用户消息: {last_msg['content']}"
                        )

        return state_messages

    # ---- 内部方法 ----

    def _add_message(self, conversation_id: str, role: str, content: str) -> None:
        """向会话历史中添加一条消息"""
        self._conversations[conversation_id].append({
            "role": role,
            "content": content
        })
