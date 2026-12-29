"""Torrent metadata helpers used to browse the episodes inside batch releases."""
from __future__ import annotations

import atexit
from collections.abc import Callable
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from typing import Any, NamedTuple
from urllib.request import Request, urlopen

from .models import BatchFile

VIDEO_EXTENSIONS = {
    '.avi', '.m2ts', '.m4v', '.mkv', '.mov', '.mp4', '.mpeg', '.mpg',
    '.ogv', '.ts', '.webm', '.wmv',
}
_ANSI_ESCAPE = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')


def _bdecode(data, offset=0):
    token = data[offset:offset + 1]
    if token == b'i':
        end = data.index(b'e', offset + 1)
        return int(data[offset + 1:end]), end + 1
    if token == b'l':
        items = []
        offset += 1
        while data[offset:offset + 1] != b'e':
            value, offset = _bdecode(data, offset)
            items.append(value)
        return items, offset + 1
    if token == b'd':
        mapping = {}
        offset += 1
        while data[offset:offset + 1] != b'e':
            key, offset = _bdecode(data, offset)
            value, offset = _bdecode(data, offset)
            mapping[key] = value
        return mapping, offset + 1
    if token.isdigit():
        colon = data.index(b':', offset)
        length = int(data[offset:colon])
        start = colon + 1
        end = start + length
        if end > len(data):
            raise ValueError('Truncated bencode string')
        return data[start:end], end
    raise ValueError('Invalid bencode token')


def _format_size(size: int | float | None) -> str:
    value = max(0.0, float(size or 0))
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if value < 1000 or unit == 'TB':
            return f'{int(value)} {unit}' if unit == 'B' else f'{value:.0f} {unit}' if value >= 100 else f'{value:.1f} {unit}'
        value /= 1000.0
    return ''


def _decode_path(raw: bytes | str) -> str:
    if isinstance(raw, bytes):
        return raw.decode('utf-8', errors='replace')
    return str(raw)


def list_video_files_from_torrent_bytes(payload: bytes) -> list[BatchFile]:
    """Extract indexed video files from raw .torrent metadata bytes."""
    metadata, _ = _bdecode(payload, 0)
    if not isinstance(metadata, dict):
        raise ValueError('Invalid torrent metadata')
    info = metadata.get(b'info')
    if not isinstance(info, dict):
        raise ValueError('Missing torrent info dictionary')
    entries = info.get(b'files')
    files: list[BatchFile] = []
    video_exts = tuple(VIDEO_EXTENSIONS)
    if isinstance(entries, list):
        root = _decode_path(info.get(b'name') or b'').strip('/')
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                continue
            parts = [_decode_path(part) for part in (entry.get(b'path') or [])]
            rel_path = '/'.join(part for part in parts if part)
            name = f'{root}/{rel_path}' if root and rel_path else (rel_path or root)
            if name.lower().endswith(video_exts):
                raw_len = entry.get(b'length', 0)
                size_bytes = max(0, int(raw_len or 0)) if isinstance(raw_len, (int, float)) else None
                files.append(BatchFile(
                    index=index,
                    name=name,
                    size=_format_size(size_bytes),
                    size_bytes=size_bytes,
                ))
    else:
        name = _decode_path(info.get(b'name') or b'')
        if name.lower().endswith(video_exts):
            raw_len = info.get(b'length', 0)
            size_bytes = max(0, int(raw_len or 0)) if isinstance(raw_len, (int, float)) else None
            files.append(BatchFile(
                index=0,
                name=name,
                size=_format_size(size_bytes),
                size_bytes=size_bytes,
            ))
    if not files:
        raise RuntimeError('Este batch não contém arquivos de vídeo reconhecidos.')
    return files


def download_torrent_file(torrent_url: str, timeout: int = 20) -> bytes:
    request = Request(torrent_url, headers={'User-Agent': 'AnimeNyaa/1.0 (desktop app)'})
    with urlopen(request, timeout=timeout) as response:
        return response.read(10_000_000)


