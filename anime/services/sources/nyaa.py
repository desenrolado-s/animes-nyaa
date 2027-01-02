"""Small HTML client for the public Nyaa search page."""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from html.parser import HTMLParser
import re
import time
from typing import Any
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

from .models import BatchItem


_VOID_HTML_TAGS = frozenset({
    'area', 'base', 'br', 'col', 'embed', 'hr', 'img',
    'input', 'link', 'meta', 'param', 'source', 'track', 'wbr',
})


class _SearchParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[BatchItem] = []
        self.row: dict[str, Any] | None = None
        self.cell: int | None = None
        self.anchor: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_dict = dict(attrs)
        if tag == 'tr':
            self.row = {
                'title': '', 'magnet': '', 'seeders': '', 'leechers': '',
                'downloads': '', 'size': '', 'date': '',
            }
            self.cell = None
            return
        row = self.row
        if row is None:
            return
        if tag == 'td':
            cells = row.setdefault('_cells', [])
            self.cell = len(cells)
            cells.append('')
        elif tag == 'a':
            href = attrs_dict.get('href') or ''
            classes = set((attrs_dict.get('class') or '').split())
            if href.startswith('magnet:'):
                row['magnet'] = href
            elif href.startswith('/download/') and href.endswith('.torrent'):
                row['torrent_url'] = f'https://nyaa.si{href}'
            elif (
                self.cell == 1
                and href.startswith('/view/')
                and '#comments' not in href
                and 'comments' not in classes
            ):
                self.anchor = 'title'

    def handle_data(self, data: str) -> None:
        row = self.row
        if row is None:
            return
        data = data.strip()
        if not data:
            return
        if self.anchor == 'title':
            row['title'] += data
        elif self.cell is not None:
            cells = row['_cells']
            cells[self.cell] += (' ' if cells[self.cell] else '') + data

    def handle_endtag(self, tag: str) -> None:
        if tag == 'a':
            self.anchor = None
            return
        row = self.row
        if tag == 'tr' and row is not None:
            cells = row.pop('_cells', [])
            # Nyaa columns: category, name, links, size, date, seeders, leechers, completed.
            for key, index in [('size', 3), ('date', 4), ('seeders', 5), ('leechers', 6), ('downloads', 7)]:
                if index < len(cells):
                    row[key] = cells[index]
            if row['title'] and row['magnet']:
                self.rows.append(BatchItem.from_mapping(row))
            self.row = self.cell = None


