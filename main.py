import asyncio
import html
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from dotenv import load_dotenv
from pydantic import ValidationError

from planner import ModelError, enabled
from workflow import run

ROOT = Path(__file__).resolve().parent
STATIC = {
    "/static/app.js": "text/javascript",
    "/static/map.js": "text/javascript",
    "/static/app.css": "text/css",
    "/static/vendor/maplibre-gl.js": "text/javascript",
    "/static/vendor/maplibre-gl.css": "text/css",
}
MAP_DATA = {
    "roads.geojson", "water.geojson", "landcover.geojson",
    "precomputed-chains.json", "activity-space-demo.json",
}


def configure():
    load_dotenv(ROOT / ".env", encoding="utf-8-sig")
    for name, default, options in (
        ("IATP_MODE", "demo", {"demo", "live"}),
        ("ENGINE", "python", {"python", "graph"}),
        ("TOOLS", "local", {"local", "mcp"}),
    ):
        if os.getenv(name, default) not in options:
            raise ValueError(f"{name} 可选值为 " + " / ".join(sorted(options)))


class Handler(BaseHTTPRequestHandler):
    def send_data(self, data, mime, code=200):
        content = data.encode("utf-8") if isinstance(data, str) else data
        self.send_response(code)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(content)

    def send_json(self, data, code=200):
        self.send_data(json.dumps(data, ensure_ascii=False), "application/json", code)

    def do_GET(self):
        if self.path.startswith("/spatial/jobs/"):
            from spatial_jobs import status

            job = status(self.path.removeprefix("/spatial/jobs/"))
            return self.send_json(job if job else {"answer": "空间任务不存在或已过期。"}, 200 if job else 404)
        if self.path in STATIC:
            return self.send_data((ROOT / self.path.lstrip("/")).read_bytes(), STATIC[self.path])
        if self.path.startswith("/map-data/"):
            host, port = self.server.server_address
            if self.headers.get("Host") != f"{host}:{port}":
                return self.send_json({"error": "请使用启动时显示的本机地址。"}, 403)
            name = self.path.removeprefix("/map-data/")
            source = os.getenv("IATP_MAP_DATA_DIR")
            if source and name in MAP_DATA:
                try:
                    content = (Path(source) / name).read_bytes()
                except OSError:
                    return self.send_json({"error": "本机地图资源不可读。"}, 404)
                mime = "application/geo+json" if name.endswith(".geojson") else "application/json"
                return self.send_data(content, mime)
            return self.send_json({"error": "本机地图资源未配置。"}, 404)
        if self.path != "/":
            return self.send_error(404)
        labels = [
            "预计算样例" if os.getenv("IATP_MODE", "demo") == "demo" else "IATP HTTP 计算",
            "DeepSeek" if enabled() else "离线规则",
            "MCP stdio" if os.getenv("TOOLS") == "mcp" else "本地工具",
            "LangGraph" if os.getenv("ENGINE") == "graph" else "Python 工作流",
        ]
        page = (ROOT / "index.html").read_text(encoding="utf-8-sig")
        page = page.replace("{{flags}}", html.escape(" · ".join(labels)))
        page = page.replace("{{mode}}", os.getenv("IATP_MODE", "demo"))
        self.send_data(page, "text/html")

    def do_POST(self):
        if self.path not in ("/chat", "/spatial"):
            return self.send_json({"answer": "接口不存在。"}, 404)
        host, port = self.server.server_address
        if self.headers.get("Host") != f"{host}:{port}":
            return self.send_json({"answer": "请使用启动时显示的本机地址。"}, 403)
        if self.headers.get_content_type() != "application/json":
            return self.send_json({"answer": "请发送 JSON 请求。"}, 415)
        try:
            self.connection.settimeout(10)
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 8192:
                raise ValueError
            data = json.loads(self.rfile.read(size))
            text, slots = data["text"], data["slots"]
            if not isinstance(slots, dict):
                raise ValueError
        except (ValueError, KeyError, TypeError, OSError):
            return self.send_json({"answer": "请求格式有误，或输入过长。"}, 400)
        if self.path == "/spatial":
            from spatial_jobs import submit
            from spatial_models import SpatialSlots

            if text is not None and (not isinstance(text, str) or not 0 < len(text.strip()) <= 500):
                return self.send_json({"answer": "请输入 1 至 500 个字符。"}, 400)
            try:
                spatial = SpatialSlots.model_validate(slots).model_dump()
                job_id = submit(text, spatial)
            except ValidationError:
                return self.send_json({"answer": "空间参数无效，请确认南京坐标、当天时间和停留时长。"}, 400)
            except RuntimeError as error:
                return self.send_json({"answer": str(error)}, 429)
            return self.send_json({"jobId": job_id}, 202)
        try:
            result = asyncio.run(run(text, slots))
        except ModelError as error:
            return self.send_json({"answer": str(error)}, 502)
        except ValidationError:
            return self.send_json({"answer": "会话参数无效，请重置会话后重试。"}, 400)
        except ValueError as error:
            if not isinstance(text, str) or not 0 < len(text.strip()) <= 500:
                return self.send_json({"answer": str(error)}, 400)
            return self.send_json({"answer": "工具返回了无效数据，请检查数据源。"}, 502)
        except Exception as error:
            self.log_error("workflow failed (%s)", type(error).__name__)
            return self.send_json({"answer": "工作流执行失败，请检查工具、依赖和 IATP 服务配置。"}, 502)
        self.send_json(result)


if __name__ == "__main__":
    try:
        configure()
        with ThreadingHTTPServer(("127.0.0.1", int(os.getenv("PORT", "8891"))), Handler) as server:
            print(f"http://127.0.0.1:{server.server_port}", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except (ValueError, OSError) as error:
        sys.exit(str(error))
