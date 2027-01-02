"""Synced song lyrics lookup (LRCLIB) and optional local audio transcription helpers."""
from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from ..playback.mpv_ipc import popen_no_window_kwargs

LRCLIB_SEARCH_URL = 'https://lrclib.net/api/search'
LRCLIB_GET_URL = 'https://lrclib.net/api/get'

_LRC_TIME_RE = re.compile(r'\[(\d+):(\d{1,2})(?:[.:](\d{1,3}))?\]')
_LRC_META_RE = re.compile(r'^\[[a-zA-Z]+:[^\]]*\]$')
_TV_TAG_RE = re.compile(
    r'\s*(?:\((?:TV\s*Size|Anime\s*Size|Short\s*Ver\.?|OP\s*\d*|ED\s*\d*)\)|'
    r'\[(?:TV\s*Size|Anime\s*Size)\])\s*',
    re.IGNORECASE,
)


def _format_srt_ts(seconds: float) -> str:
    ms_total = max(0, int(round(float(seconds) * 1000)))
    hours, rem = divmod(ms_total, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    return f'{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}'


def parse_lrc_lyrics(
    lrc_text: str,
    *,
    segment_duration: float | None = None,
) -> list[dict[str, Any]]:
    """Parse standard LRC `[mm:ss.xx] lyric` text into timed cue dicts."""
    raw_points: list[tuple[float, str]] = []
    for raw_line in (lrc_text or '').splitlines():
        line = raw_line.strip()
        if not line or _LRC_META_RE.fullmatch(line):
            continue
        matches = list(_LRC_TIME_RE.finditer(line))
        if not matches:
            continue
        lyric_text = _LRC_TIME_RE.sub('', line).strip()
        if not lyric_text:
            continue
        for match in matches:
            mins = int(match.group(1))
            secs = int(match.group(2))
            frac = match.group(3) or '0'
            millis = int(frac.ljust(3, '0')[:3])
            stamp = mins * 60.0 + secs + (millis / 1000.0)
            raw_points.append((round(stamp, 3), lyric_text))

    if not raw_points:
        return []
    raw_points.sort(key=lambda item: item[0])

    cues: list[dict[str, Any]] = []
    dur_cap = float(segment_duration) if segment_duration and float(segment_duration) > 0 else None
    for idx, (start_s, text) in enumerate(raw_points):
        if idx + 1 < len(raw_points):
            next_s = raw_points[idx + 1][0]
            end_s = max(start_s + 0.4, min(next_s, start_s + 8.0))
        else:
            end_s = start_s + 4.5
        if dur_cap is not None and start_s < dur_cap:
            end_s = min(dur_cap, max(start_s + 0.25, end_s))
        cues.append({
            'index': idx + 1,
            'start': round(start_s, 3),
            'end': round(end_s, 3),
            'start_srt': _format_srt_ts(start_s),
            'end_srt': _format_srt_ts(end_s),
            'text': text,
        })
    return cues


def cues_to_srt_text(cues: list[dict[str, Any]]) -> str:
    """Render cue dicts into SubRip (.srt) text."""
    blocks = []
    for idx, cue in enumerate(cues or (), start=1):
        start_str = cue.get('start_srt') or _format_srt_ts(float(cue.get('start') or 0.0))
        end_str = cue.get('end_srt') or _format_srt_ts(float(cue.get('end') or 0.0))
        text = str(cue.get('text') or '').strip()
        if text:
            blocks.append(f'{idx}\n{start_str} --> {end_str}\n{text}')
    return ('\n\n'.join(blocks) + '\n') if blocks else ''


def _lrclib_request(url: str, *, timeout: int = 12) -> Any:
    req = Request(url, headers={
        'Accept': 'application/json',
        'User-Agent': 'AnimeNyaa/1.0 (https://github.com)',
    })
    try:
        with urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read(2_000_000).decode('utf-8'))
    except (HTTPError, URLError, TimeoutError, ValueError):
        return None


def _clean_song_title(text: str | None) -> str:
    return _TV_TAG_RE.sub(' ', str(text or '')).strip()