class _ViewParser(HTMLParser):
    _META_LABELS = {
        'date': 'date',
        'seeders': 'seeders',
        'leechers': 'leechers',
        'file size': 'size',
        'completed': 'downloads',
    }

    def __init__(self) -> None:
        super().__init__()
        self.row: dict[str, str] = {
            'title': '', 'magnet': '', 'seeders': '', 'leechers': '',
            'downloads': '', 'size': '', 'date': '', 'description': '',
        }
        self._in_title = False
        self._title_depth = 0
        self._title_parts: list[str] = []
        self._in_label = False
        self._label_depth = 0
        self._label_parts: list[str] = []
        self._pending_key: str | None = None
        self._in_value = False
        self._value_depth = 0
        self._value_parts: list[str] = []
        self._in_description = False
        self._description_depth = 0
        self._description_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_dict = dict(attrs)
        classes = set((attrs_dict.get('class') or '').split())
        is_void = tag in _VOID_HTML_TAGS

        if self._in_description and not is_void:
            self._description_depth += 1
        elif tag == 'div' and attrs_dict.get('id') == 'torrent-description' and not self.row['description']:
            self._in_description = True
            self._description_depth = 1
            self._description_parts = []

        if self._in_title and not is_void:
            self._title_depth += 1
        elif tag == 'h3' and 'panel-title' in classes and not self.row['title']:
            self._in_title = True
            self._title_depth = 1
            self._title_parts = []

        if self._in_label and not is_void:
            self._label_depth += 1
        elif tag == 'div' and 'col-md-1' in classes:
            self._in_label = True
            self._label_depth = 1
            self._label_parts = []

        if self._in_value and not is_void:
            self._value_depth += 1
        elif tag == 'div' and 'col-md-5' in classes and self._pending_key:
            self._in_value = True
            self._value_depth = 1
            self._value_parts = []

        if tag == 'a':
            href = attrs_dict.get('href', '')
            if href.startswith('magnet:') and not self.row['magnet']:
                self.row['magnet'] = href
            elif href.startswith('/download/') and href.endswith('.torrent') and not self.row.get('torrent_url'):
                self.row['torrent_url'] = f'https://nyaa.si{href}'

    def handle_data(self, data: str) -> None:
        if self._in_description:
            self._description_parts.append(data)
        if self._in_title:
            self._title_parts.append(data)
        if self._in_label:
            self._label_parts.append(data)
        if self._in_value:
            self._value_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in _VOID_HTML_TAGS:
            return
        if self._in_description:
            self._description_depth -= 1
            if self._description_depth == 0:
                self._in_description = False
                self.row['description'] = ''.join(self._description_parts).strip()
        if self._in_title:
            self._title_depth -= 1
            if self._title_depth == 0:
                self._in_title = False
                self.row['title'] = re.sub(r'\s+', ' ', ''.join(self._title_parts)).strip()
        if self._in_label:
            self._label_depth -= 1
            if self._label_depth == 0:
                self._in_label = False
                label = re.sub(r'\s+', ' ', ''.join(self._label_parts)).strip().rstrip(':').lower()
                key = self._META_LABELS.get(label)
                self._pending_key = key if (key and not self.row[key]) else None
        if self._in_value:
            self._value_depth -= 1
            if self._value_depth == 0:
                self._in_value = False
                if self._pending_key:
                    self.row[self._pending_key] = re.sub(r'\s+', ' ', ''.join(self._value_parts)).strip()
                    self._pending_key = None


def _fetch_html(url: str) -> str:
    request = Request(url, headers={'User-Agent': 'AnimeNyaa/1.0 (desktop app)'})
    with urlopen(request, timeout=20) as response:
        return response.read(3_000_000).decode('utf-8', errors='replace')


def parse_view_url(query: str | None) -> str | None:
    """Return a canonical Nyaa view URL if query points to a nyaa.si torrent page."""
    text = (query or '').strip()
    if not text:
        return None
    if not re.match(r'^https?://', text, re.IGNORECASE):
        if re.match(r'^(?:www\.)?nyaa\.si/', text, re.IGNORECASE):
            text = f'https://{text}'
        else:
            return None
    parsed = urlparse(text)
    if parsed.scheme.lower() not in ('http', 'https'):
        return None
    if (parsed.hostname or '').lower() not in ('nyaa.si', 'www.nyaa.si'):
        return None
    match = re.fullmatch(r'/(?:view/(\d+)|download/(\d+)\.torrent)/?', parsed.path)
    if not match:
        return None
    torrent_id = match.group(1) or match.group(2)
    return f'https://nyaa.si/view/{torrent_id}'


_DESCRIPTION_CACHE: dict[str, str] = {}


def fetch_view(url: str) -> BatchItem:
    """Fetch a single torrent entry from a Nyaa /view/<id> page."""
    canonical = parse_view_url(url)
    if not canonical:
        raise ValueError('Link do Nyaa inválido.')
    content = _fetch_html(canonical)
    parser = _ViewParser()
    parser.feed(content)
    if not parser.row['title'] or not parser.row['magnet']:
        raise ValueError('Não foi possível obter o torrent deste link do Nyaa.')
    torrent_id = canonical.rsplit('/', 1)[-1]
    parser.row.setdefault('torrent_url', f'https://nyaa.si/download/{torrent_id}.torrent')
    if parser.row.get('description'):
        _DESCRIPTION_CACHE[canonical] = parser.row['description']
    return BatchItem.from_mapping(parser.row)


def fetch_description(url: str) -> str:
    """Fetch and cache the raw Markdown description from a Nyaa /view/<id> page."""
    canonical = parse_view_url(url)
    if not canonical:
        raise ValueError('Link do Nyaa inválido.')
    if canonical in _DESCRIPTION_CACHE:
        return _DESCRIPTION_CACHE[canonical]
    content = _fetch_html(canonical)
    parser = _ViewParser()
    parser.feed(content)
    desc = parser.row.get('description', '')
    _DESCRIPTION_CACHE[canonical] = desc
    return desc


