"""Unified MCP server exposing code, plan, and ADR review toolsets.

Registers all review-mode tools on one process. By default it speaks stdio so
MCP clients can launch it directly; ``--http`` instead serves streamable HTTP
so one long-running instance can be shared by several local agents.
"""

import argparse
from collections.abc import Sequence
from typing import Any

from mcp.server.mcpserver import MCPServer

from rubber_ducky.adr import mcp_server as adr_tools
from rubber_ducky.code import mcp_server as code_tools
from rubber_ducky.core.version import add_version_option
from rubber_ducky.mcp_instructions import server_instructions
from rubber_ducky.plan import mcp_server as plan_tools

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_PATH = "/mcp"

server = MCPServer(
    name="rubber-ducky",
    instructions=server_instructions(["code", "plan", "adr"]),
    description="Durable, protocol-validated code, plan, and ADR review",
)
code_tools.register_tools(server)
plan_tools.register_tools(server)
adr_tools.register_tools(server)


def transport_options(argv: Sequence[str] | None = None) -> tuple[str, dict[str, Any]]:
    """Return the transport name and its keyword options for ``server.run``."""

    parser = argparse.ArgumentParser(
        prog="rubber-ducky-mcp",
        description="Run the unified rubber ducky MCP server.",
    )
    add_version_option(parser)
    parser.add_argument(
        "--http",
        action="store_true",
        help="serve streamable HTTP instead of stdio",
    )
    parser.add_argument("--host", default=DEFAULT_HOST, help="HTTP bind address")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="HTTP port")
    parser.add_argument("--path", default=DEFAULT_PATH, help="HTTP endpoint path")
    args = parser.parse_args(argv)
    if not args.http:
        return "stdio", {}
    return "streamable-http", {
        "host": args.host,
        "port": args.port,
        "streamable_http_path": args.path,
    }


def run(argv: Sequence[str] | None = None) -> None:
    transport, options = transport_options(argv)
    server.run(transport, **options)
