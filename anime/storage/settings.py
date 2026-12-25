"""Persistent application preferences."""
import json
import os
import shutil
import time
from pathlib import Path

DEFAULT_TEMP_DIRECTORY = Path('/tmp')
DEFAULT_WATCHED_THRESHOLD_PERCENT = 80
DEFAULT_MCP_HTTP_PORT = 47832
DEFAULT_LEARNING_AUDIO_CACHE_MB = 300
DEFAULT_LEARNING_DAILY_GOAL = 20
DEFAULT_LEARNING_WHISPER_MODEL = 'base'
DEFAULT_LEARNING_GEMINI_MODEL = 'gemini-2.5-flash'


def settings_path():
    return Path.home() / '.local' / 'share' / 'anime-nyaa' / 'settings.json'


def temporary_directory():
    """Return the selected temporary download directory, or /tmp by default."""
    try:
        value = json.loads(settings_path().read_text(encoding='utf-8'))
        directory = value.get('temporary_directory') if isinstance(value, dict) else None
        if directory:
            return Path(directory).expanduser()
    except (OSError, ValueError):
        pass
    return DEFAULT_TEMP_DIRECTORY


def _is_process_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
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


def load():
    try:
        value = json.loads(settings_path().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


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


def learning_data_dir():
    """Return the persistent directory for Japanese learning databases and dictionaries."""
    return Path.home() / '.local' / 'share' / 'anime-nyaa' / 'learning'


def learning_media_dir():
    """Return the cache directory for extracted Japanese sentence audio clips and thumbnails."""
    return Path.home() / '.local' / 'share' / 'anime-nyaa' / 'learning_media'


def learning_enabled():
    """Return whether the optional Japanese learning module is enabled (disabled by default)."""
    raw = load().get('learning_enabled')
    return False if raw is None else bool(raw)


def set_learning_enabled(enabled):
    """Persist whether the optional Japanese learning module is enabled."""
    value = load()
    value['learning_enabled'] = bool(enabled)
    _save(value)


def learning_auto_fetch_jp_subs():
    """Return whether missing Japanese subtitles should be searched online automatically."""
    raw = load().get('learning_auto_fetch_jp_subs')
    return True if raw is None else bool(raw)


def set_learning_auto_fetch_jp_subs(enabled):
    """Persist whether missing Japanese subtitles should be searched online automatically."""
    value = load()
    value['learning_auto_fetch_jp_subs'] = bool(enabled)
    _save(value)


def learning_auto_capture_mpv():
    """Return whether live mpv playback may capture Japanese cues and mining metadata."""
    raw = load().get('learning_auto_capture_mpv')
    return True if raw is None else bool(raw)


def set_learning_auto_capture_mpv(enabled):
    """Persist whether live mpv playback captures Japanese cues."""
    value = load()
    value['learning_auto_capture_mpv'] = bool(enabled)
    _save(value)


def learning_audio_cache_limit_mb():
    """Return the soft quota (MB) for cached sentence audio clips."""
    raw = load().get('learning_audio_cache_limit_mb')
    if isinstance(raw, bool) or raw is None:
        return DEFAULT_LEARNING_AUDIO_CACHE_MB
    try:
        return max(50, min(2000, int(raw)))
    except (TypeError, ValueError):
        return DEFAULT_LEARNING_AUDIO_CACHE_MB


def set_learning_audio_cache_limit_mb(limit_mb):
    """Persist the soft quota (50-2000 MB) for cached sentence audio clips."""
    try:
        clamped = max(50, min(2000, int(limit_mb)))
    except (TypeError, ValueError) as exc:
        raise ValueError('Invalid audio cache limit') from exc
    value = load()
    value['learning_audio_cache_limit_mb'] = clamped
    _save(value)


def learning_daily_goal():
    """Return the user's daily Japanese review/mining target."""
    raw = load().get('learning_daily_goal')
    if isinstance(raw, bool) or raw is None:
        return DEFAULT_LEARNING_DAILY_GOAL
    try:
        return max(5, min(200, int(raw)))
    except (TypeError, ValueError):
        return DEFAULT_LEARNING_DAILY_GOAL


def set_learning_daily_goal(goal):
    """Persist the daily Japanese study goal (5-200 items)."""
    try:
        clamped = max(5, min(200, int(goal)))
    except (TypeError, ValueError) as exc:
        raise ValueError('Invalid daily learning goal') from exc
    value = load()
    value['learning_daily_goal'] = clamped
    _save(value)


def learning_whisper_model():
    """Return the preferred Whisper model size/identifier for local Japanese transcription."""
    raw = str(load().get('learning_whisper_model') or '').strip()
    return raw or DEFAULT_LEARNING_WHISPER_MODEL


def set_learning_whisper_model(model_name):
    """Persist the preferred Whisper model size/identifier."""
    cleaned = str(model_name or '').strip() or DEFAULT_LEARNING_WHISPER_MODEL
    value = load()
    value['learning_whisper_model'] = cleaned
    _save(value)


def learning_subtitle_providers():
    """Return enabled Japanese subtitle sources and optional API keys."""
    raw = load().get('learning_subtitle_providers')
    data = raw if isinstance(raw, dict) else {}
    return {
        'jimaku': bool(data.get('jimaku', True)),
        'kitsunekko': bool(data.get('kitsunekko', True)),
        'opensubtitles': bool(data.get('opensubtitles', True)),
        'subdl': bool(data.get('subdl', True)),
        'animetosho': bool(data.get('animetosho', True)),
        'jimaku_api_key': str(data.get('jimaku_api_key') or '').strip(),
        'opensubtitles_api_key': str(data.get('opensubtitles_api_key') or '').strip(),
        'subdl_api_key': str(data.get('subdl_api_key') or '').strip(),
    }


def set_learning_subtitle_providers(**changes):
    """Update Japanese subtitle provider toggles and optional API keys."""
    value = load()
    current = learning_subtitle_providers()
    for key, val in changes.items():
        if key not in current or val is None:
            continue
        if key.endswith('_api_key'):
            current[key] = str(val).strip()
        else:
            current[key] = bool(val)
    value['learning_subtitle_providers'] = current
    _save(value)


def learning_gemini_credentials():
    """Return optional Gemini API key and model for direct Feynman evaluations."""
    raw = load().get('learning_gemini')
    data = raw if isinstance(raw, dict) else {}
    model = str(data.get('model') or '').strip() or DEFAULT_LEARNING_GEMINI_MODEL
    return {
        'api_key': str(data.get('api_key') or '').strip(),
        'model': model,
    }


def set_learning_gemini_credentials(*, api_key=None, model=None):
    """Persist optional Gemini API key and model for direct Feynman evaluations."""
    value = load()
    current = learning_gemini_credentials()
    if api_key is not None:
        current['api_key'] = str(api_key).strip()
    if model is not None:
        current['model'] = str(model).strip() or DEFAULT_LEARNING_GEMINI_MODEL
    value['learning_gemini'] = current
    _save(value)


def _save(value):
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)
