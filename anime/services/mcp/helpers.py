"""Shared MCP helper utilities for anime resolution, source typing, and path safety."""
from __future__ import annotations

import re
import socket
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ...storage import library, settings
from ..metadata import anilist
from ..sources import archive, downloader, torrent
from ..sources.models import BatchItem

_BTIH_RE = re.compile(r'xt=urn:btih:([A-Za-z0-9]{32,40})', re.IGNORECASE)


def _summarize_anime(media: dict[str, Any], *, include_titles: bool = True) -> dict[str, Any]:
    raw_titles = media.get('title')
    titles: dict[str, Any] = raw_titles if isinstance(raw_titles, dict) else {}
    ep_titles, _covers = anilist.streaming_episodes_metadata(media)
    summary: dict[str, Any] = {
        'id': media.get('id'),
        'idMal': media.get('idMal'),
        'display_title': anilist.display_title(media),
        'format': media.get('format'),
        'status': media.get('status'),
        'seasonYear': media.get('seasonYear'),
        'episodes': anilist.episode_count(media),
        'averageScore': media.get('averageScore'),
        'siteUrl': media.get('siteUrl'),
        'known_episode_titles_count': len(ep_titles),
    }
    if include_titles:
        summary['title'] = {
            'english': titles.get('english'),
            'romaji': titles.get('romaji'),
            'native': titles.get('native'),
        }
    return summary


def _resolve_anime_media(anime_id: Any = None, query: str | None = None) -> dict[str, Any] | None:
    if anime_id is not None:
        try:
            target_id = int(anime_id)
        except (TypeError, ValueError) as exc:
            raise ValueError(f'anime_id inválido: {anime_id}') from exc
        for saved in library.load()['anime']:
            if isinstance(saved, dict) and saved.get('id') == target_id:
                return saved
        found = anilist.media_by_id(target_id)
        if found:
            return found
    q = str(query or '').strip()
    if q:
        results, _ = anilist.search(q, page=1)
        if results:
            return results[0]
    return None


def _magnet_identity(raw: str | None) -> str:
    # Normalize magnet links by BTIH hash so tracker differences still match the same torrent.
    text = str(raw or '').strip()
    if not text:
        return ''
    match = _BTIH_RE.search(text)
    return match.group(1).lower() if match else text.lower()


def _is_loopback_http_url(url: str | None) -> bool:
    raw = str(url or '').strip()
    if not raw:
        return False
    parsed = urlparse(raw)
    if parsed.scheme.lower() != 'http':
        return False
    return (parsed.hostname or '').lower() in {'127.0.0.1', 'localhost', '::1'} and bool(parsed.port)


def _is_loopback_http_reachable(url: str | None) -> bool:
    raw = str(url or '').strip()
    if not _is_loopback_http_url(raw):
        return False
    parsed = urlparse(raw)
    try:
        with socket.create_connection((parsed.hostname, int(parsed.port)), timeout=0.25):
            return True
    except OSError:
        return False


def _infer_source_type(raw_magnet: Any, *, stream_url: Any = None, explicit: Any = None) -> str:
    if explicit in {'archive', 'torrent', 'local', 'http'}:
        return str(explicit)
    s_url = str(stream_url or '').strip()
    if s_url.startswith(('http://', 'https://')):
        return 'archive' if archive.parse_url(s_url) else 'http'
    mag = str(raw_magnet or '').strip()
    if mag.startswith('magnet:'):
        return 'torrent'
    if mag.startswith(('http://', 'https://')):
        return 'archive' if archive.parse_url(mag) else 'http'
    return 'torrent' if mag else 'unknown'


def _with_source_fields(
    entry: BatchItem | Mapping[str, Any],
    *,
    explicit_source_type: Any = None,
) -> dict[str, Any]:
    out = entry.to_dict() if isinstance(entry, BatchItem) else dict(entry)
    s_type = _infer_source_type(
        out.get('magnet'),
        stream_url=out.get('stream_url'),
        explicit=explicit_source_type if explicit_source_type is not None else out.get('source_type'),
    )
    out['source_type'] = s_type
    out['source_url'] = str(out.get('stream_url') or out.get('magnet') or '').strip() or None
    return out


def _resolve_download_file_path(file_path: str | Path) -> Path:
    """Resolve a file_path and enforce that it stays inside the configured downloads directory."""
    downloads_root = settings.downloads_directory().expanduser().resolve()
    raw = Path(str(file_path)).expanduser()
    candidate = raw.resolve() if raw.is_absolute() else (downloads_root / raw).resolve()
    try:
        candidate.relative_to(downloads_root)
    except ValueError as exc:
        raise ValueError(
            f'Acesso negado: file_path deve estar dentro da pasta de downloads ({downloads_root}).'
        ) from exc
    return candidate


def _resolve_source(
    *,
    file_path: str | None = None,
    stream_url: str | None = None,
    magnet: str | None = None,
    file_index: int | None = None,
    file_name: str | None = None,
    allow_torrent_stream: bool = False,
) -> tuple[Path | None, str | None, str | Path | None]:
    """Return (local_path, direct_url, effective_source) for an episode."""
    local_path: Path | None = None
    if file_path:
        candidate = _resolve_download_file_path(file_path)
        if not candidate.is_file():
            raise FileNotFoundError(f'Arquivo não encontrado: {candidate}')
        local_path = candidate
    else:
        local_path = downloader.find_existing_download(
            magnet=magnet,
            file_index=file_index,
            file_name=file_name,
            stream_url=stream_url,
        )
    direct_url = str(stream_url).strip() if stream_url else None
    effective: str | Path | None = local_path if local_path is not None else direct_url
    if effective is None and allow_torrent_stream and magnet:
        effective = torrent.acquire_torrent_stream_url(
            magnet,
            int(file_index) if file_index is not None else None,
        )
    return local_path, direct_url, effective


def _pick_segment_window(
    probe_data: dict[str, Any] | None,
    role: str,
    start: float | None,
    end: float | None,
) -> tuple[float, float] | None:
    if start is not None and end is not None:
        s_f, e_f = max(0.0, float(start)), float(end)
        if e_f <= s_f:
            raise ValueError('O fim do segmento (end) deve ser maior que o início (start).')
        return s_f, e_f
    if probe_data:
        key = 'ed_chapter' if role == 'ed' else 'op_chapter'
        chap = probe_data.get(key)
        if isinstance(chap, dict) and chap.get('end') is not None:
            s_f = max(0.0, float(chap.get('start') or 0.0))
            e_f = float(chap['end'])
            if e_f > s_f:
                return s_f, e_f
    return None
