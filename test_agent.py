import asyncio
from contextlib import asynccontextmanager
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.error import HTTPError, URLError
from urllib.request import urlopen
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock, patch

import business
from main import Handler
import transport
from spatial_models import SpatialSlots
from spatial_workflow import prepare_trip, run_spatial, select_candidates
import workflow
from planner import ModelError


def ask(text, slots=None):
    return asyncio.run(workflow.run(text, {} if slots is None else slots))


DEMO_TURNS = [
    "我今天想坐地铁上下班，希望全天的交通碳排放控制在500克以内。",
    "换成公交呢？",
    "如果不限碳预算，选择最快的方式呢？",
]


class MapAssets(unittest.TestCase):
    def test_serves_configured_geometry_and_only_listed_assets(self):
        with tempfile.TemporaryDirectory() as folder:
            geometry = b'{"modes":{"bus":{"legs":[{"coordinates":[[118.77,32.05],[118.78,32.04]]}]}}}'
            Path(folder, "precomputed-chains.json").write_bytes(geometry)
            Path(folder, "unlisted.json").write_text("{}", encoding="utf-8")
            with patch.dict(os.environ, {"IATP_MAP_DATA_DIR": folder}):
                with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
                    thread = threading.Thread(target=server.serve_forever)
                    thread.start()
                    base = f"http://127.0.0.1:{server.server_port}"
                    try:
                        with urlopen(base + "/map-data/precomputed-chains.json", timeout=5) as response:
                            self.assertEqual(response.read(), geometry)
                            self.assertEqual(response.headers.get_content_type(), "application/json")
                        with urlopen(base + "/static/map.js", timeout=5) as response:
                            self.assertEqual(response.headers.get_content_type(), "text/javascript")
                        for path in ("/map-data/unlisted.json", "/map-data/%2e%2e/.env"):
                            with self.assertRaises(HTTPError) as error:
                                urlopen(base + path, timeout=5)
                            with error.exception as response:
                                self.assertEqual(response.code, 404)
                    finally:
                        server.shutdown()
                        thread.join()


class SpaceFlow(unittest.TestCase):
    points = {"origin": [118.785, 32.045], "destination": [118.793, 32.047]}

    def test_validate_and_ask_for_only_missing_fields(self):
        slots = SpatialSlots(**self.points, mode="foot", departure="17:00", arrival="19:00",
                             category="supermarket").model_dump()
        self.assertEqual(prepare_trip({"slots": slots}), {"answer": "请补充：停留时长。"})
        with self.assertRaises(ValueError):
            SpatialSlots(origin=[32, 118], departure="25:00")

    def test_candidate_cap_filters_category_and_deduplicates(self):
        point = {"type": "supermarket", "name": "A", "coordinate": [118.786, 32.045]}
        other = {"type": "park", "name": "Park", "coordinate": [118.787, 32.045]}
        far = {**point, "name": "B", "coordinate": [118.791, 32.046]}
        last = {**point, "name": "C", "coordinate": [118.805, 32.046]}
        result = select_candidates({"pois": [last, point, other, point, far]},
                                   {**self.points, "category": "supermarket"})
        self.assertEqual([item["name"] for item in result], ["A", "B"])

    @patch("spatial_workflow.explain", return_value="已计算活动空间，地图展示符合所选类别的候选设施。")
    @patch("spatial_workflow.parse", return_value=("analyze_space", {"stay_min": 50}, ([], "test")))
    def test_change_stay_updates_gis_without_losing_other_fields(self, parse, explain):
        calls = []

        @asynccontextmanager
        async def connector():
            async def call(name, **args):
                calls.append((name, args))
                if name == "activity_space":
                    return {"jobId": "a" * 32}
                return {"status": "completed", "result": {"areas": [{"type": "Polygon"}], "pois": []},
                        "cacheHits": 1}

            yield call, []

        previous = {**self.points, "mode": "bike", "limit": 2000, "departure": "17:00",
                    "arrival": "19:00", "category": "supermarket", "stay_min": 30}
        with patch("spatial_workflow.connect", connector):
            result = asyncio.run(run_spatial("停留50分钟", previous, lambda **_: None))
        self.assertEqual(result["slots"], {**previous, "stay_min": 50, "goal": "analyze_space"})
        self.assertEqual([name for name, _ in calls], ["activity_space", "job_status"])
        self.assertEqual(calls[0][1]["stay_min"], 50)
        self.assertTrue(result["cached"])
        self.assertNotIn("areas", explain.call_args.args[1])

    @patch("planner.request_model", return_value={"content": "公交与地铁耗时接近。"})
    def test_model_explanation_must_match_current_decision(self, model):
        from planner import ModelError, explain

        with self.assertRaises(ModelError):
            explain(([{"role": "system", "content": "test"}], "call_1"),
                    {"decision_reason": "preferred_feasible", "decision_text": "保留你指定的交通方式。"})

    @patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test", "TOOLS": "local"})
    @patch("planner.urlopen", side_effect=URLError("test timeout"))
    def test_model_failure_keeps_points_and_never_calculates(self, request):
        result = asyncio.run(run_spatial("步行", self.points, lambda **_: None))
        self.assertTrue(result["failed"])
        self.assertEqual(result["slots"]["origin"], self.points["origin"])
        self.assertFalse(any(e["kind"] == "tool" for e in result["trace"]))

    @patch.dict(os.environ, {"IATP_API_URL": "http://127.0.0.1:1", "TOOLS": "local"})
    def test_unavailable_gis_does_not_return_demo_geometry(self):
        slots = {**self.points, "mode": "foot", "departure": "17:00", "arrival": "19:00",
                 "category": "supermarket", "stay_min": 30}
        result = asyncio.run(run_spatial(None, slots, lambda **_: None))
        self.assertTrue(result["failed"])
        self.assertIn("IATP", result["answer"])
        self.assertNotIn("space", result)

    def test_recommendation_checks_time_carbon_and_fallback_before_ranking(self):
        points = [
            {"type": "supermarket", "name": "Too much carbon", "coordinate": [118.787, 32.046]},
            {"type": "supermarket", "name": "Fits budget", "coordinate": [118.788, 32.046]},
        ]
        route_calls = []

        @asynccontextmanager
        async def connector():
            async def call(name, **args):
                if name == "activity_space":
                    return {"jobId": "b" * 32}
                if name == "job_status":
                    return {"status": "completed", "result": {"pois": points, "areas": []}}
                if name == "budget":
                    return business.budget(**args)
                route_calls.append(args["points"][1])
                carbon = 350 if args["points"][1] == points[0]["coordinate"] else 100
                return {"totalTravelMin": 15, "totalCarbonG": carbon, "fallback": False}

            yield call, []

        slots = {**self.points, "mode": "foot", "departure": "17:00", "arrival": "19:00",
                 "category": "supermarket", "stay_min": 30, "limit": 300, "goal": "recommend_activity"}
        with patch("spatial_workflow.connect", connector):
            result = asyncio.run(run_spatial(None, slots, lambda **_: None))
        self.assertEqual(len(route_calls), 2)
        self.assertEqual(result["recommendation"]["point"]["name"], "Fits budget")
        self.assertEqual({entry["status"] for entry in result["checked"]}, {"budget", "feasible"})
        self.assertEqual(result["recommendation"]["route"]["total_with_stay_min"], 45)


