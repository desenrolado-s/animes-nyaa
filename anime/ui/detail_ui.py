"""Anime overview, searchable episode list and batch navigation."""

from __future__ import annotations

import threading
from concurrent.futures import Future
from html import unescape
from html.parser import HTMLParser
from typing import TYPE_CHECKING, Any, Sequence

import gi

gi.require_version('Gdk', '4.0')
gi.require_version('Gtk', '4.0')
from gi.repository import Gdk, GLib, Gtk

from ..services.mal import mal_sync
from ..services.metadata import anilist, episode_titles
from ..services.sources import archive, item_get, nyaa
from ..storage import library, settings, watch_progress
from .common import IMAGE_POOL, draw_vector_spinner
from .i18n import tr
from .loader import bind_widgets, load_ui

if TYPE_CHECKING:
    from gi.repository import Adw

    from .contracts import AnimeAppProtocol


EPISODE_RENDER_BATCH_SIZE = 40


class _PlainText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        if data.strip():
            self.parts.append(data.strip())


class DetailUI:
    if TYPE_CHECKING:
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
        watched_episodes: set[int]
        _scroll_loader_pending: set[int]
        _updating_batch_query: bool
        _batch_link_source: int
        _last_auto_batch_url: str
        batch_search_performed: bool
        batch_episode_files: list[tuple[int, str, dict[str, Any]]]
        batch_filtered_files: list[tuple[int, str, dict[str, Any]]]
        batch_episode_filter_query: str
        batch_files_rendered: int
        batch_episode_rows: list[tuple[int, str, Adw.ActionRow, dict[str, Any]]]

    # Anime page lifecycle & metadata fetching
    def build_anime_page(self: AnimeAppProtocol):
        builder = load_ui('anime_page')
        bind_widgets(
            self,
            builder,
            'anime_tabs',
            'anime_switcher',
            'anime_paned',
            'anime_ep_scroll',
            'anime_poster',
            'anime_info',
            'overview_title',
            'anime_metadata',
            'anime_genres',
            'my_list_button',
            'anime_mal_status',
            'mal_track_button',
            'mal_edit_button',
            'anime_summary',
            'episode_tab_stack',
            'episode_count_label',
            'episode_search',
            'episode_list',
            'episode_scroll',
            'episode_content',
            'batch_view',
            'batch_search_info_button',
            'batch_search_trace',
            'batch_search_query',
            'batch_search_extra',
            'batch_search_loading_revealer',
            'batch_search_spinner',
            'batch_search_loading_label',
            'batch_search_loading_detail',
            'batch_search_cancel_button',
            'batch_empty_status',
            'batch_list',
            'batch_scroll',
            'batch_loading_back_button',
            'batch_loading_heading',
            'batch_loading_source_badge',
            'batch_loading_icon_stack',
            'batch_loading_spinner',
            'batch_loading_title',
            'batch_loading_status',
            'batch_loading_progress',
            'batch_loading_elapsed',
            'batch_loading_retry_button',
            'batch_loading_cancel_button',
            'batch_episode_heading',
            'batch_episode_count',
            'batch_description_button',
            'batch_episode_search',
            'batch_episode_list',
            'batch_episode_scroll',
        )

        self.episode_tab_stack.add_named(self.build_results_page(), 'results')

        batch_desc_btn = getattr(self, 'batch_description_button', None)
        if batch_desc_btn is not None:
            batch_desc_btn.connect(
                'clicked',
                lambda *_: self.open_torrent_description(getattr(self, 'selected_batch', None)),
            )
            self.set_pointer_cursor(batch_desc_btn)

        back_to_catalog = builder.get_object('back_to_catalog_button')
        back_to_catalog.connect('clicked', lambda *_: self.navigate_back())
        self.anime_tabs.connect('notify::visible-child-name', self.anime_view_changed)
        self.my_list_button.connect('clicked', lambda *_: self.toggle_current_anime_in_list())
        self.set_pointer_cursor(self.anime_poster)
        self.anime_poster.set_tooltip_text(tr('Clique para ampliar a capa'))
        poster_click = Gtk.GestureClick.new()
        poster_click.set_button(1)
        poster_click.connect('released', lambda *_: self.open_poster_lightbox())
        self.anime_poster.add_controller(poster_click)
        self.mal_track_button.connect('clicked', self.toggle_mal_tracking)
        self.mal_edit_button.connect('clicked', self.open_mal_editor)
        self.episode_search.connect('search-changed', self.filter_episodes)

        empty_view_batches = builder.get_object('empty_view_batches_button')
        empty_view_batches.connect(
            'clicked', lambda *_: self.anime_tabs.set_visible_child_name('batches')
        )

        self.batch_search_query.connect('activate', lambda *_: self.search_edited_batches())
        self.batch_search_query.connect('changed', self.batch_query_changed)
        batch_search_button = builder.get_object('batch_search_button')
        batch_search_button.connect('clicked', lambda *_: self.search_edited_batches())
        batch_pattern_button = builder.get_object('batch_pattern_button')
        batch_pattern_button.connect('clicked', lambda *_: self.toggle_batch_pattern())
        self.batch_search_cancel_button.connect('clicked', lambda *_: self.cancel_batch_search())
        self.batch_loading_back_button.connect('clicked', lambda *_: self.cancel_batch_episode_load())
        self.batch_loading_cancel_button.connect('clicked', lambda *_: self.cancel_batch_episode_load())
        self.batch_loading_retry_button.connect('clicked', lambda *_: self.retry_batch_episode_load())
        back_to_batches = builder.get_object('back_to_batches_button')
        back_to_batches.connect(
            'clicked', lambda *_: self.batch_view.set_visible_child_name('catalog')
        )
        self.batch_episode_search.connect('search-changed', self.filter_batch_episodes)

        self._batch_spinner_active = False
        self._batch_spinner_tick_id = 0
        self._batch_spinner_start_us = 0
        self._batch_spinner_phase = 0.0
        self.batch_loading_spinner.set_draw_func(self._draw_batch_spinner)

        self.set_pointer_cursor(
            self.my_list_button,
            empty_view_batches,
            batch_search_button,
            batch_pattern_button,
            self.batch_search_cancel_button,
            self.batch_loading_back_button,
            self.batch_loading_retry_button,
            self.batch_loading_cancel_button,
        )

        self._connect_scroll_loader(self.episode_scroll, self.load_more_episodes)
        self._connect_scroll_loader(self.batch_scroll, self.load_more_batch_rows)
        self._connect_scroll_loader(self.batch_episode_scroll, self.load_more_batch_episodes)
        self._install_smooth_scroll(self.anime_ep_scroll)
        self._install_smooth_scroll(self.episode_scroll)
        self._install_smooth_scroll(self.batch_scroll)

        self._install_smooth_scroll(self.batch_episode_scroll)

        self.episode_count = 0
        self.current_episode_titles = {}
        self.current_episode_covers = {}
        self.current_episode_dates = {}
        self.episode_filter_query = ''
        self.episode_filtered_numbers = []
        self.episode_rendered_count = 0
        self.episode_rows = []
        self.episode_cover_widgets = {}
        self.episode_resume_bars = {}
        self.batch_episode_files = []
        self.batch_episode_meta = {}
        self.batch_episode_arcs = {}
        self.batch_has_multiple_seasons = False
        self.batch_target_season = None
        self.batch_has_multiple_arcs = False
        self.batch_target_arc = None
        self.batch_filtered_files = []
        self.batch_episode_filter_query = ''
        self.batch_files_rendered = 0
        self.batch_episode_rows = []
        return builder.get_object('anime_page')

    def open_anime(self: AnimeAppProtocol, media, *, origin: str | None = None):
        current_page = self.stack.get_visible_child_name() if hasattr(self, 'stack') else None
        if (
            current_page == 'catalog'
            and getattr(self, 'catalog_scrolled', None) is not None
            and not getattr(self, '_restoring_catalog_scroll', False)
        ):
            vadj = self.catalog_scrolled.get_vadjustment()
            if vadj is not None:
                self._catalog_saved_scroll = vadj.get_value()
        if origin is not None:
            self._anime_origin_page = origin
        elif current_page in ('catalog', 'popular', 'my-list', 'history'):
            self._anime_origin_page = current_page
        elif not getattr(self, '_anime_origin_page', None):
            self._anime_origin_page = 'catalog'
        current = dict(media)
        current['display_title'] = anilist.display_title(media)
        self.current_anime = current
        seed_titles, seed_covers = anilist.streaming_episodes_metadata(media)
        self.current_episode_titles = seed_titles
        self.current_episode_covers = seed_covers
        self.current_episode_dates = episode_titles.get_cached_airdates(
            mal_id=media.get('idMal'),
            anilist_id=media.get('id'),
        )
        self.update_my_list_button()
        # Gtk.SearchEntry synchronously emits 'search-changed' with '' when replacing
        # non-empty text, and also schedules a delayed emission for the new text.
        # Guard both so opening an anime never resets the catalog scroll position.
        display_title = current['display_title']
        self._updating_query = True
        try:
            self.query.set_text(display_title)
        finally:
            self._updating_query = False
        self._suppress_query_search_text = display_title
        self._suppress_query_search_until = GLib.get_monotonic_time() + 1_500_000
        self.overview_title.set_text(display_title)

        count = anilist.episode_count(media)
        self.episode_count_label.set_text(tr(f'{count} eps.') if count else tr('Episódios'))
        self.anime_metadata.set_text(self.anime_meta_text(media, count))
        genres = media.get('genres') or []
        self.anime_genres.set_text('  ·  '.join(genres[:5]))
        self.anime_summary.set_text(
            self.plain_description(media.get('description') or '') or tr('Sinopse indisponível.')
        )
        self.load_anime_poster(media)

        if hasattr(self, 'episode_tab_stack'):
            self.episode_tab_stack.set_visible_child_name('episodes')
        self.anime_tabs.set_visible_child_name('episodes')
        if hasattr(self, '_cancel_active_batch_operations'):
            self._cancel_active_batch_operations()
        self.batch_view.set_visible_child_name('catalog')
        self._cancel_batch_link_timer()
        self._last_auto_batch_url = ''
        self._set_batch_query_text('')
        self.update_batch_search_trace('')
        self.batch_search_performed = False
        self.populate_episodes(count)
        self.refresh_watched_episodes()
        self.fetch_episode_titles(media)
        self.queue_mal_sync(self.current_anime)
        self.stack.set_visible_child_name('anime')
        self.show_notice_once(
            'anime_overview',
            tr(f'{count} episódios no catálogo.')
            if count
            else tr('AniList não informa o total de episódios; você ainda pode buscar batches.'),
        )

    def fetch_episode_titles(self: AnimeAppProtocol, media):
        media_id = media.get('id')
        mal_id = media.get('idMal')
        media_titles = media.get('title')
        seed_titles, seed_covers = anilist.streaming_episodes_metadata(media)

        def worker():
            resolved_mal_id = mal_id
            if not resolved_mal_id and media_id:
                try:
                    resolved_mal_id = anilist.mal_id(media_id)
                except Exception:
                    resolved_mal_id = None
            titles, covers = episode_titles.get_episode_metadata(
                mal_id=resolved_mal_id,
                anilist_id=media_id,
                titles=media_titles,
                seed_titles=seed_titles,
                seed_covers=seed_covers,
                on_update=lambda t, c: GLib.idle_add(
                    self.finish_episode_titles, media_id, t, resolved_mal_id, c,
                ),
            )
            GLib.idle_add(self.finish_episode_titles, media_id, titles, resolved_mal_id, covers)

        threading.Thread(target=worker, daemon=True).start()

    @staticmethod
    def _format_resume_badge(resume_info: dict[str, Any] | None) -> str:
        if not resume_info:
            return ''
        ts = watch_progress.format_timestamp(resume_info.get('position', 0))
        pct = float(resume_info.get('percent') or 0.0)
        if float(resume_info.get('duration') or 0.0) > 0 and pct > 0:
            return tr(f'Continuar de {ts} ({int(round(pct))}%)')
        return tr(f'Continuar de {ts}')

    def _episode_resume_info(self: AnimeAppProtocol, number: int) -> dict[str, Any] | None:
        if not settings.resume_playback():
            return None
        anime_id = (self.current_anime or {}).get('id')
        return watch_progress.get_resume_position(anime_id=anime_id, episode_number=number)

    def _episode_resume_fraction(self: AnimeAppProtocol, number: int) -> float:
        return self.resume_progress_fraction(self._episode_resume_info(number))

    def _episode_tab_title_and_subtitle(self: AnimeAppProtocol, number: int) -> tuple[str, str]:
        title = self.current_episode_titles.get(number)
        airdate = self.format_episode_airdate(getattr(self, 'current_episode_dates', {}).get(number, ''))
        resume_text = self._format_resume_badge(self._episode_resume_info(number))
        if title:
            parts = [part for part in (resume_text, airdate) if part]
            return f'{number}. {title}', '  ·  '.join(parts)
        fallback = airdate if airdate else tr('Pesquisar releases no Nyaa')
        subtitle = f'{resume_text}  ·  {airdate}' if (resume_text and airdate) else (resume_text or fallback)
        return tr(f'Episódio {number:02d}'), subtitle

    def finish_episode_titles(self: AnimeAppProtocol, media_id, titles, mal_id=None, covers=None):
        anime = self.current_anime
        if anime is None or anime.get('id') != media_id:
            return False
        if mal_id and not anime.get('idMal'):
            anime['idMal'] = mal_id
            library.update_anime_metadata(anime)
        self.current_episode_titles = titles or {}
        self.current_episode_covers = covers or {}
        self.current_episode_dates = episode_titles.get_cached_airdates(
            mal_id=mal_id or anime.get('idMal'),
            anilist_id=media_id,
        )
        watched = getattr(self, 'watched_episodes', set())
        cover_widgets = getattr(self, 'episode_cover_widgets', {})
        resume_bars = getattr(self, 'episode_resume_bars', {})
        for number, row in self.episode_rows:
            row_title, row_subtitle = self._episode_tab_title_and_subtitle(number)
            row.set_title(row_title)
            row.set_subtitle(row_subtitle)
            if id(row) in cover_widgets:
                frame, picture, num_badge, cw_badge, cw_bar, sw_badge = cover_widgets[id(row)]
                self._load_episode_cover(
                    frame, picture, number,
                    number_badge=num_badge,
                    cover_watched_badge=cw_badge,
                    cover_watched_bar=cw_bar,
                    cover_resume_bar=resume_bars.get(id(row)),
                    suffix_watched_badge=sw_badge,
                    is_watched=number in watched,
                    resume_fraction=self._episode_resume_fraction(number),
                )
        batch_covers = getattr(self, 'batch_episode_cover_widgets', {})
        batch_resume_bars = getattr(self, 'batch_episode_resume_bars', {})
        for number, _filename, row, file in getattr(self, 'batch_episode_rows', []):
            if self._batch_file_tracks_progress(file):
                row.set_title(self._batch_episode_row_title(number, file))
                row.set_subtitle(self._batch_episode_row_subtitle(number, file))
                if id(row) in batch_covers:
                    frame, picture, num_badge, cw_badge, cw_bar, sw_badge = batch_covers[id(row)]
                    self._load_episode_cover(
                        frame, picture, number,
                        number_badge=num_badge,
                        cover_watched_badge=cw_badge,
                        cover_watched_bar=cw_bar,
                        cover_resume_bar=batch_resume_bars.get(id(row)),
                        suffix_watched_badge=sw_badge,
                        is_watched=number in watched,
                        resume_fraction=self._batch_episode_resume_fraction(number, file),
                    )
        if getattr(self, 'episode_filter_query', ''):
            self.filter_episodes()
        if getattr(self, 'active_episode', None) in self.current_episode_titles:
            self.results_heading.set_text(self.episode_row_title(self.active_episode))
        return False

    def episode_row_title(self: AnimeAppProtocol, number):
        title = self.current_episode_titles.get(number)
        return tr(f'Episódio {number:02d} · {title}') if title else tr(f'Episódio {number:02d}')

    @staticmethod
    def anime_meta_text(media, count):
        values = []
        if media.get('format'):
            values.append(media['format'].replace('_', ' ').title())
        if media.get('seasonYear'):
            values.append(str(media['seasonYear']))
        if count:
            values.append(tr(f'{count} episódios'))
        if media.get('averageScore'):
            values.append(f'★ {media["averageScore"] / 10:.1f}')
        return '  ·  '.join(values)

    @staticmethod
    def plain_description(description):
        parser = _PlainText()
        try:
            parser.feed(description)
            return ' '.join(parser.parts).strip() or unescape(description).strip()
        except Exception:
            return unescape(description).strip()

    def load_anime_poster(self: AnimeAppProtocol, media):
        cover = (media.get('coverImage') or {}).get('large') or (media.get('coverImage') or {}).get(
            'medium'
        )
        if not cover:
            self.anime_poster.set_paintable(None)
            return
        media_id = media.get('id')
        future = IMAGE_POOL.submit(self.cached_cover, media_id, cover)
        future.add_done_callback(
            lambda result: GLib.idle_add(self.set_anime_poster, result, media_id)
        )

    def set_anime_poster(self: AnimeAppProtocol, future: Future, media_id):
        if not self.current_anime or self.current_anime.get('id') != media_id:
            return False
        try:
            texture = Gdk.Texture.new_from_filename(str(future.result()))
            self.anime_poster.set_paintable(texture)
        except Exception:
            self.anime_poster.set_paintable(None)
        return False

    # Poster lightbox overlay
    def _ensure_poster_lightbox(self: AnimeAppProtocol):
        existing = getattr(self, '_poster_lightbox_revealer', None)
        if existing is not None:
            return existing
        overlay = getattr(self, 'main_overlay', None)
        if overlay is None:
            return None

        revealer = Gtk.Revealer()
        revealer.set_transition_type(Gtk.RevealerTransitionType.CROSSFADE)
        revealer.set_transition_duration(200)
        revealer.set_halign(Gtk.Align.FILL)
        revealer.set_valign(Gtk.Align.FILL)
        revealer.set_can_target(False)
        revealer.set_reveal_child(False)

        backdrop = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        backdrop.set_hexpand(True)
        backdrop.set_vexpand(True)
        backdrop.set_halign(Gtk.Align.FILL)
        backdrop.set_valign(Gtk.Align.FILL)
        backdrop.add_css_class('poster-lightbox-backdrop')

        close_button = Gtk.Button.new_from_icon_name('window-close-symbolic')
        close_button.set_tooltip_text(tr('Fechar'))
        close_button.set_halign(Gtk.Align.END)
        close_button.set_valign(Gtk.Align.START)
        close_button.add_css_class('circular')
        close_button.add_css_class('poster-lightbox-close')
        close_button.connect('clicked', lambda *_: self.close_poster_lightbox())
        self.set_pointer_cursor(close_button)

        content_overlay = Gtk.Overlay()
        content_overlay.set_hexpand(True)
        content_overlay.set_vexpand(True)

        center_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        center_box.set_halign(Gtk.Align.CENTER)
        center_box.set_valign(Gtk.Align.CENTER)
        center_box.set_margin_top(28)
        center_box.set_margin_bottom(28)
        center_box.set_margin_start(36)
        center_box.set_margin_end(36)

        picture = Gtk.Picture()
        picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        picture.set_can_shrink(True)
        picture.set_size_request(360, 510)
        picture.add_css_class('poster-lightbox-image')
        center_box.append(picture)

        title_label = Gtk.Label()
        title_label.set_halign(Gtk.Align.CENTER)
        title_label.set_justify(Gtk.Justification.CENTER)
        title_label.set_wrap(True)
        title_label.add_css_class('poster-lightbox-title')
        center_box.append(title_label)

        content_overlay.set_child(center_box)
        content_overlay.add_overlay(close_button)
        backdrop.append(content_overlay)
        revealer.set_child(backdrop)
        overlay.add_overlay(revealer)

        dismiss_click = Gtk.GestureClick.new()
        dismiss_click.set_button(1)
        dismiss_click.connect('released', lambda *_: self.close_poster_lightbox())
        backdrop.add_controller(dismiss_click)

        key_ctrl = Gtk.EventControllerKey.new()
        key_ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

        def on_key(_ctrl, keyval, _keycode, _state):
            if keyval == Gdk.KEY_Escape and revealer.get_reveal_child():
                self.close_poster_lightbox()
                return True
            return False

        key_ctrl.connect('key-pressed', on_key)
        window = getattr(self, 'window', None)
        if window is not None:
            window.add_controller(key_ctrl)

        self._poster_lightbox_revealer = revealer
        self._poster_lightbox_picture = picture
        self._poster_lightbox_title = title_label
        return revealer

    def open_poster_lightbox(self: AnimeAppProtocol) -> None:
        paintable = self.anime_poster.get_paintable()
        if paintable is None:
            return
        revealer = self._ensure_poster_lightbox()
        if revealer is None:
            return
        self._poster_lightbox_picture.set_paintable(paintable)
        title = (self.current_anime or {}).get('display_title') or ''
        self._poster_lightbox_title.set_text(title)
        self._poster_lightbox_title.set_visible(bool(title))
        revealer.set_can_target(True)
        revealer.set_reveal_child(True)

    def close_poster_lightbox(self: AnimeAppProtocol) -> None:
        revealer = getattr(self, '_poster_lightbox_revealer', None)
        if revealer is None:
            return
        revealer.set_can_target(False)
        revealer.set_reveal_child(False)

    # Paginated episode list & scroll loader
    def populate_episodes(self: AnimeAppProtocol, count):
        self.clear_list(self.episode_list)
        vadj = self.episode_scroll.get_vadjustment()
        if vadj is not None:
            vadj.set_value(0)
        self.episode_rows = []
        self.episode_watched_badges = {}
        self.episode_cover_widgets = {}
        self.episode_resume_bars = {}
        self.episode_count = count
        self.watched_episodes = watch_progress.watched_episodes(
            (self.current_anime or {}).get('id')
        )
        self.episode_filter_query = ''
        self.episode_filtered_numbers = range(1, count + 1)
        self.episode_rendered_count = 0
        self.episode_search.set_visible(bool(count))
        self.episode_content.set_visible_child_name('list' if count else 'empty')
        if self.episode_search.get_text():
            self.episode_search.set_text('')
        self.load_more_episodes()

    def _connect_scroll_loader(self: AnimeAppProtocol, scroller, loader):
        if not hasattr(self, '_scroll_loader_pending'):
            self._scroll_loader_pending = set()
        key = id(scroller)
        adjustment = scroller.get_vadjustment()
        callback = lambda *_: self._queue_scroll_loader(scroller, loader, key)
        adjustment.connect('value-changed', callback)
        adjustment.connect('changed', callback)

    def _queue_scroll_loader(self: AnimeAppProtocol, scroller, loader, key):
        # Deduplicate pending idle callbacks because GtkAdjustment emits rapidly during scrolling.
        if key in self._scroll_loader_pending:
            return
        if not self._is_near_scroll_end(scroller):
            return
        self._scroll_loader_pending.add(key)
        GLib.idle_add(self._run_scroll_loader, scroller, loader, key)

    @staticmethod
    def _is_near_scroll_end(scroller):
        if not scroller.get_mapped():
            return False
        adjustment = scroller.get_vadjustment()
        if adjustment.get_page_size() <= 0:
            return False
        threshold = max(adjustment.get_page_size() * 0.6, 360)
        return (
            adjustment.get_upper() - (adjustment.get_value() + adjustment.get_page_size())
            <= threshold
        )

    def _run_scroll_loader(self: AnimeAppProtocol, scroller, loader, key):
        self._scroll_loader_pending.discard(key)
        if self._is_near_scroll_end(scroller):
            loader()
        return False

    def load_more_episodes(self: AnimeAppProtocol):
        start = self.episode_rendered_count
        end = min(start + EPISODE_RENDER_BATCH_SIZE, len(self.episode_filtered_numbers))
        watched = getattr(self, 'watched_episodes', set())
        for number in self.episode_filtered_numbers[start:end]:
            builder = load_ui('episode_row')
            row = builder.get_object('row')
            row_title, row_subtitle = self._episode_tab_title_and_subtitle(number)
            row.set_title(row_title)
            row.set_subtitle(row_subtitle)
            number_badge = builder.get_object('number_badge')
            number_badge.set_label(f'{number:02d}')
            cover_frame = builder.get_object('cover_frame')
            cover_picture = builder.get_object('cover_picture')
            cover_watched_badge = builder.get_object('cover_watched_badge')
            cover_watched_bar = builder.get_object('cover_watched_bar')
            cover_resume_bar = builder.get_object('cover_resume_bar')
            watched_badge = builder.get_object('watched_badge')
            if not hasattr(self, 'episode_cover_widgets'):
                self.episode_cover_widgets = {}
            if not hasattr(self, 'episode_resume_bars'):
                self.episode_resume_bars = {}
            self.episode_cover_widgets[id(row)] = (
                cover_frame, cover_picture, number_badge, cover_watched_badge, cover_watched_bar, watched_badge,
            )
            if cover_resume_bar is not None:
                self.episode_resume_bars[id(row)] = cover_resume_bar
            self._load_episode_cover(
                cover_frame, cover_picture, number,
                number_badge=number_badge,
                cover_watched_badge=cover_watched_badge,
                cover_watched_bar=cover_watched_bar,
                cover_resume_bar=cover_resume_bar,
                suffix_watched_badge=watched_badge,
                is_watched=number in watched,
                resume_fraction=self._episode_resume_fraction(number),
            )
            search_button = builder.get_object('search_button')
            search_button.set_tooltip_text(tr(f'Pesquisar episódio {number:02d}'))
            search_button.connect(
                'clicked', lambda *_args, episode=number: self.search_episode(episode)
            )
            row.connect('activated', lambda *_args, episode=number: self.search_episode(episode))
            self.add_episode_context_menu(row, number, lambda episode=number: range(1, episode))
            preview_ctrl = getattr(self, 'episode_preview', None)
            if preview_ctrl is not None:
                preview_ctrl.attach_row(
                    row,
                    number=number,
                    title=row_title,
                    cover_picture=cover_picture,
                    anime=getattr(self, 'current_anime', None),
                )
            self.episode_list.append(row)
            self.episode_rows.append((number, row))
            self.episode_watched_badges[number] = watched_badge
        self.episode_rendered_count = end
        return False

    def navigate_back_from_anime(self: AnimeAppProtocol) -> None:
        origin = getattr(self, '_anime_origin_page', 'catalog') or 'catalog'
        if origin == 'popular':
            self.show_popular()
        elif origin == 'my-list':
            self.show_my_list()
        elif origin == 'history':
            self.show_history()
        else:
            self.show_catalog()

    # Episode context menu & watch progress sync
    def add_episode_context_menu(self: AnimeAppProtocol, row, number, above_numbers, file=None):
        row._episode_ctx = (number, above_numbers, file)  # type: ignore[attr-defined]
        gesture = Gtk.GestureClick.new()
        gesture.set_button(3)
        gesture.connect('pressed', self._show_episode_context_menu, row, number, above_numbers, file)
        row.add_controller(gesture)

    def _show_episode_context_menu(
        self: AnimeAppProtocol, gesture, _presses, x, y, row, number, above_numbers, file=None
    ):
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        self._popup_episode_context_menu(row, rect, number, above_numbers, file)

    def _show_episode_context_menu_at_row(self: AnimeAppProtocol, row) -> bool:
        ctx = getattr(row, '_episode_ctx', None)
        if ctx is None:
            return False
        number, above_numbers, file = ctx
        rect = Gdk.Rectangle()
        rect.x = max(1, row.get_width() // 2)
        rect.y = max(1, row.get_height() // 2)
        rect.width, rect.height = 1, 1
        self._popup_episode_context_menu(row, rect, number, above_numbers, file)
        return True

    def _popup_episode_context_menu(
        self: AnimeAppProtocol, row, rect: Gdk.Rectangle, number, above_numbers, file=None
    ):
        builder = load_ui('episode_context_menu')
        popover = builder.get_object('popover')
        popover.set_parent(row)
        popover.set_pointing_to(rect)

        is_watched = number in getattr(self, 'watched_episodes', set())
        above = list(above_numbers())

        toggle_btn = builder.get_object('toggle_watched_button')
        toggle_btn.set_label(
            tr('Marcar como não assistido') if is_watched else tr('Marcar como assistido')
        )
        toggle_btn.connect(
            'clicked', self._change_episode_progress, popover, [number], not is_watched
        )

        above_watched_btn = builder.get_object('mark_above_watched_button')
        above_watched_btn.set_sensitive(bool(above))
        above_watched_btn.connect('clicked', self._change_episode_progress, popover, above, True)

        anime_id = (self.current_anime or {}).get('id')
        batch_magnet = item_get(getattr(self, 'selected_batch', None), 'magnet') if file else None
        resume_info = watch_progress.get_resume_position(
            anime_id=anime_id,
            episode_number=number,
            magnet=batch_magnet,
            file_index=item_get(file, 'index') if file is not None else None,
            stream_url=item_get(file, 'url') if file is not None else None,
        )
        if resume_info is not None:
            box = popover.get_child()
            clear_btn = Gtk.Button(label=tr('Reiniciar do início (limpar ponto de parada)'))
            clear_btn.add_css_class('flat')
            clear_btn.connect(
                'clicked',
                self._clear_episode_resume_position,
                popover,
                number,
                file,
            )
            box.insert_child_after(clear_btn, above_watched_btn)

        if file is not None and hasattr(self, 'open_batch_episode_options'):
            box = popover.get_child()
            options_btn = Gtk.Button(label=tr('Opções do episódio…'))
            options_btn.add_css_class('flat')
            options_btn.connect(
                'clicked',
                lambda *_args, selected=file, pop=popover: (pop.popdown(), self.open_batch_episode_options(selected)),
            )
            box.insert_child_after(options_btn, above_watched_btn)

        above_unwatched_btn = builder.get_object('mark_above_unwatched_button')
        above_unwatched_btn.set_sensitive(bool(above))
        above_unwatched_btn.connect('clicked', self._change_episode_progress, popover, above, False)

        popover.connect('closed', lambda menu: menu.unparent())
        popover.popup()

    def _clear_episode_resume_position(self: AnimeAppProtocol, _button, popover, number, file=None):
        anime_id = (self.current_anime or {}).get('id')
        batch = getattr(self, 'selected_batch', None)
        watch_progress.clear_resume_position(
            anime_id=anime_id,
            episode_number=number,
            magnet=item_get(batch, 'magnet') if file else None,
            file_index=item_get(file, 'index') if file is not None else None,
            stream_url=item_get(file, 'url') if file is not None else None,
        )
        self.refresh_watched_episodes()
        popover.popdown()

    def _apply_episode_progress(self: AnimeAppProtocol, numbers, watched: bool) -> bool:
        anime_id = (self.current_anime or {}).get('id')
        if not mal_sync.change(anime_id, numbers, watched):
            return False
        self.refresh_watched_episodes()
        if watched and numbers:
            self.queue_mal_sync(self.current_anime, push_through=max(numbers))
        return True

    def _toggle_episode_watched(self: AnimeAppProtocol, number: int) -> None:
        is_watched = number in getattr(self, 'watched_episodes', set())
        self._apply_episode_progress([number], not is_watched)

    def _change_episode_progress(self: AnimeAppProtocol, _button, popover, numbers, watched):
        self._apply_episode_progress(numbers, watched)
        popover.popdown()

    def refresh_watched_episodes(self: AnimeAppProtocol):
        anime_id = (self.current_anime or {}).get('id')
        watched = watch_progress.watched_episodes(anime_id)
        self.watched_episodes = watched
        ep_covers = getattr(self, 'episode_cover_widgets', {})
        ep_resume_bars = getattr(self, 'episode_resume_bars', {})
        for number, row in getattr(self, 'episode_rows', []):
            _title, subtitle = self._episode_tab_title_and_subtitle(number)
            row.set_subtitle(subtitle)
            if id(row) in ep_covers:
                frame, _pic, num_badge, cw_badge, cw_bar, sw_badge = ep_covers[id(row)]
                self._sync_episode_cover_chrome(
                    frame,
                    number_badge=num_badge,
                    cover_watched_badge=cw_badge,
                    cover_watched_bar=cw_bar,
                    cover_resume_bar=ep_resume_bars.get(id(row)),
                    suffix_watched_badge=sw_badge,
                    is_watched=number in watched,
                    resume_fraction=self._episode_resume_fraction(number),
                )
        for number, badge in getattr(self, 'episode_watched_badges', {}).items():
            if not any(id(r) in ep_covers and ep_covers[id(r)][0].get_visible() for n, r in getattr(self, 'episode_rows', []) if n == number):
                badge.set_visible(number in watched)
        batch_covers = getattr(self, 'batch_episode_cover_widgets', {})
        batch_resume_bars = getattr(self, 'batch_episode_resume_bars', {})
        for number, _fn, row, file in getattr(self, 'batch_episode_rows', []):
            row.set_subtitle(self._batch_episode_row_subtitle(number, file))
            if id(row) in batch_covers and self._batch_file_tracks_progress(file):
                frame, _pic, num_badge, cw_badge, cw_bar, sw_badge = batch_covers[id(row)]
                self._sync_episode_cover_chrome(
                    frame,
                    number_badge=num_badge,
                    cover_watched_badge=cw_badge,
                    cover_watched_bar=cw_bar,
                    cover_resume_bar=batch_resume_bars.get(id(row)),
                    suffix_watched_badge=sw_badge,
                    is_watched=number in watched,
                    resume_fraction=self._batch_episode_resume_fraction(number, file),
                )
        for number, badges in getattr(self, 'batch_watched_badges', {}).items():
            for badge in badges:
                row_has_cover = any(
                    id(r) in batch_covers
                    and batch_covers[id(r)][0].get_visible()
                    and batch_covers[id(r)][5] is badge
                    for n, _fn, r, _f in getattr(self, 'batch_episode_rows', [])
                    if n == number
                )
                badge.set_visible((not row_has_cover) and number in watched)

    def filter_episodes(self: AnimeAppProtocol, *_args):
        query = self.episode_search.get_text().strip().lower()
        if not query and not getattr(self, 'episode_filter_query', '') and self.episode_rows:
            return
        self.episode_filter_query = query
        count = getattr(self, 'episode_count', 0)
        titles = getattr(self, 'current_episode_titles', {})
        self.episode_filtered_numbers = (
            range(1, count + 1)
            if not query
            else [
                number
                for number in range(1, count + 1)
                if query in str(number)
                or query in f'{number:02d}'
                or query in titles.get(number, '').lower()
            ]
        )
        self.clear_list(self.episode_list)
        vadj = self.episode_scroll.get_vadjustment()
        if vadj is not None:
            vadj.set_value(0)
        self.episode_rows = []
        self.episode_watched_badges = {}
        self.episode_cover_widgets = {}
        self.episode_resume_bars = {}
        self.episode_rendered_count = 0
        self.load_more_episodes()

    def anime_view_changed(self: AnimeAppProtocol, *_args):
        if (
            self.anime_tabs.get_visible_child_name() == 'batches'
            and self.current_anime
            and self.batch_view.get_visible_child_name() == 'catalog'
        ):
            self.show_saved_batches()

    # Search, pasted batch link detection & spinner
    def search_episode(self: AnimeAppProtocol, number):
        self.search_mode = 'episode'
        self.active_episode = number
        base_query = anilist.torrent_query(self.current_anime)
        self.active_query = base_query if nyaa.is_movie_media(self.current_anime) else f'{base_query} {number:02d}'
        self.results_heading.set_text(self.episode_row_title(number))
        if hasattr(self, 'episode_tab_stack'):
            self.episode_tab_stack.set_visible_child_name('results')
        self.anime_tabs.set_visible_child_name('episodes')
        self.stack.set_visible_child_name('anime')
        self.search_releases(self.active_query, mode='episode', episode=number)

    def toggle_batch_pattern(self: AnimeAppProtocol):
        visible = not self.batch_search_extra.get_visible()
        self.batch_search_extra.set_visible(visible)

    def _set_batch_query_text(self: AnimeAppProtocol, text):
        self._updating_batch_query = True
        try:
            self.batch_search_query.set_text(text)
        finally:
            self._updating_batch_query = False

    def _cancel_batch_link_timer(self: AnimeAppProtocol):
        source = getattr(self, '_batch_link_source', 0)
        if source:
            GLib.source_remove(source)
            self._batch_link_source = 0

    @staticmethod
    def _parse_batch_link(text):
        return nyaa.parse_view_url(text) or archive.parse_url(text)

    def batch_query_changed(self: AnimeAppProtocol, *_args):
        if getattr(self, '_updating_batch_query', False):
            return
        text = self.batch_search_query.get_text().strip()
        batch_url = self._parse_batch_link(text)
        if not batch_url:
            self._cancel_batch_link_timer()
            self._last_auto_batch_url = ''
            return
        if batch_url == getattr(self, '_last_auto_batch_url', ''):
            return
        # Debounce pasted Nyaa/Archive URLs (120ms) before triggering automatic batch lookup.
        self._cancel_batch_link_timer()
        self._last_auto_batch_url = batch_url
        self._batch_link_source = GLib.timeout_add(120, self._trigger_pasted_batch_link, batch_url)

    def _trigger_pasted_batch_link(self: AnimeAppProtocol, expected_url):
        self._batch_link_source = 0
        if self._parse_batch_link(self.batch_search_query.get_text().strip()) == expected_url:
            self.search_edited_batches()
        return False

    def search_batches(self: AnimeAppProtocol, edited=False):
        self._cancel_batch_link_timer()
        self.search_mode = 'batch'
        self.active_episode = None
        self.active_query = anilist.torrent_query(self.current_anime)
        self.batch_view.set_visible_child_name('catalog')
        self.clear_batch_rows()
        self.batch_results = library.favorite_batches(self.current_anime)
        self.render_batch_rows()
        query = self.batch_search_query.get_text().strip() if edited else self.active_query
        if edited and not query:
            self.show_notice('Digite os termos que deseja pesquisar batches no Nyaa.')
            self.batch_search_query.grab_focus()
            return
        self.batch_search_performed = True
        self.search_releases(query, mode='batch', edited=edited)

    def search_edited_batches(self: AnimeAppProtocol):
        self.search_batches(edited=bool(self.batch_search_query.get_text().strip()))

    def show_anime(self: AnimeAppProtocol):
        if hasattr(self, 'episode_tab_stack'):
            self.episode_tab_stack.set_visible_child_name('episodes')
        self.stack.set_visible_child_name('anime')

    def _draw_batch_spinner(self: AnimeAppProtocol, area, cr, width, height):
        draw_vector_spinner(area, cr, width, height, getattr(self, '_batch_spinner_phase', 0.0))

    def _on_batch_spinner_tick(self: AnimeAppProtocol, widget: Gtk.Widget, frame_clock) -> int:
        if not getattr(self, '_batch_spinner_active', False):
            self._batch_spinner_tick_id = 0
            return GLib.SOURCE_REMOVE
        frame_time = frame_clock.get_frame_time()
        if not self._batch_spinner_start_us:
            self._batch_spinner_start_us = frame_time
        elapsed_us = max(0, frame_time - self._batch_spinner_start_us)
        self._batch_spinner_phase = elapsed_us / 1_000_000.0
        widget.queue_draw()
        return GLib.SOURCE_CONTINUE

    def _start_batch_spinner(self: AnimeAppProtocol) -> None:
        self._batch_spinner_active = True
        spinner = getattr(self, 'batch_loading_spinner', None)
        if spinner is None:
            return
        # Drive the Cairo spinner from GTK's VSync frame clock instead of a fixed timer.
        if not getattr(self, '_batch_spinner_tick_id', 0):
            self._batch_spinner_start_us = 0
            self._batch_spinner_tick_id = spinner.add_tick_callback(self._on_batch_spinner_tick)
        spinner.queue_draw()

    def _stop_batch_spinner(self: AnimeAppProtocol) -> None:
        self._batch_spinner_active = False
        spinner = getattr(self, 'batch_loading_spinner', None)
        tick_id = getattr(self, '_batch_spinner_tick_id', 0)
        if spinner is not None and tick_id:
            spinner.remove_tick_callback(tick_id)
            self._batch_spinner_tick_id = 0
        if spinner is not None:
            spinner.queue_draw()

    def update_batch_search_trace(self: AnimeAppProtocol, text):
        self.batch_search_trace.set_text(text)
        if hasattr(self, 'batch_search_info_button'):
            self.batch_search_info_button.set_visible(bool(text.strip()))