def search(query: str, category: str = '1_0', limit: int = 50) -> list[BatchItem]:
    query = query.strip()
    if not query:
        return []
    url = 'https://nyaa.si/?' + urlencode({'f': '0', 'c': category, 'q': query, 's': 'seeders', 'o': 'desc'})
    content = _fetch_html(url)
    parser = _SearchParser()
    parser.feed(content)
    return parser.rows[:limit]


TRUSTED_GROUPS = ('erai-raws', 'feibanyama')
_TRUSTED_GROUP_PATTERN = re.compile(
    r'(?:^|[\[\(\s])(?:erai[ ._-]*raws|feibanyama)(?:[\]\)\s]|$)',
    re.IGNORECASE,
)


def is_trusted_group(title: str) -> bool:
    """Check if the release title belongs to a trusted release group tag."""
    if not title:
        return False
    return bool(_TRUSTED_GROUP_PATTERN.search(title))


BR_FANSUBS = (
    'seicher',
    'proxy fansub',
    'mdan',
    'punch',
    'punchsub',
    'animestc',
    'hacchi',
    'hacchi fansubs',
    'omoshiroi',
    'moshi moshi',
    'shakaw',
    'kyuubi',
    'anbient',
    'fenixfansub',
    'fênixfansub',
)
_BR_TAG_CONTENT_RE = re.compile(r'[\[\(]([^\[\]\(\)]+)[\]\)]')
_BR_GROUP_TOKEN_RE = re.compile(
    r'(?:^|[&+/])\s*(?:'
    r'seicher(?:[ ._-]*fansub)?'
    r'|proxy[ ._-]*fansub'
    r'|mdan(?:[ ._-]*fansub)?'
    r'|punch!?[ ._-]*(?:fansub|sub)?'
    r'|animes?tc'
    r'|hacchi(?:[ ._-]*fansubs?)?'
    r'|omoshiroi(?:[ ._-]*fansub)?'
    r'|moshi[ ._-]*moshi(?:[ ._-]*subs?)?'
    r'|shakaw'
    r'|kyuubi(?:[ ._-]*fansub)?'
    r'|anbient'
    r'|f[eê]nix[ ._-]*fansub'
    r')\s*(?=$|[&+/])',
    re.IGNORECASE,
)


def is_br_fansub(title: str) -> bool:
    """Return True if the release carries a bracketed/parenthesized BR fansub tag."""
    if not title:
        return False
    return any(_BR_GROUP_TOKEN_RE.search(tag) for tag in _BR_TAG_CONTENT_RE.findall(title))


_NF_SOURCE_RE = re.compile(r'(?:^|[^a-zA-Z0-9])NF(?=$|[^a-zA-Z0-9])')
_NETFLIX_SOURCE_RE = re.compile(r'\bNetflix\b', re.IGNORECASE)
_CR_SOURCE_RE = re.compile(r'(?:^|[^a-zA-Z0-9])(?:CR|CRUN)(?=$|[^a-zA-Z0-9])')
_CRUNCHYROLL_SOURCE_RE = re.compile(r'\bCrunchyroll\b', re.IGNORECASE)
_DSNP_SOURCE_RE = re.compile(r'(?:^|[^a-zA-Z0-9])DSNP(?=$|[^a-zA-Z0-9])')
_DISNEY_SOURCE_RE = re.compile(r'\bDisney(?:\+|\s+Plus\b)', re.IGNORECASE)
_AMZN_SOURCE_RE = re.compile(r'(?:^|[^a-zA-Z0-9])AMZN(?=$|[^a-zA-Z0-9])')
_AMAZON_SOURCE_RE = re.compile(r'\b(?:Amazon|Prime\s+Video)\b', re.IGNORECASE)
_ATVP_SOURCE_RE = re.compile(r'(?:^|[^a-zA-Z0-9])ATVP(?=$|[^a-zA-Z0-9])')
_APPLE_TV_SOURCE_RE = re.compile(r'\bApple\s*TV(?:\+|\s+Plus\b)', re.IGNORECASE)
_MAX_SOURCE_RE = re.compile(r'(?:^|[^a-zA-Z0-9])(?:MAX|HMAX)(?=$|[^a-zA-Z0-9])')
_HBOMAX_SOURCE_RE = re.compile(r'\bHBO\s*Max\b', re.IGNORECASE)
_PCOK_SOURCE_RE = re.compile(r'(?:^|[^a-zA-Z0-9])PCOK(?=$|[^a-zA-Z0-9])')
_PEACOCK_SOURCE_RE = re.compile(r'\bPeacock\b', re.IGNORECASE)
_PMTP_SOURCE_RE = re.compile(r'(?:^|[^a-zA-Z0-9])PMTP(?=$|[^a-zA-Z0-9])')
_PARAMOUNT_SOURCE_RE = re.compile(r'\bParamount(?:\+|\s+Plus\b)', re.IGNORECASE)
_HULU_SOURCE_RE = re.compile(r'(?:^|[^a-zA-Z0-9])HULU(?=$|[^a-zA-Z0-9])', re.IGNORECASE)

