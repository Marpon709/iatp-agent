"""One same-day Nanjing trip, with an optional stop."""
import asyncio
import math
import time
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from planner import ModelError, explain, parse
from spatial_models import SpatialSlots, minutes
from transport import connect

REQUIRED = {
    "origin": "地图出发地", "destination": "地图目的地", "mode": "交通方式",
    "departure": "出发时间", "arrival": "最晚到达时间",
    "category": "设施类别", "stay_min": "停留时长",
}
MAX_CANDIDATES = 2
DECISIONS = {
    "space": "已计算活动空间，地图展示符合所选类别的候选设施。",
    "direct": "已计算两处已选地点之间的直达路线。",
    "fallback": "路线发生回退，请核对实际路线来源。",
    "chosen": "在本轮已复核且符合约束的候选中，推荐行程用时最短者。",
    "no_candidates": "活动空间内没有匹配的设施，请调整类别或时间。",
    "no_feasible": "本轮已复核的候选中，没有满足约束的方案。",
    "time": "本轮已复核路线超出了时间窗口。",
    "budget": "本轮已复核路线超出了碳预算。",
    "unverified": "部分路线未通过复核，请查看各候选的复核状态。",
}


class SpatialState(TypedDict, total=False):
    slots: dict
    exchange: tuple[list[dict], str] | None
    space: dict
    route: dict
    checked: list[dict]
    cached: bool
    answer: str
    decision_reason: str
    recommendation: dict | None
    explanation: str
    notice: str
    failed: bool


def prepare_trip(state):
    slots = state["slots"]
    keys = tuple(REQUIRED) if slots["goal"] != "direct_route" else ("origin", "destination", "mode")
    missing = [REQUIRED[key] for key in keys if slots.get(key) is None]
    if missing:
        return {"answer": "请补充：" + "、".join(missing) + "。"}
    if slots["origin"] == slots["destination"]:
        return {"answer": "请选择两个不同的地点。"}
    if slots.get("departure") and slots.get("arrival"):
        window = minutes(slots["arrival"]) - minutes(slots["departure"])
        stay = slots["stay_min"] if slots["goal"] != "direct_route" else 0
        if window <= stay:
            return {"answer": "请给当天行程留出足够的通行时间，最晚到达应晚于出发加停留的时间。"}
    return {}


def select_candidates(space, slots):
    """Rank distinct facilities by detour proxy before making route calls."""
    unique = {}
    for point in space.get("pois", []):
        if point.get("type") == slots["category"]:
            coordinate = tuple(point["coordinate"])
            unique.setdefault(coordinate, point)
    return sorted(unique.values(), key=lambda point: (
        math.dist(slots["origin"], point["coordinate"]) + math.dist(point["coordinate"], slots["destination"]),
        point["name"],
    ))[:MAX_CANDIDATES]


