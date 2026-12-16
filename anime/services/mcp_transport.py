"""Stdio and local HTTP transports for the Anime Nyaa MCP server."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sys
import threading
from typing import Any, IO
import uuid

from .mcp_core import AnimeMcpServer, MCP_PROTOCOL_VERSION, SERVER_NAME, SERVER_VERSION


def serve_stdio(
    server: AnimeMcpServer | None = None,
    *,
    stdin: IO[str] | None = None,
    stdout: IO[str] | None = None,
) -> int:
    """Run MCP JSON-RPC 2.0 loop over stdio (supports newline JSON and Content-Length framing)."""
    mcp = server or AnimeMcpServer()
    in_stream = stdin if stdin is not None else sys.stdin
    out_stream = stdout if stdout is not None else sys.stdout

    def emit(obj: Any) -> None:
        out_stream.write(json.dumps(obj, ensure_ascii=False) + '\n')
        out_stream.flush()

    while True:
        line = in_stream.readline()
        if line == '':
            break
        stripped = line.strip()
        if not stripped:
            continue

        # Support Content-Length header framing in addition to standard newline-delimited JSON
        if stripped.lower().startswith('content-length:'):
            try:
                length = int(stripped.split(':', 1)[1].strip())
            except ValueError:
                continue
            while True:
                hdr = in_stream.readline()
                if hdr == '' or hdr.strip() == '':
                    break
            body = in_stream.read(length)
            if not body:
                break
            raw_payload = body
        else:
            raw_payload = stripped

        try:
            parsed = json.loads(raw_payload)
        except json.JSONDecodeError as exc:
            emit({'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': f'Parse error: {exc}'}})
            continue

        if isinstance(parsed, list):
            responses = [resp for item in parsed if (resp := mcp.handle_message(item)) is not None]
            if responses:
                emit(responses)
        else:
            resp = mcp.handle_message(parsed)
            if resp is not None:
                emit(resp)
    return 0


class McpHttpServer:
    """Optional loopback-only HTTP JSON-RPC MCP server embedded cleanly in the app or CLI."""

    def __init__(
        self,
        server: AnimeMcpServer,
        *,
        host: str = '127.0.0.1',
        port: int = 47832,
    ) -> None:
        self.mcp = server
        self.host = host
        self.requested_port = int(port)
        self.session_id = uuid.uuid4().hex
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        if self._httpd is not None:
            return int(self._httpd.server_address[1])
        return self.requested_port

    @property
    def url(self) -> str:
        return f'http://{self.host}:{self.port}/mcp'

    def start(self) -> int:
        if self._httpd is not None:
            return self.port

        parent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_cors(self) -> None:
                self.send_header('Access-Control-Allow-Origin', '*')
                self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
                self.send_header('Access-Control-Allow-Headers', 'Content-Type, Accept, Mcp-Session-Id')
                self.send_header('Mcp-Session-Id', parent.session_id)

            def _send_json(self, code: int, payload: Any) -> None:
                raw = json.dumps(payload, ensure_ascii=False).encode('utf-8')
                self.send_response(code)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(raw)))
                self._send_cors()
                self.end_headers()
                self.wfile.write(raw)

            def do_OPTIONS(self) -> None:
                self.send_response(204)
                self.send_header('Content-Length', '0')
                self._send_cors()
                self.end_headers()

            def do_GET(self) -> None:
                path = self.path.split('?', 1)[0]
                if path == '/health':
                    self._send_json(200, {
                        'ok': True,
                        'server': SERVER_NAME,
                        'version': SERVER_VERSION,
                        'port': parent.port,
                        'endpoint': parent.url,
                    })
                    return
                if path in ('/mcp', '/'):
                    self._send_json(200, {
                        'name': SERVER_NAME,
                        'version': SERVER_VERSION,
                        'protocolVersion': MCP_PROTOCOL_VERSION,
                        'endpoint': parent.url,
                        'tools_count': len(parent.mcp.tool_definitions()),
                    })
                    return
                self._send_json(404, {'error': 'Not found'})

            def do_POST(self) -> None:
                path = self.path.split('?', 1)[0]
                if path not in ('/mcp', '/'):
                    self._send_json(404, {'error': 'Not found'})
                    return
                try:
                    length = int(self.headers.get('Content-Length') or '0')
                except ValueError:
                    length = 0
                if length <= 0 or length > 8_388_608:
                    self._send_json(400, {
                        'jsonrpc': '2.0',
                        'id': None,
                        'error': {'code': -32600, 'message': 'Missing or oversized Content-Length'},
                    })
                    return
                raw = self.rfile.read(length).decode('utf-8', errors='replace')
                try:
                    parsed = json.loads(raw)
                except json.JSONDecodeError as exc:
                    self._send_json(400, {
                        'jsonrpc': '2.0',
                        'id': None,
                        'error': {'code': -32700, 'message': f'Parse error: {exc}'},
                    })
                    return

                if isinstance(parsed, list):
                    responses = [r for item in parsed if (r := parent.mcp.handle_message(item)) is not None]
                    if not responses:
                        self.send_response(202)
                        self.send_header('Content-Length', '0')
                        self._send_cors()
                        self.end_headers()
                        return
                    self._send_json(200, responses)
                    return

                resp = parent.mcp.handle_message(parsed)
                if resp is None:
                    self.send_response(202)
                    self.send_header('Content-Length', '0')
                    self._send_cors()
                    self.end_headers()
                    return
                self._send_json(200, resp)

        class _ReuseThreadingHTTPServer(ThreadingHTTPServer):
            allow_reuse_address = True
            daemon_threads = True

        self._httpd = _ReuseThreadingHTTPServer((self.host, self.requested_port), Handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self.port

    def stop(self) -> None:
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except OSError:
                pass
            self._httpd = None
        self._thread = None
