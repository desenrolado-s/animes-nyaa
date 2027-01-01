"""Nyaa result lists, batch file browsing and mpv playback."""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import webbrowser
from pathlib import Path
from typing import TYPE_CHECKING, Any

from gi.repository import GLib

from ..services import lastfm
from ..services.mal import mal_sync
from ..services.metadata import anilist
from ..services.playback import mpv_ipc
from ..services.sources import BatchFile, BatchItem, archive, downloader, item_get, nyaa, torrent
from ..services.subtitles import media_probe
from ..storage import history, lastfm_progress, library, settings, watch_progress
from .common import CATEGORY_CODES
from .i18n import tr
from .loader import bind_widgets, load_ui

if TYPE_CHECKING:
    from gi.repository import Gtk

    from .contracts import AnimeAppProtocol


BATCH_ROW_RENDER_BATCH_SIZE = 30
BATCH_FILE_RENDER_BATCH_SIZE = 40
ACTIVE_PLAYBACK_DIRECTORIES = set()


class ResultsUI:
    if TYPE_CHECKING:
        results_heading: Gtk.Label
        search_info_button: Gtk.MenuButton
        search_trace: Gtk.Label
        release_query: Gtk.Entry
        extra_pattern_revealer: Gtk.Revealer
        extra_pattern: Gtk.Entry
        extra_pattern_button: Gtk.Button
        results_count: Gtk.Label
        release_list: Gtk.ListBox

        release_search_request: int
        active_search_query: str
        active_episode: int | None
        batch_results: list[BatchItem]
        batch_rows_rendered: int
        selected_batch: BatchItem | None
        batch_load_request: int
        batch_episode_meta: dict[int, torrent.EpisodeInfo]
        batch_episode_arcs: dict[int, str]
        batch_has_multiple_seasons: bool
        batch_target_season: int | None
        batch_has_multiple_arcs: bool
        batch_target_arc: str | None
        batch_watched_badges: dict[int, list[Gtk.Image]]
        batch_episode_cover_widgets: dict[int, tuple[Any, ...]]
        batch_download_buttons: dict[int, Gtk.Button]
        release_download_buttons: list[tuple[BatchItem | dict[str, Any], Gtk.Button]]

    # Results page & batch search loading
    def build_results_page(self: AnimeAppProtocol):
        builder = load_ui('results_page')
        bind_widgets(
            self, builder,
            'results_heading', 'search_info_button', 'search_trace',
            'release_query', 'extra_pattern_revealer', 'extra_pattern',
            'extra_pattern_button', 'results_count', 'release_list',
        )
        back_to_episodes = builder.get_object('back_to_episodes_button')
        back_to_episodes.connect('clicked', lambda *_: self.show_anime())
        self.release_query.connect('activate', lambda *_: self.search_edited_releases())
        search_button = builder.get_object('search_releases_button')
        search_button.connect('clicked', lambda *_: self.search_edited_releases())
        self.extra_pattern_button.connect('clicked', lambda *_: self.toggle_extra_pattern())
        play_selected = builder.get_object('play_selected_button')
        play_selected.connect('clicked', lambda *_: self.play_selected())
        open_nyaa = builder.get_object('open_nyaa_button')
        open_nyaa.connect('clicked', lambda *_: self.open_page())
        self.set_pointer_cursor(search_button, self.extra_pattern_button, play_selected, open_nyaa)
        return builder.get_object('results_page')

    def update_search_trace(self: AnimeAppProtocol, text):
        self.search_trace.set_text(text)
        if hasattr(self, 'search_info_button'):
            self.search_info_button.set_visible(bool(text.strip()))

    def toggle_extra_pattern(self: AnimeAppProtocol):
        visible = not self.extra_pattern_revealer.get_reveal_child()
        self.extra_pattern_revealer.set_reveal_child(visible)
        self.extra_pattern_button.set_label(tr('− Remover padrão adicional') if visible else tr('＋ Adicionar padrão de pesquisa'))
        if visible:
            self.extra_pattern.grab_focus()

    def search_edited_releases(self: AnimeAppProtocol):
        query = self.release_query.get_text().strip()
        if not query:
            self.show_notice('Digite os termos que deseja pesquisar no Nyaa.')
            self.release_query.grab_focus()
            return
        self.search_releases(query, mode=self.search_mode,
                             episode=getattr(self, 'active_episode', None), edited=True)

    def clear_release_rows(self: AnimeAppProtocol):
        self.release_download_buttons = []
        self.clear_list(self.release_list)

    def clear_batch_rows(self: AnimeAppProtocol):
        self.clear_list(self.batch_list)

    @staticmethod
    def _format_elapsed(seconds: int) -> str:
        seconds = max(0, int(seconds))
        minutes, secs = divmod(seconds, 60)
        return f'{minutes}:{secs:02d}'

    def _start_batch_search_loading(self: AnimeAppProtocol, label_text: str) -> None:
        timer_id = getattr(self, '_batch_search_timer_id', 0)
        if timer_id:
            GLib.source_remove(timer_id)
            self._batch_search_timer_id = 0
        self._batch_search_started_at = time.monotonic()

        revealer = getattr(self, 'batch_search_loading_revealer', None)
        if revealer is not None:
            self.batch_search_loading_label.set_text(label_text)
            self.batch_search_loading_detail.set_visible(False)
            self.batch_search_loading_detail.set_text('')
            self.batch_search_spinner.start()
            revealer.set_reveal_child(True)

        empty_status = getattr(self, 'batch_empty_status', None)
        if empty_status is not None:
            empty_status.set_title(tr('Carregando batches…'))
            empty_status.set_description(
                tr('Consultando a fonte selecionada. Isso pode levar alguns segundos.')
            )

        self._batch_search_timer_id = GLib.timeout_add_seconds(
            1, self._tick_batch_search_loading
        )

    def _tick_batch_search_loading(self: AnimeAppProtocol) -> bool:
        revealer = getattr(self, 'batch_search_loading_revealer', None)
        if revealer is None or not revealer.get_reveal_child():
            self._batch_search_timer_id = 0
            return False
        elapsed = int(time.monotonic() - getattr(self, '_batch_search_started_at', time.monotonic()))
        if elapsed >= 2:
            elapsed_text = self._format_elapsed(elapsed)
            if elapsed >= 10:
                detail = tr(
                    f'Tempo decorrido: {elapsed_text} · Aguardando resposta do servidor…'
                )
            else:
                detail = tr(f'Tempo decorrido: {elapsed_text}')
            self.batch_search_loading_detail.set_text(detail)
            self.batch_search_loading_detail.set_visible(True)
        return True

    def _stop_batch_search_loading(self: AnimeAppProtocol) -> None:
        timer_id = getattr(self, '_batch_search_timer_id', 0)
        if timer_id:
            GLib.source_remove(timer_id)
            self._batch_search_timer_id = 0
        revealer = getattr(self, 'batch_search_loading_revealer', None)
        if revealer is not None:
            self.batch_search_spinner.stop()
            revealer.set_reveal_child(False)
        empty_status = getattr(self, 'batch_empty_status', None)
        if empty_status is not None:
            empty_status.set_title(tr('Nenhum batch salvo ainda'))
            empty_status.set_description(
                tr('Use “Buscar batches” ou cole um link do Nyaa ou Archive.org.')
            )

    def cancel_batch_search(self: AnimeAppProtocol) -> None:
        self.release_search_request = getattr(self, 'release_search_request', 0) + 1
        self.busy = False
        self._stop_batch_search_loading()
        self.show_notice('Busca de batches cancelada.')

    def _stop_batch_loading_timers(self: AnimeAppProtocol) -> None:
        tick_id = getattr(self, '_batch_loading_tick_source', 0)
        if tick_id:
            GLib.source_remove(tick_id)
            self._batch_loading_tick_source = 0
        if hasattr(self, '_stop_batch_spinner'):
            self._stop_batch_spinner()

    def _terminate_batch_load_process(self: AnimeAppProtocol) -> None:
        cancel_event = getattr(self, '_batch_load_cancel_event', None)
        if cancel_event is not None:
            cancel_event.set()
        proc = getattr(self, '_batch_load_process', None)
        self._batch_load_process = None
        if proc is not None:
            torrent._terminate_process(proc)

    def _cancel_active_batch_operations(self: AnimeAppProtocol) -> None:
        self.release_search_request = getattr(self, 'release_search_request', 0) + 1
        self.batch_load_request = getattr(self, 'batch_load_request', 0) + 1
        self.busy = False
        self._stop_batch_search_loading()
        self._stop_batch_loading_timers()
        self._terminate_batch_load_process()

    def show_saved_batches(self: AnimeAppProtocol):
        self.batch_results = library.favorite_batches(self.current_anime)
        self.render_batch_rows()
        count = len(self.batch_results)
        self.update_batch_search_trace(
            tr(f'{count} batches favoritos salvos. Clique em “Buscar batches” para atualizar.')
            if count else tr('Seus batches favoritos aparecerão aqui, mesmo antes de pesquisar.')
        )
        self.show_notice_once(
            'saved_batches',
            tr(f'{count} batches favoritos salvos para este anime.') if count else
            tr('Você pode buscar batches ou favoritar um para encontrá-lo aqui depois.'),
        )

    def _selected_category_code(self: AnimeAppProtocol) -> str:
        """Return the Nyaa category code for the active dropdown item safely."""
        selected = self.category.get_selected()
        if 0 <= selected < len(CATEGORY_CODES):
            return CATEGORY_CODES[selected]
        return CATEGORY_CODES[0]

    def search_releases(self: AnimeAppProtocol, query, mode='episode', episode=None, edited=False):
        # Incrementing request_id invalidates any older in-flight Nyaa/Archive worker results.
        self.release_search_request = getattr(self, 'release_search_request', 0) + 1
        request_id = self.release_search_request
        self.busy = True
        self.clear_release_rows()
        category = self._selected_category_code()
        if mode == 'batch':
            extra_pattern = self.batch_search_extra.get_text().strip() if self.batch_search_extra.get_visible() else ''
        else:
            extra_pattern = self.extra_pattern.get_text().strip() if self.extra_pattern_revealer.get_reveal_child() else ''
        anime_titles = (self.current_anime.get('title') or {}) if self.current_anime else {}
        seasons = [nyaa.season_number_from_title(anime_titles.get(key) or '')
                   for key in ('english', 'romaji', 'native')]
        season = next((value for value in seasons if value is not None), None)
        view_url = nyaa.parse_view_url(query) if mode == 'batch' else None
        archive_url = archive.parse_url(query) if (mode == 'batch' and not view_url) else None
        direct_url = view_url or archive_url
        if mode == 'batch':
            if archive_url:
                loading_msg = tr('Carregando batch do Internet Archive…')
            elif view_url:
                loading_msg = tr('Carregando batch do Nyaa…')
            else:
                loading_msg = tr('Buscando batches no Nyaa…')
            self.show_notice(loading_msg)
            self._start_batch_search_loading(loading_msg)
        else:
            self.show_notice('Buscando releases no Nyaa…')
        is_movie = nyaa.is_movie_media(self.current_anime)
        if direct_url:
            display_queries = [direct_url]
            editable_query = direct_url
            self._last_auto_batch_url = direct_url
        else:
            base_query_sets = [[query]] if edited else self.default_query_sets(mode, episode, is_movie=is_movie)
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
                rows: list[BatchItem] = []
                searched: list[str] = []
                if view_url:
                    searched.append(view_url)
                    result = nyaa.fetch_view(view_url)
                    result.is_batch = True
                    rows.append(result)
                elif archive_url:
                    searched.append(archive_url)
                    result = archive.fetch_item(archive_url)
                    result.is_batch = True
                    rows.append(result)
                else:
                    seen: set[str] = set()
                    for queries in query_sets:
                        for search_query in queries:
                            if request_id != getattr(self, 'release_search_request', request_id):
                                return
                            if searched and nyaa.SEARCH_DELAY_SECONDS > 0:
                                time.sleep(nyaa.SEARCH_DELAY_SECONDS)
                                if request_id != getattr(self, 'release_search_request', request_id):
                                    return
                            searched.append(search_query)
                            for result in nyaa.search(search_query, category):
                                batch = (
                                    nyaa.is_likely_batch_release(result)
                                    if mode == 'batch'
                                    else nyaa.is_batch_title(result.title)
                                )
                                if mode == 'batch' and not edited and not is_movie and not batch:
                                    continue
                                if mode == 'episode' and not is_movie and (batch or (not edited and not nyaa.matches_episode(
                                        result.title, episode, season=season))):
                                    continue
                                result.is_batch = True if mode == 'batch' else batch
                                if result.magnet not in seen:
                                    seen.add(result.magnet)
                                    rows.append(result)
                error = None
            except Exception as exc:
                rows, error, searched = [], exc, []
            callback = self.finish_batches if mode == 'batch' else self.finish_releases
            GLib.idle_add(callback, rows, error, query, searched, request_id)

        threading.Thread(target=worker, daemon=True).start()

    def default_query_sets(self: AnimeAppProtocol, mode, episode, *, is_movie=False):
        titles = self.current_anime.get('title') if self.current_anime else {}
        anime_titles = list(dict.fromkeys(titles.get(key, '') for key in ('english', 'romaji', 'native')))
        anime_titles = [title for title in anime_titles if title]
        if not anime_titles:
            anime_titles = [self.active_query]
        if mode == 'batch' or is_movie:
            return nyaa.build_batch_query_sets(
                [titles.get(key, '') for key in ('english', 'romaji', 'native')],
                fallback_query=self.active_query,
                is_movie=is_movie,
            )
        seasons = [nyaa.season_number_from_title(title) for title in anime_titles]
        season = next((value for value in seasons if value is not None), None)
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
        # now we will consider S01 when season is none as well
        patterns.extend((
            f'S01E{padded}',
            f'E{padded}',
            f'EP{padded}',
            f'EP {padded}',
            f'Episode {padded}',
        ))
        if season is None and number < 100:
            patterns.extend((f'S01E{padded}', f'S01E{number}'))
        patterns.extend((padded, str(number)))
        if number < 100:
            three_digits = f'{number:03d}'
            patterns.extend((f'E{three_digits}', f'EP{three_digits}', three_digits))
        patterns = list(dict.fromkeys(patterns))
        return [[f'{title} {pattern}' for pattern in patterns] for title in anime_titles]

    def is_results_active(self: AnimeAppProtocol):
        if getattr(self, 'episode_tab_stack', None):
            return (self.stack.get_visible_child_name() == 'anime' and
                    self.anime_tabs.get_visible_child_name() == 'episodes' and
                    self.episode_tab_stack.get_visible_child_name() == 'results')
        return self.stack.get_visible_child_name() == 'results'

    def category_changed(self: AnimeAppProtocol, *_args):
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

    def finish_batches(self: AnimeAppProtocol, rows, error, query='', searched=None, request_id=None):
        if request_id is not None and request_id != getattr(self, 'release_search_request', request_id):
            return False
        self.busy = False
        self._stop_batch_search_loading()
        if error:
            if archive.parse_url(query):
                self.show_notice(tr(f'Falha ao consultar Internet Archive: {tr(str(error))}'))
            else:
                self.show_notice(tr(f'Falha ao consultar batches no Nyaa: {tr(str(error))}'))
            return False
        favorites = library.favorite_batches(self.current_anime)
        seen = {item.magnet for item in favorites}
        merged = favorites + [item for item in rows if item.magnet not in seen]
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

    def sort_batches_by_favorite(self: AnimeAppProtocol, rows: list[BatchItem]) -> list[BatchItem]:
        is_movie = nyaa.is_movie_media(self.current_anime)

        def _sort_key(item: BatchItem) -> tuple[int, ...]:
            title = item.title
            is_fav = library.is_favorite_batch(self.current_anime, item)
            is_batch = nyaa.is_likely_batch_release(item)
            is_trusted = nyaa.is_trusted_group(title)
            try:
                seeders = int(item.seeders or 0)
            except (TypeError, ValueError):
                seeders = 0
            if is_movie:
                return (0 if is_fav else 1, 0 if is_trusted else 1, -seeders)
            return (0 if is_fav else 1, 0 if is_batch else 1, 0 if is_trusted else 1, -seeders)

        return sorted(rows, key=_sort_key)

    def render_batch_rows(self: AnimeAppProtocol):
        self.clear_batch_rows()
        if hasattr(self.batch_list, 'unselect_all'):
            self.batch_list.unselect_all()
        vadj = self.batch_scroll.get_vadjustment()
        if vadj is not None:
            vadj.set_value(0)
        self.batch_rows_rendered = 0
        self.load_more_batch_rows()

    def _apply_batch_favorite_button_state(self: AnimeAppProtocol, button, favorite: bool) -> None:
        from gi.repository import Gtk

        button.add_css_class('batch-favorite-button')
        button.add_css_class('flat')
        if favorite:
            button.add_css_class('is-favorite')
        else:
            button.remove_css_class('is-favorite')
        star_label = Gtk.Label()
        star_label.add_css_class('batch-favorite-star')
        if favorite:
            star_label.set_markup('<span foreground="#f5c211">★</span>')
        else:
            star_label.set_text('☆')
        button.set_child(star_label)
        button.set_tooltip_text(
            tr('Remover dos batches favoritos') if favorite else tr('Favoritar batch')
        )

    def load_more_batch_rows(self: AnimeAppProtocol):
        start = getattr(self, 'batch_rows_rendered', 0)
        end = min(start + BATCH_ROW_RENDER_BATCH_SIZE, len(self.batch_results))
        for item in self.batch_results[start:end]:
            item.is_batch = True
            builder = load_ui('batch_row')
            row = builder.get_object('row')
            row.set_title(item.title or tr('Batch sem título'))
            size = item.size or '—'
            is_archive = item.source_type == 'archive' or bool(archive.parse_url(item.magnet))
            seeders_count = 0
            if is_archive:
                file_count = item.file_count
                subtitle_parts = [size]
                if file_count:
                    subtitle_parts.append(tr(f'{file_count} vídeos'))
                subtitle_parts.append('Internet Archive')
                row.set_subtitle('   ·   '.join(subtitle_parts))
            else:
                seeders = item.seeders or '0'
                try:
                    seeders_count = int(seeders)
                except (TypeError, ValueError):
                    seeders_count = 0
                leechers = item.leechers or '0'
                downloads = item.downloads or '0'
                row.set_subtitle(
                    f"{size}   ·   ↑ {seeders}   ·   ↓ {leechers}   ·   {downloads} downloads"
                )
            source_icon = builder.get_object('source_icon')
            title = item.title
            if nyaa.is_trusted_group(title):
                source_icon.set_from_icon_name('emblem-default-symbolic')
                source_icon.set_tooltip_text(tr('Fonte recomendada (grupo confiável)'))
            is_br = nyaa.is_br_fansub(title)
            is_dead = (not is_archive) and seeders_count <= 0
            sources = nyaa.streaming_sources(title)
            source_badges = builder.get_object('source_badges')
            br_badge = builder.get_object('br_badge')
            if br_badge is not None:
                br_badge.set_visible(is_br)
            rip_badge = builder.get_object('rip_badge')
            if rip_badge is not None:
                rip_badge.set_visible(is_dead)
            for code in ('NF', 'CR', 'DSNP', 'AMZN', 'ATVP', 'MAX', 'PCOK', 'PMTP', 'HULU'):
                badge = builder.get_object(f'{code.lower()}_badge')
                if badge is not None:
                    badge.set_visible(code in sources)
            source_badges.set_visible(bool(sources) or is_br or is_dead)
            info_button = builder.get_object('info_button')
            has_nyaa_view = bool(nyaa.parse_view_url(item.torrent_url))
            if info_button is not None:
                info_button.set_visible(has_nyaa_view)
                if has_nyaa_view:
                    info_button.connect(
                        'clicked',
                        lambda *_args, selected=item: self.open_torrent_description(selected),
                    )
                    self.set_pointer_cursor(info_button)
            favorite = library.is_favorite_batch(self.current_anime, item)
            item.is_favorite = favorite
            favorite_button = builder.get_object('favorite_button')
            self._apply_batch_favorite_button_state(favorite_button, favorite)
            favorite_button.connect('clicked', lambda *_args, selected=item: self.toggle_batch_favorite(selected))
            episodes_button = builder.get_object('episodes_button')
            episodes_button.connect('clicked', lambda *_args, selected=item: self.load_batch_episodes(selected))
            row.connect('activated', lambda *_args, selected=item: self.load_batch_episodes(selected))
            self.set_pointer_cursor(favorite_button, episodes_button)
            self.batch_list.append(row)
        self.batch_rows_rendered = end
        return False

    def toggle_batch_favorite(self: AnimeAppProtocol, item):
        library.toggle_favorite_batch(self.current_anime, item)
        self.batch_results = self.sort_batches_by_favorite(self.batch_results)
        self.render_batch_rows()

    def finish_releases(self: AnimeAppProtocol, rows, error, query='', searched=None, request_id=None):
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
        if not hasattr(self, 'release_download_buttons'):
            self.release_download_buttons = []
        for item in rows:
            title = item.title or tr('Release sem título')
            meta = f"{item.size}   ·   {item.downloads} downloads"
            builder = load_ui('release_row')
            row = builder.get_object('row')
            row.set_title(title)
            row.set_subtitle(meta)
            source_icon = builder.get_object('source_icon')
            if nyaa.is_trusted_group(title):
                source_icon.set_from_icon_name('emblem-default-symbolic')
                source_icon.set_tooltip_text(tr('Fonte recomendada (grupo confiável)'))
            try:
                rel_seeders = int(item.seeders or 0)
            except (TypeError, ValueError):
                rel_seeders = 0
            is_br = nyaa.is_br_fansub(title)
            is_dead = rel_seeders <= 0
            release_badges = builder.get_object('release_badges')
            if release_badges is not None:
                br_badge = builder.get_object('br_badge')
                if br_badge is not None:
                    br_badge.set_visible(is_br)
                rip_badge = builder.get_object('rip_badge')
                if rip_badge is not None:
                    rip_badge.set_visible(is_dead)
                release_badges.set_visible(is_br or is_dead)
            seeders_label = builder.get_object('seeders_label')
            if seeders_label is not None:
                seeders_label.set_label(f"↑ {item.seeders}")
            leechers_label = builder.get_object('leechers_label')
            if leechers_label is not None:
                leechers_label.set_label(f"↓ {item.leechers}")
            options_button = builder.get_object('options_button')
            options_button.connect('clicked', lambda *_args, selected=item: self.open_episode_options(selected))
            info_button = builder.get_object('info_button')
            has_nyaa_view = bool(nyaa.parse_view_url(item.torrent_url))
            if info_button is not None:
                info_button.set_visible(has_nyaa_view)
                if has_nyaa_view:
                    info_button.connect(
                        'clicked',
                        lambda *_args, selected=item: self.open_torrent_description(selected),
                    )
                    self.set_pointer_cursor(info_button)
            download_button = builder.get_object('download_button')
            download_button.connect('clicked', lambda *_args, selected=item: self.trigger_row_download(selected))
            self._sync_download_button_widget(
                download_button,
                item,
                file_index=item_get(item, 'file_index'),
                file_name=item_get(item, 'file_name') or item.title,
                stream_url=item_get(item, 'stream_url'),
            )
            self.release_download_buttons.append((item, download_button))
            play_button = builder.get_object('play_button')
            play_button.connect('clicked', lambda *_args, selected=item: self.play_item(selected))
            row.connect('activated', lambda *_args, selected=item: self.play_item(selected))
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

    def play_selected(self: AnimeAppProtocol):
        selected = self.release_list.get_selected_row()
        if selected is None or selected.get_index() >= len(self.results):
            self.show_notice('Selecione uma release primeiro.')
            return
        self.play_item(self.results[selected.get_index()])

    def _start_batch_episode_loading(self: AnimeAppProtocol, item: BatchItem, is_archive: bool) -> threading.Event:
        self._stop_batch_loading_timers()
        self._terminate_batch_load_process()

        cancel_event = threading.Event()
        self._batch_load_cancel_event = cancel_event
        self._batch_load_process = None
        self._batch_loading_started_at = time.monotonic()
        self._batch_loading_is_archive = is_archive

        if hasattr(self, 'batch_loading_heading'):
            self.batch_loading_heading.set_text(item.title or tr('Episódios do batch'))
            self.batch_loading_source_badge.set_text('Internet Archive' if is_archive else 'Nyaa Torrent')
            self.batch_loading_source_badge.set_visible(True)
            self.batch_loading_icon_stack.set_visible_child_name('spinner')
            if hasattr(self, '_start_batch_spinner'):
                self._start_batch_spinner()
            self.batch_loading_title.set_text(tr('Carregando episódios do batch…'))
            if is_archive:
                initial_status = tr('Consultando metadados no Internet Archive…')
            elif item.torrent_url:
                initial_status = tr('Baixando arquivo .torrent do Nyaa…')
            else:
                initial_status = tr('Conectando aos peers do torrent para ler os arquivos…')
            self.batch_loading_status.set_text(initial_status)
            self.batch_loading_progress.set_visible(True)
            self.batch_loading_progress.pulse()
            self.batch_loading_elapsed.set_text(tr('Tempo decorrido: 0:00'))
            self.batch_loading_retry_button.set_visible(False)
            self.batch_loading_cancel_button.set_label(tr('Cancelar'))
            self.batch_loading_cancel_button.set_visible(True)
            self.batch_view.set_visible_child_name('loading')
            self._batch_loading_tick_source = GLib.timeout_add(
                120, self._tick_batch_episode_loading
            )
        return cancel_event

    def _tick_batch_episode_loading(self: AnimeAppProtocol) -> bool:
        if (not hasattr(self, 'batch_view')
                or self.batch_view.get_visible_child_name() != 'loading'
                or self.batch_loading_icon_stack.get_visible_child_name() != 'spinner'):
            self._batch_loading_tick_source = 0
            return False
        self.batch_loading_progress.pulse()
        elapsed = int(time.monotonic() - getattr(self, '_batch_loading_started_at', time.monotonic()))
        elapsed_text = self._format_elapsed(elapsed)
        if elapsed < 5:
            hint = tr(f'Tempo decorrido: {elapsed_text}')
        elif elapsed < 15:
            if getattr(self, '_batch_loading_is_archive', False):
                hint = tr(f'Tempo decorrido: {elapsed_text} · Aguardando resposta do Internet Archive…')
            else:
                hint = tr(f'Tempo decorrido: {elapsed_text} · Aguardando resposta dos peers do torrent…')
        else:
            hint = tr(
                f'Tempo decorrido: {elapsed_text} · Batches grandes podem demorar um pouco, mas o carregamento continua ativo.'
            )
        self.batch_loading_elapsed.set_text(hint)
        return True

    def _update_batch_loading_status(self: AnimeAppProtocol, message: str, request_id: int) -> bool:
        if request_id != getattr(self, 'batch_load_request', None):
            return False
        if hasattr(self, 'batch_loading_status') and message:
            self.batch_loading_status.set_text(tr(message))
        return False

    def cancel_batch_episode_load(self: AnimeAppProtocol) -> None:
        self.batch_load_request = getattr(self, 'batch_load_request', 0) + 1
        self._stop_batch_loading_timers()
        self._terminate_batch_load_process()
        if hasattr(self, 'batch_view'):
            self.batch_view.set_visible_child_name('catalog')
        self.show_notice('Carregamento do batch cancelado.')

    def retry_batch_episode_load(self: AnimeAppProtocol) -> None:
        batch = getattr(self, 'selected_batch', None)
        if batch is not None:
            self.load_batch_episodes(batch)

    def open_torrent_description(self: AnimeAppProtocol, item):
        if item is None:
            return None
        from .description_dialog import open_torrent_description_window

        return open_torrent_description_window(getattr(self, 'window', None), item)

    def load_batch_episodes(self: AnimeAppProtocol, item: BatchItem):
        self.selected_batch = item
        self.batch_load_request = getattr(self, 'batch_load_request', 0) + 1
        request_id = self.batch_load_request
        if item.archive_files:
            self._stop_batch_loading_timers()
            self.finish_batch_episodes(list(item.archive_files), None, item, request_id)
            return

        is_archive = item.source_type == 'archive' or bool(archive.parse_url(item.magnet))
        cancel_event = self._start_batch_episode_loading(item, is_archive=is_archive)
        self.show_notice('Lendo episódios do batch…')

        def on_status(message):
            if not cancel_event.is_set():
                GLib.idle_add(self._update_batch_loading_status, message, request_id)

        def on_process(proc):
            if request_id == getattr(self, 'batch_load_request', None) and not cancel_event.is_set():
                self._batch_load_process = proc
            else:
                torrent._terminate_process(proc)

        def worker():
            try:
                if is_archive:
                    loaded = archive.fetch_item(item.magnet, on_status=on_status)
                    item.archive_files = loaded.archive_files
                    item.file_count = loaded.file_count
                    files = list(loaded.archive_files)
                else:
                    files = torrent.list_video_files(
                        item.magnet,
                        torrent_url=item.torrent_url,
                        on_status=on_status,
                        cancel_event=cancel_event,
                        process_callback=on_process,
                    )
                error = None
            except Exception as exc:
                files, error = [], exc
            finally:
                if getattr(self, '_batch_load_cancel_event', None) is cancel_event:
                    self._batch_load_process = None
            GLib.idle_add(self.finish_batch_episodes, files, error, item, request_id)

        threading.Thread(target=worker, daemon=True).start()

    def finish_batch_episodes(
        self: AnimeAppProtocol,
        files: list[BatchFile],
        error: Exception | None,
        item: BatchItem,
        request_id: int | None = None,
    ):
        if request_id is not None and request_id != getattr(self, 'batch_load_request', request_id):
            return False
        self._stop_batch_loading_timers()
        if error:
            if hasattr(self, 'batch_loading_icon_stack'):
                self.batch_loading_heading.set_text(item.title or tr('Episódios do batch'))
                self.batch_loading_icon_stack.set_visible_child_name('error')
                self.batch_loading_progress.set_visible(False)
                self.batch_loading_title.set_text(tr('Não foi possível carregar o batch'))
                self.batch_loading_status.set_text(tr(str(error)))
                self.batch_loading_elapsed.set_text(
                    tr('Verifique sua conexão ou tente outro batch.')
                )
                self.batch_loading_retry_button.set_visible(True)
                self.batch_loading_cancel_button.set_label(tr('Voltar aos batches'))
                self.batch_view.set_visible_child_name('loading')
            self.show_notice(str(error))
            return False
        self.selected_batch = item
        self.batch_episode_heading.set_text(item.title or tr('Episódios do batch'))
        batch_desc_btn = getattr(self, 'batch_description_button', None)
        if batch_desc_btn is not None:
            batch_desc_btn.set_visible(bool(nyaa.parse_view_url(item.torrent_url)))
        self.clear_list(self.batch_episode_list)
        self.batch_episode_rows = []
        self.batch_watched_badges = {}
        self.batch_episode_cover_widgets = {}
        self.batch_episode_resume_bars = {}
        self.batch_download_buttons = {}
        self.batch_episode_meta = {}
        self.batch_episode_arcs = {}
        self.batch_has_multiple_seasons = False
        self.batch_target_season = None
        self.batch_has_multiple_arcs = False
        self.batch_target_arc = None

        parsed_entries = []
        distinct_seasons = set()
        season_episodes: dict[int, set[int]] = {}
        arc_folders: dict[str, int] = {}
        arc_episodes: dict[str, set[int]] = {}
        for position, file in enumerate(files, start=1):
            info = torrent.parse_episode_info(file.name)
            self.batch_episode_meta[id(file)] = info
            arc_folder = self._batch_arc_folder(file.name)
            if not info.is_extra:
                if arc_folder:
                    self.batch_episode_arcs[id(file)] = arc_folder
                    arc_folders.setdefault(arc_folder, len(arc_folders))
                    if info.episode is not None:
                        arc_episodes.setdefault(arc_folder, set()).add(info.episode)
                if info.season is not None:
                    distinct_seasons.add(info.season)
                    if info.episode is not None:
                        season_episodes.setdefault(info.season, set()).add(info.episode)
            number = info.episode if info.episode is not None else position
            arc_rank = arc_folders.get(arc_folder, 0) if info.season is None and not info.is_extra else 0
            sort_key = (
                2 if info.is_extra else (0 if info.season is not None else 1),
                info.season if info.season is not None else arc_rank,
                0 if info.episode is not None else 1,
                info.episode if info.episode is not None else position,
                position,
            )
            parsed_entries.append((sort_key, number, file.name.lower(), file))
        parsed_entries.sort(key=lambda entry: entry[0])
        seasons_overlap = self._groups_overlap(season_episodes)
        self.batch_has_multiple_seasons = len(distinct_seasons) > 1 and seasons_overlap
        self.batch_target_season = (
            self._resolve_batch_target_season(distinct_seasons)
            if self.batch_has_multiple_seasons
            else None
        )
        if not self.batch_has_multiple_seasons and len(arc_episodes) > 1 and self._groups_overlap(arc_episodes):
            self.batch_has_multiple_arcs = True
            self.batch_target_arc = self._resolve_batch_target_arc(list(arc_folders))
        self.batch_episode_files = [
            (number, lower_name, file)
            for _sort_key, number, lower_name, file in parsed_entries
        ]
        self.batch_episode_filter_query = ''
        self.batch_filtered_files = list(self.batch_episode_files)
        self.batch_files_rendered = 0
        vadj = self.batch_episode_scroll.get_vadjustment()
        if vadj is not None:
            vadj.set_value(0)
        self.load_more_batch_episodes()
        self.batch_episode_count.set_text(tr(f'{len(files)} episódios'))
        if self.batch_episode_search.get_text():
            self.batch_episode_search.set_text('')
        self.batch_view.set_visible_child_name('episodes')
        self.refresh_watched_episodes()
        self.show_notice(tr(f'{len(files)} episódios encontrados dentro do batch.'))
        return False

    def filter_batch_episodes(self: AnimeAppProtocol, *_args):
        query = self.batch_episode_search.get_text().strip().lower()
        if not query and not getattr(self, 'batch_episode_filter_query', '') and self.batch_episode_rows:
            return
        self.batch_episode_filter_query = query
        source_files = getattr(self, 'batch_episode_files', [])
        self.batch_filtered_files = [record for record in source_files
                                     if not query or query in str(record[0]) or
                                     f'{record[0]:02d}' in query or query in record[1]]
        self.clear_list(self.batch_episode_list)
        vadj = self.batch_episode_scroll.get_vadjustment()
        if vadj is not None:
            vadj.set_value(0)
        self.batch_episode_rows = []
        self.batch_watched_badges = {}
        self.batch_episode_cover_widgets = {}
        self.batch_episode_resume_bars = {}
        self.batch_download_buttons = {}
        self.batch_files_rendered = 0
        self.batch_episode_count.set_text(tr(f'{len(self.batch_filtered_files)} episódios'))
        self.load_more_batch_episodes()

    # Batch files, multi-season/arc disambiguation & rows
    @staticmethod
    def _batch_arc_folder(filename: str) -> str:
        parts = [part for part in filename.replace('\\', '/').split('/') if part]
        return parts[1] if len(parts) >= 3 else (parts[0] if len(parts) == 2 else '')

    @staticmethod
    def _groups_overlap(group_episodes: dict[Any, set[int]]) -> bool:
        seen: set[int] = set()
        for _key, eps in group_episodes.items():
            if seen & eps:
                return True
            seen.update(eps)
        return False

    @staticmethod
    def _normalize_title_tokens(text: str) -> str:
        return re.sub(r'[^a-z0-9]+', ' ', (text or '').lower()).strip()

    def _resolve_batch_target_arc(self: AnimeAppProtocol, folders: list[str]) -> str | None:
        titles = (self.current_anime or {}).get('title') or {}
        norm_titles = [
            self._normalize_title_tokens(titles.get(key, ''))
            for key in ('english', 'romaji', 'native')
            if titles.get(key)
        ]
        norm_titles = [t for t in norm_titles if t]
        if not norm_titles:
            return None
        best_folder = None
        best_score = (0, 0)
        for folder in folders:
            norm_folder = self._normalize_title_tokens(folder)
            if not norm_folder:
                continue
            for title in norm_titles:
                if norm_folder == title:
                    return folder
                if norm_folder in title or title in norm_folder:
                    score = (2, min(len(norm_folder), len(title)))
                    if score > best_score:
                        best_score = score
                        best_folder = folder
                else:
                    folder_words = set(norm_folder.split())
                    title_words = set(title.split())
                    overlap = len(folder_words & title_words)
                    if overlap >= 2:
                        score = (1, overlap)
                        if score > best_score:
                            best_score = score
                            best_folder = folder
        return best_folder

    def _resolve_batch_target_season(self: AnimeAppProtocol, distinct_seasons: set[int]) -> int | None:
        titles = (self.current_anime or {}).get('title') or {}
        anime_titles = [
            titles.get(key, '') for key in ('english', 'romaji', 'native') if titles.get(key)
        ]
        for title in anime_titles:
            season = nyaa.season_number_from_title(title)
            if season is not None:
                return season if season in distinct_seasons else None
        sequel_marker = re.compile(
            r'\b(?:final\s+season|part\s+\d+|cour\s+\d+|2nd|3rd|4th|5th|II|III|IV|V|movie|ova|special)\b',
            re.IGNORECASE,
        )
        if not any(sequel_marker.search(title) for title in anime_titles) and 1 in distinct_seasons:
            return 1
        return None

    def _batch_file_info(self: AnimeAppProtocol, file: BatchFile) -> torrent.EpisodeInfo:
        meta = getattr(self, 'batch_episode_meta', None)
        if meta is not None and id(file) in meta:
            return meta[id(file)]
        return torrent.parse_episode_info(file.name)

    def _batch_file_tracks_progress(self: AnimeAppProtocol, file: BatchFile) -> bool:
        # Only track progress when the file unambiguously matches this season/arc.
        info = self._batch_file_info(file)
        if info.is_extra or info.episode is None:
            return False
        if getattr(self, 'batch_has_multiple_seasons', False):
            return info.season == getattr(self, 'batch_target_season', None)
        if getattr(self, 'batch_has_multiple_arcs', False):
            arc = getattr(self, 'batch_episode_arcs', {}).get(id(file))
            return arc == getattr(self, 'batch_target_arc', None)
        return True

    def _batch_episode_row_title(self: AnimeAppProtocol, number: int, file: BatchFile) -> str:
        info = self._batch_file_info(file)
        if info.is_extra:
            if info.episode is not None:
                return tr(f'Extra · Episódio {info.episode:02d}')
            return Path(file.name).stem
        if getattr(self, 'batch_has_multiple_seasons', False) and info.season is not None:
            if self._batch_file_tracks_progress(file):
                title = self.current_episode_titles.get(number)
                if title:
                    return f'S{info.season} · {number}. {title}'
            return tr(f'Temporada {info.season} · Episódio {number:02d}')
        if getattr(self, 'batch_has_multiple_arcs', False):
            arc = getattr(self, 'batch_episode_arcs', {}).get(id(file))
            if arc:
                if self._batch_file_tracks_progress(file):
                    title = self.current_episode_titles.get(number)
                    if title:
                        return f'{arc} · {number}. {title}'
                return f'{arc} · ' + tr(f'Episódio {number:02d}')
        title = self.current_episode_titles.get(number)
        return f'{number}. {title}' if title else tr(f'Episódio {number:02d}')

    def _batch_episode_resume_info(self: AnimeAppProtocol, number: int, file: BatchFile) -> dict[str, Any] | None:
        if not settings.resume_playback():
            return None
        tracks_progress = self._batch_file_tracks_progress(file)
        anime_id = (self.current_anime or {}).get('id') if tracks_progress else None
        batch = getattr(self, 'selected_batch', None)
        return watch_progress.get_resume_position(
            anime_id=anime_id,
            episode_number=number if tracks_progress else None,
            magnet=item_get(batch, 'magnet'),
            file_index=file.index,
            stream_url=file.url,
        )

    def _batch_episode_resume_fraction(self: AnimeAppProtocol, number: int, file: BatchFile) -> float:
        return self.resume_progress_fraction(self._batch_episode_resume_info(number, file))

    def _batch_episode_row_subtitle(self: AnimeAppProtocol, number: int, file: BatchFile) -> str:
        airdate = ''
        tracks_progress = self._batch_file_tracks_progress(file)
        if tracks_progress:
            airdate = self.format_episode_airdate(
                getattr(self, 'current_episode_dates', {}).get(number, ''),
            )
        resume_text = ''
        resume_info = self._batch_episode_resume_info(number, file)
        if resume_info and hasattr(self, '_format_resume_badge'):
            resume_text = self._format_resume_badge(resume_info)
        basename = Path(file.name).name
        if airdate:
            parts = [part for part in (resume_text, airdate, file.size, basename) if part]
            return '  ·  '.join(parts)
        parts = [part for part in (resume_text, file.name, file.size) if part]
        return '  ·  '.join(parts)

    def load_more_batch_episodes(self: AnimeAppProtocol):
        start = getattr(self, 'batch_files_rendered', 0)
        end = min(start + BATCH_FILE_RENDER_BATCH_SIZE, len(self.batch_filtered_files))
        watched = getattr(self, 'watched_episodes', set())
        multi_season = getattr(self, 'batch_has_multiple_seasons', False)
        for number, filename, file in self.batch_filtered_files[start:end]:
            info = self._batch_file_info(file)
            tracks_progress = self._batch_file_tracks_progress(file)
            builder = load_ui('batch_episode_row')
            row = builder.get_object('row')
            row._batch_file = file  # type: ignore[attr-defined]
            row.set_title(self._batch_episode_row_title(number, file))
            row.set_subtitle(self._batch_episode_row_subtitle(number, file))
            row.set_tooltip_text(file.name)
            number_badge = builder.get_object('number_badge')
            if info.is_extra:
                badge_label = f'EX{info.episode:02d}' if info.episode is not None else 'EX'
                number_badge.set_size_request(48, -1)
            elif multi_season and info.season is not None:
                badge_label = f'S{info.season}·{number:02d}'
                number_badge.set_size_request(52, -1)
            else:
                badge_label = f'{number:02d}'
            number_badge.set_label(badge_label)
            cover_frame = builder.get_object('cover_frame')
            cover_picture = builder.get_object('cover_picture')
            cover_watched_badge = builder.get_object('cover_watched_badge')
            cover_watched_bar = builder.get_object('cover_watched_bar')
            cover_resume_bar = builder.get_object('cover_resume_bar')
            watched_badge = builder.get_object('watched_badge')
            if not hasattr(self, 'batch_episode_cover_widgets'):
                self.batch_episode_cover_widgets = {}
            if not hasattr(self, 'batch_episode_resume_bars'):
                self.batch_episode_resume_bars = {}
            if tracks_progress:
                self.batch_episode_cover_widgets[id(row)] = (
                    cover_frame, cover_picture, number_badge, cover_watched_badge, cover_watched_bar, watched_badge,
                )
                if cover_resume_bar is not None:
                    self.batch_episode_resume_bars[id(row)] = cover_resume_bar
                self._load_episode_cover(
                    cover_frame, cover_picture, number,
                    number_badge=number_badge,
                    cover_watched_badge=cover_watched_badge,
                    cover_watched_bar=cover_watched_bar,
                    cover_resume_bar=cover_resume_bar,
                    suffix_watched_badge=watched_badge,
                    is_watched=number in watched,
                    resume_fraction=self._batch_episode_resume_fraction(number, file),
                )
                self.batch_watched_badges.setdefault(number, []).append(watched_badge)
                self.add_episode_context_menu(
                    row,
                    number,
                    lambda selected=file: self.batch_episodes_above(selected),
                    file=file,
                )
            else:
                cover_frame.set_visible(False)
                watched_badge.set_visible(False)
            options_button = builder.get_object('options_button')
            options_button.connect('clicked', lambda *_args, selected=file: self.open_batch_episode_options(selected))
            download_button = builder.get_object('download_button')
            download_button.connect('clicked', lambda *_args, selected=file: self.trigger_batch_episode_download(selected))
            if not hasattr(self, 'batch_download_buttons'):
                self.batch_download_buttons = {}
            self.batch_download_buttons[id(row)] = download_button
            selected_batch = getattr(self, 'selected_batch', None)
            if selected_batch is not None:
                self._sync_download_button_widget(
                    download_button,
                    selected_batch,
                    file_index=file.index,
                    file_name=file.name,
                    stream_url=file.url,
                )
            play_button = builder.get_object('play_button')
            play_button.set_tooltip_text(tr(f'Assistir episódio {number:02d}'))
            play_button.connect('clicked', lambda *_args, selected=file: self.play_batch_episode(selected))
            row.connect('activated', lambda *_args, selected=file: self.play_batch_episode(selected))
            self.batch_episode_list.append(row)
            self.batch_episode_rows.append((number, filename, row, file))
        self.batch_files_rendered = end
        return False

    def batch_episodes_above(self: AnimeAppProtocol, selected):
        numbers = []
        for number, _filename, file in self.batch_episode_files:
            if file is selected:
                break
            if self._batch_file_tracks_progress(file):
                numbers.append(number)
        return numbers

    def _batch_file_action_kwargs(self: AnimeAppProtocol, file: BatchFile) -> dict[str, Any]:
        info = self._batch_file_info(file)
        tracks_progress = self._batch_file_tracks_progress(file)
        return {
            'file_index': file.index,
            'file_name': file.name,
            'episode_number': info.episode if tracks_progress else None,
            'stream_url': file.url,
            'track_progress': tracks_progress,
        }

    def open_batch_episode_options(self: AnimeAppProtocol, file: BatchFile) -> None:
        batch = getattr(self, 'selected_batch', None)
        if batch is not None:
            self.open_episode_options(batch, **self._batch_file_action_kwargs(file))

    def trigger_batch_episode_download(self: AnimeAppProtocol, file: BatchFile) -> None:
        batch = getattr(self, 'selected_batch', None)
        if batch is not None:
            self.trigger_row_download(batch, **self._batch_file_action_kwargs(file))

    def play_batch_episode(self: AnimeAppProtocol, file: BatchFile) -> None:
        batch = getattr(self, 'selected_batch', None)
        if batch is not None:
            self.play_item(batch, **self._batch_file_action_kwargs(file))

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

    @staticmethod
    def _make_mpv_ipc_socket_path() -> str:
        return mpv_ipc.make_ipc_socket_path()

    @staticmethod
    def _is_mpv_playback_started_msg(msg: dict[str, Any]) -> bool:
        return mpv_ipc.is_playback_started_msg(msg)

    @staticmethod
    def _extract_mpv_buffering_pct(msg: dict[str, Any]) -> int | None:
        return mpv_ipc.extract_buffering_pct(msg)

    def _complete_episode_watch(
        self: AnimeAppProtocol,
        item: BatchItem | dict[str, Any],
        anime: dict[str, Any] | None,
        anime_id: Any,
        episode_number: int | None,
    ) -> bool:
        try:
            if mal_sync.change(anime_id, [episode_number], True):
                self.queue_mal_sync(anime or {'id': anime_id}, push_through=episode_number)
        except Exception as exc:
            self.show_notice(tr(f'A reprodução iniciou, mas não foi possível salvar o progresso: {exc}'))
        if anime_id and (self.current_anime or {}).get('id') == anime_id:
            self.refresh_watched_episodes()
        credentials = settings.lastfm_credentials()
        if (credentials['enabled'] and credentials['session_key']
                and lastfm_progress.claim(anime_id, episode_number)):
            anime_title = (anime or {}).get('display_title') or item_get(item, 'title', 'Anime')
            threading.Thread(
                target=self.scrobble_episode_themes,
                args=(anime_id, episode_number, anime_title, credentials, int(time.time())),
                daemon=True,
            ).start()
        return False

    def _refresh_playback_progress_ui(self: AnimeAppProtocol) -> bool:
        if getattr(self, 'current_anime', None):
            self.refresh_watched_episodes()
        if hasattr(self, 'stack') and self.stack.get_visible_child_name() == 'history':
            self.refresh_history_page()
        return False

    # Watch progress tracking
    @staticmethod
    def _effective_progress_percent(pos: float, dur: float, pct: float) -> float:
        if pct > 0.0:
            return min(100.0, max(0.0, pct))
        if dur > 0.0 and pos <= dur + 1.0:
            return min(100.0, max(0.0, pos / dur * 100.0))
        return 0.0

    def _handle_playback_progress_sample(
        self: AnimeAppProtocol,
        progress_context: dict[str, Any] | None,
        progress_state: dict[str, Any],
        *,
        final: bool = False,
    ) -> None:
        if not progress_context:
            return
        pos = float(progress_state.get('position') or 0.0)
        dur = float(progress_state.get('duration') or 0.0)
        pct = float(progress_state.get('percent') or 0.0)
        effective_pct = self._effective_progress_percent(pos, dur, pct)
        now = time.monotonic()

        # Require 2s above threshold (or EOF) so brief seeks don't mark watched.
        if (progress_context.get('track_progress')
                and not progress_state.get('watched_committed')):
            threshold = int(progress_context.get('threshold') or 0)
            if threshold > 0 and dur > 0.0 and effective_pct >= threshold:
                if final or progress_state.get('eof'):
                    progress_state['watched_committed'] = True
                    GLib.idle_add(
                        self._complete_episode_watch,
                        progress_context['item'],
                        progress_context['anime'],
                        progress_context['anime_id'],
                        progress_context['episode_number'],
                    )
                else:
                    since = progress_state.get('threshold_since')
                    if since is None:
                        progress_state['threshold_since'] = now
                    elif (now - float(since)) >= 2.0:
                        progress_state['watched_committed'] = True
                        GLib.idle_add(
                            self._complete_episode_watch,
                            progress_context['item'],
                            progress_context['anime'],
                            progress_context['anime_id'],
                            progress_context['episode_number'],
                        )
            else:
                progress_state['threshold_since'] = None
        if not final and (now - float(progress_state.get('last_saved_at') or 0.0)) < 3.0:
            return

        item = progress_context['item']
        anime_id = progress_context['anime_id'] if progress_context.get('track_progress') else None
        episode_number = progress_context['episode_number'] if progress_context.get('track_progress') else None
        file_index = progress_context.get('file_index')
        direct_url = progress_context.get('direct_url')

        if progress_state.get('eof') or (pos >= watch_progress.MIN_RESUME_SECONDS and watch_progress.is_near_end(pos, dur, effective_pct)):
            progress_state['last_saved_at'] = now
            watch_progress.clear_resume_position(
                anime_id=anime_id,
                episode_number=episode_number,
                magnet=item_get(item, 'magnet'),
                file_index=file_index,
                stream_url=direct_url,
            )
            try:
                history.update_position(item, file_index=file_index, stream_url=direct_url, position=None)
            except (OSError, ValueError):
                pass
        elif pos >= watch_progress.MIN_RESUME_SECONDS:
            progress_state['last_saved_at'] = now
            watch_progress.save_resume_position(
                pos,
                dur,
                effective_pct,
                anime_id=anime_id,
                episode_number=episode_number,
                magnet=item_get(item, 'magnet'),
                file_index=file_index,
                stream_url=direct_url,
            )
            try:
                history.update_position(
                    item,
                    file_index=file_index,
                    stream_url=direct_url,
                    position=pos,
                    duration=dur,
                )
            except (OSError, ValueError):
                pass

        if final:
            GLib.idle_add(self._refresh_playback_progress_ui)

    # mpv playback launch & IPC monitor
    def _watch_direct_mpv_ipc(
        self: AnimeAppProtocol,
        ipc_socket_path: str,
        done_event: threading.Event,
        session_id: int | None,
        progress_context: dict[str, Any] | None = None,
        progress_state: dict[str, Any] | None = None,
        overlay_sub_file: str | None = None,
    ) -> None:
        started_at = time.monotonic()
        sock: socket.socket | None = None
        last_status_at = 0.0
        last_pct: int | None = None
        playing_emitted = False
        overlay_resolved = not bool(overlay_sub_file)
        overlay_queried = False
        if progress_state is None:
            progress_state = {'position': 0.0, 'duration': 0.0, 'percent': 0.0, 'watched_committed': False, 'last_saved_at': 0.0, 'eof': False}

        def emit_status(text: str, is_playing: bool = False) -> None:
            if hasattr(self, '_update_playback_session'):
                self._update_playback_session(
                    session_id,
                    phase='playing' if is_playing else 'loading',
                    status_text=text,
                )
            if hasattr(self, 'update_playback_status'):
                GLib.idle_add(self.update_playback_status, text, is_playing, session_id)

        def is_cancelled_or_stale() -> bool:
            return session_id in getattr(self, 'cancelled_playback_sessions', ())

        def maybe_query_overlay_tracks() -> None:
            nonlocal overlay_queried
            if overlay_resolved or overlay_queried or sock is None:
                return
            overlay_queried = True
            try:
                sock.sendall(b'{"command":["get_property","track-list"],"request_id":901}\n')
            except OSError:
                pass

        def mark_playing() -> None:
            nonlocal playing_emitted
            if playing_emitted:
                return
            playing_emitted = True
            if getattr(self, '_loading_direct_url', None):
                self._loading_direct_url = None
            emit_status(tr('Reproduzindo no mpv'), True)
            maybe_query_overlay_tracks()

        try:
            attempt = 0
            while not done_event.is_set() and not is_cancelled_or_stale():
                try:
                    sock = mpv_ipc.connect_ipc(ipc_socket_path)
                    break
                except OSError:
                    elapsed = int(time.monotonic() - started_at)
                    if elapsed >= 2 and (time.monotonic() - last_status_at) >= 1.0:
                        last_status_at = time.monotonic()
                        emit_status(tr(f'Conectando e carregando vídeo… ({elapsed}s)'))
                    attempt += 1
                    done_event.wait(0.05 if attempt < 40 else 0.2)

            if sock is None or done_event.is_set() or is_cancelled_or_stale():
                return

            emit_status(tr('Carregando stream no mpv…'))
            last_status_at = time.monotonic()
            init_cmds = (
                '{"command":["observe_property",1,"time-pos"]}\n'
                '{"command":["observe_property",2,"playback-time"]}\n'
                '{"command":["observe_property",3,"paused-for-cache"]}\n'
                '{"command":["observe_property",4,"cache-buffering-state"]}\n'
                '{"command":["observe_property",5,"duration"]}\n'
                '{"command":["observe_property",6,"percent-pos"]}\n'
                '{"command":["observe_property",7,"eof-reached"]}\n'
                '{"command":["get_property","time-pos"],"request_id":1}\n'
                '{"command":["get_property","playback-time"],"request_id":2}\n'
                '{"command":["get_property","cache-buffering-state"],"request_id":4}\n'
                '{"command":["get_property","duration"],"request_id":5}\n'
                '{"command":["get_property","percent-pos"],"request_id":6}\n'
            ).encode('utf-8')
            startup_poll_cmds = (
                '{"command":["get_property","time-pos"],"request_id":1}\n'
                '{"command":["get_property","playback-time"],"request_id":2}\n'
                '{"command":["get_property","cache-buffering-state"],"request_id":4}\n'
            ).encode('utf-8')
            playback_poll_cmds = (
                '{"command":["get_property","time-pos"],"request_id":1}\n'
                '{"command":["get_property","duration"],"request_id":5}\n'
                '{"command":["get_property","percent-pos"],"request_id":6}\n'
            ).encode('utf-8')

            sock.settimeout(0.25)
            sock.sendall(init_cmds)
            buf = ''
            last_poll_at = time.monotonic()
            while not done_event.is_set() and (playing_emitted or not is_cancelled_or_stale()):
                try:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    buf += chunk.decode('utf-8', errors='replace')
                    while '\n' in buf:
                        raw_line, buf = buf.split('\n', 1)
                        line = raw_line.strip()
                        if not line:
                            continue
                        try:
                            msg = json.loads(line)
                        except ValueError:
                            if not playing_emitted and '"playback-restart"' in line:
                                mark_playing()
                                sock.settimeout(1.0)
                            continue
                        if not isinstance(msg, dict):
                            continue
                        if not overlay_resolved and msg.get('request_id') == 901 and msg.get('error') == 'success':
                            track_list = msg.get('data')
                            if isinstance(track_list, list) and track_list and overlay_sub_file:
                                pair = mpv_ipc.pick_ipc_overlay_tracks(track_list, overlay_sub_file)
                                overlay_resolved = True
                                if pair is not None:
                                    emb_id, ext_id = pair
                                    cmds = (
                                        json.dumps({'command': ['set_property', 'sid', emb_id]}) + '\n'
                                        + json.dumps({'command': ['set_property', 'secondary-sid', ext_id]}) + '\n'
                                        + json.dumps({'command': ['set_property', 'secondary-sub-pos', 100]}) + '\n'
                                        + json.dumps({'command': ['set_property', 'secondary-sub-ass-override', 'no']}) + '\n'
                                    ).encode('utf-8')
                                    try:
                                        sock.sendall(cmds)
                                    except OSError:
                                        pass
                        if not playing_emitted and self._is_mpv_playback_started_msg(msg):
                            mark_playing()
                            sock.settimeout(1.0)
                        if not playing_emitted:
                            pct = self._extract_mpv_buffering_pct(msg)
                            if pct is not None:
                                last_pct = pct
                            continue
                        if mpv_ipc.is_eof_reached_msg(msg):
                            progress_state['eof'] = True
                            self._handle_playback_progress_sample(progress_context, progress_state)
                        update = mpv_ipc.extract_progress_update(msg)
                        if update is not None:
                            field, val = update
                            progress_state[field] = val
                            self._handle_playback_progress_sample(progress_context, progress_state)
                            if hasattr(self, '_update_playback_session'):
                                self._update_playback_session(
                                    session_id,
                                    position=progress_state['position'],
                                    duration=progress_state['duration'],
                                    percent=progress_state['percent'],
                                )
                except socket.timeout:
                    pass
                except OSError:
                    break

                now = time.monotonic()
                poll_interval = 2.0 if playing_emitted else 0.4
                if (now - last_poll_at) >= poll_interval:
                    last_poll_at = now
                    try:
                        sock.sendall(playback_poll_cmds if playing_emitted else startup_poll_cmds)
                    except OSError:
                        break
                if not playing_emitted and (now - last_status_at) >= 0.7:
                    last_status_at = now
                    elapsed = int(now - started_at)
                    if last_pct is not None:
                        emit_status(tr(f'Carregando vídeo no mpv… ({last_pct}%)'))
                    elif elapsed >= 2:
                        emit_status(tr(f'Conectando e carregando vídeo… ({elapsed}s)'))
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
            try:
                os.unlink(ipc_socket_path)
            except OSError:
                pass

    def play_item(self: AnimeAppProtocol, item, use_current_anime=True, file_index=None, file_name=None,
                  episode_number=None, stream_url=None, track_progress=True, subtitle_sid=None,
                  subtitle_file=None, use_local=True):
        direct_url = stream_url or item_get(item, 'stream_url')
        explicit_local_raw = item_get(item, 'file_path') if use_local else None
        explicit_local = Path(explicit_local_raw).expanduser() if explicit_local_raw else None
        local_path = (
            explicit_local
            if (explicit_local is not None and explicit_local.is_file())
            else (
                self.find_downloaded_episode(
                    item, file_index=file_index, file_name=file_name, stream_url=direct_url,
                )
                if use_local and hasattr(self, 'find_downloaded_episode')
                else None
            )
        )
        resolved_sub_file = subtitle_file
        magnet = item_get(item, 'magnet')
        custom_record: tuple[Path, dict[str, Any]] | None = downloader.find_custom_subtitle_record(
            magnet=magnet,
            file_index=file_index,
            file_name=file_name,
            stream_url=direct_url,
        )
        if resolved_sub_file is None:
            if hasattr(self, 'find_custom_subtitle_file'):
                resolved_sub_file = self.find_custom_subtitle_file(
                    item, file_index=file_index, file_name=file_name, stream_url=direct_url,
                )
            if resolved_sub_file is None and custom_record is not None:
                resolved_sub_file = custom_record[0]
        sub_file_arg = str(resolved_sub_file) if resolved_sub_file and Path(resolved_sub_file).is_file() else None
        is_overlay_sub = bool(sub_file_arg and downloader.is_segment_custom_subtitle(sub_file_arg))
        effective_sid = subtitle_sid
        if is_overlay_sub and effective_sid is None:
            if custom_record and custom_record[1].get('subtitle_sid') is not None:
                try:
                    effective_sid = int(custom_record[1]['subtitle_sid'])
                except (TypeError, ValueError):
                    effective_sid = None
            if effective_sid is None and local_path is not None:
                try:
                    probe_data = media_probe.probe_media(local_path, timeout=10)
                    effective_sid = media_probe.pick_default_subtitle_sid(probe_data.get('subtitle_tracks'))
                except Exception:
                    effective_sid = None
        overlay_sub_for_ipc = sub_file_arg if (is_overlay_sub and effective_sid is None) else None
        direct_target = str(local_path) if local_path is not None else direct_url
        if direct_target and getattr(self, '_loading_direct_url', None) == direct_target:
            active_proc = getattr(self, 'playback_process', None)
            poll_fn = getattr(active_proc, 'poll', None)
            if callable(poll_fn) and poll_fn() is None:
                self.show_notice('Este episódio já está carregando no mpv…')
                return
        mpv = shutil.which('mpv')
        if not mpv:
            self.show_notice('Instale o mpv para reproduzir torrents.')
            return
        streamer = None
        if not direct_target:
            if magnet:
                torrent.release_torrent_stream(magnet, file_index)
            streamer = torrent.find_streamer_executable()
            if not streamer:
                self.show_notice('Componente de streaming (anime-stream) não foi encontrado. Reinstale o aplicativo.')
                return
        if track_progress:
            if episode_number is None:
                episode_number = item_get(item, 'episode_number')
            if episode_number is None and file_name:
                episode_number = torrent.episode_number(file_name)
            if episode_number is None and use_current_anime:
                episode_number = getattr(self, 'active_episode', None)
        else:
            episode_number = None
        anime = self.current_anime if use_current_anime else None
        anime_id = (anime or {}).get('id') or item_get(item, 'anilist_id')

        start_seconds = 0.0
        if settings.resume_playback():
            resume_info = watch_progress.get_resume_position(
                anime_id=anime_id if track_progress else None,
                episode_number=episode_number if track_progress else None,
                magnet=magnet,
                file_index=file_index,
                stream_url=direct_url,
            )
            if resume_info:
                start_seconds = round(float(resume_info['position']), 1)

        playback_directory = None
        ipc_socket_path = None
        try:
            child_environment = self._child_environment()
            ipc_socket_path = self._make_mpv_ipc_socket_path()
            if direct_target:
                command = [
                    mpv,
                    '--quiet',
                    '--msg-level=all=error',
                    '--no-ytdl',
                    '--loop=no',
                    # Omit --ontop on Windows so Alt+Tab actually brings other windows in front of mpv.
                    *(['--ontop'] if sys.platform != 'win32' else []),
                ]
                if local_path is None:
                    command.extend([
                        '--user-agent=AnimeNyaa/1.0 (desktop app)',
                        '--stream-lavf-o=reconnect=1,reconnect_streamed=1,reconnect_delay_max=5',
                    ])
                command.append(f'--input-ipc-server={ipc_socket_path}')
                if start_seconds > 0:
                    command.append(f'--start={start_seconds}')
                if sub_file_arg and is_overlay_sub:
                    if effective_sid is not None and int(effective_sid) > 0:
                        command.extend([
                            f'--sid={int(effective_sid)}',
                            f'--sub-file={sub_file_arg}',
                            '--secondary-sid=auto',
                            '--secondary-sub-pos=100',
                            '--secondary-sub-ass-override=no',
                        ])
                    else:
                        command.extend([
                            f'--sub-file={sub_file_arg}',
                            '--secondary-sub-pos=100',
                            '--secondary-sub-ass-override=no',
                        ])
                elif sub_file_arg:
                    command.append(f'--sub-file={sub_file_arg}')
                    if subtitle_sid is not None and int(subtitle_sid) > 0:
                        command.extend([
                            f'--secondary-sid={int(subtitle_sid)}',
                            '--secondary-sub-pos=100',
                            '--secondary-sub-ass-override=no',
                        ])
                elif subtitle_sid is not None and int(subtitle_sid) > 0:
                    command.append(f'--sid={int(subtitle_sid)}')
                command.append(direct_target)
            else:
                if ipc_socket_path:
                    child_environment['ANIME_NYAA_IPC_SOCKET'] = ipc_socket_path
                if start_seconds > 0:
                    child_environment['ANIME_NYAA_START_SECONDS'] = str(start_seconds)
                if sub_file_arg and is_overlay_sub:
                    child_environment['ANIME_NYAA_SUBTITLE_FILE'] = sub_file_arg
                    child_environment['ANIME_NYAA_SECONDARY_SUB_POS'] = '100'
                    child_environment['ANIME_NYAA_SECONDARY_ASS_OVERRIDE'] = 'no'
                    if effective_sid is not None and int(effective_sid) > 0:
                        child_environment['ANIME_NYAA_SUBTITLE_SID'] = str(int(effective_sid))
                        child_environment['ANIME_NYAA_SECONDARY_SID'] = 'auto'
                    else:
                        child_environment['ANIME_NYAA_OVERLAY_MODE'] = '1'
                elif sub_file_arg:
                    child_environment['ANIME_NYAA_SUBTITLE_FILE'] = sub_file_arg
                    if subtitle_sid is not None and int(subtitle_sid) > 0:
                        child_environment['ANIME_NYAA_SECONDARY_SID'] = str(int(subtitle_sid))
                        child_environment['ANIME_NYAA_SECONDARY_ASS_OVERRIDE'] = 'no'
                elif subtitle_sid is not None and int(subtitle_sid) > 0:
                    child_environment['ANIME_NYAA_SUBTITLE_SID'] = str(int(subtitle_sid))
                temporary_directory = settings.temporary_directory()
                temporary_directory.mkdir(parents=True, exist_ok=True)
                playback_directory = Path(tempfile.mkdtemp(prefix='anime-nyaa-', dir=temporary_directory))
                ACTIVE_PLAYBACK_DIRECTORIES.add(playback_directory)
                assert streamer is not None
                command = [
                    streamer, 'stream', magnet or '',
                    str(file_index) if file_index is not None else '-1',
                    str(playback_directory), mpv,
                ]
            process = subprocess.Popen(
                command, cwd=str(Path.home()), stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                env=child_environment,
                **mpv_ipc.popen_detached_kwargs(),
            )
            if playback_directory is not None:
                try:
                    (playback_directory / 'session.pid').write_text(str(process.pid), encoding='ascii')
                except OSError:
                    pass
        except (OSError, KeyError, ValueError) as exc:
            if ipc_socket_path is not None:
                try:
                    os.unlink(ipc_socket_path)
                except OSError:
                    pass
            if playback_directory is not None:
                ACTIVE_PLAYBACK_DIRECTORIES.discard(playback_directory)
                shutil.rmtree(playback_directory, ignore_errors=True)
            self.show_notice(tr(f'Não foi possível iniciar a reprodução: {exc}'))
            return
        try:
            history.record(item, anime, file_index=file_index, file_name=file_name,
                           episode_number=episode_number if track_progress else None,
                           stream_url=direct_url)
        except Exception as exc:
            self.show_notice(tr(f'A reprodução iniciou, mas não foi possível salvar no histórico: {exc}'))
        threshold = settings.watched_threshold_percent()
        watched_committed = False
        if track_progress and threshold == 0:
            self._complete_episode_watch(item, anime, anime_id, episode_number)
            watched_committed = True
        progress_context = {
            'item': item,
            'anime': anime,
            'anime_id': anime_id,
            'episode_number': episode_number,
            'file_index': file_index,
            'direct_url': direct_url,
            'track_progress': bool(track_progress),
            'threshold': threshold,
            'watched_committed': watched_committed,
        }
        session_id = getattr(self, 'playback_session_counter', 0) + 1
        self.playback_session_counter = session_id
        self.current_playback_session_id = session_id
        self._loading_direct_url = direct_target or None
        display_title = file_name or item_get(item, 'title', 'Anime')
        if start_seconds > 0:
            resume_ts = watch_progress.format_timestamp(start_seconds)
            if local_path is not None:
                initial_status = tr(f'Abrindo arquivo local no mpv (retomando em {resume_ts})…')
            elif direct_url:
                is_archive = bool(archive.parse_url(direct_url))
                initial_status = (
                    tr(f'Conectando ao Internet Archive (retomando em {resume_ts})…')
                    if is_archive
                    else tr(f'Abrindo no mpv (retomando em {resume_ts})…')
                )
            else:
                initial_status = tr(f'Conectando ao WebTorrent (retomando em {resume_ts})…')
        elif local_path is not None:
            initial_status = tr('Abrindo arquivo local no mpv…')
        elif direct_url:
            is_archive = bool(archive.parse_url(direct_url))
            initial_status = (
                tr('Conectando ao Internet Archive…') if is_archive else tr('Abrindo o reprodutor mpv…')
            )
        else:
            initial_status = tr('Conectando ao WebTorrent…')
        anime_title = None
        total_episodes = None
        cover_url = None
        episode_cover_url = None
        site_url = None
        episode_title = None
        if isinstance(anime, dict):
            title_map = anime.get('title') if isinstance(anime.get('title'), dict) else {}
            anime_title = (
                anime.get('display_title')
                or title_map.get('romaji')
                or title_map.get('english')
                or title_map.get('native')
            )
            total_episodes = anime.get('episodes')
            cover_map = anime.get('coverImage') if isinstance(anime.get('coverImage'), dict) else {}
            cover_url = cover_map.get('large') or cover_map.get('medium')
            site_url = anime.get('siteUrl')
        if use_current_anime and isinstance(episode_number, int):
            episode_title = getattr(self, 'current_episode_titles', {}).get(episode_number)
            episode_cover_url = getattr(self, 'current_episode_covers', {}).get(episode_number)
        session_entry = {
            'session_id': session_id,
            'process': process,
            'pid': process.pid,
            'ipc_socket': ipc_socket_path,
            'playback_directory': playback_directory,
            'started_at': time.time(),
            'phase': 'loading',
            'status_text': initial_status,
            'title': display_title,
            'anime_title': anime_title,
            'episode_number': episode_number,
            'total_episodes': total_episodes,
            'episode_title': episode_title,
            'anime_id': anime_id,
            'cover_url': cover_url,
            'episode_cover_url': episode_cover_url,
            'site_url': site_url,
            'file_name': file_name,
            'stream_url': direct_url,
            'magnet': magnet,
            'file_index': file_index,
            'is_local': local_path is not None,
            'direct_stream': bool(direct_target),
            'position': start_seconds,
            'duration': 0.0,
            'percent': 0.0,
        }
        if hasattr(self, '_register_playback_session'):
            self._register_playback_session(session_id, session_entry)
        else:
            self._active_mpv_ipc_socket = ipc_socket_path
            playback_info = dict(session_entry)
            playback_info.pop('process', None)
            self._active_playback_info = playback_info
        if hasattr(self, 'show_playback_status'):
            self.show_playback_status(display_title, initial_status, process, session_id=session_id)
        else:
            self.show_notice(tr(f'Abrindo no mpv: {display_title}'))
        threading.Thread(
            target=self.monitor_playback,
            args=(
                process,
                file_name or item_get(item, 'title', 'Anime'),
                playback_directory,
                session_id,
                bool(direct_target),
                ipc_socket_path,
                progress_context,
            ),
            kwargs={'overlay_sub_file': overlay_sub_for_ipc},
            daemon=True,
        ).start()
        return {
            'session_id': session_id,
            'ipc_socket': ipc_socket_path,
            'is_local': local_path is not None,
            'direct_stream': bool(direct_target),
            'phase': 'loading',
        }

    def scrobble_episode_themes(self: AnimeAppProtocol, anime_id, episode_number, anime_title, credentials, timestamp):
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

    def monitor_playback(
        self: AnimeAppProtocol,
        process,
        title,
        playback_directory=None,
        session_id=None,
        direct_stream=False,
        ipc_socket_path=None,
        progress_context: dict[str, Any] | None = None,
        *,
        overlay_sub_file: str | None = None,
    ):
        output_lines = []
        done_event = threading.Event()
        progress_state = {
            'position': 0.0,
            'duration': 0.0,
            'percent': 0.0,
            'watched_committed': bool((progress_context or {}).get('watched_committed')),
            'last_saved_at': 0.0,
            'eof': False,
        }

        def wait_target():
            try:
                if process.stdout:
                    for line in iter(process.stdout.readline, ''):
                        line_clean = line.strip()
                        if line_clean.startswith('PROGRESS:'):
                            parsed = mpv_ipc.parse_progress_line(line_clean)
                            if parsed is not None:
                                pos, dur, pct = parsed
                                progress_state['position'] = pos
                                progress_state['duration'] = dur
                                progress_state['percent'] = pct
                                self._handle_playback_progress_sample(progress_context, progress_state)
                                if hasattr(self, '_update_playback_session'):
                                    self._update_playback_session(
                                        session_id,
                                        phase='playing',
                                        position=pos,
                                        duration=dur,
                                        percent=pct,
                                    )
                            continue
                        if line_clean == 'STATUS:EOF':
                            progress_state['eof'] = True
                            self._handle_playback_progress_sample(progress_context, progress_state)
                            if hasattr(self, '_update_playback_session'):
                                self._update_playback_session(session_id, phase='finished', eof=True)
                            continue
                        if line_clean.startswith('STREAM_URL:'):
                            proxy_url = line_clean[len('STREAM_URL:'):].strip()
                            if proxy_url and hasattr(self, '_update_playback_session'):
                                self._update_playback_session(session_id, proxy_stream_url=proxy_url)
                            continue
                        output_lines.append(line)
                        if line_clean.startswith('STATUS:'):
                            status = line_clean[len('STATUS:'):].strip()
                            if status.startswith('PLAYING'):
                                msg = status[len('PLAYING'):].strip() or tr('Reproduzindo no mpv')
                                if hasattr(self, '_update_playback_session'):
                                    self._update_playback_session(session_id, phase='playing', status_text=msg)
                                if hasattr(self, 'update_playback_status'):
                                    GLib.idle_add(self.update_playback_status, msg, True, session_id)
                            else:
                                translated_status = tr(status)
                                if hasattr(self, '_update_playback_session'):
                                    self._update_playback_session(session_id, status_text=translated_status)
                                if hasattr(self, 'update_playback_status'):
                                    GLib.idle_add(self.update_playback_status, translated_status, False, session_id)
                process.wait()
            finally:
                done_event.set()

        try:
            threading.Thread(target=wait_target, daemon=True).start()
            if direct_stream and ipc_socket_path:
                self._watch_direct_mpv_ipc(
                    ipc_socket_path,
                    done_event,
                    session_id,
                    progress_context=progress_context,
                    progress_state=progress_state,
                    overlay_sub_file=overlay_sub_file,
                )
            done_event.wait()
            self._handle_playback_progress_sample(progress_context, progress_state, final=True)
            if session_id is None or session_id == getattr(self, 'current_playback_session_id', session_id):
                self._loading_direct_url = None
            if hasattr(self, '_unregister_playback_session') and session_id is not None:
                self._unregister_playback_session(session_id)
            elif session_id is None or session_id == getattr(self, 'current_playback_session_id', session_id):
                self._active_mpv_ipc_socket = None
                self._active_playback_info = None
            cancelled = session_id in getattr(self, 'cancelled_playback_sessions', ())
            if getattr(self, 'cancelled_playback_sessions', None) and session_id in self.cancelled_playback_sessions:
                self.cancelled_playback_sessions.discard(session_id)
            if process.returncode != 0:
                if not cancelled:
                    if hasattr(self, 'dismiss_playback_status'):
                        GLib.idle_add(self.dismiss_playback_status, session_id)
                    details = ''.join(output_lines).strip().splitlines()
                    fallback = (
                        tr(f'mpv encerrou com código {process.returncode}.')
                        if direct_stream
                        else tr(f'WebTorrent encerrou com código {process.returncode}.')
                    )
                    reason = '\n'.join(details[-4:])[-500:] if details else fallback
                    GLib.idle_add(self.show_notice, tr(f'Falha ao reproduzir {title}: {reason}'))
            else:
                if hasattr(self, 'update_playback_status'):
                    GLib.idle_add(self.update_playback_status, tr('Reprodução concluída'), True, session_id)
        # Clean up IPC socket and temp WebTorrent directory even if mpv exits abnormally.
        finally:
            if ipc_socket_path:
                try:
                    os.unlink(ipc_socket_path)
                except OSError:
                    pass
            if playback_directory is not None:
                ACTIVE_PLAYBACK_DIRECTORIES.discard(playback_directory)
                shutil.rmtree(playback_directory, ignore_errors=True)

    def open_page(self: AnimeAppProtocol):
        query = getattr(self, 'active_search_query', '') or self.release_query.get_text().strip()
        if not query:
            query = self.active_query or anilist.torrent_query(self.current_anime or {})
            if self.search_mode == 'batch':
                query = f'{query} batch'
        category = self._selected_category_code()
        url = 'https://nyaa.si/?' + urllib.parse.urlencode({'f': '0', 'c': category, 'q': query})
        webbrowser.open(url)