@patch.dict(os.environ, {"DEEPSEEK_API_KEY": "", "IATP_MODE": "demo", "IATP_MAP_DATA_DIR": "",
                         "ENGINE": "python", "TOOLS": "local"})
class Cases(unittest.TestCase):
    def test_replan(self):
        first = ask(DEMO_TURNS[0])
        self.assertIn("推荐 公交", first["answer"])
        self.assertEqual(len(first["rows"]), 5)
        self.assertEqual(first["rows"][0]["totalCarbonG"], 540)
        self.assertEqual(first["rows"][0]["dataset"], "illustrative")
        second = ask(DEMO_TURNS[1], first["slots"])
        self.assertEqual(second["slots"], {"mode": "bus", "limit": 500})
        self.assertEqual(len(second["rows"]), 1)
        third = ask(DEMO_TURNS[2], second["slots"])
        self.assertEqual(third["slots"], {"mode": None, "limit": None})
        self.assertEqual(third["result"]["recommended"], "drive")
        self.assertFalse(any(e["kind"] == "tool" and e["name"] == "budget" for e in third["trace"]))

    def test_equal(self):
        self.assertTrue(business.budget(470.4, 470.4)["ok"])

    def test_zero(self):
        self.assertIn("推荐 骑行", ask("预算0克")["answer"])

    def test_scope(self):
        self.assertEqual("unsupported", ask("北京到南京公交")["result"]["status"])

    def test_prompt(self):
        result = ask("推荐方案")
        self.assertIn("哪种", result["answer"])
        self.assertFalse(any(e["kind"] == "tool" for e in result["trace"]))

    def test_history(self):
        result = ask("查询历史", {"mode": "bus", "limit": 0})
        self.assertIn("没有历史路线记录", result["answer"])
        self.assertEqual(result["slots"], {"mode": "bus", "limit": 0})

    def test_negative(self):
        with self.assertRaises(ValueError):
            business.budget(1, -1)

    @patch.dict(os.environ, {"DEEPSEEK_API_KEY": "mock"})
    @patch("planner.urlopen")
    def test_function(self, request):
        function = {"name": "plan", "arguments": json.dumps({"mode": "subway", "limit": 500})}
        first = {"tool_calls": [{"id": "call_1", "type": "function", "function": function}]}
        second = {"content": "在满足当前约束的方案中，往返用时最短。"}
        request.return_value.__enter__.return_value.read.side_effect = [
            json.dumps({"choices": [{"message": msg}]}) for msg in (first, second)
        ]
        result = ask("测试")
        self.assertIn("推荐 公交", result["answer"])
        self.assertEqual(result["explanation"], second["content"])
        first_body, second_body = [json.loads(call.args[0].data) for call in request.call_args_list]
        self.assertEqual(first_body["thinking"], {"type": "disabled"})
        self.assertEqual(first_body["tool_choice"], "required")
        self.assertEqual(second_body["tool_choice"], "none")
        tool_message = second_body["messages"][-1]
        self.assertEqual(tool_message["tool_call_id"], "call_1")
        self.assertEqual(json.loads(tool_message["content"])["routes"][0]["totalCarbonG"], 540)
        self.assertNotIn("exchange", result)

    @patch("planner.enabled", return_value=True)
    @patch("planner.request_model")
    def test_reject_model_arguments_before_tool(self, request, _enabled):
        request.return_value = {"tool_calls": [{
            "id": "call_2", "type": "function",
            "function": {"name": "plan", "arguments": '{"mode":"subway","limit":true}'},
        }]}
        route = Mock()
        with patch.dict(transport.TOOLS, {"route": route}), self.assertRaises(ModelError):
            ask("地铁")
        route.assert_not_called()

    @patch.dict(os.environ, {"IATP_MODE": "live"})
    def test_live_contract(self):
        upstream = {"success": True, **business.DATA["drive"], "legs": [
            {"effectiveMode": "foot", "walkFallback": True, "coordinates": [[0, 0]]},
            {"effectiveMode": "drive"},
        ]}
        requests = []

        class BridgeStub(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((self.path, body))
                self.respond(upstream)

            def do_GET(self):
                requests.append((self.path, None))
                self.respond({"success": True, "items": [{"status": "completed", "summary": {}}]})

            def respond(self, body):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())

            def log_message(self, *_args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), BridgeStub) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                with patch.dict(os.environ, {"IATP_API_URL": f"http://127.0.0.1:{server.server_port}"}):
                    result = business.route("drive")
                    history = business.history()
            finally:
                server.shutdown()
                thread.join()

        self.assertEqual(result["source"], "live")
        self.assertTrue(result["fallback"])
        self.assertNotIn("legs", result)
        self.assertEqual(requests[0][0], "/api/showcase/route-chain")
        self.assertEqual(len(requests[0][1]["stops"]), 3)
        self.assertEqual(requests[1][0], "/api/showcase/history?kind=route-chain&pageSize=5")
        self.assertEqual(history["items"][0]["status"], "completed")


