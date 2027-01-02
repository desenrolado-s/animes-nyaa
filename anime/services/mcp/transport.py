"""Stdio and local HTTP transports for the Anime Nyaa MCP server."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sys
import threading
from typing import Any, IO
import uuid

from ..mcp_core import AnimeMcpServer, MCP_PROTOCOL_VERSION, SERVER_NAME, SERVER_VERSION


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
        httpd = self._httpd
        if httpd is not None:
            return int(httpd.server_address[1])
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
                self.send_header('Access-Control-Allow-Methods', 'GET, POST, HEAD, DELETE, OPTIONS')
                self.send_header(
                    'Access-Control-Allow-Headers',
                    'Content-Type, Accept, Mcp-Session-Id, MCP-Protocol-Version, Authorization',
                )
                self.send_header('Access-Control-Expose-Headers', 'Mcp-Session-Id')
                self.send_header('Mcp-Session-Id', parent.session_id)

            def _send_json(self, code: int, payload: Any, *, head_only: bool = False) -> None:
                raw = json.dumps(payload, ensure_ascii=False).encode('utf-8')
                self.send_response(code)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(raw)))
                self._send_cors()
                self.end_headers()
                if not head_only:
                    self.wfile.write(raw)

            def _send_empty(self, code: int, extra_headers: dict[str, str] | None = None) -> None:
                self.send_response(code)
                self.send_header('Content-Length', '0')
                for hdr, val in (extra_headers or {}).items():
                    self.send_header(hdr, val)
                self._send_cors()
                self.end_headers()

            def _get_payload(self, path: str) -> tuple[int, dict[str, Any]]:
                if path == '/health':
                    return 200, {
                        'ok': True,
                        'server': SERVER_NAME,
                        'version': SERVER_VERSION,
                        'port': parent.port,
                        'endpoint': parent.url,
                    }
                if path in ('/mcp', '/'):
                    return 200, {
                        'name': SERVER_NAME,
                        'version': SERVER_VERSION,
                        'protocolVersion': MCP_PROTOCOL_VERSION,
                        'endpoint': parent.url,
                        'tools_count': len(parent.mcp.tool_definitions()),
                    }
                return 404, {'error': 'Not found'}

            def _read_request_body(self, max_bytes: int = 8_388_608) -> bytes:
                transfer_encoding = (self.headers.get('Transfer-Encoding') or '').lower()
                if 'chunked' in transfer_encoding:
                    buf = bytearray()
                    while True:
                        size_line = self.rfile.readline(1024)
                        if not size_line:
                            raise ValueError('Unexpected EOF reading chunk size')
                        chunk_token = size_line.split(b';', 1)[0].strip()
                        chunk_size = int(chunk_token, 16)
                        if chunk_size < 0 or len(buf) + chunk_size > max_bytes:
                            raise ValueError('Chunked payload exceeds maximum size')
                        if chunk_size == 0:
                            while True:
                                trailer = self.rfile.readline(4096)
                                if not trailer or trailer in (b'\r\n', b'\n'):
                                    break
                            break
                        chunk_data = self.rfile.read(chunk_size)
                        if len(chunk_data) != chunk_size:
                            raise ValueError('Truncated HTTP chunk')
                        buf.extend(chunk_data)
                        crlf = self.rfile.readline(4)
                        if crlf not in (b'\r\n', b'\n'):
                            raise ValueError('Invalid chunk terminator')
                    return bytes(buf)

                raw_len = self.headers.get('Content-Length')
                if raw_len is None:
                    raise ValueError('Missing Content-Length')
                length = int(raw_len)
                if length <= 0 or length > max_bytes:
                    raise ValueError('Missing or oversized Content-Length')
                data = self.rfile.read(length)
                if len(data) != length:
                    raise ValueError('Truncated request body')
                return data

            def do_OPTIONS(self) -> None:
                self._send_empty(204)

            def do_HEAD(self) -> None:
                path = self.path.split('?', 1)[0]
                code, payload = self._get_payload(path)
                self._send_json(code, payload, head_only=True)

            def do_DELETE(self) -> None:
                path = self.path.split('?', 1)[0]
                if path not in ('/mcp', '/'):
                    self._send_json(404, {'error': 'Not found'})
                    return
                self._send_empty(204)

            def do_GET(self) -> None:
                path = self.path.split('?', 1)[0]
                if path in ('/mcp', '/'):
                    accept = (self.headers.get('Accept') or '').lower()
                    wants_sse_only = (
                        'text/event-stream' in accept
                        and 'application/json' not in accept
                        and 'text/html' not in accept
                        and '*/*' not in accept
                    )
                    if wants_sse_only:
                        self._send_empty(405, {'Allow': 'POST, HEAD, DELETE, OPTIONS'})
                        return
                code, payload = self._get_payload(path)
                self._send_json(code, payload)

            def do_POST(self) -> None:
                path = self.path.split('?', 1)[0]
                if path not in ('/mcp', '/'):
                    self._send_json(404, {'error': 'Not found'})
                    return
                try:
                    raw = self._read_request_body().decode('utf-8', errors='replace')
                except ValueError as exc:
                    self._send_json(400, {
                        'jsonrpc': '2.0',
                        'id': None,
                        'error': {'code': -32600, 'message': str(exc)},
                    })
                    return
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

        httpd = _ReuseThreadingHTTPServer((self.host, self.requested_port), Handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        self._httpd = httpd
        self._thread = thread
        thread.start()
        return self.port

    def stop(self) -> None:
        httpd = self._httpd
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except OSError:
                pass
            self._httpd = None
        self._thread = None
