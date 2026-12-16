"""GTK application shell and composition of the UI components."""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import webbrowser
from typing import TYPE_CHECKING, Any

import gi
gi.require_version('Adw', '1')
gi.require_version('Gdk', '4.0')
gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from .services import anilist, app_control, lastfm, mcp_core, mcp_transport
from .storage import settings
from .ui.catalog_ui import CatalogUI
from .ui.common import CommonUI
from .ui.detail_ui import DetailUI
from .ui.episode_options_ui import EpisodeOptionsUI
from .ui.history_ui import HistoryUI
from .ui.i18n import tr
from .ui.library_ui import LibraryUI
from .ui.loader import bind_widgets, clear_template_cache, load_styles, load_ui
from .ui.mal_ui import MalUI
from .ui.results_ui import ResultsUI


class AnimeApp(
    Adw.Application,
    CommonUI,
    CatalogUI,
    DetailUI,
    EpisodeOptionsUI,
    ResultsUI,
    HistoryUI,
    LibraryUI,
    MalUI,
):
    if TYPE_CHECKING:
        window: Adw.ApplicationWindow
        query: Gtk.SearchEntry
        sidebar_revealer: Gtk.Revealer
        sidebar_toggle: Gtk.ToggleButton
        category: Gtk.DropDown
        stack: Gtk.Stack
        sidebar_paned: Gtk.Paned
        main_overlay: Gtk.Overlay
        notification_revealer: Gtk.Revealer
        notification_label: Gtk.Label
        playback_revealer: Gtk.Revealer
        playback_spinner: Gtk.Spinner
        playback_title_label: Gtk.Label
        playback_status_label: Gtk.Label
        playback_cancel_button: Gtk.Button
        download_revealer: Gtk.Revealer
        download_title_label: Gtk.Label
        download_status_label: Gtk.Label
        download_cancel_button: Gtk.Button

        language_dropdown: Gtk.DropDown
        resume_playback_switch: Gtk.Switch
        watched_threshold_spin: Gtk.SpinButton
        lastfm_api_key_entry: Gtk.Entry
        lastfm_api_secret_entry: Gtk.PasswordEntry
        lastfm_enabled_switch: Gtk.Switch
        lastfm_status: Gtk.Label
        lastfm_connect_button: Gtk.Button
        lastfm_finish_button: Gtk.Button

        sidebar_position: int
        sidebar_animating: bool
        sidebar_animation_source: int
        playback_process: subprocess.Popen[str] | None
        playback_dismiss_timeout: int
        notification_timeout: int
        settings_window: Adw.PreferencesWindow | None
        folder_chooser: Gtk.FileChooserNative | None
        smoke_error: str | None
        results: list[dict[str, Any]]
        current_anime: dict[str, Any] | None
        current_playback_session_id: int | None
        cancelled_playback_sessions: set[int]

    def __init__(self, smoke=False):
        Adw.Application.__init__(self, application_id='io.github.desenrolado_s.AnimeNyaa')
        self.smoke = smoke
        self.smoke_error = None
        self.results = []
        self.current_anime = None
        self.busy = False
        self.catalog_query = ''
        self.catalog_page = 0
        self.catalog_has_next = False
        self.search_mode = 'episode'
        self.active_query = ''
        self.playback_session_counter = 0
        self.current_playback_session_id = None
        self.cancelled_playback_sessions = set()
        self._loading_direct_url = None
        self._active_mpv_ipc_socket = None
        self._active_playback_info = None
        self._control_socket_server: app_control.ControlSocketServer | None = None
        self._mcp_http_server: mcp_transport.McpHttpServer | None = None

    def _configure_bundled_icon_fallback(self, display):
        bundle = getattr(sys, '_MEIPASS', None)
        if not bundle:
            return
        icon_directory = os.path.join(bundle, 'share', 'icons')
        if not os.path.isfile(os.path.join(icon_directory, 'hicolor', 'index.theme')):
            return

        # Add the fallback theme directly: GTK may initialize its icon search
        # path before the PyInstaller runtime hook's XDG_DATA_DIRS change takes effect.
        icon_theme = Gtk.IconTheme.get_for_display(display)
        search_path = icon_theme.get_search_path() or []
        if icon_directory not in search_path:
            icon_theme.set_search_path([icon_directory, *search_path])

    def _bundled_icon_smoke_error(self):
        bundle = getattr(sys, '_MEIPASS', None)
        if not bundle:
            return None

        icon_directory = os.path.join(bundle, 'share', 'icons')
        theme = Gtk.IconTheme.new()
        icon_names = (
            'starred-symbolic',
            'view-grid-symbolic',
            'document-open-recent-symbolic',
            'anime-nyaa',
            'io.github.desenrolado_s.AnimeNyaa',
        )
        missing = []
        bundled_root = os.path.realpath(icon_directory) + os.sep
        theme.set_search_path([icon_directory])
        theme.set_theme_name('anime-nyaa-smoke-missing-theme')
        for icon_name in icon_names:
            paintable = theme.lookup_icon(
                icon_name, [], 16, 1, Gtk.TextDirection.NONE,
                Gtk.IconLookupFlags.FORCE_REGULAR,
            )
            icon_file = paintable.get_file()
            icon_path = os.path.realpath(icon_file.get_path()) if icon_file else ''
            if not icon_path.startswith(bundled_root):
                missing.append(icon_name)
        return ', '.join(missing) if missing else None

    def do_activate(self):
        if getattr(self, 'window', None):
            self.window.present()
            return
        display = Gdk.Display.get_default()
        if display is not None:
            self._configure_bundled_icon_fallback(display)
            load_styles(display)
            if self.smoke:
                self.smoke_error = self._bundled_icon_smoke_error()
                if self.smoke_error:
                    GLib.idle_add(self.quit)
                    return

        builder = load_ui('main_window')
        bind_widgets(
            self, builder,
            'window', 'query', 'sidebar_revealer', 'sidebar_toggle',
            'category', 'stack', 'sidebar_paned', 'main_overlay',
            'notification_revealer', 'notification_label',
            'playback_revealer', 'playback_spinner',
            'playback_title_label', 'playback_status_label',
            'playback_cancel_button',
            'download_revealer', 'download_title_label',
            'download_status_label', 'download_cancel_button',
        )
        self.window.set_application(self)

        self.query.connect('activate', lambda *_: self.search_catalog())
        self.query.connect('search-changed', self.catalog_search_changed)
        builder.get_object('settings_button').connect('clicked', lambda *_: self.show_settings())
        self.sidebar_toggle.connect('toggled', self.toggle_sidebar)

        builder.get_object('nav_catalog_button').connect('clicked', lambda *_: self.show_catalog())
        builder.get_object('nav_my_list_button').connect('clicked', lambda *_: self.show_my_list())
        builder.get_object('nav_history_button').connect('clicked', lambda *_: self.show_history())
        self.category.connect('notify::selected', self.category_changed)

        self.stack.add_named(self.build_catalog_page(), 'catalog')
        self.stack.add_named(self.build_anime_page(), 'anime')
        self.stack.add_named(self.build_my_list_page(), 'my-list')
        self.stack.add_named(self.build_history_page(), 'history')

        self.sidebar_position = 250
        self.sidebar_animating = False
        self.sidebar_animation_source = 0
        self.sidebar_paned.connect('notify::position', self.clamp_sidebar_width)

        builder.get_object('notification_dismiss_button').connect('clicked', lambda *_: self.dismiss_notification())
        self.playback_cancel_button.connect('clicked', lambda *_: self.cancel_current_playback())
        self.download_cancel_button.connect('clicked', lambda *_: self.cancel_active_download())

        self.playback_process = None
        self.playback_dismiss_timeout = 0
        self.notification_timeout = 0

        self.window.present()
        if not self.smoke:
            threading.Thread(target=settings.cleanup_temporary_directory, daemon=True).start()
            self._ensure_mcp_bridges()
        if self.smoke:
            GLib.timeout_add(300, lambda: (self.quit(), False)[1])
        else:
            self.load_catalog(reset=True)

    def do_shutdown(self):
        self._stop_mcp_bridges()
        Adw.Application.do_shutdown(self)

    def _ensure_mcp_bridges(self) -> None:
        if self._control_socket_server is None:
            try:
                srv = app_control.ControlSocketServer(self._dispatch_live_control)
                srv.start()
                self._control_socket_server = srv
            except OSError:
                self._control_socket_server = None
        if settings.mcp_http_enabled() and self._mcp_http_server is None:
            self._start_mcp_http_server()

    def _start_mcp_http_server(self) -> None:
        if self._mcp_http_server is not None:
            return
        try:
            mcp_srv = mcp_core.AnimeMcpServer(live_handler=self._dispatch_live_control)
            http_srv = mcp_transport.McpHttpServer(mcp_srv, port=settings.mcp_http_port())
            http_srv.start()
            self._mcp_http_server = http_srv
        except OSError:
            self._mcp_http_server = None

    def _stop_mcp_http_server(self) -> None:
        if self._mcp_http_server is not None:
            self._mcp_http_server.stop()
            self._mcp_http_server = None

    def _stop_mcp_bridges(self) -> None:
        if self._control_socket_server is not None:
            self._control_socket_server.stop()
            self._control_socket_server = None
        self._stop_mcp_http_server()

    def _dispatch_live_control(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        """Run a live app control command safely on the GTK main loop."""
        box: dict[str, Any] = {}
        done = threading.Event()

        def on_main() -> bool:
            try:
                box['result'] = self._execute_live_control_on_main(action, params)
            except Exception as exc:
                box['error'] = exc
            finally:
                done.set()
            return False

        GLib.idle_add(on_main)
        if not done.wait(timeout=15.0):
            raise TimeoutError(f'Timeout executando ação {action} na interface GTK.')
        if 'error' in box:
            raise box['error']
        return box.get('result') or {}

    def _execute_live_control_on_main(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        if action == 'get_state':
            anime_obj = getattr(self, 'current_anime', None)
            anime_summary = (
                {'id': anime_obj.get('id'), 'title': anilist.display_title(anime_obj)}
                if isinstance(anime_obj, dict)
                else None
            )
            active_downloads = []
            if hasattr(self, '_download_manager_lock') and hasattr(self, '_active_downloads_map'):
                with self._download_manager_lock():
                    for task in self._active_downloads_map().values():
                        active_downloads.append({
                            'hash': task.get('hash'),
                            'file_name': task.get('file_name'),
                            'percent': task.get('percent'),
                            'status': task.get('status'),
                            'status_text': task.get('status_text'),
                        })
            ipc_sock = getattr(self, '_active_mpv_ipc_socket', None)
            playback_status = None
            if ipc_sock:
                try:
                    playback_status = app_control.query_mpv_status(ipc_sock)
                except Exception:
                    playback_status = getattr(self, '_active_playback_info', None)
            elif getattr(self, '_active_playback_info', None):
                playback_status = dict(self._active_playback_info)
            return {
                'current_anime': anime_summary,
                'active_page': self.stack.get_visible_child_name() if hasattr(self, 'stack') else None,
                'active_downloads': active_downloads,
                'playback': playback_status,
                'mcp_http_url': self._mcp_http_server.url if self._mcp_http_server else None,
            }

        if action == 'open_anime':
            media = params.get('media')
            if not isinstance(media, dict):
                raise ValueError('media inválido para open_anime.')
            self.open_anime(media)
            tab = params.get('tab')
            if tab in ('episodes', 'batches') and hasattr(self, 'episode_tab_stack'):
                self.episode_tab_stack.set_visible_child_name(tab)
                if tab == 'batches' and hasattr(self, 'search_batches'):
                    self.search_batches(edited=False)
            self.window.present()
            return {'opened_id': media.get('id')}

        if action == 'refresh_ui':
            if hasattr(self, 'refresh_download_indicators'):
                self.refresh_download_indicators()
            refresh_modal = getattr(self, '_active_episode_options_refresh', None)
            if callable(refresh_modal):
                refresh_modal()
            if hasattr(self, 'render_my_list'):
                self.render_my_list()
            if hasattr(self, 'render_history'):
                self.render_history()
            return {'refreshed': True}

        if action == 'start_download':
            item = {
                'title': params.get('file_name') or 'Episódio',
                'magnet': params.get('magnet'),
                'stream_url': params.get('stream_url'),
                'anime_title': params.get('anime_title'),
                'anilist_id': params.get('anime_id'),
            }
            dl_hash = self.start_episode_download(
                item,
                use_current_anime=False,
                file_index=params.get('file_index'),
                file_name=params.get('file_name'),
                episode_number=params.get('episode_number'),
                stream_url=params.get('stream_url'),
            )
            return {'status': 'started', 'download_hash': dl_hash}

        if action == 'play_episode':
            item = {
                'title': params.get('file_name') or 'Episódio',
                'magnet': params.get('magnet'),
                'stream_url': params.get('stream_url'),
                'anime_title': params.get('anime_title'),
                'anilist_id': params.get('anime_id'),
            }
            if params.get('file_path') and not item['stream_url'] and not item['magnet']:
                item['stream_url'] = str(Path(params['file_path']).expanduser())
            self.play_item(
                item,
                use_current_anime=False,
                file_index=params.get('file_index'),
                file_name=params.get('file_name'),
                episode_number=params.get('episode_number'),
                stream_url=params.get('stream_url') or item.get('stream_url'),
                subtitle_sid=params.get('subtitle_sid'),
                use_local=bool(params.get('use_local', True)),
            )
            return {'playing': True}

        if action == 'player_control':
            ctrl = str(params.get('action') or 'get_status')
            value = params.get('value')
            if ctrl == 'stop':
                self.cancel_current_playback()
                return {'stopped': True}
            ipc_sock = getattr(self, '_active_mpv_ipc_socket', None)
            if not ipc_sock:
                raise RuntimeError('Nenhum reprodutor mpv ativo com IPC no momento.')
            if ctrl == 'get_status':
                return app_control.query_mpv_status(ipc_sock)
            if ctrl == 'pause':
                app_control.send_mpv_ipc_command(ipc_sock, ['set_property', 'pause', True])
            elif ctrl == 'resume':
                app_control.send_mpv_ipc_command(ipc_sock, ['set_property', 'pause', False])
            elif ctrl == 'toggle_pause':
                app_control.send_mpv_ipc_command(ipc_sock, ['cycle', 'pause'])
            elif ctrl == 'seek':
                app_control.send_mpv_ipc_command(ipc_sock, ['seek', float(value or 0), 'relative'])
            elif ctrl == 'seek_absolute':
                app_control.send_mpv_ipc_command(ipc_sock, ['seek', float(value or 0), 'absolute'])
            elif ctrl == 'set_subtitle_sid':
                arg = int(value) if value not in (None, 'no', 'auto') else (value or 'auto')
                app_control.send_mpv_ipc_command(ipc_sock, ['set_property', 'sid', arg])
            elif ctrl == 'set_secondary_sid':
                arg = int(value) if value not in (None, 'no', 'auto') else (value or 'no')
                app_control.send_mpv_ipc_command(ipc_sock, ['set_property', 'secondary-sid', arg])
            else:
                raise ValueError(f'Ação desconhecida para player_control: {ctrl}')
            return app_control.query_mpv_status(ipc_sock)

        raise ValueError(f'Ação desconhecida: {action}')

    def show_playback_status(self, title, status_text, process=None, session_id=None):
        self.playback_process = process
        self.current_playback_session_id = session_id
        if getattr(self, 'playback_dismiss_timeout', 0):
            GLib.source_remove(self.playback_dismiss_timeout)
            self.playback_dismiss_timeout = 0
        self.playback_title_label.set_text(title)
        self.playback_status_label.set_text(status_text)
        self.playback_spinner.set_visible(True)
        self.playback_spinner.start()
        self.playback_cancel_button.set_visible(True)
        self.playback_revealer.set_reveal_child(True)

    def update_playback_status(self, status_text, is_playing=False, session_id=None):
        if session_id is not None and session_id != self.current_playback_session_id:
            return False
        self.playback_status_label.set_text(status_text)
        if is_playing:
            self.playback_spinner.stop()
            self.playback_spinner.set_visible(False)
            self.playback_cancel_button.set_visible(False)
            if getattr(self, 'playback_dismiss_timeout', 0):
                GLib.source_remove(self.playback_dismiss_timeout)
            self.playback_dismiss_timeout = GLib.timeout_add_seconds(
                4, lambda sid=session_id: (self.dismiss_playback_status(sid), False)[1]
            )
        return False

    def dismiss_playback_status(self, session_id=None):
        if session_id is not None and session_id != self.current_playback_session_id:
            return False
        self.playback_revealer.set_reveal_child(False)
        self.playback_dismiss_timeout = 0
        self.playback_process = None
        self._loading_direct_url = None
        return False

    def cancel_current_playback(self):
        proc = self.playback_process
        session_id = self.current_playback_session_id
        if session_id:
            self.cancelled_playback_sessions.add(session_id)
        self.playback_process = None
        self._loading_direct_url = None
        if proc:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except OSError:
                try:
                    proc.terminate()
                except OSError:
                    pass
        self.dismiss_playback_status()
        self.show_notice('Reprodução cancelada.')

    def show_settings(self):
        builder = load_ui('settings_window')
        window = builder.get_object('settings_window')
        window.set_transient_for(self.window)
        window.connect('close-request', self.cancel_mal_authorization)

        bind_widgets(
            self, builder,
            'language_dropdown',
            'resume_playback_switch', 'watched_threshold_spin',
            'lastfm_api_key_entry', 'lastfm_api_secret_entry',
            'lastfm_enabled_switch', 'lastfm_status',
            'lastfm_connect_button', 'lastfm_finish_button',
        )

        self.language_dropdown.set_selected(0 if settings.language() == 'en' else 1)
        self.language_dropdown.connect('notify::selected', self.language_changed)

        self.resume_playback_switch.set_active(settings.resume_playback())
        self.resume_playback_switch.connect('notify::active', self.resume_playback_changed)
        self.watched_threshold_spin.set_value(settings.watched_threshold_percent())
        self.watched_threshold_spin.connect('value-changed', self.watched_threshold_changed)

        downloads_row = builder.get_object('downloads_dir_row')
        downloads_row.set_subtitle(str(settings.downloads_directory()))
        builder.get_object('choose_downloads_dir_button').connect(
            'clicked', lambda *_: self.choose_downloads_directory(window, downloads_row)
        )
        builder.get_object('reset_downloads_dir_button').connect(
            'clicked', lambda *_: self.reset_downloads_directory(downloads_row)
        )

        temp_row = builder.get_object('temp_dir_row')
        temp_row.set_subtitle(str(settings.temporary_directory()))
        builder.get_object('choose_temp_dir_button').connect(
            'clicked', lambda *_: self.choose_temporary_directory(window, temp_row)
        )
        builder.get_object('reset_temp_dir_button').connect(
            'clicked', lambda *_: self.reset_temporary_directory(temp_row)
        )

        credentials = settings.lastfm_credentials()
        self.lastfm_api_key_entry.set_text(credentials['api_key'])
        self.lastfm_api_secret_entry.set_text(credentials['api_secret'])
        self.lastfm_enabled_switch.set_active(credentials['enabled'])
        self.lastfm_enabled_switch.connect('notify::active', self.lastfm_enabled_changed)
        self.lastfm_status.set_label(self.lastfm_status_text(credentials))
        self.lastfm_connect_button.connect('clicked', self.start_lastfm_authorization)
        self.lastfm_finish_button.set_visible(bool(credentials['pending_token']))
        self.lastfm_finish_button.connect('clicked', self.finish_lastfm_authorization)

        page = builder.get_object('general_page')
        page.add(self.build_mal_settings())

        mcp_http_row = builder.get_object('mcp_http_row')
        mcp_http_switch = builder.get_object('mcp_http_switch')
        mcp_port_spin = builder.get_object('mcp_port_spin')
        copy_mcp_http_button = builder.get_object('copy_mcp_http_button')
        copy_mcp_stdio_button = builder.get_object('copy_mcp_stdio_button')

        def _sync_mcp_subtitle() -> None:
            port = settings.mcp_http_port()
            mcp_http_row.set_subtitle(f'http://127.0.0.1:{port}/mcp')

        mcp_http_switch.set_active(settings.mcp_http_enabled())
        mcp_port_spin.set_value(settings.mcp_http_port())
        _sync_mcp_subtitle()

        def on_mcp_http_toggled(switch, *_args) -> None:
            enabled = bool(switch.get_active())
            settings.set_mcp_http_enabled(enabled)
            if enabled:
                self._start_mcp_http_server()
            else:
                self._stop_mcp_http_server()

        def on_mcp_port_changed(spin, *_args) -> None:
            try:
                settings.set_mcp_http_port(int(spin.get_value()))
            except (OSError, ValueError):
                return
            _sync_mcp_subtitle()

        def on_copy_mcp_http(*_args) -> None:
            url = f'http://127.0.0.1:{settings.mcp_http_port()}/mcp'
            window.get_clipboard().set(url)
            self.show_notice(tr(f'URL do MCP copiada: {url}'))

        def on_copy_mcp_stdio(*_args) -> None:
            cfg = json.dumps({'command': 'python3', 'args': ['-m', 'anime.mcp_server']}, ensure_ascii=False)
            window.get_clipboard().set(cfg)
            self.show_notice(tr('Configuração MCP stdio copiada para a área de transferência.'))

        mcp_http_switch.connect('notify::active', on_mcp_http_toggled)
        mcp_port_spin.connect('value-changed', on_mcp_port_changed)
        copy_mcp_http_button.connect('clicked', on_copy_mcp_http)
        copy_mcp_stdio_button.connect('clicked', on_copy_mcp_stdio)

        self.settings_window = window
        window.present()

    def language_changed(self, dropdown, _pspec):
        selected_language = 'en' if dropdown.get_selected() == 0 else 'pt'
        if selected_language == settings.language():
            return
        settings.set_language(selected_language)
        clear_template_cache()
        active_page = self.stack.get_visible_child_name()
        current_anime = self.current_anime
        settings_window = getattr(self, 'settings_window', None)
        if settings_window:
            settings_window.close()
        self.window.close()
        self.window = None  # type: ignore[assignment]
        self.do_activate()

        def restore_page():
            if current_anime:
                self.open_anime(current_anime)
            elif active_page == 'my-list':
                self.show_my_list()
            elif active_page == 'history':
                self.show_history()
            return False

        GLib.idle_add(restore_page)

    def resume_playback_changed(self, switch, *_args):
        try:
            settings.set_resume_playback(switch.get_active())
        except OSError as error:
            self.show_notice(tr(f'Não foi possível salvar a configuração de reprodução: {error}'))

    def watched_threshold_changed(self, spin, *_args):
        try:
            settings.set_watched_threshold_percent(int(spin.get_value()))
        except (OSError, ValueError) as error:
            self.show_notice(tr(f'Não foi possível salvar a configuração de reprodução: {error}'))

    @staticmethod
    def lastfm_status_text(credentials):
        if credentials['username']:
            return tr(f"Conectado como {credentials['username']}")
        if credentials['pending_token']:
            return tr('Autorize no navegador e conclua a conexão.')
        return tr('Conta não conectada')

    def save_lastfm_settings(self):
        api_key = self.lastfm_api_key_entry.get_text().strip()
        api_secret = self.lastfm_api_secret_entry.get_text().strip()
        old = settings.lastfm_credentials()
        changed = api_key != old['api_key'] or api_secret != old['api_secret']
        settings.set_lastfm_credentials(
            api_key, api_secret,
            session_key='' if changed else None,
            username='' if changed else None,
            pending_token='' if changed else None,
            enabled=self.lastfm_enabled_switch.get_active(),
        )

    def lastfm_enabled_changed(self, switch, *_args):
        try:
            self.save_lastfm_settings()
        except OSError as error:
            self.show_notice(tr(f'Não foi possível salvar a configuração do Last.fm: {error}'))

    def start_lastfm_authorization(self, *_args):
        api_key = self.lastfm_api_key_entry.get_text().strip()
        api_secret = self.lastfm_api_secret_entry.get_text().strip()
        if not api_key or not api_secret:
            self.lastfm_status.set_text(tr('Informe a chave e o segredo da API.'))
            return
        try:
            self.save_lastfm_settings()
        except OSError as error:
            self.lastfm_status.set_text(tr(f'Falha ao salvar: {error}'))
            return
        self.lastfm_connect_button.set_sensitive(False)
        self.lastfm_status.set_text(tr('Solicitando autorização…'))

        def worker():
            try:
                token = lastfm.request_token(api_key, api_secret)
                GLib.idle_add(self.open_lastfm_authorization, api_key, token)
            except Exception as error:
                GLib.idle_add(self.lastfm_authorization_failed, str(error))

        threading.Thread(target=worker, daemon=True).start()

    def open_lastfm_authorization(self, api_key, token):
        try:
            settings.set_lastfm_credentials(
                api_key, self.lastfm_api_secret_entry.get_text().strip(), pending_token=token,
            )
            webbrowser.open(lastfm.authorization_url(api_key, token))
            self.lastfm_status.set_text(tr('Autorize Anime Nyaa no navegador e clique em “Concluir conexão”.'))
            self.lastfm_finish_button.set_visible(True)
        except Exception as error:
            self.lastfm_status.set_text(tr(f'Não foi possível abrir a autorização: {error}'))
        self.lastfm_connect_button.set_sensitive(True)
        return False

    def lastfm_authorization_failed(self, message):
        self.lastfm_status.set_text(message)
        self.lastfm_connect_button.set_sensitive(True)
        return False

    def finish_lastfm_authorization(self, *_args):
        credentials = settings.lastfm_credentials()
        if not credentials['pending_token']:
            self.lastfm_status.set_text(tr('Clique em “Autorizar” e aprove o acesso no navegador primeiro.'))
            return
        self.lastfm_finish_button.set_sensitive(False)
        self.lastfm_status.set_text(tr('Concluindo conexão…'))

        def worker():
            try:
                session_key, username = lastfm.create_session(
                    credentials['api_key'], credentials['api_secret'], credentials['pending_token'],
                )
                settings.set_lastfm_credentials(
                    credentials['api_key'], credentials['api_secret'], session_key=session_key,
                    username=username, pending_token='',
                )
                GLib.idle_add(self.lastfm_connection_succeeded, username)
            except Exception as error:
                GLib.idle_add(self.lastfm_authorization_failed, str(error))
                GLib.idle_add(self.lastfm_finish_button.set_sensitive, True)

        threading.Thread(target=worker, daemon=True).start()

    def lastfm_connection_succeeded(self, username):
        self.lastfm_status.set_text(tr(f'Conectado como {username}'))
        self.lastfm_finish_button.set_visible(False)
        self.lastfm_finish_button.set_sensitive(True)
        return False

    def choose_temporary_directory(self, parent, row):
        chooser = Gtk.FileChooserNative.new(
            tr('Escolher pasta para vídeos temporários'), parent,
            Gtk.FileChooserAction.SELECT_FOLDER, tr('Selecionar'), tr('Cancelar'),
        )
        current = settings.temporary_directory()
        if current.is_dir():
            chooser.set_current_folder(Gio.File.new_for_path(str(current)))
        chooser.connect('response', self.temporary_directory_selected, row)
        self.folder_chooser = chooser
        chooser.show()

    def temporary_directory_selected(self, chooser, response, row):
        if response == Gtk.ResponseType.ACCEPT:
            selected = chooser.get_file()
            path = selected.get_path() if selected else None
            if path:
                try:
                    settings.set_temporary_directory(path)
                    row.set_subtitle(str(settings.temporary_directory()))
                    threading.Thread(target=settings.cleanup_temporary_directory, daemon=True).start()
                except OSError as error:
                    self.show_notice(tr(f'Não foi possível salvar a pasta: {error}'))
        chooser.destroy()
        self.folder_chooser = None

    def reset_temporary_directory(self, row):
        try:
            settings.set_temporary_directory(None)
            row.set_subtitle(str(settings.temporary_directory()))
            threading.Thread(target=settings.cleanup_temporary_directory, daemon=True).start()
        except OSError as error:
            self.show_notice(tr(f'Não foi possível restaurar /tmp: {error}'))

    def choose_downloads_directory(self, parent, row):
        chooser = Gtk.FileChooserNative.new(
            tr('Escolher pasta para downloads salvos'), parent,
            Gtk.FileChooserAction.SELECT_FOLDER, tr('Selecionar'), tr('Cancelar'),
        )
        current = settings.downloads_directory()
        if current.is_dir():
            chooser.set_current_folder(Gio.File.new_for_path(str(current)))
        chooser.connect('response', self.downloads_directory_selected, row)
        self.folder_chooser = chooser
        chooser.show()

    def downloads_directory_selected(self, chooser, response, row):
        if response == Gtk.ResponseType.ACCEPT:
            selected = chooser.get_file()
            path = selected.get_path() if selected else None
            if path:
                try:
                    settings.set_downloads_directory(path)
                    row.set_subtitle(str(settings.downloads_directory()))
                except OSError as error:
                    self.show_notice(tr(f'Não foi possível salvar a pasta: {error}'))
        chooser.destroy()
        self.folder_chooser = None

    def reset_downloads_directory(self, row):
        try:
            settings.set_downloads_directory(None)
            row.set_subtitle(str(settings.downloads_directory()))
        except OSError as error:
            self.show_notice(tr(f'Não foi possível restaurar a pasta padrão: {error}'))

    def toggle_sidebar(self, button):
        if button.get_active():
            self.animate_sidebar(max(180, min(self.sidebar_position, 320)), reveal=True)
        else:
            position = self.sidebar_paned.get_position()
            if position > 0:
                self.sidebar_position = max(180, min(position, 320))
            self.animate_sidebar(0, reveal=False)

    def animate_sidebar(self, target, reveal):
        if self.sidebar_animation_source:
            GLib.source_remove(self.sidebar_animation_source)
            self.sidebar_animation_source = 0
        if reveal:
            self.sidebar_revealer.set_reveal_child(True)
        start = self.sidebar_paned.get_position()
        started_at = GLib.get_monotonic_time()
        duration = 220_000
        self.sidebar_animating = True

        def step():
            progress = min(1.0, (GLib.get_monotonic_time() - started_at) / duration)
            eased = 1 - (1 - progress) ** 3
            position = round(start + (target - start) * eased)
            self.sidebar_paned.set_position(position)
            if progress < 1:
                return True
            self.sidebar_animation_source = 0
            self.sidebar_animating = False
            if reveal:
                self.sidebar_position = target
            else:
                self.sidebar_revealer.set_reveal_child(False)
            return False

        self.sidebar_animation_source = GLib.timeout_add(16, step)

    def clamp_sidebar_width(self, paned, *_args):
        position = paned.get_position()
        if self.sidebar_animating:
            if position > 320:
                paned.set_position(320)
            return
        if self.sidebar_revealer.get_reveal_child() and position < 180:
            paned.set_position(180)
        elif position > 320:
            paned.set_position(320)
        elif position > 0:
            self.sidebar_position = position


def main(argv=None):
    argv = list(sys.argv if argv is None else argv)
    if '--mcp-http' in argv[1:]:
        from .mcp_server import main as mcp_main
        return mcp_main(['--http', *[a for a in argv[1:] if a != '--mcp-http']])
    if '--mcp' in argv[1:]:
        from .mcp_server import main as mcp_main
        return mcp_main([a for a in argv[1:] if a != '--mcp'])
    Adw.init()
    app = AnimeApp(smoke='--smoke-test' in argv)
    status = app.run([argv[0]])
    if app.smoke_error:
        print(f'Bundled GTK icon smoke test failed: {app.smoke_error}', file=sys.stderr)
        return 1
    return status
