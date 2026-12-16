"""Torrent metadata helpers used to browse the episodes inside batch releases."""
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from typing import NamedTuple
from urllib.request import Request, urlopen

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


def _format_size(size):
    size = max(0, int(size or 0))
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if size < 1000 or unit == 'TB':
            return f'{size} {unit}' if unit == 'B' else f'{size:.0f} {unit}' if size >= 100 else f'{size:.1f} {unit}'
        size /= 1000.0
    return ''


def _decode_path(raw):
    if isinstance(raw, bytes):
        return raw.decode('utf-8', errors='replace')
    return str(raw)


def list_video_files_from_torrent_bytes(payload):
    """Extract indexed video files from raw .torrent metadata bytes."""
    metadata, _ = _bdecode(payload, 0)
    if not isinstance(metadata, dict):
        raise ValueError('Invalid torrent metadata')
    info = metadata.get(b'info')
    if not isinstance(info, dict):
        raise ValueError('Missing torrent info dictionary')
    entries = info.get(b'files')
    files = []
    if isinstance(entries, list):
        root = _decode_path(info.get(b'name') or b'').strip('/')
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                continue
            parts = [_decode_path(part) for part in (entry.get(b'path') or [])]
            rel_path = '/'.join(part for part in parts if part)
            name = f'{root}/{rel_path}' if root and rel_path else (rel_path or root)
            if name.lower().endswith(tuple(VIDEO_EXTENSIONS)):
                files.append({'index': index, 'name': name, 'size': _format_size(entry.get(b'length', 0))})
    else:
        name = _decode_path(info.get(b'name') or b'')
        if name.lower().endswith(tuple(VIDEO_EXTENSIONS)):
            files.append({'index': 0, 'name': name, 'size': _format_size(info.get(b'length', 0))})
    if not files:
        raise RuntimeError('Este batch não contém arquivos de vídeo reconhecidos.')
    return files


def download_torrent_file(torrent_url, timeout=20):
    request = Request(torrent_url, headers={'User-Agent': 'AnimeNyaa/1.0 (desktop app)'})
    with urlopen(request, timeout=timeout) as response:
        return response.read(10_000_000)


def find_streamer_executable():
    on_path = shutil.which('anime-stream')
    if on_path:
        return on_path
    repo_root = Path(__file__).resolve().parents[2]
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


def list_video_files(magnet, timeout=120, torrent_url=None, on_status=None, cancel_event=None, process_callback=None):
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

    files = []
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
        index, name, *size = match.groups()
        size = size[0] if size else ''
        name = name.strip()
        if name.lower().endswith(tuple(VIDEO_EXTENSIONS)):
            files.append({'index': int(index), 'name': name, 'size': size})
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
    re.compile(r'(?:^|[^a-zA-Z0-9])(?:season|temporada|series)[ ._-]*0*(\d{1,2})(?!\d)', re.IGNORECASE),
    re.compile(r'(?:^|[^a-zA-Z0-9])0*(\d{1,2})(?:st|nd|rd|th)[ ._-]*season(?=$|[^a-zA-Z0-9])', re.IGNORECASE),
    re.compile(r'(?:^|[^a-zA-Z0-9])S0*(\d{1,2})(?=$|[^a-zA-Z0-9])', re.IGNORECASE),
)
_PACK_ROOT_RE = re.compile(
    r'\+|batch|complete|series|\bseasons?\s*\d+\s*[-~–+]|0*\d{1,4}\s*[-~–]\s*0*\d{2,4}',
    re.IGNORECASE,
)
_EXTRA_FOLDER_RE = re.compile(
    r'(?:^|[^a-zA-Z0-9])(?:'
    r'OVAs?|OADs?|Specials?|Extras?|Movies?|Films?|Openings?|Endings?|'
    r'NCOP\d*|NCED\d*|NC|4-?Koma|Trailers?|Menus?|Previews?|PV\d*|CM\d*|Bonus|Outtakes?'
    r')(?=$|[^a-zA-Z0-9])',
    re.IGNORECASE,
)
_EXTRA_NAME_RE = re.compile(
    r'(?:^|[^a-zA-Z0-9])(?:'
    r'OVAs?|OADs?|Specials|Extras|Extra\s*\d+|Special\s*\d+|S0*\d{1,2}SP\d+|SP\d*|'
    r'NCOP\d*|NCED\d*|(?:OP|ED)\s*\d+|The\s+Movie|Movie(?:\s*\d+)?|'
    r'4-?Koma|Trailers?|Menus?|Previews?|PV\d*|CM\d*'
    r')(?=$|[^a-zA-Z0-9])',
    re.IGNORECASE,
)
_TECH_NOISE_RE = re.compile(
    r'\[[0-9A-Fa-f]{8}\]'
    r'|\b(?:x|h\.?)26[45]\b'
    r'|\b(?:av1|hevc(?:-\d+b(?:it)?)?|avc|flac|opus|ac3|eac3|mp4|mkv)\b'
    r'|\b(?:aac|ddp?|dts)\s*\d+(?:\.\d+)?\b'
    r'|\b\d{1,2}bit\b'
    r'|\b\d{3,4}[pi]\b'
    r'|\b\d\.\d\b'
    r'|\b4-?koma\b',
    re.IGNORECASE,
)
_HALF_EPISODE_RE = re.compile(r'(?<!\d)0*(\d{1,4})[._]5(?=$|[\s._\[(])')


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
    explicit = re.search(
        r'\b(?:EP(?:IS[ÓO]DIO|ISODE)?|CAP(?:[IÍ]TULO)?|CHAPTER|OVA|OAD|SPECIAL|EXTRA|S0*\d{1,2}SP|SP|OP|ED)[ ._-]*0*(\d{1,4})(?!\d)',
        name, re.IGNORECASE,
    )
    if explicit:
        return int(explicit.group(1))
    after_separator = re.search(
        r'[-~–][\s._]*0*(\d{1,4})(?:v\d+)?(?=\s|[._\[(]|$)', name, re.IGNORECASE,
    )
    if after_separator:
        return int(after_separator.group(1))
    if not allow_bare:
        return None
    cleaned = _TECH_NOISE_RE.sub(' ', name)
    candidates = re.findall(r'(?<!\d)0*(\d{1,4})(?!\d)', cleaned)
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
        return EpisodeInfo(season=season, episode=int(half_match.group(1)), is_extra=True)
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
