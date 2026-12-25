"""Pure-Python mpv JSON IPC helpers for monitoring direct stream playback."""

import os
import secrets
import tempfile
from pathlib import Path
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


def extract_progress_update(msg: dict[str, Any]) -> tuple[str, float] | None:
    """Extract a ('position'|'duration'|'percent', value) update from an mpv IPC message."""
    event = msg.get('event')
    data = msg.get('data')
    if event == 'property-change':
        name = msg.get('name')
        if isinstance(data, (int, float)) and not isinstance(data, bool):
            if name in ('time-pos', 'playback-time'):
                return 'position', max(0.0, float(data))
            if name == 'duration':
                return 'duration', max(0.0, float(data))
            if name == 'percent-pos':
                return 'percent', max(0.0, min(100.0, float(data)))
        return None
    if msg.get('error') == 'success' and isinstance(data, (int, float)) and not isinstance(data, bool):
        request_id = msg.get('request_id')
        if request_id in (1, 2):
            return 'position', max(0.0, float(data))
        if request_id == 5:
            return 'duration', max(0.0, float(data))
        if request_id == 6:
            return 'percent', max(0.0, min(100.0, float(data)))
    return None


def is_eof_reached_msg(msg: dict[str, Any]) -> bool:
    """Return True when mpv reports that playback reached end-of-file."""
    if msg.get('event') == 'property-change' and msg.get('name') == 'eof-reached':
        return msg.get('data') is True
    if msg.get('error') == 'success' and msg.get('request_id') == 7:
        return msg.get('data') is True
    return False


def extract_subtitle_update(msg: dict[str, Any]) -> tuple[str, Any] | None:
    """Extract live subtitle text/timing updates from observed mpv IPC property-change events."""
    if msg.get('event') != 'property-change':
        return None
    name = msg.get('name')
    data = msg.get('data')
    if name in ('sub-text', 'secondary-sub-text'):
        if data is None:
            return 'sub_text', ''
        if isinstance(data, str):
            return 'sub_text', data.strip()
        return None
    if name in ('sub-start', 'sub-end') and isinstance(data, (int, float)) and not isinstance(data, bool):
        key = 'sub_start' if name == 'sub-start' else 'sub_end'
        return key, max(0.0, float(data))
    return None


def parse_progress_line(line: str) -> tuple[float, float, float] | None:
    """Parse a 'PROGRESS:<pos>:<dur>:<pct>' stdout line from a torrent streamer."""
    if not line.startswith('PROGRESS:'):
        return None
    parts = line[len('PROGRESS:'):].strip().split(':')
    if len(parts) != 3:
        return None
    try:
        pos = max(0.0, float(parts[0]))
        dur = max(0.0, float(parts[1]))
        pct = max(0.0, min(100.0, float(parts[2])))
    except ValueError:
        return None
    return pos, dur, pct


def pick_ipc_overlay_tracks(track_list: list[Any], overlay_path: str | os.PathLike[str]) -> tuple[int, int] | None:
    """Pick (primary_embedded_sid, secondary_overlay_sid) from mpv's track-list when external OP/ED is primary."""
    subs = [t for t in (track_list or ()) if isinstance(t, dict) and t.get('type') == 'sub' and t.get('id') is not None]
    if not subs:
        return None
    target_str = str(overlay_path)
    target_name = Path(target_str).name

    ext_track = None
    for track in subs:
        if not track.get('external'):
            continue
        ext_fn = str(track.get('external-filename') or '')
        if ext_fn == target_str or (ext_fn and Path(ext_fn).name == target_name) or str(track.get('title') or '') == target_name:
            ext_track = track
            break
    if ext_track is None:
        ext_tracks = [t for t in subs if t.get('external')]
        if len(ext_tracks) == 1:
            ext_track = ext_tracks[0]
    if ext_track is None:
        return None

    embedded = [t for t in subs if not t.get('external')]
    if not embedded:
        return None

    # Already dual-configured with an embedded track as main-selection=0 and external as selected
    if any(t.get('selected') and int(t.get('main-selection') or 0) == 0 for t in embedded) and ext_track.get('selected'):
        return None

    best_emb = None
    for pred in (
        lambda t: bool(t.get('default')),
        lambda t: str(t.get('lang') or '').lower() in {'por', 'pt', 'pt-br', 'pob', 'pb'},
        lambda t: str(t.get('lang') or '').lower() in {'eng', 'en'},
        lambda t: not bool(t.get('image')),
    ):
        for track in embedded:
            if pred(track):
                best_emb = track
                break
        if best_emb is not None:
            break
    if best_emb is None:
        best_emb = embedded[0]
    return int(best_emb['id']), int(ext_track['id'])
