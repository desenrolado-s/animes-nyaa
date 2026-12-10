"""Episode titles and covers from Jikan and Kitsu, cached locally by episode number."""
import json
import random
import re
import threading
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from . import kitsu

API_URL = 'https://api.jikan.moe/v4/anime/{mal_id}/episodes'
VIDEOS_API_URL = 'https://api.jikan.moe/v4/anime/{mal_id}/videos/episodes'
CACHE_TTL = 24 * 60 * 60
MAX_RETRIES = 2
MAX_JIKAN_VIDEO_PAGES = 3


def _cache_path(mal_id):
    return Path.home() / '.cache' / 'anime-nyaa' / 'episode-titles' / f'{mal_id}.json'


def _metadata_cache_path(mal_id=None, anilist_id=None):
    key = f'mal-{mal_id}' if mal_id else f'al-{anilist_id}'
    return Path.home() / '.cache' / 'anime-nyaa' / 'episode-metadata' / f'{key}.json'


def _read_cache(path):
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        titles = value.get('titles')
        if isinstance(titles, dict):
            return value, titles
    except (OSError, ValueError, AttributeError):
        pass
    return None, {}


def _read_metadata_cache(path):
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        titles = value.get('titles') if isinstance(value.get('titles'), dict) else {}
        covers = value.get('covers') if isinstance(value.get('covers'), dict) else {}
        return value, titles, covers
    except (OSError, ValueError, AttributeError):
        pass
    return None, {}, {}


def _episode_title(item):
    for key in ('title', 'title_romanji', 'title_romaji', 'title_japanese'):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ''


def _video_episode_number(item):
    number = item.get('mal_id')
    if isinstance(number, int) and number > 0:
        return number
    ep_text = str(item.get('episode') or '')
    match = re.search(r'(\d+)', ep_text)
    return int(match.group(1)) if match else None


def _video_episode_cover(item):
    images = item.get('images') or {}
    jpg = images.get('jpg') or {}
    url = jpg.get('image_url')
    if isinstance(url, str) and url.strip().startswith(('http://', 'https://')):
        return url.strip()
    return ''


def _fetch_page(url, timeout=5):
    """Fetch one Jikan page, retrying HTTP rate limits and transient 5xx responses."""
    for attempt in range(MAX_RETRIES):
        request = Request(url, headers={
            'User-Agent': 'AnimeNyaa/1.0 (episode title lookup)',
            'Accept': 'application/json',
        })
        try:
            with urlopen(request, timeout=timeout) as response:
                return json.loads(response.read(2_000_000).decode('utf-8'))
        except HTTPError as error:
            if error.code != 429 and not 500 <= error.code < 600:
                raise
            retry_after = error.headers.get('Retry-After')
        except (TimeoutError, URLError) as error:
            raise RuntimeError('Jikan indisponível na rede.') from error
        if attempt == MAX_RETRIES - 1:
            raise RuntimeError('Jikan indisponível após novas tentativas.')
        try:
            delay = min(float(retry_after), 4.0) if retry_after else 1.0 * (attempt + 1)
        except (TypeError, ValueError):
            delay = 1.0 * (attempt + 1)
        time.sleep(delay + random.uniform(0, 0.25))


def _fetch_jikan_metadata(mal_id):
    """Return ({episode: title}, {episode: cover_url}) from Jikan episodes + videos endpoints."""
    if not mal_id:
        return {}, {}
    titles = {}
    covers = {}
    page = 1
    episodes_failed = False
    try:
        while True:
            url = API_URL.format(mal_id=int(mal_id)) + '?' + urlencode({'page': page})
            result = _fetch_page(url)
            for episode in result.get('data') or []:
                number = episode.get('mal_id')
                if isinstance(number, int) and number > 0:
                    title = _episode_title(episode)
                    if title:
                        titles[number] = title
            if not (result.get('pagination') or {}).get('has_next_page'):
                break
            page += 1
            time.sleep(0.36)
    except Exception:
        episodes_failed = True

    if episodes_failed:
        return titles, covers

    page = 1
    try:
        while page <= MAX_JIKAN_VIDEO_PAGES:
            url = VIDEOS_API_URL.format(mal_id=int(mal_id)) + '?' + urlencode({'page': page})
            result = _fetch_page(url)
            for episode in result.get('data') or []:
                number = _video_episode_number(episode)
                if not number:
                    continue
                title = str(episode.get('title') or '').strip()
                if title and number not in titles:
                    titles[number] = title
                cover = _video_episode_cover(episode)
                if cover and number not in covers:
                    covers[number] = cover
            if not (result.get('pagination') or {}).get('has_next_page'):
                break
            page += 1
            time.sleep(0.36)
    except Exception:
        pass
    return titles, covers


def _merge_metadata(seed_titles, seed_covers, kitsu_titles, kitsu_covers, jikan_titles, jikan_covers):
    merged_titles = dict(seed_titles or {})
    merged_titles.update(kitsu_titles)
    merged_titles.update(jikan_titles)
    merged_covers = dict(seed_covers or {})
    merged_covers.update(jikan_covers)
    merged_covers.update(kitsu_covers)
    return merged_titles, merged_covers


