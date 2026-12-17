from mcp.server.fastmcp import FastMCP
from transport import TOOLS

server = FastMCP("IATP")
for fn in TOOLS.values():
    server.tool()(fn)

if __name__ == "__main__":
    server.run(transport="stdio")
