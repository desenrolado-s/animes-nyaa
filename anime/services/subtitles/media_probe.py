"""Media stream, chapter, and subtitle inspection using ffprobe or minimal ffmpeg."""
from __future__ import annotations

from collections.abc import Callable
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any

from ..playback.mpv_ipc import popen_no_window_kwargs

TEXT_SUBTITLE_CODECS = frozenset({'ass', 'ssa', 'subrip', 'srt', 'webvtt', 'mov_text', 'text'})

_DURATION_RE = re.compile(r'Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)')
_CHAPTER_RE = re.compile(
    r'^\s*Chapter\s+#\d+:(\d+):\s*start\s+([0-9.]+),\s*end\s+([0-9.]+)',
)
_SUBTITLE_STREAM_RE = re.compile(
    r'^\s*Stream\s+#\d+:(\d+)(?:\(([^)]+)\))?:\s*Subtitle:\s*([A-Za-z0-9_.-]+)(.*)$',
)
_META_TITLE_RE = re.compile(r'^\s*title\s*:\s*(.+)$', re.IGNORECASE)
_SRT_TIME_RE = re.compile(
    r'(\d+):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d+):(\d{2}):(\d{2})[,.](\d{3})'
)
_TAG_STRIP_RE = re.compile(r'\{\\[^}]*\}|<[^>]+>')
_SILENCE_START_RE = re.compile(r'silence_start:\s*([0-9.]+)')
_SILENCE_END_RE = re.compile(r'silence_end:\s*([0-9.]+)')

_OP_TITLE_RE = re.compile(r'\b(?:op|opening|abertura|ncop)\b', re.IGNORECASE)
_ED_TITLE_RE = re.compile(r'\b(?:ed|ending|encerramento|nced|credits)\b', re.IGNORECASE)


def parse_timestamp_seconds(text: str) -> float | None:
    """Parse HH:MM:SS(.mmm), MM:SS(.mmm), or plain seconds into float seconds."""
    cleaned = (text or '').strip().replace(',', '.')
    if not cleaned:
        return None
    parts = cleaned.split(':')
    try:
        if len(parts) == 1:
            value = float(parts[0])
        elif len(parts) == 2:
            minutes, seconds = int(parts[0]), float(parts[1])
            if minutes < 0 or seconds < 0 or seconds >= 60:
                return None
            value = minutes * 60 + seconds
        elif len(parts) == 3:
            hours, minutes, seconds = int(parts[0]), int(parts[1]), float(parts[2])
            if hours < 0 or minutes < 0 or minutes >= 60 or seconds < 0 or seconds >= 60:
                return None
            value = hours * 3600 + minutes * 60 + seconds
        else:
            return None
    except ValueError:
        return None
    if value < 0 or value != value:  # NaN guard
        return None
    return value


def format_srt_timestamp(seconds: float) -> str:
    """Format seconds as HH:MM:SS,mmm for SubRip (.srt)."""
    total_ms = max(0, int(round(float(seconds) * 1000)))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f'{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}'


def format_ass_timestamp(seconds: float) -> str:
    """Format seconds as H:MM:SS.cc for SubStation Alpha (.ass)."""
    total_cs = max(0, int(round(float(seconds) * 100)))
    hours, rem = divmod(total_cs, 360_000)
    minutes, rem = divmod(rem, 6_000)
    secs, cs = divmod(rem, 100)
    return f'{hours}:{minutes:02d}:{secs:02d}.{cs:02d}'


def format_editable_timestamp(seconds: float) -> str:
    """Format seconds compactly as MM:SS(.mmm) or HH:MM:SS(.mmm) for UI inputs."""
    total_ms = max(0, int(round(float(seconds) * 1000)))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    base = f'{hours:02d}:{minutes:02d}:{secs:02d}' if hours > 0 else f'{minutes:02d}:{secs:02d}'
    if ms >= 50:
        return f'{base}.{ms:03d}'
    return base


def _bundled_ffmpeg_dirs() -> list[Path]:
    dirs: list[Path] = []
    meipass = getattr(sys, '_MEIPASS', None)
    if meipass:
        dirs.append(Path(str(meipass)) / 'bin')
    appdir = os.environ.get('APPDIR')
    if appdir:
        dirs.append(Path(appdir) / 'usr' / 'anime-nyaa' / '_internal' / 'bin')
    repo_root = Path(__file__).resolve().parents[3]
    dirs.append(repo_root / 'build' / 'ffmpeg')
    dirs.append(repo_root / 'dist' / 'anime-nyaa' / '_internal' / 'bin')
    return dirs


def _host_path_excluding(excluded_dirs: list[Path]) -> tuple[str | None, bool]:
    raw_path = os.environ.get('PATH')
    if raw_path is None:
        return None, False
    resolved_excl = []
    for d in excluded_dirs:
        try:
            resolved_excl.append(d.resolve())
        except OSError:
            resolved_excl.append(d)

    kept: list[str] = []
    removed_any = False
    for entry in raw_path.split(os.pathsep):
        if not entry:
            continue
        try:
            entry_res = Path(entry).resolve()
        except OSError:
            entry_res = Path(entry)
        if any(entry_res == ex or ex in entry_res.parents for ex in resolved_excl):
            removed_any = True
            continue
        kept.append(entry)
    return os.pathsep.join(kept), removed_any


def find_ffmpeg() -> str | None:
    """Prefer full system ffmpeg when available; fall back to bundled minimal ffmpeg."""
    bundled_dirs = _bundled_ffmpeg_dirs()
    host_path, removed_any = _host_path_excluding(bundled_dirs)

    if not removed_any:
        on_host = shutil.which('ffmpeg')
        if on_host:
            return on_host
    elif host_path:
        on_host = shutil.which('ffmpeg', path=host_path)
        if on_host:
            return on_host

    for b_dir in bundled_dirs:
        candidate = b_dir / 'ffmpeg'
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    if removed_any:
        return shutil.which('ffmpeg')
    return None


def find_ffprobe() -> str | None:
    return shutil.which('ffprobe')


def find_songrec() -> str | None:
    return shutil.which('songrec')


def parse_songrec_output(stdout_text: str) -> dict[str, str] | None:
    """Parse SongRec JSON or plain text into {'artist', 'track', 'label'} when matched."""
    raw = (stdout_text or '').strip()
    if not raw:
        return None
    if raw.startswith('{'):
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = None
        if isinstance(payload, dict):
            track_obj = payload.get('track')
            if isinstance(track_obj, dict):
                title = str(track_obj.get('title') or '').strip()
                artist = str(track_obj.get('subtitle') or track_obj.get('artist') or '').strip()
                if title:
                    label = f'{title} ({artist})' if artist else title
                    return {'artist': artist, 'track': title, 'label': label}
            return None
    first_line = raw.splitlines()[0].strip()
    if ' - ' in first_line:
        artist, title = first_line.split(' - ', 1)
        artist = artist.strip()
        title = title.strip()
        if title:
            label = f'{title} ({artist})' if artist else title
            return {'artist': artist, 'track': title, 'label': label}
    return None


def identify_song_with_songrec(audio_path: str | Path, *, timeout: int = 15) -> dict[str, str] | None:
    """Recognize an audio file's song via local `songrec` CLI if installed."""
    songrec = find_songrec()
    if not songrec:
        return None
    target = Path(audio_path)
    if not target.is_file():
        return None
    try:
        res = subprocess.run(
            [songrec, 'audio-file-to-recognized-song', str(target)],
            capture_output=True, text=True, timeout=timeout, check=False,
            **popen_no_window_kwargs(),
        )
    except Exception:
        return None
    if res.returncode != 0:
        return None
    return parse_songrec_output(res.stdout)


def is_remote_source(source: str | Path) -> bool:
    return str(source).strip().lower().startswith(('http://', 'https://'))