def _score_lrclib_candidate(item: dict[str, Any], duration_seconds: float | None) -> float:
    if not isinstance(item, dict):
        return -1000.0
    if item.get('instrumental'):
        return -200.0
    score = 0.0
    synced = str(item.get('syncedLyrics') or '').strip()
    plain = str(item.get('plainLyrics') or '').strip()
    if synced:
        score += 100.0
    elif plain:
        score += 40.0
    else:
        return -500.0

    item_dur = item.get('duration')
    title_l = f"{item.get('trackName') or ''} {item.get('albumName') or ''}".lower()
    if duration_seconds is not None and item_dur is not None:
        try:
            diff = abs(float(item_dur) - float(duration_seconds))
            if diff <= 12.0:
                score += 80.0 - diff
            elif diff <= 25.0:
                score += 35.0
        except (TypeError, ValueError):
            pass
    if any(tag in title_l for tag in ('tv size', 'anime size', 'tv edit', 'short ver')):
        score += 20.0
    return score


def search_lrclib_lyrics(
    artist: str | None = None,
    track: str | None = None,
    query: str | None = None,
    *,
    duration_seconds: float | None = None,
    timeout: int = 12,
) -> dict[str, Any] | None:
    """Search LRCLIB for synced (.lrc) and plain song lyrics without an API key."""
    artist_clean = str(artist or '').strip()
    track_clean = str(track or '').strip()
    query_clean = str(query or '').strip()

    attempts: list[dict[str, str]] = []
    if artist_clean and track_clean:
        attempts.append({'artist_name': artist_clean, 'track_name': track_clean})
        no_tv_track = _clean_song_title(track_clean)
        if no_tv_track and no_tv_track.lower() != track_clean.lower():
            attempts.append({'artist_name': artist_clean, 'track_name': no_tv_track})
        primary_artist = re.split(r'\s*(?:,|/|&|feat\.?|ft\.?)\s*', artist_clean, maxsplit=1)[0].strip()
        attempts.append({'q': f'{primary_artist or artist_clean} {no_tv_track or track_clean}'})
    elif track_clean:
        attempts.append({'track_name': track_clean})
    if query_clean:
        attempts.append({'q': query_clean})

    seen_urls: set[str] = set()
    all_candidates: list[dict[str, Any]] = []
    for params in attempts:
        url = f'{LRCLIB_SEARCH_URL}?{urlencode(params)}'
        if url in seen_urls:
            continue
        seen_urls.add(url)
        data = _lrclib_request(url, timeout=timeout)
        if isinstance(data, list) and data:
            all_candidates.extend(item for item in data if isinstance(item, dict))
            # Stop early if we already found a strong synced match
            if any(_score_lrclib_candidate(item, duration_seconds) >= 150.0 for item in all_candidates):
                break
            if any(str(item.get('syncedLyrics') or '').strip() for item in all_candidates) and not duration_seconds:
                break

    if not all_candidates:
        return None

    best = max(all_candidates, key=lambda item: _score_lrclib_candidate(item, duration_seconds))
    if _score_lrclib_candidate(best, duration_seconds) < 0:
        return None

    synced_lrc = str(best.get('syncedLyrics') or '').strip()
    plain_lyrics = str(best.get('plainLyrics') or '').strip()
    dur_val = best.get('duration')
    try:
        item_dur = float(dur_val) if dur_val is not None else None
    except (TypeError, ValueError):
        item_dur = None

    tv_size_match = bool(
        duration_seconds is not None
        and item_dur is not None
        and abs(item_dur - float(duration_seconds)) <= 15.0
    )

    cues_full = parse_lrc_lyrics(synced_lrc, segment_duration=duration_seconds)
    if duration_seconds is not None and float(duration_seconds) > 0:
        dur_f = float(duration_seconds)
        cues_in_window = [cue for cue in cues_full if float(cue['start']) < dur_f]
    else:
        cues_in_window = cues_full

    return {
        'provider': 'lrclib',
        'id': best.get('id'),
        'track_name': str(best.get('trackName') or '').strip(),
        'artist_name': str(best.get('artistName') or '').strip(),
        'album_name': str(best.get('albumName') or '').strip(),
        'duration': item_dur,
        'tv_size_match': tv_size_match,
        'synced_lrc': synced_lrc or None,
        'plain_lyrics': plain_lyrics or None,
        'synced_cues_count': len(cues_full),
        'synced_cues_in_window': cues_in_window,
        'synced_srt_in_window': cues_to_srt_text(cues_in_window) if cues_in_window else None,
    }


