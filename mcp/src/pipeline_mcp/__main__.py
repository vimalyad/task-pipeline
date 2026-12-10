"""Entry point.

  python -m pipeline_mcp            streamable HTTP on 127.0.0.1:8090/mcp (bearer token required)
  python -m pipeline_mcp --stdio    stdio, for a local client on this workspace (no token: the OS user is the boundary)
"""
from __future__ import annotations

import argparse
import os

from .api import load_env_file


def main() -> None:
    ap = argparse.ArgumentParser(prog="pipeline_mcp")
    ap.add_argument("--stdio", action="store_true", help="serve over stdio instead of HTTP")
    ap.add_argument("--host", default=os.environ.get("MCP_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("MCP_PORT", "8090")))
    a = ap.parse_args()
    load_env_file()
    from . import audit
    from .server import mcp

    if a.stdio:
        audit.write({"event": "server", "outcome": "start", "transport": "stdio"})
        mcp.run(transport="stdio")
        return

    import uvicorn

    from .httpauth import BearerAuth

    app = BearerAuth(mcp.streamable_http_app(), os.environ.get("MCP_TOKEN", ""))
    audit.write({"event": "server", "outcome": "start", "transport": "streamable-http", "port": a.port})
    uvicorn.run(app, host=a.host, port=a.port, log_level="info", proxy_headers=False, server_header=False,
                timeout_graceful_shutdown=5)


if __name__ == "__main__":
    main()
