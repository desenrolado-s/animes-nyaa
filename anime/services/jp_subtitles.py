"""Multi-provider Japanese subtitle fetcher and unified SRT/ASS/VTT/ZIP parser."""
from __future__ import annotations

import gzip
import io
import json
import re
import zipfile
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote, urlencode, urljoin
from urllib.request import Request, urlopen

from ..storage import settings
from . import jp_text, media_probe, torrent

_USER_AGENT = 'AnimeNyaa/1.0 (desktop app)'
_ASS_TIME_RE = re.compile(r'^(\d+):(\d{2}):(\d{2})\.(\d{2,3})$')
_VTT_TIME_RE = re.compile(
    r'(?:(\d+):)?(\d{2}):(\d{2})[.,](\d{3})\s*-->\s*(?:(\d+):)?(\d{2}):(\d{2})[.,](\d{3})'
)
_ASS_TAG_RE = re.compile(r'\{[^}]*\}')
_ASS_DRAWING_RE = re.compile(r'\{\\[^}]*p[1-9][^}]*\}')
_NON_DIALOGUE_STYLE_RE = re.compile(
    r'\b(?:op|ed|opening|ending|kara|karaoke|sign|signs|title|eyecatch|next|preview|credits|fx)\b',
    re.IGNORECASE,
)
_SUB_EXTS = frozenset({'.srt', '.ass', '.ssa', '.vtt'})


@dataclass(frozen=True)
class SubtitleCandidate:
    provider: str
    title: str
    filename: str
    url: str
    episode_number: int | None
    score: float
    format_hint: str = ''
    extra: dict[str, Any] | None = None


def _http_get_bytes(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: int = 12,
    max_bytes: int = 8_000_000,
) -> bytes | None:
    req_headers = {'User-Agent': _USER_AGENT, **(headers or {})}
    req = Request(url, headers=req_headers)
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read(max_bytes)
            if resp.headers.get('Content-Encoding', '').lower() == 'gzip':
                return gzip.decompress(raw)
            return raw
    except Exception:
        return None


def _http_get_json(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: int = 12,
) -> Any:
    raw = _http_get_bytes(url, headers={'Accept': 'application/json', **(headers or {})}, timeout=timeout)
    if not raw:
        return None
    try:
        return json.loads(raw.decode('utf-8', errors='replace'))
    except ValueError:
        return None


def _decode_subtitle_bytes(raw: bytes) -> str:
    for enc in ('utf-8-sig', 'utf-8', 'utf-16', 'cp932', 'shift_jis', 'euc-jp', 'latin-1'):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode('utf-8', errors='replace')


def _parse_ass_time(text: str) -> float | None:
    m = _ASS_TIME_RE.match((text or '').strip())
    if not m:
        return None
    h, mn, sec, frac = m.groups()
    ms = int(frac) * 10 if len(frac) == 2 else int(frac)
    return int(h) * 3600.0 + int(mn) * 60.0 + int(sec) + ms / 1000.0


def parse_ass_cues(raw_text: str, *, max_cues: int = 10000) -> list[dict[str, Any]]:
    """Parse ASS/SSA Dialogue events into clean plain-text {start, end, text} cues."""
    cues: list[dict[str, Any]] = []
    in_events = False
    fields = ['Layer', 'Start', 'End', 'Style', 'Name', 'MarginL', 'MarginR', 'MarginV', 'Effect', 'Text']
    for raw_line in (raw_text or '').splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith('['):
            in_events = line.lower() == '[events]'
            continue
        if in_events and line.lower().startswith('format:'):
            parsed = [f.strip() for f in line[7:].split(',') if f.strip()]
            if 'Text' in parsed:
                fields = parsed
            continue
        if not line.startswith('Dialogue:'):
            continue
        body = line[9:].lstrip()
        parts = body.split(',', maxsplit=len(fields) - 1)
        if len(parts) < len(fields):
            continue
        row = dict(zip(fields, parts))
        style = str(row.get('Style') or '')
        if _NON_DIALOGUE_STYLE_RE.search(style):
            continue
        raw_dialog = str(row.get('Text') or '')
        if _ASS_DRAWING_RE.search(raw_dialog):
            continue
        start = _parse_ass_time(row.get('Start', ''))
        end = _parse_ass_time(row.get('End', ''))
        if start is None or end is None or end <= start:
            continue
        text = _ASS_TAG_RE.sub('', raw_dialog)
        text = text.replace('\\N', ' ').replace('\\n', ' ').replace('\\h', ' ').strip()
        if not text:
            continue
        cues.append({'start': round(start, 3), 'end': round(end, 3), 'text': text})
        if len(cues) >= max_cues:
            break
    cues.sort(key=lambda c: (c['start'], c['end']))
    return _deduplicate_cues(cues)