def _parse_hms(hours: str, minutes: str, seconds: str) -> float:
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def _is_text_codec(codec: str) -> bool:
    normalized = (codec or '').strip().lower().split()[0]
    return normalized in TEXT_SUBTITLE_CODECS


def detect_op_ed_chapters(
    chapters: list[dict[str, Any]],
    duration: float = 0.0,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Identify likely Opening and Ending chapters by title first, then duration/position."""
    if not chapters:
        return None, None
    total_dur = float(duration or 0.0)
    if total_dur <= 0.0:
        total_dur = max(float(ch.get('end') or 0.0) for ch in chapters)

    op_chapter = None
    ed_chapter = None
    for chapter in chapters:
        chapter['role'] = None
        title = str(chapter.get('title') or '').strip()
        if op_chapter is None and _OP_TITLE_RE.search(title):
            op_chapter = chapter
            chapter['role'] = 'op'
        elif ed_chapter is None and _ED_TITLE_RE.search(title):
            ed_chapter = chapter
            chapter['role'] = 'ed'

    # Heuristic for files with generic chapter names (e.g., Chapter 1, Chapter 2, ...):
    # OPs and EDs typically last ~75-110s (allowing 65-125s for TV variations).
    if total_dur > 0.0:
        for chapter in chapters:
            start = float(chapter.get('start') or 0.0)
            dur = float(chapter.get('duration') or 0.0)
            if not (65.0 <= dur <= 125.0):
                continue
            if op_chapter is None and chapter.get('role') is None and start <= max(360.0, total_dur * 0.40):
                op_chapter = chapter
                chapter['role'] = 'op'
            elif (
                ed_chapter is None
                and chapter is not op_chapter
                and chapter.get('role') is None
                and start >= total_dur * 0.65
            ):
                ed_chapter = chapter
                chapter['role'] = 'ed'

    return op_chapter, ed_chapter


def pick_default_subtitle_sid(tracks: list[dict[str, Any]] | None) -> int | None:
    """Select the preferred embedded subtitle track sid (default -> PT -> EN -> text -> first)."""
    if not tracks:
        return None
    valid = [t for t in tracks if isinstance(t, dict) and t.get('sid') is not None]
    if not valid:
        return None
    for pred in (
        lambda t: bool(t.get('is_default')),
        lambda t: str(t.get('language') or t.get('lang') or '').lower() in {'por', 'pt', 'pt-br', 'pob', 'pb'},
        lambda t: str(t.get('language') or t.get('lang') or '').lower() in {'eng', 'en'},
        lambda t: bool(t.get('is_text')),
    ):
        for track in valid:
            if pred(track):
                return int(track['sid'])
    return int(valid[0]['sid'])


def _is_loopback_http(target: str) -> bool:
    lowered = str(target or '').strip().lower()
    return lowered.startswith((
        'http://127.0.0.1:',
        'http://127.0.0.1/',
        'http://localhost:',
        'http://localhost/',
        'http://[::1]:',
        'http://[::1]/',
    ))


def parse_mpv_ipc_probe(duration: Any, track_list: Any, chapter_list: Any) -> dict[str, Any]:
    """Normalize live mpv IPC properties (duration, track-list, chapter-list) into probe_media shape."""
    try:
        dur = max(0.0, float(duration or 0.0))
    except (TypeError, ValueError):
        dur = 0.0

    raw_tracks = track_list if isinstance(track_list, list) else []
    subtitle_tracks: list[dict[str, Any]] = []
    sub_idx = 0
    for track in raw_tracks:
        if not isinstance(track, dict) or track.get('type') != 'sub' or track.get('external'):
            continue
        codec = str(track.get('codec') or 'unknown').strip().lower() or 'unknown'
        language = str(track.get('lang') or 'und').strip().lower() or 'und'
        title = str(track.get('title') or '').strip()
        try:
            sid = int(track.get('id') if track.get('id') is not None else (sub_idx + 1))
        except (TypeError, ValueError):
            sid = sub_idx + 1
        try:
            stream_idx = int(track.get('ff-index') if track.get('ff-index') is not None else sub_idx)
        except (TypeError, ValueError):
            stream_idx = sub_idx
        subtitle_tracks.append({
            'stream_index': stream_idx,
            'subtitle_index': sub_idx,
            'sid': sid,
            'language': language,
            'title': title,
            'codec': codec,
            'is_default': bool(track.get('default')),
            'is_forced': bool(track.get('forced')),
            'is_text': _is_text_codec(codec),
        })
        sub_idx += 1

    raw_chapters = [ch for ch in (chapter_list if isinstance(chapter_list, list) else []) if isinstance(ch, dict)]
    chapters: list[dict[str, Any]] = []
    for idx, ch in enumerate(raw_chapters):
        try:
            start = max(0.0, float(ch.get('time') or 0.0))
        except (TypeError, ValueError):
            continue
        end = start
        if idx + 1 < len(raw_chapters):
            try:
                end = max(start, float(raw_chapters[idx + 1].get('time') or start))
            except (TypeError, ValueError):
                end = start
        elif dur > start:
            end = dur
        chapters.append({
            'index': idx,
            'title': str(ch.get('title') or f'Chapter {idx + 1}').strip(),
            'start': start,
            'end': end,
            'duration': max(0.0, end - start),
            'role': None,
        })

    if dur <= 0.0 and chapters:
        dur = max(float(c.get('end') or 0.0) for c in chapters)

    op_chapter, ed_chapter = detect_op_ed_chapters(chapters, dur)
    return {
        'duration': dur,
        'subtitle_tracks': subtitle_tracks,
        'chapters': chapters,
        'op_chapter': op_chapter,
        'ed_chapter': ed_chapter,
    }


def parse_ffprobe_json(payload: dict[str, Any]) -> dict[str, Any]:
    """Normalize ffprobe JSON output into duration, subtitle_tracks, chapters, op/ed."""
    raw_fmt = payload.get('format')
    fmt: dict[str, Any] = raw_fmt if isinstance(raw_fmt, dict) else {}
    try:
        duration = max(0.0, float(fmt.get('duration') or 0.0))
    except (TypeError, ValueError):
        duration = 0.0

    subtitle_tracks: list[dict[str, Any]] = []
    sub_idx = 0
    for stream in payload.get('streams') or ():
        if not isinstance(stream, dict) or stream.get('codec_type') != 'subtitle':
            continue
        raw_tags = stream.get('tags')
        tags: dict[str, Any] = raw_tags if isinstance(raw_tags, dict) else {}
        raw_disposition = stream.get('disposition')
        disposition: dict[str, Any] = raw_disposition if isinstance(raw_disposition, dict) else {}
        codec = str(stream.get('codec_name') or 'unknown').lower()
        language = str(tags.get('language') or tags.get('LANGUAGE') or 'und').strip().lower()
        title = str(tags.get('title') or tags.get('TITLE') or '').strip()
        subtitle_tracks.append({
            'stream_index': int(stream.get('index', sub_idx)),
            'subtitle_index': sub_idx,
            'sid': sub_idx + 1,
            'language': language or 'und',
            'title': title,
            'codec': codec,
            'is_default': bool(disposition.get('default')),
            'is_forced': bool(disposition.get('forced')),
            'is_text': _is_text_codec(codec),
        })
        sub_idx += 1

    chapters: list[dict[str, Any]] = []
    for idx, ch in enumerate(payload.get('chapters') or ()):
        if not isinstance(ch, dict):
            continue
        raw_tags = ch.get('tags')
        tags: dict[str, Any] = raw_tags if isinstance(raw_tags, dict) else {}
        try:
            start = max(0.0, float(ch.get('start_time') or 0.0))
            end = max(start, float(ch.get('end_time') or start))
        except (TypeError, ValueError):
            continue
        chapters.append({
            'index': idx,
            'title': str(tags.get('title') or tags.get('TITLE') or f'Chapter {idx + 1}').strip(),
            'start': start,
            'end': end,
            'duration': max(0.0, end - start),
            'role': None,
        })

    op_chapter, ed_chapter = detect_op_ed_chapters(chapters, duration)
    return {
        'duration': duration,
        'subtitle_tracks': subtitle_tracks,
        'chapters': chapters,
        'op_chapter': op_chapter,
        'ed_chapter': ed_chapter,
    }


def parse_ffmpeg_probe_output(stderr_text: str) -> dict[str, Any]:
    """Parse streams and chapters from `ffmpeg -hide_banner -i <file>` stderr output."""
    duration = 0.0
    chapters: list[dict[str, Any]] = []
    subtitle_tracks: list[dict[str, Any]] = []
    current_target: tuple[str, dict[str, Any]] | None = None
    in_metadata = False
    sub_idx = 0

    for raw_line in (stderr_text or '').splitlines():
        dur_match = _DURATION_RE.search(raw_line)
        if dur_match and duration == 0.0:
            duration = _parse_hms(*dur_match.groups())
            continue

        ch_match = _CHAPTER_RE.match(raw_line)
        if ch_match:
            idx_text, start_text, end_text = ch_match.groups()
            start = max(0.0, float(start_text))
            end = max(start, float(end_text))
            chapter = {
                'index': int(idx_text),
                'title': f'Chapter {int(idx_text) + 1}',
                'start': start,
                'end': end,
                'duration': max(0.0, end - start),
                'role': None,
            }
            chapters.append(chapter)
            current_target = ('chapter', chapter)
            in_metadata = False
            continue

        sub_match = _SUBTITLE_STREAM_RE.match(raw_line)
        if sub_match:
            stream_idx_text, lang, codec_raw, extra = sub_match.groups()
            codec = codec_raw.strip().lower()
            extra_lower = (extra or '').lower()
            track = {
                'stream_index': int(stream_idx_text),
                'subtitle_index': sub_idx,
                'sid': sub_idx + 1,
                'language': (lang or 'und').strip().lower(),
                'title': '',
                'codec': codec,
                'is_default': '(default)' in extra_lower,
                'is_forced': '(forced)' in extra_lower,
                'is_text': _is_text_codec(codec),
            }
            subtitle_tracks.append(track)
            sub_idx += 1
            current_target = ('subtitle', track)
            in_metadata = False
            continue

        if re.match(r'^\s*Stream\s+#', raw_line):
            current_target = None
            in_metadata = False
            continue

        if current_target is not None:
            if re.match(r'^\s*Metadata:\s*$', raw_line):
                in_metadata = True
                continue
            if in_metadata:
                title_match = _META_TITLE_RE.match(raw_line)
                if title_match:
                    current_target[1]['title'] = title_match.group(1).strip()

    op_chapter, ed_chapter = detect_op_ed_chapters(chapters, duration)
    return {
        'duration': duration,
        'subtitle_tracks': subtitle_tracks,
        'chapters': chapters,
        'op_chapter': op_chapter,
        'ed_chapter': ed_chapter,
    }


def probe_media(source: str | Path, timeout: int | None = None) -> dict[str, Any]:
    """Inspect subtitle tracks (multi-subs) and chapters for a local file or HTTP URL."""
    target = str(source).strip()
    if not target:
        raise ValueError('Origem de mídia vazia.')
    remote = is_remote_source(target)
    loopback_http = _is_loopback_http(target)
    effective_timeout = (
        int(timeout)
        if timeout is not None
        else (90 if loopback_http else (45 if remote else 15))
    )

    ffprobe = find_ffprobe()
    if ffprobe:
        cmd = [ffprobe, '-v', 'quiet', '-print_format', 'json']
        if remote:
            cmd.extend(['-probesize', '1048576', '-analyzeduration', '1000000'])
            if target.lower().startswith(('http://', 'https://')):
                cmd.extend(['-reconnect', '1', '-reconnect_streamed', '1', '-reconnect_delay_max', '3'])
        cmd.extend(['-show_format', '-show_streams', '-show_chapters', target])
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=effective_timeout, check=False, **popen_no_window_kwargs())
        except subprocess.TimeoutExpired as exc:
            if remote:
                raise RuntimeError(
                    f'Timeout ({effective_timeout}s) ao ler faixas e capítulos do stream. '
                    'Para torrents pesados, reproduza o episódio no player (o MCP lê via IPC) ou baixe localmente.'
                ) from exc
            raise
        if result.returncode == 0 and result.stdout.strip():
            payload = json.loads(result.stdout)
            if isinstance(payload, dict):
                return parse_ffprobe_json(payload)

    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError('ffmpeg/ffprobe não encontrado no sistema para inspecionar faixas e capítulos.')
    if remote:
        # Bundled minimal ffmpeg is built with --disable-network; HTTP inspection requires ffprobe
        # or downloading the episode first.
        probe_res = subprocess.run(
            [ffmpeg, '-hide_banner', '-i', target],
            capture_output=True, text=True, timeout=effective_timeout, check=False,
            **popen_no_window_kwargs(),
        )
        parsed = parse_ffmpeg_probe_output(probe_res.stderr)
        if parsed['subtitle_tracks'] or parsed['chapters'] or parsed['duration'] > 0:
            return parsed
        raise RuntimeError('Instale o ffprobe ou baixe o episódio primeiro para inspecionar links remotos.')

    probe_res = subprocess.run(
        [ffmpeg, '-hide_banner', '-i', target],
        capture_output=True, text=True, timeout=effective_timeout, check=False,
        **popen_no_window_kwargs(),
    )
    parsed = parse_ffmpeg_probe_output(probe_res.stderr)
    if not (parsed['subtitle_tracks'] or parsed['chapters'] or parsed['duration'] > 0):
        raise RuntimeError('Não foi possível ler faixas ou capítulos deste arquivo.')
    return parsed


def _iter_srt_blocks(
    srt_text: str,
    *,
    strip_tags: bool = True,
    start_filter: float | None = None,
    end_filter: float | None = None,
    offset_seconds: float = 0.0,
    max_cues: int = 5000,
) -> list[dict[str, Any]]:
    cues: list[dict[str, Any]] = []
    blocks = re.split(r'\r?\n\s*\r?\n', (srt_text or '').strip())
    for block in blocks:
        lines = [line.rstrip() for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        time_idx = 0
        match = _SRT_TIME_RE.search(lines[0])
        if not match and len(lines) >= 2:
            time_idx = 1
            match = _SRT_TIME_RE.search(lines[1])
        if not match:
            continue
        sh, sm, ss, sms, eh, em, es, ems = match.groups()
        start = max(0.0, _parse_hms(sh, sm, f'{ss}.{sms}') + offset_seconds)
        end = max(start + 0.05, _parse_hms(eh, em, f'{es}.{ems}') + offset_seconds)
        if start_filter is not None and end < start_filter:
            continue
        if end_filter is not None and start > end_filter:
            continue
        raw_body = '\n'.join(lines[time_idx + 1:]).strip()
        text = _TAG_STRIP_RE.sub('', raw_body).strip() if strip_tags else raw_body
        if not text:
            continue
        cues.append({'start': start, 'end': end, 'text': text})
        if len(cues) >= max_cues:
            break
    return cues


def parse_srt_cues(
    srt_text: str,
    *,
    start_filter: float | None = None,
    end_filter: float | None = None,
    offset_seconds: float = 0.0,
    max_cues: int = 250,
) -> list[dict[str, Any]]:
    """Parse SRT subtitle text into normalized plain-text {start, end, text} cues."""
    return _iter_srt_blocks(
        srt_text,
        strip_tags=True,
        start_filter=start_filter,
        end_filter=end_filter,
        offset_seconds=offset_seconds,
        max_cues=max_cues,
    )


def merge_srt_segments(segments: list[str]) -> str:
    """Merge multiple SRT strings (e.g., OP + ED), preserving {\\an8} tags, sorted and renumbered."""
    all_cues: list[dict[str, Any]] = []
    for seg in segments:
        if seg and str(seg).strip():
            all_cues.extend(_iter_srt_blocks(str(seg), strip_tags=False, max_cues=10000))
    all_cues.sort(key=lambda c: (c['start'], c['end']))
    return cues_to_srt(all_cues)


def cues_to_srt(cues: list[dict[str, Any]]) -> str:
    """Format normalized {start, end, text} subtitle cues into SRT text."""
    blocks = []
    for idx, cue in enumerate(cues, start=1):
        text = str(cue.get('text') or '').strip()
        if not text:
            continue
        start = max(0.0, float(cue.get('start') or 0.0))
        end = max(start + 0.05, float(cue.get('end') or start))
        blocks.append(f'{idx}\n{format_srt_timestamp(start)} --> {format_srt_timestamp(end)}\n{text}')
    return ('\n\n'.join(blocks) + '\n') if blocks else ''


def shift_srt_timestamps(srt_text: str, offset_seconds: float) -> str:
    """Shift all SRT cue timestamps in srt_text by offset_seconds (clamped >= 0)."""
    offset = float(offset_seconds or 0.0)
    if abs(offset) < 1e-4:
        return srt_text

    def _replace_match(match: re.Match[str]) -> str:
        sh, sm, ss, sms, eh, em, es, ems = match.groups()
        start = max(0.0, _parse_hms(sh, sm, f'{ss}.{sms}') + offset)
        end = max(start + 0.05, _parse_hms(eh, em, f'{es}.{ems}') + offset)
        return f'{format_srt_timestamp(start)} --> {format_srt_timestamp(end)}'

    return _SRT_TIME_RE.sub(_replace_match, srt_text or '')


_ASS_SECTION_RE = re.compile(r'^\s*\[(?:Script Info|V4\+? Styles|Events)\]\s*$', re.MULTILINE | re.IGNORECASE)
_ASS_DIALOGUE_RE = re.compile(r'^\s*Dialogue\s*:', re.MULTILINE | re.IGNORECASE)
_ASS_TIME_RE = re.compile(r'^\s*(\d+):(\d{2}):(\d{2})[.,](\d{1,3})\s*$')


def is_ass_subtitle(text: str | None) -> bool:
    """Return True when text looks like an ASS/SSA subtitle script."""
    if not text:
        return False
    return bool(_ASS_SECTION_RE.search(text) and _ASS_DIALOGUE_RE.search(text))


def count_ass_dialogues(text: str | None) -> int:
    """Count Dialogue events in an ASS/SSA subtitle script."""
    if not text:
        return 0
    return len(_ASS_DIALOGUE_RE.findall(text))


def _parse_ass_time(raw: str) -> float | None:
    match = _ASS_TIME_RE.match(str(raw or ''))
    if not match:
        return None
    hours, mins, secs, frac = match.groups()
    scale = 10 ** len(frac)
    return int(hours) * 3600 + int(mins) * 60 + int(secs) + (int(frac) / scale)


def _split_ass_sections(text: str) -> tuple[list[str], str | None, list[str]]:
    """Split an ASS/SSA script into (lines_before_events, format_line, event_lines)."""
    lines = (text or '').replace('\r\n', '\n').replace('\r', '\n').split('\n')
    events_idx: int | None = None
    for idx, line in enumerate(lines):
        if line.strip().lower() == '[events]':
            events_idx = idx
            break
    if events_idx is None:
        return lines, None, []

    header = lines[: events_idx + 1]
    format_line: str | None = None
    event_lines: list[str] = []
    for line in lines[events_idx + 1:]:
        stripped = line.strip()
        if not stripped:
            continue
        if format_line is None and stripped.lower().startswith('format:'):
            format_line = line
            continue
        event_lines.append(line)
    return header, format_line, event_lines


def _ass_time_columns(format_line: str | None) -> tuple[int, int]:
    if not format_line:
        return 1, 2
    _, _, rest = format_line.partition(':')
    cols = [c.strip().lower() for c in rest.split(',')]
    start_idx = cols.index('start') if 'start' in cols else 1
    end_idx = cols.index('end') if 'end' in cols else 2
    return start_idx, end_idx


def _ass_dialogue_start_time(line: str, start_idx: int) -> float | None:
    if not line.lstrip().lower().startswith('dialogue:'):
        return None
    _, _, rest = line.partition(':')
    parts = rest.split(',', start_idx + 1)
    if len(parts) <= start_idx:
        return None
    return _parse_ass_time(parts[start_idx])


def filter_ass_events_window(
    ass_text: str,
    *,
    start: float | None = None,
    end: float | None = None,
) -> str:
    """Keep header/styles verbatim and filter Dialogue events to [start, end)."""
    if start is None and end is None:
        return (ass_text or '').replace('\r\n', '\n').strip() + '\n'
    header, format_line, events = _split_ass_sections(ass_text)
    start_col, _end_col = _ass_time_columns(format_line)
    kept: list[str] = []
    for ev in events:
        if not ev.lstrip().lower().startswith('dialogue:'):
            kept.append(ev)
            continue
        ev_start = _ass_dialogue_start_time(ev, start_col)
        if ev_start is None:
            continue
        if start is not None and ev_start < start:
            continue
        if end is not None and ev_start >= end:
            continue
        kept.append(ev)
    out = list(header)
    if format_line is not None:
        out.append(format_line)
    out.extend(kept)
    return '\n'.join(out).strip() + '\n'


def merge_ass_events_window(
    existing_ass: str,
    patch_ass: str,
    *,
    start: float,
    end: float,
) -> str:
    """Replace only Dialogue events with start in [start, end), keeping styles and other lines."""
    if not (existing_ass or '').strip():
        return filter_ass_events_window(patch_ass, start=start, end=end)

    base_header, base_fmt, base_events = _split_ass_sections(existing_ass)
    patch_header, patch_fmt, patch_events = _split_ass_sections(patch_ass)
    if not base_header:
        base_header = patch_header
    fmt_line = base_fmt or patch_fmt
    base_start_col, _ = _ass_time_columns(base_fmt or fmt_line)
    patch_start_col, _ = _ass_time_columns(patch_fmt or fmt_line)

    non_dialogues: list[str] = []
    sortable: list[tuple[float, int, str]] = []
    order = 0

    for ev in base_events:
        if not ev.lstrip().lower().startswith('dialogue:'):
            non_dialogues.append(ev)
            continue
        ev_start = _ass_dialogue_start_time(ev, base_start_col)
        if ev_start is not None and start <= ev_start < end:
            continue
        sortable.append((ev_start if ev_start is not None else -1.0, order, ev))
        order += 1

    for ev in patch_events:
        if not ev.lstrip().lower().startswith('dialogue:'):
            continue
        ev_start = _ass_dialogue_start_time(ev, patch_start_col)
        if ev_start is not None and start <= ev_start < end:
            sortable.append((ev_start, order, ev))
            order += 1

    sortable.sort(key=lambda item: (item[0], item[1]))
    out = list(base_header)
    if fmt_line is not None:
        out.append(fmt_line)
    out.extend(non_dialogues)
    out.extend(ev for _t, _o, ev in sortable)
    return '\n'.join(out).strip() + '\n'


def sanitize_ai_subtitle_response(raw_text: str) -> str:
    """Extract clean SRT or ASS/SSA text from an AI response, stripping markdown code fences."""
    normalized = (raw_text or '').replace('\r\n', '\n').strip()
    if not normalized:
        return ''
    fenced_blocks = re.findall(
        r'```(?:ass|ssa|srt|subrip|txt)?\s*\n(.*?)```',
        normalized,
        flags=re.DOTALL | re.IGNORECASE,
    )
    for block in fenced_blocks:
        if is_ass_subtitle(block) or _SRT_TIME_RE.search(block):
            return block.strip() + '\n'
    if fenced_blocks:
        return fenced_blocks[0].strip() + '\n'
    return normalized + '\n'


def sanitize_ai_srt_response(raw_text: str) -> str:
    """Extract clean SRT text from an AI response, stripping markdown code fences if present."""
    return sanitize_ai_subtitle_response(raw_text)


def _srt_time_bounds(srt_text: str) -> tuple[float, float] | None:
    """Return (min_start, max_end) across all SRT cues, or None if none exist."""
    min_start: float | None = None
    max_end: float | None = None
    for match in _SRT_TIME_RE.finditer(srt_text or ''):
        sh, sm, ss, sms, eh, em, es, ems = match.groups()
        start = _parse_hms(sh, sm, f'{ss}.{sms}')
        end = _parse_hms(eh, em, f'{es}.{ems}')
        if min_start is None or start < min_start:
            min_start = start
        if max_end is None or end > max_end:
            max_end = end
    if min_start is None or max_end is None:
        return None
    return min_start, max_end


def srt_max_end_seconds(srt_text: str) -> float | None:
    """Return the largest end timestamp found in srt_text, or None if no valid cues exist."""
    bounds = _srt_time_bounds(srt_text)
    return bounds[1] if bounds is not None else None


def should_shift_relative_srt(
    srt_text: str,
    start_sec: float,
    end_sec: float,
    *,
    explicit_relative: bool = False,
) -> bool:
    """Detect whether cues in srt_text are relative to 00:00 and need +start_sec to match the episode."""
    start_f = max(0.0, float(start_sec))
    dur = max(0.0, float(end_sec) - start_f)
    if start_f <= 0.25 or dur <= 0.0:
        return False
    bounds = _srt_time_bounds(srt_text)
    if explicit_relative:
        if bounds is None:
            return True
        min_start, max_end = bounds
        return min_start < start_f and max_end <= dur + 5.0
    if bounds is None or start_f < 10.0:
        return False
    min_start, max_end = bounds
    return min_start < start_f - 1.0 and max_end <= dur + 5.0


_PLACEHOLDER_CUE_RE = re.compile(r'^\[(?:Legenda|Opening|Ending|(?:OP|ED) Linha \d+)\]$', re.IGNORECASE)


def is_placeholder_srt(srt_text: str) -> bool:
    """Return True when srt_text has no real dialogue cues (only empty or placeholder scaffolding)."""
    cues = parse_srt_cues(srt_text)
    if not cues:
        return True
    return all(_PLACEHOLDER_CUE_RE.match(cue['text'].strip()) for cue in cues)


def build_ai_translation_prompt(
    *,
    anime_title: str = 'Anime',
    segment_role: str | None = None,
    theme_summary: str | None = None,
    songrec_song: str | None = None,
    srt_text: str = '',
    audio_filename: str | None = None,
    segment_start: float | None = None,
    segment_end: float | None = None,
    target_language: str = 'Português (Brasil)',
    lyrics_info: dict[str, Any] | None = None,
) -> str:
    """Build a ready-to-paste AI prompt to translate an SRT or transcribe+translate extracted OP/ED audio."""
    cues = parse_srt_cues(srt_text)
    is_starter = is_placeholder_srt(srt_text)
    role_label = 'Ending (ED)' if segment_role == 'ed' else ('Opening (OP)' if segment_role == 'op' else 'Episódio')
    context_parts = [f'Anime: {anime_title}', f'Trecho: {role_label}']
    song_rec_clean = (songrec_song or '').strip()
    anime_themes_clean = (theme_summary or '').strip()
    if song_rec_clean and anime_themes_clean and song_rec_clean.lower() != anime_themes_clean.lower():
        context_parts.append(f'Música (SongRec/Shazam): {song_rec_clean} | AnimeThemes: {anime_themes_clean}')
    elif song_rec_clean:
        context_parts.append(f'Música (SongRec/Shazam): {song_rec_clean}')
    elif anime_themes_clean:
        context_parts.append(f'Música (AnimeThemes): {anime_themes_clean}')
    seg_dur = None
    if segment_start is not None and segment_end is not None and float(segment_end) > float(segment_start):
        s_f = max(0.0, float(segment_start))
        e_f = float(segment_end)
        seg_dur = e_f - s_f
        context_parts.append(
            f'Timing no episódio: {format_srt_timestamp(s_f)} --> {format_srt_timestamp(e_f)} '
            f'(duração: {format_srt_timestamp(seg_dur)})'
        )
    header = '\n'.join(context_parts)
    is_song_segment = segment_role in {'op', 'ed'}

    if not is_starter:
        unique_spans = {(round(float(c['start']), 2), round(float(c['end']), 2)) for c in cues}
        if is_song_segment:
            rule2 = "2. Mantenha os timestamps exatos (HH:MM:SS,mmm --> HH:MM:SS,mmm), renumerando sequencialmente (1, 2, 3...) se adicionar linhas."
            extra_rule = (
                "\n4. Para cada verso/intervalo, gere DUAS entradas no .srt com o mesmo timestamp: "
                "a primeira com a letra original (em romaji se for japonês, ou no idioma original) no topo usando {\\an8} no início do texto (ex.: {\\an8}Letra original), "
                "e a segunda embaixo (sem {\\an8}) com a tradução em Português (Brasil). "
                "Se a fonte tiver pares bilíngues repetidos no mesmo tempo, mantenha apenas a letra original no topo e a tradução embaixo."
            )
        else:
            rule2 = "2. Mantenha EXATAMENTE os números das falas e os timestamps (HH:MM:SS,mmm --> HH:MM:SS,mmm)."
            extra_rule = (
                "\n4. Algumas falas compartilham o mesmo timestamp (ex.: legenda bilíngue). Gere apenas UMA legenda traduzida por intervalo, sem duplicar texto na tela."
                if len(unique_spans) < len(cues)
                else ""
            )
        return (
            f"{header}\n\n"
            f"Traduza as falas/letras abaixo para {target_language}.\n"
            "Regras importantes:\n"
            "1. Retorne APENAS conteúdo válido no formato .srt.\n"
            f"{rule2}\n"
            "3. Adapte a tradução para soar natural como legenda de anime."
            f"{extra_rule}\n\n"
            "```srt\n"
            f"{srt_text.strip()}\n"
            "```\n"
        )

    audio_hint = f' (arquivo anexo: {audio_filename})' if audio_filename else ''
    dur_limit = format_srt_timestamp(seg_dur) if seg_dur is not None else None
    range_note = f' (de 00:00:00,000 até {dur_limit})' if dur_limit else ''
    timing_hint = ''
    has_non_generic_cues = bool(
        cues and not (len(cues) == 1 and cues[0]['text'].strip() == '[Legenda]')
    )
    if has_non_generic_cues:
        timing_hint = (
            "\n\nReferência inicial de timings detectados (use como guia e ajuste se necessário):\n"
            "```srt\n"
            f"{srt_text.strip()}\n"
            "```"
        )
    elif dur_limit:
        timing_hint = (
            "\n\nIntervalo total sincronizado com o áudio:\n"
            "```srt\n"
            f"1\n00:00:00,000 --> {dur_limit}\n[{role_label}]\n"
            "```"
        )
    if isinstance(lyrics_info, dict):
        synced_srt = str(lyrics_info.get('synced_srt_in_window') or '').strip()
        plain_lyrics = str(lyrics_info.get('plain_lyrics') or '').strip()
        if synced_srt:
            timing_hint += (
                "\n\nLetra sincronizada encontrada via LRCLIB (use como referência e ajuste/traduza dentro da janela):\n"
                "```srt\n"
                f"{synced_srt}\n"
                "```"
            )
        elif plain_lyrics:
            timing_hint += (
                "\n\nLetra original encontrada via LRCLIB:\n"
                "```text\n"
                f"{plain_lyrics[:2500]}\n"
                "```"
            )
    song_top_rule = (
        "3. Para cada verso cantado, gere DUAS entradas com o mesmo timestamp:\n"
        "   - 1ª entrada (topo da tela): comece com `{\\an8}` + letra original (em romaji se japonês, ou idioma original)\n"
        f"   - 2ª entrada (base da tela, sem `{{\\an8}}`): tradução natural para {target_language}\n"
        "   Exemplo:\n"
        "   1\n   00:00:12,000 --> 00:00:16,500\n   {\\an8}Yami no naka de mitsuketa\n\n"
        "   2\n   00:00:12,000 --> 00:00:16,500\n   Encontrei no meio da escuridão\n"
        if is_song_segment
        else f"3. Traduza de forma natural para {target_language} como legenda de fansub.\n"
    )
    return (
        f"{header}\n\n"
        f"Ouça o áudio extraído deste trecho{audio_hint}, transcreva as falas/letras cantadas e traduza para {target_language} no formato .srt.\n"
        "Regras importantes:\n"
        f"1. Os tempos devem começar a partir de 00:00:00,000{range_note}, alinhados ao áudio extraído.\n"
        "2. Use estritamente o formato SubRip (.srt): índice sequencial, `HH:MM:SS,mmm --> HH:MM:SS,mmm` e texto curto (máx. 2 linhas).\n"
        f"{song_top_rule}"
        "4. Retorne APENAS o bloco ```srt``` pronto para colar de volta no editor."
        f"{timing_hint}\n"
    )


def _remote_http_input_flags(target: str) -> list[str]:
    if not is_remote_source(target):
        return []
    flags = ['-probesize', '1048576', '-analyzeduration', '1000000']
    if str(target).strip().lower().startswith(('http://', 'https://')):
        flags.extend(['-reconnect', '1', '-reconnect_streamed', '1', '-reconnect_delay_max', '3'])
    return flags


def extract_subtitle_cues(
    source: str | Path,
    subtitle_index: int = 0,
    *,
    start: float | None = None,
    end: float | None = None,
    max_cues: int = 250,
    timeout: int | None = None,
) -> list[dict[str, Any]]:
    """Extract text subtitle cues for a subtitle track, optionally sliced by [start, end]."""
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError('ffmpeg não encontrado para extrair as falas da legenda.')
    target = str(source).strip()
    remote = is_remote_source(target)
    loopback_http = _is_loopback_http(target)
    effective_timeout = (
        int(timeout)
        if timeout is not None
        else (240 if loopback_http else (90 if remote else 20))
    )

    # For remote HTTP or sliced windows, seeking before -i keeps extraction fast.
    cmd = [ffmpeg, '-v', 'error', '-hide_banner', '-vn', '-an', '-dn']
    cmd.extend(_remote_http_input_flags(target))
    offset = 0.0
    if start is not None and start > 0.0 and remote:
        cmd.extend(['-ss', f'{start:.3f}'])
        offset = float(start)
        if end is not None and end > start:
            cmd.extend(['-t', f'{(end - start):.3f}'])
    elif remote:
        # Cap un-sliced remote preview to avoid downloading the entire file during preview.
        cmd.extend(['-t', '180'])
    cmd.extend(['-i', target, '-map', f'0:s:{int(subtitle_index)}', '-f', 'srt', '-'])

    result = subprocess.run(cmd, capture_output=True, text=True, timeout=effective_timeout, check=False, **popen_no_window_kwargs())
    if result.returncode != 0:
        msg = (result.stderr or '').strip() or 'Falha ao extrair a faixa de legenda.'
        raise RuntimeError(msg[-400:])
    return parse_srt_cues(
        result.stdout,
        start_filter=start if not remote else None,
        end_filter=end if not remote else None,
        offset_seconds=offset,
        max_cues=max_cues,
    )


def extract_subtitle_ass(
    source: str | Path,
    subtitle_index: int = 0,
    *,
    start: float | None = None,
    end: float | None = None,
    timeout: int | None = None,
) -> str:
    """Extract an ASS track (full or sliced [start, end) with -copyts), preserving styles."""
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError('ffmpeg não encontrado para extrair a legenda ASS.')
    target = str(source).strip()
    remote = is_remote_source(target)
    loopback_http = _is_loopback_http(target)
    effective_timeout = (
        int(timeout)
        if timeout is not None
        else (240 if loopback_http else (90 if remote else 20))
    )

    def _build_cmd(*, stream_copy: bool) -> list[str]:
        cmd = [ffmpeg, '-v', 'error', '-hide_banner', '-vn', '-an', '-dn']
        cmd.extend(_remote_http_input_flags(target))
        if start is not None or end is not None:
            cmd.append('-copyts')
            if start is not None and start > 0.0:
                cmd.extend(['-ss', f'{start:.3f}'])
            if end is not None:
                base_s = float(start) if (start is not None and start > 0.0) else 0.0
                if end > base_s:
                    cmd.extend(['-t', f'{(end - base_s):.3f}'])
        cmd.extend(['-i', target, '-map', f'0:s:{int(subtitle_index)}'])
        if stream_copy:
            cmd.extend(['-c:s', 'copy'])
        cmd.extend(['-f', 'ass', '-'])
        return cmd

    def _run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                cmd, capture_output=True, text=True, timeout=effective_timeout, check=False, **popen_no_window_kwargs(),
            )
        except subprocess.TimeoutExpired as exc:
            hint = (
                f'Timeout ({effective_timeout}s) extraindo a legenda ASS completa via stream. '
                'Extraia em trechos de 3 minutos passando `start` e `end` (ex.: 0..180, 180..360) '
                'ou baixe o episódio antes com `download_episode`.'
            )
            raise RuntimeError(hint) from exc

    # Stream-copy first to preserve ASS/SSA headers, [V4+ Styles], and exact tags byte-for-byte.
    result = _run(_build_cmd(stream_copy=True))
    if result.returncode == 0 and is_ass_subtitle(result.stdout):
        return filter_ass_events_window(result.stdout, start=start, end=end)

    # Fall back to transcoding to ASS if the embedded track isn't already ASS/SSA (e.g. SubRip).
    result = _run(_build_cmd(stream_copy=False))
    if result.returncode != 0:
        msg = (result.stderr or '').strip() or 'Falha ao extrair a faixa de legenda ASS.'
        raise RuntimeError(msg[-400:])
    return filter_ass_events_window(result.stdout, start=start, end=end)


def parse_silence_detect_segments(
    stderr_text: str,
    total_duration: float,
    *,
    min_segment_seconds: float = 0.35,
) -> list[dict[str, float]]:
    """Invert FFmpeg silencedetect output into voiced/active audio intervals within [0, total_duration]."""
    duration = max(0.0, float(total_duration or 0.0))
    if duration <= 0.0:
        return []

    silences: list[tuple[float, float]] = []
    pending_start: float | None = None
    for line in (stderr_text or '').splitlines():
        m_start = _SILENCE_START_RE.search(line)
        if m_start:
            pending_start = max(0.0, float(m_start.group(1)))
            continue
        m_end = _SILENCE_END_RE.search(line)
        if m_end:
            s_end = min(duration, max(0.0, float(m_end.group(1))))
            s_start = pending_start if pending_start is not None else 0.0
            if s_end > s_start:
                silences.append((min(s_start, duration), s_end))
            pending_start = None

    if pending_start is not None and pending_start < duration:
        silences.append((pending_start, duration))

    if not silences:
        return []

    active: list[dict[str, float]] = []
    cursor = 0.0
    for s_start, s_end in sorted(silences):
        if s_start - cursor >= min_segment_seconds:
            active.append({'start': round(cursor, 3), 'end': round(s_start, 3)})
        cursor = max(cursor, s_end)
    if duration - cursor >= min_segment_seconds:
        active.append({'start': round(cursor, 3), 'end': round(duration, 3)})
    return active


def detect_audio_segments(
    source: str | Path,
    *,
    start: float | None = None,
    end: float | None = None,
    audio_index: int = 0,
    noise_db: int = -26,
    min_silence: float = 0.45,
    timeout: int | None = None,
) -> list[dict[str, float]]:
    """Detect paused/voiced audio intervals via FFmpeg silencedetect when available."""
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return []
    target = str(source).strip()
    remote = is_remote_source(target)
    loopback_http = _is_loopback_http(target)
    effective_timeout = (
        int(timeout)
        if timeout is not None
        else (240 if loopback_http else (90 if remote else 30))
    )

    cmd = [ffmpeg, '-hide_banner', '-vn', '-sn', '-dn']
    cmd.extend(_remote_http_input_flags(target))
    total_dur = 0.0
    if start is not None and end is not None and end > start:
        total_dur = float(end) - float(start)
        cmd.extend(['-ss', f'{float(start):.3f}', '-t', f'{total_dur:.3f}'])
    cmd.extend([
        '-i', target,
        '-map', f'0:a:{int(audio_index)}',
        '-af', f'silencedetect=noise={int(noise_db)}dB:d={float(min_silence):.2f}',
        '-f', 'null', '-',
    ])
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=effective_timeout, check=False, **popen_no_window_kwargs())
    except Exception:
        return []
    if res.returncode != 0:
        return []
    if total_dur <= 0.0:
        parsed_dur = parse_ffmpeg_probe_output(res.stderr).get('duration', 0.0)
        total_dur = float(parsed_dur or 0.0)
    segments = parse_silence_detect_segments(res.stderr, total_dur)
    if segments or remote or int(noise_db) > -26:
        return segments

    # Rock/pop anime themes often stay louder than -26 dB throughout; adapt threshold via volumedetect.
    vol_cmd = [ffmpeg, '-hide_banner', '-vn', '-sn', '-dn']
    if start is not None and end is not None and end > start:
        vol_cmd.extend(['-ss', f'{float(start):.3f}', '-t', f'{total_dur:.3f}'])
    vol_cmd.extend(['-i', target, '-map', f'0:a:{int(audio_index)}', '-af', 'volumedetect', '-f', 'null', '-'])
    try:
        vol_res = subprocess.run(vol_cmd, capture_output=True, text=True, timeout=effective_timeout, check=False, **popen_no_window_kwargs())
    except Exception:
        return segments
    m_mean = re.search(r'mean_volume:\s*([-0-9.]+)\s*dB', vol_res.stderr or '')
    if not m_mean:
        return segments
    mean_db = float(m_mean.group(1))
    adaptive_db = max(-24, min(-12, int(round(mean_db - 4.0))))
    adapt_cmd = [ffmpeg, '-hide_banner', '-vn', '-sn', '-dn']
    if start is not None and end is not None and end > start:
        adapt_cmd.extend(['-ss', f'{float(start):.3f}', '-t', f'{total_dur:.3f}'])
    adapt_cmd.extend([
        '-i', target,
        '-map', f'0:a:{int(audio_index)}',
        '-af', f'silencedetect=noise={adaptive_db}dB:d=0.22',
        '-f', 'null', '-',
    ])
    try:
        adapt_res = subprocess.run(adapt_cmd, capture_output=True, text=True, timeout=effective_timeout, check=False, **popen_no_window_kwargs())
    except Exception:
        return segments
    if adapt_res.returncode != 0:
        return segments
    return parse_silence_detect_segments(adapt_res.stderr, total_dur, min_segment_seconds=0.8)


def extract_audio_segment(
    source: str | Path,
    start: float,
    end: float,
    dest_path: str | Path,
    *,
    audio_index: int = 0,
    timeout: int | None = None,
) -> Path:
    """Extract an episode audio segment [start, end] cleanly via .wav (or .mka copy fallback)."""
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError('ffmpeg não encontrado para extrair o áudio da Opening.')
    start_f = max(0.0, float(start))
    end_f = float(end)
    if end_f <= start_f:
        raise ValueError('O fim do intervalo deve ser maior que o início.')
    duration = end_f - start_f
    target = str(source).strip()
    remote = is_remote_source(target)
    loopback_http = _is_loopback_http(target)
    effective_timeout = (
        int(timeout)
        if timeout is not None
        else (240 if loopback_http else (90 if remote else 45))
    )

    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part_wav = dest.with_name(f'{dest.name}.part')
    part_wav.unlink(missing_ok=True)

    http_flags = _remote_http_input_flags(target)
    wav_cmd = [
        ffmpeg, '-y', '-v', 'error', '-hide_banner',
        '-vn', '-sn', '-dn',
        *http_flags,
        '-ss', f'{start_f:.3f}',
        '-t', f'{duration:.3f}',
        '-i', target,
        '-map', f'0:a:{int(audio_index)}',
        '-c:a', 'pcm_s16le',
        '-f', 'wav',
        str(part_wav),
    ]
    try:
        res = subprocess.run(wav_cmd, capture_output=True, text=True, timeout=effective_timeout, check=False, **popen_no_window_kwargs())
    except subprocess.TimeoutExpired as exc:
        part_wav.unlink(missing_ok=True)
        raise RuntimeError(
            f'Timeout ({effective_timeout}s) extraindo áudio do stream remoto. '
            'Você pode tentar novamente ou chamar extract_segment_for_ai(extract_audio=false) / baixar o episódio.'
        ) from exc
    if res.returncode == 0 and part_wav.is_file() and part_wav.stat().st_size > 0:
        part_wav.replace(dest)
        return dest
    part_wav.unlink(missing_ok=True)

    # Fallback: lossless stream copy to Matroska Audio (.mka) works even without PCM encoder
    mka_dest = dest.with_suffix('.mka')
    part_mka = mka_dest.with_name(f'{mka_dest.name}.part')
    part_mka.unlink(missing_ok=True)
    mka_cmd = [
        ffmpeg, '-y', '-v', 'error', '-hide_banner',
        '-vn', '-sn', '-dn',
        *http_flags,
        '-ss', f'{start_f:.3f}',
        '-t', f'{duration:.3f}',
        '-i', target,
        '-map', f'0:a:{int(audio_index)}',
        '-c:a', 'copy',
        '-f', 'matroska',
        str(part_mka),
    ]
    try:
        fallback = subprocess.run(mka_cmd, capture_output=True, text=True, timeout=effective_timeout, check=False, **popen_no_window_kwargs())
    except subprocess.TimeoutExpired as exc:
        part_mka.unlink(missing_ok=True)
        raise RuntimeError(
            f'Timeout ({effective_timeout}s) copiando áudio do stream remoto. '
            'Você pode tentar novamente ou chamar extract_segment_for_ai(extract_audio=false) / baixar o episódio.'
        ) from exc
    if fallback.returncode == 0 and part_mka.is_file() and part_mka.stat().st_size > 0:
        part_mka.replace(mka_dest)
        return mka_dest
    part_mka.unlink(missing_ok=True)

    err = (res.stderr or fallback.stderr or '').strip()
    if remote:
        raise RuntimeError(err[-400:] or 'Falha ao extrair áudio do link remoto (verifique o ffmpeg ou baixe o episódio).')
    raise RuntimeError(err[-400:] or 'Falha ao extrair o áudio deste segmento.')


def encode_audio_for_mcp(
    source_audio: str | Path,
    *,
    max_bytes: int = 16 * 1024 * 1024,
    soft_target_bytes: int = 4 * 1024 * 1024,
    preferred_format: str = 'auto',
    timeout: int = 45,
) -> tuple[bytes, str, str]:
    """Return compact (bytes, mime_type, preset_name) so audio base64 fits comfortably in MCP payloads."""
    src_path = Path(source_audio)
    if not src_path.is_file():
        raise FileNotFoundError(f'Arquivo de áudio não encontrado: {src_path}')
    orig_size = src_path.stat().st_size
    suffix = src_path.suffix.lower()
    orig_mime = 'audio/x-matroska' if suffix == '.mka' else ('audio/mpeg' if suffix == '.mp3' else 'audio/wav')
    fmt = str(preferred_format or 'auto').strip().lower()

    if (fmt == 'raw' and orig_size <= max_bytes) or (fmt == 'auto' and orig_size <= soft_target_bytes and orig_size <= max_bytes):
        return src_path.read_bytes(), orig_mime, 'original'

    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        if orig_size <= max_bytes:
            return src_path.read_bytes(), orig_mime, 'original'
        raise RuntimeError(
            f'Áudio ({orig_size} bytes) excede {max_bytes} bytes e ffmpeg não está disponível para compactar.'
        )

    presets: dict[str, tuple[str, str, list[str]]] = {
        'wav_16k_mono': ('.wav', 'audio/wav', ['-ac', '1', '-ar', '16000', '-c:a', 'pcm_s16le', '-f', 'wav']),
        'mp3_64k': ('.mp3', 'audio/mpeg', ['-ac', '1', '-ar', '24000', '-c:a', 'libmp3lame', '-b:a', '64k', '-f', 'mp3']),
        'wav_8k_mono': ('.wav', 'audio/wav', ['-ac', '1', '-ar', '8000', '-c:a', 'pcm_s16le', '-f', 'wav']),
    }
    if fmt == 'mp3':
        order = ['mp3_64k', 'wav_16k_mono', 'wav_8k_mono']
    elif fmt == 'wav':
        order = ['wav_16k_mono', 'wav_8k_mono']
    else:
        order = ['wav_16k_mono', 'mp3_64k', 'wav_8k_mono']

    last_size = orig_size
    with tempfile.TemporaryDirectory(prefix='anime-nyaa-mcp-audio-') as tmp_dir:
        tmp_root = Path(tmp_dir)
        for preset_name in order:
            ext, mime_type, ff_args = presets[preset_name]
            out_path = tmp_root / f'audio_{preset_name}{ext}'
            cmd = [ffmpeg, '-y', '-v', 'error', '-hide_banner', '-i', str(src_path), '-vn', '-sn', '-dn', *ff_args, str(out_path)]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False, **popen_no_window_kwargs())
            if res.returncode == 0 and out_path.is_file():
                out_size = out_path.stat().st_size
                if 0 < out_size <= max_bytes:
                    return out_path.read_bytes(), mime_type, preset_name
                if out_size > 0:
                    last_size = out_size

    if orig_size <= max_bytes:
        return src_path.read_bytes(), orig_mime, 'original'
    raise ValueError(
        f'Mesmo após compactação o áudio tem {last_size} bytes (limite: {max_bytes} bytes). Reduza o intervalo start/end.'
    )


def build_segment_timing_report(
    source: str | Path,
    start: float,
    end: float,
    *,
    segment_role: str = 'op',
    audio_path: str | Path | None = None,
    subtitle_tracks: list[dict[str, Any]] | None = None,
    selected_sub_index: int | None = None,
    strict_track: bool = False,
    timeout: int | None = None,
    on_stage: Callable[[str, Any], None] | None = None,
) -> dict[str, Any]:
    """Build relative + episode timing and an editable .srt scaffold for OP or ED."""
    role = 'ed' if str(segment_role).lower() == 'ed' else 'op'
    short_tag = 'ED' if role == 'ed' else 'OP'
    full_label = 'Ending' if role == 'ed' else 'Opening'
    start_f = max(0.0, float(start))
    end_f = float(end)
    if end_f <= start_f:
        raise ValueError(f'O fim da {full_label} deve ser maior que o início.')
    duration = end_f - start_f

    # 1) Check embedded text tracks inside the target window (strictly chosen track or prioritized fallback)
    candidate_tracks: list[dict[str, Any]] = [
        t for t in (subtitle_tracks or ()) if isinstance(t, dict) and t.get('is_text')
    ]
    if selected_sub_index is not None:
        if strict_track:
            candidate_tracks = [
                t for t in candidate_tracks if int(t.get('subtitle_index', -1)) == int(selected_sub_index)
            ]
        else:
            candidate_tracks.sort(key=lambda t: 0 if int(t.get('subtitle_index', -1)) == int(selected_sub_index) else 1)

    matched_track: dict[str, Any] | None = None
    episode_cues: list[dict[str, Any]] = []
    relative_cues: list[dict[str, Any]] = []
    for track in candidate_tracks:
        if on_stage is not None:
            on_stage('subtitle_track', track)
        idx = int(track.get('subtitle_index', 0))
        try:
            cues = extract_subtitle_cues(source, subtitle_index=idx, start=start_f, end=end_f, timeout=timeout)
        except Exception:
            cues = []
        if cues:
            matched_track = track
            episode_cues = cues
            for cue in cues:
                rel_s = max(0.0, float(cue['start']) - start_f)
                rel_e = min(duration, max(rel_s + 0.1, float(cue['end']) - start_f))
                relative_cues.append({'start': rel_s, 'end': rel_e, 'text': cue['text']})
            break

    # 2) Detect voiced audio segments on extracted local WAV (fast) or directly on source
    audio_segments: list[dict[str, float]] = []
    if not relative_cues:
        if on_stage is not None:
            on_stage('silence_detect', None)
        if audio_path and Path(audio_path).is_file():
            audio_segments = detect_audio_segments(audio_path, timeout=timeout)
        else:
            audio_segments = detect_audio_segments(source, start=start_f, end=end_f, timeout=timeout)

    # 3) Render ready-to-edit SRT synchronized with the extracted audio (00:00:00,000 base)
    srt_blocks: list[str] = []
    if relative_cues:
        for i, cue in enumerate(relative_cues, start=1):
            srt_blocks.append(
                f"{i}\n{format_srt_timestamp(cue['start'])} --> {format_srt_timestamp(cue['end'])}\n{cue['text']}"
            )
    elif audio_segments:
        for i, seg in enumerate(audio_segments, start=1):
            srt_blocks.append(
                f"{i}\n{format_srt_timestamp(seg['start'])} --> {format_srt_timestamp(seg['end'])}\n[{short_tag} Linha {i}]"
            )
    else:
        srt_blocks.append(
            f"1\n{format_srt_timestamp(0.0)} --> {format_srt_timestamp(duration)}\n[{full_label}]"
        )

    srt_text = '\n\n'.join(srt_blocks) + '\n'
    return {
        'role': role,
        'start': start_f,
        'end': end_f,
        'duration': duration,
        'start_srt': format_srt_timestamp(start_f),
        'end_srt': format_srt_timestamp(end_f),
        'duration_srt': format_srt_timestamp(duration),
        'start_ass': format_ass_timestamp(start_f),
        'end_ass': format_ass_timestamp(end_f),
        'existing_sub_track': matched_track,
        'episode_cues': episode_cues,
        'relative_cues': relative_cues,
        'audio_segments': audio_segments,
        'srt_text': srt_text,
    }


def build_opening_timing_report(
    source: str | Path,
    start: float,
    end: float,
    *,
    audio_path: str | Path | None = None,
    subtitle_tracks: list[dict[str, Any]] | None = None,
    selected_sub_index: int | None = None,
    timeout: int | None = None,
) -> dict[str, Any]:
    """Compatibility wrapper building a timing report for an Opening segment."""
    return build_segment_timing_report(
        source,
        start,
        end,
        segment_role='op',
        audio_path=audio_path,
        subtitle_tracks=subtitle_tracks,
        selected_sub_index=selected_sub_index,
        timeout=timeout,
    )
