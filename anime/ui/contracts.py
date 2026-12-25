"""Static typing contracts for the composed AnimeApp and UI mixins."""

from __future__ import annotations

import subprocess
from concurrent.futures import Future
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterable, Protocol, Sequence

if TYPE_CHECKING:
    from gi.repository import Adw, Gtk

    from ..services import mal_callback


class AnimeAppProtocol(Protocol):
    """Structural contract satisfied by ``AnimeApp`` across all UI mixins."""

    # Core application state (AnimeApp.__init__ / do_activate)
    smoke: bool
    smoke_error: str | None
    results: list[dict[str, Any]]
    current_anime: dict[str, Any] | None
    busy: bool
    catalog_query: str
    catalog_page: int
    catalog_has_next: bool
    search_mode: str
    active_query: str
    playback_session_counter: int
    current_playback_session_id: int | None
    cancelled_playback_sessions: set[int]
    _loading_direct_url: str | None
    _active_mpv_ipc_socket: str | None
    _active_playback_info: dict[str, Any] | None
    _playback_sessions: dict[int, dict[str, Any]]
    playback_process: subprocess.Popen[str] | None
    playback_dismiss_timeout: int
    notification_timeout: int
    sidebar_position: int
    sidebar_animating: bool
    sidebar_animation_source: int
    settings_window: Adw.PreferencesWindow | None
    shortcuts_window: Adw.PreferencesWindow | None
    folder_chooser: Gtk.FileChooserNative | None
    _anime_origin_page: str

    # Main window widgets
    window: Adw.ApplicationWindow
    query: Gtk.SearchEntry
    sidebar_revealer: Gtk.Revealer
    sidebar_toggle: Gtk.ToggleButton
    nav_catalog_button: Gtk.Button
    nav_popular_button: Gtk.Button
    nav_my_list_button: Gtk.Button
    nav_history_button: Gtk.Button
    nav_learn_button: Gtk.Button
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

    # Settings widgets
    language_dropdown: Gtk.DropDown
    resume_playback_switch: Gtk.Switch
    watched_threshold_spin: Gtk.SpinButton
    lastfm_api_key_entry: Gtk.Entry
    lastfm_api_secret_entry: Gtk.PasswordEntry
    lastfm_enabled_switch: Gtk.Switch
    lastfm_status: Gtk.Label
    lastfm_connect_button: Gtk.Button
    lastfm_finish_button: Gtk.Button

    # CatalogUI widgets
    catalog_heading: Gtk.Label
    catalog_grid: Gtk.FlowBox
    more_revealer: Gtk.Revealer
    more_stack: Gtk.Stack
    more_button: Gtk.Button
    more_loading: Gtk.Box
    more_spinner: Gtk.DrawingArea
    catalog_scrolled: Gtk.ScrolledWindow

    # DetailUI widgets and state
    anime_tabs: Adw.ViewStack
    anime_switcher: Adw.ViewSwitcher
    anime_paned: Gtk.Paned
    anime_ep_scroll: Gtk.ScrolledWindow
    anime_poster: Gtk.Picture
    anime_info: Gtk.Box
    overview_title: Gtk.Label
    anime_metadata: Gtk.Label
    anime_genres: Gtk.Label
    my_list_button: Gtk.Button
    anime_mal_status: Gtk.Label
    mal_track_button: Gtk.Button
    mal_edit_button: Gtk.Button
    anime_summary: Gtk.Label
    episode_tab_stack: Gtk.Stack
    episode_count_label: Gtk.Label
    episode_search: Gtk.SearchEntry
    episode_list: Gtk.ListBox
    episode_scroll: Gtk.ScrolledWindow
    episode_content: Gtk.Stack
    batch_view: Gtk.Stack
    batch_search_info_button: Gtk.MenuButton
    batch_search_trace: Gtk.Label
    batch_search_query: Gtk.Entry
    batch_search_extra: Gtk.Entry
    batch_search_loading_revealer: Gtk.Revealer
    batch_search_spinner: Gtk.Spinner
    batch_search_loading_label: Gtk.Label
    batch_search_loading_detail: Gtk.Label
    batch_search_cancel_button: Gtk.Button
    batch_empty_status: Adw.StatusPage
    batch_list: Gtk.ListBox
    batch_scroll: Gtk.ScrolledWindow
    batch_loading_back_button: Gtk.Button
    batch_loading_heading: Gtk.Label
    batch_loading_source_badge: Gtk.Label
    batch_loading_icon_stack: Gtk.Stack
    batch_loading_spinner: Gtk.DrawingArea
    batch_loading_title: Gtk.Label
    batch_loading_status: Gtk.Label
    batch_loading_progress: Gtk.ProgressBar
    batch_loading_elapsed: Gtk.Label
    batch_loading_retry_button: Gtk.Button
    batch_loading_cancel_button: Gtk.Button
    batch_episode_heading: Gtk.Label
    batch_episode_count: Gtk.Label
    batch_episode_search: Gtk.SearchEntry
    batch_episode_list: Gtk.ListBox
    batch_episode_scroll: Gtk.ScrolledWindow

    episode_count: int
    current_episode_titles: dict[int, str]
    current_episode_covers: dict[int, str]
    current_episode_dates: dict[int, str]
    episode_filter_query: str
    episode_filtered_numbers: Sequence[int]
    episode_rendered_count: int
    episode_rows: list[tuple[int, Adw.ActionRow]]
    episode_watched_badges: dict[int, Gtk.Image]
    episode_cover_widgets: dict[int, tuple[Any, ...]]
    episode_resume_bars: dict[int, Any]
    watched_episodes: set[int]
    _scroll_loader_pending: set[int]
    _updating_batch_query: bool
    _batch_link_source: int
    _last_auto_batch_url: str
    batch_search_performed: bool
    batch_episode_files: list[tuple[int, str, dict[str, Any]]]
    batch_episode_meta: dict[int, Any]
    batch_episode_arcs: dict[int, str]
    batch_has_multiple_seasons: bool
    batch_target_season: int | None
    batch_has_multiple_arcs: bool
    batch_target_arc: str | None
    batch_filtered_files: list[tuple[int, str, dict[str, Any]]]
    batch_episode_filter_query: str
    batch_files_rendered: int
    batch_episode_rows: list[tuple[int, str, Adw.ActionRow, dict[str, Any]]]

    # ResultsUI widgets and state
    results_heading: Gtk.Label
    search_info_button: Gtk.MenuButton
    search_trace: Gtk.Label
    release_query: Gtk.Entry
    extra_pattern_revealer: Gtk.Revealer
    extra_pattern: Gtk.Entry
    extra_pattern_button: Gtk.Button
    results_count: Gtk.Label
    release_list: Gtk.ListBox

    release_search_request: int
    active_search_query: str
    active_episode: int | None
    batch_results: list[dict[str, Any]]
    batch_rows_rendered: int
    selected_batch: dict[str, Any] | None
    batch_load_request: int
    batch_watched_badges: dict[int, list[Gtk.Image]]
    batch_episode_cover_widgets: dict[int, tuple[Any, ...]]
    batch_episode_resume_bars: dict[int, Any]
    batch_download_buttons: dict[int, Gtk.Button]
    release_download_buttons: list[tuple[dict[str, Any], Gtk.Button]]
    active_downloads: dict[str, dict[str, Any]]
    download_revealer: Gtk.Revealer
    download_title_label: Gtk.Label
    download_status_label: Gtk.Label
    download_cancel_button: Gtk.Button
    episode_options_window: Any

    # HistoryUI widgets
    history_count: Gtk.Label
    history_list: Gtk.ListBox
    history_scroll: Gtk.ScrolledWindow

    # LibraryUI widgets
    my_list_count: Gtk.Label
    my_list_grid_button: Gtk.ToggleButton
    my_list_list_button: Gtk.ToggleButton
    my_list_toolbar: Gtk.Box
    my_list_search: Gtk.SearchEntry
    my_list_status_filter: Gtk.DropDown
    my_list_sort: Gtk.DropDown
    my_list_content_stack: Gtk.Stack
    my_list_grid_scrolled: Gtk.ScrolledWindow
    my_list_grid: Gtk.FlowBox
    my_list_list_scrolled: Gtk.ScrolledWindow
    my_list_rows: Gtk.ListBox
    my_list_clear_filters_button: Gtk.Button

    # MalUI widgets and state
    mal_client_entry: Gtk.Entry
    mal_secret_entry: Gtk.PasswordEntry
    mal_redirect_entry: Gtk.Entry
    mal_status: Gtk.Label
    mal_auth_button: Gtk.Button
    mal_callback_entry: Gtk.Entry
    _mal_authorization: tuple[str, str, str, str, str] | None
    _mal_listener: mal_callback.CallbackListener | None
    _mal_exchange_pending: bool
    _mal_status_generation: int

    # CommonUI methods
    @staticmethod
    def set_pointer_cursor(*widgets: Gtk.Widget) -> None: ...
    def show_notice(self, message: str) -> None: ...
    def dismiss_notification(self) -> bool: ...
    @staticmethod
    def clear_list(widget: Any) -> None: ...
    @staticmethod
    def _install_smooth_scroll(scrolled: Gtk.ScrolledWindow) -> None: ...
    @staticmethod
    def cached_episode_cover(cache_key: Any, number: int, url: str) -> Path: ...
    @staticmethod
    def format_episode_airdate(iso_date: str) -> str: ...
    @staticmethod
    def resume_progress_fraction(resume_info: dict[str, Any] | None) -> float: ...
    @staticmethod
    def _sync_episode_cover_chrome(
        cover_frame: Gtk.Widget,
        *,
        number_badge: Gtk.Widget | None = None,
        cover_watched_badge: Gtk.Widget | None = None,
        cover_watched_bar: Gtk.Widget | None = None,
        cover_resume_bar: Gtk.Widget | None = None,
        suffix_watched_badge: Gtk.Widget | None = None,
        is_watched: bool = False,
        resume_fraction: float = 0.0,
    ) -> None: ...
    def _load_episode_cover(
        self,
        cover_frame: Gtk.Widget,
        cover_picture: Gtk.Picture,
        number: int,
        *,
        number_badge: Gtk.Widget | None = None,
        cover_watched_badge: Gtk.Widget | None = None,
        cover_watched_bar: Gtk.Widget | None = None,
        cover_resume_bar: Gtk.Widget | None = None,
        suffix_watched_badge: Gtk.Widget | None = None,
        is_watched: bool = False,
        resume_fraction: float = 0.0,
    ) -> None: ...
    def _set_episode_cover(
        self,
        cover_frame: Gtk.Widget,
        cover_picture: Gtk.Picture,
        future: Future[Path],
        media_id: Any,
        number_badge: Gtk.Widget | None = None,
        cover_watched_badge: Gtk.Widget | None = None,
        cover_watched_bar: Gtk.Widget | None = None,
        suffix_watched_badge: Gtk.Widget | None = None,
        episode_number: int | None = None,
        cover_resume_bar: Gtk.Widget | None = None,
        resume_fraction: float = 0.0,
    ) -> bool: ...

    # AnimeApp playback status methods
    def show_playback_status(
        self,
        title: str,
        status_text: str,
        process: subprocess.Popen[str] | None = None,
        session_id: int | None = None,
    ) -> None: ...
    def update_playback_status(
        self,
        status_text: str,
        is_playing: bool = False,
        session_id: int | None = None,
    ) -> bool: ...
    def dismiss_playback_status(self, session_id: int | None = None) -> bool: ...

    # CatalogUI methods
    def catalog_search_changed(self, *_args: object) -> None: ...
    def show_catalog(self) -> None: ...
    def build_catalog_page(self) -> Gtk.Widget: ...
    def search_catalog(self) -> None: ...
    def load_catalog(self, reset: bool = False) -> None: ...
    def load_more(self) -> None: ...
    def finish_catalog(
        self,
        rows: list[dict[str, Any]],
        info: dict[str, Any],
        error: Exception | None,
        query: str,
        page: int,
        reset: bool,
        request_id: int | None = None,
    ) -> bool: ...
    def add_media_card(self, media: dict[str, Any]) -> None: ...
    @staticmethod
    def cached_cover(media_id: Any, url: str) -> Path: ...
    @staticmethod
    def set_cover(
        picture: Gtk.Picture,
        placeholder: Gtk.Widget,
        future: Future[Any],
    ) -> bool: ...

    # DetailUI methods
    def build_anime_page(self) -> Gtk.Widget: ...
    def open_anime(self, media: dict[str, Any], *, origin: str | None = None) -> None: ...
    def navigate_back_from_anime(self) -> None: ...
    def fetch_episode_titles(self, media: dict[str, Any]) -> None: ...
    def finish_episode_titles(
        self,
        media_id: Any,
        titles: dict[int, str],
        mal_id: int | None = None,
        covers: dict[int, str] | None = None,
    ) -> bool: ...
    def episode_row_title(self, number: int) -> str: ...
    def _episode_resume_info(self, number: int) -> dict[str, Any] | None: ...
    def _episode_resume_fraction(self, number: int) -> float: ...
    def _episode_tab_title_and_subtitle(self, number: int) -> tuple[str, str]: ...
    def _batch_episode_resume_info(self, number: int, file: dict[str, Any]) -> dict[str, Any] | None: ...
    def _batch_episode_resume_fraction(self, number: int, file: dict[str, Any]) -> float: ...
    def _batch_episode_row_subtitle(self, number: int, file: dict[str, Any]) -> str: ...
    @staticmethod
    def anime_meta_text(media: dict[str, Any], count: int) -> str: ...
    @staticmethod
    def plain_description(description: str) -> str: ...
    def load_anime_poster(self, media: dict[str, Any]) -> None: ...
    def set_anime_poster(self, future: Future[Path], media_id: Any) -> bool: ...
    def populate_episodes(self, count: int) -> None: ...
    def _connect_scroll_loader(
        self,
        scroller: Gtk.ScrolledWindow,
        loader: Callable[[], object],
    ) -> None: ...
    def _queue_scroll_loader(
        self,
        scroller: Gtk.ScrolledWindow,
        loader: Callable[[], object],
        key: int,
    ) -> None: ...
    @staticmethod
    def _is_near_scroll_end(scroller: Gtk.ScrolledWindow) -> bool: ...
    def _run_scroll_loader(
        self,
        scroller: Gtk.ScrolledWindow,
        loader: Callable[[], object],
        key: int,
    ) -> bool: ...
    def load_more_episodes(self) -> bool: ...
    def add_episode_context_menu(
        self,
        row: Adw.ActionRow,
        number: int,
        above_numbers: Callable[[], Iterable[int]],
        file: dict[str, Any] | None = None,
    ) -> None: ...
    def _show_episode_context_menu_at_row(self, row: Any) -> bool: ...
    def _toggle_episode_watched(self, number: int) -> None: ...
    def _show_episode_context_menu(
        self,
        gesture: Gtk.GestureClick,
        _presses: int,
        x: float,
        y: float,
        row: Adw.ActionRow,
        number: int,
        above_numbers: Callable[[], Iterable[int]],
        file: dict[str, Any] | None = None,
    ) -> None: ...
    def _clear_episode_resume_position(
        self,
        _button: Gtk.Button,
        popover: Gtk.Popover,
        number: int,
        file: dict[str, Any] | None = None,
    ) -> None: ...
    @staticmethod
    def _format_resume_badge(resume_info: dict[str, Any] | None) -> str: ...
    def _change_episode_progress(
        self,
        _button: Gtk.Button,
        popover: Gtk.Popover,
        numbers: list[int],
        watched: bool,
    ) -> None: ...
    def refresh_watched_episodes(self) -> None: ...
    def filter_episodes(self, *_args: object) -> None: ...
    def anime_view_changed(self, *_args: object) -> None: ...
    def search_episode(self, number: int) -> None: ...
    def toggle_batch_pattern(self) -> None: ...
    def _set_batch_query_text(self, text: str) -> None: ...
    def _cancel_batch_link_timer(self) -> None: ...
    @staticmethod
    def _parse_batch_link(text: str) -> str | None: ...
    def batch_query_changed(self, *_args: object) -> None: ...
    def _trigger_pasted_batch_link(self, expected_url: str) -> bool: ...
    def search_batches(self, edited: bool = False) -> None: ...
    def search_edited_batches(self) -> None: ...
    def show_anime(self) -> None: ...
    def _draw_batch_spinner(self, area: Gtk.DrawingArea, cr: Any, width: int, height: int) -> None: ...
    def _on_batch_spinner_tick(self, widget: Gtk.Widget, frame_clock: Any) -> int: ...
    def _start_batch_spinner(self) -> None: ...
    def _stop_batch_spinner(self) -> None: ...
    def update_batch_search_trace(self, text: str) -> None: ...

    # ResultsUI methods
    def build_results_page(self) -> Gtk.Widget: ...
    def update_search_trace(self, text: str) -> None: ...
    def toggle_extra_pattern(self) -> None: ...
    def search_edited_releases(self) -> None: ...
    def clear_release_rows(self) -> None: ...
    def clear_batch_rows(self) -> None: ...
    def _start_batch_search_loading(self, label_text: str) -> None: ...
    def _tick_batch_search_loading(self) -> bool: ...
    def _stop_batch_search_loading(self) -> None: ...
    def cancel_batch_search(self) -> None: ...
    def _stop_batch_loading_timers(self) -> None: ...
    def _terminate_batch_load_process(self) -> None: ...
    def _cancel_active_batch_operations(self) -> None: ...
    def show_saved_batches(self) -> None: ...
    def search_releases(
        self,
        query: str,
        mode: str = 'episode',
        episode: int | None = None,
        edited: bool = False,
    ) -> None: ...
    def default_query_sets(self, mode: str, episode: int | None) -> list[list[str]]: ...
    def is_results_active(self) -> bool: ...
    def category_changed(self, *_args: object) -> None: ...
    def finish_batches(
        self,
        rows: list[dict[str, Any]],
        error: Exception | None,
        query: str = '',
        searched: list[str] | None = None,
        request_id: int | None = None,
    ) -> bool: ...
    def sort_batches_by_favorite(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]: ...
    def render_batch_rows(self) -> None: ...
    def load_more_batch_rows(self) -> bool: ...
    def toggle_batch_favorite(self, item: dict[str, Any]) -> None: ...
    def finish_releases(
        self,
        rows: list[dict[str, Any]],
        error: Exception | None,
        query: str = '',
        searched: list[str] | None = None,
        request_id: int | None = None,
    ) -> bool: ...
    def play_selected(self) -> None: ...
    def load_batch_episodes(self, item: dict[str, Any]) -> None: ...
    def _start_batch_episode_loading(self, item: dict[str, Any], is_archive: bool) -> Any: ...
    def _tick_batch_episode_loading(self) -> bool: ...
    def _update_batch_loading_status(self, message: str, request_id: int) -> bool: ...
    def cancel_batch_episode_load(self) -> None: ...
    def retry_batch_episode_load(self) -> None: ...
    def finish_batch_episodes(
        self,
        files: list[dict[str, Any]],
        error: Exception | None,
        item: dict[str, Any],
        request_id: int | None = None,
    ) -> bool: ...
    def filter_batch_episodes(self, *_args: object) -> None: ...
    def load_more_batch_episodes(self) -> bool: ...
    @staticmethod
    def _batch_arc_folder(filename: str) -> str: ...
    @staticmethod
    def _groups_overlap(group_episodes: dict[Any, set[int]]) -> bool: ...
    @staticmethod
    def _normalize_title_tokens(text: str) -> str: ...
    def _resolve_batch_target_arc(self, folders: list[str]) -> str | None: ...
    def _resolve_batch_target_season(self, distinct_seasons: set[int]) -> int | None: ...
    def _batch_file_info(self, file: dict[str, Any]) -> Any: ...
    def _batch_file_tracks_progress(self, file: dict[str, Any]) -> bool: ...
    def _batch_episode_row_title(self, number: int, file: dict[str, Any]) -> str: ...
    def batch_episodes_above(self, selected: dict[str, Any]) -> list[int]: ...
    def _batch_file_action_kwargs(self, file: dict[str, Any]) -> dict[str, Any]: ...
    def open_batch_episode_options(self, file: dict[str, Any]) -> None: ...
    def trigger_batch_episode_download(self, file: dict[str, Any]) -> None: ...
    def play_batch_episode(self, file: dict[str, Any]) -> None: ...
    @staticmethod
    def _child_environment() -> dict[str, str]: ...
    def _episode_download_hash(
        self,
        item: dict[str, Any],
        *,
        file_index: int | None = None,
        file_name: str | None = None,
        stream_url: str | None = None,
    ) -> str: ...
    def find_downloaded_episode(
        self,
        item: dict[str, Any],
        *,
        file_index: int | None = None,
        file_name: str | None = None,
        stream_url: str | None = None,
    ) -> Path | None: ...
    def cancel_active_download(self, dl_hash: str | None = None) -> None: ...
    def refresh_download_indicators(self) -> bool: ...
    def _sync_download_button_widget(
        self,
        button: Gtk.Button | None,
        item: dict[str, Any],
        *,
        file_index: int | None = None,
        file_name: str | None = None,
        stream_url: str | None = None,
    ) -> None: ...
    def trigger_row_download(
        self,
        item: dict[str, Any],
        *,
        file_index: int | None = None,
        file_name: str | None = None,
        episode_number: int | None = None,
        stream_url: str | None = None,
        track_progress: bool = True,
    ) -> None: ...
    def start_episode_download(
        self,
        item: dict[str, Any],
        *,
        use_current_anime: bool = True,
        file_index: int | None = None,
        file_name: str | None = None,
        episode_number: int | None = None,
        stream_url: str | None = None,
        track_progress: bool = True,
    ) -> str | None: ...
    def open_episode_options(
        self,
        item: dict[str, Any],
        *,
        use_current_anime: bool = True,
        file_index: int | None = None,
        file_name: str | None = None,
        episode_number: int | None = None,
        stream_url: str | None = None,
        track_progress: bool = True,
    ) -> None: ...
    def play_item(
        self,
        item: dict[str, Any],
        use_current_anime: bool = True,
        file_index: int | None = None,
        file_name: str | None = None,
        episode_number: int | None = None,
        stream_url: str | None = None,
        track_progress: bool = True,
        subtitle_sid: int | None = None,
        subtitle_file: str | Path | None = None,
        use_local: bool = True,
    ) -> dict[str, Any] | None: ...
    def _register_playback_session(self, session_id: int, entry: dict[str, Any]) -> None: ...
    def _update_playback_session(self, session_id: int | None, **fields: Any) -> None: ...
    def _unregister_playback_session(self, session_id: int | None) -> dict[str, Any] | None: ...
    def scrobble_episode_themes(
        self,
        anime_id: Any,
        episode_number: int | None,
        anime_title: str,
        credentials: dict[str, Any],
        timestamp: int,
    ) -> None: ...
    @staticmethod
    def _effective_progress_percent(pos: float, dur: float, pct: float) -> float: ...
    def _complete_episode_watch(
        self,
        item: dict[str, Any],
        anime: dict[str, Any] | None,
        anime_id: Any,
        episode_number: int | None,
    ) -> bool: ...
    def _refresh_playback_progress_ui(self) -> bool: ...
    def _handle_playback_progress_sample(
        self,
        progress_context: dict[str, Any] | None,
        progress_state: dict[str, Any],
        *,
        final: bool = False,
    ) -> None: ...
    def monitor_playback(
        self,
        process: subprocess.Popen[str],
        title: str,
        playback_directory: Path | None = None,
        session_id: int | None = None,
        direct_stream: bool = False,
        ipc_socket_path: str | None = None,
        progress_context: dict[str, Any] | None = None,
        *,
        overlay_sub_file: str | None = None,
    ) -> None: ...
    def open_page(self) -> None: ...

    # HistoryUI methods
    def build_history_page(self) -> Gtk.Widget: ...
    def show_history(self) -> None: ...
    def refresh_history_page(self) -> None: ...
    @staticmethod
    def history_timestamp(value: str) -> str: ...
    def play_history_item(self, item: dict[str, Any]) -> None: ...
    def remove_history_item(self, item: dict[str, Any]) -> None: ...
    def clear_history(self) -> None: ...

    # LibraryUI methods
    def build_my_list_page(self) -> Gtk.Widget: ...
    def _on_my_list_view_toggled(self, button: Gtk.ToggleButton, mode: str) -> None: ...
    def clear_my_list_filters(self) -> None: ...
    def active_my_list_container(self) -> Gtk.FlowBox | Gtk.ListBox | None: ...
    def show_my_list(self) -> None: ...
    def refresh_my_list(self) -> None: ...
    def _append_library_grid_card(self, item: dict[str, Any]) -> None: ...
    def _append_library_list_row(self, item: dict[str, Any]) -> None: ...
    def _load_library_cover(
        self,
        media: dict[str, Any],
        picture: Gtk.Picture,
        cover_stack: Gtk.Stack | None = None,
    ) -> None: ...
    @staticmethod
    def set_library_cover(
        picture: Gtk.Picture,
        future: Future[Path],
        cover_stack: Gtk.Stack | None = None,
    ) -> bool: ...
    def toggle_current_anime_in_list(self) -> None: ...
    def update_my_list_button(self, is_saved: bool | None = None) -> None: ...
    def remove_from_my_list(self, media: dict[str, Any]) -> None: ...

    # MalUI methods
    def build_mal_settings(self) -> Adw.PreferencesGroup: ...
    @staticmethod
    def mal_status_text() -> str: ...
    def start_mal_authorization(self, *_args: object) -> None: ...
    def finish_mal_authorization(self, *_args: object) -> None: ...
    def _stop_mal_listener(self) -> None: ...
    def cancel_mal_authorization(self, *_args: object) -> bool: ...
    def _mal_received_code(
        self,
        pending: tuple[str, str, str, str, str],
        code: str,
    ) -> bool: ...
    def _finish_mal_connection(
        self,
        pending: tuple[str, str, str, str, str],
        tokens: dict[str, Any] | None,
        username: str,
        error: str | None,
    ) -> bool: ...
    def disconnect_mal(self, *_args: object) -> None: ...
    def queue_mal_sync(
        self,
        media: dict[str, Any] | None,
        push_through: int | None = None,
    ) -> None: ...
    def toggle_mal_tracking(self, *_args: object) -> None: ...
    def open_mal_editor(self, *_args: object) -> None: ...
    def _show_mal_editor(
        self,
        media: dict[str, Any],
        mal_id: int | None,
        status: dict[str, Any] | None,
        error: bool,
    ) -> bool: ...
    def _mal_sync_finished(
        self,
        anime_id: Any,
        generation: int,
        username: str,
        status: dict[str, Any] | None,
        error: bool | None,
    ) -> bool: ...
    @staticmethod
    def format_mal_anime_status(status: dict[str, Any] | None) -> str: ...

    # PopularMixin methods
    def build_popular_page(self) -> Gtk.Widget: ...
    def show_popular(self) -> None: ...
    def refresh_popular(self, force: bool = True) -> None: ...

    # LearnJapaneseUI methods & widgets
    learn_page: Gtk.Box
    learn_stack: Adw.ViewStack
    learn_prompt_card: Gtk.Box
    learn_scene_picture: Gtk.Picture
    learn_play_scene_button: Gtk.Button
    learn_feedback_revealer: Gtk.Revealer
    def build_learn_page(self) -> Gtk.Box: ...
    def show_learn(self) -> None: ...
    def set_learning_enabled(self, enabled: bool) -> None: ...
    def refresh_learn_view(self) -> None: ...
    def bind_learn_settings(self, builder: Any) -> None: ...

    # ShortcutsUI methods
    def setup_shortcuts(self) -> None: ...
    def install_main_window_key_controller(self) -> None: ...
    def install_modal_shortcuts(
        self,
        modal_window: Gtk.Window,
        *,
        on_close: Callable[[], None] | None = None,
        on_primary: Callable[[], None] | None = None,
        on_save: Callable[[], None] | None = None,
        extra_handler: Callable[[int, Any], bool] | None = None,
    ) -> None: ...
    def handle_main_window_key(self, keyval: int, mods: Any = None) -> bool: ...
    def toggle_sidebar_via_shortcut(self) -> None: ...
    def focus_global_search(self) -> None: ...
    def focus_page_search(self) -> None: ...
    def cycle_active_tab(self, delta: int) -> None: ...
    def navigate_back(self) -> bool: ...
    def refresh_current_view(self) -> None: ...
    def show_shortcuts_window(self) -> None: ...
