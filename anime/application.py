"""GTK application shell and composition of the UI components."""
from __future__ import annotations

from collections.abc import Callable
import itertools
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import webbrowser
from typing import TYPE_CHECKING, Any

import gi
gi.require_version('Adw', '1')
gi.require_version('Gdk', '4.0')
gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango

from .services import lastfm, mcp_core, tray
from .services.mcp import transport as mcp_transport
from .services.metadata import anilist
from .services.playback import app_control, discord_presence, playback_sessions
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
from .ui.popular_ui import PopularMixin
from .ui.results_ui import ResultsUI
from .ui.shortcuts import ShortcutsUI

if TYPE_CHECKING:
    from .services.sources.models import BatchItem


_SMOKE_APP_COUNTER = itertools.count(1)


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
    PopularMixin,
    ShortcutsUI,
):
    if TYPE_CHECKING:
        window: Adw.ApplicationWindow
        query: Gtk.SearchEntry
        sidebar_revealer: Gtk.Revealer
        sidebar_toggle: Gtk.ToggleButton
        nav_catalog_button: Gtk.Button
        nav_popular_button: Gtk.Button
        nav_my_list_button: Gtk.Button
        nav_history_button: Gtk.Button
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
        shortcuts_window: Adw.PreferencesWindow | None
        folder_chooser: Gtk.FileChooserNative | None
        smoke_error: str | None
        results: list[BatchItem]
        current_anime: dict[str, Any] | None
        current_playback_session_id: int | None
        _playback_banner_session_id: int | None
        cancelled_playback_sessions: set[int]

    # Startup, lifecycle & bundled icons
    def __init__(self, smoke=False):
        if smoke:
            smoke_id = f'io.github.desenrolado_s.AnimeNyaa.Smoke{next(_SMOKE_APP_COUNTER)}'
            Adw.Application.__init__(self, application_id=smoke_id, flags=Gio.ApplicationFlags.NON_UNIQUE)
        else:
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
        self._playback_banner_session_id = None
        self._loading_direct_url = None
        self._active_mpv_ipc_socket = None
        self._active_playback_info = None
        # Track multiple concurrent mpv players so MCP can inspect/control each session by id.
        self._session_manager = playback_sessions.PlaybackSessionManager(
            killpg_fn=(lambda pgid, sig: os.killpg(pgid, sig)) if hasattr(os, 'killpg') else None,
        )
        self._playback_sessions = self._session_manager.sessions
        self._playback_sessions_lock = self._session_manager.lock()
        self.cancelled_playback_sessions = self._session_manager.cancelled
        self._control_socket_server: app_control.ControlSocketServer | None = None
        self._mcp_http_server: mcp_transport.McpHttpServer | None = None
        self._discord_presence: discord_presence.DiscordPresenceController | None = None
        self._tray: tray.SystemTray | None = None
        self._quitting = False
        self._reloading_window = False
        self._tray_hold_active = False
        self.shortcuts_window = None
        self._anime_origin_page = 'catalog'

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
            'nav_catalog_button', 'nav_popular_button',
            'nav_my_list_button', 'nav_history_button',
            'category', 'stack', 'sidebar_paned', 'main_overlay',
            'notification_revealer', 'notification_label',
            'playback_revealer', 'playback_spinner',
            'playback_title_label', 'playback_status_label',
            'playback_cancel_button',
            'download_revealer', 'download_title_label',
            'download_status_label', 'download_cancel_button',
        )
        self.window.set_application(self)
        self.window.connect('close-request', self.on_main_window_close_request)

        self.query.connect('activate', lambda *_: self.search_catalog())
        self.query.connect('search-changed', self.catalog_search_changed)
        shortcuts_button = builder.get_object('shortcuts_button')
        if shortcuts_button is not None:
            shortcuts_button.connect('clicked', lambda *_: self.show_shortcuts_window())
        settings_button = builder.get_object('settings_button')
        if settings_button is not None:
            settings_button.connect('clicked', lambda *_: self.show_settings())
        self.sidebar_toggle.connect('toggled', self.toggle_sidebar)

        self.nav_catalog_button.connect('clicked', lambda *_: self.show_catalog())
        self.nav_popular_button.connect('clicked', lambda *_: self.show_popular())
        self.nav_my_list_button.connect('clicked', lambda *_: self.show_my_list())
        self.nav_history_button.connect('clicked', lambda *_: self.show_history())
        self._setup_category_dropdown()
        self.category.connect('notify::selected', self._on_category_selected)

        self.stack.add_named(self.build_catalog_page(), 'catalog')
        self.stack.add_named(self.build_popular_page(), 'popular')
        self.stack.add_named(self.build_anime_page(), 'anime')
        self.stack.add_named(self.build_my_list_page(), 'my-list')
        self.stack.add_named(self.build_history_page(), 'history')
        self.stack.connect('notify::visible-child-name', lambda *_: self._sync_active_nav_button())
        self._sync_active_nav_button('catalog')

        self.sidebar_position = 250
        self.sidebar_animating = False
        self.sidebar_animation_source = 0
        self.sidebar_paned.connect('notify::position', self.clamp_sidebar_width)

        dismiss_button = builder.get_object('notification_dismiss_button')
        if dismiss_button is not None:
            dismiss_button.connect('clicked', lambda *_: self.dismiss_notification())
        self.playback_cancel_button.connect('clicked', lambda *_: self.cancel_current_playback())
        self.download_cancel_button.connect('clicked', lambda *_: self.cancel_active_download())

        from .ui.preview_overlay import EpisodePreviewController
        self.episode_preview = EpisodePreviewController(self)
        self.episode_preview.attach_overlay(self.main_overlay)

        self.playback_process = None
        self.playback_dismiss_timeout = 0
        self.notification_timeout = 0

        self.setup_shortcuts()
        self.window.present()
        self._apply_windows_window_style(self.window)
        # Smoke mode verifies bundled icons and exits without launching background services.
        if not self.smoke:
            threading.Thread(target=settings.cleanup_temporary_directory, daemon=True).start()
            self._ensure_mcp_bridges()
            self._ensure_discord_presence()
            self._ensure_tray()
            if sys.platform == 'win32':
                self._start_windows_update_check()
        tray_obj = self._tray
        if tray_obj is not None:
            tray_obj.set_window_visible(True)
        if self.smoke:
            GLib.timeout_add(300, lambda: (self.quit(), False)[1])
        else:
            self.load_catalog(reset=True)

    def do_shutdown(self):
        self._stop_discord_presence()
        self._stop_tray()
        self._stop_mcp_bridges()
        Adw.Application.do_shutdown(self)

    @staticmethod
    def _apply_windows_window_style(window) -> None:
        """Apply native Windows 11 rounded corners and dark mode via DWM."""
        if sys.platform != 'win32' or window is None:
            return
        try:
            import ctypes
            surface = window.get_surface()
            if surface is None:
                return
            hwnd = None
            if hasattr(surface, 'get_handle'):
                hwnd = surface.get_handle()
            else:
                try:
                    gi.require_version('GdkWin32', '4.0')
                    from gi.repository import GdkWin32
                    if isinstance(surface, GdkWin32.Win32Surface):
                        hwnd = surface.get_handle()
                except Exception:
                    hwnd = None
            if not hwnd:
                return
            dwmapi = ctypes.windll.dwmapi
            hwnd_ptr = ctypes.c_void_p(int(hwnd))
            # DWMWA_USE_IMMERSIVE_DARK_MODE = 20
            dark = ctypes.c_int(1)
            dwmapi.DwmSetWindowAttribute(hwnd_ptr, 20, ctypes.byref(dark), ctypes.sizeof(dark))
            # DWMWA_WINDOW_CORNER_PREFERENCE = 33, DWMWCP_ROUND = 2
            corner = ctypes.c_int(2)
            dwmapi.DwmSetWindowAttribute(hwnd_ptr, 33, ctypes.byref(corner), ctypes.sizeof(corner))
        except Exception:
            pass

    def _start_windows_update_check(self) -> None:
        """Check GitHub Releases in the background on Windows and prompt to install updates."""
        from .services import updater

        def worker() -> None:
            info = updater.check_for_update()
            if info is not None:
                GLib.idle_add(self._show_windows_update_dialog, info)

        threading.Thread(target=worker, daemon=True, name='windows-update-check').start()

    def _show_windows_update_dialog(self, update_info) -> bool:
        if self._quitting or getattr(self, 'window', None) is None:
            return False
        dialog = Adw.AlertDialog(
            heading=tr(f'Nova versão disponível: {update_info.tag}'),
            body=tr(
                'O Anime Nyaa pode baixar e instalar a atualização automaticamente '
                'e reiniciar em seguida.'
            ),
        )
        dialog.add_response('later', tr('Agora não'))
        dialog.add_response('update', tr('Atualizar agora'))
        dialog.set_response_appearance('update', Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response('update')
        dialog.set_close_response('later')
        dialog.connect('response', self._on_windows_update_dialog_response, update_info)
        dialog.present(self.window)
        return False

    def _on_windows_update_dialog_response(self, _dialog, response: str, update_info) -> None:
        if response != 'update':
            return
        from .services import updater

        self.show_notice(tr(f'Baixando atualização {update_info.tag}…'))

        def worker() -> None:
            try:
                installer = updater.download_update(update_info)
                GLib.idle_add(self._apply_windows_update, installer)
            except Exception as exc:
                GLib.idle_add(self.show_notice, tr(f'Falha ao baixar atualização: {exc}'))

        threading.Thread(target=worker, daemon=True, name='windows-update-download').start()

    def _apply_windows_update(self, installer_path) -> bool:
        from .services import updater

        try:
            updater.launch_windows_installer(installer_path)
        except Exception as exc:
            self.show_notice(tr(f'Não foi possível iniciar o instalador: {exc}'))
            return False
        self.quit_from_tray()
        return False

    def _ensure_discord_presence(self) -> None:
        if self._discord_presence is None:
            self._discord_presence = discord_presence.DiscordPresenceController()

    def _stop_discord_presence(self) -> None:
        controller = self._discord_presence
        self._discord_presence = None
        if controller is not None:
            controller.shutdown()

    # System tray & window visibility
    def _ensure_tray(self) -> None:
        tray_obj = self._tray
        if tray_obj is None:
            tray_obj = tray.create_system_tray(
                title='Anime Nyaa',
                on_toggle_window=self.toggle_window_visibility,
                on_quit=self.quit_from_tray,
            )
            self._tray = tray_obj
        tray_obj.start()

    def _stop_tray(self) -> None:
        if self._tray_hold_active:
            self.release()
            self._tray_hold_active = False
        tray_obj = self._tray
        if tray_obj is not None:
            tray_obj.stop()
            self._tray = None

    def show_main_window(self) -> None:
        window = getattr(self, 'window', None)
        if window is None:
            return
        if self._tray_hold_active:
            self.release()
            self._tray_hold_active = False
        window.set_visible(True)
        window.present()
        tray_obj = self._tray
        if tray_obj is not None:
            tray_obj.set_window_visible(True)

    def hide_to_tray(self) -> None:
        window = getattr(self, 'window', None)
        if window is None:
            return
        if not self._tray_hold_active:
            # Keep the Adw.Application main loop alive while the main window is hidden.
            # (On Windows with GTK 4, `hold()` / `release()` behaves the same way.)
            self.hold()
            self._tray_hold_active = True
        window.set_visible(False)
        tray_obj = self._tray
        if tray_obj is not None:
            tray_obj.set_window_visible(False)

    def toggle_window_visibility(self) -> None:
        window = getattr(self, 'window', None)
        if window is None:
            return
        if window.get_visible():
            self.hide_to_tray()
        else:
            self.show_main_window()

    def quit_from_tray(self) -> None:
        self._quitting = True
        if self._tray_hold_active:
            self.release()
            self._tray_hold_active = False
        self.quit()

    def on_main_window_close_request(self, _window) -> bool:
        if self._quitting or self._reloading_window or self.smoke:
            return False
        if settings.close_to_tray() and self._tray is not None and self._tray.is_registered:
            self.hide_to_tray()
            # Return True to prevent window destruction (identical on Windows with GTK 4;
            # with raw Win32 HWNDs, intercept WM_CLOSE and call ShowWindow(hwnd, SW_HIDE)).
            return True
        return False

    # MCP bridges & live playback sessions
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
        http_srv = self._mcp_http_server
        if http_srv is not None:
            http_srv.stop()
            self._mcp_http_server = None

    def _stop_mcp_bridges(self) -> None:
        ctrl_srv = self._control_socket_server
        if ctrl_srv is not None:
            ctrl_srv.stop()
            self._control_socket_server = None
        self._stop_mcp_http_server()

    def _apply_active_session_aliases(self, cur: dict[str, Any] | None) -> None:
        # Mirror the active session onto legacy single-player attributes used by older UI paths.
        self.current_playback_session_id = self._session_manager.current_id
        if cur is not None:
            self.playback_process = cur.get('process')
            self._active_mpv_ipc_socket = cur.get('ipc_socket')
            info = dict(cur)
            info.pop('process', None)
            self._active_playback_info = info
        else:
            self.playback_process = None
            self._active_mpv_ipc_socket = None
            self._active_playback_info = None

    def _sync_current_playback_aliases_locked(self) -> None:
        self._apply_active_session_aliases(self._session_manager.active_record_locked())

    def _register_playback_session(self, session_id: int, entry: dict[str, Any]) -> None:
        cur = self._session_manager.register(session_id, entry)
        self._apply_active_session_aliases(cur)
        controller = getattr(self, '_discord_presence', None)
        if controller is not None:
            controller.on_session_started(session_id, entry)

    def _update_playback_session(self, session_id: int | None, **fields: Any) -> None:
        was_current, cur = self._session_manager.update(session_id, **fields)
        if was_current:
            self._apply_active_session_aliases(cur)
        controller = getattr(self, '_discord_presence', None)
        if controller is not None:
            controller.on_session_updated(session_id, **fields)

    def _unregister_playback_session(self, session_id: int | None) -> dict[str, Any] | None:
        removed, cur = self._session_manager.unregister(session_id)
        self._apply_active_session_aliases(cur)
        controller = getattr(self, '_discord_presence', None)
        if controller is not None:
            controller.on_session_ended(session_id)
        return removed

    def _playback_sessions_snapshot(self) -> list[dict[str, Any]]:
        return self._session_manager.snapshot_all()

    def _get_playback_session_snapshot(self, session_id: Any = None) -> dict[str, Any] | None:
        return self._session_manager.snapshot_one(session_id)

    def _build_player_state(self, sess: dict[str, Any], current_id: int | None) -> dict[str, Any]:
        return self._session_manager.build_player_state(sess, current_id)

    def _run_on_gtk_main(self, fn: Callable[[], dict[str, Any]], *, timeout: float = 15.0) -> dict[str, Any]:
        # Marshal GTK mutations onto the main thread and block the caller until completion.
        if threading.current_thread() is threading.main_thread():
            return fn()
        box: dict[str, Any] = {}
        done = threading.Event()

        def on_main() -> bool:
            try:
                box['result'] = fn()
            except Exception as exc:
                box['error'] = exc
            finally:
                done.set()
            return False

        GLib.idle_add(on_main)
        if not done.wait(timeout=timeout):
            raise TimeoutError('Timeout executando ação na interface GTK.')
        if 'error' in box:
            raise box['error']
        return box.get('result') or {}

    def _dispatch_live_control(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        """Run a live app control command safely, keeping socket polling off the GTK main thread."""
        if action == 'get_state':
            ui_snap = self._run_on_gtk_main(self._snapshot_ui_state_on_main)
            return self._assemble_live_state(ui_snap)
        if action == 'player_control':
            ctrl = str(params.get('action') or 'get_status')
            target_sid = params.get('session_id')
            if ctrl in ('stop', 'stop_all'):
                return self._run_on_gtk_main(lambda: self._execute_stop_control(ctrl, target_sid))
            return self._execute_ipc_player_control(
                ctrl,
                params.get('value'),
                session_id=target_sid,
                wait_seconds=params.get('wait_seconds'),
            )
        return self._run_on_gtk_main(lambda: self._execute_live_control_on_main(action, params))

    def _snapshot_ui_state_on_main(self) -> dict[str, Any]:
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
        return {
            'current_anime': anime_summary,
            'active_page': self.stack.get_visible_child_name() if hasattr(self, 'stack') else None,
            'active_downloads': active_downloads,
            'mcp_http_url': self._mcp_http_server.url if self._mcp_http_server else None,
        }

    def _assemble_live_state(self, ui_snap: dict[str, Any]) -> dict[str, Any]:
        return self._session_manager.assemble_live_state(
            ui_snap,
            legacy_sock=getattr(self, '_active_mpv_ipc_socket', None),
            legacy_info=getattr(self, '_active_playback_info', None),
            legacy_proc=getattr(self, 'playback_process', None),
        )

    def _execute_stop_control(self, ctrl: str, target_sid: Any) -> dict[str, Any]:
        if ctrl == 'stop_all' or str(target_sid or '').lower() == 'all':
            return self.terminate_all_playback_sessions()
        parsed_sid = int(target_sid) if target_sid is not None else None
        return self.terminate_playback_session(parsed_sid)

    def _execute_ipc_player_control(
        self,
        ctrl: str,
        value: Any,
        *,
        session_id: Any = None,
        wait_seconds: Any = None,
    ) -> dict[str, Any]:
        return self._session_manager.execute_ipc_control(
            ctrl,
            value,
            session_id=session_id,
            wait_seconds=wait_seconds,
            legacy_sock=getattr(self, '_active_mpv_ipc_socket', None),
            legacy_proc=getattr(self, 'playback_process', None),
        )

    def _execute_live_control_on_main(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        if action == 'get_state':
            return self._assemble_live_state(self._snapshot_ui_state_on_main())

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

        if action == 'copy_file_to_clipboard':
            return self.copy_file_to_clipboard(str(params.get('file_path') or ''), show_toast=True)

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
            from .services.sources import downloader as _dl_svc
            if params.get('close_existing'):
                self.terminate_all_playback_sessions()
            raw_file_path = params.get('file_path')
            eff_file_name = params.get('file_name') or (Path(raw_file_path).name if raw_file_path else None)
            item = {
                'title': eff_file_name or 'Episódio',
                'magnet': params.get('magnet'),
                'stream_url': params.get('stream_url'),
                'file_path': str(Path(raw_file_path).expanduser()) if raw_file_path else None,
                'anime_title': params.get('anime_title'),
                'anilist_id': params.get('anime_id'),
            }
            eff_stream = params.get('stream_url') or item.get('stream_url')
            launch_info = self.play_item(
                item,
                use_current_anime=False,
                file_index=params.get('file_index'),
                file_name=eff_file_name,
                episode_number=params.get('episode_number'),
                stream_url=eff_stream,
                subtitle_sid=params.get('subtitle_sid'),
                use_local=bool(params.get('use_local', True)),
            ) or {}
            sub_rec = _dl_svc.find_custom_subtitle_record(
                magnet=item.get('magnet'),
                file_index=params.get('file_index'),
                file_name=eff_file_name,
                stream_url=eff_stream,
            )
            return {
                'playing': True,
                'session_id': launch_info.get('session_id'),
                'ipc_socket': launch_info.get('ipc_socket'),
                'active_players_count': len(self._playback_sessions_snapshot()),
                'custom_subtitle_attached': sub_rec is not None,
                'custom_subtitle_path': str(sub_rec[0]) if sub_rec else None,
                'is_overlay': bool(sub_rec and _dl_svc.is_segment_custom_subtitle(sub_rec[0])),
            }

        if action == 'player_control':
            ctrl = str(params.get('action') or 'get_status')
            target_sid = params.get('session_id')
            if ctrl in ('stop', 'stop_all'):
                return self._execute_stop_control(ctrl, target_sid)
            return self._execute_ipc_player_control(
                ctrl,
                params.get('value'),
                session_id=target_sid,
                wait_seconds=params.get('wait_seconds'),
            )

        raise ValueError(f'Ação desconhecida: {action}')

    def copy_file_to_clipboard(self, file_path: str | Path, *, show_toast: bool = True) -> dict[str, Any]:
        """Copy a local file to the GTK clipboard as Gio.File + text/uri-list (Ctrl+V ready)."""
        target = Path(file_path).expanduser()
        if not target.is_file():
            raise FileNotFoundError(f'Arquivo não encontrado: {target}')
        resolved = target.resolve()
        gfile = Gio.File.new_for_path(str(resolved))
        file_val = GObject.Value(Gio.File, gfile)
        file_provider = Gdk.ContentProvider.new_for_value(file_val)
        uri_bytes = GLib.Bytes.new(f'{gfile.get_uri()}\r\n'.encode('utf-8'))
        uri_provider = Gdk.ContentProvider.new_for_bytes('text/uri-list', uri_bytes)
        union_provider = Gdk.ContentProvider.new_union([file_provider, uri_provider])
        self.window.get_clipboard().set_content(union_provider)
        if show_toast and hasattr(self, 'show_notice'):
            self.show_notice(tr(f'Áudio copiado (Ctrl+V): {resolved.name}'))
        return {
            'copied': True,
            'method': 'gtk',
            'file_path': str(resolved),
            'file_name': resolved.name,
        }

    # Playback status banner & teardown
    def show_playback_status(self, title, status_text, process=None, session_id=None):
        self.playback_process = process
        self.current_playback_session_id = session_id
        self._playback_banner_session_id = session_id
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
        banner_sid = getattr(self, '_playback_banner_session_id', None)
        if session_id is not None and session_id != banner_sid:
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
        banner_sid = getattr(self, '_playback_banner_session_id', None)
        if session_id is not None and session_id != banner_sid:
            return False
        if getattr(self, 'playback_dismiss_timeout', 0):
            GLib.source_remove(self.playback_dismiss_timeout)
            self.playback_dismiss_timeout = 0
        self._playback_banner_session_id = None
        self.playback_spinner.stop()
        self.playback_revealer.set_reveal_child(False)
        self._loading_direct_url = None
        return False

    def _terminate_process_group(self, proc) -> None:
        self._session_manager.terminate_process_group(proc)

    def terminate_playback_session(self, session_id: int | None = None) -> dict[str, Any]:
        sess = self._get_playback_session_snapshot(session_id)
        if sess is None:
            proc = self.playback_process
            cur_sid = self.current_playback_session_id
            if proc is None:
                if session_id is None or session_id == getattr(self, '_playback_banner_session_id', None):
                    self.dismiss_playback_status()
                return {'stopped': False, 'reason': 'Nenhuma sessão de reprodução ativa.', 'remaining_players': 0}
            if cur_sid:
                self.cancelled_playback_sessions.add(cur_sid)
            self.playback_process = None
            self._loading_direct_url = None
            self._active_mpv_ipc_socket = None
            self._active_playback_info = None
            self._terminate_process_group(proc)
            self.dismiss_playback_status()
            self.show_notice('Reprodução cancelada.')
            return {'stopped': True, 'session_id': cur_sid, 'remaining_players': 0}

        target_sid = int(sess['session_id'])
        self.cancelled_playback_sessions.add(target_sid)
        self._loading_direct_url = None
        removed = self._unregister_playback_session(target_sid)
        proc = (removed or sess).get('process')
        self._terminate_process_group(proc)
        if not self._playback_sessions or target_sid == getattr(self, '_playback_banner_session_id', None):
            self.dismiss_playback_status()
        remaining = len(self._playback_sessions_snapshot())
        self.show_notice('Reprodução cancelada.')
        return {'stopped': True, 'session_id': target_sid, 'remaining_players': remaining}

    def terminate_all_playback_sessions(self) -> dict[str, Any]:
        sessions = self._playback_sessions_snapshot()
        closed_ids: list[int] = []
        for sess in sessions:
            sid = int(sess['session_id'])
            self.cancelled_playback_sessions.add(sid)
            self._unregister_playback_session(sid)
            self._terminate_process_group(sess.get('process'))
            closed_ids.append(sid)
        if not closed_ids and self.playback_process is not None:
            cur_sid = self.current_playback_session_id
            if cur_sid:
                self.cancelled_playback_sessions.add(cur_sid)
                closed_ids.append(cur_sid)
            self._terminate_process_group(self.playback_process)
        self._loading_direct_url = None
        self.playback_process = None
        self._active_mpv_ipc_socket = None
        self._active_playback_info = None
        self.dismiss_playback_status()
        if closed_ids:
            self.show_notice('Reproduções encerradas.')
        return {'stopped': bool(closed_ids), 'closed_session_ids': closed_ids, 'remaining_players': 0}

    def cancel_current_playback(self):
        target_sid = getattr(self, '_playback_banner_session_id', None)
        if target_sid is None:
            target_sid = self.current_playback_session_id
        result = self.terminate_playback_session(target_sid)
        self.dismiss_playback_status()
        return result

    # Settings dialog, language reload & integrations
    def show_settings(self):
        existing = getattr(self, 'settings_window', None)
        if existing is not None and existing.get_visible():
            existing.present()
            return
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

        close_to_tray_switch = builder.get_object('close_to_tray_switch')
        if close_to_tray_switch is not None:
            close_to_tray_switch.set_active(settings.close_to_tray())
            close_to_tray_switch.connect('notify::active', self.close_to_tray_changed)

        self.resume_playback_switch.set_active(settings.resume_playback())
        self.resume_playback_switch.connect('notify::active', self.resume_playback_changed)
        self.watched_threshold_spin.set_value(settings.watched_threshold_percent())
        self.watched_threshold_spin.connect('value-changed', self.watched_threshold_changed)

        discord_rpc_switch = builder.get_object('discord_rpc_switch')
        discord_rpc_show_paused_row = builder.get_object('discord_rpc_show_paused_row')
        discord_rpc_show_paused_switch = builder.get_object('discord_rpc_show_paused_switch')
        discord_rpc_episode_cover_row = builder.get_object('discord_rpc_episode_cover_row')
        discord_rpc_episode_cover_switch = builder.get_object('discord_rpc_episode_cover_switch')
        discord_rpc_anilist_button_row = builder.get_object('discord_rpc_anilist_button_row')
        discord_rpc_anilist_button_switch = builder.get_object('discord_rpc_anilist_button_switch')
        if discord_rpc_switch is not None:
            rpc_enabled = settings.discord_rpc_enabled()
            discord_rpc_switch.set_active(rpc_enabled)
            discord_rpc_switch.connect(
                'notify::active',
                lambda sw, *_: self.discord_rpc_changed(
                    sw,
                    discord_rpc_show_paused_row,
                    discord_rpc_episode_cover_row,
                    discord_rpc_anilist_button_row,
                ),
            )
            if discord_rpc_show_paused_row is not None:
                discord_rpc_show_paused_row.set_sensitive(rpc_enabled)
            if discord_rpc_episode_cover_row is not None:
                discord_rpc_episode_cover_row.set_sensitive(rpc_enabled)
            if discord_rpc_anilist_button_row is not None:
                discord_rpc_anilist_button_row.set_sensitive(rpc_enabled)
        if discord_rpc_show_paused_switch is not None:
            discord_rpc_show_paused_switch.set_active(settings.discord_rpc_show_paused())
            discord_rpc_show_paused_switch.connect('notify::active', self.discord_rpc_show_paused_changed)
        if discord_rpc_episode_cover_switch is not None:
            discord_rpc_episode_cover_switch.set_active(settings.discord_rpc_use_episode_cover())
            discord_rpc_episode_cover_switch.connect('notify::active', self.discord_rpc_episode_cover_changed)
        if discord_rpc_anilist_button_switch is not None:
            discord_rpc_anilist_button_switch.set_active(settings.discord_rpc_show_anilist_button())
            discord_rpc_anilist_button_switch.connect('notify::active', self.discord_rpc_anilist_button_changed)

        downloads_row = builder.get_object('downloads_dir_row')
        if downloads_row is not None:
            downloads_row.set_subtitle(str(settings.downloads_directory()))
        choose_downloads_btn = builder.get_object('choose_downloads_dir_button')
        if choose_downloads_btn is not None:
            choose_downloads_btn.connect(
                'clicked', lambda *_: self.choose_downloads_directory(window, downloads_row)
            )
        reset_downloads_btn = builder.get_object('reset_downloads_dir_button')
        if reset_downloads_btn is not None:
            reset_downloads_btn.connect(
                'clicked', lambda *_: self.reset_downloads_directory(downloads_row)
            )

        temp_row = builder.get_object('temp_dir_row')
        if temp_row is not None:
            temp_row.set_subtitle(str(settings.temporary_directory()))
        choose_temp_btn = builder.get_object('choose_temp_dir_button')
        if choose_temp_btn is not None:
            choose_temp_btn.connect(
                'clicked', lambda *_: self.choose_temporary_directory(window, temp_row)
            )
        reset_temp_btn = builder.get_object('reset_temp_dir_button')
        if reset_temp_btn is not None:
            reset_temp_btn.connect(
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
        optional_tools_row = builder.get_object('optional_tools_row')

        if optional_tools_row is not None:
            from .services.subtitles import media_probe as _mp
            has_songrec = bool(_mp.find_songrec())
            has_ffprobe = bool(_mp.find_ffprobe())
            has_ffmpeg = bool(_mp.find_ffmpeg())
            if has_songrec and has_ffprobe and has_ffmpeg:
                optional_tools_row.set_subtitle(
                    tr('SongRec, FFmpeg e FFprobe detectados no sistema — identificação automática de músicas e streams pronta.')
                )
            elif not has_songrec:
                optional_tools_row.set_subtitle(
                    tr('SongRec não encontrado — instale o `songrec` no sistema para identificar automaticamente músicas de OP/ED e melhorar a experiência com IA.')
                )
            else:
                optional_tools_row.set_subtitle(
                    tr('SongRec detectado; instale também ffmpeg/ffprobe completos no sistema para inspecionar e extrair streams HTTP/torrent.')
                )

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

        self.install_modal_shortcuts(window)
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
        # Rebuild the main window in place so newly translated Blueprint templates take effect.
        self._reloading_window = True
        try:
            self.window.close()
            self.window = None  # type: ignore[assignment]
            self.do_activate()
        finally:
            self._reloading_window = False

        def restore_page():
            if current_anime:
                self.open_anime(current_anime)
            elif active_page == 'popular':
                self.show_popular()
            elif active_page == 'my-list':
                self.show_my_list()
            elif active_page == 'history':
                self.show_history()
            return False

        GLib.idle_add(restore_page)

    def close_to_tray_changed(self, switch, *_args):
        try:
            settings.set_close_to_tray(switch.get_active())
        except OSError as error:
            self.show_notice(tr(f'Não foi possível salvar a configuração da bandeja: {error}'))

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

    def discord_rpc_changed(
        self,
        switch,
        show_paused_row=None,
        episode_cover_row=None,
        anilist_button_row=None,
        *_args,
    ):
        enabled = bool(switch.get_active())
        try:
            settings.set_discord_rpc_enabled(enabled)
        except OSError as error:
            self.show_notice(tr(f'Não foi possível salvar a configuração do Discord Rich Presence: {error}'))
            return
        if show_paused_row is not None:
            show_paused_row.set_sensitive(enabled)
        if episode_cover_row is not None:
            episode_cover_row.set_sensitive(enabled)
        if anilist_button_row is not None:
            anilist_button_row.set_sensitive(enabled)
        controller = getattr(self, '_discord_presence', None)
        if controller is not None:
            controller.set_enabled(enabled)

    def discord_rpc_show_paused_changed(self, switch, *_args):
        show_paused = bool(switch.get_active())
        try:
            settings.set_discord_rpc_show_paused(show_paused)
        except OSError as error:
            self.show_notice(tr(f'Não foi possível salvar a configuração do Discord Rich Presence: {error}'))
            return
        controller = getattr(self, '_discord_presence', None)
        if controller is not None:
            controller.set_show_when_paused(show_paused)

    def discord_rpc_episode_cover_changed(self, switch, *_args):
        use_episode_cover = bool(switch.get_active())
        try:
            settings.set_discord_rpc_use_episode_cover(use_episode_cover)
        except OSError as error:
            self.show_notice(tr(f'Não foi possível salvar a configuração do Discord Rich Presence: {error}'))
            return
        controller = getattr(self, '_discord_presence', None)
        if controller is not None:
            controller.set_use_episode_cover(use_episode_cover)

    def discord_rpc_anilist_button_changed(self, switch, *_args):
        show_button = bool(switch.get_active())
        try:
            settings.set_discord_rpc_show_anilist_button(show_button)
        except OSError as error:
            self.show_notice(tr(f'Não foi possível salvar a configuração do Discord Rich Presence: {error}'))
            return
        controller = getattr(self, '_discord_presence', None)
        if controller is not None:
            controller.set_show_anilist_button(show_button)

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

    # Directory pickers & sidebar navigation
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

    def _setup_category_dropdown(self) -> None:
        """Install an ellipsizing button factory and full-text popover factory on category."""
        button_factory = Gtk.SignalListItemFactory()

        def on_setup_button(_factory: Gtk.SignalListItemFactory, list_item: Gtk.ListItem) -> None:
            label = Gtk.Label(
                xalign=0.0,
                hexpand=True,
                ellipsize=Pango.EllipsizeMode.END,
                single_line_mode=True,
                width_chars=1,
            )
            list_item.set_child(label)

        def on_bind_string(_factory: Gtk.SignalListItemFactory, list_item: Gtk.ListItem) -> None:
            label = list_item.get_child()
            item = list_item.get_item()
            if isinstance(label, Gtk.Label) and item is not None:
                label.set_label(item.get_string())

        button_factory.connect('setup', on_setup_button)
        button_factory.connect('bind', on_bind_string)

        list_factory = Gtk.SignalListItemFactory()

        def on_setup_row(_factory: Gtk.SignalListItemFactory, list_item: Gtk.ListItem) -> None:
            label = Gtk.Label(
                xalign=0.0,
                hexpand=True,
                margin_top=4,
                margin_bottom=4,
                margin_start=4,
                margin_end=4,
            )
            list_item.set_child(label)

        list_factory.connect('setup', on_setup_row)
        list_factory.connect('bind', on_bind_string)

        self.category.set_factory(button_factory)
        self.category.set_list_factory(list_factory)
        self._sync_category_tooltip()

    def _sync_category_tooltip(self) -> None:
        """Keep the category dropdown tooltip synced with the active label."""
        item = self.category.get_selected_item()
        text = item.get_string() if item is not None else ''
        self.category.set_tooltip_text(text or tr('A categoria dos torrents'))

    def _on_category_selected(self, *_args: object) -> None:
        self._sync_category_tooltip()
        self.category_changed(*_args)

    def _sync_active_nav_button(self, page_name: str | None = None) -> None:
        """Highlight the sidebar navigation pill matching the active stack page."""
        active = page_name or self.stack.get_visible_child_name() or 'catalog'
        if active == 'anime':
            active = getattr(self, '_anime_origin_page', 'catalog') or 'catalog'
        nav_map = (
            ('catalog', getattr(self, 'nav_catalog_button', None)),
            ('popular', getattr(self, 'nav_popular_button', None)),
            ('my-list', getattr(self, 'nav_my_list_button', None)),
            ('history', getattr(self, 'nav_history_button', None)),
        )
        for name, button in nav_map:
            if button is None:
                continue
            if name == active:
                button.add_css_class('active')
            else:
                button.remove_css_class('active')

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
        # Ease out cubic over 220ms using ~60fps GLib timeouts.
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


# Entry point (GUI or headless MCP server)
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
    try:
        status = app.run([argv[0]])
    except KeyboardInterrupt:
        return 130
    if app.smoke_error:
        print(f'Bundled GTK icon smoke test failed: {app.smoke_error}', file=sys.stderr)
        return 1
    return status
