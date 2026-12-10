"""AniList catalogue page and asynchronous cover loading."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.request import Request, urlopen

import gi

gi.require_version('Gdk', '4.0')
gi.require_version('Gtk', '4.0')
from gi.repository import Gdk, GLib, Gtk

from ..services import anilist
from .common import IMAGE_POOL
from .i18n import tr
from .loader import bind_widgets, load_ui

if TYPE_CHECKING:
    from .contracts import AnimeAppProtocol


class CatalogUI:
    if TYPE_CHECKING:
        catalog_heading: Gtk.Label
        catalog_grid: Gtk.FlowBox
        more_button: Gtk.Button
        more_loading: Gtk.Box
        more_spinner: Gtk.Spinner
        catalog_scrolled: Gtk.ScrolledWindow

    def catalog_search_changed(self: AnimeAppProtocol, *_args):
        if self.stack.get_visible_child_name() == 'catalog':
            self.search_catalog()

    def show_catalog(self: AnimeAppProtocol):
        self.stack.set_visible_child_name('catalog')
        self.show_notice('Escolha um anime do catálogo para pesquisar releases no Nyaa.')

    def build_catalog_page(self: AnimeAppProtocol):
        builder = load_ui('catalog_page')
        bind_widgets(
            self,
            builder,
            'catalog_heading',
            'catalog_grid',
            'more_button',
            'more_loading',
            'more_spinner',
            'catalog_scrolled',
        )
        self.more_button.connect('clicked', lambda *_: self.load_more())
        self.set_pointer_cursor(self.more_button)

        self._install_smooth_scroll(self.catalog_scrolled)

        return builder.get_object('catalog_page')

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
        if reset:
            self.more_button.set_visible(False)
            self.more_loading.set_visible(False)
            self.catalog_page = 0
            self.clear_list(self.catalog_grid)
            self.show_notice('Buscando no AniList…')
        else:
            self.more_button.set_visible(False)
            self.more_loading.set_visible(True)
            self.more_spinner.start()
        page = self.catalog_page + 1
        query = self.catalog_query

        def worker():
            try:
                rows, info = anilist.search(query, page) if query else anilist.trending(page)
                error = None
            except Exception as exc:
                rows, info, error = [], {}, exc
            GLib.idle_add(self.finish_catalog, rows, info, error, query, page, reset)

        threading.Thread(target=worker, daemon=True).start()

    def load_more(self: AnimeAppProtocol):
        if self.catalog_has_next:
            self.load_catalog()

    def finish_catalog(self: AnimeAppProtocol, rows, info, error, query, page, reset):
        self.busy = False
        self.more_spinner.stop()
        self.more_loading.set_visible(False)
        if error:
            self.more_button.set_visible(self.catalog_has_next and not reset)
            self.show_notice(tr(f'Falha ao consultar AniList: {error}'))
            return False
        self.catalog_page = page
        self.catalog_has_next = bool(info.get('hasNextPage'))
        self.more_button.set_visible(self.catalog_has_next)
        if reset and not query:
            self.catalog_heading.set_text(tr('Em alta no AniList'))
        elif reset:
            self.catalog_heading.set_text(tr(f'Resultados para “{query}”'))
        for media in rows:
            self.add_media_card(media)
        self.show_notice(
            tr(f'{len(rows)} animes encontrados no AniList.')
            if rows
            else 'Nenhum anime encontrado no AniList.'
        )
        return False

    def add_media_card(self: AnimeAppProtocol, media):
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
        choice.connect('clicked', lambda *_args, item=media: self.open_anime(item))
        self.catalog_grid.append(choice)

        cover = (media.get('coverImage') or {}).get('large') or (media.get('coverImage') or {}).get(
            'medium'
        )
        if cover:
            future = IMAGE_POOL.submit(self.cached_cover, media.get('id'), cover)
            future.add_done_callback(
                lambda result, img=picture, stack=cover_stack: GLib.idle_add(
                    self.set_cover, img, stack, result
                )
            )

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
        try:
            path = future.result()
            texture = Gdk.Texture.new_from_filename(str(path))
            picture.set_paintable(texture)
            # picture.set_visible(True)
            # placeholder.set_visible(False)
            cover_stack.set_visible_child_name('cover')
        except Exception:
            pass
        return False
