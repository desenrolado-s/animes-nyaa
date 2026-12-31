"""Local IPC control bridge between MCP server and running GTK app / mpv IPC."""
from __future__ import annotations

from collections.abc import Callable
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

from . import mpv_ipc


def control_socket_path() -> Path:
    """Return a short Unix socket path (POSIX) or loopback endpoint descriptor (Windows)."""
    uid = os.getuid() if hasattr(os, 'getuid') else 0
    suffix = '.json' if sys.platform == 'win32' else '.sock'
    candidate = Path(tempfile.gettempdir()) / f'anime-nyaa-ctl-{uid}{suffix}'
    if sys.platform != 'win32' and len(str(candidate).encode('utf-8')) >= 100:
        candidate = Path('/tmp') / f'anime-nyaa-ctl-{uid}{suffix}'
    return candidate


def _use_tcp_control(path: Path) -> bool:
    return sys.platform == 'win32' or path.suffix == '.json'


def send_control_command(
    action: str,
    params: dict[str, Any] | None = None,
    *,
    timeout: float = 10.0,
    socket_path: str | Path | None = None,
) -> dict[str, Any] | None:
    """Send a synchronous control request to the running GTK app, returning None if not running."""
    path = Path(socket_path) if socket_path is not None else control_socket_path()
    if not path.exists():
        return None
    token: str | None = None
    if _use_tcp_control(path):
        try:
            meta = json.loads(path.read_text(encoding='utf-8'))
            host = str(meta.get('host') or '127.0.0.1')
            port = int(meta['port'])
            token = str(meta.get('token') or '') or None
        except (OSError, ValueError, KeyError, TypeError):
            return None
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        target: Any = (host, port)
    else:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        target = str(path)
    sock.settimeout(timeout)
    try:
        sock.connect(target)
        body: dict[str, Any] = {'action': action, 'params': params or {}}
        if token is not None:
            body['token'] = token
        payload = json.dumps(body, ensure_ascii=False).encode('utf-8') + b'\n'
        sock.sendall(payload)
        chunks: list[bytes] = []
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
            if b'\n' in chunk:
                break
        raw = b''.join(chunks).decode('utf-8', errors='replace').strip()
        if not raw:
            return None
        first_line = raw.splitlines()[0]
        parsed = json.loads(first_line)
        return parsed if isinstance(parsed, dict) else None
    except OSError:
        return None
    finally:
        try:
            sock.close()
        except OSError:
            pass


def is_live_app_running(socket_path: str | Path | None = None) -> bool:
    """Return True if the desktop GTK instance is reachable on the local control socket."""
    res = send_control_command('ping', {}, timeout=1.5, socket_path=socket_path)
    return bool(res and res.get('ok'))


class ControlSocketServer:
    """Background Unix-socket server exposing live GTK app actions to MCP."""

    def __init__(
        self,
        handler: Callable[[str, dict[str, Any]], dict[str, Any]],
        socket_path: str | Path | None = None,
    ) -> None:
        self.handler = handler
        self.socket_path = Path(socket_path) if socket_path is not None else control_socket_path()
        self._stop = threading.Event()
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._token: str | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.socket_path.unlink(missing_ok=True)
        except OSError:
            pass
        if _use_tcp_control(self.socket_path):
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.bind(('127.0.0.1', 0))
            port = srv.getsockname()[1]
            self._token = secrets.token_hex(16)
            self.socket_path.write_text(
                json.dumps({'host': '127.0.0.1', 'port': port, 'token': self._token}),
                encoding='utf-8',
            )
        else:
            self._token = None
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(str(self.socket_path))
            os.chmod(self.socket_path, 0o600)
        srv.listen(8)
        srv.settimeout(0.5)
        self._sock = srv
        self._stop.clear()
        thread = threading.Thread(target=self._serve_loop, daemon=True)
        self._thread = thread
        thread.start()

    def _serve_loop(self) -> None:
        while not self._stop.is_set():
            sock = self._sock
            if sock is None:
                break
            try:
                conn, _ = sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle_client, args=(conn,), daemon=True).start()

    def _handle_client(self, conn: socket.socket) -> None:
        conn.settimeout(15.0)
        try:
            chunks: list[bytes] = []
            while True:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
                if b'\n' in chunk:
                    break
            raw = b''.join(chunks).decode('utf-8', errors='replace').strip()
            if not raw:
                return
            req = json.loads(raw.splitlines()[0])
            if self._token is not None and str(req.get('token') or '') != self._token:
                conn.sendall(json.dumps({'ok': False, 'error': 'unauthorized'}).encode('utf-8') + b'\n')
                return
            action = str(req.get('action') or '').strip()
            raw_params = req.get('params')
            params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
            if action == 'ping':
                resp = {'ok': True, 'result': {'pong': True}}
            else:
                try:
                    data = self.handler(action, params)
                    resp = {'ok': True, 'result': data}
                except Exception as exc:
                    resp = {'ok': False, 'error': str(exc)}
            conn.sendall(json.dumps(resp, ensure_ascii=False).encode('utf-8') + b'\n')
        except Exception as exc:
            try:
                conn.sendall(json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=False).encode('utf-8') + b'\n')
            except OSError:
                pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def stop(self) -> None:
        self._stop.set()
        sock = self._sock
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
            self._sock = None
        try:
            self.socket_path.unlink(missing_ok=True)
        except OSError:
            pass