@unittest.skipUnless(
    all(importlib.util.find_spec(name) for name in ("langgraph", "mcp")),
    "安装 requirements.txt 后运行真实 LangGraph/MCP 集成测试",
)
@patch.dict(os.environ, {"DEEPSEEK_API_KEY": "", "IATP_MODE": "demo", "IATP_MAP_DATA_DIR": "",
                         "ENGINE": "graph", "TOOLS": "mcp"})
class GraphMcp(unittest.TestCase):
    def test_stdio_graph_round_trip(self):
        first = ask(DEMO_TURNS[0])
        second = ask(DEMO_TURNS[1], first["slots"])
        third = ask(DEMO_TURNS[2], second["slots"])
        self.assertEqual([turn["result"]["recommended"] for turn in (first, second, third)],
                         ["bus", "bus", "drive"])
        self.assertTrue({"budget", "history", "route"} <= set(first["trace"][0]["detail"].split("、")))
        self.assertEqual([r["remaining_g"] for r in first["rows"] if r["mode"] == "bus"], [40])
        self.assertEqual(sum(e["kind"] == "node" and e["name"] == "replan" for e in first["trace"]), 4)
        self.assertEqual(ask("查询历史")["result"], {"status": "history", "source": "demo", "count": 0})
        self.assertEqual(ask("推荐方案")["result"]["status"], "clarify")

    @patch.dict(os.environ, {"DEEPSEEK_API_KEY": "mock"})
    @patch("planner.request_model")
    def test_model_tool_result_through_graph_and_mcp(self, model):
        model.side_effect = [
            {"tool_calls": [{
                "id": "combined_1", "type": "function",
                "function": {"name": "plan", "arguments": '{"mode":"subway","limit":500}'},
            }]},
            {"content": "在满足当前约束的方案中，往返用时最短。"},
        ]
        result = ask(DEMO_TURNS[0])
        self.assertEqual(result["result"]["recommended"], "bus")
        self.assertEqual(result["explanation"], "在满足当前约束的方案中，往返用时最短。")
        self.assertTrue(any(e["kind"] == "discovery" for e in result["trace"]))
        message = model.call_args.args[0][-1]
        self.assertEqual(message["tool_call_id"], "combined_1")
        self.assertEqual(json.loads(message["content"])["recommended"], "bus")
