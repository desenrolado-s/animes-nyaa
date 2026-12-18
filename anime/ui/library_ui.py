"""Personal anime list and list membership actions."""
from __future__ import annotations

from typing import TYPE_CHECKING

import gi
gi.require_version('Gdk', '4.0')
from gi.repository import Gdk, GLib

from ..services import anilist
from ..storage import library
from .common import IMAGE_POOL
from .i18n import tr
from .loader import bind_widgets, load_ui

if TYPE_CHECKING:
    from gi.repository import Gtk

    from .contracts import AnimeAppProtocol


class LibraryUI:
    if TYPE_CHECKING:
        my_list_count: Gtk.Label
        my_list_rows: Gtk.ListBox

    def build_my_list_page(self: AnimeAppProtocol):
        builder = load_ui('my_list_page')
        bind_widgets(self, builder, 'my_list_count', 'my_list_rows')
        return builder.get_object('my_list_page')

    def show_my_list(self: AnimeAppProtocol):
        self.refresh_my_list()
        self.stack.set_visible_child_name('my-list')
        self.show_notice(tr(f'{len(library.load()["anime"])} animes na sua lista.'))

    def refresh_my_list(self: AnimeAppProtocol):
        self.clear_list(self.my_list_rows)
        entries = library.load()['anime']
        self.my_list_count.set_text(tr(f'{len(entries)} animes'))
        for media in entries:
            title = media.get('display_title') or anilist.display_title(media)
            subtitle = '   ·   '.join(value for value in (
                (media.get('format') or '').replace('_', ' ').title(),
                str(media.get('seasonYear') or ''),
                tr(f"{media.get('episodes')} episódios") if media.get('episodes') else '',
            ) if value)
            builder = load_ui('library_row')
            row = builder.get_object('row')
            row._library_media = media  # type: ignore[attr-defined]
            row.set_title(title)
            row.set_subtitle(subtitle)
            cover = builder.get_object('cover_picture')
            open_button = builder.get_object('open_button')
            open_button.connect(
                'clicked', lambda *_args, selected=media: self.open_anime(selected, origin='my-list')
            )
            row.connect(
                'activated', lambda *_args, selected=media: self.open_anime(selected, origin='my-list')
            )
            remove_button = builder.get_object('remove_button')
            remove_button.connect('clicked', lambda *_args, selected=media: self.remove_from_my_list(selected))
            self.set_pointer_cursor(open_button, remove_button)
            self.my_list_rows.append(row)
            image = media.get('coverImage') or {}
            cover_url = image.get('large') or image.get('medium') or media.get('cover_url')
            if cover_url and media.get('id') is not None:
                future = IMAGE_POOL.submit(self.cached_cover, media.get('id'), cover_url)
                future.add_done_callback(
                    lambda result, target=cover: GLib.idle_add(self.set_library_cover, target, result)
                )

    @staticmethod
    def set_library_cover(picture, future):
        if not picture.get_parent():
            return False
        try:
            texture = Gdk.Texture.new_from_filename(str(future.result()))
            picture.set_paintable(texture)
            picture.set_visible(True)
        except Exception:
            pass
        return False

    def toggle_current_anime_in_list(self: AnimeAppProtocol):
        if not self.current_anime:
            return
        is_saved = library.toggle_anime(self.current_anime)
        self.update_my_list_button(is_saved)
        self.show_notice(tr('Anime adicionado à Minha lista.') if is_saved else tr('Anime removido da Minha lista.'))
        if self.stack.get_visible_child_name() == 'my-list':
            self.refresh_my_list()

    def update_my_list_button(self: AnimeAppProtocol, is_saved=None):
        if not getattr(self, 'my_list_button', None) or not self.current_anime:
            return
        saved = library.contains_anime(self.current_anime) if is_saved is None else is_saved
        self.my_list_button.set_label(tr('✓ Na minha lista') if saved else tr('＋ Minha lista'))
        self.my_list_button.set_tooltip_text(
            tr('Remover este anime da Minha lista') if saved else tr('Adicionar este anime à Minha lista')
        )
        if saved:
            self.my_list_button.add_css_class('suggested-action')
        else:
            self.my_list_button.remove_css_class('suggested-action')

    def remove_from_my_list(self: AnimeAppProtocol, media):
        library.remove_anime(media)
        self.refresh_my_list()
        if self.current_anime and library.anime_id(self.current_anime) == library.anime_id(media):
            self.update_my_list_button(False)
