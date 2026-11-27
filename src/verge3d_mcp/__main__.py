"""CLI entrypoint for Verge3D MCP server."""

from __future__ import annotations

import argparse
import os
import sys

from .server import mcp


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="verge3d-mcp",
        description="Run the Verge3D Model Context Protocol (MCP) server.",
    )
    parser.add_argument(
        "--transport",
        choices=["stdio", "sse", "streamable-http"],
        default=os.environ.get("VERGE3D_MCP_TRANSPORT", "stdio"),
        help="MCP transport protocol (default: stdio)",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("VERGE3D_MCP_HOST", "127.0.0.1"),
        help="Host for HTTP/SSE transports (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("VERGE3D_MCP_PORT", "8765")),
        help="Port for HTTP/SSE transports (default: 8765)",
    )
    args = parser.parse_args()

    if args.transport == "stdio":
        mcp.run(transport="stdio")
    else:
        mcp.settings.host = args.host
        mcp.settings.port = args.port
        mcp.run(transport=args.transport)


if __name__ == "__main__":
    main()
