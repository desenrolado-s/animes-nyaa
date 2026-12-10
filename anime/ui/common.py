"""Shared GTK styling and small widget helpers."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Gtk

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
