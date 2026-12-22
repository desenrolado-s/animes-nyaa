"""AniList catalogue page and asynchronous cover loading."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.request import Request, urlopen

import cairo
import gi

gi.require_version('Gdk', '4.0')
gi.require_version('Gtk', '4.0')
from gi.repository import Gdk, GLib, Gtk

from ..services import anilist
from .common import IMAGE_POOL, draw_vector_spinner
from .i18n import tr
from .loader import bind_widgets, load_ui

if TYPE_CHECKING:
    from .contracts import AnimeAppProtocol

_CATALOG_CHUNK_SIZE = 6


class CatalogUI:
    if TYPE_CHECKING:
        catalog_heading: Gtk.Label
        catalog_grid: Gtk.FlowBox
        more_revealer: Gtk.Revealer
        more_stack: Gtk.Stack
        more_button: Gtk.Button
        more_loading: Gtk.Box
        more_spinner: Gtk.DrawingArea
        catalog_scrolled: Gtk.ScrolledWindow

    def catalog_search_changed(self: AnimeAppProtocol, *_args):
        if getattr(self, '_updating_query', False):
            return
        suppress_text = getattr(self, '_suppress_query_search_text', None)
        suppress_until = getattr(self, '_suppress_query_search_until', 0)
        if suppress_text is not None:
            is_within_window = GLib.get_monotonic_time() <= suppress_until
            if is_within_window and self.query.get_text() == suppress_text:
                self._suppress_query_search_text = None
                self._suppress_query_search_until = 0
                return
            if not is_within_window:
                self._suppress_query_search_text = None
                self._suppress_query_search_until = 0
        if self.stack.get_visible_child_name() == 'catalog':
            self.search_catalog()

    def show_catalog(self: AnimeAppProtocol):
        saved_scroll = float(getattr(self, '_catalog_saved_scroll', 0.0) or 0.0)
        pending_restore = getattr(self, '_catalog_restore_sources', None) or set()
        for src_id in list(pending_restore):
            GLib.source_remove(src_id)
        pending_restore.clear()
        self._catalog_restore_sources = pending_restore

        if saved_scroll > 0.0 and getattr(self, 'catalog_scrolled', None) is not None:
            # Lock tracking BEFORE switching stack pages so GTK's transient 0.0 reset
            # or auto-focus on Card #1 cannot overwrite the saved scroll position.
            self._restoring_catalog_scroll = True
            self.stack.set_visible_child_name('catalog')

            def _apply_scroll(
                target: float, source_ref: list[int], *, unlock: bool = False
            ) -> bool:
                if source_ref:
                    pending_restore.discard(source_ref[0])
                scrolled = getattr(self, 'catalog_scrolled', None)
                if scrolled is not None and self.stack.get_visible_child_name() == 'catalog':
                    last_card = getattr(self, '_last_catalog_card', None)
                    if last_card is not None and last_card.get_parent() is not None:
                        last_card.grab_focus()
                    vadj = scrolled.get_vadjustment()
                    if vadj is not None:
                        max_val = max(0.0, vadj.get_upper() - vadj.get_page_size())
                        if max_val > 0.0:
                            vadj.set_value(min(target, max_val))
                if unlock:
                    self._restoring_catalog_scroll = False
                    pending_restore.clear()
                return False

            for delay_ms, unlock in ((None, False), (60, False), (180, True)):
                source_ref: list[int] = []

                def callback(
                    ref: list[int] = source_ref,
                    target: float = saved_scroll,
                    is_unlock: bool = unlock,
                ) -> bool:
                    return _apply_scroll(target, ref, unlock=is_unlock)

                if delay_ms is None:
                    src_id = GLib.idle_add(callback)
                else:
                    src_id = GLib.timeout_add(delay_ms, callback)
                source_ref.append(src_id)
                pending_restore.add(src_id)
        else:
            self._restoring_catalog_scroll = False
            self.stack.set_visible_child_name('catalog')
        self.show_notice('Escolha um anime do catálogo para pesquisar releases no Nyaa.')

    def build_catalog_page(self: AnimeAppProtocol):
        builder = load_ui('catalog_page')
        bind_widgets(
            self,
            builder,
            'catalog_heading',
            'catalog_grid',
            'more_revealer',
            'more_stack',
            'more_button',
            'more_loading',
            'more_spinner',
            'catalog_scrolled',
        )
        self._cancel_catalog_append()
        stop_timeout = getattr(self, '_more_spinner_stop_timeout', 0)
        if stop_timeout:
            GLib.source_remove(stop_timeout)
        self._catalog_request_id = getattr(self, '_catalog_request_id', 0) + 1
        self._more_spinner_active = False
        self._more_spinner_tick_id = 0
        self._more_spinner_start_us = 0
        self._more_spinner_phase = 0.0
        self._more_spinner_stop_timeout = 0

        self.more_spinner.set_draw_func(self._draw_more_spinner)
        self.more_button.connect('clicked', lambda *_: self.load_more())
        self.set_pointer_cursor(self.more_button)

        self._install_smooth_scroll(self.catalog_scrolled)
        self._catalog_saved_scroll = 0.0
        self._restoring_catalog_scroll = False
        vadj = self.catalog_scrolled.get_vadjustment()
        if vadj is not None:
            def _track_scroll(adj: Gtk.Adjustment) -> None:
                if getattr(self, '_restoring_catalog_scroll', False):
                    return
                if hasattr(self, 'stack') and self.stack.get_visible_child_name() == 'catalog':
                    val = adj.get_value()
                    if val > 0.0 or (adj.get_upper() - adj.get_page_size()) > 0.0:
                        self._catalog_saved_scroll = val

            vadj.connect('value-changed', _track_scroll)

        return builder.get_object('catalog_page')

    def _start_more_spinner(self: AnimeAppProtocol) -> None:
        """Start the VSync-synchronized frame-clock spinner animation."""
        stop_timeout = getattr(self, '_more_spinner_stop_timeout', 0)
        if stop_timeout:
            GLib.source_remove(stop_timeout)
            self._more_spinner_stop_timeout = 0
        self._more_spinner_active = True
        if not getattr(self, '_more_spinner_tick_id', 0):
            self._more_spinner_start_us = 0
            self._more_spinner_tick_id = self.more_spinner.add_tick_callback(
                self._on_more_spinner_tick
            )
        self.more_spinner.queue_draw()

    def _stop_more_spinner(self: AnimeAppProtocol, *, immediate: bool = False) -> None:
        """Stop the spinner tick callback, optionally waiting for crossfade completion."""
        stop_timeout = getattr(self, '_more_spinner_stop_timeout', 0)
        if stop_timeout:
            GLib.source_remove(stop_timeout)
            self._more_spinner_stop_timeout = 0
        if not immediate and self.more_revealer.get_reveal_child():
            def finish_stop():
                self._more_spinner_stop_timeout = 0
                is_loading = self.more_stack.get_visible_child_name() == 'loading'
                if not is_loading or not self.more_revealer.get_reveal_child():
                    self._stop_more_spinner(immediate=True)
                return False

            self._more_spinner_stop_timeout = GLib.timeout_add(230, finish_stop)
            return

        self._more_spinner_active = False
        tick_id = getattr(self, '_more_spinner_tick_id', 0)
        if tick_id:
            self.more_spinner.remove_tick_callback(tick_id)
            self._more_spinner_tick_id = 0
        self.more_spinner.queue_draw()

    def _on_more_spinner_tick(self: AnimeAppProtocol, widget: Gtk.Widget, frame_clock) -> int:
        if not getattr(self, '_more_spinner_active', False):
            self._more_spinner_tick_id = 0
            return GLib.SOURCE_REMOVE
        frame_time = frame_clock.get_frame_time()
        if not self._more_spinner_start_us:
            self._more_spinner_start_us = frame_time
        elapsed_us = max(0, frame_time - self._more_spinner_start_us)
        self._more_spinner_phase = elapsed_us / 1_000_000.0
        widget.queue_draw()
        return GLib.SOURCE_CONTINUE

    def _draw_more_spinner(
        self: AnimeAppProtocol,
        area: Gtk.DrawingArea,
        cr: cairo.Context,
        width: int,
        height: int,
    ) -> None:
        draw_vector_spinner(area, cr, width, height, getattr(self, '_more_spinner_phase', 0.0))

    def _set_more_controls(self: AnimeAppProtocol, *, visible: bool, loading: bool) -> None:
        """Transition the bottom pagination pill between hidden, button, and loading states."""
        if loading:
            self.more_stack.set_visible_child_name('loading')
            self.more_revealer.set_can_target(True)
            self.more_revealer.set_reveal_child(True)
            self._start_more_spinner()
            return

        self.more_stack.set_visible_child_name('button')
        self.more_revealer.set_can_target(visible)
        self.more_revealer.set_reveal_child(visible)
        self._stop_more_spinner(immediate=not visible)

    def _cancel_catalog_append(self: AnimeAppProtocol) -> None:
        source_id = getattr(self, '_catalog_append_source', 0)
        if source_id:
            GLib.source_remove(source_id)
            self._catalog_append_source = 0

    def search_catalog(self: AnimeAppProtocol):
        self.stack.set_visible_child_name('catalog')
        query = self.query.get_text().strip()
        if not query:
            self.catalog_query = ''
            self.load_catalog(reset=True)
            return
        if self.busy:
            return
        self.catalog_query = query
        self.catalog_page = 0
        self.load_catalog(reset=True)

    def load_catalog(self: AnimeAppProtocol, reset=False):
        if self.busy:
            return
        self.busy = True
        self._cancel_catalog_append()
        self._catalog_request_id = getattr(self, '_catalog_request_id', 0) + 1
        request_id = self._catalog_request_id

        if reset:
            self._catalog_saved_scroll = 0.0
            self._last_catalog_card = None
            self._set_more_controls(visible=False, loading=False)
            self.catalog_page = 0
            self.clear_list(self.catalog_grid)
            self.show_notice('Buscando no AniList…')
        else:
            self._set_more_controls(visible=True, loading=True)
        page = self.catalog_page + 1
        query = self.catalog_query

        def worker():
            try:
                rows, info = anilist.search(query, page) if query else anilist.trending(page)
                error = None
            except Exception as exc:
                rows, info, error = [], {}, exc
            GLib.idle_add(self.finish_catalog, rows, info, error, query, page, reset, request_id)

        threading.Thread(target=worker, daemon=True).start()

    def load_more(self: AnimeAppProtocol):
        if (
            self.catalog_has_next
            and not self.busy
            and not getattr(self, '_catalog_append_source', 0)
        ):
            self.load_catalog()

    def finish_catalog(
        self: AnimeAppProtocol,
        rows,
        info,
        error,
        query,
        page,
        reset,
        request_id=None,
    ):
        current_id = getattr(self, '_catalog_request_id', request_id)
        if request_id is not None and request_id != current_id:
            return False
        self.busy = False
        if error:
            self._set_more_controls(
                visible=bool(self.catalog_has_next and not reset),
                loading=False,
            )
            self.show_notice(tr(f'Falha ao consultar AniList: {error}'))
            return False
        self.catalog_page = page
        self.catalog_has_next = bool(info.get('hasNextPage'))
        if reset and not query:
            self.catalog_heading.set_text(tr('Em alta no AniList'))
        elif reset:
            self.catalog_heading.set_text(tr(f'Resultados para “{query}”'))
        self.show_notice(
            tr(f'{len(rows)} animes encontrados no AniList.')
            if rows
            else 'Nenhum anime encontrado no AniList.'
        )

        if not rows:
            self._set_more_controls(visible=self.catalog_has_next, loading=False)
            return False

        # Append cards in small idle batches so the frame clock keeps animations fluid.
        index = 0
        if reset:
            for media in rows[:_CATALOG_CHUNK_SIZE]:
                self.add_media_card(media)
            index = _CATALOG_CHUNK_SIZE
            if index >= len(rows):
                self._set_more_controls(visible=self.catalog_has_next, loading=False)
                return False

        pending = {'index': index}

        def append_chunk():
            current_id = getattr(self, '_catalog_request_id', request_id)
            if request_id is not None and request_id != current_id:
                self._catalog_append_source = 0
                return False
            start = pending['index']
            end = min(start + _CATALOG_CHUNK_SIZE, len(rows))
            for media in rows[start:end]:
                self.add_media_card(media)
            pending['index'] = end
            if end >= len(rows):
                self._catalog_append_source = 0
                self._set_more_controls(visible=self.catalog_has_next, loading=False)
                return False
            return True

        self._catalog_append_source = GLib.idle_add(append_chunk)
        return False

    def add_media_card(self: AnimeAppProtocol, media):
        title = anilist.display_title(media)
        builder = load_ui('catalog_card')
        choice = builder.get_object('card_button')
        picture = builder.get_object('cover_picture')

        cover_stack = builder.get_object('cover_stack')
        # placeholder = builder.get_object('cover_placeholder')
        title_label = builder.get_object('title_label')
        detail_label = builder.get_object('detail_label')

        title_label.set_text(title)
        details = [media.get('format') or 'Anime']
        if media.get('seasonYear'):
            details.append(str(media['seasonYear']))
        detail_label.set_text(' · '.join(details))
        choice.set_tooltip_text(title)
        def _open_card(*_args, item=media, btn=choice):
            self._last_catalog_card = btn
            self.open_anime(item, origin='catalog')

        choice.connect('clicked', _open_card)
        self.catalog_grid.append(choice)

        cover = (media.get('coverImage') or {}).get('large') or (media.get('coverImage') or {}).get(
            'medium'
        )
        if cover:
            future = IMAGE_POOL.submit(self._load_cover_texture, media.get('id'), cover)
            future.add_done_callback(
                lambda result, img=picture, stack=cover_stack: GLib.idle_add(
                    self.set_cover, img, stack, result
                )
            )

    def _load_cover_texture(self: AnimeAppProtocol, media_id, url):
        """Download and decode a cover image into a Gdk.Texture off the main thread."""
        path = self.cached_cover(media_id, url)
        return Gdk.Texture.new_from_filename(str(path))

    @staticmethod
    def cached_cover(media_id, url):
        cache = Path.home() / '.cache' / 'anime-nyaa' / 'covers'
        cache.mkdir(parents=True, exist_ok=True)
        path = cache / f'{media_id}.img'
        if not path.is_file():
            request = Request(url, headers={'User-Agent': 'AnimeNyaa/1.0'})
            with urlopen(request, timeout=15) as response:
                data = response.read(3_000_000)
            temporary = path.with_suffix('.tmp')
            temporary.write_bytes(data)
            temporary.replace(path)
        return path

    @staticmethod
    def set_cover(picture, cover_stack, future):
        try:
            result = future.result()
            texture = (
                result
                if isinstance(result, Gdk.Texture)
                else Gdk.Texture.new_from_filename(str(result))
            )
            picture.set_paintable(texture)
            cover_stack.set_visible_child_name('cover')
        except Exception:
            pass
        return False
