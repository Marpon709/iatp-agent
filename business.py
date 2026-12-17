import json, os, math
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.request import Request, urlopen

MODES = dict(foot="步行", bike="骑行", bus="公交", subway="地铁", drive="驾车")
DATA = json.loads(Path(__file__).with_name("sample.json").read_text(encoding="utf-8-sig"))
FIELDS = ("totalCarbonG", "totalTravelMin", "totalDistanceKm")


def demo_data():
    """Use caller-supplied IATP sample metrics only with the matching local geometry."""
    directory = os.getenv("IATP_MAP_DATA_DIR")
    if directory:
        try:
            routes = json.loads((Path(directory) / "precomputed-chains.json").read_text(encoding="utf-8-sig"))["modes"]
            rows = {mode: {field: routes[mode][field] for field in FIELDS} for mode in MODES}
            if all(type(value) in (int, float) and math.isfinite(value) and value >= 0
                   for row in rows.values() for value in row.values()):
                return rows, "iatp_sample"
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return DATA, "illustrative"

class CalculationError(RuntimeError):
    pass


def api(path, body=None, timeout=20):
    base = os.getenv("IATP_API_URL", "http://127.0.0.1:8890")
    req = Request(base.rstrip("/")+"/api/showcase/"+path,
                  json.dumps(body).encode() if body is not None else None,
                  {"Content-Type":"application/json"})
    try:
        with urlopen(req, timeout=timeout) as response:
            data = json.load(response)
    except HTTPError as error:
        code = error.code
        error.close()
        raise CalculationError(f"IATP 服务返回 HTTP {code}。") from None
    except OSError:
        raise CalculationError("无法连接 IATP 桥接服务，或等待计算超时。") from None
    if data.get("success") is False or not (data.get("success") or (path.startswith("jobs/") and data.get("status"))):
        raise CalculationError("IATP 未能完成计算，请检查服务、数据及地图配置。")
    return data


def activity_space(origin: list[float], destination: list[float], departure: str,
                   arrival: str, mode: str, stay_min: float, category: str) -> dict:
    """Submit a real IATP activity-space job for two confirmed locations."""
    from spatial_models import SpatialSlots

    slots = SpatialSlots(origin=origin, destination=destination, departure=departure,
                        arrival=arrival, mode=mode, stay_min=stay_min, category=category)
    return api("activity-space", {
        "origin": {"label": "出发地", "coordinate": slots.origin},
        "destination": {"label": "目的地", "coordinate": slots.destination},
        "departure": slots.departure, "arrival": slots.arrival, "mode": slots.mode,
        "stayMin": slots.stay_min, "selectedTypes": [slots.category], "timeoutSec": 540,
    })


def job_status(job_id: str) -> dict:
    """Fetch status and, on completion, the activity-space result."""
    if not re.fullmatch(r"[a-f0-9]{32}", job_id):
        raise ValueError("无效的 IATP 任务编号。")
    return api("jobs/" + job_id)


def plan_chain(points: list[list[float]], mode: str) -> dict:
    """Plan a direct trip or one trip via a candidate facility."""
    from spatial_models import SpatialSlots

    if mode not in MODES or not 2 <= len(points) <= 3:
        raise ValueError("请选择有效交通方式和 2 至 3 个站点。")
    for point in points:
        SpatialSlots(origin=point)
    row = api("route-chain", {
        "city": "南京", "stops": [{"coordinate": point, "mode": mode,
                                  "label": f"站点 {index + 1}"} for index, point in enumerate(points)],
    }, timeout=60)
    legs = row.get("legs") or []
    if len(legs) != len(points) - 1:
        raise CalculationError("IATP 未返回完整行程。")
    return {
        **{key: row[key] for key in FIELDS},
        "routes": [leg["coordinates"] for leg in legs],
        "sources": sorted({leg.get("routeSource") or "unknown" for leg in legs}),
        "fallback": any(leg.get("walkFallback") or leg.get("routeSource") in ("straight_line", None)
                        or leg.get("effectiveMode") not in (mode, None) for leg in legs),
    }

def route(mode: str) -> dict:
    """南京固定样例，家到单位再回家，返回全程指标。"""
    if mode not in MODES:
        raise ValueError("未知方式")
    source = os.getenv("IATP_MODE","demo")
    dataset = None
    if source == "demo":
        rows, dataset = demo_data()
        row = rows[mode]
    elif source == "live":
        home = [118.773708,32.050131]
        work = [118.786379,32.041372]
        row = api("route-chain", {"city":"南京","stops":[
            {"coordinate":xy,"mode":mode,"label":name}
            for xy,name in [(home,"家"),(work,"单位"),(home,"家")]]})
    else:
        raise ValueError("模式错误")
    stats = {k: row[k] for k in FIELDS}
    if not all(type(x) in (float,int) and math.isfinite(x) and x>=0 for x in stats.values()):
        raise ValueError("无效指标")
    result = dict(stats, mode=mode, source=source)
    if dataset:
        result["dataset"] = dataset
    if source == "live":
        legs = row["legs"]
        if len(legs) != 2:
            raise ValueError("IATP 未返回完整的两个行程段")
        result["effectiveModes"] = [leg.get("effectiveMode") for leg in legs]
        result["fallback"] = any(
            leg.get("walkFallback") or leg.get("routeSource") == "straight_line"
            or leg.get("effectiveMode") not in (mode, None)
            for leg in legs
        )
    return result

def budget(carbon_g: float, limit_g: float) -> dict:
    """比较全程排放与预算，单位克。"""
    if not all(math.isfinite(x) and x>=0 for x in (carbon_g,limit_g)):
        raise ValueError("无效预算")
    return {"ok":carbon_g<=limit_g,"remaining_g":round(limit_g-carbon_g,4)}

def history() -> dict:
    """最近五条路线任务，仅返回状态和汇总。"""
    if os.getenv("IATP_MODE","demo") != "live":
        return {"source":"demo","items":[]}
    rows = api("history?kind=route-chain&pageSize=5")["items"]
    items = []
    for row in rows:
        summary = row.get("summary") or {}
        stats = {field: summary[field] for field in FIELDS if field in summary}
        items.append({"status": row["status"], "summary": stats})
    return {"source": "live", "items": items}