def _extract_artist_track(info: dict[str, Any] | None) -> tuple[str, str]:
    if not isinstance(info, dict):
        return '', ''
    artist = str(info.get('artist') or '').strip()
    track = str(info.get('track') or '').strip()
    if artist and track:
        return artist, track
    label = str(info.get('label') or '').strip()
    if ' - ' in label:
        left, right = label.split(' - ', 1)
        return left.strip(), right.strip()
    m_paren = re.match(r'^(.+?)\s*\(([^()]+)\)\s*$', label)
    if m_paren and not track:
        return m_paren.group(2).strip(), m_paren.group(1).strip()
    return artist, track or label


def lookup_segment_lyrics(
    *,
    songrec: dict[str, Any] | None = None,
    animethemes: dict[str, Any] | None = None,
    anime_title: str | None = None,
    duration_seconds: float | None = None,
    timeout: int = 12,
) -> dict[str, Any] | None:
    """Resolve synced/plain lyrics via LRCLIB using SongRec first, then AnimeThemes."""
    candidates: list[tuple[str, str, str]] = []
    sr_artist, sr_track = _extract_artist_track(songrec)
    if sr_track:
        candidates.append(('songrec', sr_artist, sr_track))
    at_artist, at_track = _extract_artist_track(animethemes)
    if at_track and (at_artist.lower(), at_track.lower()) != (sr_artist.lower(), sr_track.lower()):
        candidates.append(('animethemes', at_artist, at_track))

    for source_name, artist, track in candidates:
        res = search_lrclib_lyrics(
            artist=artist or None,
            track=track,
            query=f'{track} {anime_title}'.strip() if (not artist and anime_title) else None,
            duration_seconds=duration_seconds,
            timeout=timeout,
        )
        if res is not None:
            res['matched_from'] = source_name
            return res
    return None


def transcribe_audio_optional(
    audio_path: str | Path,
    *,
    language: str | None = None,
    timeout: int = 90,
) -> list[dict[str, Any]] | None:
    """Run optional local Whisper CLI (`whisper` / `whisper-cli`) or `faster_whisper` if installed."""
    target = Path(audio_path)
    if not target.is_file():
        return None

    # 1) Try Python faster_whisper if installed in environment
    if importlib.util.find_spec('faster_whisper') is not None:
        try:
            from faster_whisper import WhisperModel  # type: ignore[import-not-found]
            model = WhisperModel('base', device='cpu', compute_type='int8')
            segs, _info = model.transcribe(str(target), language=language, vad_filter=True)
            cues = []
            for idx, seg in enumerate(segs, start=1):
                txt = str(getattr(seg, 'text', '') or '').strip()
                if not txt:
                    continue
                s = float(getattr(seg, 'start', 0.0) or 0.0)
                e = max(s + 0.2, float(getattr(seg, 'end', s + 1.0) or (s + 1.0)))
                cues.append({
                    'index': idx,
                    'start': round(s, 3),
                    'end': round(e, 3),
                    'start_srt': _format_srt_ts(s),
                    'end_srt': _format_srt_ts(e),
                    'text': txt,
                })
            return cues or None
        except Exception:
            pass

    # 2) Try OpenAI whisper CLI if present on PATH
    whisper_bin = shutil.which('whisper')
    if whisper_bin:
        with tempfile.TemporaryDirectory(prefix='anime-nyaa-whisper-') as tmp_dir:
            cmd = [
                whisper_bin,
                str(target),
                '--model', 'base',
                '--output_format', 'json',
                '--output_dir', tmp_dir,
            ]
            if language:
                cmd.extend(['--language', language])
            try:
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False, **popen_no_window_kwargs())
                json_file = Path(tmp_dir) / f'{target.stem}.json'
                if res.returncode == 0 and json_file.is_file():
                    payload = json.loads(json_file.read_text(encoding='utf-8'))
                    cues = []
                    for idx, seg in enumerate(payload.get('segments') or (), start=1):
                        txt = str(seg.get('text') or '').strip()
                        if not txt:
                            continue
                        s = float(seg.get('start') or 0.0)
                        e = max(s + 0.2, float(seg.get('end') or (s + 1.0)))
                        cues.append({
                            'index': idx,
                            'start': round(s, 3),
                            'end': round(e, 3),
                            'start_srt': _format_srt_ts(s),
                            'end_srt': _format_srt_ts(e),
                            'text': txt,
                        })
                    return cues or None
            except Exception:
                pass

    return None
