"""Persistent episode downloader and stable hash-based download index."""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

from ...storage import settings
from . import torrent

_INDEX_LOCK = threading.RLock()
_CHUNK_SIZE = 64 * 1024
_BTIH_RE = re.compile(r'urn:btih:([A-Za-z0-9]+)', re.IGNORECASE)
_UNSAFE_PATH_CHARS_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def downloads_index_path() -> Path:
    """Return path to the persistent hash-to-file download index."""
    return Path.home() / '.local' / 'share' / 'anime-nyaa' / 'downloads.json'


def custom_subtitles_index_path() -> Path:
    """Return path to the persistent hash-to-SRT custom subtitle index."""
    return Path.home() / '.local' / 'share' / 'anime-nyaa' / 'subtitles.json'


def extract_info_hash(magnet: str) -> str:
    """Return a canonical lowercase hex BitTorrent info hash (or stable hash fallback)."""
    text = (magnet or '').strip()
    if not text:
        return ''
    match = _BTIH_RE.search(text)
    if match:
        raw_hash = match.group(1).strip()
        if len(raw_hash) == 40 and all(c in '0123456789abcdefABCDEF' for c in raw_hash):
            return raw_hash.lower()
        if len(raw_hash) == 32:
            try:
                return base64.b32decode(raw_hash.upper()).hex()
            except Exception:
                pass
        return raw_hash.lower()
    # Fallback for non-btih magnets or identifiers
    parsed = urlparse(text)
    if parsed.scheme == 'magnet':
        qs = parse_qs(parsed.query)
        xts = sorted(qs.get('xt') or [])
        if xts:
            return hashlib.sha256('|'.join(xts).encode('utf-8')).hexdigest()[:40]
    return hashlib.sha256(text.encode('utf-8')).hexdigest()[:40]


def _normalize_rel_name(file_name: str | None) -> str:
    return str(file_name or '').replace('\\', '/').strip().lower()


def is_loopback_proxy_url(url: str | None) -> bool:
    """Return True for ephemeral local torrent proxy URLs (http://127.0.0.1:<port>/...)."""
    raw = str(url or '').strip()
    if not raw:
        return False
    parsed = urlparse(raw)
    if parsed.scheme.lower() != 'http':
        return False
    return (parsed.hostname or '').lower() in {'127.0.0.1', 'localhost', '::1'} and bool(parsed.port)


def episode_download_hash(
    *,
    magnet: str | None = None,
    file_index: int | None = None,
    file_name: str | None = None,
    stream_url: str | None = None,
) -> str:
    """Return a deterministic short hash tying a downloaded file to its source episode."""
    url = (stream_url or '').strip()
    info_hash = extract_info_hash(magnet or '')
    # Ignore ephemeral loopback proxy URLs when a stable magnet info-hash is available.
    if url and not (info_hash and is_loopback_proxy_url(url)):
        return hashlib.sha256(f'url|{url}'.encode('utf-8')).hexdigest()[:16]
    if not info_hash:
        return ''
    norm_name = _normalize_rel_name(file_name)
    if file_index is not None and int(file_index) >= 0:
        seed = f'torrent|{info_hash}|{int(file_index)}|{norm_name}'
    else:
        seed = f'torrent|{info_hash}|auto|{norm_name}'
    return hashlib.sha256(seed.encode('utf-8')).hexdigest()[:16]


def lookup_hashes(
    *,
    magnet: str | None = None,
    file_index: int | None = None,
    file_name: str | None = None,
    stream_url: str | None = None,
) -> list[str]:
    """Return ordered candidate download hashes (with and without filename fallback)."""
    candidates: list[str] = []
    primary = episode_download_hash(
        magnet=magnet,
        file_index=file_index,
        file_name=file_name,
        stream_url=stream_url,
    )
    if primary:
        candidates.append(primary)
    if not stream_url and magnet and file_name:
        no_name = episode_download_hash(
            magnet=magnet,
            file_index=file_index,
            file_name=None,
            stream_url=None,
        )
        if no_name and no_name not in candidates:
            candidates.append(no_name)
    return candidates


def sanitize_folder_name(name: str | None, fallback: str = 'Anime') -> str:
    text = _UNSAFE_PATH_CHARS_RE.sub(' ', str(name or '')).strip(' .')
    text = re.sub(r'\s+', ' ', text).strip()
    if not text or text in ('.', '..'):
        return fallback
    return text[:120]


