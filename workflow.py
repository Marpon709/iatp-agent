import asyncio
import os
from typing import TypedDict

from business import MODES
from planner import ModelError, explain, parse, validate_slots
from transport import connect


class State(TypedDict, total=False):
    slots: dict
    action: str
    exchange: tuple[list[dict], str] | None
    rows: list[dict]
    todo: list[str]
    answer: str
    result: dict
    explanation: str
    notice: str
    model_error: str


def after_check(state):
    if state["action"] == "history":
        return "history"
    if state.get("answer"):
        return "explain"
    return "route"


def after_budget(state):
    if state["todo"] and not (state["slots"].get("mode") and state["rows"][0]["ok"]):
        return "replan"
    return "report"


async def run(text, previous):
    if not isinstance(text, str) or not 0 < len(text.strip()) <= 500:
        raise ValueError("请输入 1 至 500 个字符。")
    previous = validate_slots(previous)
    trace = []
    async with connect() as (call, discovered):
        if discovered:
            trace.append({"kind": "discovery", "name": "MCP 工具发现", "detail": "、".join(discovered)})

        async def tool(name, **args):
            output = await call(name, **args)
            trace.append({"kind": "tool", "name": name, "args": args})
            return output

        async def parse_request(state):
            try:
                action, patch, exchange = await asyncio.to_thread(parse, text.strip(), state["slots"])
            except ModelError as error:
                return {"model_error": str(error), "action": "error"}
            trace.append({"kind": "intent", "name": action, "args": patch})
            slots = {**state["slots"], **patch} if action == "plan" else state["slots"]
            return {"action": action, "slots": slots, "exchange": exchange}

        async def check(state):
            slots = state["slots"]
            mode = slots.get("mode")
            if state["action"] == "unsupported":
                answer = "目前支持南京固定往返通勤。试试「地铁预算500克」。"
                return {"answer": answer, "result": {"status": "unsupported", "answer": answer}}
            if state["action"] == "history":
                return {}
            if "mode" not in slots and slots.get("limit") is None:
                answer = "想用哪种交通方式？也可以给出碳预算，或直接说「选择最快」。"
                return {"answer": answer, "result": {"status": "clarify", "answer": answer}}
            return {"todo": ([mode] if mode else []) + [m for m in MODES if m != mode]}

        async def history(_state):
            records = await tool("history")
            statuses = {
                "completed": "已完成", "failed": "失败", "running": "计算中",
                "pending": "等待执行", "canceled": "已取消", "cancelled": "已取消",
                "interrupted": "已中断",
            }
            if records["source"] == "demo":
                lines = ["演示模式没有历史路线记录。"]
            else:
                lines = ["最近的路线记录" if records["items"] else "原平台暂无路线记录。"]
            for index, item in enumerate(records["items"], start=1):
                status = statuses.get(item["status"], item["status"])
                summary = item["summary"]
                details = [
                    f"{summary[key]} {unit}" for key, unit in (
                        ("totalTravelMin", "分钟"), ("totalCarbonG", "克"), ("totalDistanceKm", "km"),
                    ) if key in summary
                ]
                lines.append(" · ".join([f"{index}. {status}", *details]))
            return {
                "answer": "\n".join(lines),
                "result": {"status": "history", "source": records["source"],
                           "count": len(records["items"])},
            }

        async def route(state):
            mode, *rest = state["todo"]
            row = await tool("route", mode=mode)
            return {"rows": [*state["rows"], row], "todo": rest}

        async def budget(state):
            *finished, row = state["rows"]
            limit = state["slots"].get("limit")
            outcome = {"ok": True, "remaining_g": None}
            if limit is not None:
                outcome = await tool("budget", carbon_g=row["totalCarbonG"], limit_g=limit)
            return {"rows": [*finished, {**row, **outcome}]}

        async def replan(state):
            reason = "首选方式超出预算" if state["slots"].get("mode") else "比较其他交通方式"
            trace.append({"kind": "decision", "name": reason, "detail": "下一项：" + MODES[state["todo"][0]]})
            return {}

        async def report(state):
            rows = state["rows"]
            valid = [row for row in rows if row["ok"]]
            best = min(valid, key=lambda row: row["totalTravelMin"], default=None)
            limit = state["slots"].get("limit")
            mode = state["slots"].get("mode")
            lines = [
                "预算 " + (f"{limit:g} 克" if limit is not None else "不限"),
                "推荐 " + MODES[best["mode"]] if best else "没有可行方案",
            ]
            if best and mode == best["mode"]:
                reason, decision = "preferred_feasible", "保留你指定的交通方式。"
            elif best:
                reason, decision = "fastest_feasible", "在满足当前约束的方案中，往返用时最短。"
            else:
                reason, decision = "no_feasible", "当前候选中没有满足碳预算的路线。"
            lines.append(decision)
            for row in rows:
                lines.append(
                    f'{MODES[row["mode"]]} · {row["totalTravelMin"]} 分钟 · '
                    f'{row["totalDistanceKm"]} km · {row["totalCarbonG"]} 克'
                    + ("" if row["ok"] else "（超预算）")
                    + ("（路线有回退估算）" if row.get("fallback") else "")
                )
            return {"answer": "\n".join(lines), "result": {
                "status": "recommended" if best else "no_feasible_route",
                "recommended": best["mode"] if best else None, "preferred": mode,
                "limit_g": limit, "routes": rows, "decision_reason": reason, "decision_text": decision,
            }}

        async def explain_result(state):
            if state.get("exchange") is None:
                return {}
            try:
                content = await asyncio.to_thread(explain, state["exchange"], state["result"])
            except ModelError:
                return {"notice": "模型解读暂不可用，已显示业务工具返回的结果。"}
            return {"explanation": content}

        nodes = {
            "parse": parse_request, "check": check, "history": history, "route": route,
            "budget": budget, "replan": replan, "report": report, "explain": explain_result,
        }
        edges = {"history": "explain", "route": "budget", "replan": "route",
                 "report": "explain", "explain": "end"}
        branches = {
            "parse": (lambda s: "end" if s.get("model_error") else "check", ["end", "check"]),
            "check": (after_check, ["history", "explain", "route"]),
            "budget": (after_budget, ["replan", "report"]),
        }

        def record(name, node):
            async def execute(state):
                updates = await node(state)
                trace.append({"kind": "node", "name": name})
                return updates
            return execute

        initial = State(slots=previous, rows=[])
        recorded = {name: record(name, node) for name, node in nodes.items()}
        if os.getenv("ENGINE", "python") == "graph":
            from langgraph.graph import END, START, StateGraph

            graph = StateGraph(State)
            for name, node in recorded.items():
                graph.add_node(name, node)
            graph.add_edge(START, "parse")
            for origin, target in edges.items():
                graph.add_edge(origin, END if target == "end" else target)
            for origin, (route_to, targets) in branches.items():
                graph.add_conditional_edges(
                    origin, route_to, {target: END if target == "end" else target for target in targets},
                )
            state = await graph.compile().ainvoke(initial, config={"recursion_limit": 24})
        else:
            state = initial
            name = "parse"
            for _ in range(24):
                state.update(await recorded[name](state))
                name = branches[name][0](state) if name in branches else edges[name]
                if name == "end":
                    break
            else:
                raise RuntimeError("工作流超出执行次数。")

    if state.get("model_error"):
        raise ModelError(state["model_error"])
    # Internal model messages are intentionally excluded from the public response.
    fields = ("answer", "slots", "rows", "result", "explanation", "notice")
    return {**{key: state[key] for key in fields if key in state}, "trace": trace}