def parse_vtt_cues(raw_text: str, *, max_cues: int = 10000) -> list[dict[str, Any]]:
    """Parse WebVTT cues into normalized {start, end, text} dicts."""
    cues: list[dict[str, Any]] = []
    blocks = re.split(r'\r?\n\s*\r?\n', (raw_text or '').strip())
    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines or lines[0].upper().startswith('WEBVTT'):
            continue
        time_idx = 0
        m = _VTT_TIME_RE.search(lines[0])
        if not m and len(lines) >= 2:
            time_idx = 1
            m = _VTT_TIME_RE.search(lines[1])
        if not m:
            continue
        sh, sm, ss, sms, eh, em, es, ems = m.groups()
        start = int(sh or 0) * 3600 + int(sm) * 60 + int(ss) + int(sms) / 1000.0
        end = int(eh or 0) * 3600 + int(em) * 60 + int(es) + int(ems) / 1000.0
        if end <= start:
            end = start + 0.1
        body = ' '.join(lines[time_idx + 1:])
        body = re.sub(r'<[^>]+>', '', body).strip()
        if body:
            cues.append({'start': round(start, 3), 'end': round(end, 3), 'text': body})
        if len(cues) >= max_cues:
            break
    return _deduplicate_cues(cues)


def _deduplicate_cues(cues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    deduped: list[dict[str, Any]] = []
    for cue in cues:
        txt = str(cue.get('text') or '').strip()
        if not txt:
            continue
        if deduped:
            prev = deduped[-1]
            if prev['text'] == txt and abs(float(prev['start']) - float(cue['start'])) < 0.4:
                prev['end'] = max(float(prev['end']), float(cue['end']))
                continue
        deduped.append({'start': float(cue['start']), 'end': float(cue['end']), 'text': txt})
    return deduped


def parse_subtitle_text(
    raw_text: str,
    *,
    filename: str = '',
    max_cues: int = 10000,
) -> list[dict[str, Any]]:
    """Parse .ass/.ssa, .vtt, or .srt subtitle text uniformly."""
    ext = Path(filename).suffix.lower() if filename else ''
    sample = (raw_text or '')[:1500]
    if ext in {'.ass', '.ssa'} or '[Script Info]' in sample or 'Dialogue:' in sample:
        return parse_ass_cues(raw_text, max_cues=max_cues)
    if ext == '.vtt' or sample.lstrip().startswith('WEBVTT'):
        return parse_vtt_cues(raw_text, max_cues=max_cues)
    return _deduplicate_cues(media_probe.parse_srt_cues(raw_text, max_cues=max_cues))


def _episode_match_score(filename: str, target_episode: int | None) -> float:
    if target_episode is None:
        return 10.0
    info = torrent.parse_episode_info(filename)
    if info.episode == target_episode and not info.is_extra:
        return 100.0
    if info.episode is not None and info.episode != target_episode:
        return -50.0
    ep_padded = f'{target_episode:02d}'
    if re.search(rf'(?<!\d){ep_padded}(?!\d)', filename):
        return 75.0
    if re.search(rf'(?<!\d){target_episode}(?!\d)', filename):
        return 60.0
    return 5.0


# ----------------------------------------------------------------------
# Provider 1: Jimaku.cc
# ----------------------------------------------------------------------

def search_jimaku_candidates(
    *,
    anilist_id: int | None = None,
    titles: Iterable[str] = (),
    episode_number: int | None = None,
    api_key: str = '',
    timeout: int = 10,
) -> list[SubtitleCandidate]:
    """Query Jimaku.cc for Japanese anime subtitle files."""
    headers = {'Authorization': api_key} if api_key else {}
    entries: list[dict[str, Any]] = []
    if anilist_id is not None:
        params = urlencode({'anilist_id': int(anilist_id)})
        res = _http_get_json(f'https://jimaku.cc/api/entries/search?{params}', headers=headers, timeout=timeout)
        if isinstance(res, list):
            entries.extend(e for e in res if isinstance(e, dict))
    if not entries:
        for title in titles:
            q = str(title or '').strip()
            if not q:
                continue
            params = urlencode({'query': q})
            res = _http_get_json(
                f'https://jimaku.cc/api/entries/search?{params}', headers=headers, timeout=timeout
            )
            if isinstance(res, list) and res:
                entries.extend(e for e in res if isinstance(e, dict))
                break

    candidates: list[SubtitleCandidate] = []
    for entry in entries[:3]:
        entry_id = entry.get('id')
        if entry_id is None:
            continue
        entry_name = str(entry.get('name') or entry.get('english_name') or 'Jimaku')
        ep_q = f'?episode={int(episode_number)}' if episode_number is not None else ''
        files = _http_get_json(
            f'https://jimaku.cc/api/entries/{entry_id}/files{ep_q}',
            headers=headers,
            timeout=timeout,
        )
        if not isinstance(files, list):
            continue
        for fobj in files:
            if not isinstance(fobj, dict):
                continue
            fname = str(fobj.get('name') or '').strip()
            url = str(fobj.get('url') or '').strip()
            if not fname or not url:
                continue
            ext = Path(fname).suffix.lower()
            if ext not in _SUB_EXTS and ext != '.zip':
                continue
            ep_score = _episode_match_score(fname, episode_number)
            if ep_score < 0:
                continue
            fmt_bonus = 8.0 if ext in {'.ass', '.srt'} else 2.0
            candidates.append(
                SubtitleCandidate(
                    provider='jimaku',
                    title=entry_name,
                    filename=fname,
                    url=url,
                    episode_number=episode_number,
                    score=120.0 + ep_score + fmt_bonus,
                    format_hint=ext.lstrip('.'),
                )
            )
    candidates.sort(key=lambda c: -c.score)
    return candidates


# ----------------------------------------------------------------------
# Provider 2: Kitsunekko
# ----------------------------------------------------------------------

class _DirLinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == 'a':
            href = dict(attrs).get('href')
            if href:
                self._href = href
                self._text = []

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == 'a' and self._href is not None:
            self.links.append((self._href, ''.join(self._text).strip()))
            self._href = None
            self._text = []


def _normalize_search_slug(text: str) -> str:
    return re.sub(r'[^a-z0-9\u3040-\u30ff\u4e00-\u9fff]+', ' ', (text or '').casefold()).strip()


def search_kitsunekko_candidates(
    *,
    titles: Iterable[str] = (),
    episode_number: int | None = None,
    timeout: int = 10,
) -> list[SubtitleCandidate]:
    """Search Kitsunekko directory listing for matching anime Japanese subtitles."""
    base_url = 'https://kitsunekko.net/dirlist.php?dir=subtitles%2Fjapanese%2F'
    raw = _http_get_bytes(base_url, timeout=timeout)
    if not raw:
        return []
    parser = _DirLinkParser()
    parser.feed(raw.decode('utf-8', errors='replace'))

    norm_titles = [_normalize_search_slug(t) for t in titles if _normalize_search_slug(t)]
    if not norm_titles:
        return []

    dir_matches: list[tuple[float, str, str]] = []
    for href, label in parser.links:
        if 'dirlist.php?dir=' not in href:
            continue
        slug = _normalize_search_slug(label)
        if not slug:
            continue
        best_sim = 0.0
        for t in norm_titles:
            if t == slug:
                best_sim = 1.0
                break
            if t in slug or slug in t:
                best_sim = max(best_sim, 0.85)
            else:
                t_words = set(t.split())
                s_words = set(slug.split())
                if t_words and s_words:
                    overlap = len(t_words & s_words) / len(t_words | s_words)
                    best_sim = max(best_sim, overlap)
        if best_sim >= 0.45:
            dir_matches.append((best_sim, urljoin('https://kitsunekko.net/', href), label))

    dir_matches.sort(key=lambda item: -item[0])
    candidates: list[SubtitleCandidate] = []
    for sim, dir_url, dir_label in dir_matches[:2]:
        sub_raw = _http_get_bytes(dir_url, timeout=timeout)
        if not sub_raw:
            continue
        sub_parser = _DirLinkParser()
        sub_parser.feed(sub_raw.decode('utf-8', errors='replace'))
        for href, label in sub_parser.links:
            fname = label or Path(href).name
            ext = Path(fname).suffix.lower()
            if ext not in _SUB_EXTS and ext != '.zip':
                continue
            ep_score = _episode_match_score(fname, episode_number)
            if ep_score < 0:
                continue
            candidates.append(
                SubtitleCandidate(
                    provider='kitsunekko',
                    title=dir_label,
                    filename=fname,
                    url=urljoin('https://kitsunekko.net/', href),
                    episode_number=episode_number,
                    score=95.0 * sim + ep_score + (4.0 if ext in _SUB_EXTS else 0.0),
                    format_hint=ext.lstrip('.'),
                )
            )
    candidates.sort(key=lambda c: -c.score)
    return candidates


# ----------------------------------------------------------------------
# Provider 3: AnimeTosho (attached subtitles from matching Nyaa release)
# ----------------------------------------------------------------------

def search_animetosho_candidates(
    *,
    titles: Iterable[str] = (),
    magnet: str | None = None,
    episode_number: int | None = None,
    timeout: int = 10,
) -> list[SubtitleCandidate]:
    """Query AnimeTosho JSON feed for extracted subtitle attachments."""
    btih = ''
    if magnet:
        m = re.search(r'urn:btih:([A-Za-z0-9]{32,40})', magnet, re.IGNORECASE)
        if m:
            btih = m.group(1)

    urls: list[str] = []
    if btih:
        urls.append(f'https://feed.animetosho.org/json?btih={quote(btih)}')
    for title in titles:
        q = str(title or '').strip()
        if q:
            ep_hint = f' {episode_number:02d}' if episode_number is not None else ''
            urls.append(f'https://feed.animetosho.org/json?q={quote(q + ep_hint)}')
            break

    candidates: list[SubtitleCandidate] = []
    for url in urls:
        payload = _http_get_json(url, timeout=timeout)
        if not isinstance(payload, list):
            continue
        for item in payload[:6]:
            if not isinstance(item, dict):
                continue
            r_title = str(item.get('title') or '')
            attachments = item.get('attachments') or item.get('subtitles') or ()
            if not isinstance(attachments, list):
                continue
            for att in attachments:
                if not isinstance(att, dict):
                    continue
                att_url = str(att.get('url') or '').strip()
                att_name = str(att.get('filename') or att.get('name') or '').strip()
                lang = str(att.get('lang') or att.get('language') or '').lower()
                if not att_url or not att_name:
                    continue
                is_jp = (
                    lang in {'jpn', 'ja', 'jp'}
                    or any(tag in att_name.lower() for tag in ('.jpn.', '.ja.', '[jpn]', 'japanese'))
                )
                if not is_jp:
                    continue
                ep_score = _episode_match_score(att_name or r_title, episode_number)
                if ep_score < 0:
                    continue
                candidates.append(
                    SubtitleCandidate(
                        provider='animetosho',
                        title=r_title,
                        filename=att_name,
                        url=att_url,
                        episode_number=episode_number,
                        score=115.0 + ep_score,
                        format_hint=Path(att_name).suffix.lower().lstrip('.'),
                    )
                )
        if candidates:
            break
    candidates.sort(key=lambda c: -c.score)
    return candidates


# ----------------------------------------------------------------------
# Provider 4 & 5: OpenSubtitles & SubDL (optional API keys)
# ----------------------------------------------------------------------

def search_opensubtitles_candidates(
    *,
    titles: Iterable[str] = (),
    episode_number: int | None = None,
    api_key: str = '',
    languages: str = 'ja',
    timeout: int = 10,
) -> list[SubtitleCandidate]:
    """Query OpenSubtitles REST API when configured (or public legacy endpoint fallback)."""
    candidates: list[SubtitleCandidate] = []
    title_list = [str(t or '').strip() for t in titles if str(t or '').strip()]
    if not title_list:
        return []

    if api_key:
        params: dict[str, Any] = {'query': title_list[0], 'languages': languages}
        if episode_number is not None:
            params['episode_number'] = int(episode_number)
        url = f'https://api.opensubtitles.com/api/v1/subtitles?{urlencode(params)}'
        data = _http_get_json(url, headers={'Api-Key': api_key}, timeout=timeout)
        for row in (data or {}).get('data', ()) if isinstance(data, dict) else ():
            attrs = row.get('attributes') if isinstance(row, dict) else {}
            files = attrs.get('files') if isinstance(attrs, dict) else []
            if not files:
                continue
            fobj = files[0]
            file_id = fobj.get('file_id')
            fname = str(fobj.get('file_name') or attrs.get('release') or 'subtitle.srt')
            if file_id is None:
                continue
            candidates.append(
                SubtitleCandidate(
                    provider='opensubtitles',
                    title=str(attrs.get('release') or title_list[0]),
                    filename=fname,
                    url=f'https://api.opensubtitles.com/api/v1/download?file_id={file_id}',
                    episode_number=episode_number,
                    score=90.0 + _episode_match_score(fname, episode_number),
                    format_hint='srt',
                    extra={'api_key': api_key, 'file_id': file_id},
                )
            )
    else:
        q = f'{title_list[0]} {episode_number:02d}' if episode_number is not None else title_list[0]
        lang_map = {'ja': 'jpn', 'jpn': 'jpn', 'pt': 'pob,por', 'pob': 'pob', 'por': 'por', 'en': 'eng', 'eng': 'eng'}
        legacy_lang = ','.join(
            lang_map.get(part.strip().lower(), part.strip().lower())
            for part in languages.split(',')
            if part.strip()
        ) or 'jpn'
        url = f'https://rest.opensubtitles.org/search/query-{quote(q)}/sublanguageid-{legacy_lang}'
        data = _http_get_json(url, headers={'X-User-Agent': 'TemporaryUserAgent'}, timeout=timeout)
        if isinstance(data, list):
            for row in data[:8]:
                if not isinstance(row, dict):
                    continue
                dl_url = str(row.get('SubDownloadLink') or '').strip()
                fname = str(row.get('SubFileName') or 'subtitle.srt').strip()
                if not dl_url:
                    continue
                ep_score = _episode_match_score(fname, episode_number)
                if ep_score < 0:
                    continue
                candidates.append(
                    SubtitleCandidate(
                        provider='opensubtitles',
                        title=str(row.get('MovieName') or title_list[0]),
                        filename=fname,
                        url=dl_url,
                        episode_number=episode_number,
                        score=80.0 + ep_score,
                        format_hint=Path(fname).suffix.lower().lstrip('.'),
                    )
                )
    candidates.sort(key=lambda c: -c.score)
    return candidates


def search_reference_subtitles(
    *,
    titles: Iterable[str] = (),
    episode_number: int | None = None,
    api_key: str = '',
    timeout: int = 10,
) -> list[SubtitleCandidate]:
    """Search OpenSubtitles for Portuguese or English reference subtitles to pair translations."""
    pt_cands = search_opensubtitles_candidates(
        titles=titles,
        episode_number=episode_number,
        api_key=api_key,
        languages='pt-br,pt,pob,por' if api_key else 'pob,por',
        timeout=timeout,
    )
    if pt_cands:
        return pt_cands
    return search_opensubtitles_candidates(
        titles=titles,
        episode_number=episode_number,
        api_key=api_key,
        languages='en',
        timeout=timeout,
    )


def search_subdl_candidates(
    *,
    titles: Iterable[str] = (),
    episode_number: int | None = None,
    api_key: str = '',
    timeout: int = 10,
) -> list[SubtitleCandidate]:
    """Query SubDL API for Japanese subtitles when an API key is configured."""
    if not api_key:
        return []
    title_list = [str(t or '').strip() for t in titles if str(t or '').strip()]
    if not title_list:
        return []
    params: dict[str, Any] = {
        'api_key': api_key,
        'film_name': title_list[0],
        'languages': 'JA',
        'type': 'tv',
    }
    if episode_number is not None:
        params['episode_number'] = int(episode_number)
    data = _http_get_json(f'https://api.subdl.com/api/v1/subtitles?{urlencode(params)}', timeout=timeout)
    if not isinstance(data, dict) or not data.get('status'):
        return []
    candidates: list[SubtitleCandidate] = []
    for sub in data.get('subtitles') or ():
        if not isinstance(sub, dict):
            continue
        url = str(sub.get('url') or '').strip()
        fname = str(sub.get('release_name') or sub.get('name') or 'subdl_jp.zip').strip()
        if not url:
            continue
        if not url.startswith('http'):
            url = f'https://dl.subdl.com{url}'
        ep_score = _episode_match_score(fname, episode_number)
        if ep_score < 0:
            continue
        candidates.append(
            SubtitleCandidate(
                provider='subdl',
                title=str(sub.get('name') or title_list[0]),
                filename=fname,
                url=url,
                episode_number=episode_number,
                score=85.0 + ep_score,
                format_hint='zip' if url.endswith('.zip') else 'srt',
            )
        )
    candidates.sort(key=lambda c: -c.score)
    return candidates


def fetch_candidate_cues(
    candidate: SubtitleCandidate,
    *,
    timeout: int = 15,
) -> list[dict[str, Any]]:
    """Download and parse cues from a SubtitleCandidate (handling .gz and .zip archives)."""
    raw = _http_get_bytes(candidate.url, timeout=timeout)
    if not raw:
        return []
    if candidate.url.lower().endswith('.gz') or raw[:2] == b'\x1f\x8b':
        try:
            raw = gzip.decompress(raw)
        except Exception:
            pass
    if candidate.format_hint == 'zip' or raw[:2] == b'PK':
        extracted = extract_cues_from_zip_bytes(raw)
        if candidate.episode_number is not None and candidate.episode_number in extracted:
            return extracted[candidate.episode_number]
        for cues in extracted.values():
            if cues:
                return cues
        return []
    decoded = _decode_subtitle_bytes(raw)
    cues = parse_subtitle_text(decoded, filename=candidate.filename)
    return [c for c in cues if jp_text.contains_japanese(c['text'])] or cues


def extract_cues_from_zip_bytes(raw_zip: bytes) -> dict[int | None, list[dict[str, Any]]]:
    """Extract and parse all subtitle files inside a ZIP archive, indexed by episode number."""
    by_episode: dict[int | None, list[dict[str, Any]]] = {}
    with zipfile.ZipFile(io.BytesIO(raw_zip)) as zf:
        for info in sorted(zf.infolist(), key=lambda i: i.filename):
            if info.is_dir():
                continue
            ext = Path(info.filename).suffix.lower()
            if ext not in _SUB_EXTS:
                continue
            content = _decode_subtitle_bytes(zf.read(info))
            cues = parse_subtitle_text(content, filename=info.filename)
            if not cues:
                continue
            ep_info = torrent.parse_episode_info(info.filename)
            ep_key = ep_info.episode if not ep_info.is_extra else None
            if ep_key not in by_episode:
                by_episode[ep_key] = cues
    return by_episode


def import_local_subtitles(path: str | Path) -> dict[int | None, list[dict[str, Any]]]:
    """Import a single subtitle file, a .zip season pack, or a folder of subtitle files."""
    target = Path(path).expanduser()
    if not target.exists():
        raise FileNotFoundError(f'Caminho de legenda não encontrado: {target}')
    if target.is_file():
        if target.suffix.lower() == '.zip':
            return extract_cues_from_zip_bytes(target.read_bytes())
        text = _decode_subtitle_bytes(target.read_bytes())
        cues = parse_subtitle_text(text, filename=target.name)
        ep = torrent.parse_episode_info(target.name).episode
        return {ep: cues} if cues else {}

    by_episode: dict[int | None, list[dict[str, Any]]] = {}
    for file in sorted(target.rglob('*')):
        if not file.is_file() or file.suffix.lower() not in _SUB_EXTS:
            continue
        text = _decode_subtitle_bytes(file.read_bytes())
        cues = parse_subtitle_text(text, filename=file.name)
        if not cues:
            continue
        ep_info = torrent.parse_episode_info(file.name)
        ep_key = ep_info.episode if not ep_info.is_extra else None
        if ep_key not in by_episode:
            by_episode[ep_key] = cues
    return by_episode


def search_all_providers(
    *,
    anilist_id: int | None = None,
    titles: Iterable[str] = (),
    magnet: str | None = None,
    episode_number: int | None = None,
    timeout: int = 10,
) -> list[SubtitleCandidate]:
    """Search all enabled Japanese subtitle providers and return ranked candidates."""
    cfg = settings.learning_subtitle_providers()
    title_list = [str(t or '').strip() for t in titles if str(t or '').strip()]
    all_cands: list[SubtitleCandidate] = []

    if cfg.get('jimaku', True):
        all_cands.extend(
            search_jimaku_candidates(
                anilist_id=anilist_id,
                titles=title_list,
                episode_number=episode_number,
                api_key=cfg.get('jimaku_api_key', ''),
                timeout=timeout,
            )
        )
    if cfg.get('animetosho', True):
        all_cands.extend(
            search_animetosho_candidates(
                titles=title_list,
                magnet=magnet,
                episode_number=episode_number,
                timeout=timeout,
            )
        )
    if cfg.get('kitsunekko', True):
        all_cands.extend(
            search_kitsunekko_candidates(
                titles=title_list,
                episode_number=episode_number,
                timeout=timeout,
            )
        )
    if cfg.get('opensubtitles', True):
        all_cands.extend(
            search_opensubtitles_candidates(
                titles=title_list,
                episode_number=episode_number,
                api_key=cfg.get('opensubtitles_api_key', ''),
                timeout=timeout,
            )
        )
    if cfg.get('subdl', True) and cfg.get('subdl_api_key'):
        all_cands.extend(
            search_subdl_candidates(
                titles=title_list,
                episode_number=episode_number,
                api_key=cfg.get('subdl_api_key', ''),
                timeout=timeout,
            )
        )

    all_cands.sort(key=lambda c: -c.score)
    return all_cands
