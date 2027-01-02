"""Pure-Python Discord Rich Presence IPC client (Linux Unix domain sockets)."""
from __future__ import annotations

import json
import os
import socket
import stat
import struct
import sys
import threading
import time
import uuid
from collections.abc import Callable
from typing import Any

from ..storage import settings
from .playback.mpv_ipc import connect_ipc

DEFAULT_DISCORD_CLIENT_ID = '1587525663991267424'

OP_HANDSHAKE = 0
OP_FRAME = 1
OP_CLOSE = 2
OP_PING = 3
OP_PONG = 4

ACTIVITY_TYPE_WATCHING = 3
STATUS_DISPLAY_TYPE_DETAILS = 2
MAX_IPC_FRAME_BYTES = 1_048_576
_MIN_FIELD_LEN = 2
_MAX_FIELD_LEN = 128


def resolve_client_id(explicit: str | None = None) -> str:
    """Resolve the Discord Application ID from explicit arg, env var, settings, or default."""
    for candidate in (
        explicit,
        os.environ.get('ANIME_NYAA_DISCORD_CLIENT_ID'),
        settings.discord_client_id(),
        DEFAULT_DISCORD_CLIENT_ID,
    ):
        cleaned = str(candidate or '').strip()
        if cleaned:
            return cleaned
    return ''


def _is_unix_socket(path: str) -> bool:
    try:
        return stat.S_ISSOCK(os.stat(path).st_mode)
    except OSError:
        return False


def discover_ipc_socket_paths() -> list[str]:
    """Return existing Discord IPC endpoint paths (Unix sockets on Linux, named pipes on Windows)."""
    if sys.platform == 'win32':
        return [rf'\\.\pipe\discord-ipc-{idx}' for idx in range(10)]
    runtime_dirs: list[str] = []
    xdg_runtime = os.environ.get('XDG_RUNTIME_DIR')
    if xdg_runtime:
        runtime_dirs.append(xdg_runtime)
    try:
        uid_runtime = f'/run/user/{os.getuid()}'
        if uid_runtime not in runtime_dirs:
            runtime_dirs.append(uid_runtime)
    except AttributeError:
        pass

    base_dirs: list[str] = []
    for rt in runtime_dirs:
        base_dirs.extend([
            rt,
            os.path.join(rt, 'app', 'com.discordapp.Discord'),
            os.path.join(rt, 'snap.discord'),
            os.path.join(rt, '.flatpak', 'com.discordapp.Discord', 'xdg-run'),
        ])
    for tmp in (os.environ.get('TMPDIR'), '/tmp', '/var/tmp'):
        if tmp and tmp not in base_dirs:
            base_dirs.append(tmp)

    found: list[str] = []
    seen: set[str] = set()
    for base in base_dirs:
        if not base or not os.path.isdir(base):
            continue
        for idx in range(10):
            candidate = os.path.join(base, f'discord-ipc-{idx}')
            if candidate in seen:
                continue
            seen.add(candidate)
            if _is_unix_socket(candidate):
                found.append(candidate)
    return found


def encode_frame(opcode: int, payload: dict[str, Any]) -> bytes:
    """Encode a Discord IPC binary frame (<II little-endian header + UTF-8 JSON body)."""
    body = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return struct.pack('<II', int(opcode), len(body)) + body


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining > 0:
        chunk = sock.recv(remaining)
        if not chunk:
            raise EOFError('Discord IPC socket closed unexpectedly')
        chunks.append(chunk)
        remaining -= len(chunk)
    return b''.join(chunks)


def recv_frame(sock: socket.socket) -> tuple[int, dict[str, Any]]:
    """Read and decode a single Discord IPC frame."""
    header = _recv_exact(sock, 8)
    opcode, length = struct.unpack('<II', header)
    if length > MAX_IPC_FRAME_BYTES:
        raise ValueError(f'Discord IPC frame too large: {length} bytes')
    body = _recv_exact(sock, length) if length else b'{}'
    data = json.loads(body.decode('utf-8', errors='replace'))
    return opcode, data if isinstance(data, dict) else {}


def format_duration_clock(seconds: float | None) -> str:
    """Format seconds as MM:SS or H:MM:SS for presence text."""
    total = max(0, int(seconds or 0))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f'{hours}:{minutes:02d}:{secs:02d}'
    return f'{minutes:02d}:{secs:02d}'


