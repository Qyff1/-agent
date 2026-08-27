"""确定性审计架构的自动化测试。"""

import asyncio
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import requests

from agents.anomaly import detect_complex_anomalies, detect_deterministic_anomalies, merge_anomalies
from agents.audit_qa import answer_audit_question
from agents.audit_service import stream_audit_events
from agents.audit_workflow import _normalize_record, audit_graph, create_initial_state
from agents.context_response_service import stream_context_response_events
from agents.geo import AMAP_GEOCODE_URL, _rest_json, clear_geo_cache, geocode_address_data
from agents.report import build_audit_report, review_audit_report
from agents.router import RouteDecision, route_request, route_request_with_context
from agents.workflow_view import AUDIT_NODE_IDS, WORKFLOW_EDGES, get_workflow_definition


PROJECT_ROOT = os.path.dirname(os.path.dirname(__file__))
SAMPLE_FILE = os.path.join(PROJECT_ROOT, "data", "test_trip_report.docx")


class _FakeResponse:
    """提供地理测试所需的最小响应接口。"""

    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class AuditArchitectureTests(unittest.TestCase):
    """覆盖路由、降级、异常融合和反思闭环。"""

    def tearDown(self):
        clear_geo_cache()

    def test_rule_router_requires_execution_authorization(self):
        """确定性降级只有获得明确授权时才执行，模糊指令应先确认。"""
        audit = route_request(f"开始审核报告 [用户上传的文件路径: {SAMPLE_FILE}]")
        review = route_request(f"审查这份报告 [用户上传的文件路径: {SAMPLE_FILE}]")
        analyze = route_request(f"分析这份外勤报告 [用户上传的文件路径: {SAMPLE_FILE}]")
        missing_file = route_request("审核报告")
        ordinary = route_request(f"好的，开始吧 [用户上传的文件路径: {SAMPLE_FILE}]")
        self.assertEqual(audit.mode, "audit")
        self.assertEqual(review.mode, "audit")
        self.assertEqual(analyze.mode, "audit")
        self.assertEqual(missing_file.mode, "chat")
        self.assertEqual(ordinary.mode, "clarify")

    def test_semantic_router_understands_vague_instruction(self):
        """模型应把报告后的“好的，开始吧”理解为执行完整审查。"""
        captured = {}

        def classify(messages):
            captured["messages"] = messages
            return SimpleNamespace(content='{"intent":"audit","confidence":0.96,"reason":"承接报告审查"}')

        message = f"好的，开始吧 [用户上传的文件路径: {SAMPLE_FILE}]"
        decision = asyncio.run(route_request_with_context(message, invoke=classify))
        serialized_prompt = str(captured["messages"])
        self.assertEqual(decision.mode, "audit")
        self.assertEqual(decision.source, "semantic")
        self.assertNotIn(SAMPLE_FILE, serialized_prompt)
        self.assertIn("[已上传报告]", serialized_prompt)

    def test_semantic_router_recovers_file_from_conversation(self):
        """当前消息没有路径时应从最近对话恢复已上传报告。"""
        history = [{
            "role": "user",
            "content": f"先放这里 [用户上传的文件路径: {SAMPLE_FILE}]",
        }]
        response = SimpleNamespace(content='{"intent":"audit","confidence":0.91,"reason":"继续上一轮"}')
        decision = asyncio.run(route_request_with_context("继续处理", history, invoke=lambda _: response))
        self.assertEqual(decision.mode, "audit")
        self.assertEqual(decision.file_paths, (os.path.abspath(SAMPLE_FILE),))

    def test_explicit_summary_uses_document_mode(self):
        """用户明确只要总结时不得误启动地图核验和异常审查。"""
        message = f"只总结这份报告，不要执行审查 [用户上传的文件路径: {SAMPLE_FILE}]"
        decision = asyncio.run(route_request_with_context(
            message,
            invoke=lambda _: (_ for _ in ()).throw(AssertionError("不应调用分类模型")),
        ))
        self.assertEqual(decision.mode, "document")
        self.assertEqual(decision.source, "rule")

    def test_semantic_router_failure_clarifies_new_upload(self):
        """意图模型不可用时，新上传报告不得被擅自执行。"""
        message = f"帮我看看 [用户上传的文件路径: {SAMPLE_FILE}]"
        decision = asyncio.run(route_request_with_context(
            message,
            invoke=lambda _: (_ for _ in ()).throw(RuntimeError("模型不可用")),
        ))
        self.assertEqual(decision.mode, "clarify")
        self.assertEqual(decision.source, "fallback")

    def test_negated_audit_phrase_is_left_to_semantic_router(self):
        """“不要审查”中的关键词不得被规则误判为执行审查。"""
        message = f"先不要审查，帮我确认文件收到了吗 [用户上传的文件路径: {SAMPLE_FILE}]"
        response = SimpleNamespace(content='{"intent":"chat","confidence":0.93,"reason":"明确暂不审查"}')
        decision = asyncio.run(route_request_with_context(message, invoke=lambda _: response))
        self.assertEqual(decision.mode, "chat")
        self.assertEqual(decision.source, "semantic")

    def test_question_about_completed_report_never_reruns_audit(self):
        """即使分类模型误判，针对已有结果的疑问也必须转为解释。"""
        history = [
            {"role": "user", "content": f"开始审查 [用户上传的文件路径: {SAMPLE_FILE}]"},
            {
                "role": "assistant",
                "content": (
                    "# 外勤行程核验审计报告\n## 审计概览\n"
                    "整体风险：高风险\n## 逐条核验结果\n张三申报165km，实测116.8km。"
                ),
            },
        ]
        mistaken = SimpleNamespace(content='{"intent":"audit","confidence":0.99,"reason":"涉及风险"}')
        decision = asyncio.run(route_request_with_context(
            "为什么这么多高风险？",
            history,
            invoke=lambda _: mistaken,
        ))
        self.assertEqual(decision.mode, "explain")
        self.assertIn("询问语气", decision.reason)

    def test_question_before_audit_requires_confirmation(self):
        """尚无审查结果时，疑问句不能被模型直接升级为执行授权。"""
        message = f"这份报告有没有问题？ [用户上传的文件路径: {SAMPLE_FILE}]"
        mistaken = SimpleNamespace(content='{"intent":"audit","confidence":0.95,"reason":"需要检查"}')
        decision = asyncio.run(route_request_with_context(message, invoke=lambda _: mistaken))
        self.assertEqual(decision.mode, "clarify")

    def test_vague_request_cannot_be_upgraded_to_audit(self):
        """“帮我看看”和单独上传文件均不构成执行审查授权。"""
        mistaken = SimpleNamespace(content='{"intent":"audit","confidence":0.98,"reason":"包含报告"}')
        for prefix in ("帮我看看 ", ""):
            message = f"{prefix}[用户上传的文件路径: {SAMPLE_FILE}]"
            decision = asyncio.run(route_request_with_context(message, invoke=lambda _: mistaken))
            self.assertEqual(decision.mode, "clarify")

    def test_execution_words_inside_question_do_not_authorize_rerun(self):
        """包含“重新审查”的原因追问仍然只解释已有结果。"""
        history = [{
            "role": "assistant",
            "content": "# 外勤行程核验审计报告\n## 审计概览\n整体风险：高风险\n## 逐条核验结果",
        }]
        mistaken = SimpleNamespace(content='{"intent":"audit","confidence":0.99,"reason":"要求重新审查"}')
        decision = asyncio.run(route_request_with_context(
            "为什么要重新审查？",
            history,
            invoke=lambda _: mistaken,
        ))
        self.assertEqual(decision.mode, "explain")

    def test_question_with_execution_words_is_safe_when_model_fails(self):
        """分类模型不可用时，含执行词的疑问句也只能进入确认分支。"""
        message = f"为什么要重新审查？ [用户上传的文件路径: {SAMPLE_FILE}]"
        decision = asyncio.run(route_request_with_context(
            message,
            invoke=lambda _: (_ for _ in ()).throw(RuntimeError("模型不可用")),
        ))
        self.assertEqual(decision.mode, "clarify")

    def test_audit_explanation_uses_existing_report_evidence(self):
        """结果解释应读取已有报告证据，而不是重新执行审查。"""
        captured = {}
        history = [{
            "role": "assistant",
            "content": (
                "# 外勤行程核验审计报告\n## 审计概览\n整体风险：高风险\n"
                "## 逐条核验结果\n张三申报165km，实测116.8km，偏差41.3%。"
            ),
        }]

        def explain(messages):
            captured["messages"] = messages
            return SimpleNamespace(content="高风险主要来自张三记录的里程偏差 41.3%，需要人工复核。")

        answer = asyncio.run(answer_audit_question(
            "为什么是高风险？",
            history,
            invoke=explain,
        ))
        self.assertIn("41.3%", str(captured["messages"]))
        self.assertIn("人工复核", answer)

    def test_explanation_stream_skips_all_audit_nodes(self):
        """解释已有结果时流程图不得激活解析、地图或报告生成节点。"""
        route = RouteDecision("explain", (SAMPLE_FILE,), "追问已有结果", 0.95, "semantic")
        history = [{
            "role": "assistant",
            "content": "# 外勤行程核验审计报告\n## 审计概览\n整体风险：高风险\n## 逐条核验结果",
        }]

        async def collect_events():
            return [event async for event in stream_context_response_events(route, "为什么？", history)]

        with patch(
            "agents.context_response_service.answer_audit_question",
            new=AsyncMock(return_value="因为多条记录触发了高风险规则。"),
        ):
            events = asyncio.run(collect_events())
        progress = [event for event in events if event.get("content") == "workflow_progress"]
        nodes = [event.get("node") for event in progress]
        self.assertEqual(nodes, ["router", "direct_llm", "response_done"])
        self.assertNotIn("parse_document", nodes)
        self.assertNotIn("geo_verification", nodes)

    def test_geocode_uses_rest_before_mcp_and_lru(self):
        """首次查询应命中 REST，重复查询应直接使用本地缓存。"""
        response = _FakeResponse({
            "status": "1",
            "geocodes": [{"formatted_address": "标准地址", "location": "113.1,23.1", "adcode": "440100"}],
        })
        with patch("agents.geo.get_amap_api_key", return_value="test-key"), \
                patch("agents.geo.requests.get", return_value=response) as rest_get, \
                patch("agents.geo.call_mcp_tool") as mcp_call:
            clear_geo_cache()
            first = geocode_address_data("测试地址")
            second = geocode_address_data("测试地址")
        self.assertEqual(first["source"], "amap_rest")
        self.assertEqual(second, first)
        self.assertEqual(rest_get.call_count, 1)
        mcp_call.assert_not_called()

    def test_geocode_falls_back_to_mcp_after_rest(self):
        """REST 失败后才允许调用 MCP。"""
        with patch("agents.geo.get_amap_api_key", return_value="test-key"), \
                patch("agents.geo.requests.get", side_effect=requests.RequestException("失败")), \
                patch("agents.geo.call_mcp_tool", return_value=[{
                    "type": "text",
                    "text": '{"results":[{"location":"113.2,23.2","adcode":"440100"}]}',
                }]) as mcp_call:
            clear_geo_cache()
            result = geocode_address_data("测试地址")
        self.assertEqual(result["source"], "amap_mcp")
        self.assertEqual(result["attempts"], ["local_lru", "amap_rest", "amap_mcp"])
        mcp_call.assert_called_once()

    def test_rest_retries_qps_limit_once(self):
        """高德并发限流响应应在 REST 层重试一次。"""
        limited = _FakeResponse({"status": "0", "infocode": "10021"})
        success = _FakeResponse({"status": "1", "infocode": "10000", "geocodes": []})
        with patch("agents.geo._REST_MIN_INTERVAL_SECONDS", 0), \
                patch("agents.geo.requests.get", side_effect=[limited, success]) as rest_get:
            payload = _rest_json(AMAP_GEOCODE_URL, {"key": "test"}, 1)
        self.assertEqual(payload["status"], "1")
        self.assertEqual(rest_get.call_count, 2)

    def test_time_conflict_requires_verified_duration(self):
        """没有已验证路线耗时时不得断言行程重叠。"""
        records = [
            self._record("r1", "08:00", "success", 120),
            self._record("r2", "08:30", "success", 60),
        ]
        verified = detect_deterministic_anomalies(records)
        self.assertTrue(any(item["type"] == "time_conflict" for item in verified))
        for record in records:
            record["route"] = {"status": "amap_unavailable", "duration_min": 0}
        unverified = detect_deterministic_anomalies(records)
        self.assertFalse(any(item["type"] == "time_conflict" for item in unverified))

    def test_long_trip_detects_all_overlapped_records(self):
        """一条长行程应检测与全部后续重叠记录的冲突。"""
        records = [
            self._record("r1", "08:00", "success", 180),
            self._record("r2", "08:30", "success", 10),
            self._record("r3", "09:30", "success", 10),
        ]
        conflicts = [
            item for item in detect_deterministic_anomalies(records)
            if item["type"] == "time_conflict" and item["record_id"] == "r1"
        ]
        self.assertEqual({item["related_record_ids"][0] for item in conflicts}, {"r2", "r3"})

    def test_excel_datetime_text_is_normalized(self):
        """Excel 常见的带秒日期时间应进入统一审计格式。"""
        normalized = _normalize_record({
            "employee_name": "张三",
            "trip_date": "2026-05-20 00:00:00",
            "departure_time": "08:30:00",
        }, 0)
        self.assertEqual(normalized["trip_date"], "2026-05-20")
        self.assertEqual(normalized["departure_time"], "08:30")

    def test_anomaly_merge_deduplicates_and_sorts(self):
        """融合器应去重并按置信度降序输出。"""
        low = {"record_id": "r1", "type": "x", "confidence": 0.5, "related_record_ids": []}
        high = {"record_id": "r1", "type": "x", "confidence": 0.9, "related_record_ids": []}
        other = {"record_id": "r2", "type": "y", "confidence": 0.7, "related_record_ids": []}
        merged = merge_anomalies([low], [high, other])
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[0]["confidence"], 0.9)

    def test_complex_anomaly_rejects_unverified_claims(self):
        """模型不得把未经验证的地理或制度结论带入报告。"""
        records = [
            self._record("r1", "08:00", "amap_unavailable", 0),
            self._record("r2", "08:30", "amap_unavailable", 0),
        ]
        raw = '{"anomalies":[{"record_id":"r1","related_record_ids":["r2"],"type":"schedule_review",' \
              '"description":"物理上不可能完成","confidence":0.9,"evidence":"根据地理常识"}]}'
        anomalies = detect_complex_anomalies(records, invoke=lambda _: raw)
        self.assertEqual(anomalies, [])

    def test_graph_repairs_failed_report_and_reviews_again(self):
        """首次复核失败后应重新生成并再次复核。"""
        message = f"审核这份外勤报告 [用户上传的文件路径: {SAMPLE_FILE}]"
        real_builder = build_audit_report
        calls = {"count": 0}

        def staged_builder(findings):
            calls["count"] += 1
            if calls["count"] == 1:
                return "# 报告\n实际约 100km"
            return real_builder(findings)

        with patch("agents.audit_workflow.geocode_pair", side_effect=self._unavailable_pair), \
                patch("agents.audit_workflow.route_mileage_data", side_effect=self._unavailable_route), \
                patch("agents.audit_workflow.detect_complex_anomalies", return_value=[]), \
                patch("agents.audit_workflow.build_audit_report", side_effect=staged_builder), \
                patch("agents.audit_workflow.save_report", return_value="test-report.md"):
            result = audit_graph.invoke(create_initial_state(message))
        self.assertEqual(result["repair_count"], 1)
        self.assertTrue(result["review_passed"])
        self.assertEqual(review_audit_report(result["report"], result["records"]), [])
        self.assertEqual(len(result["records"]), 6)

    def test_workflow_view_matches_real_langgraph_nodes_and_edges(self):
        """流程画布中的审计节点和连线必须来自真实 LangGraph。"""
        graph_view = audit_graph.get_graph()
        actual_nodes = set(graph_view.nodes) - {"__start__", "__end__"}
        self.assertEqual(actual_nodes, set(AUDIT_NODE_IDS))

        actual_edges = {(edge.source, edge.target) for edge in graph_view.edges}
        display_edges = {
            (edge["source"], edge["target"])
            for edge in WORKFLOW_EDGES
            if edge["source"] in actual_nodes and edge["target"] in actual_nodes
        }
        graph_only_edges = {
            ("__start__", "parse_document"),
            ("parse_document", "__end__"),
            ("review_report", "__end__"),
        }
        self.assertEqual(actual_edges - graph_only_edges, display_edges)

        definition = get_workflow_definition()
        self.assertEqual(len(definition["nodes"]), 12)
        self.assertEqual(len(definition["edges"]), 16)

    def test_stream_exposes_real_parallel_branches_before_merge(self):
        """SSE 进度应显示三条真实并行分支，并在完成后进入融合节点。"""
        message = f"审核这份外勤报告 [用户上传的文件路径: {SAMPLE_FILE}]"

        async def collect_events():
            return [event async for event in stream_audit_events(message)]

        with patch("agents.audit_workflow.geocode_pair", side_effect=self._unavailable_pair), \
                patch("agents.audit_workflow.route_mileage_data", side_effect=self._unavailable_route), \
                patch("agents.audit_workflow.detect_complex_anomalies", return_value=[]), \
                patch("agents.audit_workflow.save_report", return_value="test-report.md"):
            events = asyncio.run(collect_events())

        progress = [event for event in events if event.get("content") == "workflow_progress"]
        node_order = [event["node"] for event in progress]
        branch_indices = [node_order.index(node) for node in (
            "history_anomaly_detection",
            "deterministic_anomaly_detection",
            "llm_anomaly_detection",
        )]
        self.assertLess(max(branch_indices), node_order.index("merge_anomalies"))
        self.assertEqual(progress[-1]["node"], "response_done")
        self.assertEqual(progress[-1]["status"], "completed")

    def test_stream_exposes_failed_review_and_real_repair_loop(self):
        """反思失败时 SSE 应真实经过修复节点并再次复核。"""
        message = f"审核这份外勤报告 [用户上传的文件路径: {SAMPLE_FILE}]"
        real_builder = build_audit_report
        calls = {"count": 0}

        def staged_builder(findings):
            calls["count"] += 1
            if calls["count"] == 1:
                return "# 报告\n实际约 100km"
            return real_builder(findings)

        async def collect_events():
            return [event async for event in stream_audit_events(message)]

        with patch("agents.audit_workflow.geocode_pair", side_effect=self._unavailable_pair), \
                patch("agents.audit_workflow.route_mileage_data", side_effect=self._unavailable_route), \
                patch("agents.audit_workflow.detect_complex_anomalies", return_value=[]), \
                patch("agents.audit_workflow.build_audit_report", side_effect=staged_builder), \
                patch("agents.audit_workflow.save_report", return_value="test-report.md"):
            events = asyncio.run(collect_events())

        progress = [event for event in events if event.get("content") == "workflow_progress"]
        review_statuses = [
            event["status"] for event in progress if event["node"] == "review_report"
        ]
        self.assertEqual(review_statuses, ["failed", "completed"])
        self.assertTrue(any(event["node"] == "repair_report" for event in progress))
        self.assertEqual(progress[-1]["node"], "response_done")

    def test_parse_failure_stops_before_geo_and_report(self):
        """文档没有有效记录时应停在解析节点，不得继续生成空报告。"""
        message = f"开始审查 [用户上传的文件路径: {SAMPLE_FILE}]"

        async def collect_events():
            events = []
            error_text = ""
            try:
                async for event in stream_audit_events(message):
                    events.append(event)
            except RuntimeError as error:
                error_text = str(error)
            return events, error_text

        parser_result = '{"meta":{"parse_errors":["报告中没有可识别的行程记录"]},"records":[]}'
        with patch("agents.audit_workflow.extract_trip_data") as parser:
            parser.invoke.return_value = parser_result
            events, error_text = asyncio.run(collect_events())

        progress = [event for event in events if event.get("content") == "workflow_progress"]
        self.assertTrue(any(event["node"] == "parse_document" and event["status"] == "failed" for event in progress))
        self.assertFalse(any(event["node"] == "geo_verification" for event in progress))
        self.assertEqual(error_text, "报告中没有可识别的行程记录")

    @staticmethod
    def _record(record_id, departure_time, route_status, duration):
        """构造时间冲突测试记录。"""
        return {
            "record_id": record_id,
            "employee_name": "张三",
            "trip_date": "2026-05-20",
            "departure_time": departure_time,
            "origin": "广州",
            "destination": "深圳",
            "reported_mileage": 100,
            "route": {"status": route_status, "duration_min": duration, "distance_km": 100},
            "mileage_comparison": {"status": "green"},
        }

    @staticmethod
    def _unavailable_pair(origin, destination):
        """返回无地图证据的起终点结果。"""
        return (
            {"original": origin, "status": "amap_unavailable", "location": ""},
            {"original": destination, "status": "amap_unavailable", "location": ""},
        )

    @staticmethod
    def _unavailable_route(origin, destination, origin_location="", destination_location=""):
        """返回无地图证据的路线结果。"""
        return {
            "origin": origin,
            "destination": destination,
            "status": "amap_unavailable",
            "distance_km": 0,
            "duration_min": 0,
        }


if __name__ == "__main__":
    unittest.main()