def get_episode_metadata(
    mal_id=None,
    anilist_id=None,
    titles=None,
    seed_titles=None,
    seed_covers=None,
    on_update=None,
):
    """Return ({episode_number: title}, {episode_number: cover_url}) combining AniList, Kitsu, and Jikan."""
    base_titles = dict(seed_titles or {})
    base_covers = dict(seed_covers or {})
    if not mal_id and not anilist_id and not titles:
        return base_titles, base_covers
    path = _metadata_cache_path(mal_id=mal_id, anilist_id=anilist_id) if (mal_id or anilist_id) else None
    now = time.time()
    cached = None
    cached_titles = {}
    cached_covers = {}
    if path is not None:
        cached, cached_titles, cached_covers = _read_metadata_cache(path)
        try:
            cache_is_fresh = cached and now - float(cached.get('fetched_at', 0)) < CACHE_TTL
        except (TypeError, ValueError):
            cache_is_fresh = False
        if cache_is_fresh:
            merged_t, merged_c = _merge_metadata(
                base_titles,
                base_covers,
                {int(number): title for number, title in cached_titles.items() if title},
                {int(number): cover for number, cover in cached_covers.items() if cover},
                {},
                {},
            )
            return merged_t, merged_c

    lock = threading.Lock()
    jikan_result = ({}, {})
    kitsu_result = ({}, {})
    last_sent = (dict(base_titles), dict(base_covers))

    def notify_progress():
        if on_update is None:
            return
        with lock:
            cur_t, cur_c = _merge_metadata(
                base_titles, base_covers, kitsu_result[0], kitsu_result[1], jikan_result[0], jikan_result[1],
            )
            if (cur_t, cur_c) != last_sent:
                last_sent[0].clear()
                last_sent[0].update(cur_t)
                last_sent[1].clear()
                last_sent[1].update(cur_c)
                on_update(cur_t, cur_c)

    def run_jikan():
        nonlocal jikan_result
        try:
            res = _fetch_jikan_metadata(mal_id)
            with lock:
                jikan_result = res
            notify_progress()
        except Exception:
            pass

    def run_kitsu():
        nonlocal kitsu_result
        try:
            res = kitsu.get_episode_metadata(anilist_id, mal_id, titles)
            with lock:
                kitsu_result = res
            notify_progress()
        except Exception:
            pass

    threads = [threading.Thread(target=run_kitsu, daemon=True)]
    if mal_id:
        threads.append(threading.Thread(target=run_jikan, daemon=True))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    merged_titles, merged_covers = _merge_metadata(
        base_titles, base_covers, kitsu_result[0], kitsu_result[1], jikan_result[0], jikan_result[1],
    )

    if path is not None and (kitsu_result[0] or kitsu_result[1] or jikan_result[0] or jikan_result[1]):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix('.tmp')
            temporary.write_text(json.dumps({
                'fetched_at': now,
                'titles': {str(number): title for number, title in merged_titles.items()},
                'covers': {str(number): cover for number, cover in merged_covers.items()},
            }, ensure_ascii=False, indent=2), encoding='utf-8')
            temporary.replace(path)
        except OSError:
            pass
    if merged_titles or merged_covers:
        return merged_titles, merged_covers
    return (
        {int(number): title for number, title in cached_titles.items() if title},
        {int(number): cover for number, cover in cached_covers.items() if cover},
    )


def get_episode_titles(mal_id):
    """Return {episode_number: title}; fall back to stale cache on API failure."""
    if not mal_id:
        return {}
    path = _cache_path(mal_id)
    cached, cached_titles = _read_cache(path)
    now = time.time()
    try:
        cache_is_fresh = cached and now - float(cached.get('fetched_at', 0)) < CACHE_TTL
    except (TypeError, ValueError):
        cache_is_fresh = False
    if cache_is_fresh:
        return {int(number): title for number, title in cached_titles.items() if title}

    titles = {}
    page = 1
    try:
        while True:
            url = API_URL.format(mal_id=int(mal_id)) + '?' + urlencode({'page': page})
            result = _fetch_page(url)
            for episode in result.get('data') or []:
                number = episode.get('mal_id')
                # Jikan episode records use mal_id as the episode's ordinal number.
                if isinstance(number, int):
                    title = _episode_title(episode)
                    if title:
                        titles[number] = title
            if not (result.get('pagination') or {}).get('has_next_page'):
                break
            page += 1
            time.sleep(0.36)
        if titles:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix('.tmp')
            temporary.write_text(json.dumps({
                'fetched_at': now,
                'titles': {str(number): title for number, title in titles.items()},
            }, ensure_ascii=False, indent=2), encoding='utf-8')
            temporary.replace(path)
        return titles
    except Exception:
        fallback = titles or cached_titles
        return {int(number): title for number, title in fallback.items() if title}
