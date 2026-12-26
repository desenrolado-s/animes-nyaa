"""Client for MyAnimeList top-rated and most-popular anime rankings.

Fetches the official MyAnimeList ``topanime.php`` pages first (50 entries per
page), falling back to Jikan v4 and finally AniList GraphQL if unavailable.
"""

from __future__ import annotations

import html as html_lib
import json
import random
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

MAL_TOP_URL = 'https://myanimelist.net/topanime.php'
MAL_PAGE_LIMIT = 50
API_URL = 'https://api.jikan.moe/v4/top/anime'
ANILIST_API_URL = 'https://graphql.anilist.co'
ANILIST_PAGE_LIMIT = 50
PAGE_LIMIT = 25
DEFAULT_MIN_ITEMS = 100
DEFAULT_MAX_PAGES = 5
CACHE_TTL = 6 * 60 * 60
REQUEST_INTERVAL = 0.4
MAX_RETRIES = 3
TIMEOUT = 15

_ANILIST_RANKING_QUERY = """
query ($page: Int, $perPage: Int, $sort: [MediaSort]) {
  Page(page: $page, perPage: $perPage) {
    pageInfo {
      currentPage
      hasNextPage
      lastPage
    }
    media(type: ANIME, sort: $sort) {
      id
      idMal
      title {
        romaji
        english
        native
      }
      coverImage {
        large
        medium
      }
      format
      status
      seasonYear
      episodes
      averageScore
      popularity
      favourites
      description(asHtml: false)
      genres
      siteUrl
    }
  }
}
"""

RANKING_TOP = 'top'
RANKING_POPULAR = 'popular'
_VALID_RANKINGS = (RANKING_TOP, RANKING_POPULAR)

_FORMAT_MAP = {
    'tv': 'TV',
    'movie': 'MOVIE',
    'ova': 'OVA',
    'ona': 'ONA',
    'special': 'SPECIAL',
    'music': 'MUSIC',
    'cm': 'CM',
    'pv': 'PV',
    'tv special': 'TV_SPECIAL',
}

_STATUS_MAP = {
    'finished airing': 'FINISHED',
    'currently airing': 'RELEASING',
    'not yet aired': 'NOT_YET_RELEASED',
}

_cache_lock = threading.Lock()
_memory_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def _validate_ranking(ranking: str) -> str:
    if ranking not in _VALID_RANKINGS:
        raise ValueError(f'Unknown ranking {ranking!r}; expected one of {_VALID_RANKINGS}.')
    return ranking


def _cache_path(ranking: str) -> Path:
    _validate_ranking(ranking)
    return Path.home() / '.cache' / 'anime-nyaa' / 'popular' / f'{ranking}.json'


def _read_disk_cache(
    ranking: str,
    *,
    cache_ttl: float = CACHE_TTL,
    allow_stale: bool = False,
) -> tuple[float, list[dict[str, Any]]] | None:
    path = _cache_path(ranking)
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    fetched_at = payload.get('fetched_at')
    items = payload.get('items')
    if not isinstance(fetched_at, (int, float)) or not isinstance(items, list):
        return None
    if not allow_stale and (time.time() - fetched_at) > cache_ttl:
        return None
    return float(fetched_at), [item for item in items if isinstance(item, dict)]


def _write_disk_cache(ranking: str, items: list[dict[str, Any]], fetched_at: float) -> None:
    path = _cache_path(ranking)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            'ranking': ranking,
            'fetched_at': fetched_at,
            'items': items,
        }
        tmp = path.with_suffix('.tmp')
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        tmp.replace(path)
    except OSError:
        pass


def get_cached_ranking(
    ranking: str = RANKING_TOP,
    *,
    cache_ttl: float = CACHE_TTL,
    allow_stale: bool = False,
) -> list[dict[str, Any]] | None:
    """Return cached entries for *ranking* if available and fresh (or stale if allowed)."""
    _validate_ranking(ranking)
    now = time.time()
    with _cache_lock:
        entry = _memory_cache.get(ranking)
        if entry is not None:
            fetched_at, items = entry
            if allow_stale or (now - fetched_at) <= cache_ttl:
                return [dict(item) for item in items]

    disk = _read_disk_cache(ranking, cache_ttl=cache_ttl, allow_stale=allow_stale)
    if disk is None:
        return None
    fetched_at, items = disk
    with _cache_lock:
        _memory_cache[ranking] = (fetched_at, items)
    return [dict(item) for item in items]


