"""Shared GTK styling and small widget helpers."""
from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import math
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.request import Request, urlopen

import cairo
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
_SPINNER_PERIOD_SECONDS = 1.35


def _ease_in_out_cubic(progress: float) -> float:
    if progress < 0.5:
        return 4.0 * progress * progress * progress
    return 1.0 - ((-2.0 * progress + 2.0) ** 3) / 2.0


def draw_vector_spinner(
    area: Gtk.DrawingArea,
    cr: cairo.Context,
    width: int,
    height: int,
    phase: float,
) -> None:
    """Draw a smooth frame-clock-driven indeterminate spinner arc."""
    size = min(width, height)
    if size <= 2:
        return
    cx = width / 2.0
    cy = height / 2.0
    stroke = max(2.2, size * 0.13)
    radius = (size - stroke) / 2.0 - 0.5
    rgba = area.get_color()

    cr.set_line_width(stroke)
    cr.set_line_cap(cairo.LINE_CAP_ROUND)

    # Subtle background track ring
    cr.set_source_rgba(rgba.red, rgba.green, rgba.blue, rgba.alpha * 0.2)
    cr.arc(cx, cy, radius, 0.0, math.tau)
    cr.stroke()

    # Continuous eased arc sweep synced to the display frame clock
    cycles = math.floor(phase / _SPINNER_PERIOD_SECONDS)
    progress = (phase / _SPINNER_PERIOD_SECONDS) % 1.0
    sweep_span = 0.65 * math.tau
    min_arc = 0.12 * math.tau
    base_rot = cycles * sweep_span + phase * 1.15 * math.pi - math.pi / 2.0

    if progress < 0.5:
        head = _ease_in_out_cubic(progress * 2.0) * sweep_span
        tail = 0.0
    else:
        head = sweep_span
        tail = _ease_in_out_cubic((progress - 0.5) * 2.0) * sweep_span

    cr.set_source_rgba(rgba.red, rgba.green, rgba.blue, rgba.alpha)
    cr.arc(cx, cy, radius, base_rot + tail, base_rot + head + min_arc)
    cr.stroke()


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

    def show_notice_once(self: AnimeAppProtocol, key: str, message) -> bool:
        shown = getattr(self, '_shown_notices', None)
        if shown is None:
            shown = set()
            self._shown_notices = shown
        if key in shown:
            return False
        shown.add(key)
        self.show_notice(message)
        return True

    def dismiss_notification(self: AnimeAppProtocol):
        self.notification_revealer.set_reveal_child(False)
        self.notification_timeout = 0
        return False

    @staticmethod
    def clear_list(widget):
        while widget.get_first_child():
            widget.remove(widget.get_first_child())

    @staticmethod
    def _install_smooth_scroll(
        scrolled: Gtk.ScrolledWindow,
        *,
        on_boundary_scroll: Callable[[int], None] | None = None,
    ) -> None:
        """Animate discrete mouse-wheel steps using a VSync tick callback."""
        vadj = scrolled.get_vadjustment()
        state = {
            'target': vadj.get_value(),
            'last_dir': 0,
            'tick_id': 0,
            'last_time_us': 0,
            'writing': False,
        }

        def stop_tick() -> None:
            tick_id = state['tick_id']
            if tick_id:
                scrolled.remove_tick_callback(tick_id)
                state['tick_id'] = 0
            state['last_time_us'] = 0
            state['last_dir'] = 0

        def on_tick(_widget: Gtk.Widget, frame_clock) -> int:
            now_us = frame_clock.get_frame_time()
            last_us = state['last_time_us']
            state['last_time_us'] = now_us
            dt = max(0.001, min((now_us - last_us) / 1_000_000.0, 0.05)) if last_us else 1.0 / 60.0

            lower = vadj.get_lower()
            max_y = max(lower, vadj.get_upper() - vadj.get_page_size())
            target = max(lower, min(max_y, state['target']))
            state['target'] = target
            current = vadj.get_value()
            delta = target - current

            if abs(delta) < 0.5:
                state['writing'] = True
                try:
                    vadj.set_value(target)
                finally:
                    state['writing'] = False
                state['tick_id'] = 0
                state['last_time_us'] = 0
                state['last_dir'] = 0
                return GLib.SOURCE_REMOVE

            # Frame-rate-independent exponential ease-out.
            alpha = 1.0 - (0.0005 ** dt)
            next_val = current + delta * alpha
            state['writing'] = True
            try:
                vadj.set_value(next_val)
            finally:
                state['writing'] = False
            return GLib.SOURCE_CONTINUE

        def on_value_changed(adj: Gtk.Adjustment) -> None:
            if not state['writing']:
                stop_tick()
                state['target'] = adj.get_value()

        def shift_smooth_scroll(delta_y: float) -> None:
            """Shift smooth-scroll target and current adjustment together when items re-window."""
            if abs(delta_y) < 0.5:
                return
            lower = vadj.get_lower()
            max_y = max(lower, vadj.get_upper() - vadj.get_page_size())
            new_val = max(lower, min(max_y, vadj.get_value() + delta_y))
            state['target'] = max(lower, min(max_y, state['target'] + delta_y))
            state['writing'] = True
            try:
                vadj.set_value(new_val)
            finally:
                state['writing'] = False

        def smooth_scroll_by(delta_y: float) -> bool:
            """Animate a relative vertical scroll step using the VSync tick callback."""
            if abs(delta_y) < 0.5:
                return False
            lower = vadj.get_lower()
            max_y = max(lower, vadj.get_upper() - vadj.get_page_size())
            if max_y <= lower:
                return False
            current = vadj.get_value()
            direction = 1 if delta_y > 0 else -1
            is_active = state['tick_id'] != 0
            reversing = is_active and state['last_dir'] != 0 and direction != state['last_dir']
            base = state['target'] if (is_active and not reversing) else current
            base = max(lower, min(max_y, base))
            next_y = max(lower, min(max_y, base + delta_y))

            if abs(next_y - current) < 0.5:
                stop_tick()
                state['target'] = current
                return False

            state['target'] = next_y
            state['last_dir'] = direction
            if not state['tick_id']:
                state['last_time_us'] = 0
                state['tick_id'] = scrolled.add_tick_callback(on_tick)
            return True

        scrolled._shift_smooth_scroll = shift_smooth_scroll  # type: ignore[attr-defined]
        scrolled._smooth_scroll_by = smooth_scroll_by  # type: ignore[attr-defined]
        vadj.connect('value-changed', on_value_changed)

        controller = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
        controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

        def on_scroll(ctrl: Gtk.EventControllerScroll, _dx: float, dy: float) -> bool:
            if ctrl.get_unit() != Gdk.ScrollUnit.WHEEL or dy == 0:
                return False
            mods = ctrl.get_current_event_state()
            if mods & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK):
                return False

            lower = vadj.get_lower()
            max_y = max(lower, vadj.get_upper() - vadj.get_page_size())
            if max_y <= lower:
                return False

            step = max(vadj.get_step_increment(), min(vadj.get_page_size() * 0.16, 140.0), 100.0)
            if not smooth_scroll_by(dy * step) and on_boundary_scroll is not None:
                on_boundary_scroll(1 if dy > 0 else -1)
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
    def resume_progress_fraction(resume_info) -> float:
        if not resume_info:
            return 0.0
        pos = float(resume_info.get('position') or 0.0)
        dur = float(resume_info.get('duration') or 0.0)
        pct = float(resume_info.get('percent') or 0.0)
        raw = (pct / 100.0) if pct > 0.0 else (pos / dur if dur > 0.0 else 0.0)
        if raw > 0.0:
            return max(0.04, min(1.0, raw))
        return 0.04 if pos > 0.0 else 0.0

    @staticmethod
    def _sync_episode_cover_chrome(
        cover_frame,
        *,
        number_badge=None,
        cover_watched_badge=None,
        cover_watched_bar=None,
        cover_resume_bar=None,
        suffix_watched_badge=None,
        is_watched: bool = False,
        resume_fraction: float = 0.0,
    ) -> None:
        has_cover = bool(cover_frame.get_visible())
        if number_badge is not None:
            number_badge.set_visible(not has_cover)
        if cover_watched_badge is not None:
            cover_watched_badge.set_visible(has_cover and is_watched)
        if cover_watched_bar is not None:
            cover_watched_bar.set_visible(has_cover and is_watched)
        if cover_resume_bar is not None:
            show_resume = has_cover and (not is_watched) and resume_fraction > 0.0
            cover_resume_bar.set_visible(show_resume)
            if show_resume and hasattr(cover_resume_bar, 'set_fraction'):
                cover_resume_bar.set_fraction(min(1.0, max(0.0, float(resume_fraction))))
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
        cover_resume_bar=None,
        suffix_watched_badge=None,
        is_watched: bool = False,
        resume_fraction: float = 0.0,
    ):
        covers = getattr(self, 'current_episode_covers', None) or {}
        url = covers.get(number)
        anime = self.current_anime
        if not url or anime is None:
            cover_frame.set_visible(False)
            cover_picture.set_visible(False)
            self._sync_episode_cover_chrome(
                cover_frame,
                number_badge=number_badge,
                cover_watched_badge=cover_watched_badge,
                cover_watched_bar=cover_watched_bar,
                cover_resume_bar=cover_resume_bar,
                suffix_watched_badge=suffix_watched_badge,
                is_watched=is_watched,
                resume_fraction=resume_fraction,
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
                cover_resume_bar=cover_resume_bar,
                suffix_watched_badge=suffix_watched_badge,
                is_watched=is_watched,
                resume_fraction=resume_fraction,
            )
            return
        loaded_urls[id(cover_picture)] = url
        media_id = anime.get('id')
        mal_id = anime.get('idMal')
        cache_key = f'mal-{mal_id}' if mal_id else f'al-{media_id}'
        cover_frame.set_visible(True)
        self._sync_episode_cover_chrome(
            cover_frame,
            number_badge=number_badge,
            cover_watched_badge=cover_watched_badge,
            cover_watched_bar=cover_watched_bar,
            cover_resume_bar=cover_resume_bar,
            suffix_watched_badge=suffix_watched_badge,
            is_watched=is_watched,
            resume_fraction=resume_fraction,
        )
        future = IMAGE_POOL.submit(self.cached_episode_cover, cache_key, number, url)
        future.add_done_callback(
            lambda result, frame=cover_frame, pic=cover_picture, aid=media_id, nb=number_badge, cwb=cover_watched_badge, cbar=cover_watched_bar, crbar=cover_resume_bar, swb=suffix_watched_badge, ep=number, rfrac=resume_fraction: GLib.idle_add(
                self._set_episode_cover, frame, pic, result, aid, nb, cwb, cbar, swb, ep, crbar, rfrac,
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
        cover_resume_bar=None,
        resume_fraction: float = 0.0,
    ):
        anime = self.current_anime
        if not cover_picture.get_parent() or anime is None or anime.get('id') != media_id:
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
                cover_resume_bar=cover_resume_bar,
                suffix_watched_badge=suffix_watched_badge,
                is_watched=watched,
                resume_fraction=resume_fraction,
            )
        return False
