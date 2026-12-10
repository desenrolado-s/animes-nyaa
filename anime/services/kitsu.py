"""Kitsu JSON:API client for episode titles and episode thumbnail covers."""
import json
import re
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

API_URL = 'https://kitsu.io/api/edge'
PAGE_LIMIT = 20
DEFAULT_MAX_PAGES = 5


def _get_json(url, timeout=10):
    request = Request(
        url,
        headers={
            'User-Agent': 'AnimeNyaa/1.0 (episode metadata lookup)',
            'Accept': 'application/vnd.api+json',
        },
    )
    with urlopen(request, timeout=timeout) as response:
        return json.loads(response.read(2_000_000).decode('utf-8'))


def _normalize_title(text):
    return re.sub(r'[^a-z0-9]+', ' ', (text or '').lower()).strip()


def _lookup_mapping(external_site, external_id, timeout=10):
    if not external_id:
        return None
    url = f'{API_URL}/mappings?' + urlencode({
        'filter[externalSite]': external_site,
        'filter[externalId]': str(external_id),
        'include': 'item',
    })
    data = _get_json(url, timeout=timeout)
    for item in data.get('included') or []:
        if item.get('type') == 'anime' and item.get('id'):
            return str(item['id'])
    return None


def _search_kitsu_id(titles, timeout=10):
    if not titles:
        return None
    candidates = []
    if isinstance(titles, dict):
        for key in ('english', 'romaji', 'native'):
            value = titles.get(key)
            if isinstance(value, str) and value.strip():
                candidates.append(value.strip())
    elif isinstance(titles, (list, tuple)):
        candidates = [str(t).strip() for t in titles if str(t).strip()]
    candidates = list(dict.fromkeys(candidates))
    if not candidates:
        return None

    norm_targets = {_normalize_title(t) for t in candidates if _normalize_title(t)}
    for query in candidates[:2]:
        url = f'{API_URL}/anime?' + urlencode({'filter[text]': query, 'page[limit]': 5})
        data = _get_json(url, timeout=timeout)
        for item in data.get('data') or []:
            attrs = item.get('attributes') or {}
            item_titles = [attrs.get('canonicalTitle') or '']
            raw_titles = attrs.get('titles') or {}
            if isinstance(raw_titles, dict):
                item_titles.extend(str(v) for v in raw_titles.values() if v)
            if any(_normalize_title(t) in norm_targets for t in item_titles if t):
                return str(item['id'])
    return None


def resolve_kitsu_id(anilist_id=None, mal_id=None, titles=None, timeout=10):
    """Resolve a Kitsu anime ID via AniList mapping, MAL mapping, or title match."""
    for site, ext_id in (('anilist/anime', anilist_id), ('myanimelist/anime', mal_id)):
        if ext_id:
            try:
                kitsu_id = _lookup_mapping(site, ext_id, timeout=timeout)
                if kitsu_id:
                    return kitsu_id
            except (HTTPError, OSError, ValueError):
                pass
    try:
        return _search_kitsu_id(titles, timeout=timeout)
    except (HTTPError, OSError, ValueError):
        return None


def _episode_title(attributes, number):
    candidates = [attributes.get('canonicalTitle')]
    raw_titles = attributes.get('titles') or {}
    if isinstance(raw_titles, dict):
        for key in ('en_us', 'en', 'en_jp', 'ja_jp'):
            candidates.append(raw_titles.get(key))
    for value in candidates:
        if isinstance(value, str):
            text = value.strip()
            if text and not re.fullmatch(rf'episode\s*0*{int(number)}', text, re.IGNORECASE):
                return text
    return ''


def _episode_thumbnail(attributes):
    thumb = attributes.get('thumbnail')
    if not isinstance(thumb, dict):
        return ''
    for key in ('small', 'medium', 'tiny', 'large', 'original'):
        url = thumb.get(key)
        if isinstance(url, str) and url.strip().startswith(('http://', 'https://')):
            return url.strip()
    return ''


def _episode_airdate(attributes):
    raw = attributes.get('airdate')
    if isinstance(raw, str) and re.match(r'^\d{4}-\d{2}-\d{2}', raw.strip()):
        return raw.strip()[:10]
    return ''


def get_episode_metadata(anilist_id=None, mal_id=None, titles=None, max_pages=DEFAULT_MAX_PAGES):
    """Return ({episode_number: title}, {episode_number: cover_url}) from Kitsu."""
    ep_titles, ep_covers, _ep_dates = get_episode_metadata_full(
        anilist_id=anilist_id, mal_id=mal_id, titles=titles, max_pages=max_pages,
    )
    return ep_titles, ep_covers


def get_episode_metadata_full(anilist_id=None, mal_id=None, titles=None, max_pages=DEFAULT_MAX_PAGES):
    """Return (titles, covers, airdates) dicts keyed by episode number from Kitsu."""
    kitsu_id = resolve_kitsu_id(anilist_id=anilist_id, mal_id=mal_id, titles=titles)
    if not kitsu_id:
        return {}, {}, {}

    ep_titles = {}
    ep_covers = {}
    ep_dates = {}
    next_url = f'{API_URL}/anime/{kitsu_id}/episodes?' + urlencode({
        'page[limit]': PAGE_LIMIT,
        'page[offset]': 0,
    })
    pages = 0
    while next_url and pages < max_pages:
        try:
            result = _get_json(next_url)
        except Exception:
            break
        for record in result.get('data') or []:
            attrs = record.get('attributes') or {}
            number = attrs.get('number')
            if not isinstance(number, int) or number < 1:
                rel = attrs.get('relativeNumber')
                number = rel if isinstance(rel, int) and rel > 0 else None
            if not number:
                continue
            title = _episode_title(attrs, number)
            if title and number not in ep_titles:
                ep_titles[number] = title
            cover = _episode_thumbnail(attrs)
            if cover and number not in ep_covers:
                ep_covers[number] = cover
            airdate = _episode_airdate(attrs)
            if airdate and number not in ep_dates:
                ep_dates[number] = airdate
        next_url = (result.get('links') or {}).get('next')
        pages += 1
    return ep_titles, ep_covers, ep_dates