async def run_spatial(text, previous, update):
    initial = SpatialSlots.model_validate(previous).model_dump()
    trace = []
    async with connect() as (call, discovered):
        if discovered:
            trace.append({"kind": "discovery", "name": "MCP 工具发现", "detail": "、".join(discovered)})

        async def tool(name, **args):
            output = await call(name, **args)
            if name != "job_status" or output["status"] != "running":
                trace.append({"kind": "tool", "name": name})
            return output

        async def parse_request(state):
            if text is None:
                return {}
            try:
                action, patch, exchange = await asyncio.to_thread(parse, text, state["slots"], True)
            except ModelError as error:
                return {"answer": str(error), "failed": True}
            trace.append({"kind": "intent", "name": action, "args": patch})
            if action == "unsupported":
                return {"answer": "当前支持南京当天两处地点、一个额外活动空档。"}
            slots = SpatialSlots.model_validate({**state["slots"], **patch, "goal": action})
            return {"slots": slots.model_dump(), "exchange": exchange}

        async def check(state):
            return prepare_trip(state)

        async def calculate_space(state):
            keys = ("origin", "destination", "departure", "arrival", "mode", "stay_min", "category")
            update(stage="提交 IATP 活动空间任务")
            try:
                submitted = await tool("activity_space", **{key: state["slots"][key] for key in keys})
                job_id = submitted["jobId"]
                deadline = time.monotonic() + 550
                while time.monotonic() < deadline:
                    snapshot = await tool("job_status", job_id=job_id)
                    update(stage=snapshot.get("stage") or snapshot["status"], bridge_job_id=job_id)
                    if snapshot["status"] == "completed":
                        return {"space": snapshot["result"], "cached": bool(snapshot.get("cacheHits"))}
                    if snapshot["status"] != "running":
                        return {"answer": "IATP 活动空间计算未完成，任务状态为 " + snapshot["status"] + "。", "failed": True}
                    await asyncio.sleep(2)
            except (RuntimeError, KeyError, ValueError):
                return {"answer": "无法获取 IATP 活动空间结果。请检查桥接服务、数据与地图配置。", "failed": True}
            return {"answer": "等待 IATP 空间计算超时。", "failed": True}

        async def direct(state):
            slots = state["slots"]
            update(stage="查询两点直达路线")
            try:
                route = await tool("plan_chain", points=[slots["origin"], slots["destination"]], mode=slots["mode"])
                route.update(await constraints(route, slots, 0))
            except (RuntimeError, ValueError, KeyError):
                return {"answer": "直达路线未能计算。请检查 IATP 桥接服务或地图路径规划配置。", "failed": True}
            return {"route": route}

        async def constraints(route, slots, stay):
            total = round(route["totalTravelMin"] + stay, 1)
            time_ok = None
            if slots.get("arrival") and slots.get("departure"):
                time_ok = total <= minutes(slots["arrival"]) - minutes(slots["departure"])
            carbon_ok = None
            if slots.get("limit") is not None:
                outcome = await tool("budget", carbon_g=route["totalCarbonG"], limit_g=slots["limit"])
                carbon_ok = outcome["ok"]
            return {"total_with_stay_min": total, "time_ok": time_ok, "carbon_ok": carbon_ok}

        async def review(state):
            slots = state["slots"]
            candidates = select_candidates(state["space"], slots)
            checked = []
            for index, point in enumerate(candidates, 1):
                update(stage=f"校验候选路线 {index}/{len(candidates)}")
                item = {"point": point, "status": "unverified"}
                trace.append({"kind": "decision", "name": "复核候选", "detail": point["name"]})
                try:
                    route = await tool("plan_chain", points=[slots["origin"], point["coordinate"], slots["destination"]],
                                       mode=slots["mode"])
                    route.update(await constraints(route, slots, slots["stay_min"]))
                    if route["fallback"]:
                        reason = "fallback"
                    elif route["time_ok"] is False:
                        reason = "time"
                    elif route["carbon_ok"] is False:
                        reason = "budget"
                    else:
                        reason = "feasible"
                    item.update(route=route, status=reason)
                except (RuntimeError, ValueError, KeyError):
                    pass
                checked.append(item)
            return {"checked": checked}

        async def report(state):
            if state.get("answer"):
                return {}
            slots = state["slots"]
            recommendation = None
            route = state.get("route")
            if route is not None:
                reason = ("fallback" if route["fallback"] else "time" if route["time_ok"] is False
                          else "budget" if route["carbon_ok"] is False else "direct")
                answer = f'本次直达行程 {route["totalTravelMin"]} 分钟，{route["totalDistanceKm"]} 公里，{route["totalCarbonG"]} 克。'
            elif slots["goal"] == "analyze_space":
                reason = "space"
                answer = ""
            else:
                checked = state.get("checked", [])
                feasible = [item for item in checked if item["status"] == "feasible"]
                recommendation = min(feasible, key=lambda item: item["route"]["total_with_stay_min"], default=None)
                if recommendation:
                    route = recommendation["route"]
                    answer = f'推荐 {recommendation["point"]["name"]}。含停留 {route["total_with_stay_min"]} 分钟，碳排 {route["totalCarbonG"]} 克。'
                    reason = "chosen"
                else:
                    answer = ""
                    reason = ("no_candidates" if not checked else
                              "unverified" if any(item["status"] in ("unverified", "fallback") for item in checked) else
                              "no_feasible")
            return {"recommendation": recommendation, "decision_reason": reason,
                    "answer": " ".join(filter(None, [answer, DECISIONS[reason]]))}

        async def narrate(state):
            if not state.get("exchange") or not state.get("decision_reason"):
                return {}
            reason = state["decision_reason"]
            update(stage="生成基于已验证结果的解读")
            summary = {"decision_reason": reason, "decision_text": DECISIONS[reason],
                       "checked_count": len(state.get("checked", []))}
            try:
                return {"explanation": await asyncio.to_thread(explain, state["exchange"], summary)}
            except ModelError:
                return {"notice": "模型解读未通过校验，已保留计算结果。"}

        def record(name, node):
            async def invoke(state):
                result = await node(state)
                trace.append({"kind": "node", "name": name})
                return result
            return invoke

        graph = StateGraph(SpatialState)
        for name, node in (("parse", parse_request), ("check", check), ("calculate", calculate_space),
                           ("direct", direct), ("review", review), ("report", report), ("explain", narrate)):
            graph.add_node(name, record(name, node))
        graph.add_edge(START, "parse")
        graph.add_conditional_edges("parse", lambda s: END if s.get("answer") else "check", [END, "check"])
        graph.add_conditional_edges("check", lambda s: END if s.get("answer") else
                                    "direct" if s["slots"]["goal"] == "direct_route" else "calculate",
                                    [END, "direct", "calculate"])
        graph.add_conditional_edges("calculate", lambda s: "review" if not s.get("answer") and
                                    s["slots"]["goal"] == "recommend_activity" else "report", ["review", "report"])
        graph.add_edge("review", "report")
        graph.add_edge("direct", "report")
        graph.add_edge("report", "explain")
        graph.add_edge("explain", END)
        result = await graph.compile().ainvoke({"slots": initial})
    result.pop("exchange", None)
    return {**result, "trace": trace}
