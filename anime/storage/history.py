"""Persistent local watch history."""
import json
from datetime import datetime, timezone
from pathlib import Path

from . import settings


def history_path():
    return Path.home() / '.local' / 'share' / 'anime-nyaa' / 'history.json'


def load():
    try:
        value = json.loads(history_path().read_text(encoding='utf-8'))
        return value if isinstance(value, list) else []
    except (OSError, ValueError):
        return []


def record(item, anime=None, file_index=None, file_name=None, episode_number=None, stream_url=None):
    rows = load()
    entry = {
        'title': (anime or {}).get('display_title') or item['title'],
        'release': item.get('release') or item['title'], 'magnet': item['magnet'],
        'size': item.get('size', ''),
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
        entry['cover_url'] = (anime['coverImage'] or {}).get('medium')
    elif item.get('cover_url'):
        entry['cover_url'] = item['cover_url']
    if not entry.get('anilist_id') and item.get('anilist_id'):
        entry['anilist_id'] = item['anilist_id']
    rows = [row for row in rows if not (
        row.get('magnet') == entry['magnet'] and
        row.get('file_index') == entry.get('file_index')
    )]
    rows.insert(0, entry)
    _write(rows)
    if settings.learning_enabled():
        try:
            from . import jp_learning
            jp_learning.default_store().archive_watched_episode(entry, anime=anime)
        except Exception:
            pass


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


def update_position(item, file_index=None, stream_url=None, position=None, duration=None):
    """Update or clear the saved playback position on the matching history entry."""
    rows = load()
    magnet = item.get('magnet') if isinstance(item, dict) else None
    target_url = stream_url or (item.get('stream_url') if isinstance(item, dict) else None)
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
