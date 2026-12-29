"""AniList catalogue page and asynchronous cover loading."""

from __future__ import annotations

import threading
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.request import Request, urlopen

import cairo
import gi

gi.require_version('Gdk', '4.0')
gi.require_version('Gtk', '4.0')
from gi.repository import Gdk, GLib, Gtk

from ..services.metadata import anilist
from .common import IMAGE_POOL, draw_vector_spinner
from .i18n import tr
from .loader import bind_widgets, load_ui

if TYPE_CHECKING:
    from .contracts import AnimeAppProtocol

_CATALOG_CHUNK_SIZE = 6
# has to be a size that do not interfer with load more
_CATALOG_MAX_MOUNTED_CARDS = 80
_CATALOG_WINDOW_STEP = 12
_CATALOG_EDGE_MARGIN_PX = 240.0
_CATALOG_DEFAULT_COLUMNS = 6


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
        self.show_notice_once('catalog', 'Escolha um anime do catálogo para pesquisar releases no Nyaa.')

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

        def _on_boundary_scroll(direction: int) -> None:
            if getattr(self, '_restoring_catalog_scroll', False) or getattr(
                self, '_adjusting_catalog_window', False
            ):
                return
            if hasattr(self, 'stack') and self.stack.get_visible_child_name() == 'catalog':
                self._schedule_catalog_window_update(direction)

        def _on_edge_overshot(_scrolled: Gtk.ScrolledWindow, pos: Gtk.PositionType) -> None:
            if pos == Gtk.PositionType.BOTTOM:
                _on_boundary_scroll(1)
            elif pos == Gtk.PositionType.TOP:
                _on_boundary_scroll(-1)

        self._install_smooth_scroll(
            self.catalog_scrolled,
            on_boundary_scroll=_on_boundary_scroll,
        )
        self.catalog_scrolled.connect('edge-overshot', _on_edge_overshot)
        self._catalog_saved_scroll = 0.0
        self._catalog_last_scroll_val = 0.0
        self._restoring_catalog_scroll = False
        self._reset_catalog_window_state()
        vadj = self.catalog_scrolled.get_vadjustment()
        if vadj is not None:

            def _track_scroll(adj: Gtk.Adjustment) -> None:
                if getattr(self, '_restoring_catalog_scroll', False) or getattr(
                    self, '_adjusting_catalog_window', False
                ):
                    return
                if hasattr(self, 'stack') and self.stack.get_visible_child_name() == 'catalog':
                    val = adj.get_value()
                    prev_val = float(getattr(self, '_catalog_last_scroll_val', val))
                    self._catalog_last_scroll_val = val
                    if val > 0.0 or (adj.get_upper() - adj.get_page_size()) > 0.0:
                        self._catalog_saved_scroll = val
                    direction = -1 if val < prev_val - 0.5 else (1 if val > prev_val + 0.5 else 0)
                    if direction != 0:
                        self._schedule_catalog_window_update(direction)

            vadj.connect('value-changed', _track_scroll)

        return builder.get_object('catalog_page')

    def _schedule_catalog_window_update(self: AnimeAppProtocol, direction: int) -> None:
        self._catalog_pending_scroll_dir = direction
        if getattr(self, '_catalog_window_source', 0):
            return

        def _run_update() -> bool:
            self._catalog_window_source = 0
            if getattr(self, '_restoring_catalog_scroll', False) or getattr(
                self, '_adjusting_catalog_window', False
            ):
                return False
            scrolled = getattr(self, 'catalog_scrolled', None)
            if scrolled is None:
                return False
            vadj = scrolled.get_vadjustment()
            if vadj is None:
                return False
            pending_dir = int(getattr(self, '_catalog_pending_scroll_dir', 0))
            self._catalog_pending_scroll_dir = 0
            self._update_catalog_window_for_scroll(vadj, direction=pending_dir)
            return False

        self._catalog_window_source = GLib.idle_add(_run_update)

    def _reset_catalog_window_state(self: AnimeAppProtocol) -> None:
        window_source = getattr(self, '_catalog_window_source', 0)
        if window_source:
            GLib.source_remove(window_source)
        self._catalog_window_source = 0
        post_load_source = getattr(self, '_catalog_post_load_scroll_source', 0)
        if post_load_source:
            GLib.source_remove(post_load_source)
        self._catalog_post_load_scroll_source = 0
        self._catalog_auto_advance_on_load = False
        self._catalog_pending_scroll_dir = 0
        self._catalog_last_scroll_val = 0.0
        self._release_mounted_catalog_cards()
        self._catalog_items = []
        self._catalog_window_start = 0
        self._catalog_window_end = 0
        self._catalog_mounted_cards = deque()
        self._adjusting_catalog_window = False

    def _release_mounted_catalog_cards(self: AnimeAppProtocol) -> None:
        mounted = getattr(self, '_catalog_mounted_cards', None)
        if not mounted:
            return
        while mounted:
            _choice, picture = mounted.popleft()
            picture.set_paintable(None)

    def _catalog_column_count(self: AnimeAppProtocol) -> int:
        grid = getattr(self, 'catalog_grid', None)
        if grid is None:
            return _CATALOG_DEFAULT_COLUMNS
        first = grid.get_first_child()
        if first is None:
            return _CATALOG_DEFAULT_COLUMNS
        first_y = first.get_allocation().y
        if first.get_width() <= 0 or first.get_height() <= 0:
            return _CATALOG_DEFAULT_COLUMNS
        cols = 0
        child = first
        while child is not None:
            alloc = child.get_allocation()
            if alloc.y != first_y:
                break
            cols += 1
            child = child.get_next_sibling()
        return max(1, cols)

    def _catalog_row_height(self: AnimeAppProtocol, cols: int) -> float:
        grid = getattr(self, 'catalog_grid', None)
        if grid is None:
            return 0.0
        first = grid.get_first_child()
        if first is None:
            return 0.0
        row_spacing = float(grid.get_row_spacing())
        first_height = float(first.get_height())
        if cols > 0:
            idx = 0
            child = first
            while child is not None and idx < cols:
                child = child.get_next_sibling()
                idx += 1
            if child is not None:
                delta = float(child.get_allocation().y - first.get_allocation().y)
                if delta > 0.0:
                    return delta
        if first_height > 0.0:
            return first_height + row_spacing
        return 0.0

    def _remove_flowbox_card(
        self: AnimeAppProtocol, choice: Gtk.Widget, picture: Gtk.Picture
    ) -> None:
        picture.set_paintable(None)
        grid = getattr(self, 'catalog_grid', None)
        if grid is None:
            return
        parent = choice.get_parent()
        if isinstance(parent, Gtk.FlowBoxChild) and parent.get_parent() is grid:
            grid.remove(parent)
        elif parent is grid:
            grid.remove(choice)

    def _trim_catalog_top(
        self: AnimeAppProtocol, *, max_cards: int = _CATALOG_MAX_MOUNTED_CARDS
    ) -> tuple[int, float]:
        mounted = getattr(self, '_catalog_mounted_cards', None)
        if not mounted or len(mounted) <= max_cards:
            return 0, 0.0
        cols = self._catalog_column_count()
        excess = len(mounted) - max_cards
        drop = ((excess + cols - 1) // cols) * cols
        max_drop = max(0, len(mounted) - cols)
        drop = min(drop, max_drop)
        if drop <= 0:
            return 0, 0.0
        row_height = self._catalog_row_height(cols)
        removed = 0
        while removed < drop and mounted:
            choice, picture = mounted.popleft()
            self._remove_flowbox_card(choice, picture)
            removed += 1
        self._catalog_window_start = getattr(self, '_catalog_window_start', 0) + removed
        rows_removed = removed / cols if cols > 0 else 0.0
        return removed, rows_removed * row_height

    def _trim_catalog_bottom(
        self: AnimeAppProtocol, *, max_cards: int = _CATALOG_MAX_MOUNTED_CARDS
    ) -> int:
        mounted = getattr(self, '_catalog_mounted_cards', None)
        if not mounted or len(mounted) <= max_cards:
            return 0
        cols = self._catalog_column_count()
        excess = len(mounted) - max_cards
        drop = ((excess + cols - 1) // cols) * cols
        max_drop = max(0, len(mounted) - cols)
        drop = min(drop, max_drop)
        if drop <= 0:
            return 0
        removed = 0
        while removed < drop and mounted:
            choice, picture = mounted.pop()
            self._remove_flowbox_card(choice, picture)
            removed += 1
        self._catalog_window_end = getattr(self, '_catalog_window_end', 0) - removed
        return removed

    def _is_catalog_near_bottom(self: AnimeAppProtocol) -> bool:
        scrolled = getattr(self, 'catalog_scrolled', None)
        if scrolled is None:
            return False
        vadj = scrolled.get_vadjustment()
        if vadj is None:
            return False
        upper = vadj.get_upper()
        page_size = vadj.get_page_size()
        if upper <= page_size:
            return False
        return (upper - (vadj.get_value() + page_size)) <= _CATALOG_EDGE_MARGIN_PX

    def _advance_catalog_after_load_more(
        self: AnimeAppProtocol, *, advance_window: bool
    ) -> None:
        """Optionally mount buffered items and smoothly glide forward to reveal new cards."""
        if getattr(self, '_restoring_catalog_scroll', False) or getattr(
            self, '_adjusting_catalog_window', False
        ):
            return
        scrolled = getattr(self, 'catalog_scrolled', None)
        if scrolled is None:
            return
        vadj = scrolled.get_vadjustment()
        if vadj is None:
            return
        if hasattr(self, 'stack') and self.stack.get_visible_child_name() != 'catalog':
            return

        if advance_window:
            self._update_catalog_window_for_scroll(vadj, direction=1)

        post_load_source = getattr(self, '_catalog_post_load_scroll_source', 0)
        if post_load_source:
            GLib.source_remove(post_load_source)

        def _glide() -> bool:
            self._catalog_post_load_scroll_source = 0
            if getattr(self, '_restoring_catalog_scroll', False) or getattr(
                self, '_adjusting_catalog_window', False
            ):
                return False
            sc = getattr(self, 'catalog_scrolled', None)
            if sc is None:
                return False
            adj = sc.get_vadjustment()
            if adj is None:
                return False
            cols = self._catalog_column_count()
            row_height = self._catalog_row_height(cols)
            page_size = adj.get_page_size()
            delta = row_height if row_height > 0.0 else min(max(page_size * 0.45, 180.0), 360.0)
            delta = max(120.0, min(delta, max(120.0, page_size * 0.8)))
            scroller = getattr(sc, '_smooth_scroll_by', None)
            if callable(scroller):
                scroller(delta)
            return False

        # Defer until GTK finishes layout so vadj upper reflects newly mounted cards.
        self._catalog_post_load_scroll_source = GLib.idle_add(_glide)

    def _adjust_catalog_scroll(self: AnimeAppProtocol, delta_y: float) -> None:
        if abs(delta_y) < 0.5:
            return
        scrolled = getattr(self, 'catalog_scrolled', None)
        if scrolled is None:
            return
        vadj = scrolled.get_vadjustment()
        if vadj is None:
            return
        shifter = getattr(scrolled, '_shift_smooth_scroll', None)
        if callable(shifter):
            shifter(delta_y)
            new_val = vadj.get_value()
        else:
            new_val = max(0.0, vadj.get_value() + delta_y)
            vadj.set_value(new_val)
        self._catalog_saved_scroll = new_val
        self._catalog_last_scroll_val = new_val

    def _update_catalog_window_for_scroll(
        self: AnimeAppProtocol, adj: Gtk.Adjustment, *, direction: int = 0
    ) -> None:
        items = getattr(self, '_catalog_items', None)
        mounted = getattr(self, '_catalog_mounted_cards', None)
        if not items or mounted is None:
            return
        if getattr(self, '_catalog_append_source', 0):
            return
        upper = adj.get_upper()
        page_size = adj.get_page_size()
        if upper <= page_size:
            return
        val = adj.get_value()
        window_start = getattr(self, '_catalog_window_start', 0)
        window_end = getattr(self, '_catalog_window_end', 0)
        cols = self._catalog_column_count()
        step = max(cols, ((_CATALOG_WINDOW_STEP + cols - 1) // cols) * cols)
        row_height = self._catalog_row_height(cols)

        # Scrolling near the top: re-mount earlier cards and trim excess from the bottom.
        if direction <= 0 and val <= _CATALOG_EDGE_MARGIN_PX and window_start > 0:
            self._adjusting_catalog_window = True
            try:
                new_start = max(0, window_start - step)
                to_prepend = items[new_start:window_start]
                for media in reversed(to_prepend):
                    self.add_media_card(media, prepend=True)
                self._catalog_window_start = new_start
                self._trim_catalog_bottom()
                rows_added = len(to_prepend) / cols if cols > 0 else 0.0
                self._adjust_catalog_scroll(rows_added * row_height)
            finally:
                self._adjusting_catalog_window = False
            return

        # Scrolling near the bottom: re-mount later cards and trim excess from the top.
        distance_from_bottom = upper - (val + page_size)
        if (
            direction >= 0
            and distance_from_bottom <= _CATALOG_EDGE_MARGIN_PX
            and window_end < len(items)
        ):
            self._adjusting_catalog_window = True
            try:
                new_end = min(len(items), window_end + step)
                to_append = items[window_end:new_end]
                for media in to_append:
                    self.add_media_card(media)
                self._catalog_window_end = new_end
                _removed, shift_y = self._trim_catalog_top()
                self._adjust_catalog_scroll(-shift_y)
            finally:
                self._adjusting_catalog_window = False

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
            self._reset_catalog_window_state()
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
            self._catalog_auto_advance_on_load = self._is_catalog_near_bottom()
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
            self._catalog_auto_advance_on_load = False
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

        if reset:
            self._reset_catalog_window_state()
        if not hasattr(self, '_catalog_items'):
            self._catalog_items = []
        if not hasattr(self, '_catalog_mounted_cards'):
            self._catalog_mounted_cards = deque()
        if not hasattr(self, '_catalog_window_start'):
            self._catalog_window_start = 0
        if not hasattr(self, '_catalog_window_end'):
            self._catalog_window_end = 0

        if not rows:
            self._catalog_auto_advance_on_load = False
            self._set_more_controls(visible=self.catalog_has_next, loading=False)
            return False

        should_advance = bool(
            not reset
            and getattr(self, '_catalog_auto_advance_on_load', False)
            and self._is_catalog_near_bottom()
        )
        self._catalog_auto_advance_on_load = False

        prev_total = len(self._catalog_items)
        self._catalog_items.extend(rows)

        # Keep loaded pages buffered without pruning visible top cards or
        # pulling the scroll position downward. Only mount up to remaining
        # window capacity when the current window reaches the tail.
        mounted_count = len(self._catalog_mounted_cards)
        if reset:
            rows_to_mount = rows[:_CATALOG_MAX_MOUNTED_CARDS]
        elif self._catalog_window_end == prev_total and mounted_count < _CATALOG_MAX_MOUNTED_CARDS:
            rows_to_mount = rows[: _CATALOG_MAX_MOUNTED_CARDS - mounted_count]
        else:
            rows_to_mount = []

        if not rows_to_mount:
            self._set_more_controls(visible=self.catalog_has_next, loading=False)
            if should_advance:
                self._advance_catalog_after_load_more(advance_window=True)
            return False

        def _append_batch(batch_rows):
            self._adjusting_catalog_window = True
            try:
                for media in batch_rows:
                    self.add_media_card(media)
                self._catalog_window_end += len(batch_rows)
            finally:
                self._adjusting_catalog_window = False

        # Append cards in small idle batches so the frame clock keeps animations fluid.
        index = 0
        if reset:
            _append_batch(rows_to_mount[:_CATALOG_CHUNK_SIZE])
            index = _CATALOG_CHUNK_SIZE
            if index >= len(rows_to_mount):
                self._set_more_controls(visible=self.catalog_has_next, loading=False)
                return False

        pending = {'index': index}

        def append_chunk():
            current_id = getattr(self, '_catalog_request_id', request_id)
            if request_id is not None and request_id != current_id:
                self._catalog_append_source = 0
                return False
            start = pending['index']
            end = min(start + _CATALOG_CHUNK_SIZE, len(rows_to_mount))
            _append_batch(rows_to_mount[start:end])
            pending['index'] = end
            if end >= len(rows_to_mount):
                self._catalog_append_source = 0
                self._set_more_controls(visible=self.catalog_has_next, loading=False)
                if should_advance:
                    self._advance_catalog_after_load_more(advance_window=False)
                return False
            return True

        self._catalog_append_source = GLib.idle_add(append_chunk)
        return False

    def add_media_card(self: AnimeAppProtocol, media, *, prepend: bool = False):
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
        if prepend:
            self.catalog_grid.insert(choice, 0)
        else:
            self.catalog_grid.append(choice)

        mounted = getattr(self, '_catalog_mounted_cards', None)
        if mounted is None:
            mounted = deque()
            self._catalog_mounted_cards = mounted
        if prepend:
            mounted.appendleft((choice, picture))
        else:
            mounted.append((choice, picture))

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
        if picture.get_parent() is None or cover_stack.get_parent() is None:
            return False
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
