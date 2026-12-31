"""Persistent application preferences."""
import copy
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time


DEFAULT_TEMP_DIRECTORY = Path(tempfile.gettempdir()) if sys.platform == 'win32' else Path('/tmp')
DEFAULT_WATCHED_THRESHOLD_PERCENT = 80
DEFAULT_MCP_HTTP_PORT = 47832

_CACHE_LOCK = threading.Lock()
_CACHE_KEY: tuple[str, int, int] | None = None
_CACHE_VALUE: dict | None = None


def clear_cache():
    """Clear the in-memory settings cache."""
    global _CACHE_KEY, _CACHE_VALUE
    with _CACHE_LOCK:
        _CACHE_KEY = None
        _CACHE_VALUE = None


def settings_path():
    if sys.platform == 'win32':
        base = os.environ.get('LOCALAPPDATA') or os.environ.get('APPDATA')
        if base:
            return Path(base) / 'anime-nyaa' / 'settings.json'
    return Path.home() / '.local' / 'share' / 'anime-nyaa' / 'settings.json'


def temporary_directory():
    """Return the selected temporary download directory, or /tmp by default."""
    directory = load().get('temporary_directory')
    if directory:
        return Path(directory).expanduser()
    return DEFAULT_TEMP_DIRECTORY


def _is_process_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if sys.platform == 'win32':
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong(0)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def default_downloads_directory():
    """Return the default persistent downloads directory under the user's home."""
    return Path.home() / 'Downloads' / 'AnimeNyaa'


def downloads_directory():
    """Return the selected persistent episode download directory."""
    value = load()
    directory = value.get('downloads_directory')
    if directory:
        return Path(directory).expanduser()
    return default_downloads_directory()


def set_downloads_directory(directory):
    """Persist a downloads directory path, or clear it to use the default."""
    value = load()
    value['downloads_directory'] = str(Path(directory).expanduser().resolve()) if directory else None
    _save(value)


def cleanup_temporary_directory(active_directories=None, min_age_seconds=300):
    """Remove verified orphan anime-nyaa-* temporary directories from storage folders."""
    active = {str(Path(p).resolve()) for p in (active_directories or ())}
    try:
        protected_downloads = downloads_directory().resolve()
    except OSError:
        protected_downloads = None
    target_dirs = {DEFAULT_TEMP_DIRECTORY, temporary_directory()}
    now = time.time()
    for parent in target_dirs:
        try:
            if not parent.is_dir():
                continue
            for item in parent.glob('anime-nyaa-*'):
                try:
                    resolved_path = item.resolve()
                    resolved = str(resolved_path)
                    if resolved in active:
                        continue
                    if protected_downloads is not None and (
                        resolved_path == protected_downloads
                        or protected_downloads in resolved_path.parents
                        or resolved_path in protected_downloads.parents
                    ):
                        continue
                    if not item.is_dir():
                        if item.is_file():
                            item.unlink(missing_ok=True)
                        continue

                    # If a session.pid file exists, only remove if the process is dead
                    pid_file = item / 'session.pid'
                    if pid_file.is_file():
                        try:
                            pid = int(pid_file.read_text(encoding='ascii').strip())
                            if _is_process_alive(pid):
                                continue
                        except (ValueError, OSError):
                            pass
                    else:
                        # Without a pid file, keep recent directories to avoid racing with startup
                        try:
                            if (now - item.stat().st_mtime) < min_age_seconds:
                                continue
                        except OSError:
                            pass

                    shutil.rmtree(item, ignore_errors=True)
                except OSError:
                    pass
        except OSError:
            pass


def language():
    """Return the saved interface language, defaulting to English."""
    value = load()
    return value.get('language') if value.get('language') in ('en', 'pt') else 'en'


def set_language(language_code):
    """Persist the interface language."""
    if language_code not in ('en', 'pt'):
        raise ValueError('Unsupported language')
    value = load()
    value['language'] = language_code
    _save(value)


def resume_playback():
    """Return whether episodes should resume from the last watched timestamp."""
    value = load()
    raw = value.get('resume_playback')
    return True if raw is None else bool(raw)