_STREAMING_SOURCE_PATTERNS: tuple[tuple[str, tuple[re.Pattern[str], ...]], ...] = (
    ('NF', (_NF_SOURCE_RE, _NETFLIX_SOURCE_RE)),
    ('CR', (_CR_SOURCE_RE, _CRUNCHYROLL_SOURCE_RE)),
    ('DSNP', (_DSNP_SOURCE_RE, _DISNEY_SOURCE_RE)),
    ('AMZN', (_AMZN_SOURCE_RE, _AMAZON_SOURCE_RE)),
    ('ATVP', (_ATVP_SOURCE_RE, _APPLE_TV_SOURCE_RE)),
    ('MAX', (_MAX_SOURCE_RE, _HBOMAX_SOURCE_RE)),
    ('PCOK', (_PCOK_SOURCE_RE, _PEACOCK_SOURCE_RE)),
    ('PMTP', (_PMTP_SOURCE_RE, _PARAMOUNT_SOURCE_RE)),
    ('HULU', (_HULU_SOURCE_RE,)),
)


def streaming_sources(title: str) -> list[str]:
    """Return streaming source tags detected in a release title."""
    if not title:
        return []
    return [
        code
        for code, patterns in _STREAMING_SOURCE_PATTERNS
        if any(pattern.search(title) for pattern in patterns)
    ]


def sort_releases_by_trusted(rows: Sequence[BatchItem]) -> list[BatchItem]:
    """Sort releases keeping trusted groups at the top, preserving seeders/original order."""
    def _rank(item: BatchItem) -> int:
        return 0 if is_trusted_group(item.title) else 1

    return sorted(rows, key=_rank)


_BATCH_TITLE_RE = re.compile(
    r'\b(batch|complete|season|collection|series\s+pack)\b'
    r'|(?<![S\d])\d{1,3}\s*[-~–]\s*\d{1,3}(?!\d)'
    r'|\b\d{1,3}\s+episodes\b'
    r'|(?:^|[^a-zA-Z0-9])(?:S0*\d{1,2}[ ._-]*)?E(?:P)?0*\d{1,3}\s*[-~–]\s*E(?:P)?0*\d{1,3}(?!\d)'
    r'|(?:^|[^a-zA-Z0-9])S0*\d{1,2}\s*[-~–]\s*S0*\d{1,2}(?!\d)',
    re.IGNORECASE,
)
_SEASON_PACK_RE = re.compile(r'(?:^|[^a-zA-Z0-9])S0*\d{1,2}(?=$|[^a-zA-Z0-9])', re.IGNORECASE)
_SINGLE_EPISODE_RE = re.compile(
    r'(?:^|[^a-zA-Z0-9])(?:'
    r'S0*\d{1,2}[ ._-]*E(?:P)?[ ._-]*\d+'
    r'|(?:EP(?:ISODE)?|E)[ ._-]*\d+'
    r'|S0*\d{1,2}\s*[-~–:]\s*0*\d{1,3}(?:v\d+)?(?!\.\d)(?=$|[\s._\-\[\)\]])'
    r'|S0*\d{1,2}[ ._]+0*\d{1,3}(?:v\d+)?(?!\.\d)(?=$|[\s._\-\[\)\]])'
    r')(?!\d)',
    re.IGNORECASE,
)


