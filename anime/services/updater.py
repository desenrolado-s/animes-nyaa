"""Lightweight GitHub Releases auto-updater for Windows."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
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
    )


def download_update(
    update: UpdateInfo,
    *,
    dest_dir: Path | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    timeout: float = 60.0,
    opener: Callable[..., Any] = urlopen,
) -> Path:
    """Download the Windows installer .exe atomically and return its local path."""
    target_dir = Path(dest_dir) if dest_dir is not None else Path(tempfile.gettempdir()) / 'anime-nyaa-update'
    target_dir.mkdir(parents=True, exist_ok=True)
    safe_name = os.path.basename(update.asset_name) or 'anime-nyaa-setup.exe'
    dest = target_dir / safe_name
    part = dest.with_suffix(dest.suffix + '.part')

    req = Request(
        update.download_url,
        headers={'User-Agent': f'anime-nyaa/{current_app_version()}'},
    )
    try:
        with opener(req, timeout=timeout) as resp:
            total = int(resp.headers.get('Content-Length') or 0) if getattr(resp, 'headers', None) else 0
            downloaded = 0
            with open(part, 'wb') as fh:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    fh.write(chunk)
                    downloaded += len(chunk)
                    if on_progress is not None:
                        on_progress(downloaded, total)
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
