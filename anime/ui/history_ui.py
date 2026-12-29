"""History page with lazy scroll rendering, posters, resume progress, and search filter."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

import gi

gi.require_version('Gdk', '4.0')
gi.require_version('GLib', '2.0')
from gi.repository import Gdk, GLib

from ..storage import history, settings, watch_progress
from .common import IMAGE_POOL
from .i18n import tr
from .loader import bind_widgets, load_ui

if TYPE_CHECKING:
    from gi.repository import Gtk

    from .contracts import AnimeAppProtocol

HISTORY_RENDER_BATCH_SIZE = 20
_LAZY_SCROLL_THRESHOLD_PX = 240.0


class HistoryUI:
    if TYPE_CHECKING:
        history_count: Gtk.Label
        history_list: Gtk.ListBox
        history_scroll: Gtk.ScrolledWindow
        history_search_entry: Gtk.SearchEntry
        clear_history_button: Gtk.Button

    def build_history_page(self: AnimeAppProtocol):
        builder = load_ui('history_page')
        bind_widgets(self, builder, 'history_count', 'history_list')
        self.history_search_entry = builder.get_object('history_search_entry')
        if self.history_search_entry is not None:
            self.history_search_entry.connect(
                'search-changed', lambda *_: self.refresh_history_page()
            )
        clear_button = builder.get_object('clear_history_button')
        self.clear_history_button = clear_button
        clear_button.connect('clicked', lambda *_: self.clear_history())
        self.set_pointer_cursor(clear_button)

        scroll = builder.get_object('history_scroll')
        self.history_scroll = scroll
        self._install_smooth_scroll(scroll)
        vadj = scroll.get_vadjustment()
        if vadj is not None:
            vadj.connect('value-changed', self._on_history_scroll_changed)

        self._history_filtered_rows: list[dict[str, Any]] = []
        self._history_rendered_count = 0
        return builder.get_object('history_page')

    def show_history(self: AnimeAppProtocol):
        self.refresh_history_page()
        self.stack.set_visible_child_name('history')
        self.show_notice_once('history', tr(f'{len(history.load())} reproduções no histórico.'))

    def _on_history_scroll_changed(self: AnimeAppProtocol, adj: Gtk.Adjustment) -> None:
        if self._history_rendered_count >= len(self._history_filtered_rows):
            return
        if adj.get_value() + adj.get_page_size() >= adj.get_upper() - _LAZY_SCROLL_THRESHOLD_PX:
            self._append_history_batch()

    def refresh_history_page(self: AnimeAppProtocol):
        self.clear_list(self.history_list)
        all_rows = history.load()
        search_entry = getattr(self, 'history_search_entry', None)
        needle = search_entry.get_text().strip().lower() if search_entry is not None else ''
        if needle:
            rows = [
                item for item in all_rows
                if needle in str(item.get('title') or '').lower()
                or needle in str(item.get('episode_file') or '').lower()
                or needle in str(item.get('release') or '').lower()
            ]
        else:
            rows = all_rows

        self._history_filtered_rows = rows
        self._history_rendered_count = 0
        self.history_count.set_text(tr(f'{len(rows)} reproduções'))
        clear_button = getattr(self, 'clear_history_button', None)
        if clear_button is not None:
            clear_button.set_sensitive(bool(all_rows))

        scroll = getattr(self, 'history_scroll', None)
        if scroll is not None:
            vadj = scroll.get_vadjustment()
            if vadj is not None:
                vadj.set_value(0.0)

        self._append_history_batch()

    def _append_history_batch(self: AnimeAppProtocol) -> None:
        rows = getattr(self, '_history_filtered_rows', [])
        start = getattr(self, '_history_rendered_count', 0)
        end = min(start + HISTORY_RENDER_BATCH_SIZE, len(rows))
        if start >= end:
            return

        resume_enabled = settings.resume_playback()
        for item in rows[start:end]:
            title = item.get('title') or tr('Anime sem título')
            episode = item.get('episode_file') or item.get('release') or tr('Release desconhecida')
            released = item.get('release') or ''
            watched = self.history_timestamp(item.get('watched_at', ''))
            resume_text = ''
            progress_fraction = 0.0
            if resume_enabled:
                resume_info = watch_progress.get_resume_position(
                    anime_id=item.get('anilist_id'),
                    episode_number=item.get('episode_number'),
                    magnet=item.get('magnet'),
                    file_index=item.get('file_index'),
                    stream_url=item.get('stream_url'),
                )
                if resume_info:
                    pos = float(resume_info['position'])
                    dur = float(resume_info.get('duration') or item.get('duration_seconds') or 0.0)
                    ts = watch_progress.format_timestamp(pos)
                    resume_text = tr(f'Continuar de {ts}')
                    if dur > 0:
                        progress_fraction = max(0.0, min(pos / dur, 1.0))
                elif item.get('position_seconds'):
                    pos = float(item['position_seconds'])
                    dur = float(item.get('duration_seconds') or 0.0)
                    if pos >= watch_progress.MIN_RESUME_SECONDS and not watch_progress.is_near_end(
                        pos, dur
                    ):
                        resume_text = tr(f'Continuar de {watch_progress.format_timestamp(pos)}')
                        if dur > 0:
                            progress_fraction = max(0.0, min(pos / dur, 1.0))

            details = '   ·   '.join(
                value for value in (episode, item.get('size', ''), watched) if value
            )

            builder = load_ui('history_row')
            row = builder.get_object('row')
            row._history_item = item  # type: ignore[attr-defined]
            row.set_title(title)
            row.set_subtitle(details)
            if released and released != episode:
                row.set_tooltip_text(released)

            progress_box = builder.get_object('progress_box')
            resume_badge = builder.get_object('resume_badge')
            progress_bar = builder.get_object('progress_bar')
            if resume_text and progress_box is not None:
                progress_box.set_visible(True)
                if resume_badge is not None:
                    resume_badge.set_text(resume_text)
                if progress_bar is not None:
                    if progress_fraction > 0:
                        progress_bar.set_fraction(progress_fraction)
                        progress_bar.set_visible(True)
                    else:
                        progress_bar.set_visible(False)

            play_button = builder.get_object('play_button')
            if resume_text:
                play_button.set_label(tr('Continuar'))
                play_button.add_css_class('suggested-action')
            play_button.connect(
                'clicked', lambda *_args, selected=item: self.play_history_item(selected)
            )
            row.connect(
                'activated', lambda *_args, selected=item: self.play_history_item(selected)
            )
            remove_button = builder.get_object('remove_button')
            remove_button.connect(
                'clicked', lambda *_args, selected=item: self.remove_history_item(selected)
            )
            self.set_pointer_cursor(play_button, remove_button)

            cover_picture = builder.get_object('cover_picture')
            cover_url = item.get('cover_url')
            cache_key = item.get('anilist_id') or abs(hash(str(cover_url)))
            if cover_picture is not None and cover_url:
                future = IMAGE_POOL.submit(self.cached_cover, cache_key, cover_url)
                future.add_done_callback(
                    lambda result, img=cover_picture: GLib.idle_add(
                        self._set_history_cover, img, result
                    )
                )

            self.history_list.append(row)

        self._history_rendered_count = end

    @staticmethod
    def _set_history_cover(picture: Gtk.Picture, future) -> bool:
        """Apply a downloaded poster texture if the row is still attached."""
        if not picture.get_parent():
            return False
        try:
            texture = Gdk.Texture.new_from_filename(str(future.result()))
            picture.set_paintable(texture)
            picture.set_visible(True)
        except Exception:
            pass
        return False

    @staticmethod
    def history_timestamp(value):
        try:
            return datetime.fromisoformat(value).astimezone().strftime('%d/%m/%Y %H:%M')
        except (TypeError, ValueError):
            return value

    def play_history_item(self: AnimeAppProtocol, item):
        self.play_item(
            item,
            use_current_anime=False,
            file_index=item.get('file_index'),
            file_name=item.get('episode_file'),
            episode_number=item.get('episode_number'),
        )

    def remove_history_item(self: AnimeAppProtocol, item):
        history.remove(item)
        self.refresh_history_page()

    def clear_history(self: AnimeAppProtocol):
        history.clear()
        self.refresh_history_page()
