"""Shared GTK styling and small widget helpers."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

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
