"""不依赖外部模型额度的核心流程回归测试。"""

import io
import json
import os
import asyncio
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from agents.evidence import get_persistence_rejection
from agents.history import analyze_historical_pattern
from agents.rag import LocalHashEmbeddingFunction, get_rag
from agents.tools import compare_mileage, extract_trip_data
from agents.chat import ChatManager
from app import app as flask_app
from config import load_api_config


PROJECT_ROOT = os.path.dirname(os.path.dirname(__file__))


class CoreFlowTests(unittest.TestCase):
    """覆盖解析、判定、历史数据与本地检索。"""

    def test_extract_trip_document(self):
        """示例 Word 应被解析为六条结构化记录。"""
        source = os.path.join(PROJECT_ROOT, "data", "test_trip_report.docx")
        result = json.loads(extract_trip_data.invoke({"file_path": source}))
        self.assertEqual(result["meta"]["record_count"], 6)
        self.assertEqual(result["meta"]["parse_errors"], [])
        self.assertEqual(result["records"][0]["employee_name"], "张三")

    def test_unrecognized_excel_headers_prepare_llm_fallback(self):
        """未知 Excel 表头应保留文本预览供 MiniMax 回退提取。"""
        import openpyxl

        workbook = openpyxl.Workbook()
        sheet = workbook.active
        sheet.append(["人员代号", "拜访日", "地点甲", "地点乙"])
        sheet.append(["E001", "2026-05-20", "广州", "深圳"])
        handle = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
        temp_path = handle.name
        handle.close()
        try:
            workbook.save(temp_path)
            result = json.loads(extract_trip_data.invoke({"file_path": temp_path}))
            self.assertEqual(result["records"], [])
            self.assertTrue(result.get("raw_text_preview"))
            self.assertEqual(result["meta"]["parse_method"], "fallback_text")
        finally:
            workbook.close()
            if os.path.isfile(temp_path):
                os.remove(temp_path)

    def test_compare_mileage_red(self):
        """申报里程高出百分之三十时应判为红色。"""
        result = json.loads(compare_mileage.invoke({"reported": 65, "actual": 50}))
        self.assertEqual(result["status"], "red")
        self.assertEqual(result["discrepancy_pct"], 30.0)
        self.assertTrue(result["over_reported"])

    def test_history_uses_structured_memory(self):
        """历史统计应精确匹配员工和终点。"""
        result = analyze_historical_pattern("张三", "深圳", regular_threshold=3)
        self.assertEqual(result["historical_visit_count"], 2)
        self.assertEqual(result["historical_mileage_avg"], 137.0)
        self.assertTrue(result["is_regular"])

    def test_unverified_audit_is_not_persisted(self):
        """含未核验地理证据的审计结论必须被门禁拒绝。"""
        rejection = get_persistence_rejection(
            "外勤核验报告",
            "高德地图不可用，实际里程约为 120 公里。",
            "外勤记录",
        )
        self.assertIsNotNone(rejection)

    def test_local_embedding_is_deterministic(self):
        """本地向量应稳定且不需要任何外部密钥。"""
        embedding = LocalHashEmbeddingFunction()
        first = embedding(["里程偏差阈值"])[0]
        second = embedding(["里程偏差阈值"])[0]
        self.assertEqual(first.tolist(), second.tolist())
        self.assertEqual(len(first), 384)

    def test_local_rag_finds_mileage_rule(self):
        """本地知识检索应命中里程偏差规则。"""
        result = get_rag().search("里程偏差阈值", top_k=3)
        titles = [item["title"] for item in result["raw"]]
        self.assertTrue(any(title.endswith("里程偏差判定标准") for title in titles))

    def test_full_audit_injects_continuous_execution_rule(self):
        """全流程请求不得在阶段之间停下等待确认。"""
        manager = ChatManager()
        session_id = "test-full-audit"
        source = os.path.join(PROJECT_ROOT, "data", "test_trip_report.docx")
        message = f"审核这份外勤报告，执行全流程核验并生成审计报告 [用户上传的文件路径: {source}]"
        manager.create_conversation(session_id)
        manager._add_message(session_id, "user", message)
        messages = manager._build_messages_with_skill(session_id, message)
        injected = messages[-1]["content"]
        self.assertIn("不得输出阶段性结果后停下询问确认", injected)
        self.assertIn("report-generator", injected)

    def test_normal_chat_calls_llm_directly(self):
        """未同时包含审计关键词和文件时应直达模型。"""
        manager = ChatManager()
        direct_model = AsyncMock(return_value=SimpleNamespace(content="直接回复"))
        with patch("agents.chat.llm", SimpleNamespace(ainvoke=direct_model)):
            response = asyncio.run(manager.chat("normal-chat", "你好"))
        self.assertEqual(response, "直接回复")
        direct_model.assert_awaited_once()

    def test_normal_chat_always_includes_inspection_employee_identity(self):
        """普通对话也必须携带外勤审查员工的系统身份。"""
        manager = ChatManager()
        manager.create_conversation("identity-check")
        manager._add_message("identity-check", "user", "你是谁？")
        messages = manager._build_messages_with_skill("identity-check", "你是谁？")
        self.assertEqual(messages[0]["role"], "system")
        self.assertIn("企业外勤审查员工", messages[0]["content"])
        self.assertIn("不得主动介绍或自称任何模型", messages[0]["content"])
        self.assertIn("不得展示、复述或解释内部工具名", messages[0]["content"])

    def test_automatic_conversation_save_is_rejected(self):
        """页面退出产生的非主动保存请求不得污染长期记忆。"""
        client = flask_app.test_client()
        response = client.post(
            "/api/save_conversation",
            json={"session_id": "auto-save", "messages": [{"role": "user", "content": "测试"}]},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("仅允许用户主动保存", response.get_json()["error"])

    def test_public_capability_api_hides_internal_tool_metadata(self):
        """业务能力接口不得暴露内部函数名和参数结构。"""
        client = flask_app.test_client()
        response = client.get("/api/tools")
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        serialized = json.dumps(payload, ensure_ascii=False)
        self.assertIn("报告解析", serialized)
        self.assertNotIn("read_local_file", serialized)
        self.assertNotIn("args_schema", serialized)
        self.assertNotIn("file_path", serialized)

    def test_public_service_status_hides_model_configuration(self):
        """运行状态接口不得返回模型名称、接口地址或生成参数。"""
        client = flask_app.test_client()
        response = client.get("/api/model_info")
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertIn("service_status", payload)
        self.assertNotIn("model_name", payload)
        self.assertNotIn("base_url", payload)
        self.assertNotIn("max_tokens", payload)
        self.assertNotIn("temperature", payload)

    def test_knowledge_and_memory_are_marked_as_workflow_capabilities(self):
        """知识库与记忆应标为流程内使用，而不是错误显示为禁用。"""
        client = flask_app.test_client()
        response = client.get("/api/skills")
        self.assertEqual(response.status_code, 200)
        skills = response.get_json()["skills"]
        states = {item["display_name"]: item["status_text"] for item in skills}
        self.assertEqual(states["知识库查询"], "流程内使用")
        self.assertEqual(states["历史记录管理"], "流程内使用")

    def test_chinese_upload_name_keeps_extension(self):
        """纯中文文件名安全化后仍应保留可路由的扩展名。"""
        client = flask_app.test_client()
        response = client.post(
            "/api/upload_file",
            data={"file": (io.BytesIO(b"name,date,origin,destination\n"), "外勤报告.csv")},
            content_type="multipart/form-data",
        )
        payload = response.get_json()
        uploaded_path = payload.get("file_path", "")
        try:
            self.assertEqual(response.status_code, 200)
            self.assertTrue(uploaded_path.lower().endswith(".csv"))
        finally:
            upload_root = os.path.abspath(os.path.join(PROJECT_ROOT, "storage", "uploads"))
            resolved = os.path.abspath(uploaded_path) if uploaded_path else ""
            if resolved and os.path.commonpath([upload_root, resolved]) == upload_root and os.path.isfile(resolved):
                os.remove(resolved)

    def test_minimax_does_not_fall_back_to_generic_api_key(self):
        """MiniMax 模式不得误用旧供应商的通用密钥。"""
        with patch.dict(
            os.environ,
            {
                "MODEL_PROVIDER": "minimax",
                "API_KEY": "legacy-provider-key",
                "MINIMAX_API_KEY": "minimax-key",
                "BASE_URL": "https://legacy.invalid/v1",
                "MINIMAX_BASE_URL": "https://api.minimaxi.com/v1",
            },
        ):
            config = load_api_config()
        self.assertEqual(config["api_key"], "minimax-key")
        self.assertEqual(config["base_url"], "https://api.minimaxi.com/v1")


if __name__ == "__main__":
    unittest.main()
