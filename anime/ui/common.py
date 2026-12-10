"""Shared GTK styling and small widget helpers."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.request import Request, urlopen

import gi
gi.require_version('Adw', '1')
gi.require_version('Gdk', '4.0')
gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gdk, GLib, Gtk

from ..storage import settings
from .i18n import tr

if TYPE_CHECKING:
    from .contracts import AnimeAppProtocol

IMAGE_POOL = ThreadPoolExecutor(max_workers=6, thread_name_prefix='anime-cover')
CATEGORY_CODES = ('1_0', '1_2', '1_3', '1_4')
_EN_MONTHS = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')
_PT_MONTHS = ('jan', 'fev', 'mar', 'abr', 'mai', 'jun', 'jul', 'ago', 'set', 'out', 'nov', 'dez')


class CommonUI:
    @staticmethod
    def set_pointer_cursor(*widgets):
        for widget in widgets:
            widget.set_cursor_from_name('pointer')

    def show_notice(self: AnimeAppProtocol, message):
        self.notification_label.set_text(tr(message))
        self.notification_revealer.set_reveal_child(True)
        if getattr(self, 'notification_timeout', 0):
            GLib.source_remove(self.notification_timeout)
        self.notification_timeout = GLib.timeout_add_seconds(5, self.dismiss_notification)

    def dismiss_notification(self: AnimeAppProtocol):
        self.notification_revealer.set_reveal_child(False)
        self.notification_timeout = 0
        return False

    @staticmethod
    def clear_list(widget):
        while widget.get_first_child():
            widget.remove(widget.get_first_child())

    @staticmethod
    def _install_smooth_scroll(scrolled: Gtk.ScrolledWindow) -> None:
        """Animate discrete mouse-wheel steps on a Gtk.ScrolledWindow."""
        vadj = scrolled.get_vadjustment()
        state = {'target': vadj.get_value(), 'animating': False}

        def apply_value(value: float) -> None:
            state['animating'] = True
            try:
                vadj.set_value(value)
            finally:
                state['animating'] = False

        target = Adw.CallbackAnimationTarget.new(apply_value)
        animation = Adw.TimedAnimation.new(scrolled, 0.0, 0.0, 180, target)
        animation.set_easing(Adw.Easing.EASE_OUT_CUBIC)

        def on_value_changed(_adj: Gtk.Adjustment) -> None:
            if not state['animating'] and animation.get_state() == Adw.AnimationState.PLAYING:
                animation.pause()

        vadj.connect('value-changed', on_value_changed)

        controller = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
        controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

        def on_scroll(ctrl: Gtk.EventControllerScroll, _dx: float, dy: float) -> bool:
            if ctrl.get_unit() != Gdk.ScrollUnit.WHEEL or dy == 0:
                return False
            mods = ctrl.get_current_event_state()
            if mods & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK):
                return False

            current = vadj.get_value()
            lower = vadj.get_lower()
            max_y = max(lower, vadj.get_upper() - vadj.get_page_size())
            if max_y <= lower:
                return False

            base = (
                state['target'] if animation.get_state() == Adw.AnimationState.PLAYING else current
            )
            base = max(lower, min(max_y, base))
            step = max(vadj.get_step_increment(), min(vadj.get_page_size() * 0.16, 140.0), 100.0)
            next_y = max(lower, min(max_y, base + dy * step))
            if next_y == current and base == current:
                return False

            state['target'] = next_y
            animation.pause()
            animation.set_value_from(current)
            animation.set_value_to(next_y)
            animation.reset()
            animation.play()
            return True

        controller.connect('scroll', on_scroll)
        scrolled.add_controller(controller)

    @staticmethod
    def cached_episode_cover(cache_key, number, url):
        cache = Path.home() / '.cache' / 'anime-nyaa' / 'episode-covers' / str(cache_key)
        cache.mkdir(parents=True, exist_ok=True)
        path = cache / f'{int(number)}.img'
        if not path.is_file():
            request = Request(url, headers={'User-Agent': 'AnimeNyaa/1.0'})
            with urlopen(request, timeout=15) as response:
                data = response.read(3_000_000)
            temporary = path.with_suffix('.tmp')
            temporary.write_bytes(data)
            temporary.replace(path)
        return path

    @staticmethod
    def format_episode_airdate(iso_date: str) -> str:
        if not iso_date:
            return ''
        try:
            dt = datetime.strptime(iso_date[:10], '%Y-%m-%d')
        except ValueError:
            return ''
        if settings.language() == 'en':
            return f'{_EN_MONTHS[dt.month - 1]} {dt.day}, {dt.year}'
        return f'{dt.day} {_PT_MONTHS[dt.month - 1]} {dt.year}'

    @staticmethod
    def _sync_episode_cover_chrome(
        cover_frame,
        *,
        number_badge=None,
        cover_watched_badge=None,
        cover_watched_bar=None,
        suffix_watched_badge=None,
        is_watched: bool = False,
    ) -> None:
        has_cover = bool(cover_frame.get_visible())
        if number_badge is not None:
            number_badge.set_visible(not has_cover)
        if cover_watched_badge is not None:
            cover_watched_badge.set_visible(has_cover and is_watched)
        if cover_watched_bar is not None:
            cover_watched_bar.set_visible(has_cover and is_watched)
        if suffix_watched_badge is not None:
            suffix_watched_badge.set_visible((not has_cover) and is_watched)

    def _load_episode_cover(
        self: AnimeAppProtocol,
        cover_frame,
        cover_picture,
        number,
        *,
        number_badge=None,
        cover_watched_badge=None,
        cover_watched_bar=None,
        suffix_watched_badge=None,
        is_watched: bool = False,
    ):
        covers = getattr(self, 'current_episode_covers', None) or {}
        url = covers.get(number)
        if not url or not self.current_anime:
            cover_frame.set_visible(False)
            cover_picture.set_visible(False)
            self._sync_episode_cover_chrome(
                cover_frame,
                number_badge=number_badge,
                cover_watched_badge=cover_watched_badge,
                cover_watched_bar=cover_watched_bar,
                suffix_watched_badge=suffix_watched_badge,
                is_watched=is_watched,
            )
            return
        loaded_urls = getattr(self, '_episode_cover_urls', None)
        if loaded_urls is None:
            loaded_urls = {}
            self._episode_cover_urls = loaded_urls
        if loaded_urls.get(id(cover_picture)) == url and cover_frame.get_visible():
            self._sync_episode_cover_chrome(
                cover_frame,
                number_badge=number_badge,
                cover_watched_badge=cover_watched_badge,
                cover_watched_bar=cover_watched_bar,
                suffix_watched_badge=suffix_watched_badge,
                is_watched=is_watched,
            )
            return
        loaded_urls[id(cover_picture)] = url
        media_id = self.current_anime.get('id')
        mal_id = self.current_anime.get('idMal')
        cache_key = f'mal-{mal_id}' if mal_id else f'al-{media_id}'
        cover_frame.set_visible(True)
        self._sync_episode_cover_chrome(
            cover_frame,
            number_badge=number_badge,
            cover_watched_badge=cover_watched_badge,
            cover_watched_bar=cover_watched_bar,
            suffix_watched_badge=suffix_watched_badge,
            is_watched=is_watched,
        )
        future = IMAGE_POOL.submit(self.cached_episode_cover, cache_key, number, url)
        future.add_done_callback(
            lambda result, frame=cover_frame, pic=cover_picture, aid=media_id, nb=number_badge, cwb=cover_watched_badge, cbar=cover_watched_bar, swb=suffix_watched_badge, ep=number: GLib.idle_add(
                self._set_episode_cover, frame, pic, result, aid, nb, cwb, cbar, swb, ep,
            )
        )

    def _set_episode_cover(
        self: AnimeAppProtocol,
        cover_frame,
        cover_picture,
        future,
        media_id,
        number_badge=None,
        cover_watched_badge=None,
        cover_watched_bar=None,
        suffix_watched_badge=None,
        episode_number=None,
    ):
        if not cover_picture.get_parent() or not self.current_anime or self.current_anime.get('id') != media_id:
            return False
        watched = episode_number in getattr(self, 'watched_episodes', set()) if episode_number is not None else False
        try:
            texture = Gdk.Texture.new_from_filename(str(future.result()))
            cover_picture.set_paintable(texture)
            cover_picture.set_visible(True)
        except Exception:
            cover_picture.set_visible(False)
            cover_frame.set_visible(False)
            self._sync_episode_cover_chrome(
                cover_frame,
                number_badge=number_badge,
                cover_watched_badge=cover_watched_badge,
                cover_watched_bar=cover_watched_bar,
                suffix_watched_badge=suffix_watched_badge,
                is_watched=watched,
            )
        return False
