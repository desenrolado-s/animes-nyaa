"""Pure-Python mpv JSON IPC helpers for monitoring direct stream playback."""

import os
import secrets
import tempfile
from typing import Any


def make_ipc_socket_path() -> str:
    """Return a compact Unix socket path safe for Linux's 108-byte sun_path limit."""
    base_dir = tempfile.gettempdir()
    token = secrets.token_hex(4)
    candidate = os.path.join(base_dir, f'nyaa-mpv-{os.getpid()}-{token}.sock')
    if len(candidate.encode('utf-8')) >= 100:
        candidate = os.path.join('/tmp', f'nyaa-mpv-{os.getpid()}-{token}.sock')
    try:
        os.unlink(candidate)
    except OSError:
        pass
    return candidate


def is_playback_started_msg(msg: dict[str, Any]) -> bool:
    """Return True when an mpv JSON IPC message indicates active playback."""
    event = msg.get('event')
    if event in ('playback-restart', 'file-loaded'):
        return True
    if event == 'property-change' and msg.get('name') in ('time-pos', 'playback-time'):
        data = msg.get('data')
        return isinstance(data, (int, float)) and not isinstance(data, bool)
    if msg.get('error') == 'success' and msg.get('request_id') in (1, 2):
        data = msg.get('data')
        return isinstance(data, (int, float)) and not isinstance(data, bool)
    return False


def extract_buffering_pct(msg: dict[str, Any]) -> int | None:
    """Extract clamped 0..100 cache-buffering-state percentage from an mpv IPC message."""
    event = msg.get('event')
    if event == 'property-change' and msg.get('name') == 'cache-buffering-state':
        data = msg.get('data')
        if isinstance(data, (int, float)) and not isinstance(data, bool):
            return max(0, min(100, int(data)))
    if msg.get('error') == 'success' and msg.get('request_id') == 4:
        data = msg.get('data')
        if isinstance(data, (int, float)) and not isinstance(data, bool):
            return max(0, min(100, int(data)))
    return None
