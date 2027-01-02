"""Persistent local watch history."""
from __future__ import annotations

from collections.abc import Mapping
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..services.sources.models import BatchItem, item_get


def history_path():
    return Path.home() / '.local' / 'share' / 'anime-nyaa' / 'history.json'


def load():
    try:
        value = json.loads(history_path().read_text(encoding='utf-8'))
        return value if isinstance(value, list) else []
    except (OSError, ValueError):
        return []


def record(
    item: BatchItem | Mapping[str, Any],
    anime: Mapping[str, Any] | None = None,
    file_index: int | None = None,
    file_name: str | None = None,
    episode_number: int | None = None,
    stream_url: str | None = None,
) -> None:
    rows = load()
    title = item_get(item, 'title', '')
    magnet = item_get(item, 'magnet', '')
    entry: dict[str, Any] = {
        'title': (anime or {}).get('display_title') or title,
        'release': item_get(item, 'release') or title,
        'magnet': magnet,
        'size': item_get(item, 'size', ''),
        'watched_at': datetime.now(timezone.utc).isoformat(),
    }
    if stream_url:
        entry['stream_url'] = stream_url
    if file_index is not None:
        entry['file_index'] = file_index
    if file_name:
        entry['episode_file'] = file_name
    if isinstance(episode_number, int) and episode_number > 0:
        entry['episode_number'] = episode_number
    if anime and anime.get('id'):
        entry['anilist_id'] = anime['id']
    if (anime or {}).get('coverImage'):
        entry['cover_url'] = ((anime or {}).get('coverImage') or {}).get('medium')
    elif item_get(item, 'cover_url'):
        entry['cover_url'] = item_get(item, 'cover_url')
    if not entry.get('anilist_id') and item_get(item, 'anilist_id'):
        entry['anilist_id'] = item_get(item, 'anilist_id')
    rows = [row for row in rows if not (
        row.get('magnet') == entry['magnet'] and
        row.get('file_index') == entry.get('file_index')
    )]
    rows.insert(0, entry)
    _write(rows)


def remove(entry):
    rows = load()
    rows = [row for row in rows if not (
        row.get('magnet') == entry.get('magnet') and
        row.get('file_index') == entry.get('file_index') and
        row.get('watched_at') == entry.get('watched_at')
    )]
    _write(rows)


def clear():
    _write([])


def update_position(
    item: BatchItem | Mapping[str, Any] | None,
    file_index: int | None = None,
    stream_url: str | None = None,
    position: float | None = None,
    duration: float | None = None,
) -> bool:
    """Update or clear the saved playback position on the matching history entry."""
    rows = load()
    magnet = item_get(item, 'magnet')
    target_url = stream_url or item_get(item, 'stream_url')
    changed = False
    for row in rows:
        same_url = bool(target_url and row.get('stream_url') == target_url)
        same_torrent = bool(magnet and row.get('magnet') == magnet and row.get('file_index') == file_index)
        if same_url or same_torrent:
            if position is None or position <= 0:
                changed = ('position_seconds' in row or 'duration_seconds' in row) or changed
                row.pop('position_seconds', None)
                row.pop('duration_seconds', None)
            else:
                row['position_seconds'] = round(float(position), 2)
                if duration and duration > 0:
                    row['duration_seconds'] = round(float(duration), 2)
                changed = True
            break
    if changed:
        _write(rows)
    return changed


def _write(rows):
    path = history_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(rows[:200], ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)
