"""Window for viewing a Nyaa torrent's Markdown description on demand."""
from __future__ import annotations

import threading
from typing import Any

from ..services.sources import nyaa
from .i18n import tr
from .markdown_markup import markdown_to_pango


def open_torrent_description_window(parent: Any, item: Any) -> Any | None:
    """Open a transient Libadwaita window displaying the Nyaa description for ``item``."""
    import gi
    gi.require_version('Adw', '1')
    gi.require_version('Gtk', '4.0')
    from gi.repository import Adw, Gio, GLib, Gtk

    view_url = nyaa.parse_view_url(getattr(item, 'torrent_url', None))
    if not view_url:
        return None

    win = Adw.Window(title=tr('Descrição no Nyaa'))
    win.set_default_size(680, 520)
    win.set_modal(False)
    if parent is not None:
        win.set_transient_for(parent)

    closed = {'value': False}
    win.connect('close-request', lambda *_: (closed.__setitem__('value', True), False)[1])

    toolbar_view = Adw.ToolbarView()
    header = Adw.HeaderBar()
    open_button = Gtk.Button(label=tr('Abrir no Nyaa'))
    open_button.set_tooltip_text(view_url)
    open_button.connect(
        'clicked',
        lambda *_: Gio.AppInfo.launch_default_for_uri(view_url, None),
    )
    header.pack_end(open_button)
    toolbar_view.add_top_bar(header)

    stack = Gtk.Stack()
    stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
    stack.set_transition_duration(140)

    loading_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    loading_box.set_valign(Gtk.Align.CENTER)
    loading_box.set_halign(Gtk.Align.CENTER)
    spinner = Gtk.Spinner()
    spinner.set_size_request(28, 28)
    spinner.start()
    loading_label = Gtk.Label(label=tr('Carregando descrição do Nyaa…'))
    loading_label.add_css_class('dim-label')
    loading_box.append(spinner)
    loading_box.append(loading_label)
    stack.add_named(loading_box, 'loading')

    scrolled = Gtk.ScrolledWindow()
    scrolled.set_vexpand(True)
    scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

    content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    content_box.set_margin_top(18)
    content_box.set_margin_bottom(22)
    content_box.set_margin_start(22)
    content_box.set_margin_end(22)

    title_label = Gtk.Label(label=getattr(item, 'title', '') or view_url)
    title_label.set_xalign(0)
    title_label.set_wrap(True)
    title_label.set_selectable(True)
    title_label.add_css_class('title-4')
    content_box.append(title_label)

    separator = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
    content_box.append(separator)

    body_label = Gtk.Label()
    body_label.set_xalign(0)
    body_label.set_yalign(0)
    body_label.set_wrap(True)
    body_label.set_selectable(True)
    body_label.set_use_markup(True)
    content_box.append(body_label)

    scrolled.set_child(content_box)
    stack.add_named(scrolled, 'content')

    empty_page = Adw.StatusPage()
    empty_page.set_icon_name('dialog-information-symbolic')
    empty_page.set_title(tr('Sem descrição'))
    empty_page.set_description(tr('Este torrent não possui descrição no Nyaa.'))
    stack.add_named(empty_page, 'empty')

    error_page = Adw.StatusPage()
    error_page.set_icon_name('dialog-warning-symbolic')
    error_page.set_title(tr('Falha ao carregar descrição'))
    stack.add_named(error_page, 'error')

    toolbar_view.set_content(stack)
    win.set_content(toolbar_view)

    def apply_result(text: str, error: Exception | None) -> bool:
        spinner.stop()
        if closed['value']:
            return False
        if error is not None:
            error_page.set_description(str(error))
            stack.set_visible_child_name('error')
            return False
        if not text.strip():
            stack.set_visible_child_name('empty')
            return False
        body_label.set_markup(markdown_to_pango(text))
        stack.set_visible_child_name('content')
        return False

    cached = getattr(item, 'description', '') or ''
    if cached.strip():
        apply_result(cached, None)
    else:
        stack.set_visible_child_name('loading')

        def worker() -> None:
            try:
                text = nyaa.fetch_description(view_url)
                if hasattr(item, 'description'):
                    item.description = text
                GLib.idle_add(apply_result, text, None)
            except Exception as exc:
                GLib.idle_add(apply_result, '', exc)

        threading.Thread(target=worker, daemon=True).start()

    win.present()
    return win
