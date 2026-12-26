"""MCP tools for downloads, My List library, watch progress, and history."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ...storage import history, library, settings, watch_progress
from ..metadata import anilist
from ..sources import downloader
from .helpers import (
    _BTIH_RE,
    _infer_source_type,
    _resolve_anime_media,
    _summarize_anime,
    _with_source_fields,
)
from .live_bridge import LiveAppBridge


def download_episode(bridge: LiveAppBridge, args: dict[str, Any]) -> dict[str, Any]:
    magnet = args.get('magnet')
    file_index = int(args['file_index']) if args.get('file_index') is not None else None
    file_name = str(args.get('file_name') or '').strip()
    stream_url = str(args.get('stream_url') or '').strip() or None
    if not file_name:
        raise ValueError('Informe file_name para salvar o episódio.')

    existing = downloader.find_existing_download(
        magnet=magnet,
        file_index=file_index,
        file_name=file_name,
        stream_url=stream_url,
    )
    if existing is not None:
        return {'status': 'already_downloaded', 'path': str(existing)}

    anime_title = str(args.get('anime_title') or '').strip()
    if not anime_title and args.get('anime_id') is not None:
        media = _resolve_anime_media(anime_id=args.get('anime_id'))
        if media:
            anime_title = anilist.display_title(media)
    anime_title = anime_title or 'Anime'

    if args.get('background', True):
        live_res = bridge.call_live('start_download', {
            'magnet': magnet,
            'file_index': file_index,
            'file_name': file_name,
            'stream_url': stream_url,
            'anime_title': anime_title,
            'anime_id': args.get('anime_id'),
            'episode_number': args.get('episode_number'),
        })
        if live_res is not None:
            return live_res

    dl_hash = downloader.episode_download_hash(
        magnet=magnet, file_index=file_index, file_name=file_name, stream_url=stream_url,
    )
    dest_path = downloader.build_download_path(anime_title, file_name, dl_hash, fallback_title=anime_title)
    if stream_url:
        final_path = downloader.download_http_file(stream_url, dest_path)
    elif magnet:
        final_path = downloader.download_torrent_file(magnet, file_index, dest_path)
    else:
        raise ValueError('Informe stream_url ou magnet para baixar o episódio.')
    downloader.register_download(
        final_path,
        magnet=magnet,
        file_index=file_index,
        file_name=file_name,
        stream_url=stream_url,
        anime_id=args.get('anime_id'),
        episode_number=args.get('episode_number'),
        source_type='archive' if stream_url else 'torrent',
    )
    bridge.call_live('refresh_ui', {})
    return {'status': 'completed', 'path': str(final_path)}


def list_downloads(bridge: LiveAppBridge, args: dict[str, Any]) -> dict[str, Any]:
    include_magnet = bool(args.get('include_magnet', False))
    live_state = bridge.call_live('get_state', {})
    index_path = downloader.downloads_index_path()

    def _compact_download(entry: dict[str, Any]) -> dict[str, Any]:
        out = dict(entry)
        raw_mag = str(out.get('magnet') or '').strip()
        match = _BTIH_RE.search(raw_mag) if raw_mag else None
        if match:
            out['info_hash'] = match.group(1).lower()
        out['source_type'] = _infer_source_type(
            out.get('magnet'),
            stream_url=out.get('stream_url'),
            explicit=out.get('source_type'),
        )
        if not include_magnet and raw_mag.startswith('magnet:'):
            out.pop('magnet', None)
        return out

    saved: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    if index_path.is_file():
        try:
            raw = json.loads(index_path.read_text(encoding='utf-8'))
            if isinstance(raw, dict):
                for entry in raw.values():
                    if isinstance(entry, dict) and entry.get('path') and entry['path'] not in seen_paths:
                        if Path(entry['path']).is_file():
                            seen_paths.add(entry['path'])
                            saved.append(_compact_download(entry))
        except (OSError, json.JSONDecodeError):
            pass
    active = [
        _compact_download(a) if isinstance(a, dict) else a
        for a in (live_state or {}).get('active_downloads', [])
    ]
    return {
        'downloads_directory': str(settings.downloads_directory()),
        'active_downloads': active,
        'saved_downloads': saved,
    }


def get_library_list(args: dict[str, Any]) -> dict[str, Any]:
    include_titles = bool(args.get('include_titles', False))
    items = library.load()['anime']
    return {
        'count': len(items),
        'anime': [
            _summarize_anime(m, include_titles=include_titles)
            for m in items
            if isinstance(m, dict)
        ],
    }


def set_library_anime(bridge: LiveAppBridge, args: dict[str, Any]) -> dict[str, Any]:
    media = _resolve_anime_media(anime_id=args.get('anime_id'), query=args.get('query'))
    if media is None:
        raise ValueError('Anime não encontrado no AniList.')
    desired = bool(args.get('in_list', True))
    already = library.contains_anime(media)
    if desired and not already:
        library.toggle_anime(media)
    elif not desired and already:
        library.remove_anime(media)
    bridge.call_live('refresh_ui', {})
    return {'anime': _summarize_anime(media), 'in_list': library.contains_anime(media)}


def get_watch_progress(args: dict[str, Any]) -> dict[str, Any]:
    anime_id = args.get('anime_id')
    episode_number = args.get('episode_number')
    magnet = args.get('magnet')
    file_index = args.get('file_index')
    stream_url = args.get('stream_url')
    watched = sorted(watch_progress.watched_episodes(int(anime_id))) if anime_id is not None else []
    resume = watch_progress.get_resume_position(
        anime_id=anime_id,
        episode_number=episode_number,
        magnet=magnet,
        file_index=file_index,
        stream_url=stream_url,
    )
    # When no episode-specific key is given, fall back to latest resume entry or recent history.
    if resume is None and anime_id is not None and not any((episode_number is not None, magnet, stream_url)):
        target_id = int(anime_id)
        resume = watch_progress.get_latest_resume_position(target_id)
        if resume is None:
            for item in history.load():
                if not isinstance(item, dict) or item.get('anilist_id') != target_id:
                    continue
                raw_pos = item.get('position_seconds')
                if raw_pos is None:
                    continue
                try:
                    pos = float(raw_pos)
                    dur = float(item.get('duration_seconds') or 0.0)
                except (TypeError, ValueError):
                    continue
                if pos >= watch_progress.MIN_RESUME_SECONDS and not watch_progress.is_near_end(pos, dur):
                    resume = {
                        'episode_number': item.get('episode_number'),
                        'position': pos,
                        'duration': dur,
                        'percent': round(pos / dur * 100.0, 2) if dur > 0 else 0.0,
                        'updated_at': str(item.get('watched_at') or ''),
                    }
                    break
    return {
        'anime_id': anime_id,
        'watched_episodes': watched,
        'resume_position': resume,
    }


def set_episode_watched(bridge: LiveAppBridge, args: dict[str, Any]) -> dict[str, Any]:
    anime_id = args.get('anime_id')
    nums = args.get('episode_numbers')
    if anime_id is None or not isinstance(nums, list) or not nums:
        raise ValueError('Informe anime_id e episode_numbers (lista de inteiros).')
    watched = bool(args.get('watched', True))
    watch_progress.set_watched(int(anime_id), [int(n) for n in nums], watched)
    bridge.call_live('refresh_ui', {})
    return {
        'anime_id': int(anime_id),
        'watched_episodes': sorted(watch_progress.watched_episodes(int(anime_id))),
    }


def get_history(args: dict[str, Any]) -> dict[str, Any]:
    limit = max(1, min(100, int(args.get('limit') or 30)))
    rows = history.load()
    enriched = [_with_source_fields(row) if isinstance(row, dict) else row for row in rows[:limit]]
    return {'total': len(rows), 'history': enriched}
