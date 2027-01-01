"""MCP tools for inspecting live GUI state and controlling mpv playback."""
from __future__ import annotations

import shutil
import subprocess
import sys
from typing import Any

from ...storage import settings
from ..sources import downloader
from ..subtitles import media_probe
from .helpers import (
    _resolve_anime_media,
    _resolve_download_file_path,
    _resolve_source,
    _summarize_anime,
)
from .live_bridge import LiveAppBridge


def get_app_state(bridge: LiveAppBridge, _args: dict[str, Any]) -> dict[str, Any]:
    ext_tools = {
        'ffmpeg': bool(media_probe.find_ffmpeg()),
        'ffprobe': bool(media_probe.find_ffprobe()),
        'songrec': bool(media_probe.find_songrec()),
    }
    recommendations: list[str] = []
    if not ext_tools['songrec']:
        recommendations.append(
            'Instale `songrec` no sistema para identificação automática de músicas de Opening/Ending.'
        )
    live_state = bridge.call_live('get_state', {})
    if live_state is None:
        res: dict[str, Any] = {
            'gui_running': False,
            'mcp_http_enabled': settings.mcp_http_enabled(),
            'mcp_http_port': settings.mcp_http_port(),
            'external_tools': ext_tools,
        }
        if recommendations:
            res['recommendations'] = recommendations
        return res
    res = {'gui_running': True, 'external_tools': ext_tools, **live_state}
    if recommendations:
        res['recommendations'] = recommendations
    return res


def open_anime_in_app(bridge: LiveAppBridge, args: dict[str, Any]) -> dict[str, Any]:
    media = _resolve_anime_media(anime_id=args.get('anime_id'), query=args.get('query'))
    if media is None:
        raise ValueError('Informe um anime_id válido ou query que corresponda a um anime.')
    live_res = bridge.call_live('open_anime', {
        'media': media,
        'tab': args.get('tab'),
        'episode_number': args.get('episode_number'),
    })
    if live_res is None:
        raise RuntimeError('A janela gráfica do Anime Nyaa não está aberta no momento.')
    return {'opened': _summarize_anime(media), **live_res}


def play_episode(bridge: LiveAppBridge, args: dict[str, Any]) -> dict[str, Any]:
    raw_file_path = args.get('file_path')
    safe_file_path = str(_resolve_download_file_path(raw_file_path)) if raw_file_path else None
    is_remote_or_torrent = bool(args.get('magnet') or (args.get('stream_url') and not safe_file_path))
    play_params = {
        'file_path': safe_file_path,
        'stream_url': args.get('stream_url'),
        'magnet': args.get('magnet'),
        'file_index': args.get('file_index'),
        'file_name': args.get('file_name'),
        'episode_number': args.get('episode_number'),
        'anime_id': args.get('anime_id'),
        'anime_title': args.get('anime_title'),
        'subtitle_sid': args.get('subtitle_sid'),
        'use_local': bool(args.get('use_local', True)),
        'close_existing': bool(args.get('close_existing', False)),
    }
    live_res = bridge.call_live('play_episode', play_params)
    if live_res is not None:
        return {
            'launched_in': 'gui_app',
            **live_res,
            'startup_hint': (
                'Streams de torrent / Internet Archive normalmente levam 10–60s para conectar peers/buffer antes de o mpv abrir o IPC. '
                'Se `player_control` ou `get_app_state` indicar `phase="loading"` / `ipc_ready=false`, NÃO é erro — aguarde ou passe `wait_seconds` ao `player_control`.'
                if is_remote_or_torrent
                else 'Arquivo local iniciando no mpv (1–3s para IPC ficar pronto).'
            ),
        }

    # Headless fallback when GUI app is not open (local file or direct stream_url)
    _local_path, direct_url, src = _resolve_source(
        file_path=args.get('file_path'),
        stream_url=args.get('stream_url'),
        magnet=args.get('magnet'),
        file_index=args.get('file_index'),
        file_name=args.get('file_name'),
    )
    if src is None:
        raise RuntimeError(
            'Abra o app Anime Nyaa para reproduzir streams de torrent ou informe file_path / stream_url.'
        )
    mpv = shutil.which('mpv')
    if not mpv:
        raise RuntimeError('mpv não encontrado no sistema.')
    cmd = [mpv, '--quiet', '--loop=no']
    # Omit --ontop on Windows so Alt+Tab actually brings other windows in front of mpv.
    if sys.platform != 'win32':
        cmd.append('--ontop')
    sub = downloader.find_custom_subtitle(
        magnet=args.get('magnet'),
        file_index=args.get('file_index'),
        file_name=args.get('file_name'),
        stream_url=direct_url,
    )
    sid = args.get('subtitle_sid')
    if sub and downloader.is_segment_custom_subtitle(sub):
        if sid is None:
            rec = downloader.find_custom_subtitle_record(
                magnet=args.get('magnet'),
                file_index=args.get('file_index'),
                file_name=args.get('file_name'),
                stream_url=direct_url,
            )
            sid = (rec[1].get('subtitle_sid') if rec else None) or media_probe.pick_default_subtitle_sid(
                media_probe.probe_media(src).get('subtitle_tracks')
            )
        if sid:
            cmd.extend([
                f'--sid={int(sid)}',
                f'--sub-file={sub}',
                '--secondary-sid=auto',
                '--secondary-sub-pos=100',
                '--secondary-sub-ass-override=no',
            ])
        else:
            cmd.append(f'--sub-file={sub}')
    elif sub:
        cmd.append(f'--sub-file={sub}')
    elif sid:
        cmd.append(f'--sid={int(sid)}')
    cmd.append(str(src))
    from ..playback.mpv_ipc import popen_detached_kwargs

    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **popen_detached_kwargs(),
    )
    return {'launched_in': 'headless_mpv', 'pid': proc.pid, 'source': str(src)}


def player_control(bridge: LiveAppBridge, args: dict[str, Any]) -> dict[str, Any]:
    action = str(args.get('action') or 'get_status').strip()
    wait_seconds = args.get('wait_seconds')
    rpc_timeout = 10.0
    if wait_seconds is not None:
        try:
            rpc_timeout = max(10.0, min(35.0, float(wait_seconds) + 5.0))
        except (TypeError, ValueError):
            pass
    live_res = bridge.call_live(
        'player_control',
        {
            'action': action,
            'value': args.get('value'),
            'session_id': args.get('session_id'),
            'wait_seconds': wait_seconds,
        },
        timeout=rpc_timeout,
    )
    if live_res is None:
        raise RuntimeError(
            'A janela do Anime Nyaa não está aberta ou nenhum mpv ativo foi iniciado por ela.'
        )
    return live_res
