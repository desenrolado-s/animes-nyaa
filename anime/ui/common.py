"""Shared GTK styling and small widget helpers."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.request import Request, urlopen

import gi
gi.require_version('Adw', '1')
gi.require_version('Gdk', '4.0')
gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gdk, GLib, Gtk

from .i18n import tr

if TYPE_CHECKING:
    from .contracts import AnimeAppProtocol

IMAGE_POOL = ThreadPoolExecutor(max_workers=6, thread_name_prefix='anime-cover')
CATEGORY_CODES = ('1_0', '1_2', '1_3', '1_4')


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

    def _load_episode_cover(self: AnimeAppProtocol, cover_frame, cover_picture, number):
        covers = getattr(self, 'current_episode_covers', None) or {}
        url = covers.get(number)
        if not url or not self.current_anime:
            cover_frame.set_visible(False)
            cover_picture.set_visible(False)
            return
        loaded_urls = getattr(self, '_episode_cover_urls', None)
        if loaded_urls is None:
            loaded_urls = {}
            self._episode_cover_urls = loaded_urls
        if loaded_urls.get(id(cover_picture)) == url and cover_frame.get_visible():
            return
        loaded_urls[id(cover_picture)] = url
        media_id = self.current_anime.get('id')
        mal_id = self.current_anime.get('idMal')
        cache_key = f'mal-{mal_id}' if mal_id else f'al-{media_id}'
        cover_frame.set_visible(True)
        future = IMAGE_POOL.submit(self.cached_episode_cover, cache_key, number, url)
        future.add_done_callback(
            lambda result, frame=cover_frame, pic=cover_picture, aid=media_id: GLib.idle_add(
                self._set_episode_cover, frame, pic, result, aid,
            )
        )

    def _set_episode_cover(self: AnimeAppProtocol, cover_frame, cover_picture, future, media_id):
        if not cover_picture.get_parent() or not self.current_anime or self.current_anime.get('id') != media_id:
            return False
        try:
            texture = Gdk.Texture.new_from_filename(str(future.result()))
            cover_picture.set_paintable(texture)
            cover_picture.set_visible(True)
        except Exception:
            cover_picture.set_visible(False)
            cover_frame.set_visible(False)
        return False
