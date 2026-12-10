"""Torrent metadata helpers used to browse the episodes inside batch releases."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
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


def list_video_files(magnet, timeout=120, torrent_url=None):
    if torrent_url:
        try:
            payload = download_torrent_file(torrent_url, timeout=min(timeout, 20))
            return list_video_files_from_torrent_bytes(payload)
        except RuntimeError:
            raise
        except Exception:
            pass
    streamer = find_streamer_executable()
    if streamer:
        command = [streamer, 'list', magnet]
    else:
        executable = shutil.which('webtorrent')
        if not executable:
            raise RuntimeError('Instale anime-stream ou webtorrent-cli para ver os episódios deste batch.')
        command = [executable, magnet, '--select', 'list', '--quiet', '--port', '0']
    with tempfile.TemporaryDirectory(prefix='anime-nyaa-list-') as temp_dir:
        try:
            result = subprocess.run(
                command,
                capture_output=True, text=True, timeout=timeout, check=False,
                cwd=temp_dir,
            )
        except subprocess.TimeoutExpired as error:
            raise RuntimeError('O Nyaa demorou para entregar os dados do torrent. Tente novamente.') from error
    if result.returncode:
        message = result.stderr.strip() or result.stdout.strip() or 'Não foi possível ler os arquivos do torrent.'
        raise RuntimeError(message[-600:])

    files = []
    for line in result.stdout.splitlines():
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


def episode_number(filename):
    season = re.search(r'\bS\d{1,2}[ ._-]*E(?:P)?0*(\d{1,3})(?!\d)', filename, re.IGNORECASE)
    if season:
        return int(season.group(1))
    explicit = re.search(
        r'\b(?:EP(?:IS[ÓO]DIO|ISODE)?|CAP(?:[IÍ]TULO)?|CHAPTER)[ ._-]*0*(\d{1,3})(?!\d)',
        filename, re.IGNORECASE,
    )
    if explicit:
        return int(explicit.group(1))
    after_separator = re.search(r'[-~–]\s*0*(\d{1,3})(?=\s|[._\[(]|$)', filename)
    if after_separator:
        return int(after_separator.group(1))
    candidates = re.findall(r'(?<!\d)0*(\d{1,3})(?!\d)', filename)
    return int(candidates[-1]) if candidates else None
