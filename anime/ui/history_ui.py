"""History page with readable release details and playback actions."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from ..storage import history, settings, watch_progress
from .i18n import tr
from .loader import bind_widgets, load_ui

if TYPE_CHECKING:
    from gi.repository import Gtk

    from .contracts import AnimeAppProtocol


class HistoryUI:
    if TYPE_CHECKING:
        history_count: Gtk.Label
        history_list: Gtk.ListBox
        history_scroll: Gtk.ScrolledWindow

    def build_history_page(self: AnimeAppProtocol):
        builder = load_ui('history_page')
        bind_widgets(self, builder, 'history_count', 'history_list')
        clear_button = builder.get_object('clear_history_button')
        clear_button.connect('clicked', lambda *_: self.clear_history())
        self.set_pointer_cursor(clear_button)
        self._install_smooth_scroll(builder.get_object('history_scroll'))
        return builder.get_object('history_page')

    def show_history(self: AnimeAppProtocol):
        self.refresh_history_page()
        self.stack.set_visible_child_name('history')
        self.show_notice(tr(f'{len(history.load())} reproduções no histórico.'))

    def refresh_history_page(self: AnimeAppProtocol):
        self.clear_list(self.history_list)
        rows = history.load()[:100]
        self.history_count.set_text(tr(f'{len(rows)} reproduções'))
        for item in rows:
            title = item.get('title') or tr('Anime sem título')
            episode = item.get('episode_file') or item.get('release') or tr('Release desconhecida')
            released = item.get('release') or ''
            watched = self.history_timestamp(item.get('watched_at', ''))
            resume_text = ''
            if settings.resume_playback():
                resume_info = watch_progress.get_resume_position(
                    anime_id=item.get('anilist_id'),
                    episode_number=item.get('episode_number'),
                    magnet=item.get('magnet'),
                    file_index=item.get('file_index'),
                    stream_url=item.get('stream_url'),
                )
                if resume_info:
                    ts = watch_progress.format_timestamp(resume_info['position'])
                    resume_text = tr(f'Continuar de {ts}')
                elif item.get('position_seconds'):
                    pos = float(item['position_seconds'])
                    dur = float(item.get('duration_seconds') or 0.0)
                    if pos >= watch_progress.MIN_RESUME_SECONDS and not watch_progress.is_near_end(pos, dur):
                        resume_text = tr(f'Continuar de {watch_progress.format_timestamp(pos)}')
            details = '   ·   '.join(
                value for value in (episode, resume_text, item.get('size', ''), watched) if value
            )

            builder = load_ui('history_row')
            row = builder.get_object('row')
            row._history_item = item  # type: ignore[attr-defined]
            row.set_title(title)
            row.set_subtitle(details)
            if released and released != episode:
                row.set_tooltip_text(released)
            play_button = builder.get_object('play_button')
            if resume_text:
                play_button.set_label(tr('Continuar'))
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
            self.history_list.append(row)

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