def sanitize_filename(name: str | None, fallback: str = 'episode.mkv') -> str:
    raw = str(name or '').replace('\\', '/').split('/')[-1].strip()
    cleaned = _UNSAFE_PATH_CHARS_RE.sub(' ', raw).strip(' .')
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    if not cleaned or cleaned in ('.', '..'):
        return fallback
    return cleaned[:180]


def build_download_path(
    anime_title: str | None,
    file_name: str | None,
    download_hash: str,
    *,
    fallback_title: str = 'Anime',
) -> Path:
    """Build a collision-safe target path inside the user's downloads directory."""
    folder = settings.downloads_directory() / sanitize_folder_name(anime_title, fallback=fallback_title)
    clean_name = sanitize_filename(file_name)
    stem, ext = os.path.splitext(clean_name)
    if not ext or ext.lower() not in torrent.VIDEO_EXTENSIONS:
        ext = '.mkv'
    tag = (download_hash or 'local')[:8]
    return folder / f'{stem} [{tag}]{ext}'


def build_custom_subtitle_path(
    anime_title: str,
    file_name: str,
    download_hash: str,
    *,
    fallback_title: str = 'Anime',
) -> Path:
    """Build deterministic custom .srt path inside the persistent Downloads directory."""
    folder = settings.downloads_directory() / sanitize_folder_name(anime_title, fallback=fallback_title)
    clean_name = sanitize_filename(file_name)
    stem, _ext = os.path.splitext(clean_name)
    tag = (download_hash or 'local')[:8]
    return folder / f'{stem} - legenda [{tag}].srt'


def _load_json_index(index_path: Path) -> dict[str, dict[str, Any]]:
    with _INDEX_LOCK:
        try:
            payload = json.loads(index_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}
        return payload if isinstance(payload, dict) else {}


def _write_json_index(index_path: Path, index: dict[str, dict[str, Any]]) -> None:
    index_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = index_path.with_suffix('.tmp')
    tmp.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(index_path)


def load_index() -> dict[str, dict[str, Any]]:
    return _load_json_index(downloads_index_path())


def _write_index(index: dict[str, dict[str, Any]]) -> None:
    _write_json_index(downloads_index_path(), index)