def is_batch_title(title: str) -> bool:
    if not title:
        return False
    if _BATCH_TITLE_RE.search(title):
        return True
    return bool(_SEASON_PACK_RE.search(title) and not _SINGLE_EPISODE_RE.search(title))


_SIZE_RE = re.compile(r'^\s*(\d+(?:\.\d+)?)\s*([KMGT]?i?B)\s*$', re.IGNORECASE)
_SIZE_UNIT_TO_GIB = {
    'b': 1.0 / (1024 ** 3),
    'kb': 1000.0 / (1024 ** 3),
    'kib': 1.0 / (1024 ** 2),
    'mb': (1000.0 ** 2) / (1024 ** 3),
    'mib': 1.0 / 1024.0,
    'gb': (1000.0 ** 3) / (1024 ** 3),
    'gib': 1.0,
    'tb': (1000.0 ** 4) / (1024 ** 3),
    'tib': 1024.0,
}
_BD_PACK_RE = re.compile(
    r'(?:^|[^a-zA-Z0-9])(?:bd(?:rip|mv|remux|\d{3,4}p)?|blu[ ._-]?ray)(?=$|[^a-zA-Z0-9])',
    re.IGNORECASE,
)
_FIN_TAG_RE = re.compile(r'[\[\(]\s*fin(?:al)?\s*[\]\)]', re.IGNORECASE)
_BARE_EPISODE_RE = re.compile(
    r'(?:\s[-–—]\s*0*\d{1,3}(?:v\d+)?(?=\s*[\[\(]|\.(?:mkv|mp4|avi)\b|$)'
    r'|\s0*\d{1,3}(?:v\d+)?(?=\s*[\[\(])'
    r'|\.(?:mkv|mp4|avi)$)',
    re.IGNORECASE,
)
_MULTI_VOL_RE = re.compile(
    r'(?:^|[^a-zA-Z0-9])vol\.?\s*0*\d{1,2}\s*[-~–]\s*(?:vol\.?\s*)?0*\d{1,2}(?=$|[^a-zA-Z0-9])',
    re.IGNORECASE,
)
_SINGLE_VOL_RE = re.compile(
    r'(?:^|[^a-zA-Z0-9])vol\.?\s*0*\d{1,2}(?=$|[^a-zA-Z0-9])',
    re.IGNORECASE,
)
_BD_PACK_MIN_GIB = 2.0


def parse_size_gib(size_text: str | None) -> float:
    """Parse a Nyaa size string (e.g. '4.5 GiB', '900 MiB') into GiB, or 0.0."""
    match = _SIZE_RE.match(str(size_text or ''))
    if not match:
        return 0.0
    value = float(match.group(1))
    unit = match.group(2).lower()
    return value * _SIZE_UNIT_TO_GIB.get(unit, 0.0)


def is_likely_batch_release(item: BatchItem) -> bool:
    """Return True for explicit batch titles and multi-GiB BD/Fin packs without episode numbers."""
    title = item.title or ''
    if not title:
        return False
    if is_batch_title(title):
        return True
    if _SINGLE_EPISODE_RE.search(title) or _BARE_EPISODE_RE.search(title):
        return False
    if _SINGLE_VOL_RE.search(title) and not _MULTI_VOL_RE.search(title):
        return False
    if (_BD_PACK_RE.search(title) or _FIN_TAG_RE.search(title)) and parse_size_gib(item.size) >= _BD_PACK_MIN_GIB:
        return True
    return False


def season_number_from_title(title: str | None) -> int | None:
    """Return an explicit season number from a catalogue title, if present."""
    if not title:
        return None
    match = re.search(r'\b0*(\d{1,2})(?:st|nd|rd|th)[ ._-]*season\b', title, re.IGNORECASE)
    if not match:
        match = re.search(r'\bseason(?:[ ._]+|-(?!\s))?0*(\d{1,2})\b', title, re.IGNORECASE)
    if not match:
        match = re.search(r'(?:^|\s)S0*(\d{1,2})(?=$|\s)', title, re.IGNORECASE)
    return int(match.group(1)) if match else None


