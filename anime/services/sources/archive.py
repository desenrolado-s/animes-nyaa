"""Small metadata client for Internet Archive video items."""
from __future__ import annotations

from collections.abc import Callable
import json
import re
from typing import Any
from urllib.parse import quote, unquote, urlparse
from urllib.request import Request, urlopen

from . import torrent
from .models import BatchFile, BatchItem

StatusCallback = Callable[[str], Any]


def _fetch_metadata(identifier: str, timeout: int = 30) -> dict[str, Any]:
    url = f'https://archive.org/metadata/{quote(identifier, safe="")}'
    request = Request(url, headers={'User-Agent': 'AnimeNyaa/1.0 (desktop app)'})
    with urlopen(request, timeout=timeout) as response:
        return json.loads(response.read(16_000_000).decode('utf-8', errors='replace'))


def parse_url(query: str | None) -> str | None:
    """Return a canonical Internet Archive download URL if query points to an IA item."""
    text = (query or '').strip()
    if not text:
        return None
    if not re.match(r'^https?://', text, re.IGNORECASE):
        if re.match(r'^(?:www\.)?archive\.org/', text, re.IGNORECASE):
            text = f'https://{text}'
        else:
            return None
    parsed = urlparse(text)
    if parsed.scheme.lower() not in ('http', 'https'):
        return None
    if (parsed.hostname or '').lower() not in ('archive.org', 'www.archive.org'):
        return None
    match = re.fullmatch(r'/(?:download|details)/([^/]+)(?:/(.*))?', parsed.path)
    if not match:
        return None
    identifier = unquote(match.group(1)).strip()
    if not identifier:
        return None
    subpath = unquote(match.group(2) or '').strip('/')
    if subpath:
        return f'https://archive.org/download/{quote(identifier, safe="")}/{quote(subpath, safe="/")}'
    return f'https://archive.org/download/{quote(identifier, safe="")}'


def _extract_location(canonical_url: str) -> tuple[str, str]:
    parsed = urlparse(canonical_url)
    parts = [part for part in parsed.path.split('/') if part]
    identifier = unquote(parts[1])
    subpath = '/'.join(unquote(part) for part in parts[2:])
    return identifier, subpath


def _matches_subpath(name: str, subpath: str) -> bool:
    if not subpath:
        return True
    normalized = name.strip('/')
    return normalized == subpath or normalized.startswith(f'{subpath}/')


def fetch_item(url: str, on_status: StatusCallback | None = None) -> BatchItem:
    """Fetch an Internet Archive item's video files as a typed BatchItem."""
    canonical = parse_url(url)
    if not canonical:
        raise ValueError('Link do Internet Archive inválido.')
    identifier, subpath = _extract_location(canonical)
    if on_status:
        on_status('Consultando metadados no Internet Archive…')
    payload = _fetch_metadata(identifier)
    raw_files = payload.get('files') if isinstance(payload, dict) else None
    if (
        not isinstance(payload, dict)
        or payload.get('error')
        or not isinstance(raw_files, list)
    ):
        raise ValueError('Não foi possível obter os arquivos deste item do Internet Archive.')
    if on_status:
        on_status('Lendo lista de arquivos do Internet Archive…')

    video_exts = tuple(torrent.VIDEO_EXTENSIONS)
    candidates: list[dict[str, Any]] = []
    for entry in raw_files:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get('name') or '').lstrip('/')
        if not name or not name.lower().endswith(video_exts):
            continue
        if not _matches_subpath(name, subpath):
            continue
        candidates.append(entry)

    originals = [entry for entry in candidates if entry.get('source') == 'original']
    selected = originals if originals else candidates
    selected.sort(key=lambda entry: str(entry.get('name') or '').lower())
    if not selected:
        raise ValueError('Este item do Internet Archive não possui arquivos de vídeo reconhecidos.')

    files: list[BatchFile] = []
    total_bytes = 0
    for index, entry in enumerate(selected):
        name = str(entry.get('name') or '').lstrip('/')
        try:
            size_bytes = max(0, int(entry.get('size') or 0))
        except (TypeError, ValueError):
            size_bytes = 0
        total_bytes += size_bytes
        files.append(BatchFile(
            index=index,
            name=name,
            size=torrent._format_size(size_bytes),
            url=(
                f'https://archive.org/download/'
                f'{quote(identifier, safe="")}/{quote(name, safe="/")}'
            ),
            size_bytes=size_bytes,
        ))

    raw_metadata = payload.get('metadata')
    metadata: dict[str, Any] = raw_metadata if isinstance(raw_metadata, dict) else {}
    raw_title = metadata.get('title')
    if isinstance(raw_title, list):
        title = ' '.join(str(part).strip() for part in raw_title if str(part).strip())
    else:
        title = str(raw_title or '').strip()
    if not title:
        title = identifier

    return BatchItem(
        title=title,
        magnet=canonical,
        source_type='archive',
        size=torrent._format_size(total_bytes),
        seeders='—',
        leechers='—',
        downloads='—',
        date=str(metadata.get('date') or metadata.get('publicdate') or '').strip(),
        file_count=len(files),
        archive_files=tuple(files),
    )
