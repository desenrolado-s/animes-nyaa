"""Personal anime list, local filtering/sorting, and card/list presentation."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

import gi
gi.require_version('Gdk', '4.0')
from gi.repository import Gdk, GLib

from ..services.metadata import anilist
from ..storage import library, settings, watch_progress
from .common import IMAGE_POOL
from .i18n import tr
from .loader import bind_widgets, load_ui

if TYPE_CHECKING:
    from gi.repository import Gtk

    from .contracts import AnimeAppProtocol


# Keep icon names referenced by My List blueprints visible to scripts/bundle-gtk-icons.sh.
_LIBRARY_SYMBOLIC_ICONS = (
    'view-grid-symbolic',
    'view-list-symbolic',
    'user-trash-symbolic',
    'edit-find-symbolic',
    'media-playback-start-symbolic',
    'starred-symbolic',
    'image-missing-symbolic',
)

_FORMAT_LABELS = {
    'TV': 'TV',
    'TV_SHORT': 'TV Short',
    'MOVIE': 'Movie',
    'SPECIAL': 'Special',
    'OVA': 'OVA',
    'ONA': 'ONA',
    'MUSIC': 'Music',
}


def _format_media_format(raw_format: Any) -> str:
    key = str(raw_format or '').strip().upper()
    if not key:
        return ''
    return _FORMAT_LABELS.get(key, key.replace('_', ' ').title())


def _format_episode_count(count: int) -> str:
    return tr('1 episódio') if count == 1 else tr(f'{count} episódios')


def _format_anime_count(shown: int, total: int) -> str:
    if shown != total:
        return tr(f'{shown} de {total} animes')
    return tr('1 anime') if total == 1 else tr(f'{total} animes')


def _build_entry_stats(
    media: dict[str, Any],
    progress_map: dict[str, Any],
    favorite_batches_map: dict[str, Any],
    original_index: int,
) -> dict[str, Any]:
    title = str(media.get('display_title') or anilist.display_title(media))
    media_id = library.anime_id(media)
    raw_watched = progress_map.get(media_id, []) if media_id else []
    watched_set = (
        {num for num in raw_watched if isinstance(num, int) and not isinstance(num, bool) and num > 0}
        if isinstance(raw_watched, list)
        else set()
    )
    total_eps = anilist.episode_count(media)
    watched_eps = len(watched_set)
    if total_eps > 0 and watched_eps >= total_eps:
        status = 'completed'
    elif watched_eps > 0:
        status = 'watching'
    else:
        status = 'unstarted'

    fraction = min(1.0, watched_eps / total_eps) if total_eps > 0 else (1.0 if watched_eps > 0 else 0.0)
    raw_score = media.get('averageScore')
    try:
        score = max(0, int(raw_score)) if raw_score is not None else 0
    except (TypeError, ValueError):
        score = 0

    raw_batches = favorite_batches_map.get(media_id, []) if media_id else []
    fav_batches = sum(
        1 for item in raw_batches if isinstance(item, dict) and item.get('magnet')
    ) if isinstance(raw_batches, list) else 0

    genres = [str(genre) for genre in (media.get('genres') or []) if genre][:3]
    format_label = _format_media_format(media.get('format'))
    year = str(media.get('seasonYear') or '')

    titles_obj = media.get('title') or {}
    search_parts = [
        title,
        str(titles_obj.get('english') or ''),
        str(titles_obj.get('romaji') or ''),
        str(titles_obj.get('native') or ''),
        format_label,
        year,
        *genres,
    ]
    return {
        'media': media,
        'title': title,
        'format_label': format_label,
        'year': year,
        'total_eps': total_eps,
        'watched_eps': watched_eps,
        'status': status,
        'fraction': fraction,
        'score': score,
        'fav_batches': fav_batches,
        'genres': genres,
        'search_blob': ' '.join(part.lower() for part in search_parts if part),
        'original_index': original_index,
    }


class LibraryUI:
    if TYPE_CHECKING:
        my_list_count: Gtk.Label
        my_list_grid_button: Gtk.ToggleButton
        my_list_list_button: Gtk.ToggleButton
        my_list_toolbar: Gtk.Box
        my_list_search: Gtk.SearchEntry
        my_list_status_filter: Gtk.DropDown
        my_list_sort: Gtk.DropDown
        my_list_content_stack: Gtk.Stack
        my_list_grid_scrolled: Gtk.ScrolledWindow
        my_list_grid: Gtk.FlowBox
        my_list_list_scrolled: Gtk.ScrolledWindow
        my_list_rows: Gtk.ListBox
        my_list_clear_filters_button: Gtk.Button

    def build_my_list_page(self: AnimeAppProtocol):
        builder = load_ui('my_list_page')
        bind_widgets(
            self,
            builder,
            'my_list_count',
            'my_list_grid_button',
            'my_list_list_button',
            'my_list_toolbar',
            'my_list_search',
            'my_list_status_filter',
            'my_list_sort',
            'my_list_content_stack',
            'my_list_grid_scrolled',
            'my_list_grid',
            'my_list_list_scrolled',
            'my_list_rows',
            'my_list_clear_filters_button',
        )
        saved_view = settings.my_list_view()
        if saved_view == 'list':
            self.my_list_list_button.set_active(True)
        else:
            self.my_list_grid_button.set_active(True)

        self.my_list_grid_button.connect('toggled', lambda btn: self._on_my_list_view_toggled(btn, 'grid'))
        self.my_list_list_button.connect('toggled', lambda btn: self._on_my_list_view_toggled(btn, 'list'))
        self.my_list_search.connect('search-changed', lambda *_: self.refresh_my_list())
        self.my_list_status_filter.connect('notify::selected', lambda *_: self.refresh_my_list())
        self.my_list_sort.connect('notify::selected', lambda *_: self.refresh_my_list())
        self.my_list_clear_filters_button.connect('clicked', lambda *_: self.clear_my_list_filters())
        self.my_list_rows.connect('row-activated', self._on_my_list_row_activated)

        self._install_smooth_scroll(self.my_list_grid_scrolled)
        self._install_smooth_scroll(self.my_list_list_scrolled)
        self.set_pointer_cursor(
            self.my_list_grid_button,
            self.my_list_list_button,
            self.my_list_status_filter,
            self.my_list_sort,
            self.my_list_clear_filters_button,
        )
        return builder.get_object('my_list_page')

    def _on_my_list_view_toggled(self: AnimeAppProtocol, button: Gtk.ToggleButton, mode: str) -> None:
        if not button.get_active():
            return
        if settings.my_list_view() != mode:
            settings.set_my_list_view(mode)
        self.refresh_my_list()

    def _on_my_list_row_activated(self: AnimeAppProtocol, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
        media = getattr(row, '_library_media', None)
        if media is not None:
            self.open_anime(media, origin='my-list')

    def clear_my_list_filters(self: AnimeAppProtocol) -> None:
        self.my_list_search.set_text('')
        self.my_list_status_filter.set_selected(0)

    def active_my_list_container(self: AnimeAppProtocol):
        visible = self.my_list_content_stack.get_visible_child_name()
        if visible == 'grid':
            return self.my_list_grid
        if visible == 'list':
            return self.my_list_rows
        return None

    def show_my_list(self: AnimeAppProtocol):
        self.refresh_my_list()
        self.stack.set_visible_child_name('my-list')

    def refresh_my_list(self: AnimeAppProtocol):
        data = library.load()
        entries = data['anime']
        favorite_batches_map = data.get('favorite_batches') or {}
        progress_map = watch_progress.load()

        stats_list = [
            _build_entry_stats(media, progress_map, favorite_batches_map, idx)
            for idx, media in enumerate(entries)
        ]

        query = (self.my_list_search.get_text() if hasattr(self, 'my_list_search') else '').strip().lower()
        status_idx = self.my_list_status_filter.get_selected() if hasattr(self, 'my_list_status_filter') else 0
        status_filter_map = {1: 'watching', 2: 'unstarted', 3: 'completed'}
        wanted_status = status_filter_map.get(status_idx)

        filtered = [
            entry for entry in stats_list
            if (not query or query in entry['search_blob'])
            and (not wanted_status or entry['status'] == wanted_status)
        ]

        sort_idx = self.my_list_sort.get_selected() if hasattr(self, 'my_list_sort') else 0
        if sort_idx == 1:
            filtered.sort(key=lambda item: item['title'].casefold())
        elif sort_idx == 2:
            filtered.sort(key=lambda item: (-item['fraction'], -item['watched_eps'], item['title'].casefold()))
        elif sort_idx == 3:
            filtered.sort(key=lambda item: (-item['score'], item['title'].casefold()))

        total_count = len(entries)
        shown_count = len(filtered)
        self.my_list_count.set_visible(total_count > 0)
        if total_count > 0:
            self.my_list_count.set_text(_format_anime_count(shown_count, total_count))
        self.my_list_toolbar.set_visible(total_count > 0)

        self.clear_list(self.my_list_grid)
        self.clear_list(self.my_list_rows)

        if not entries:
            self.my_list_content_stack.set_visible_child_name('empty')
            return
        if not filtered:
            self.my_list_content_stack.set_visible_child_name('empty-filtered')
            return

        use_list = self.my_list_list_button.get_active()
        if use_list:
            for item in filtered:
                self._append_library_list_row(item)
            self.my_list_content_stack.set_visible_child_name('list')
        else:
            for item in filtered:
                self._append_library_grid_card(item)
            self.my_list_content_stack.set_visible_child_name('grid')

    render_my_list = refresh_my_list

    def _append_library_grid_card(self: AnimeAppProtocol, item: dict[str, Any]) -> None:
        media = item['media']
        builder = load_ui('library_card')
        card_shell = builder.get_object('card_shell')
        card_button = builder.get_object('card_button')
        remove_button = builder.get_object('remove_button')
        cover_stack = builder.get_object('cover_stack')
        picture = builder.get_object('cover_picture')
        format_badge = builder.get_object('format_badge')
        progress_badge = builder.get_object('progress_badge')
        cover_progress = builder.get_object('cover_progress')
        title_label = builder.get_object('title_label')
        detail_label = builder.get_object('detail_label')

        card_shell._library_media = media  # type: ignore[attr-defined]
        card_shell._focus_target = card_button  # type: ignore[attr-defined]
        card_button._library_media = media  # type: ignore[attr-defined]
        remove_button._library_media = media  # type: ignore[attr-defined]

        title_label.set_text(item['title'])
        card_button.set_tooltip_text(item['title'])

        top_badge = item['format_label']
        if item['score'] > 0:
            top_badge = f"{top_badge} · ★ {item['score']}%" if top_badge else f"★ {item['score']}%"
        if top_badge:
            format_badge.set_text(top_badge)
            format_badge.set_visible(True)

        total_eps = item['total_eps']
        watched_eps = item['watched_eps']
        if item['status'] == 'completed':
            badge_text = f"✓ {watched_eps}/{total_eps}" if total_eps > 0 else f"✓ {tr('Concluído')}"
            progress_badge.set_text(badge_text)
            progress_badge.add_css_class('is-completed')
            progress_badge.set_visible(True)
            cover_progress.set_fraction(1.0)
            cover_progress.add_css_class('is-completed')
            cover_progress.set_visible(True)
        elif watched_eps > 0:
            badge_text = f"{watched_eps}/{total_eps}" if total_eps > 0 else tr(f'{watched_eps} assistidos')
            progress_badge.set_text(badge_text)
            progress_badge.set_visible(True)
            if total_eps > 0:
                cover_progress.set_fraction(item['fraction'])
                cover_progress.set_visible(True)

        detail_parts = []
        if item['year']:
            detail_parts.append(item['year'])
        if total_eps > 0:
            detail_parts.append(tr('1 ep.') if total_eps == 1 else tr(f'{total_eps} eps.'))
        if item['fav_batches'] > 0:
            detail_parts.append(
                tr('1 batch salvo') if item['fav_batches'] == 1 else tr(f"{item['fav_batches']} batches salvos")
            )
        detail_label.set_text(' · '.join(detail_parts))

        card_button.connect('clicked', lambda *_args, selected=media: self.open_anime(selected, origin='my-list'))
        remove_button.connect('clicked', lambda *_args, selected=media: self.remove_from_my_list(selected))
        self.set_pointer_cursor(card_button, remove_button)
        self.my_list_grid.append(card_shell)

        self._load_library_cover(media, picture, cover_stack)

    def _append_library_list_row(self: AnimeAppProtocol, item: dict[str, Any]) -> None:
        media = item['media']
        builder = load_ui('library_row')
        row = builder.get_object('row')
        row._library_media = media  # type: ignore[attr-defined]

        cover = builder.get_object('cover_picture')
        poster_progress = builder.get_object('poster_progress')
        title_label = builder.get_object('title_label')
        status_badge = builder.get_object('status_badge')
        meta_label = builder.get_object('meta_label')
        genres_label = builder.get_object('genres_label')
        progress_row = builder.get_object('progress_row')
        row_progress = builder.get_object('row_progress')
        progress_label = builder.get_object('progress_label')
        open_button = builder.get_object('open_button')
        remove_button = builder.get_object('remove_button')

        title_label.set_text(item['title'])

        status = item['status']
        if status == 'completed':
            status_badge.set_text(tr('Concluído'))
            status_badge.add_css_class('is-completed')
            status_badge.set_visible(True)
        elif status == 'watching':
            status_badge.set_text(tr('Assistindo'))
            status_badge.add_css_class('is-watching')
            status_badge.set_visible(True)
        else:
            status_badge.set_text(tr('Na lista'))
            status_badge.set_visible(True)

        total_eps = item['total_eps']
        watched_eps = item['watched_eps']
        meta_parts = [
            item['format_label'],
            item['year'],
            _format_episode_count(total_eps) if total_eps > 0 else '',
            f"★ {item['score']}%" if item['score'] > 0 else '',
        ]
        meta_label.set_text('  ·  '.join(part for part in meta_parts if part))

        sub_parts = list(item['genres'])
        if item['fav_batches'] > 0:
            batch_txt = tr('1 batch salvo') if item['fav_batches'] == 1 else tr(f"{item['fav_batches']} batches salvos")
            sub_parts.append(f'★ {batch_txt}')
        if sub_parts:
            genres_label.set_text(' · '.join(sub_parts))
            genres_label.set_visible(True)

        if total_eps > 0 or watched_eps > 0:
            progress_row.set_visible(True)
            row_progress.set_fraction(item['fraction'])
            poster_progress.set_fraction(item['fraction'])
            poster_progress.set_visible(watched_eps > 0)
            if status == 'completed':
                row_progress.add_css_class('is-completed')
                poster_progress.add_css_class('is-completed')
                progress_label.set_text(
                    tr(f'Concluído · {watched_eps}/{total_eps}') if total_eps > 0 else tr('Concluído')
                )
            elif total_eps > 0:
                pct = int(round(item['fraction'] * 100))
                progress_label.set_text(tr(f'{watched_eps} / {total_eps} assistidos ({pct}%)'))
            else:
                progress_label.set_text(tr(f'{watched_eps} assistidos'))

        open_button.connect(
            'clicked', lambda *_args, selected=media: self.open_anime(selected, origin='my-list')
        )
        remove_button.connect('clicked', lambda *_args, selected=media: self.remove_from_my_list(selected))
        self.set_pointer_cursor(open_button, remove_button)
        self.my_list_rows.append(row)

        self._load_library_cover(media, cover)

    def _load_library_cover(self: AnimeAppProtocol, media: dict[str, Any], picture: Gtk.Picture, cover_stack=None) -> None:
        image = media.get('coverImage') or {}
        cover_url = image.get('large') or image.get('medium') or media.get('cover_url')
        if cover_url and media.get('id') is not None:
            future = IMAGE_POOL.submit(self.cached_cover, media.get('id'), cover_url)
            future.add_done_callback(
                lambda result, target=picture, stack=cover_stack: GLib.idle_add(
                    self.set_library_cover, target, result, stack
                )
            )

    @staticmethod
    def set_library_cover(picture, future, cover_stack=None):
        if not picture.get_parent():
            return False
        try:
            texture = Gdk.Texture.new_from_filename(str(future.result()))
            picture.set_paintable(texture)
            if cover_stack is not None:
                cover_stack.set_visible_child_name('cover')
            else:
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
