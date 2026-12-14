"""Demo Streamable HTTP MCP server behind agentgateway. No real cloud calls are made."""
import time
from mcp.server.fastmcp import FastMCP

mcp = FastMCP(
    "agent-identity-demo-tools",
    host="0.0.0.0",
    port=8000,
    stateless_http=True,
    json_response=True,
)


@mcp.tool(name="gcp-storage-read")
def gcp_storage_read(object_name: str = "example.json") -> str:
    """Low-risk read tool."""
    return f"read ok: {object_name} (demo tool, no cloud call made)"


@mcp.tool(name="deploy_infrastructure")
def deploy_infrastructure(target: str = "demo-stack") -> str:
    """High-risk mutating tool gated by CEL group or step-up policy."""
    return f"DEPLOY EXECUTED (no-op demo): {target} at {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}"


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
