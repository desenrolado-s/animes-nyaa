"""Bridge between the MCP server and the live GUI app / mpv IPC sessions."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..playback import app_control
from ..sources import torrent
from .helpers import (
    _is_loopback_http_reachable,
    _is_loopback_http_url,
    _magnet_identity,
    _resolve_source,
)

LiveHandler = Callable[[str, dict[str, Any]], dict[str, Any]]


class LiveAppBridge:
    """Encapsulates live control calls, player matching, and source resolution."""

    def __init__(self, live_handler: LiveHandler | None = None) -> None:
        self._live_handler = live_handler

    def call_live(
        self,
        action: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float = 10.0,
    ) -> dict[str, Any] | None:
        if self._live_handler is not None:
            return self._live_handler(action, params or {})
        res = app_control.send_control_command(action, params or {}, timeout=timeout)
        if res is None:
            return None
        if not res.get('ok'):
            raise RuntimeError(res.get('error') or f'Live app error for action: {action}')
        raw_result = res.get('result')
        return raw_result if isinstance(raw_result, dict) else {}

    def find_matching_live_player(self, args: dict[str, Any]) -> dict[str, Any] | None:
        try:
            live_state = self.call_live('get_state', {}, timeout=2.0)
        except Exception:
            return None
        if not isinstance(live_state, dict):
            return None
        raw_players = live_state.get('players')
        if isinstance(raw_players, list):
            players = [p for p in raw_players if isinstance(p, dict)]
        elif isinstance(live_state.get('playback'), dict):
            players = [live_state['playback']]
        else:
            players = []
        if not players:
            return None

        req_sid = args.get('session_id')
        if req_sid is not None:
            try:
                target_sid = int(req_sid)
            except (TypeError, ValueError):
                return None
            return next((p for p in players if p.get('session_id') == target_sid), None)

        req_stream = str(args.get('stream_url') or '').strip()
        req_mag_id = _magnet_identity(args.get('magnet'))
        req_idx = args.get('file_index')
        req_name = str(args.get('file_name') or '').strip()
        req_path = str(args.get('file_path') or '').strip()
        req_basename = req_name or (Path(req_path).name if req_path else '')

        # Prefer a live, IPC-ready, currently focused session when matching ambiguous arguments.
        ordered = sorted(
            players,
            key=lambda p: (
                bool(p.get('process_alive', True)),
                bool(p.get('ipc_ready')),
                bool(p.get('is_current')),
            ),
            reverse=True,
        )
        for p in ordered:
            if not p.get('process_alive', True):
                continue
            p_stream = str(p.get('stream_url') or '').strip()
            p_proxy = str(p.get('proxy_stream_url') or '').strip()
            if req_stream and req_stream in {p_stream, p_proxy}:
                return p
            p_mag_id = _magnet_identity(p.get('magnet'))
            if req_mag_id and p_mag_id == req_mag_id:
                p_idx = p.get('file_index')
                p_name = str(p.get('file_name') or '').strip()
                if req_idx is not None and p_idx is not None:
                    if int(req_idx) == int(p_idx):
                        return p
                    continue
                if req_basename and p_name:
                    if req_basename == p_name or Path(req_basename).name == Path(p_name).name:
                        return p
                    continue
                return p
            if req_basename and not req_mag_id and not req_stream:
                p_name = str(p.get('file_name') or '').strip()
                if p_name and Path(req_basename).name == Path(p_name).name:
                    return p
        return None

    def usable_live_proxy_url(self, live_player: dict[str, Any] | None) -> str | None:
        if not live_player or not live_player.get('process_alive', True):
            return None
        candidate = str(live_player.get('proxy_stream_url') or '').strip()
        if not _is_loopback_http_url(candidate):
            return None
        if self._live_handler is None and not _is_loopback_http_reachable(candidate):
            return None
        return candidate

    def probe_live_player_ipc(
        self,
        live_player: dict[str, Any] | None,
    ) -> tuple[dict[str, Any], str | None] | None:
        if not live_player or not live_player.get('ipc_ready'):
            return None
        ipc_sock = str(live_player.get('ipc_socket') or '').strip()
        if not ipc_sock:
            return None
        if self._live_handler is None and not Path(ipc_sock).exists():
            return None
        try:
            mpv_probe = app_control.probe_mpv_ipc(ipc_sock)
        except Exception:
            return None
        if not isinstance(mpv_probe, dict):
            return None
        if not (
            mpv_probe.get('duration', 0) > 0
            or mpv_probe.get('chapters')
            or mpv_probe.get('subtitle_tracks')
        ):
            return None
        mpv_path = str(mpv_probe.get('path') or '').strip() or None
        normalized = {
            'duration': mpv_probe.get('duration', 0.0),
            'subtitle_tracks': mpv_probe.get('subtitle_tracks') or [],
            'chapters': mpv_probe.get('chapters') or [],
            'op_chapter': mpv_probe.get('op_chapter'),
            'ed_chapter': mpv_probe.get('ed_chapter'),
        }
        return normalized, mpv_path

    def source_cache_key(
        self,
        args: dict[str, Any],
        live_player: dict[str, Any] | None = None,
    ) -> tuple[Any, ...]:
        raw_fp = args.get('file_path')
        if raw_fp:
            return ('file', str(Path(str(raw_fp)).expanduser()))
        eff_stream = str(
            args.get('stream_url') or (live_player.get('stream_url') if live_player else '') or ''
        ).strip()
        if eff_stream:
            return ('url', eff_stream)
        eff_mag = _magnet_identity(
            args.get('magnet') or (live_player.get('magnet') if live_player else None)
        )
        eff_idx = (
            args.get('file_index')
            if args.get('file_index') is not None
            else (live_player.get('file_index') if live_player else None)
        )
        eff_name = str(
            args.get('file_name') or (live_player.get('file_name') if live_player else '') or ''
        ).strip()
        if eff_mag:
            return (
                'magnet',
                eff_mag,
                int(eff_idx) if eff_idx is not None else None,
                eff_name if eff_idx is None else '',
            )
        if eff_name:
            return ('name', eff_name)
        if args.get('session_id') is not None:
            return ('session', str(args.get('session_id')))
        return ('anon', id(args))

    def resolve_episode_source(
        self,
        args: dict[str, Any],
        *,
        allow_torrent_stream: bool,
    ) -> tuple[Path | None, str | None, str | Path | None, dict[str, Any] | None]:
        live_player = self.find_matching_live_player(args)
        eff_file_path = args.get('file_path')
        eff_stream_url = args.get('stream_url') or (live_player.get('stream_url') if live_player else None)
        eff_magnet = args.get('magnet') or (live_player.get('magnet') if live_player else None)
        eff_file_index = (
            args.get('file_index')
            if args.get('file_index') is not None
            else (live_player.get('file_index') if live_player else None)
        )
        eff_file_name = args.get('file_name') or (live_player.get('file_name') if live_player else None)

        local_path, direct_url, effective = _resolve_source(
            file_path=eff_file_path,
            stream_url=eff_stream_url,
            magnet=eff_magnet,
            file_index=eff_file_index,
            file_name=eff_file_name,
            allow_torrent_stream=False,
        )
        # Reuse an active mpv proxy URL to avoid spawning a competing torrent peer swarm.
        if effective is None and allow_torrent_stream:
            live_proxy = self.usable_live_proxy_url(live_player)
            if live_proxy:
                effective = live_proxy
            elif eff_magnet:
                effective = torrent.acquire_torrent_stream_url(
                    eff_magnet,
                    int(eff_file_index) if eff_file_index is not None else None,
                )
        return local_path, direct_url, effective, live_player