def strip_season_from_title(title: str | None) -> str:
    """Remove a season label (and any subtitle trailing a Season tag) for Nyaa search."""
    text = str(title or '')
    cleaned = re.sub(
        r'\s*(?:[-:–—]\s*)?(?:'
        r'(?:season[ ._-]*0*\d{1,2}|\d{1,2}(?:st|nd|rd|th)[ ._-]*season|S0*\d{1,2})'
        r'(?:\s*[-:–—].*)?'
        r')\s*$',
        '', text, flags=re.IGNORECASE,
    )
    if cleaned == text:
        return text.strip()
    return re.sub(r'\s*[-:–—]+\s*$', '', cleaned).strip()


def is_movie_media(media: Mapping[str, Any] | None) -> bool:
    """Return True when an AniList media dict represents a movie."""
    if not isinstance(media, Mapping):
        return False
    return str(media.get('format') or '').strip().upper() == 'MOVIE'


def _normalize_search_title(title: Any) -> str:
    """Normalize typographic quotes/apostrophes so Nyaa text queries match ASCII titles."""
    return (
        str(title or '')
        .replace('\u2018', "'")
        .replace('\u2019', "'")
        .replace('\u201c', '"')
        .replace('\u201d', '"')
        .strip()
    )


def _movie_subtitle_fallback(title: str) -> str:
    """Extract a distinctive subtitle after ':' for long franchise movie titles."""
    if ':' not in title:
        return ''
    subtitle = title.split(':', 1)[1].strip()
    if len(subtitle) >= 8 or len(subtitle.split()) >= 2:
        return subtitle
    return ''


def build_batch_query_sets(
    titles: Iterable[str] | None,
    fallback_query: str = '',
    *,
    is_movie: bool = False,
) -> list[list[str]]:
    """Build prioritized Nyaa batch query variants for an anime's candidate titles."""
    unique_titles = [_normalize_search_title(t) for t in (titles or ()) if _normalize_search_title(t)]
    unique_titles = list(dict.fromkeys(unique_titles))
    fallback = _normalize_search_title(fallback_query)
    if not unique_titles and fallback:
        unique_titles = [fallback]
    if is_movie:
        query_groups = [[title] for title in unique_titles]
        for title in unique_titles:
            subtitle = _movie_subtitle_fallback(title)
            if subtitle and subtitle not in unique_titles:
                query_groups.append([subtitle])
        return query_groups
    seasons = [season_number_from_title(title) for title in unique_titles]
    season = next((value for value in seasons if value is not None), None)
    season_num = season if season is not None else 1
    season_tags = list(dict.fromkeys([f'S{season_num:02d}', f'S{season_num}']))
    query_groups = []
    for title in unique_titles:
        base = strip_season_from_title(title) or title
        terms = [f'{title} batch', f'{title} complete', f'{title} season']
        terms.extend(f'{base} {tag}' for tag in season_tags)
        terms.extend((f'{title} BD', title))
        query_groups.append(list(dict.fromkeys(terms)))
    return query_groups


SEARCH_DELAY_SECONDS = 0.25


def search_batches_for_queries(
    query_sets: Sequence[Sequence[str]],
    category: str = '1_0',
    *,
    edited: bool = False,
    is_movie: bool = False,
    limit: int = 50,
    delay: float = SEARCH_DELAY_SECONDS,
) -> tuple[list[BatchItem], list[str]]:
    """Run all batch queries sequentially with a delay and deduplicate by magnet."""
    rows: list[BatchItem] = []
    searched: list[str] = []
    seen: set[str] = set()
    for queries in query_sets:
        for search_query in queries:
            if searched and delay > 0:
                time.sleep(delay)
            searched.append(search_query)
            for result in search(search_query, category=category, limit=limit):
                batch = is_likely_batch_release(result)
                if not edited and not is_movie and not batch:
                    continue
                result.is_batch = True
                if result.magnet not in seen:
                    seen.add(result.magnet)
                    rows.append(result)
    return sort_releases_by_trusted(rows), searched


