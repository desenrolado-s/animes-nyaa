"""Persistent episode watch progress and resume timestamps."""
from datetime import datetime, timezone
import json
from pathlib import Path
import threading

MIN_RESUME_SECONDS = 5.0
NEAR_END_SECONDS = 15.0
NEAR_END_PERCENT = 95.0
_positions_lock = threading.RLock()


def progress_path():
    return Path.home() / '.local' / 'share' / 'anime-nyaa' / 'watch-progress.json'


def positions_path():
    return Path.home() / '.local' / 'share' / 'anime-nyaa' / 'playback-positions.json'


def load():
    try:
        value = json.loads(progress_path().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def watched_episodes(anilist_id):
    if anilist_id is None:
        return set()
    raw = load().get(str(anilist_id), [])
    if not isinstance(raw, list):
        return set()
    return {number for number in raw if isinstance(number, int) and number > 0}


def mark_watched(anilist_id, episode_number):
    return set_watched(anilist_id, [episode_number], True)


def set_watched(anilist_id, episode_numbers, watched):
    """Update a group of episodes in one write, preserving other progress."""
    numbers = {number for number in episode_numbers
               if isinstance(number, int) and not isinstance(number, bool) and number > 0}
    if anilist_id is None or not numbers:
        return False
    progress = load()
    raw = progress.get(str(anilist_id), [])
    episodes = {number for number in raw if isinstance(number, int) and number > 0} if isinstance(raw, list) else set()
    if watched:
        episodes.update(numbers)
    else:
        episodes.difference_update(numbers)
    progress[str(anilist_id)] = sorted(episodes)
    _write(progress)
    return True


def _write(progress):
    path = progress_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(progress, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def format_timestamp(seconds):
    """Format seconds as MM:SS or H:MM:SS."""
    total = max(0, int(seconds or 0))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f'{hours}:{minutes:02d}:{secs:02d}'
    return f'{minutes:02d}:{secs:02d}'


def playback_keys(*, anime_id=None, episode_number=None, magnet=None, file_index=None, stream_url=None):
    """Build ordered lookup keys from most specific (URL/file) to episode."""
    keys = []
    if stream_url:
        keys.append(f'url:{stream_url}')
    elif magnet:
        idx = file_index if file_index is not None else -1
        keys.append(f'torrent:{magnet}:{idx}')
    if (anime_id is not None and isinstance(episode_number, int)
            and not isinstance(episode_number, bool) and episode_number > 0):
        keys.append(f'ep:{anime_id}:{episode_number}')
    return keys


def is_near_end(position, duration, percent=None):
    """Return True when playback is essentially finished and should reset resume."""
    pos = max(0.0, float(position or 0.0))
    dur = max(0.0, float(duration or 0.0))
    if dur <= 0.0:
        return False
    pct = float(percent) if percent is not None else (pos / dur * 100.0)
    if pct >= NEAR_END_PERCENT:
        return True
    return dur >= 60.0 and (dur - pos) <= NEAR_END_SECONDS


def load_positions():
    with _positions_lock:
        try:
            value = json.loads(positions_path().read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}


def _write_positions(positions):
    path = positions_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(positions, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def get_resume_position(*, anime_id=None, episode_number=None, magnet=None, file_index=None, stream_url=None):
    """Return saved resume info dict if meaningful, else None."""
    keys = playback_keys(
        anime_id=anime_id,
        episode_number=episode_number,
        magnet=magnet,
        file_index=file_index,
        stream_url=stream_url,
    )
    if not keys:
        return None
    positions = load_positions()
    for key in keys:
        entry = positions.get(key)
        if not isinstance(entry, dict):
            continue
        try:
            pos = float(entry.get('position') or 0.0)
            dur = float(entry.get('duration') or 0.0)
        except (TypeError, ValueError):
            continue
        if pos < MIN_RESUME_SECONDS or is_near_end(pos, dur, entry.get('percent')):
            continue
        return {
            'position': pos,
            'duration': dur,
            'percent': float(entry.get('percent') or (pos / dur * 100.0 if dur > 0 else 0.0)),
            'updated_at': str(entry.get('updated_at') or ''),
        }
    return None


def get_latest_resume_position(anime_id):
    """Return the most recently updated meaningful resume entry for an anime_id, else None."""
    if anime_id is None:
        return None
    prefix = f'ep:{int(anime_id)}:'
    best = None
    best_ts = ''
    for key, entry in load_positions().items():
        if not key.startswith(prefix) or not isinstance(entry, dict):
            continue
        raw_ep = key[len(prefix):]
        try:
            ep_num = int(raw_ep)
            pos = float(entry.get('position') or 0.0)
            dur = float(entry.get('duration') or 0.0)
        except (TypeError, ValueError):
            continue
        if ep_num <= 0 or pos < MIN_RESUME_SECONDS or is_near_end(pos, dur, entry.get('percent')):
            continue
        updated_at = str(entry.get('updated_at') or '')
        if best is None or updated_at >= best_ts:
            best_ts = updated_at
            best = {
                'episode_number': ep_num,
                'position': pos,
                'duration': dur,
                'percent': float(entry.get('percent') or (pos / dur * 100.0 if dur > 0 else 0.0)),
                'updated_at': updated_at,
            }
    return best


def save_resume_position(
    position,
    duration=0.0,
    percent=None,
    *,
    anime_id=None,
    episode_number=None,
    magnet=None,
    file_index=None,
    stream_url=None,
):
    """Persist playback timestamp for matching media and episode keys."""
    try:
        pos = max(0.0, float(position))
        dur = max(0.0, float(duration or 0.0))
    except (TypeError, ValueError):
        return False
    keys = playback_keys(
        anime_id=anime_id,
        episode_number=episode_number,
        magnet=magnet,
        file_index=file_index,
        stream_url=stream_url,
    )
    if not keys or pos < MIN_RESUME_SECONDS:
        return False
    if percent is not None:
        pct = max(0.0, min(100.0, float(percent)))
    elif dur > 0.0:
        pct = max(0.0, min(100.0, pos / dur * 100.0))
    else:
        pct = 0.0
    if is_near_end(pos, dur, pct):
        clear_resume_position(
            anime_id=anime_id,
            episode_number=episode_number,
            magnet=magnet,
            file_index=file_index,
            stream_url=stream_url,
        )
        return False
    if dur > 0.0:
        pos = min(pos, max(0.0, dur - 5.0))
    record = {
        'position': round(pos, 2),
        'duration': round(dur, 2),
        'percent': round(pct, 2),
        'updated_at': datetime.now(timezone.utc).isoformat(),
    }
    with _positions_lock:
        positions = load_positions()
        for key in keys:
            positions[key] = record
        if len(positions) > 1000:
            ordered = sorted(
                positions.items(),
                key=lambda item: str((item[1] or {}).get('updated_at') or ''),
                reverse=True,
            )[:1000]
            positions = dict(ordered)
        _write_positions(positions)
    return True


def clear_resume_position(*, anime_id=None, episode_number=None, magnet=None, file_index=None, stream_url=None):
    """Remove saved resume timestamps for matching media and episode keys."""
    keys = playback_keys(
        anime_id=anime_id,
        episode_number=episode_number,
        magnet=magnet,
        file_index=file_index,
        stream_url=stream_url,
    )
    if not keys:
        return False
    with _positions_lock:
        positions = load_positions()
        changed = False
        for key in keys:
            if key in positions:
                positions.pop(key, None)
                changed = True
        if changed:
            _write_positions(positions)
        return changed