def find_streamer_executable() -> str | None:
    on_path = shutil.which('anime-stream')
    if on_path:
        return on_path
    repo_root = Path(__file__).resolve().parents[3]
    for profile in ('release', 'debug'):
        candidate = repo_root / 'rust' / 'anime-stream' / 'target' / profile / 'anime-stream'
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _terminate_process(process):
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGTERM)
    except OSError:
        try:
            process.terminate()
        except OSError:
            pass


def _run_list_command(command, temp_dir, timeout, on_status=None, cancel_event=None, process_callback=None):
    if cancel_event is None and process_callback is None:
        try:
            result = subprocess.run(
                command,
                capture_output=True, text=True, timeout=timeout, check=False,
                cwd=temp_dir,
            )
            return result.returncode, result.stdout, result.stderr
        except subprocess.TimeoutExpired as error:
            raise RuntimeError('O Nyaa demorou para entregar os dados do torrent. Tente novamente.') from error

    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=temp_dir,
        start_new_session=True,
    )
    if process_callback is not None:
        process_callback(process)

    stdout_lines = []
    stderr_chunks = []

    def _read_stdout():
        if not process.stdout:
            return
        for line in iter(process.stdout.readline, ''):
            stripped = line.strip()
            if stripped.startswith('STATUS:') and on_status is not None:
                status_msg = stripped[len('STATUS:'):].strip()
                if status_msg:
                    on_status(status_msg)
            else:
                stdout_lines.append(line)

    def _read_stderr():
        if process.stderr:
            stderr_chunks.append(process.stderr.read())

    out_thread = threading.Thread(target=_read_stdout, daemon=True)
    err_thread = threading.Thread(target=_read_stderr, daemon=True)
    out_thread.start()
    err_thread.start()

    deadline = time.monotonic() + timeout
    while process.poll() is None:
        if cancel_event is not None and cancel_event.is_set():
            _terminate_process(process)
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
            raise RuntimeError('Carregamento do batch cancelado.')
        if time.monotonic() >= deadline:
            _terminate_process(process)
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
            raise RuntimeError('O Nyaa demorou para entregar os dados do torrent. Tente novamente.')
        time.sleep(0.1)

    out_thread.join(timeout=2)
    err_thread.join(timeout=2)
    if cancel_event is not None and cancel_event.is_set():
        raise RuntimeError('Carregamento do batch cancelado.')
    return process.returncode, ''.join(stdout_lines), ''.join(stderr_chunks)