def clear_cache(ranking: str | None = None, *, include_disk: bool = False) -> None:
    """Clear cached ranking data from memory and optionally from disk."""
    targets = [_validate_ranking(ranking)] if ranking is not None else list(_VALID_RANKINGS)
    with _cache_lock:
        for key in targets:
            _memory_cache.pop(key, None)
    if include_disk:
        for key in targets:
            try:
                _cache_path(key).unlink(missing_ok=True)
            except OSError:
                pass


def _extract_image_urls(item: dict[str, Any]) -> tuple[str, str]:
    images = item.get('images') or {}
    if not isinstance(images, dict):
        return '', ''
    raw_jpg = images.get('jpg')
    jpg: dict[str, Any] = raw_jpg if isinstance(raw_jpg, dict) else {}
    raw_webp = images.get('webp')
    webp: dict[str, Any] = raw_webp if isinstance(raw_webp, dict) else {}
    large = ''
    medium = ''
    for bucket in (jpg, webp):
        for key in ('large_image_url', 'image_url'):
            value = bucket.get(key)
            if isinstance(value, str) and value.strip().startswith(('http://', 'https://')):
                large = value.strip()
                break
        if large:
            break
    for bucket in (jpg, webp):
        for key in ('image_url', 'small_image_url', 'large_image_url'):
            value = bucket.get(key)
            if isinstance(value, str) and value.strip().startswith(('http://', 'https://')):
                medium = value.strip()
                break
        if medium:
            break
    return large, medium


def _extract_year(item: dict[str, Any]) -> int | None:
    year = item.get('year')
    if isinstance(year, int) and year > 0:
        return year
    aired = item.get('aired')
    if isinstance(aired, dict):
        prop = aired.get('prop')
        if isinstance(prop, dict):
            start = prop.get('from')
            if isinstance(start, dict) and isinstance(start.get('year'), int):
                if start['year'] > 0:
                    return start['year']
    return None


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return value
    return None