def set_resume_playback(enabled):
    """Persist whether episodes should resume from the last watched timestamp."""
    value = load()
    value['resume_playback'] = bool(enabled)
    _save(value)


def watched_threshold_percent():
    """Return the playback percentage (0-100) required to mark an episode watched."""
    raw = load().get('watched_threshold_percent')
    if isinstance(raw, bool) or raw is None:
        return DEFAULT_WATCHED_THRESHOLD_PERCENT
    try:
        return max(0, min(100, int(raw)))
    except (TypeError, ValueError):
        return DEFAULT_WATCHED_THRESHOLD_PERCENT


def set_watched_threshold_percent(percent):
    """Persist the playback percentage (0-100) required to mark an episode watched."""
    try:
        clamped = max(0, min(100, int(percent)))
    except (TypeError, ValueError) as exc:
        raise ValueError('Invalid watched threshold percentage') from exc
    value = load()
    value['watched_threshold_percent'] = clamped
    _save(value)


def close_to_tray():
    """Return whether closing the main window should hide it to the system tray."""
    raw = load().get('close_to_tray')
    return True if raw is None else bool(raw)


def set_close_to_tray(enabled):
    """Persist whether closing the main window should hide it to the system tray."""
    value = load()
    value['close_to_tray'] = bool(enabled)
    _save(value)


def discord_rpc_enabled():
    """Return whether Discord Rich Presence is enabled during mpv playback."""
    raw = load().get('discord_rpc_enabled')
    return True if raw is None else bool(raw)


def set_discord_rpc_enabled(enabled):
    """Persist whether Discord Rich Presence is enabled during mpv playback."""
    value = load()
    value['discord_rpc_enabled'] = bool(enabled)
    _save(value)


def discord_rpc_show_paused():
    """Return whether Discord Rich Presence stays visible with a Paused status when mpv pauses."""
    raw = load().get('discord_rpc_show_paused')
    return False if raw is None else bool(raw)


def set_discord_rpc_show_paused(show):
    """Persist whether Discord Rich Presence should show Paused or clear while mpv is paused."""
    value = load()
    value['discord_rpc_show_paused'] = bool(show)
    _save(value)


def discord_rpc_use_episode_cover():
    """Return whether Discord Rich Presence should prefer the episode thumbnail over the anime cover."""
    raw = load().get('discord_rpc_use_episode_cover')
    return False if raw is None else bool(raw)


def set_discord_rpc_use_episode_cover(use_episode_cover):
    """Persist whether Discord Rich Presence should prefer the episode thumbnail over the anime cover."""
    value = load()
    value['discord_rpc_use_episode_cover'] = bool(use_episode_cover)
    _save(value)


def discord_rpc_show_anilist_button():
    """Return whether Discord Rich Presence includes the AniList link button."""
    raw = load().get('discord_rpc_show_anilist_button')
    return True if raw is None else bool(raw)


def set_discord_rpc_show_anilist_button(show):
    """Persist whether Discord Rich Presence includes the AniList link button."""
    value = load()
    value['discord_rpc_show_anilist_button'] = bool(show)
    _save(value)


def discord_client_id():
    """Return an optional user-configured Discord Application ID override."""
    return str(load().get('discord_client_id') or '').strip()


def set_discord_client_id(client_id):
    """Persist or clear an optional Discord Application ID override."""
    value = load()
    cleaned = str(client_id or '').strip()
    if cleaned:
        value['discord_client_id'] = cleaned
    else:
        value.pop('discord_client_id', None)
    _save(value)


def load():
    global _CACHE_KEY, _CACHE_VALUE
    path = settings_path()
    try:
        st = path.stat()
    except OSError:
        return {}
    key = (str(path), st.st_mtime_ns, st.st_size)
    with _CACHE_LOCK:
        if _CACHE_KEY == key and _CACHE_VALUE is not None:
            return copy.deepcopy(_CACHE_VALUE)
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    parsed = value if isinstance(value, dict) else {}
    with _CACHE_LOCK:
        _CACHE_KEY = key
        _CACHE_VALUE = copy.deepcopy(parsed)
    return parsed