def list_video_files(
    magnet: str,
    timeout: int = 120,
    torrent_url: str | None = None,
    on_status: Callable[[str], Any] | None = None,
    cancel_event: threading.Event | None = None,
    process_callback: Callable[[subprocess.Popen[str]], Any] | None = None,
) -> list[BatchFile]:
    if cancel_event is not None and cancel_event.is_set():
        raise RuntimeError('Carregamento do batch cancelado.')
    if torrent_url:
        try:
            if on_status is not None:
                on_status('Baixando arquivo .torrent do Nyaa…')
            payload = download_torrent_file(torrent_url, timeout=min(timeout, 20))
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError('Carregamento do batch cancelado.')
            if on_status is not None:
                on_status('Lendo lista de arquivos do .torrent…')
            return list_video_files_from_torrent_bytes(payload)
        except RuntimeError:
            raise
        except Exception:
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError('Carregamento do batch cancelado.') from None
            if on_status is not None:
                on_status('Arquivo .torrent indisponível; conectando à rede BitTorrent…')
    streamer = find_streamer_executable()
    if streamer:
        command = [streamer, 'list', magnet]
    else:
        executable = shutil.which('webtorrent')
        if not executable:
            raise RuntimeError('Instale anime-stream ou webtorrent-cli para ver os episódios deste batch.')
        command = [executable, magnet, '--select', 'list', '--quiet', '--port', '0']
    if on_status is not None:
        on_status('Conectando aos peers do torrent para ler os arquivos…')
    with tempfile.TemporaryDirectory(prefix='anime-nyaa-list-') as temp_dir:
        returncode, stdout, stderr = _run_list_command(
            command,
            temp_dir,
            timeout,
            on_status=on_status,
            cancel_event=cancel_event,
            process_callback=process_callback,
        )
    if returncode:
        message = stderr.strip() or stdout.strip() or 'Não foi possível ler os arquivos do torrent.'
        raise RuntimeError(message[-600:])

    files: list[BatchFile] = []
    video_exts = tuple(VIDEO_EXTENSIONS)
    for line in stdout.splitlines():
        # webtorrent-cli may decorate its index/size with terminal color codes,
        # depending on the version and how it detects the calling terminal.
        line = _ANSI_ESCAPE.sub('', line).strip()
        match = re.match(r'^(\d+)\s+(.+?)\s+\(([^()]*)\)\s*$', line)
        if not match:
            # Keep the filename usable if a future CLI changes only the size
            # decoration while retaining its documented leading file index.
            match = re.match(r'^(\d+)\s+(.+)$', line)
        if not match:
            continue
        index, name, *size_groups = match.groups()
        size = size_groups[0] if size_groups else ''
        name = name.strip()
        if name.lower().endswith(video_exts):
            files.append(BatchFile(index=int(index), name=name, size=size))
    if not files:
        raise RuntimeError('Este batch não contém arquivos de vídeo reconhecidos.')
    return files


class EpisodeInfo(NamedTuple):
    season: int | None
    episode: int | None
    is_extra: bool


_SEASON_EPISODE_RE = re.compile(
    r'\bS0*(\d{1,2})[ ._-]*E(?:P)?0*(\d{1,4})(?!\d)',
    re.IGNORECASE,
)
_FOLDER_SEASON_PATTERNS = (
    re.compile(r'(?:^|[^a-zA-Z0-9])0*(\d{1,2})(?:st|nd|rd|th)[ ._-]*season(?=$|[^a-zA-Z0-9])', re.IGNORECASE),
    re.compile(r'(?:^|[^a-zA-Z0-9])(?:season|temporada|series)(?:[ ._]+|-(?!\s))?0*(\d{1,2})(?!\d)', re.IGNORECASE),
    re.compile(r'(?:^|[^a-zA-Z0-9])S0*(\d{1,2})(?=$|[^a-zA-Z0-9])', re.IGNORECASE),
)
_PACK_ROOT_RE = re.compile(
    r'\+|batch|complete|series|\bseasons?\s*\d+\s*[-~–+]|0*\d{1,4}\s*[-~–]\s*0*\d{2,4}',
    re.IGNORECASE,
)
_EXTRA_FOLDER_RE = re.compile(
    r'(?:^|[^a-zA-Z0-9])(?:'
    r'OVAs?|OADs?|Specials?|SPs?|Extras?|Movies?|Films?|Openings?|Endings?|'
    r'NCOP\d*|NCED\d*|NC|Creditless|Textless|Omakes?|Recaps?|'
    r'4-?Koma|Trailers?|Menus?|Previews?|PV\d*|CM\d*|Bonus|Outtakes?'
    r')(?=$|[^a-zA-Z0-9])',
    re.IGNORECASE,
)
_EXTRA_NAME_RE = re.compile(
    r'(?:^|[^a-zA-Z0-9])(?:'
    r'OVAs?|OADs?|Specials|Extras|Extra\s*\d+|Special\s*\d+|S0*\d{1,2}SP\d+|SP\d*|'
    r'NCOP\d*|NCED\d*|(?:OP|ED)\s*\d+|The\s+Movie|Movie(?:\s*\d+)?|Recaps?|'
    r'4-?Koma|Trailers?|Menus?|Previews?|PV\d*|CM\d*'
    r')(?=$|[^a-zA-Z0-9])',
    re.IGNORECASE,
)
_TECH_NOISE_RE = re.compile(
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
    r'|(?<![a-zA-Z0-9])\d\.\d(?![a-zA-Z0-9])'
    r'|(?<![a-zA-Z0-9])4-?koma(?![a-zA-Z0-9])',
    re.IGNORECASE,
)
_HALF_EPISODE_RE = re.compile(
    r'(?:^|[-~–][\s._]*|\b(?:EP(?:IS[ÓO]DIO|ISODE)?|E)[ ._-]*)0*(\d{1,4})[._]5(?=$|[\s._\[(])'
    r'|(?<!\d)0*(\d{1,4})[._]5(?=$|\s*[\[(])',
    re.IGNORECASE,
)
_CJK_EPISODE_RE = re.compile(r'第\s*0*(\d{1,4})\s*[話话集]')