def normalize_entry(item: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize a raw Jikan v4 anime entry for the catalog and detail views."""
    if not isinstance(item, dict):
        return None
    mal_id = _positive_int(item.get('mal_id'))
    if mal_id is None:
        return None

    romaji = str(item.get('title') or '').strip()
    english = str(item.get('title_english') or '').strip()
    native = str(item.get('title_japanese') or '').strip()
    display_title = english or romaji or native or 'Anime sem título'

    raw_score = item.get('score')
    score: float | None = None
    average_score: int | None = None
    if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool):
        score = round(float(raw_score), 2)
        average_score = round(score * 10)

    raw_type = str(item.get('type') or '').strip()
    media_format = _FORMAT_MAP.get(raw_type.lower(), raw_type.upper() if raw_type else '')

    raw_status = str(item.get('status') or '').strip()
    status = _STATUS_MAP.get(raw_status.lower(), raw_status)

    year = _extract_year(item)
    large_cover, medium_cover = _extract_image_urls(item)
    image_url = large_cover or medium_cover
    synopsis = str(item.get('synopsis') or '').strip()

    genres: list[str] = []
    for genre in item.get('genres') or []:
        if isinstance(genre, dict):
            name = str(genre.get('name') or '').strip()
            if name and name not in genres:
                genres.append(name)
        elif isinstance(genre, str) and genre.strip():
            name = genre.strip()
            if name not in genres:
                genres.append(name)

    site_url = str(item.get('url') or '').strip()
    if not site_url:
        site_url = f'https://myanimelist.net/anime/{mal_id}'

    return {
        'id': mal_id,
        'idMal': mal_id,
        'mal_id': mal_id,
        'title': {
            'romaji': romaji,
            'english': english,
            'native': native,
        },
        'display_title': display_title,
        'coverImage': {
            'large': large_cover,
            'medium': medium_cover,
        },
        'image_url': image_url,
        'format': media_format,
        'media_type': raw_type or media_format,
        'status': status,
        'seasonYear': year,
        'year': year,
        'episodes': _positive_int(item.get('episodes')),
        'averageScore': average_score,
        'score': score,
        'rank': _positive_int(item.get('rank')),
        'popularity': _positive_int(item.get('popularity')),
        'members': _positive_int(item.get('members')),
        'favorites': _positive_int(item.get('favorites')),
        'description': synopsis,
        'synopsis': synopsis,
        'genres': genres,
        'siteUrl': site_url,
        'source': 'jikan',
    }


def _request_json(url: str, *, timeout: float = TIMEOUT, max_retries: int = MAX_RETRIES) -> dict:
    """Fetch JSON from Jikan v4 with retries on HTTP 429 and transient 5xx responses."""
    for attempt in range(max_retries):
        request = Request(
            url,
            headers={
                'User-Agent': 'AnimeNyaa/1.0 (popular anime rankings)',
                'Accept': 'application/json',
            },
        )
        try:
            with urlopen(request, timeout=timeout) as response:
                data = json.loads(response.read(4_000_000).decode('utf-8'))
                return data if isinstance(data, dict) else {}
        except HTTPError as error:
            if error.code != 429 and not 500 <= error.code < 600:
                raise RuntimeError(f'Jikan respondeu com HTTP {error.code}.') from error
            retry_after = error.headers.get('Retry-After') if error.headers else None
        except (TimeoutError, URLError, OSError) as error:
            reason = getattr(error, 'reason', error)
            errno = getattr(reason, 'errno', None)
            if errno == 101 or attempt == max_retries - 1:
                raise RuntimeError('Jikan indisponível na rede.') from error
            retry_after = None
        except ValueError as error:
            raise RuntimeError('Resposta inválida do Jikan.') from error

        if attempt == max_retries - 1:
            raise RuntimeError('Jikan limitou temporariamente as consultas. Tente novamente.')
        try:
            delay = min(float(retry_after), 5.0) if retry_after else 0.8 * (2 ** attempt)
        except (TypeError, ValueError):
            delay = 0.8 * (2 ** attempt)
        time.sleep(delay + random.uniform(0, 0.25))

    raise RuntimeError('Falha ao consultar o Jikan.')


def fetch_page(
    ranking: str = RANKING_TOP,
    page: int = 1,
    *,
    limit: int = PAGE_LIMIT,
    timeout: float = TIMEOUT,
    max_retries: int = MAX_RETRIES,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch and normalize a single page of top-rated or most-popular MAL anime."""
    _validate_ranking(ranking)
    page_num = max(1, int(page))
    page_limit = max(1, min(int(limit), 25))
    params: dict[str, Any] = {'page': page_num, 'limit': page_limit}
    if ranking == RANKING_POPULAR:
        params['filter'] = 'bypopularity'

    url = f'{API_URL}?{urlencode(params)}'
    payload = _request_json(url, timeout=timeout, max_retries=max_retries)

    entries: list[dict[str, Any]] = []
    for raw in payload.get('data') or []:
        normalized = normalize_entry(raw)
        if normalized is not None:
            entries.append(normalized)

    pagination = payload.get('pagination') or {}
    if not isinstance(pagination, dict):
        pagination = {}
    page_info = {
        'currentPage': page_num,
        'hasNextPage': bool(pagination.get('has_next_page')),
        'lastVisiblePage': int(pagination.get('last_visible_page') or page_num),
    }
    return entries, page_info


def _mal_full_poster_url(url: str) -> str:
    """Convert a MAL resized thumbnail URL into its full-resolution CDN image URL."""
    cleaned = url.strip()
    if not cleaned:
        return ''
    match = re.match(
        r'^(https://cdn\.myanimelist\.net)/r/\d+x\d+(/images/anime/[^?\s]+)',
        cleaned,
    )
    if match:
        return f'{match.group(1)}{match.group(2)}'
    return cleaned


def _parse_mal_ranking_html(page_html: str, ranking: str = RANKING_TOP) -> list[dict[str, Any]]:
    """Parse ``<tr class="ranking-list">`` rows from ``myanimelist.net/topanime.php``."""
    rows = re.findall(r'<tr\s+class="ranking-list".*?</tr>', page_html, re.S)
    entries: list[dict[str, Any]] = []
    for row in rows:
        link_match = re.search(
            r'<h3[^>]*anime_ranking_h3[^>]*>\s*<a[^>]+href="(https://myanimelist\.net/anime/(\d+)/[^"]*)"[^>]*>(.*?)</a>',
            row,
            re.S,
        )
        if not link_match:
            continue
        site_url = html_lib.unescape(link_match.group(1).strip())
        mal_id = _positive_int(int(link_match.group(2)))
        if mal_id is None:
            continue
        title_raw = re.sub(r'<[^>]+>', '', link_match.group(3))
        title = html_lib.unescape(title_raw).strip() or 'Anime sem título'

        rank_match = re.search(r'top-anime-rank-text[^>]*>\s*(\d+)\s*<', row)
        rank_num = _positive_int(int(rank_match.group(1))) if rank_match else (len(entries) + 1)

        img_match = re.search(r'data-src="(https://cdn\.myanimelist\.net/[^"]+)"', row)
        if not img_match:
            img_match = re.search(r'<img[^>]+src="(https://cdn\.myanimelist\.net/[^"]+)"', row)
        thumb_url = html_lib.unescape(img_match.group(1).strip()) if img_match else ''
        large_cover = _mal_full_poster_url(thumb_url)
        image_url = large_cover or thumb_url

        info_match = re.search(r'<div\s+class="information[^"]*">(.*?)</div>', row, re.S)
        media_type = ''
        episodes: int | None = None
        year: int | None = None
        members: int | None = None
        if info_match:
            info_text = html_lib.unescape(re.sub(r'<br\s*/?>', '\n', info_match.group(1)))
            info_lines = [line.strip() for line in info_text.splitlines() if line.strip()]
            if info_lines:
                type_ep = re.match(r'^([A-Za-z0-9 \-]+?)\s*\(([^)]*)\)$', info_lines[0])
                if type_ep:
                    media_type = type_ep.group(1).strip()
                    ep_digits = re.search(r'(\d+)', type_ep.group(2))
                    if ep_digits:
                        episodes = _positive_int(int(ep_digits.group(1)))
                else:
                    media_type = info_lines[0]
            if len(info_lines) >= 2:
                year_match = re.search(r'(19\d{2}|20\d{2})', info_lines[1])
                if year_match:
                    year = int(year_match.group(1))
            for line in info_lines:
                mem_match = re.match(r'^([\d,]+)\s+members?$', line, re.I)
                if mem_match:
                    members = _positive_int(int(mem_match.group(1).replace(',', '')))
                    break

        score: float | None = None
        average_score: int | None = None
        score_match = re.search(
            r'js-top-ranking-score-col.*?score-label[^>]*>\s*(\d+(?:\.\d+)?)\s*<',
            row,
            re.S,
        )
        if score_match:
            score = round(float(score_match.group(1)), 2)
            average_score = round(score * 10)

        media_format = _FORMAT_MAP.get(media_type.lower(), media_type.upper() if media_type else '')
        entries.append({
            'id': mal_id,
            'idMal': mal_id,
            'mal_id': mal_id,
            'title': {
                'romaji': title,
                'english': '',
                'native': '',
            },
            'display_title': title,
            'coverImage': {
                'large': large_cover,
                'medium': thumb_url or large_cover,
            },
            'image_url': image_url,
            'format': media_format,
            'media_type': media_type or media_format,
            'status': '',
            'seasonYear': year,
            'year': year,
            'episodes': episodes,
            'averageScore': average_score,
            'score': score,
            'rank': rank_num if ranking == RANKING_TOP else None,
            'popularity': rank_num if ranking == RANKING_POPULAR else None,
            'members': members,
            'favorites': None,
            'description': '',
            'synopsis': '',
            'genres': [],
            'siteUrl': site_url,
            'source': 'myanimelist',
        })
    return entries


def _fetch_mal_ranking(
    ranking: str,
    *,
    min_items: int = DEFAULT_MIN_ITEMS,
    max_pages: int = 3,
    on_page: Callable[[list[dict[str, Any]], int, bool], None] | None = None,
    request_interval: float = REQUEST_INTERVAL,
    timeout: float = TIMEOUT,
) -> list[dict[str, Any]]:
    """Fetch 100+ official MyAnimeList ranking entries directly from ``topanime.php``."""
    collected: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    pages_needed = max(1, min(int(max_pages), 4))

    for page_idx in range(pages_needed):
        if page_idx > 0 and request_interval > 0:
            time.sleep(request_interval)
        params: dict[str, Any] = {'limit': page_idx * MAL_PAGE_LIMIT}
        if ranking == RANKING_POPULAR:
            params['type'] = 'bypopularity'
        url = f'{MAL_TOP_URL}?{urlencode(params)}'
        request = Request(
            url,
            headers={
                'User-Agent': (
                    'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 '
                    '(KHTML, like Gecko) Chrome/126.0 Safari/537.36'
                ),
                'Accept': 'text/html,application/xhtml+xml',
                'Accept-Language': 'en-US,en;q=0.9',
            },
        )
        try:
            with urlopen(request, timeout=timeout) as response:
                page_html = response.read(4_000_000).decode('utf-8', errors='replace')
        except (HTTPError, TimeoutError, URLError, OSError) as error:
            if page_idx == 0:
                raise RuntimeError('MyAnimeList indisponível na rede.') from error
            break

        page_items = _parse_mal_ranking_html(page_html, ranking=ranking)
        if not page_items:
            if page_idx == 0:
                raise RuntimeError('Não foi possível ler o ranking do MyAnimeList.')
            break

        for entry in page_items:
            mal_id = entry['mal_id']
            if mal_id not in seen_ids:
                seen_ids.add(mal_id)
                collected.append(entry)

        has_more = (
            len(page_items) >= MAL_PAGE_LIMIT
            and len(collected) < min_items
            and (page_idx + 1) < pages_needed
        )
        if on_page is not None:
            on_page([dict(item) for item in collected], page_idx + 1, has_more)
        if not has_more:
            break

    return collected


def _normalize_anilist_entry(
    item: dict[str, Any],
    rank: int,
    ranking: str = RANKING_TOP,
) -> dict[str, Any] | None:
    """Normalize an AniList GraphQL anime entry to the same schema as Jikan entries."""
    if not isinstance(item, dict):
        return None
    anilist_id = _positive_int(item.get('id'))
    mal_id = _positive_int(item.get('idMal')) or anilist_id
    if mal_id is None:
        return None

    raw_title_obj = item.get('title')
    title_obj: dict[str, Any] = raw_title_obj if isinstance(raw_title_obj, dict) else {}
    romaji = str(title_obj.get('romaji') or '').strip()
    english = str(title_obj.get('english') or '').strip()
    native = str(title_obj.get('native') or '').strip()
    display_title = english or romaji or native or 'Anime sem título'

    average_score = _positive_int(item.get('averageScore'))
    score = round(average_score / 10.0, 2) if average_score is not None else None

    raw_cover_obj = item.get('coverImage')
    cover_obj: dict[str, Any] = raw_cover_obj if isinstance(raw_cover_obj, dict) else {}
    large_cover = str(cover_obj.get('large') or '').strip()
    medium_cover = str(cover_obj.get('medium') or '').strip()
    image_url = large_cover or medium_cover

    media_format = str(item.get('format') or '').strip()
    year = _positive_int(item.get('seasonYear'))
    synopsis = str(item.get('description') or '').strip()
    genres = [str(g).strip() for g in (item.get('genres') or []) if str(g).strip()]
    site_url = str(item.get('siteUrl') or '').strip()
    if not site_url:
        site_url = f'https://myanimelist.net/anime/{mal_id}'

    return {
        'id': anilist_id or mal_id,
        'idMal': _positive_int(item.get('idMal')),
        'mal_id': mal_id,
        'title': {
            'romaji': romaji,
            'english': english,
            'native': native,
        },
        'display_title': display_title,
        'coverImage': {
            'large': large_cover,
            'medium': medium_cover,
        },
        'image_url': image_url,
        'format': media_format,
        'media_type': media_format,
        'status': str(item.get('status') or '').strip(),
        'seasonYear': year,
        'year': year,
        'episodes': _positive_int(item.get('episodes')),
        'averageScore': average_score,
        'score': score,
        'rank': rank if ranking == RANKING_TOP else None,
        'popularity': rank if ranking == RANKING_POPULAR else None,
        'members': _positive_int(item.get('popularity')),
        'favorites': _positive_int(item.get('favourites')),
        'description': synopsis,
        'synopsis': synopsis,
        'genres': genres,
        'siteUrl': site_url,
        'source': 'anilist',
    }


def _fetch_anilist_ranking(
    ranking: str,
    *,
    min_items: int = DEFAULT_MIN_ITEMS,
    max_pages: int = 3,
    on_page: Callable[[list[dict[str, Any]], int, bool], None] | None = None,
    timeout: float = TIMEOUT,
) -> list[dict[str, Any]]:
    """Fallback ranking fetch via AniList GraphQL when Jikan is unreachable."""
    sort_key = 'SCORE_DESC' if ranking == RANKING_TOP else 'POPULARITY_DESC'
    collected: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    page_limit = ANILIST_PAGE_LIMIT
    pages_needed = max(1, min(int(max_pages), 4))

    for page_num in range(1, pages_needed + 1):
        payload = json.dumps({
            'query': _ANILIST_RANKING_QUERY,
            'variables': {'page': page_num, 'perPage': page_limit, 'sort': [sort_key]},
        }).encode('utf-8')
        request = Request(
            ANILIST_API_URL,
            data=payload,
            headers={
                'Content-Type': 'application/json',
                'Accept': 'application/json',
                'User-Agent': 'AnimeNyaa/1.0 (popular anime rankings)',
            },
            method='POST',
        )
        try:
            with urlopen(request, timeout=timeout) as response:
                data = json.loads(response.read(4_000_000).decode('utf-8'))
        except (HTTPError, TimeoutError, URLError, OSError, ValueError) as error:
            if page_num == 1:
                raise RuntimeError('Serviços de ranking indisponíveis no momento.') from error
            break

        page_data = ((data or {}).get('data') or {}).get('Page') or {}
        media_list = page_data.get('media') or []
        for raw in media_list:
            normalized = _normalize_anilist_entry(
                raw,
                rank=len(collected) + 1,
                ranking=ranking,
            )
            if normalized is None:
                continue
            key = normalized['mal_id']
            if key not in seen_ids:
                seen_ids.add(key)
                collected.append(normalized)

        page_info = page_data.get('pageInfo') or {}
        has_next_api = bool(page_info.get('hasNextPage'))
        need_more = len(collected) < min_items and page_num < pages_needed
        has_more = has_next_api and need_more

        if on_page is not None:
            on_page([dict(item) for item in collected], page_num, has_more)

        if not has_more:
            break

    return collected


def fetch_ranking(
    ranking: str = RANKING_TOP,
    *,
    min_items: int = DEFAULT_MIN_ITEMS,
    max_pages: int = DEFAULT_MAX_PAGES,
    limit: int = PAGE_LIMIT,
    force_refresh: bool = False,
    on_page: Callable[[list[dict[str, Any]], int, bool], None] | None = None,
    cache_ttl: float = CACHE_TTL,
    request_interval: float = REQUEST_INTERVAL,
    timeout: float = TIMEOUT,
    max_retries: int = MAX_RETRIES,
) -> list[dict[str, Any]]:
    """Fetch 100+ deduplicated MAL anime entries with caching and incremental page callbacks.

    When *on_page* is provided, it is invoked after each fetched page with
    ``(accumulated_items, page_number, has_more)`` so the UI can render page 1 immediately.
    """
    _validate_ranking(ranking)
    if not force_refresh:
        cached = get_cached_ranking(ranking, cache_ttl=cache_ttl)
        if cached is not None and len(cached) >= min_items:
            if on_page is not None:
                on_page(list(cached), 1, False)
            return cached

    # Primary source: official MyAnimeList topanime.php (50 entries per page).
    try:
        mal_items = _fetch_mal_ranking(
            ranking,
            min_items=min_items,
            on_page=on_page,
            request_interval=request_interval,
            timeout=timeout,
        )
    except RuntimeError:
        mal_items = []
    if mal_items:
        now = time.time()
        with _cache_lock:
            _memory_cache[ranking] = (now, [dict(item) for item in mal_items])
        _write_disk_cache(ranking, mal_items, now)
        return [dict(item) for item in mal_items]

    collected: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    completed = True

    for page_num in range(1, max(1, int(max_pages)) + 1):
        if page_num > 1 and request_interval > 0:
            time.sleep(request_interval)
        try:
            page_items, page_info = fetch_page(
                ranking,
                page_num,
                limit=limit,
                timeout=timeout,
                max_retries=max_retries,
            )
        except RuntimeError:
            if page_num == 1:
                stale = get_cached_ranking(ranking, allow_stale=True)
                if stale:
                    if on_page is not None:
                        on_page(list(stale), 1, False)
                    return stale
                try:
                    fallback = _fetch_anilist_ranking(
                        ranking,
                        min_items=min_items,
                        on_page=on_page,
                        timeout=timeout,
                    )
                except RuntimeError:
                    fallback = []
                if fallback:
                    now = time.time()
                    with _cache_lock:
                        _memory_cache[ranking] = (now, [dict(item) for item in fallback])
                    _write_disk_cache(ranking, fallback, now)
                    return [dict(item) for item in fallback]
                raise
            completed = False
            break

        for entry in page_items:
            mal_id = entry['mal_id']
            if mal_id not in seen_ids:
                seen_ids.add(mal_id)
                collected.append(entry)

        has_next_api = bool(page_info.get('hasNextPage'))
        need_more = len(collected) < min_items and page_num < max_pages
        has_more = has_next_api and need_more

        if on_page is not None:
            on_page([dict(item) for item in collected], page_num, has_more)

        if not has_more:
            break

    if collected and completed:
        now = time.time()
        with _cache_lock:
            _memory_cache[ranking] = (now, [dict(item) for item in collected])
        _write_disk_cache(ranking, collected, now)

    return [dict(item) for item in collected]


def fetch_top_rated(
    *,
    min_items: int = DEFAULT_MIN_ITEMS,
    max_pages: int = DEFAULT_MAX_PAGES,
    force_refresh: bool = False,
    on_page: Callable[[list[dict[str, Any]], int, bool], None] | None = None,
) -> list[dict[str, Any]]:
    """Fetch 100+ top-rated MyAnimeList anime entries sorted by score."""
    return fetch_ranking(
        RANKING_TOP,
        min_items=min_items,
        max_pages=max_pages,
        force_refresh=force_refresh,
        on_page=on_page,
    )


def fetch_most_popular(
    *,
    min_items: int = DEFAULT_MIN_ITEMS,
    max_pages: int = DEFAULT_MAX_PAGES,
    force_refresh: bool = False,
    on_page: Callable[[list[dict[str, Any]], int, bool], None] | None = None,
) -> list[dict[str, Any]]:
    """Fetch 100+ most-popular MyAnimeList anime entries sorted by popularity."""
    return fetch_ranking(
        RANKING_POPULAR,
        min_items=min_items,
        max_pages=max_pages,
        force_refresh=force_refresh,
        on_page=on_page,
    )