def send_mpv_ipc_command(
    ipc_socket_path: str | Path,
    command: list[Any],
    *,
    timeout: float = 2.0,
) -> Any:
    """Execute one mpv JSON IPC command synchronously and return its 'data' field."""
    sock_path = str(ipc_socket_path or '').strip()
    if not sock_path or (not mpv_ipc.is_pipe_path(sock_path) and not Path(sock_path).exists()):
        raise RuntimeError('Nenhum reprodutor mpv ativo conectado via IPC.')
    sock = mpv_ipc.connect_ipc(sock_path, timeout=timeout)
    req_id = 777
    try:
        payload = json.dumps({'command': command, 'request_id': req_id}).encode('utf-8') + b'\n'
        sock.sendall(payload)
        buf = ''
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            buf += chunk.decode('utf-8', errors='replace')
            while '\n' in buf:
                line, buf = buf.split('\n', 1)
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if isinstance(msg, dict) and msg.get('request_id') == req_id:
                    err = msg.get('error')
                    if err and err != 'success':
                        raise RuntimeError(f'mpv IPC error: {err}')
                    return msg.get('data')
        raise RuntimeError('mpv IPC encerrou antes de responder ao comando.')
    finally:
        try:
            sock.close()
        except OSError:
            pass


def query_mpv_status(ipc_socket_path: str | Path) -> dict[str, Any]:
    """Read live playback properties (position, duration, pause, tracks) from mpv IPC."""
    props: dict[str, Any] = {}
    for prop in ('time-pos', 'duration', 'percent-pos', 'pause', 'sid', 'secondary-sid', 'media-title', 'track-list'):
        try:
            props[prop] = send_mpv_ipc_command(ipc_socket_path, ['get_property', prop])
        except Exception:
            props[prop] = None
    raw_tracks = props.get('track-list')
    tracks: list[Any] = raw_tracks if isinstance(raw_tracks, list) else []
    sub_tracks = [
        {
            'id': t.get('id'),
            'lang': t.get('lang'),
            'title': t.get('title'),
            'codec': t.get('codec'),
            'external': bool(t.get('external')),
            'selected': bool(t.get('selected')),
            'main_selection': t.get('main-selection'),
        }
        for t in tracks
        if isinstance(t, dict) and t.get('type') == 'sub'
    ]
    return {
        'title': props.get('media-title'),
        'position': props.get('time-pos'),
        'duration': props.get('duration'),
        'percent': props.get('percent-pos'),
        'paused': props.get('pause'),
        'sid': props.get('sid'),
        'secondary_sid': props.get('secondary-sid'),
        'subtitle_tracks': sub_tracks,
    }


def probe_mpv_ipc(ipc_socket_path: str | Path) -> dict[str, Any]:
    """Read embedded subtitle tracks, chapters, duration, and active media path via mpv IPC."""
    from ..subtitles import media_probe

    props: dict[str, Any] = {}
    for prop in ('duration', 'track-list', 'chapter-list', 'path'):
        try:
            props[prop] = send_mpv_ipc_command(ipc_socket_path, ['get_property', prop])
        except Exception:
            props[prop] = None
    parsed = media_probe.parse_mpv_ipc_probe(
        props.get('duration'),
        props.get('track-list'),
        props.get('chapter-list'),
    )
    parsed['path'] = props.get('path')
    return parsed


def copy_file_to_clipboard(
    file_path: str | Path,
    *,
    live_caller: Callable[[str, dict[str, Any]], dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    """Copy a local file onto the desktop clipboard via the live GTK app or wl-copy/xclip."""
    target = Path(file_path).expanduser()
    if not target.is_file():
        raise FileNotFoundError(f'Arquivo não encontrado: {target}')
    resolved = target.resolve()

    if live_caller is not None:
        live_res = live_caller('copy_file_to_clipboard', {'file_path': str(resolved)})
        if isinstance(live_res, dict) and live_res.get('copied'):
            return live_res
    else:
        live_res = send_control_command('copy_file_to_clipboard', {'file_path': str(resolved)}, timeout=5.0)
        if isinstance(live_res, dict) and live_res.get('ok'):
            data = live_res.get('result')
            if isinstance(data, dict) and data.get('copied'):
                return data

    uri_payload = f'{resolved.as_uri()}\r\n'.encode('utf-8')
    wl_copy = shutil.which('wl-copy')
    if os.environ.get('WAYLAND_DISPLAY') and wl_copy:
        proc = subprocess.Popen(
            [wl_copy, '--type', 'text/uri-list'],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **mpv_ipc.popen_detached_kwargs(),
        )
        assert proc.stdin is not None
        proc.stdin.write(uri_payload)
        proc.stdin.close()
        time.sleep(0.05)
        rc = proc.poll()
        if rc in (None, 0):
            return {'copied': True, 'method': 'wl-copy', 'file_path': str(resolved), 'file_name': resolved.name}

    xclip = shutil.which('xclip')
    if os.environ.get('DISPLAY') and xclip:
        proc = subprocess.Popen(
            [xclip, '-selection', 'clipboard', '-t', 'text/uri-list', '-i'],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **mpv_ipc.popen_detached_kwargs(),
        )
        assert proc.stdin is not None
        proc.stdin.write(uri_payload)
        proc.stdin.close()
        time.sleep(0.05)
        rc = proc.poll()
        if rc in (None, 0):
            return {'copied': True, 'method': 'xclip', 'file_path': str(resolved), 'file_name': resolved.name}

    raise RuntimeError(
        'Não foi possível acessar a área de transferência (abra o app Anime Nyaa ou instale wl-copy/xclip).'
    )