_EPISODE_TECH_NOISE_RE = re.compile(
    r'[\[(][0-9A-Fa-f]{8}[\])]'
    r'|[\[(]\s*(?:19|20)\d{2}\s*[\])]'
    r'|(?<![a-zA-Z0-9])(?:x\.?|h\.?)26[45](?:[-_]?(?:8|10|12)b(?:it)?)?(?![a-zA-Z0-9])'
    r'|(?<![a-zA-Z0-9])(?:av1|vp9|hevc(?:[-_]?(?:8|10|12)b(?:it)?)?|avc|mp3|mp4|mkv|m2ts)(?![a-zA-Z0-9])'
    r'|(?<![a-zA-Z0-9])(?:divx|xvid)\s*\d+(?:\.\d+)*(?![a-zA-Z0-9])'
    r'|(?<![a-zA-Z0-9])(?:\d+x?)?(?:flac|opus|aac|e-?ac-?3|ac-?3|ddp?|dts(?:-?hd(?:\s*ma)?)?|truehd|lpcm|alac)(?:x\d+|[-_\s]*\d\.\d|\d(?:\.\d)?)?(?![a-zA-Z0-9])'
    r'|(?<![a-zA-Z0-9])(?:ma(?:in)?(?:444)?[-_]?\d{1,2}p?|hi(?:10|444)p{0,2}|yuv\d{3}p\d{0,2}|hdr10\+?)(?![a-zA-Z0-9])'
    r'|(?<![a-zA-Z0-9])\d{1,2}-?bit(?![a-zA-Z0-9])'
    r'|(?<![a-zA-Z0-9])(?:8|10|12)b(?=\s*[\])]|[_ .\-]+(?:flac|aac|opus|ac3|eac3|dts|hevc|x26|av1|1080|720|2160))'
    r'|(?<!\d)\d{3,4}\s*[x×]\s*\d{3,4}[pi]?(?!\d)'
    r'|(?<!\d)\d{3,4}[pi](?![a-zA-Z0-9])'
    r'|(?<![a-zA-Z0-9])\d{2,4}k(?:bps)?(?![a-zA-Z0-9])'
    r'|(?<![a-zA-Z0-9])(?:23\.976|24|25|29\.97|30|50|59\.94|60|120)fps(?![a-zA-Z0-9])'
    r'|(?<![a-zA-Z0-9])4K(?![a-zA-Z0-9])'
    r'|(?<![a-zA-Z0-9])v\d(?![a-zA-Z0-9])'
    r'|(?<![a-zA-Z0-9])\d\.\d(?![a-zA-Z0-9])',
    re.IGNORECASE,
)


def matches_episode(title: str, number: int | str, season: int | None = None) -> bool:
    number = int(number)
    reversed_season_episode = re.search(
        r'\bE(?:P)?0*(\d{1,4})[ ._-]*S0*(\d{1,2})(?!\d)', title, re.IGNORECASE,
    )
    if reversed_season_episode:
        return (int(reversed_season_episode.group(1)) == number and
                (season is None or int(reversed_season_episode.group(2)) == season))
    season_episode = re.search(
        r'\bS0*(\d{1,2})[ ._-]*E(?:P)?[ ._-]*0*(\d{1,4})(?!\d)',
        title, re.IGNORECASE,
    )
    if season_episode:
        return (int(season_episode.group(2)) == number and
                (season is None or int(season_episode.group(1)) == season))
    cleaned = _EPISODE_TECH_NOISE_RE.sub(' ', title)
    explicit_episode = re.search(r'\b(?:EP(?:ISODE)?|E)[ ._-]*0?(\d{1,4})(?!\d)', cleaned, re.IGNORECASE)
    if explicit_episode:
        return int(explicit_episode.group(1)) == number
    after_separator = re.search(
        r'[-~–][\s._]*0*(\d{1,4})(?:v\d+)?(?=\s|[._\[(]|$)', cleaned, re.IGNORECASE,
    )
    if after_separator:
        return int(after_separator.group(1)) == number
    pattern = rf'(?<![a-zA-Z0-9.])0*{number}(?:v\d+)?(?![a-zA-Z0-9.])'
    return bool(re.search(pattern, cleaned, re.IGNORECASE))
