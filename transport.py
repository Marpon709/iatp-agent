import asyncio
import json
import os
import sys
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

import business

TOOLS = {
    "route": business.route, "budget": business.budget, "history": business.history,
    "activity_space": business.activity_space, "job_status": business.job_status,
    "plan_chain": business.plan_chain,
}


@asynccontextmanager
async def connect():
    if os.getenv("TOOLS", "local") == "local":
        async def call(name, **args):
            return await asyncio.to_thread(TOOLS[name], **args)

        yield call, []
        return

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(
        command=sys.executable,
        args=[str(Path(__file__).with_name("server.py"))],
        env={name: os.environ[name] for name in ("IATP_MODE", "IATP_API_URL", "IATP_MAP_DATA_DIR") if name in os.environ},
    )
    async with stdio_client(params) as streams:
        async with ClientSession(*streams, read_timeout_seconds=timedelta(seconds=75)) as client:
            await client.initialize()
            names = sorted(tool.name for tool in (await client.list_tools()).tools)
            if not TOOLS.keys() <= set(names):
                raise RuntimeError("MCP Server 缺少所需工具。")

            async def call(name, **args):
                result = await client.call_tool(name, args)
                if result.isError:
                    raise RuntimeError("MCP 工具执行失败。")
                if result.structuredContent is not None:
                    return result.structuredContent
                return json.loads(result.content[0].text)

            yield call, names
