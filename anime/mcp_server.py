"""CLI entrypoint for the Anime Nyaa MCP server (`python3 -m anime.mcp_server`)."""
from __future__ import annotations

import argparse
import signal
import sys
import threading

from .storage import settings
from .services.mcp_core import AnimeMcpServer
from .services.mcp_transport import McpHttpServer, serve_stdio


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='anime-nyaa --mcp', description='Anime Nyaa Model Context Protocol server')
    parser.add_argument('--http', action='store_true', help='Run local loopback HTTP MCP server instead of stdio')
    parser.add_argument('--port', type=int, default=None, help='Port for --http mode (default from settings: 47832)')
    args = parser.parse_args(argv)

    server = AnimeMcpServer()
    if args.http:
        port = int(args.port if args.port is not None else settings.mcp_http_port())
        http_srv = McpHttpServer(server, port=port)
        actual_port = http_srv.start()
        print(f'Anime Nyaa MCP HTTP server listening on http://127.0.0.1:{actual_port}/mcp', file=sys.stderr, flush=True)
        stop_event = threading.Event()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, lambda *_a: stop_event.set())
            except ValueError:
                pass
        try:
            stop_event.wait()
        finally:
            http_srv.stop()
        return 0

    return serve_stdio(server)


if __name__ == '__main__':
    raise SystemExit(main())