def _register_indexed_file(
    index_path: Path,
    dest_path: Path,
    *,
    magnet: str | None = None,
    file_index: int | None = None,
    file_name: str | None = None,
    stream_url: str | None = None,
    anime_id: Any = None,
    episode_number: int | None = None,
    source_type: str | None = None,
    extra_fields: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    resolved = Path(dest_path)
    if not resolved.is_file():
        return None
    try:
        size_bytes = resolved.stat().st_size
    except OSError:
        return None
    if size_bytes <= 0:
        return None

    hashes = lookup_hashes(
        magnet=magnet,
        file_index=file_index,
        file_name=file_name,
        stream_url=stream_url,
    )
    if not hashes:
        return None

    entry: dict[str, Any] = {
        'hash': hashes[0],
        'path': str(resolved),
        'source_type': source_type or ('archive' if stream_url else 'torrent'),
        'info_hash': extract_info_hash(magnet or '') if magnet else '',
        'magnet': magnet or '',
        'file_index': file_index,
        'file_name': file_name or resolved.name,
        'stream_url': stream_url or '',
        'anime_id': anime_id,
        'episode_number': episode_number,
        'size_bytes': size_bytes,
        'downloaded_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
    }
    if extra_fields:
        for k, v in extra_fields.items():
            if v is not None:
                entry[k] = v
    with _INDEX_LOCK:
        index = _load_json_index(index_path)
        for key in hashes:
            index[key] = entry
        _write_json_index(index_path, index)
    return entry


def _find_indexed_record(
    index_path: Path,
    *,
    magnet: str | None = None,
    file_index: int | None = None,
    file_name: str | None = None,
    stream_url: str | None = None,
) -> tuple[Path, dict[str, Any]] | None:
    hashes = lookup_hashes(
        magnet=magnet,
        file_index=file_index,
        file_name=file_name,
        stream_url=stream_url,
    )
    if not hashes:
        return None
    with _INDEX_LOCK:
        index = _load_json_index(index_path)
        stale_keys: set[str] = set()
        stale_paths: set[str] = set()
        stale_hashes: set[str] = set()
        found_result: tuple[Path, dict[str, Any]] | None = None
        for key in hashes:
            entry = index.get(key)
            if not isinstance(entry, dict):
                continue
            raw_path = entry.get('path')
            candidate = Path(raw_path) if raw_path else None
            try:
                is_valid = bool(candidate and candidate.is_file() and candidate.stat().st_size > 0)
            except OSError:
                is_valid = False
            if is_valid and candidate is not None:
                found_result = (candidate, dict(entry))
                break
            stale_keys.add(key)
            if raw_path:
                stale_paths.add(str(raw_path))
            if entry.get('hash'):
                stale_hashes.add(str(entry['hash']))
        if stale_keys:
            for existing_key, existing_entry in list(index.items()):
                if existing_key in stale_keys or (
                    isinstance(existing_entry, dict)
                    and (
                        existing_entry.get('path') in stale_paths
                        or existing_entry.get('hash') in stale_hashes
                    )
                ):
                    index.pop(existing_key, None)
            try:
                _write_json_index(index_path, index)
            except OSError:
                pass
        return found_result


def _find_indexed_file(
    index_path: Path,
    *,
    magnet: str | None = None,
    file_index: int | None = None,
    file_name: str | None = None,
    stream_url: str | None = None,
) -> Path | None:
    record = _find_indexed_record(
        index_path,
        magnet=magnet,
        file_index=file_index,
        file_name=file_name,
        stream_url=stream_url,
    )
    return record[0] if record is not None else None


def _remove_indexed_record(
    index_path: Path,
    *,
    magnet: str | None = None,
    file_index: int | None = None,
    file_name: str | None = None,
    stream_url: str | None = None,
    delete_file: bool = False,
) -> bool:
    hashes = lookup_hashes(
        magnet=magnet,
        file_index=file_index,
        file_name=file_name,
        stream_url=stream_url,
    )
    if not hashes:
        return False
    removed = False
    target_paths: set[Path] = set()
    target_raw_paths: set[str] = set()
    target_hashes: set[str] = set()
    with _INDEX_LOCK:
        index = _load_json_index(index_path)
        for key in hashes:
            entry = index.pop(key, None)
            if isinstance(entry, dict):
                removed = True
                if entry.get('path'):
                    target_raw_paths.add(str(entry['path']))
                    target_paths.add(Path(entry['path']))
                if entry.get('hash'):
                    target_hashes.add(str(entry['hash']))
        if removed:
            for existing_key, existing_entry in list(index.items()):
                if isinstance(existing_entry, dict) and (
                    existing_entry.get('path') in target_raw_paths
                    or existing_entry.get('hash') in target_hashes
                ):
                    index.pop(existing_key, None)
            _write_json_index(index_path, index)
    if delete_file:
        for path in target_paths:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
    return removed


def register_download(
    dest_path: Path,
    *,
    magnet: str | None = None,
    file_index: int | None = None,
    file_name: str | None = None,
    stream_url: str | None = None,
    anime_id: Any = None,
    episode_number: int | None = None,
    source_type: str | None = None,
) -> dict[str, Any] | None:
    """Record a completed download in downloads.json indexed by stable episode hash(es)."""
    return _register_indexed_file(
        downloads_index_path(),
        dest_path,
        magnet=magnet,
        file_index=file_index,
        file_name=file_name,
        stream_url=stream_url,
        anime_id=anime_id,
        episode_number=episode_number,
        source_type=source_type,
    )


def find_existing_download(
    *,
    magnet: str | None = None,
    file_index: int | None = None,
    file_name: str | None = None,
    stream_url: str | None = None,
) -> Path | None:
    """Return local file Path if the episode was already downloaded and still exists."""
    return _find_indexed_file(
        downloads_index_path(),
        magnet=magnet,
        file_index=file_index,
        file_name=file_name,
        stream_url=stream_url,
    )


def remove_download_record(
    *,
    magnet: str | None = None,
    file_index: int | None = None,
    file_name: str | None = None,
    stream_url: str | None = None,
    delete_file: bool = False,
) -> bool:
    """Remove download index entry (and optionally delete the local file)."""
    return _remove_indexed_record(
        downloads_index_path(),
        magnet=magnet,
        file_index=file_index,
        file_name=file_name,
        stream_url=stream_url,
        delete_file=delete_file,
    )


def register_custom_subtitle(
    srt_path: Path,
    *,
    magnet: str | None = None,
    file_index: int | None = None,
    file_name: str | None = None,
    stream_url: str | None = None,
    anime_id: Any = None,
    episode_number: int | None = None,
    source_type: str | None = None,
    subtitle_sid: int | None = None,
) -> dict[str, Any] | None:
    """Record a custom external .srt file in subtitles.json indexed by stable episode hash(es)."""
    extra = {'subtitle_sid': int(subtitle_sid)} if subtitle_sid is not None and int(subtitle_sid) > 0 else None
    return _register_indexed_file(
        custom_subtitles_index_path(),
        srt_path,
        magnet=magnet,
        file_index=file_index,
        file_name=file_name,
        stream_url=stream_url,
        anime_id=anime_id,
        episode_number=episode_number,
        source_type=source_type,
        extra_fields=extra,
    )


def find_custom_subtitle_record(
    *,
    magnet: str | None = None,
    file_index: int | None = None,
    file_name: str | None = None,
    stream_url: str | None = None,
) -> tuple[Path, dict[str, Any]] | None:
    """Return (Path, record_dict) for an attached custom subtitle if present on disk."""
    return _find_indexed_record(
        custom_subtitles_index_path(),
        magnet=magnet,
        file_index=file_index,
        file_name=file_name,
        stream_url=stream_url,
    )


def is_segment_custom_subtitle(srt_path: str | Path) -> bool:
    """Return True when the custom .srt only covers OP/ED segments rather than the full episode."""
    parts_path = Path(f'{srt_path}.parts.json')
    if not parts_path.is_file():
        return False
    try:
        raw = json.loads(parts_path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(raw, dict):
        return False
    if str(raw.get('episode') or '').strip():
        return False
    return any(bool(str(raw.get(role) or '').strip()) for role in ('op', 'ed'))


def find_custom_subtitle(
    *,
    magnet: str | None = None,
    file_index: int | None = None,
    file_name: str | None = None,
    stream_url: str | None = None,
) -> Path | None:
    """Return custom external .srt Path if attached to this episode and still on disk."""
    return _find_indexed_file(
        custom_subtitles_index_path(),
        magnet=magnet,
        file_index=file_index,
        file_name=file_name,
        stream_url=stream_url,
    )


def remove_custom_subtitle(
    *,
    magnet: str | None = None,
    file_index: int | None = None,
    file_name: str | None = None,
    stream_url: str | None = None,
    delete_file: bool = False,
) -> bool:
    """Remove custom subtitle index entry (and optionally delete the .srt file)."""
    return _remove_indexed_record(
        custom_subtitles_index_path(),
        magnet=magnet,
        file_index=file_index,
        file_name=file_name,
        stream_url=stream_url,
        delete_file=delete_file,
    )


def download_http_file(
    url: str,
    dest_path: Path,
    *,
    on_progress: Callable[[float, int, int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
    timeout: int = 30,
) -> Path:
    """Download an HTTP/HTTPS media stream atomically via a .part file."""
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = Path(f'{dest}.part')
    request = Request(url, headers={'User-Agent': 'AnimeNyaa/1.0 (desktop app)'})

    if on_progress is not None:
        on_progress(0.0, 0, 0, 'Conectando ao servidor…')

    downloaded = 0
    total_bytes = 0
    try:
        with urlopen(request, timeout=timeout) as response, part.open('wb') as out_file:
            raw_len = response.headers.get('Content-Length')
            if raw_len:
                try:
                    total_bytes = max(0, int(raw_len))
                except ValueError:
                    total_bytes = 0
            last_report = 0.0
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise RuntimeError('Download cancelado.')
                chunk = response.read(_CHUNK_SIZE)
                if not chunk:
                    break
                out_file.write(chunk)
                downloaded += len(chunk)
                now = time.monotonic()
                if on_progress is not None and ((now - last_report) >= 0.25 or (total_bytes and downloaded >= total_bytes)):
                    last_report = now
                    pct = (downloaded / total_bytes * 100.0) if total_bytes > 0 else 0.0
                    pct = min(100.0, max(0.0, pct))
                    status = (
                        f'Baixando episódio… {pct:.0f}% ({torrent._format_size(downloaded)} / {torrent._format_size(total_bytes)})'
                        if total_bytes > 0
                        else f'Baixando episódio… {torrent._format_size(downloaded)}'
                    )
                    on_progress(pct, downloaded, total_bytes, status)
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError('Download cancelado.')
        os.replace(part, dest)
        if on_progress is not None:
            on_progress(100.0, downloaded, total_bytes or downloaded, 'Download concluído')
        return dest
    except Exception:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def parse_download_line(line: str) -> tuple[float, int, int] | None:
    """Parse 'DOWNLOAD:<pct>:<copied>:<total>' emitted by Rust/Node downloaders."""
    if not line.startswith('DOWNLOAD:'):
        return None
    parts = line[len('DOWNLOAD:'):].strip().split(':')
    if len(parts) != 3:
        return None
    try:
        pct = min(100.0, max(0.0, float(parts[0])))
        copied = max(0, int(parts[1]))
        total = max(0, int(parts[2]))
    except ValueError:
        return None
    return pct, copied, total


def _terminate_process_group(process: subprocess.Popen[str]) -> None:
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGTERM)
    except OSError:
        try:
            process.terminate()
        except OSError:
            pass


def download_torrent_file(
    magnet: str,
    file_index: int | None,
    dest_path: Path,
    *,
    child_env: dict[str, str] | None = None,
    on_progress: Callable[[float, int, int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
    process_callback: Callable[[subprocess.Popen[str]], None] | None = None,
) -> Path:
    """Download a torrent file into dest_path via anime-stream or WebTorrent fallback."""
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = Path(f'{dest}.part')

    streamer = torrent.find_streamer_executable()
    env = dict(child_env) if child_env is not None else os.environ.copy()
    if streamer:
        webtorrent = None
        node = None
    else:
        webtorrent = shutil.which('webtorrent')
        node = shutil.which('node')
        if not webtorrent or not node:
            raise RuntimeError('Componente de streaming (anime-stream) não foi encontrado. Reinstale o aplicativo.')

    temporary_root = settings.temporary_directory()
    temporary_root.mkdir(parents=True, exist_ok=True)
    temp_dir = Path(tempfile.mkdtemp(prefix='anime-nyaa-dl-', dir=temporary_root))

    index_arg = str(file_index) if file_index is not None else '-1'
    if streamer:
        command = [streamer, 'download', magnet, index_arg, str(temp_dir), str(dest)]
    else:
        helper = Path(__file__).resolve().parent.parent / 'stream_episode.mjs'
        env['ANIME_NYAA_DOWNLOAD_DEST'] = str(dest)
        command = [str(node), str(helper), str(webtorrent), magnet, index_arg, str(temp_dir), 'mpv']

    process = subprocess.Popen(
        command,
        cwd=str(Path.home()),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
        start_new_session=True,
    )
    if process_callback is not None:
        process_callback(process)
    try:
        (temp_dir / 'session.pid').write_text(str(process.pid), encoding='ascii')
    except OSError:
        pass

    output_lines: list[str] = []
    last_pct = 0.0
    last_dl = 0
    last_total = 0

    def _watch_cancel():
        if cancel_event is None:
            return
        while process.poll() is None:
            if cancel_event.wait(0.2):
                _terminate_process_group(process)
                return

    cancel_thread = None
    if cancel_event is not None:
        cancel_thread = threading.Thread(target=_watch_cancel, daemon=True)
        cancel_thread.start()

    try:
        if process.stdout:
            for line in iter(process.stdout.readline, ''):
                clean = line.strip()
                parsed = parse_download_line(clean)
                if parsed is not None:
                    last_pct, last_dl, last_total = parsed
                    continue
                if clean.startswith('STATUS:'):
                    status = clean[len('STATUS:'):].strip()
                    if on_progress is not None and status:
                        on_progress(last_pct, last_dl, last_total, status)
                    continue
                if clean.startswith('DOWNLOAD_DONE:'):
                    continue
                output_lines.append(line)
        process.wait()
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError('Download cancelado.')
        if process.returncode != 0 or not dest.is_file():
            details = ''.join(output_lines).strip().splitlines()
            reason = '\n'.join(details[-4:])[-500:] if details else f'Processo encerrou com código {process.returncode}.'
            raise RuntimeError(reason)
        if on_progress is not None:
            on_progress(100.0, last_dl or dest.stat().st_size, last_total or dest.stat().st_size, 'Download concluído')
        return dest
    except Exception:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
