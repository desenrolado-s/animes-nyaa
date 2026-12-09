"""Nyaa result lists, batch file browsing and mpv playback."""
import atexit
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
import urllib.parse
import webbrowser

import gi
gi.require_version('Adw', '1')
gi.require_version('Gtk', '4.0')
gi.require_version('Pango', '1.0')
from gi.repository import Adw, GLib, Gtk, Pango

from ..services import anilist, archive, lastfm, mal_sync, nyaa, torrent
from ..storage import history, lastfm_progress, library, settings
from .common import CATEGORY_CODES
from .i18n import tr


BATCH_ROW_RENDER_BATCH_SIZE = 30
BATCH_FILE_RENDER_BATCH_SIZE = 40
ACTIVE_PLAYBACK_DIRECTORIES = set()


class ResultsUI:
    def build_results_page(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        page.set_margin_top(10)
        page.set_margin_bottom(12)
        page.set_margin_start(14)
        page.set_margin_end(14)
        nav = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        nav.set_margin_bottom(2)
        back_to_episodes = Gtk.Button.new_from_icon_name('go-previous-symbolic')
        back_to_episodes.add_css_class('flat')
        back_to_episodes.set_tooltip_text(tr('Voltar aos episódios'))
        back_to_episodes.connect('clicked', lambda *_: self.show_anime())
        nav.append(back_to_episodes)
        self.results_heading = self.label('')
        self.results_heading.add_css_class('title-2')
        self.results_heading.set_hexpand(True)
        self.results_heading.set_ellipsize(Pango.EllipsizeMode.END)
        nav.append(self.results_heading)
        page.append(nav)

        search_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        search_card.add_css_class('card')
        search_card.set_margin_bottom(6)

        search_inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        search_inner.set_margin_top(14)
        search_inner.set_margin_bottom(14)
        search_inner.set_margin_start(14)
        search_inner.set_margin_end(14)

        header_box = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        search_label = self.label(tr('Consulta enviada ao Nyaa'), 'caption-heading')
        search_label.set_hexpand(True)
        header_box.append(search_label)

        self.search_info_button = Gtk.MenuButton()
        self.search_info_button.set_icon_name('dialog-information-symbolic')
        self.search_info_button.add_css_class('flat')
        self.search_info_button.set_tooltip_text(tr('Ver termos de busca alternativos'))
        self.search_info_button.set_valign(Gtk.Align.CENTER)

        search_popover = Gtk.Popover()
        pop_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        pop_box.set_margin_top(10)
        pop_box.set_margin_bottom(10)
        pop_box.set_margin_start(12)
        pop_box.set_margin_end(12)
        pop_title = self.label(tr('Consultas enviadas ao Nyaa'), 'heading')
        self.search_trace = self.label('', 'dim-label')
        self.search_trace.set_wrap(True)
        self.search_trace.set_max_width_chars(42)
        pop_box.append(pop_title)
        pop_box.append(self.search_trace)
        search_popover.set_child(pop_box)
        self.search_info_button.set_popover(search_popover)
        self.search_info_button.set_visible(False)
        header_box.append(self.search_info_button)
        search_inner.append(header_box)

        query_row = Gtk.Box(spacing=8)
        self.release_query = Gtk.Entry(placeholder_text=tr('Termos usados na pesquisa'), hexpand=True)
        self.release_query.set_activates_default(True)
        self.release_query.connect('activate', lambda *_: self.search_edited_releases())
        query_row.append(self.release_query)
        search_button = self.button(tr('Buscar'), self.search_edited_releases)
        search_button.add_css_class('suggested-action')
        query_row.append(search_button)
        search_inner.append(query_row)

        self.extra_pattern_revealer = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN)
        self.extra_pattern = Gtk.Entry(placeholder_text='E.g. 1080p, [Group], dual audio', hexpand=True)
        self.extra_pattern.set_tooltip_text(tr('Este termo será acrescentado à consulta principal.'))
        self.extra_pattern_revealer.set_child(self.extra_pattern)
        search_inner.append(self.extra_pattern_revealer)
        pattern_actions = Gtk.Box(spacing=8)
        self.extra_pattern_button = self.button('＋ Adicionar padrão de pesquisa', self.toggle_extra_pattern)
        self.extra_pattern_button.add_css_class('flat')
        pattern_actions.append(self.extra_pattern_button)
        search_inner.append(pattern_actions)

        search_card.append(search_inner)
        page.append(search_card)

        self.results_count = self.label('Resultados encontrados', 'heading')
        page.append(self.results_count)
        self.release_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.release_list.add_css_class('boxed-list')
        self.release_list.set_placeholder(Adw.StatusPage(
            icon_name='system-search-symbolic', title=tr('Nenhuma release encontrada'),
            description=tr('Altere os termos da consulta e tente novamente.'),
        ))
        scroller = Gtk.ScrolledWindow(vexpand=True)
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_child(self.release_list)
        page.append(scroller)
        actions = Gtk.Box(spacing=10)
        play = self.button('▶  Assistir selecionado', self.play_selected)
        play.add_css_class('suggested-action')
        actions.append(play)
        actions.append(self.button('Busca no Nyaa', self.open_page))
        page.append(actions)
        return page

    def update_search_trace(self, text):
        self.search_trace.set_text(text)
        if hasattr(self, 'search_info_button'):
            self.search_info_button.set_visible(bool(text.strip()))

    def toggle_extra_pattern(self):
        visible = not self.extra_pattern_revealer.get_reveal_child()
        self.extra_pattern_revealer.set_reveal_child(visible)
        self.extra_pattern_button.set_label(tr('− Remover padrão adicional') if visible else tr('＋ Adicionar padrão de pesquisa'))
        if visible:
            self.extra_pattern.grab_focus()

    def search_edited_releases(self):
        query = self.release_query.get_text().strip()
        if not query:
            self.show_notice('Digite os termos que deseja pesquisar no Nyaa.')
            self.release_query.grab_focus()
            return
        self.search_releases(query, mode=self.search_mode,
                             episode=getattr(self, 'active_episode', None), edited=True)

    def clear_release_rows(self):
        self.clear_list(self.release_list)

    def clear_batch_rows(self):
        self.clear_list(self.batch_list)

    def show_saved_batches(self):
        self.batch_results = library.favorite_batches(self.current_anime)
        self.render_batch_rows()
        count = len(self.batch_results)
        self.update_batch_search_trace(
            tr(f'{count} batches favoritos salvos. Clique em “Buscar batches” para atualizar.')
            if count else tr('Seus batches favoritos aparecerão aqui, mesmo antes de pesquisar.')
        )
        self.show_notice(tr(f'{count} batches favoritos salvos para este anime.') if count else
                    tr('Você pode buscar batches ou favoritar um para encontrá-lo aqui depois.'))

    def search_releases(self, query, mode='episode', episode=None, edited=False):
        self.release_search_request = getattr(self, 'release_search_request', 0) + 1
        request_id = self.release_search_request
        self.busy = True
        self.show_notice('Buscando releases no Nyaa…')
        self.clear_release_rows()
        category = CATEGORY_CODES[self.category.get_selected()]
        if mode == 'batch':
            extra_pattern = self.batch_search_extra.get_text().strip() if self.batch_search_extra.get_visible() else ''
        else:
            extra_pattern = self.extra_pattern.get_text().strip() if self.extra_pattern_revealer.get_reveal_child() else ''
        anime_titles = (self.current_anime.get('title') or {}) if self.current_anime else {}
        seasons = [nyaa.season_number_from_title(anime_titles.get(key, ''))
                   for key in ('english', 'romaji', 'native')]
        season = next((value for value in seasons if value is not None), None)
        view_url = nyaa.parse_view_url(query) if mode == 'batch' else None
        archive_url = archive.parse_url(query) if (mode == 'batch' and not view_url) else None
        direct_url = view_url or archive_url
        if direct_url:
            display_queries = [direct_url]
            editable_query = direct_url
            self._last_auto_batch_url = direct_url
        else:
            base_query_sets = [[query]] if edited else self.default_query_sets(mode, episode)
            query_sets = [[f'{term} {extra_pattern}'.strip() for term in terms] for terms in base_query_sets]
            display_queries = list(dict.fromkeys(term for terms in query_sets for term in terms))
            editable_query = query if edited else (base_query_sets[0][0] if base_query_sets and base_query_sets[0] else query)
        if mode == 'batch':
            if hasattr(self, '_set_batch_query_text'):
                self._set_batch_query_text(editable_query)
            else:
                self.batch_search_query.set_text(editable_query)
            self.update_batch_search_trace(tr('Consultas: ') + '  ·  '.join(display_queries))
        else:
            self.release_query.set_text(editable_query)
            self.update_search_trace(tr('Consultas: ') + '  ·  '.join(display_queries))
        self.active_search_query = display_queries[0] if display_queries else query

        def worker():
            try:
                rows = []
                searched = []
                if view_url:
                    searched.append(view_url)
                    result = nyaa.fetch_view(view_url)
                    result['is_batch'] = True
                    rows.append(result)
                elif archive_url:
                    searched.append(archive_url)
                    result = archive.fetch_item(archive_url)
                    result['is_batch'] = True
                    rows.append(result)
                else:
                    for queries in query_sets:
                        seen = set()
                        for search_query in queries:
                            searched.append(search_query)
                            for result in nyaa.search(search_query, category):
                                batch = nyaa.is_batch_title(result['title'])
                                if mode == 'batch' and not edited and not batch:
                                    continue
                                if mode == 'episode' and (batch or (not edited and not nyaa.matches_episode(
                                        result['title'], episode, season=season))):
                                    continue
                                result['is_batch'] = True if mode == 'batch' else batch
                                if result['magnet'] not in seen:
                                    seen.add(result['magnet'])
                                    rows.append(result)
                        if rows:
                            break
                error = None
            except Exception as exc:
                rows, error, searched = [], exc, []
            callback = self.finish_batches if mode == 'batch' else self.finish_releases
            GLib.idle_add(callback, rows, error, query, searched, request_id)

        threading.Thread(target=worker, daemon=True).start()

    def default_query_sets(self, mode, episode):
        titles = self.current_anime.get('title') if self.current_anime else {}
        anime_titles = list(dict.fromkeys(titles.get(key, '') for key in ('english', 'romaji', 'native')))
        anime_titles = [title for title in anime_titles if title]
        if not anime_titles:
            anime_titles = [self.active_query]
        seasons = [nyaa.season_number_from_title(title) for title in anime_titles]
        season = next((value for value in seasons if value is not None), None)
        if mode == 'batch':
            season_tag = f'S{season:02d}' if season is not None else 'S01'
            query_groups = []
            for title in anime_titles:
                base = nyaa.strip_season_from_title(title) or title
                terms = [f'{title} batch', f'{title} complete', f'{title} season', f'{base} {season_tag}']
                query_groups.append(list(dict.fromkeys(terms)))
            return query_groups
        search_titles = []
        for title in anime_titles:
            without_season = nyaa.strip_season_from_title(title)
            if without_season:
                search_titles.append(without_season)
            if without_season != title:
                search_titles.append(title)
        anime_titles = list(dict.fromkeys(search_titles))
        number = int(episode)
        padded = f'{number:02d}'
        patterns = []
        if season is not None:
            season_padded = f'{season:02d}'
            patterns.extend((
                f'S{season_padded}E{padded}',
                f'S{season}E{padded}',
                f'S{season_padded}E{number}',
                f'E{padded}S{season_padded}',
                f'E0{number}S0{season}',
            ))
        patterns.extend((
            f'E{padded}',
            f'EP{padded}',
            f'EP {padded}',
            f'Episode {padded}',
            padded,
            str(number),
        ))
        if number < 100:
            three_digits = f'{number:03d}'
            patterns.extend((f'E{three_digits}', f'EP{three_digits}', three_digits))
        patterns = list(dict.fromkeys(patterns))
        return [[f'{title} {pattern}' for pattern in patterns] for title in anime_titles]

    def is_results_active(self):
        if getattr(self, 'episode_tab_stack', None):
            return (self.stack.get_visible_child_name() == 'anime' and
                    self.anime_tabs.get_visible_child_name() == 'episodes' and
                    self.episode_tab_stack.get_visible_child_name() == 'results')
        return self.stack.get_visible_child_name() == 'results'

    def category_changed(self, *_args):
        if not getattr(self, 'current_anime', None):
            return
        if self.is_results_active() and getattr(self, 'active_episode', None):
            if self.release_query.get_text().strip():
                self.search_edited_releases()
            else:
                self.search_episode(self.active_episode)
        elif self.stack.get_visible_child_name() == 'anime' and self.anime_tabs.get_visible_child_name() == 'batches':
            if getattr(self, 'batch_search_performed', False):
                self.search_edited_batches()
            else:
                self.show_saved_batches()

    def finish_batches(self, rows, error, query='', searched=None, request_id=None):
        if request_id is not None and request_id != getattr(self, 'release_search_request', request_id):
            return False
        self.busy = False
        if error:
            self.show_notice(tr(f'Falha ao consultar batches no Nyaa: {tr(str(error))}'))
            return False
        favorites = library.favorite_batches(self.current_anime)
        seen = {item.get('magnet') for item in favorites}
        merged = favorites + [item for item in rows if item.get('magnet') not in seen]
        self.batch_results = self.sort_batches_by_favorite(merged)
        if searched is not None:
            self.update_batch_search_trace(tr('Consultas: ') + '  ·  '.join(searched))
        self.render_batch_rows()
        saved_count = len(favorites)
        if rows:
            self.show_notice(tr(f'{len(rows)} batches encontrados; {saved_count} favoritos mantidos no topo.') if saved_count
                        else tr(f'{len(rows)} batches encontrados.'))
        else:
            self.show_notice(tr(f'Nenhum batch novo encontrado; {saved_count} favoritos continuam disponíveis.')
                        if saved_count else tr('Nenhum batch encontrado. Tente outra categoria.'))
        return False

    def sort_batches_by_favorite(self, rows):
        def _sort_key(item):
            title = item.get('title', '')
            is_fav = library.is_favorite_batch(self.current_anime, item)
            is_batch = nyaa.is_batch_title(title)
            is_trusted = nyaa.is_trusted_group(title)
            return (0 if is_fav else 1, 0 if is_batch else 1, 0 if is_trusted else 1)

        return sorted(rows, key=_sort_key)

    def render_batch_rows(self):
        self.clear_batch_rows()
        self.batch_scroll.get_vadjustment().set_value(0)
        self.batch_rows_rendered = 0
        self.load_more_batch_rows()

    def load_more_batch_rows(self):
        start = getattr(self, 'batch_rows_rendered', 0)
        end = min(start + BATCH_ROW_RENDER_BATCH_SIZE, len(self.batch_results))
        for item in self.batch_results[start:end]:
            item['is_batch'] = True
            row = Adw.ActionRow()
            row.set_use_markup(False)
            row.set_title(item.get('title') or tr('Batch sem título'))
            size = item.get('size') or '—'
            if item.get('source_type') == 'archive' or archive.parse_url(item.get('magnet', '')):
                file_count = item.get('file_count')
                subtitle_parts = [size]
                if file_count:
                    subtitle_parts.append(tr(f'{file_count} vídeos'))
                subtitle_parts.append('Internet Archive')
                row.set_subtitle('   ·   '.join(subtitle_parts))
            else:
                seeders = item.get('seeders') or '0'
                leechers = item.get('leechers') or '0'
                downloads = item.get('downloads') or '0'
                row.set_subtitle(
                    f"{size}   ·   ↑ {seeders}   ·   ↓ {leechers}   ·   {downloads} downloads"
                )
            if nyaa.is_trusted_group(item.get('title', '')):
                trusted_icon = Gtk.Image.new_from_icon_name('emblem-default-symbolic')
                trusted_icon.set_tooltip_text(tr('Fonte recomendada (grupo confiável)'))
                row.add_prefix(trusted_icon)
            else:
                row.add_prefix(Gtk.Image.new_from_icon_name('folder-videos-symbolic'))
            favorite = library.is_favorite_batch(self.current_anime, item)
            favorite_button = Gtk.Button.new_from_icon_name('starred-symbolic' if favorite else 'non-starred-symbolic')
            favorite_button.add_css_class('flat')
            favorite_button.set_tooltip_text(tr('Remover dos batches favoritos') if favorite else tr('Favoritar batch'))
            favorite_button.connect('clicked', lambda *_args, selected=item: self.toggle_batch_favorite(selected))
            row.add_suffix(favorite_button)
            row.add_suffix(self.button('Ver episódios', lambda selected=item: self.load_batch_episodes(selected)))
            self.batch_list.append(row)
        self.batch_rows_rendered = end
        return False

    def toggle_batch_favorite(self, item):
        library.toggle_favorite_batch(self.current_anime, item)
        self.batch_results = self.sort_batches_by_favorite(self.batch_results)
        self.render_batch_rows()

    def finish_releases(self, rows, error, query='', searched=None, request_id=None):
        if request_id is not None and request_id != getattr(self, 'release_search_request', request_id):
            return False
        self.busy = False
        if error:
            self.show_notice(tr(f'Falha ao consultar Nyaa: {error}'))
            return False
        rows = nyaa.sort_releases_by_trusted(rows)
        self.results = rows
        if searched is not None:
            self.update_search_trace(tr('Consultas: ') + '  ·  '.join(searched))
        self.results_count.set_text(tr(f'{len(rows)} releases encontradas'))
        for item in rows:
            title = item['title'] or tr('Release sem título')
            meta = f"{item['size']}   ·   {item['downloads']} downloads"
            row = Adw.ActionRow()
            row.set_use_markup(False)
            row.set_title(title)
            row.set_subtitle(meta)
            seeders = Gtk.Label(label=f"↑ {item['seeders']}")
            seeders.add_css_class('success')
            seeders.add_css_class('numeric')
            if nyaa.is_trusted_group(title):
                trusted_icon = Gtk.Image.new_from_icon_name('emblem-default-symbolic')
                trusted_icon.set_tooltip_text(tr('Fonte recomendada (grupo confiável)'))
                row.add_prefix(trusted_icon)
            else:
                row.add_prefix(Gtk.Image.new_from_icon_name('package-x-generic-symbolic'))
            row.add_suffix(seeders)
            leechers = Gtk.Label(label=f"↓ {item['leechers']}")
            leechers.add_css_class('dim-label')
            row.add_suffix(leechers)
            play = Gtk.Button.new_from_icon_name('media-playback-start-symbolic')
            play.add_css_class('suggested-action')
            play.set_tooltip_text(tr('Reproduzir esta release'))
            play.connect('clicked', lambda *_args, selected=item: self.play_item(selected))
            row.add_suffix(play)
            row.set_activatable(True)
            self.release_list.append(row)
        active_ep = getattr(self, 'active_episode', None)
        if rows:
            if active_ep is not None:
                self.show_notice(tr(f'{len(rows)} releases encontradas para o episódio {active_ep:02d}.'))
            else:
                self.show_notice(tr(f'{len(rows)} releases encontradas.'))
        elif active_ep is not None:
            self.show_notice(tr(f'Nenhuma release individual encontrada para o episódio {active_ep:02d}. Confira a aba Batches.'))
        else:
            self.show_notice('Nenhum torrent encontrado para esta busca.')
        return False

    def play_selected(self):
        selected = self.release_list.get_selected_row()
        if selected is None or selected.get_index() >= len(self.results):
            self.show_notice('Selecione uma release primeiro.')
            return
        self.play_item(self.results[selected.get_index()])

    def load_batch_episodes(self, item):
        self.selected_batch = item
        self.batch_load_request = getattr(self, 'batch_load_request', 0) + 1
        request_id = self.batch_load_request
        self.show_notice('Lendo episódios do batch…')

        def worker():
            try:
                if item.get('archive_files'):
                    files = list(item['archive_files'])
                elif item.get('source_type') == 'archive' or archive.parse_url(item.get('magnet', '')):
                    loaded = archive.fetch_item(item['magnet'])
                    item['archive_files'] = loaded['archive_files']
                    item['file_count'] = loaded['file_count']
                    files = list(loaded['archive_files'])
                else:
                    files = torrent.list_video_files(item['magnet'], torrent_url=item.get('torrent_url'))
                error = None
            except Exception as exc:
                files, error = [], exc
            GLib.idle_add(self.finish_batch_episodes, files, error, item, request_id)

        threading.Thread(target=worker, daemon=True).start()

    def finish_batch_episodes(self, files, error, item, request_id=None):
        if request_id is not None and request_id != getattr(self, 'batch_load_request', request_id):
            return False
        if error:
            self.show_notice(str(error))
            return False
        self.selected_batch = item
        self.batch_episode_heading.set_text(item.get('title', tr('Episódios do batch')))
        self.clear_list(self.batch_episode_list)
        self.batch_episode_rows = []
        self.batch_watched_badges = {}
        self.batch_episode_files = []
        for position, file in enumerate(files, start=1):
            number = torrent.episode_number(file['name']) or position
            self.batch_episode_files.append((number, file['name'].lower(), file))
        self.batch_episode_filter_query = ''
        self.batch_filtered_files = list(self.batch_episode_files)
        self.batch_files_rendered = 0
        self.batch_episode_scroll.get_vadjustment().set_value(0)
        self.load_more_batch_episodes()
        self.batch_episode_count.set_text(tr(f'{len(files)} episódios'))
        self.batch_episode_search.set_text('')
        self.batch_view.set_visible_child_name('episodes')
        self.refresh_watched_episodes()
        self.show_notice(tr(f'{len(files)} episódios encontrados dentro do batch.'))
        return False

    def filter_batch_episodes(self, *_args):
        query = self.batch_episode_search.get_text().strip().lower()
        self.batch_episode_filter_query = query
        source_files = getattr(self, 'batch_episode_files', [])
        self.batch_filtered_files = [record for record in source_files
                                     if not query or query in str(record[0]) or
                                     f'{record[0]:02d}' in query or query in record[1]]
        self.clear_list(self.batch_episode_list)
        self.batch_episode_scroll.get_vadjustment().set_value(0)
        self.batch_episode_rows = []
        self.batch_watched_badges = {}
        self.batch_files_rendered = 0
        self.batch_episode_count.set_text(tr(f'{len(self.batch_filtered_files)} episódios'))
        self.load_more_batch_episodes()

    def load_more_batch_episodes(self):
        start = getattr(self, 'batch_files_rendered', 0)
        end = min(start + BATCH_FILE_RENDER_BATCH_SIZE, len(self.batch_filtered_files))
        watched = getattr(self, 'watched_episodes', set())
        for number, filename, file in self.batch_filtered_files[start:end]:
            row = Adw.ActionRow()
            row.set_use_markup(False)
            row.set_title(self.episode_row_title(number))
            row.set_subtitle(f"{file['name']}  ·  {file['size']}")
            badge = Gtk.Label(label=f'{number:02d}')
            badge.add_css_class('numeric')
            badge.add_css_class('heading')
            badge.set_size_request(28, -1)
            row.add_prefix(badge)
            play = Gtk.Button.new_from_icon_name('media-playback-start-symbolic')
            play.add_css_class('suggested-action')
            play.set_tooltip_text(tr(f'Assistir episódio {number:02d}'))
            play.connect('clicked', lambda *_args, selected=file: self.play_batch_episode(selected))
            row.add_suffix(play)
            watched_badge = Gtk.Image.new_from_icon_name('emblem-ok-symbolic')
            watched_badge.add_css_class('success')
            watched_badge.set_tooltip_text(tr('Assistido'))
            watched_badge.set_visible(number in watched)
            row.add_suffix(watched_badge)
            row.set_activatable(True)
            row.connect('activated', lambda *_args, selected=file: self.play_batch_episode(selected))
            self.add_episode_context_menu(row, number,
                                          lambda selected=file: self.batch_episodes_above(selected))
            self.batch_episode_list.append(row)
            self.batch_episode_rows.append((number, filename, row, file))
            self.batch_watched_badges.setdefault(number, []).append(watched_badge)
        self.batch_files_rendered = end
        return False

    def batch_episodes_above(self, selected):
        numbers = []
        for number, _filename, file in self.batch_episode_files:
            if file is selected:
                break
            numbers.append(number)
        return numbers

    def play_batch_episode(self, file):
        if getattr(self, 'selected_batch', None):
            self.play_item(
                self.selected_batch,
                file_index=file['index'],
                file_name=file['name'],
                stream_url=file.get('url'),
            )

    @staticmethod
    def _child_environment():
        child_environment = os.environ.copy()
        # PyInstaller prepends its private libraries for Python and GTK.
        # External Node/npm native modules and the host mpv must use the
        # distro libraries instead of incompatible bundled OpenSSL/libffi.
        original_library_path = child_environment.pop('LD_LIBRARY_PATH_ORIG', None)
        if original_library_path:
            child_environment['LD_LIBRARY_PATH'] = original_library_path
        else:
            child_environment.pop('LD_LIBRARY_PATH', None)
        return child_environment

    def play_item(self, item, use_current_anime=True, file_index=None, file_name=None,
                  episode_number=None, stream_url=None):
        direct_url = stream_url or item.get('stream_url')
        mpv = shutil.which('mpv')
        if not mpv:
            self.show_notice('Instale o mpv para reproduzir torrents.')
            return
        if not direct_url:
            webtorrent = shutil.which('webtorrent')
            node = shutil.which('node')
            if not webtorrent or not node:
                self.show_notice('Node.js e WebTorrent CLI não foram encontrados. Reinstale o aplicativo.')
                return
        playback_directory = None
        try:
            child_environment = self._child_environment()
            if direct_url:
                command = [mpv, '--really-quiet', '--loop=no', '--ontop', direct_url]
            else:
                temporary_directory = settings.temporary_directory()
                temporary_directory.mkdir(parents=True, exist_ok=True)
                playback_directory = Path(tempfile.mkdtemp(prefix='anime-nyaa-', dir=temporary_directory))
                ACTIVE_PLAYBACK_DIRECTORIES.add(playback_directory)
                helper = Path(__file__).resolve().parents[1] / 'services' / 'stream_episode.mjs'
                command = [node, str(helper), webtorrent, item['magnet'],
                           str(file_index) if file_index is not None else '-1',
                           str(playback_directory), mpv]
            process = subprocess.Popen(
                command, cwd=str(Path.home()), stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                env=child_environment,
                start_new_session=True,
            )
            if playback_directory is not None:
                try:
                    (playback_directory / 'session.pid').write_text(str(process.pid), encoding='ascii')
                except OSError:
                    pass
        except (OSError, KeyError, ValueError) as exc:
            if playback_directory is not None:
                ACTIVE_PLAYBACK_DIRECTORIES.discard(playback_directory)
                shutil.rmtree(playback_directory, ignore_errors=True)
            self.show_notice(tr(f'Não foi possível iniciar a reprodução: {exc}'))
            return
        if episode_number is None:
            episode_number = item.get('episode_number')
        if episode_number is None and file_name:
            episode_number = torrent.episode_number(file_name)
        if episode_number is None and use_current_anime:
            episode_number = getattr(self, 'active_episode', None)
        anime = self.current_anime if use_current_anime else None
        anime_id = (anime or {}).get('id') or item.get('anilist_id')
        try:
            if mal_sync.change(anime_id, [episode_number], True):
                self.queue_mal_sync(anime or {'id': anime_id}, push_through=episode_number)
        except Exception as exc:
            self.show_notice(tr(f'A reprodução iniciou, mas não foi possível salvar o progresso: {exc}'))
        try:
            history.record(item, anime, file_index=file_index, file_name=file_name,
                           episode_number=episode_number, stream_url=direct_url)
        except Exception as exc:
            self.show_notice(tr(f'A reprodução iniciou, mas não foi possível salvar no histórico: {exc}'))
        if anime_id and (self.current_anime or {}).get('id') == anime_id:
            self.refresh_watched_episodes()
        credentials = settings.lastfm_credentials()
        if (credentials['enabled'] and credentials['session_key']
                and lastfm_progress.claim(anime_id, episode_number)):
            anime_title = (anime or {}).get('display_title') or item.get('title', 'Anime')
            threading.Thread(
                target=self.scrobble_episode_themes,
                args=(anime_id, episode_number, anime_title, credentials, int(time.time())), daemon=True,
            ).start()
        session_id = getattr(self, 'playback_session_counter', 0) + 1
        self.playback_session_counter = session_id
        self.current_playback_session_id = session_id
        threading.Thread(
            target=self.monitor_playback,
            args=(process, file_name or item['title'], playback_directory, session_id, bool(direct_url)),
            daemon=True,
        ).start()
        display_title = file_name or item.get('title', 'Anime')
        initial_status = tr('Abrindo o reprodutor mpv…') if direct_url else tr('Conectando ao WebTorrent…')
        if hasattr(self, 'show_playback_status'):
            self.show_playback_status(display_title, initial_status, process, session_id=session_id)
        else:
            self.show_notice(tr(f'Abrindo no mpv: {display_title}'))

    def scrobble_episode_themes(self, anime_id, episode_number, anime_title, credentials, timestamp):
        try:
            tracks = lastfm.episode_tracks(anime_id, episode_number)
            if not tracks:
                lastfm_progress.release(anime_id, episode_number)
                GLib.idle_add(self.show_notice,
                              tr(f'Não encontrei abertura e encerramento para {anime_title}.'))
                return
            accepted = lastfm.scrobble(
                credentials['api_key'], credentials['api_secret'],
                credentials['session_key'], tracks, timestamp=timestamp,
            )
            lastfm_progress.mark_submitted(anime_id, episode_number)
            GLib.idle_add(self.show_notice,
                          tr(f'{accepted} tema(s) de {anime_title} enviados ao Last.fm.'))
        except Exception as exc:
            lastfm_progress.release(anime_id, episode_number)
            GLib.idle_add(self.show_notice, tr(f'Falha ao enviar os temas ao Last.fm: {exc}'))

    def monitor_playback(self, process, title, playback_directory=None, session_id=None, direct_stream=False):
        output_lines = []
        try:
            if direct_stream and hasattr(self, 'update_playback_status'):
                GLib.idle_add(self.update_playback_status, tr('Reproduzindo no mpv'), True, session_id)
            if process.stdout:
                for line in iter(process.stdout.readline, ''):
                    output_lines.append(line)
                    line_clean = line.strip()
                    if line_clean.startswith('STATUS:'):
                        status = line_clean[len('STATUS:'):].strip()
                        if status.startswith('PLAYING'):
                            msg = status[len('PLAYING'):].strip() or tr('Reproduzindo no mpv')
                            if hasattr(self, 'update_playback_status'):
                                GLib.idle_add(self.update_playback_status, msg, True, session_id)
                        else:
                            if hasattr(self, 'update_playback_status'):
                                GLib.idle_add(self.update_playback_status, tr(status), False, session_id)
            process.wait()
            cancelled = session_id in getattr(self, 'cancelled_playback_sessions', ())
            if getattr(self, 'cancelled_playback_sessions', None) and session_id in self.cancelled_playback_sessions:
                self.cancelled_playback_sessions.discard(session_id)
            if process.returncode != 0:
                if not cancelled:
                    if hasattr(self, 'dismiss_playback_status'):
                        GLib.idle_add(self.dismiss_playback_status, session_id)
                    details = ''.join(output_lines).strip().splitlines()
                    reason = '\n'.join(details[-4:])[-500:] if details else tr(f'WebTorrent encerrou com código {process.returncode}.')
                    GLib.idle_add(self.show_notice, tr(f'Falha ao reproduzir {title}: {reason}'))
            else:
                if hasattr(self, 'update_playback_status'):
                    GLib.idle_add(self.update_playback_status, tr('Reprodução concluída'), True, session_id)
        finally:
            if playback_directory is not None:
                ACTIVE_PLAYBACK_DIRECTORIES.discard(playback_directory)
                shutil.rmtree(playback_directory, ignore_errors=True)

    def open_page(self):
        query = getattr(self, 'active_search_query', '') or self.release_query.get_text().strip()
        if not query:
            query = self.active_query or anilist.torrent_query(self.current_anime or {})
            if self.search_mode == 'batch':
                query = f'{query} batch'
        category = CATEGORY_CODES[self.category.get_selected()]
        url = 'https://nyaa.si/?' + urllib.parse.urlencode({'f': '0', 'c': category, 'q': query})
        webbrowser.open(url)