def set_temporary_directory(directory):
    """Persist a directory path, or clear it to use the /tmp default."""
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    value = load()
    value['temporary_directory'] = str(Path(directory).expanduser().resolve()) if directory else None
    _save(value)


def lastfm_credentials():
    value = load()
    return {
        'api_key': str(value.get('lastfm_api_key') or ''),
        'api_secret': str(value.get('lastfm_api_secret') or ''),
        'session_key': str(value.get('lastfm_session_key') or ''),
        'username': str(value.get('lastfm_username') or ''),
        'pending_token': str(value.get('lastfm_pending_token') or ''),
        'enabled': bool(value.get('lastfm_enabled', True)),
    }


def set_lastfm_credentials(api_key, api_secret, session_key=None, username=None,
                           pending_token=None, enabled=None):
    value = load()
    value['lastfm_api_key'] = str(api_key or '').strip()
    value['lastfm_api_secret'] = str(api_secret or '').strip()
    if session_key is not None:
        value['lastfm_session_key'] = str(session_key)
        value['lastfm_username'] = str(username or '')
    if pending_token is not None:
        value['lastfm_pending_token'] = str(pending_token)
    if enabled is not None:
        value['lastfm_enabled'] = bool(enabled)
    _save(value)


def mal_credentials():
    value = load().get('myanimelist') or {}
    return {'client_id': value.get('client_id', ''), 'client_secret': value.get('client_secret', ''),
            'redirect_uri': value.get('redirect_uri', ''),
            'access_token': value.get('access_token', ''), 'refresh_token': value.get('refresh_token', ''),
            'expires_at': value.get('expires_at', 0), 'username': value.get('username', '')}


def mcp_http_enabled():
    """Return whether the optional local HTTP MCP server should run alongside the desktop app."""
    raw = load().get('mcp_http_enabled')
    return True if raw is None else bool(raw)


def set_mcp_http_enabled(enabled):
    """Persist whether the optional local HTTP MCP server is enabled."""
    value = load()
    value['mcp_http_enabled'] = bool(enabled)
    _save(value)


def mcp_http_port():
    """Return the local loopback port for the optional HTTP MCP server."""
    raw = load().get('mcp_http_port')
    if isinstance(raw, bool) or raw is None:
        return DEFAULT_MCP_HTTP_PORT
    try:
        port = int(raw)
        return port if 1024 <= port <= 65535 else DEFAULT_MCP_HTTP_PORT
    except (TypeError, ValueError):
        return DEFAULT_MCP_HTTP_PORT


def set_mcp_http_port(port):
    """Persist the local loopback port (1024-65535) for the optional HTTP MCP server."""
    try:
        numeric = int(port)
    except (TypeError, ValueError) as exc:
        raise ValueError('Invalid MCP HTTP port') from exc
    if not (1024 <= numeric <= 65535):
        raise ValueError('MCP HTTP port must be between 1024 and 65535')
    value = load()
    value['mcp_http_port'] = numeric
    _save(value)


def set_mal_credentials(**changes):
    value = load()
    current = value.get('myanimelist') or {}
    current.update(changes)
    value['myanimelist'] = current
    _save(value)


def my_list_view():
    """Return the preferred layout mode ('grid' or 'list') for My List."""
    raw = str(load().get('my_list_view') or '').strip().lower()
    return raw if raw in ('grid', 'list') else 'grid'


def set_my_list_view(view):
    """Persist the preferred layout mode ('grid' or 'list') for My List."""
    normalized = 'list' if str(view or '').strip().lower() == 'list' else 'grid'
    value = load()
    value['my_list_view'] = normalized
    _save(value)


def _save(value):
    global _CACHE_KEY, _CACHE_VALUE
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    if os.name != 'nt':
        os.chmod(temporary, 0o600)
    os.replace(temporary, path)
    try:
        st = path.stat()
        key = (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        key = None
    with _CACHE_LOCK:
        if key is not None and isinstance(value, dict):
            _CACHE_KEY = key
            _CACHE_VALUE = copy.deepcopy(value)
        else:
            _CACHE_KEY = None
            _CACHE_VALUE = None