def _season_from_parts(parts):
    for part in reversed(parts):
        for pattern in _FOLDER_SEASON_PATTERNS:
            match = pattern.search(part)
            if match:
                return int(match.group(1))
    return None


def _is_extra_folder(parents):
    if not parents:
        return False
    check_parts = parents[1:] if len(parents) >= 2 else parents
    for part in check_parts:
        if len(parents) == 1 and _PACK_ROOT_RE.search(part):
            continue
        if _EXTRA_FOLDER_RE.search(part):
            return True
    return False


def _extract_episode_from_name(name, allow_bare=True):
    season = _SEASON_EPISODE_RE.search(name)
    if season:
        return int(season.group(2))
    cjk = _CJK_EPISODE_RE.search(name)
    if cjk:
        return int(cjk.group(1))
    cleaned = _TECH_NOISE_RE.sub(' ', name)
    explicit = re.search(
        r'\b(?:EP(?:IS[ÓO]DIO|ISODE)?|CAP(?:[IÍ]TULO)?|CHAPTER|OVA|OAD|SPECIAL|EXTRA|S0*\d{1,2}SP|SP|OP|ED)[ ._-]*0*(\d{1,4})(?!\d)'
        r'|(?<![a-zA-Z0-9])E0*(\d{1,4})(?!\d)',
        cleaned, re.IGNORECASE,
    )
    if explicit:
        return int(explicit.group(1) or explicit.group(2))
    after_separator = re.search(
        r'[-~–][\s._#]*0*(\d{1,4})(?:v\d+)?(?=\s|[._\[(]|$)', cleaned, re.IGNORECASE,
    )
    if after_separator:
        return int(after_separator.group(1))
    if not allow_bare:
        return None
    candidates = re.findall(r'(?<!\d)0*(\d{1,4})(?:v\d+)?(?!\d)', cleaned)
    return int(candidates[-1]) if candidates else None


def parse_episode_info(filename):
    """Extract season, episode number, and extra/OVA flag from a batch file path."""
    normalized = str(filename).replace('\\', '/')
    parts = [part for part in normalized.split('/') if part]
    basename = parts[-1] if parts else normalized
    parents = parts[:-1]
    stem, ext = os.path.splitext(basename)
    name = stem if ext.lower() in VIDEO_EXTENSIONS else basename

    season_match = _SEASON_EPISODE_RE.search(name)
    half_match = _HALF_EPISODE_RE.search(name)
    is_extra = _is_extra_folder(parents) or bool(half_match) or (
        bool(_EXTRA_NAME_RE.search(name)) and not season_match
    )
    if season_match:
        season = int(season_match.group(1))
        episode = int(season_match.group(2))
        return EpisodeInfo(season=season, episode=episode, is_extra=is_extra)

    season = _season_from_parts(parents) or _season_from_parts([name])
    if half_match:
        return EpisodeInfo(season=season, episode=int(half_match.group(1) or half_match.group(2)), is_extra=True)
    episode = _extract_episode_from_name(name, allow_bare=not is_extra)
    if episode is None and parents and not is_extra:
        fallback_parts = parents[1:] if len(parents) >= 2 else (
            [] if _PACK_ROOT_RE.search(parents[0]) else parents
        )
        if fallback_parts:
            episode = _extract_episode_from_name('/'.join(fallback_parts))
    return EpisodeInfo(season=season, episode=episode, is_extra=is_extra)


