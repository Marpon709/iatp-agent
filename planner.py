import json
import math
import os
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from business import MODES
from prompts import PLAN, REPORT, SPATIAL_PLAN
from spatial_models import Mode, SpatialPatch

API_URL = "https://api.deepseek.com/chat/completions"


class EmptyArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Slots(EmptyArgs):
    mode: Mode | None = None
    limit: float | None = Field(default=None, ge=0, allow_inf_nan=False)


TOOLS = {
    "plan": (Slots, "规划或更新南京固定通勤往返的条件，并执行路线和碳预算评估"),
    "history": (EmptyArgs, "查询原平台最近的路线计算记录"),
    "unsupported": (EmptyArgs, "告知用户请求超出固定通勤样例范围"),
}
SPATIAL_TOOLS = {
    "analyze_space": (SpatialPatch, "分析南京两处已选地点之间的活动范围"),
    "recommend_activity": (SpatialPatch, "在活动范围内复核少量设施并推荐可行方案"),
    "direct_route": (SpatialPatch, "计算南京两处已选地点之间的直达路线和碳排"),
    "unsupported": TOOLS["unsupported"],
}


def definitions(tools):
    return [{"type": "function", "function": {
        "name": name, "description": desc, "parameters": schema.model_json_schema(),
    }} for name, (schema, desc) in tools.items()]


class ModelError(RuntimeError):
    """An actionable provider or tool-protocol error safe to display."""


def enabled():
    return bool(os.getenv("DEEPSEEK_API_KEY", "").strip())


def validate_slots(value):
    return Slots.model_validate(value).model_dump(exclude_unset=True)


def offline(text):
    if text in ("历史", "查询历史", "历史记录"):
        return "history", {}
    args = {}
    rest = text
    for name, label in {**MODES, "drive": "驾车"}.items():
        if label in rest:
            args["mode"] = name
            rest = rest.replace(label, "")
    if "开车" in rest:
        args["mode"] = "drive"
        rest = rest.replace("开车", "")
    match = re.search(r"(?<![-\d.])(\d+(?:\.\d+)?)\s*(公斤|千克|kg|克|g)", rest, re.I)
    if match:
        args["limit"] = float(match[1]) * (1 if match[2].lower() in ("克", "g") else 1000)
        rest = rest.replace(match[0], "", 1)
    rest, removed = re.subn(r"不限(?:制)?(?:碳(?:排放)?)?预算|取消(?:碳)?预算", "", rest)
    if removed:
        args["limit"] = None
    rest, fastest = re.subn(r"(?:选择)?最快(?:的方式)?|什么方式都行", "", rest)
    if fastest:
        args["mode"] = None
    rest = re.sub(
        r"我今天想坐|今天|我想|上下班|坐|希望|全天的|全天|交通碳排放|碳排放|"
        r"控制在|换成|改成|碳?预算|以内|不超过|通勤|推荐|方案|如果|呢|[，。？,?\s]",
        "", rest,
    )
    return ("unsupported", {}) if rest else ("plan", validate_slots(args))


def request_model(messages, **options):
    try:
        timeout = float(os.getenv("DEEPSEEK_TIMEOUT", "25"))
        if not math.isfinite(timeout) or not 0 < timeout <= 120:
            raise ValueError
    except ValueError:
        raise ModelError("DEEPSEEK_TIMEOUT 须在 0 至 120 秒之间，且大于 0。") from None
    body = {
        "model": os.getenv("DEEPSEEK_MODEL", "").strip() or "deepseek-flash",
        "messages": messages,
        "thinking": {"type": "disabled"},
        "max_tokens": 384,
        **options,
    }
    request = Request(
        API_URL, json.dumps(body, ensure_ascii=False).encode("utf-8"),
        {"Content-Type": "application/json",
         "Authorization": "Bearer " + os.environ["DEEPSEEK_API_KEY"].strip()},
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            return json.load(response)["choices"][0]["message"]
    except HTTPError as error:
        code = error.code
        error.close()
        hints = {401: "请检查本地密钥", 402: "请检查账户余额", 429: "请求过多，请稍后重试"}
        raise ModelError(f"DeepSeek HTTP {code}。{hints.get(code, '请检查模型配置或稍后重试')}。") from None
    except (URLError, OSError):
        raise ModelError("DeepSeek 连接失败或超时，请检查网络后重试。") from None
    except (ValueError, KeyError, IndexError, TypeError):
        raise ModelError("DeepSeek 返回了无法识别的响应。") from None


def parse(text, state, spatial=False):
    if not enabled():
        if spatial:
            raise ModelError("自然语言空间规划需要配置 DeepSeek。也可使用地图表单直接计算。")
        action, args = offline(text)
        return action, args, None
    tools = SPATIAL_TOOLS if spatial else TOOLS
    if spatial:
        state = {key: bool(value) if key in ("origin", "destination") else value
                 for key, value in state.items()}
    messages = [
        {"role": "system", "content": SPATIAL_PLAN if spatial else PLAN},
        {"role": "user", "content": json.dumps({"slots": state, "input": text}, ensure_ascii=False)},
    ]
    reply = request_model(messages, tools=definitions(tools), tool_choice="required")
    try:
        call, = reply["tool_calls"]
        function = call["function"]
        action = function["name"]
        if not isinstance(call["id"], str) or not call["id"] or call["type"] != "function":
            raise ValueError
        args = tools[action][0].model_validate_json(function["arguments"]).model_dump(exclude_unset=True)
    except (ValidationError, ValueError, KeyError, TypeError):
        raise ModelError("DeepSeek 返回了无效的工具或参数，请重试或换一种表达。") from None
    messages.append({"role": "assistant", "content": reply.get("content") or "", "tool_calls": [call]})
    return action, args, (messages, call["id"])


def explain(exchange, result):
    messages, call_id = exchange
    tools = SPATIAL_TOOLS if messages[0]["content"] == SPATIAL_PLAN else TOOLS
    reply = request_model([
        {"role": "system", "content": REPORT}, *messages[1:],
        {"role": "tool", "tool_call_id": call_id,
         "content": json.dumps(result, ensure_ascii=False)},
    ], tools=definitions(tools), tool_choice="none")
    content = reply.get("content") if isinstance(reply, dict) else None
    if not isinstance(content, str) or not content.strip() or len(content) > 120 or re.search(r"\d", content):
        raise ModelError("模型解读不符合输出格式。")
    content = content.strip()
    if result.get("decision_text") and content != result["decision_text"]:
        raise ModelError("模型解读与本轮决策依据不一致。")
    return content