def _clamp_discord_text(text: str, *, max_len: int = _MAX_FIELD_LEN) -> str:
    cleaned = ' '.join(str(text or '').split()).strip()
    if not cleaned:
        return ''
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 1].rstrip() + '…'
    if len(cleaned) < _MIN_FIELD_LEN:
        cleaned = cleaned.ljust(_MIN_FIELD_LEN)
    return cleaned


def build_activity_payload(
    *,
    anime_title: str | None = None,
    fallback_title: str | None = None,
    episode_number: int | None = None,
    total_episodes: int | None = None,
    episode_title: str | None = None,
    position: float | None = None,
    duration: float | None = None,
    paused: bool = False,
    buffering: bool = False,
    phase: str = 'playing',
    cover_url: str | None = None,
    episode_cover_url: str | None = None,
    use_episode_cover: bool = False,
    site_url: str | None = None,
    show_anilist_button: bool = True,
    language: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Build a Discord Rich Presence activity dict (type 3 = Watching)."""
    lang = language if language in ('en', 'pt') else settings.language()
    is_pt = lang == 'pt'

    title_raw = str(anime_title or '').strip() or str(fallback_title or '').strip() or 'Anime Nyaa'
    details = _clamp_discord_text(title_raw)

    ep_num = int(episode_number) if isinstance(episode_number, int) and episode_number > 0 else None
    total_eps = int(total_episodes) if isinstance(total_episodes, int) and total_episodes > 0 else None
    ep_title = str(episode_title or '').strip()

    if ep_num is not None:
        if total_eps is not None and total_eps >= ep_num:
            ep_short = f'Ep. {ep_num}/{total_eps}'
            ep_long = f'Episódio {ep_num} de {total_eps}' if is_pt else f'Episode {ep_num} of {total_eps}'
        else:
            ep_short = f'Ep. {ep_num}'
            ep_long = f'Episódio {ep_num}' if is_pt else f'Episode {ep_num}'
    else:
        ep_short = ''
        ep_long = ''

    pos_val = max(0.0, float(position)) if isinstance(position, (int, float)) and not isinstance(position, bool) else None
    dur_val = max(0.0, float(duration)) if isinstance(duration, (int, float)) and not isinstance(duration, bool) else None
    is_loading = phase == 'loading' or buffering

    if paused:
        paused_word = 'Pausado' if is_pt else 'Paused'
        if dur_val and dur_val > 0 and pos_val is not None:
            time_part = f' ({format_duration_clock(pos_val)} / {format_duration_clock(dur_val)})'
        elif pos_val is not None and pos_val > 0:
            time_part = f' ({format_duration_clock(pos_val)})'
        else:
            time_part = ''
        if ep_short:
            state_raw = f'{paused_word} • {ep_short}{time_part}'
        else:
            state_raw = f'{paused_word}{time_part}'
    elif is_loading:
        loading_word = 'Carregando' if is_pt else 'Loading'
        if ep_long:
            state_raw = f'{loading_word} • {ep_long}'
        else:
            state_raw = 'Carregando no mpv…' if is_pt else 'Loading in mpv…'
    else:
        if ep_short and ep_title:
            state_raw = f'{ep_short} — {ep_title}'
        elif ep_long:
            state_raw = ep_long
        else:
            state_raw = 'Assistindo no mpv' if is_pt else 'Watching in mpv'

    activity: dict[str, Any] = {
        'type': ACTIVITY_TYPE_WATCHING,
        'status_display_type': STATUS_DISPLAY_TYPE_DETAILS,
        'details': details,
        'state': _clamp_discord_text(state_raw),
    }

    if not paused and not is_loading and phase == 'playing':
        now_ts = float(now) if now is not None else time.time()
        if dur_val and dur_val > 0:
            clamped_pos = max(0.0, min(pos_val or 0.0, dur_val))
            start_ts = round(now_ts - clamped_pos)
            end_ts = round(now_ts + (dur_val - clamped_pos))
            if end_ts > start_ts:
                activity['timestamps'] = {'start': start_ts, 'end': end_ts}
        elif pos_val is not None:
            activity['timestamps'] = {'start': round(now_ts - pos_val)}

    ep_cover = str(episode_cover_url or '').strip() if use_episode_cover else ''
    anime_cover = str(cover_url or '').strip()
    cover = ep_cover if ep_cover.startswith(('http://', 'https://')) else anime_cover
    if cover.startswith(('http://', 'https://')):
        activity['assets'] = {
            'large_image': cover,
            'large_text': details,
        }

    url = str(site_url or '').strip() if show_anilist_button else ''
    if url.startswith(('http://', 'https://')):
        btn_label = 'Ver no AniList' if is_pt else 'View on AniList'
        activity['buttons'] = [{'label': btn_label, 'url': url}]

    return activity


class DiscordRpcClient:
    """Thread-safe local IPC client for Discord Rich Presence."""

    def __init__(
        self,
        client_id: str | None = None,
        *,
        socket_discovery: Callable[[], list[str]] | None = None,
        timeout: float = 2.0,
    ) -> None:
        self._explicit_client_id = client_id
        self._socket_discovery = socket_discovery or discover_ipc_socket_paths
        self._timeout = float(timeout)
        self._lock = threading.RLock()
        self._sock: socket.socket | None = None
        self._connected_client_id: str | None = None

    @property
    def connected(self) -> bool:
        with self._lock:
            return self._sock is not None

    def _effective_client_id(self) -> str:
        return resolve_client_id(self._explicit_client_id)

    def _close_locked(self, *, send_close: bool = False) -> None:
        sock = self._sock
        self._sock = None
        self._connected_client_id = None
        if sock is None:
            return
        if send_close:
            try:
                sock.sendall(encode_frame(OP_CLOSE, {}))
            except OSError:
                pass
        try:
            sock.close()
        except OSError:
            pass

    def _read_reply_locked(self, sock: socket.socket) -> dict[str, Any]:
        for _ in range(4):
            opcode, data = recv_frame(sock)
            if opcode == OP_PING:
                sock.sendall(encode_frame(OP_PONG, data))
                continue
            if opcode == OP_CLOSE:
                raise ConnectionResetError('Discord IPC closed connection')
            return data
        return {}

    def connect(self) -> bool:
        """Connect and handshake with the local Discord IPC socket."""
        with self._lock:
            client_id = self._effective_client_id()
            if not client_id:
                self._close_locked()
                return False
            if self._sock is not None and self._connected_client_id == client_id:
                return True
            if self._sock is not None:
                self._close_locked(send_close=True)

            for path in self._socket_discovery():
                try:
                    sock = connect_ipc(path, timeout=self._timeout)
                    sock.sendall(encode_frame(OP_HANDSHAKE, {'v': 1, 'client_id': client_id}))
                    reply = self._read_reply_locked(sock)
                    if reply.get('evt') == 'ERROR':
                        sock.close()
                        continue
                    self._sock = sock
                    self._connected_client_id = client_id
                    return True
                except (OSError, ValueError, EOFError):
                    try:
                        if 'sock' in locals() and sock is not None:
                            sock.close()
                    except OSError:
                        pass
            return False

    def set_activity(self, activity: dict[str, Any] | None) -> bool:
        """Send SET_ACTIVITY (or clear when activity is None). Never raises on IPC failure."""
        with self._lock:
            if not self.connect():
                return False
            sock = self._sock
            if sock is None:
                return False
            payload = {
                'cmd': 'SET_ACTIVITY',
                'args': {
                    'pid': os.getpid(),
                    'activity': activity,
                },
                'nonce': uuid.uuid4().hex,
            }
            try:
                sock.sendall(encode_frame(OP_FRAME, payload))
                reply = self._read_reply_locked(sock)
                return reply.get('evt') != 'ERROR'
            except (OSError, ValueError, EOFError):
                self._close_locked()
                return False

    def clear_activity(self) -> bool:
        """Clear any active presence if currently connected."""
        with self._lock:
            if self._sock is None:
                return True
            return self.set_activity(None)

    def close(self) -> None:
        """Clear presence (best-effort) and close the IPC connection."""
        with self._lock:
            if self._sock is not None:
                try:
                    self.set_activity(None)
                except OSError:
                    pass
                self._close_locked(send_close=True)