def episode_number(filename):
    """Extract the episode number from a file name, ignoring batch folder ranges when possible."""
    return parse_episode_info(filename).episode


_BRIDGE_LOCK = threading.RLock()
_ACTIVE_BRIDGES = {}
_SERVE_CAP_CACHE = {}
_MAX_IDLE_BRIDGES = 2


def _streamer_supports_serve(streamer_path):
    if not streamer_path:
        return False
    if streamer_path in _SERVE_CAP_CACHE:
        return _SERVE_CAP_CACHE[streamer_path]
    try:
        res = subprocess.run(
            [streamer_path, '--help'],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        supported = 'anime-stream serve' in (res.stdout or '') or 'anime-stream serve' in (res.stderr or '')
    except Exception:
        supported = False
    _SERVE_CAP_CACHE[streamer_path] = supported
    return supported


def _stop_bridge_entry(entry):
    if not isinstance(entry, dict):
        return
    proc = entry.get('process')
    stdin_pipe = entry.get('stdin')
    if stdin_pipe is not None:
        try:
            stdin_pipe.close()
        except OSError:
            pass
    if proc is not None and proc.poll() is None:
        _terminate_process(proc)
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
    temp_dir = entry.get('temp_dir')
    if temp_dir is not None:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _evict_idle_bridges_locked():
    idle = [
        (key, entry)
        for key, entry in _ACTIVE_BRIDGES.items()
        if not entry.get('owners')
    ]
    if len(idle) <= _MAX_IDLE_BRIDGES:
        return
    idle.sort(key=lambda pair: float(pair[1].get('last_used') or 0.0))
    for key, entry in idle[:len(idle) - _MAX_IDLE_BRIDGES]:
        _ACTIVE_BRIDGES.pop(key, None)
        _stop_bridge_entry(entry)


def acquire_torrent_stream_url(
    magnet,
    file_index=None,
    *,
    owner=None,
    timeout=60,
    on_status=None,
    cancel_event=None,
):
    """Expose a BitTorrent episode file as an ephemeral local HTTP Range stream URL."""
    magnet_clean = str(magnet or '').strip()
    if not magnet_clean:
        raise ValueError('Link magnet inválido ou vazio.')
    norm_idx = int(file_index) if file_index is not None else None
    key = (magnet_clean, norm_idx)

    with _BRIDGE_LOCK:
        existing = _ACTIVE_BRIDGES.get(key)
        if existing is not None:
            proc = existing.get('process')
            if proc is not None and proc.poll() is None and existing.get('url'):
                existing['last_used'] = time.monotonic()
                if owner is not None:
                    existing['owners'].add(str(owner))
                return existing['url']
            _ACTIVE_BRIDGES.pop(key, None)
            _stop_bridge_entry(existing)

    from ...storage import settings

    streamer = find_streamer_executable()
    index_arg = str(norm_idx) if norm_idx is not None else '-1'
    temp_root = settings.temporary_directory()
    temp_root.mkdir(parents=True, exist_ok=True)
    temp_dir = Path(tempfile.mkdtemp(prefix='anime-nyaa-srv-', dir=temp_root))
    env = os.environ.copy()

    if streamer and _streamer_supports_serve(streamer):
        command = [streamer, 'serve', magnet_clean, index_arg, str(temp_dir)]
    else:
        webtorrent = shutil.which('webtorrent')
        node = shutil.which('node')
        if not webtorrent or not node:
            shutil.rmtree(temp_dir, ignore_errors=True)
            raise RuntimeError('Instale anime-stream ou webtorrent-cli para inspecionar torrents sem baixar.')
        helper = Path(__file__).resolve().parent.parent / 'stream_episode.mjs'
        env['ANIME_NYAA_SERVE_ONLY'] = '1'
        command = [str(node), str(helper), str(webtorrent), magnet_clean, index_arg, str(temp_dir), 'mpv']

    if on_status is not None:
        on_status('Conectando aos peers do torrent…')

    process = subprocess.Popen(
        command,
        cwd=str(Path.home()),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
        start_new_session=True,
    )
    try:
        (temp_dir / 'session.pid').write_text(str(process.pid), encoding='ascii')
    except OSError:
        pass

    url_holder = {'url': None}
    output_lines = []
    ready_event = threading.Event()

    def _read_stdout():
        try:
            if not process.stdout:
                return
            for line in iter(process.stdout.readline, ''):
                stripped = line.strip()
                if not stripped:
                    continue
                if stripped.startswith('STREAM_URL:'):
                    url_holder['url'] = stripped[len('STREAM_URL:'):].strip()
                    ready_event.set()
                elif stripped.startswith('STATUS:') and on_status is not None:
                    msg = stripped[len('STATUS:'):].strip()
                    if msg:
                        on_status(msg)
                else:
                    output_lines.append(stripped)
        finally:
            ready_event.set()

    threading.Thread(target=_read_stdout, daemon=True).start()

    deadline = time.monotonic() + max(5.0, float(timeout))
    while not ready_event.is_set():
        if cancel_event is not None and cancel_event.is_set():
            _stop_bridge_entry({'process': process, 'stdin': process.stdin, 'temp_dir': temp_dir})
            raise RuntimeError('Conexão com torrent cancelada.')
        if time.monotonic() >= deadline:
            _stop_bridge_entry({'process': process, 'stdin': process.stdin, 'temp_dir': temp_dir})
            raise RuntimeError('Tempo esgotado aguardando servidor local do torrent.')
        ready_event.wait(0.15)

    stream_url = url_holder['url']
    if not stream_url or process.poll() is not None:
        details = '\n'.join(output_lines[-4:])[-400:]
        _stop_bridge_entry({'process': process, 'stdin': process.stdin, 'temp_dir': temp_dir})
        raise RuntimeError(details or 'Não foi possível expor o episódio do torrent como HTTP local.')

    entry = {
        'url': stream_url,
        'process': process,
        'stdin': process.stdin,
        'temp_dir': temp_dir,
        'owners': {str(owner)} if owner is not None else set(),
        'last_used': time.monotonic(),
    }
    with _BRIDGE_LOCK:
        old = _ACTIVE_BRIDGES.pop(key, None)
        if old is not None:
            _stop_bridge_entry(old)
        _ACTIVE_BRIDGES[key] = entry
        _evict_idle_bridges_locked()
    return stream_url


def release_torrent_stream(magnet, file_index=None, *, owner=None):
    """Release an owner lease on an active torrent HTTP bridge, stopping it if unowned."""
    magnet_clean = str(magnet or '').strip()
    norm_idx = int(file_index) if file_index is not None else None
    key = (magnet_clean, norm_idx)
    to_stop = None
    with _BRIDGE_LOCK:
        entry = _ACTIVE_BRIDGES.get(key)
        if entry is None:
            return
        if owner is not None:
            entry['owners'].discard(str(owner))
        if not entry['owners']:
            to_stop = _ACTIVE_BRIDGES.pop(key, None)
    if to_stop is not None:
        _stop_bridge_entry(to_stop)


def shutdown_torrent_streams():
    """Terminate all active torrent HTTP bridge processes and clean temporary folders."""
    with _BRIDGE_LOCK:
        entries = list(_ACTIVE_BRIDGES.values())
        _ACTIVE_BRIDGES.clear()
    for entry in entries:
        _stop_bridge_entry(entry)


atexit.register(shutdown_torrent_streams)
