"""Lightweight GitHub Releases auto-updater for Windows."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any
from urllib.request import Request, urlopen

from .. import __version__ as APP_VERSION

GITHUB_REPO = 'desenrolado-s/animes-nyaa'
LATEST_RELEASE_API_URL = f'https://api.github.com/repos/{GITHUB_REPO}/releases/latest'
_VERSION_RE = re.compile(r'(\d+)(?:\.(\d+))?(?:\.(\d+))?')


@dataclass(frozen=True)
class UpdateInfo:
    version: str
    tag: str
    notes: str
    download_url: str
    asset_name: str
    html_url: str
    checksums_url: str = ''


def parse_version(raw: str | None) -> tuple[int, int, int] | None:
    """Parse a semantic-like version string (e.g. 'v1.2.3') into a 3-tuple of ints."""
    text = str(raw or '').strip()
    if not text:
        return None
    match = _VERSION_RE.search(text)
    if not match:
        return None
    return (
        int(match.group(1) or 0),
        int(match.group(2) or 0),
        int(match.group(3) or 0),
    )


def is_newer_version(latest: str | None, current: str | None) -> bool:
    """Return True when ``latest`` is strictly newer than ``current``."""
    latest_tuple = parse_version(latest)
    current_tuple = parse_version(current)
    if latest_tuple is None:
        return False
    if current_tuple is None:
        return True
    return latest_tuple > current_tuple


def find_windows_installer_asset(release_data: dict[str, Any]) -> tuple[str, str] | None:
    """Pick the best Windows installer (.exe) asset from a GitHub release payload."""
    assets = release_data.get('assets')
    if not isinstance(assets, list):
        return None
    fallback: tuple[str, str] | None = None
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get('name') or '').strip()
        url = str(asset.get('browser_download_url') or '').strip()
        lower = name.lower()
        if not name or not url or not lower.endswith('.exe'):
            continue
        if 'windows' in lower and 'setup' in lower:
            return name, url
        if fallback is None:
            fallback = (name, url)
    return fallback


def find_checksums_asset(release_data: dict[str, Any]) -> str:
    """Return the browser_download_url for SHA256SUMS-windows.txt (or any sha256sum*.txt)."""
    assets = release_data.get('assets')
    if not isinstance(assets, list):
        return ''
    fallback = ''
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get('name') or '').strip().lower()
        url = str(asset.get('browser_download_url') or '').strip()
        if not name or not url or 'sha256sum' not in name:
            continue
        if 'windows' in name:
            return url
        if not fallback:
            fallback = url
    return fallback


def parse_sha256sums(text: str, target_name: str) -> str | None:
    """Extract the expected lowercase SHA-256 hex digest for ``target_name`` from sha256sum output."""
    target_base = os.path.basename(str(target_name or '').strip()).lower()
    if not target_base:
        return None
    for raw_line in (text or '').splitlines():
        line = raw_line.strip()
        if not line or line.startswith('#'):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        digest, raw_name = parts[0].strip().lower(), parts[1].strip().lstrip('*')
        if len(digest) != 64 or not all(ch in '0123456789abcdef' for ch in digest):
            continue
        if os.path.basename(raw_name).lower() == target_base:
            return digest
    return None


def compute_sha256(file_path: str | Path) -> str:
    """Compute the lowercase SHA-256 hex digest of a local file."""
    hasher = hashlib.sha256()
    with open(file_path, 'rb') as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def fetch_expected_sha256(
    checksums_url: str,
    asset_name: str,
    *,
    timeout: float = 10.0,
    opener: Callable[..., Any] = urlopen,
) -> str | None:
    """Download a sha256sums file and return the expected digest for ``asset_name``."""
    url = str(checksums_url or '').strip()
    if not url:
        return None
    req = Request(url, headers={'User-Agent': f'anime-nyaa/{current_app_version()}'})
    with opener(req, timeout=timeout) as resp:
        raw = resp.read().decode('utf-8', errors='replace')
    return parse_sha256sums(raw, asset_name)


def current_app_version() -> str:
    """Return the running app version (overridable via ANIME_NYAA_VERSION env var)."""
    env_ver = os.environ.get('ANIME_NYAA_VERSION', '').strip()
    return env_ver or str(APP_VERSION)


def check_for_update(
    *,
    current_version: str | None = None,
    api_url: str = LATEST_RELEASE_API_URL,
    timeout: float = 10.0,
    opener: Callable[..., Any] = urlopen,
) -> UpdateInfo | None:
    """Check GitHub Releases for a newer Windows installer. Returns None if up to date or on error."""
    cur_ver = current_version if current_version is not None else current_app_version()
    req = Request(
        api_url,
        headers={
            'Accept': 'application/vnd.github+json',
            'User-Agent': f'anime-nyaa/{cur_ver}',
        },
    )
    try:
        with opener(req, timeout=timeout) as resp:
            raw = resp.read().decode('utf-8', errors='replace')
        data = json.loads(raw)
    except Exception:
        return None
    if not isinstance(data, dict) or data.get('draft') or data.get('prerelease'):
        return None
    tag = str(data.get('tag_name') or '').strip()
    if not tag or not is_newer_version(tag, cur_ver):
        return None
    asset = find_windows_installer_asset(data)
    if asset is None:
        return None
    asset_name, download_url = asset
    return UpdateInfo(
        version=tag.lstrip('vV'),
        tag=tag,
        notes=str(data.get('body') or '').strip(),
        download_url=download_url,
        asset_name=asset_name,
        html_url=str(data.get('html_url') or '').strip(),
        checksums_url=find_checksums_asset(data),
    )


def download_update(
    update: UpdateInfo,
    *,
    dest_dir: Path | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    timeout: float = 60.0,
    opener: Callable[..., Any] = urlopen,
    expected_sha256: str | None = None,
    verify_checksum: bool = True,
) -> Path:
    """Download the Windows installer .exe atomically, verify SHA-256 when available, and return its path."""
    target_dir = Path(dest_dir) if dest_dir is not None else Path(tempfile.gettempdir()) / 'anime-nyaa-update'
    target_dir.mkdir(parents=True, exist_ok=True)
    safe_name = os.path.basename(update.asset_name) or 'anime-nyaa-setup.exe'
    dest = target_dir / safe_name
    part = dest.with_suffix(dest.suffix + '.part')

    expected = (expected_sha256 or '').strip().lower() or None
    if verify_checksum and expected is None and update.checksums_url:
        expected = fetch_expected_sha256(
            update.checksums_url,
            update.asset_name,
            timeout=min(timeout, 15.0),
            opener=opener,
        )

    req = Request(
        update.download_url,
        headers={'User-Agent': f'anime-nyaa/{current_app_version()}'},
    )
    try:
        hasher = hashlib.sha256()
        with opener(req, timeout=timeout) as resp:
            total = int(resp.headers.get('Content-Length') or 0) if getattr(resp, 'headers', None) else 0
            downloaded = 0
            with open(part, 'wb') as fh:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    fh.write(chunk)
                    hasher.update(chunk)
                    downloaded += len(chunk)
                    if on_progress is not None:
                        on_progress(downloaded, total)
        if verify_checksum and expected is not None:
            actual = hasher.hexdigest()
            if actual != expected:
                raise ValueError(
                    f'SHA-256 do instalador não confere (esperado {expected[:12]}…, recebido {actual[:12]}…).'
                )
        os.replace(part, dest)
        return dest
    except Exception:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def launch_windows_installer(installer_path: str | Path) -> None:
    """Start the downloaded Inno Setup installer silently to close, update, and reopen the app."""
    path = str(Path(installer_path))
    args = [
        path,
        '/SILENT',
        '/SUPPRESSMSGBOXES',
        '/NORESTART',
        '/CLOSEAPPLICATIONS',
        '/RESTARTAPPLICATIONS',
    ]
    kwargs: dict[str, Any] = {
        'stdin': subprocess.DEVNULL,
        'stdout': subprocess.DEVNULL,
        'stderr': subprocess.DEVNULL,
    }
    if sys.platform == 'win32':
        kwargs['creationflags'] = (
            getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
            | getattr(subprocess, 'DETACHED_PROCESS', 0)
        )
    subprocess.Popen(args, **kwargs)
