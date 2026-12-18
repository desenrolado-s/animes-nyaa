"""Unit tests for anime detail layout persistence and tab navigation."""
import unittest
import tempfile
import socket
import threading
import time
from pathlib import Path
from unittest.mock import patch

try:
    import gi
    gi.require_version('Adw', '1')
    gi.require_version('Gtk', '4.0')
    from gi.repository import Adw, Gdk, GLib, Gtk
    HAS_GTK = bool(Gtk.init_check()) and Gdk.Display.get_default() is not None
    if HAS_GTK:
        Adw.init()
        from anime.application import AnimeApp
except (ImportError, ValueError, RuntimeError):
    HAS_GTK = False


@unittest.skipUnless(HAS_GTK, "GTK display is not available in headless offline test environment")
class DetailLayoutTests(unittest.TestCase):
    def setUp(self):
        self.app = AnimeApp(smoke=True)
        self.app.do_activate()
        self.sample_anime = {
            'id': 100,
            'title': {'romaji': 'Black Clover', 'english': 'Black Clover'},
            'episodes': 12,
            'format': 'TV',
            'seasonYear': 2017,
            'averageScore': 79,
            'genres': ['Action', 'Comedy', 'Fantasy'],
            'description': 'Asta and Yuno are orphans.',
        }
        self.app.open_anime(self.sample_anime)

    def test_anime_overview_is_persistent_in_paned_start_child(self):
        self.assertIsNotNone(self.app.anime_paned.get_start_child())
        self.assertEqual(self.app.anime_paned.get_end_child(), self.app.anime_tabs)
        self.assertEqual(self.app.anime_tabs.get_visible_child_name(), 'episodes')
        self.assertEqual(self.app.episode_tab_stack.get_visible_child_name(), 'episodes')

    def test_myanimelist_settings_start_authorization(self):
        from anime.storage import settings
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)), \
             patch('anime.ui.mal_ui.webbrowser.open', return_value=True) as browser:
            self.app.show_settings()
            self.app.mal_client_entry.set_text('client-id')
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                port = sock.getsockname()[1]
            self.app.mal_redirect_entry.set_text(f'http://localhost:{port}/callback')
            self.app.start_mal_authorization()
            self.assertIn('client_id=client-id', browser.call_args.args[0])
            self.assertEqual(settings.mal_credentials()['access_token'], '')
            self.app._stop_mal_listener()
            self.app.settings_window.close()

    def test_myanimelist_does_not_authorize_when_callback_port_is_taken(self):
        from anime.ui.i18n import tr
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)), \
             patch('anime.ui.mal_ui.webbrowser.open') as browser, socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            sock.listen()
            self.app.show_settings()
            self.app.mal_client_entry.set_text('client-id')
            self.app.mal_redirect_entry.set_text(f'http://localhost:{sock.getsockname()[1]}/callback')
            self.app.start_mal_authorization()
            browser.assert_not_called()
            self.assertEqual(self.app.mal_status.get_text(), tr('A porta de retorno está em uso. Feche o outro aplicativo ou escolha outra porta cadastrada no MyAnimeList.'))
            self.app.settings_window.close()

    def test_myanimelist_anime_status_shows_progress_and_ignores_stale_results(self):
        from anime.storage import settings
        from anime.ui.i18n import tr
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            settings.set_mal_credentials(username='alice', refresh_token='token')
            self.app._mal_status_generation = 2
            self.app._mal_sync_finished(100, 2, 'alice',
                                        {'status': 'watching', 'num_episodes_watched': 4, 'score': 8}, None)
            text = self.app.anime_mal_status.get_text()
            self.assertIn(tr('Assistindo'), text)
            self.assertIn('4', text)
            self.assertIn('8/10', text)
            self.app._mal_sync_finished(100, 1, 'alice', None, None)
            self.assertEqual(self.app.anime_mal_status.get_text(), text)
            self.app._mal_sync_finished(100, 2, 'alice', None, None)
            self.assertEqual(self.app.anime_mal_status.get_text(),
                             tr('Este anime ainda não está na sua lista do MyAnimeList.'))
            settings.set_mal_credentials(refresh_token='')
            self.app.queue_mal_sync(self.app.current_anime)
            self.assertEqual(self.app.anime_mal_status.get_text(), tr('Conecte sua conta nas configurações.'))

    def test_opening_untracked_anime_never_starts_mal_sync(self):
        from anime.storage import settings
        from anime.ui.i18n import tr
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)), \
             patch('anime.ui.mal_ui.mal_sync.sync') as sync:
            settings.set_mal_credentials(username='alice', refresh_token='token')
            self.app.queue_mal_sync(self.app.current_anime)
            sync.assert_not_called()
            self.assertEqual(self.app.anime_mal_status.get_text(), tr('Este anime não está vinculado.'))
            self.assertFalse(self.app.mal_edit_button.get_sensitive())

    def test_mal_editor_only_saves_fields_user_changed(self):
        from anime.services import mal_sync
        from anime.storage import settings
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)), \
             patch('anime.services.myanimelist.update_list_status') as update, \
             patch.object(self.app, 'queue_mal_sync'):
            settings.set_mal_credentials(username='alice', refresh_token='token')
            mal_sync.set_tracked(100, True)
            self.app._show_mal_editor(self.app.current_anime, 20,
                                      {'status': 'watching', 'num_episodes_watched': 300,
                                       'score': 7, 'is_rewatching': False}, False)
            windows = Gtk.Window.get_toplevels()
            window = next(windows.get_item(i) for i in range(windows.get_n_items())
                          if windows.get_item(i).get_transient_for() == self.app.window)
            box = window.get_child()
            widgets = []
            child = box.get_first_child()
            while child:
                widgets.append(child)
                child = child.get_next_sibling()
            spins = [child for child in widgets if isinstance(child, Gtk.SpinButton)]
            spins[0].set_value(301)
            switch = next(child.get_last_child() for child in widgets
                          if isinstance(child, Gtk.Box) and isinstance(child.get_last_child(), Gtk.Switch))
            switch.set_active(True)
            next(child for child in widgets if isinstance(child, Gtk.Button)).emit('clicked')
            deadline = time.monotonic() + 2
            while not update.called and time.monotonic() < deadline:
                GLib.MainContext.default().iteration(False)
                time.sleep(0.01)
            update.assert_called_once_with(20, {'num_watched_episodes': 301, 'is_rewatching': 'true'})
            window.close()

    def test_mal_editor_sets_start_and_finish_dates_when_marked_completed(self):
        from datetime import date
        from anime.services import mal_sync
        from anime.storage import history, settings

        today = date.today().isoformat()
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)), \
                patch('anime.services.myanimelist.update_list_status') as update, \
                patch.object(self.app, 'queue_mal_sync'):
            settings.set_mal_credentials(username='alice', refresh_token='token')
            mal_sync.set_tracked(100, True)
            history._write([{
                'title': 'Black Clover',
                'magnet': 'magnet:1',
                'watched_at': '2026-12-01T10:00:00+00:00',
                'anilist_id': 100,
            }])
            self.app._show_mal_editor(self.app.current_anime, 20,
                                      {'status': 'watching', 'num_episodes_watched': 11,
                                       'score': 0, 'is_rewatching': False}, False)
            windows = Gtk.Window.get_toplevels()
            window = next(windows.get_item(i) for i in range(windows.get_n_items())
                          if windows.get_item(i).get_transient_for() == self.app.window)
            box = window.get_child()
            widgets = []
            child = box.get_first_child()
            while child:
                widgets.append(child)
                child = child.get_next_sibling()
            dropdown = next(c for c in widgets if isinstance(c, Gtk.DropDown))
            dropdown.set_selected(1)  # completed
            save_button = next(c for c in widgets if isinstance(c, Gtk.Button))
            save_button.emit('clicked')
            deadline = time.monotonic() + 2
            while not update.called and time.monotonic() < deadline:
                GLib.MainContext.default().iteration(False)
                time.sleep(0.01)
            update.assert_called_once_with(20, {
                'status': 'completed',
                'start_date': '2026-12-01',
                'finish_date': today,
            })
            window.close()

    def test_mal_editor_preserves_existing_start_date_and_validates_dates(self):
        from datetime import date
        from anime.services import mal_sync
        from anime.storage import settings
        from anime.ui.i18n import tr

        today = date.today().isoformat()
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)), \
                patch('anime.services.myanimelist.update_list_status') as update, \
                patch.object(self.app, 'queue_mal_sync'):
            settings.set_mal_credentials(username='alice', refresh_token='token')
            mal_sync.set_tracked(100, True)
            self.app._show_mal_editor(self.app.current_anime, 20,
                                      {'status': 'watching', 'num_episodes_watched': 11,
                                       'start_date': '2026-01-10', 'score': 0, 'is_rewatching': False}, False)
            windows = Gtk.Window.get_toplevels()
            window = next(windows.get_item(i) for i in range(windows.get_n_items())
                          if windows.get_item(i).get_transient_for() == self.app.window)
            box = window.get_child()
            widgets = []
            child = box.get_first_child()
            while child:
                widgets.append(child)
                child = child.get_next_sibling()
            dropdown = next(c for c in widgets if isinstance(c, Gtk.DropDown))
            dropdown.set_selected(1)  # completed
            entries = []
            for widget in widgets:
                if isinstance(widget, Gtk.Box):
                    col = widget.get_first_child()
                    while col:
                        if isinstance(col, Gtk.Box):
                            inner = col.get_first_child()
                            while inner:
                                if isinstance(inner, Gtk.Entry):
                                    entries.append(inner)
                                inner = inner.get_next_sibling()
                        col = col.get_next_sibling()
            self.assertEqual(entries[0].get_text(), '2026-01-10')
            self.assertEqual(entries[1].get_text(), today)
            entries[1].set_text('invalid-date')
            save_button = next(c for c in widgets if isinstance(c, Gtk.Button))
            save_button.emit('clicked')
            update.assert_not_called()
            feedback = next(c for c in reversed(widgets) if isinstance(c, Gtk.Label))
            self.assertEqual(feedback.get_text(), tr('Use o formato AAAA-MM-DD para as datas.'))
            entries[1].set_text(today)
            save_button.emit('clicked')
            deadline = time.monotonic() + 2
            while not update.called and time.monotonic() < deadline:
                GLib.MainContext.default().iteration(False)
                time.sleep(0.01)
            update.assert_called_once_with(20, {
                'status': 'completed',
                'finish_date': today,
            })
            window.close()

    def test_episode_search_keeps_overview_visible(self):
        with patch.object(self.app, 'search_releases'):
            self.app.search_episode(1)
        self.assertEqual(self.app.stack.get_visible_child_name(), 'anime')
        self.assertEqual(self.app.anime_tabs.get_visible_child_name(), 'episodes')
        self.assertEqual(self.app.episode_tab_stack.get_visible_child_name(), 'results')
        self.assertIsNotNone(self.app.anime_paned.get_start_child())

    def test_episode_context_menu_updates_both_lists_with_filter(self):
        from anime.storage import watch_progress
        from anime.ui.i18n import tr
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            self.app.populate_episodes(12)
            files = [{'name': f'Show - {n:02}.mkv', 'size': '1 GB', 'index': n}
                     for n in range(1, 5)]
            self.app.finish_batch_episodes(files, None, {'title': 'Batch'})
            self.app.episode_search.set_text('04')
            self.app.filter_episodes()
            row = self.app.episode_rows[0][1]
            gesture = next(c for c in row.observe_controllers() if isinstance(c, Gtk.GestureClick) and c.get_button() == 3)
            gesture.emit('pressed', 1, 10.0, 10.0)
            child = row.get_first_child()
            while child and not isinstance(child, Gtk.Popover):
                child = child.get_next_sibling()
            self.assertIsNotNone(child)
            box = child.get_child()
            box.get_first_child().get_next_sibling().emit('clicked')
            self.assertEqual(watch_progress.watched_episodes(100), {1, 2, 3})
            self.assertTrue(self.app.batch_watched_badges[2][0].get_visible())
            self.assertFalse(self.app.episode_watched_badges[4].get_visible())
            gesture.emit('pressed', 1, 10.0, 10.0)
            child = row.get_first_child()
            while child and not isinstance(child, Gtk.Popover):
                child = child.get_next_sibling()
            child.get_child().get_first_child().emit('clicked')
            self.assertEqual(watch_progress.watched_episodes(100), {1, 2, 3, 4})
            self.assertTrue(self.app.batch_watched_badges[4][0].get_visible())
            self.app.batch_episode_search.set_text('04')
            self.app.filter_batch_episodes()
            batch_row = self.app.batch_episode_rows[0][2]
            batch_gesture = next(c for c in batch_row.observe_controllers()
                                 if isinstance(c, Gtk.GestureClick) and c.get_button() == 3)
            batch_gesture.emit('pressed', 1, 10.0, 10.0)
            menu = batch_row.get_first_child()
            while menu and not isinstance(menu, Gtk.Popover):
                menu = menu.get_next_sibling()
            self.assertIsNotNone(menu)
            self.assertEqual(menu.get_child().get_first_child().get_label(), tr('Marcar como não assistido'))
            menu.get_child().get_last_child().emit('clicked')
            self.assertEqual(watch_progress.watched_episodes(100), {4})

    def test_returning_from_results_restores_episode_list(self):
        with patch.object(self.app, 'search_releases'):
            self.app.search_episode(2)
        self.assertEqual(self.app.episode_tab_stack.get_visible_child_name(), 'results')
        self.app.show_anime()
        self.assertEqual(self.app.episode_tab_stack.get_visible_child_name(), 'episodes')
        self.assertIsNotNone(self.app.anime_paned.get_start_child())

    def test_batch_tab_and_subviews_keep_overview_visible(self):
        self.app.anime_tabs.set_visible_child_name('batches')
        self.assertEqual(self.app.batch_view.get_visible_child_name(), 'catalog')
        self.assertIsNotNone(self.app.anime_paned.get_start_child())

        # Simulate viewing batch episodes
        self.app.batch_view.set_visible_child_name('episodes')
        self.assertIsNotNone(self.app.anime_paned.get_start_child())

        # Return to batch catalog
        self.app.batch_view.set_visible_child_name('catalog')
        self.assertIsNotNone(self.app.anime_paned.get_start_child())

    def test_open_anime_resets_navigation_subviews(self):
        with patch.object(self.app, 'search_releases'):
            self.app.search_episode(5)
        self.assertEqual(self.app.episode_tab_stack.get_visible_child_name(), 'results')
        self.app.anime_tabs.set_visible_child_name('batches')
        self.app.batch_view.set_visible_child_name('episodes')

        # Reopen anime
        self.app.open_anime(self.sample_anime)
        self.assertEqual(self.app.anime_tabs.get_visible_child_name(), 'episodes')
        self.assertEqual(self.app.episode_tab_stack.get_visible_child_name(), 'episodes')
        self.assertEqual(self.app.batch_view.get_visible_child_name(), 'catalog')

    def test_finish_releases_handles_none_active_episode(self):
        self.app.active_episode = None
        releases = [{'title': 'Release 1', 'size': '1 GB', 'seeders': '10', 'leechers': '2', 'downloads': '5', 'magnet': 'magnet:?'}]
        self.app.finish_releases(releases, None)
        self.assertEqual(len(self.app.results), 1)

    def test_finish_releases_handles_valid_active_episode(self):
        self.app.active_episode = 1
        releases = [{'title': 'Release 1', 'size': '1 GB', 'seeders': '10', 'leechers': '2', 'downloads': '5', 'magnet': 'magnet:?'}]
        self.app.finish_releases(releases, None)
        self.assertEqual(len(self.app.results), 1)

    def test_finish_releases_handles_special_markup_characters(self):
        self.app.active_episode = 1
        special_title = '1[喵萌奶茶屋&VCB-Studio] 夏日重现 / Summer Time Rendering <1080p>'
        releases = [{'title': special_title, 'size': '1.3 GiB & fast', 'seeders': '10', 'leechers': '2', 'downloads': '5', 'magnet': 'magnet:?'}]
        self.app.finish_releases(releases, None)
        self.assertEqual(len(self.app.results), 1)
        row = self.app.release_list.get_row_at_index(0)
        self.assertEqual(row.get_title(), special_title)
        self.assertEqual(row.get_subtitle(), '1.3 GiB & fast   ·   5 downloads')

    def test_episode_subtitles_consistency_and_special_chars(self):
        from anime.ui.i18n import tr

        row0 = self.app.episode_list.get_row_at_index(0)
        self.assertEqual(row0.get_title(), tr('Episódio 01'))
        self.assertEqual(row0.get_subtitle(), tr('Pesquisar releases no Nyaa'))

        self.app.finish_episode_titles(self.sample_anime['id'], {1: 'Asta & Yuno <Magic>'})
        self.assertEqual(row0.get_title(), '1. Asta & Yuno <Magic>')
        self.assertEqual(row0.get_subtitle(), '')

        self.app.filter_episodes()
        refreshed_row0 = self.app.episode_list.get_row_at_index(0)
        self.assertEqual(refreshed_row0.get_title(), '1. Asta & Yuno <Magic>')
        self.assertEqual(refreshed_row0.get_subtitle(), '')

    def test_anime_overview_and_panels_have_proper_margins_and_padding(self):
        self.assertGreater(self.app.anime_poster.get_margin_top(), 0)
        episode_panel = self.app.episode_tab_stack.get_child_by_name('episodes')
        self.assertGreaterEqual(episode_panel.get_margin_top(), 10)
        self.assertGreaterEqual(episode_panel.get_margin_start(), 12)
        batch_catalog = self.app.batch_view.get_child_by_name('catalog')
        self.assertGreaterEqual(batch_catalog.get_margin_top(), 10)
        self.assertGreaterEqual(batch_catalog.get_margin_start(), 12)

    def test_search_traces_use_popovers_without_expanding_card(self):
        self.assertFalse(self.app.search_info_button.get_visible())
        self.assertFalse(self.app.batch_search_info_button.get_visible())

        self.app.update_search_trace('Consultas: Q1 · Q2 · Q3 · Q4')
        self.assertEqual(self.app.search_trace.get_text(), 'Consultas: Q1 · Q2 · Q3 · Q4')
        self.assertTrue(self.app.search_info_button.get_visible())

        self.app.update_search_trace('')
        self.assertFalse(self.app.search_info_button.get_visible())

    def test_playback_notification_card_has_proper_padding(self):
        playback_card = self.app.playback_revealer.get_child()
        self.assertIsNotNone(playback_card)
        self.assertTrue(playback_card.has_css_class('card'))

        playback_content = playback_card.get_first_child()
        self.assertIsNotNone(playback_content)
        self.assertGreaterEqual(playback_content.get_margin_top(), 10)
        self.assertGreaterEqual(playback_content.get_margin_bottom(), 10)
        self.assertGreaterEqual(playback_content.get_margin_start(), 12)
        self.assertGreaterEqual(playback_content.get_margin_end(), 12)
        self.assertGreaterEqual(playback_content.get_spacing(), 12)

    def test_batch_search_accepts_nyaa_view_link(self):
        from anime.services import nyaa
        from anime.ui import results_ui

        fetched = {
            'title': 'Monster S01 MULTi 480p NF WEB-DL AAC2.0 x264-Tsundere-Raws',
            'magnet': 'magnet:?xt=urn:btih:b61e54a5fd9e162df5826045d5018317ed11bf30',
            'size': '19.2 GiB',
            'seeders': '29',
            'leechers': '0',
            'downloads': '667',
            'date': '2026-06-28 04:53 UTC',
        }

        class SyncThread:
            def __init__(self, target=None, args=(), daemon=None):
                self._target = target
                self._args = args

            def start(self):
                self._target(*self._args)

        with tempfile.TemporaryDirectory() as home, \
                patch.object(Path, 'home', return_value=Path(home)), \
                patch.object(nyaa, 'fetch_view', return_value=dict(fetched)) as fetch_mock, \
                patch.object(results_ui.threading, 'Thread', SyncThread), \
                patch.object(GLib, 'idle_add', side_effect=lambda fn, *args: fn(*args)):
            self.app.batch_search_query.set_text('https://nyaa.si/view/2126205#comments')
            self.app.batch_search_extra.set_visible(True)
            self.app.batch_search_extra.set_text('1080p')
            self.app.search_edited_batches()

        fetch_mock.assert_called_once_with('https://nyaa.si/view/2126205')
        self.assertEqual(self.app.batch_search_query.get_text(), 'https://nyaa.si/view/2126205')
        self.assertEqual(len(self.app.batch_results), 1)
        self.assertTrue(self.app.batch_results[0]['is_batch'])
        row = self.app.batch_list.get_row_at_index(0)
        self.assertIsNotNone(row)
        self.assertEqual(row.get_title(), fetched['title'])

    def test_edited_batch_search_keeps_non_standard_batch_titles(self):
        from anime.services import nyaa
        from anime.ui import results_ui

        search_row = {
            'title': 'Monster S01 MULTi 480p NF WEB-DL AAC2.0 x264-Tsundere-Raws',
            'magnet': 'magnet:?xt=urn:btih:b61e54a5fd9e162df5826045d5018317ed11bf30',
            'size': '19.2 GiB',
            'seeders': '29',
            'leechers': '0',
            'downloads': '667',
            'date': '2026-06-28 04:53 UTC',
        }

        class SyncThread:
            def __init__(self, target=None, args=(), daemon=None):
                self._target = target
                self._args = args

            def start(self):
                self._target(*self._args)

        with tempfile.TemporaryDirectory() as home, \
                patch.object(Path, 'home', return_value=Path(home)), \
                patch.object(nyaa, 'search', return_value=[dict(search_row)]) as search_mock, \
                patch.object(results_ui.threading, 'Thread', SyncThread), \
                patch.object(GLib, 'idle_add', side_effect=lambda fn, *args: fn(*args)):
            self.app.batch_search_query.set_text('Monster S01')
            self.app.search_edited_batches()

        search_mock.assert_called_once()
        self.assertEqual(len(self.app.batch_results), 1)
        self.assertEqual(self.app.batch_results[0]['title'], search_row['title'])

    def test_default_batch_queries_include_season_code(self):
        self.app.current_anime = {'id': 19, 'title': {'english': 'Monster'}}
        self.assertEqual(
            self.app.default_query_sets('batch', None),
            [['Monster batch', 'Monster complete', 'Monster season', 'Monster S01']],
        )
        self.app.current_anime = {'id': 20, 'title': {'english': 'Show Season 2'}}
        self.assertEqual(
            self.app.default_query_sets('batch', None),
            [['Show Season 2 batch', 'Show Season 2 complete', 'Show Season 2 season', 'Show S02']],
        )

    def test_pasting_nyaa_link_auto_loads_even_when_busy(self):
        from anime.services import nyaa
        from anime.ui import results_ui

        fetched = {
            'title': 'Monster.S01.rerip.480p.NF.WEB-DL.AAC2.0.x264.Dual.Audio.and.Multi.Subs-Emmid',
            'magnet': 'magnet:?xt=urn:btih:0d97310b5654c77f4fab4487d5a3edc8173f758c',
            'torrent_url': 'https://nyaa.si/download/1637315.torrent',
            'size': '11.8 GiB',
            'seeders': '3',
            'leechers': '0',
            'downloads': '1311',
            'date': '2023-02-13 22:41 UTC',
        }

        class SyncThread:
            def __init__(self, target=None, args=(), daemon=None):
                self._target = target
                self._args = args

            def start(self):
                self._target(*self._args)

        with tempfile.TemporaryDirectory() as home, \
                patch.object(Path, 'home', return_value=Path(home)), \
                patch.object(nyaa, 'fetch_view', return_value=dict(fetched)) as fetch_mock, \
                patch.object(results_ui.threading, 'Thread', SyncThread), \
                patch.object(GLib, 'idle_add', side_effect=lambda fn, *args: fn(*args)):
            self.app.busy = True
            self.app.batch_search_query.set_text('https://nyaa.si/view/1637315')
            deadline = time.monotonic() + 2
            while not fetch_mock.called and time.monotonic() < deadline:
                GLib.MainContext.default().iteration(False)
                time.sleep(0.01)

        fetch_mock.assert_called_once_with('https://nyaa.si/view/1637315')
        self.assertEqual(len(self.app.batch_results), 1)
        self.assertEqual(self.app.batch_results[0]['title'], fetched['title'])
        self.assertFalse(self.app.busy)

    def test_pasting_archive_link_loads_batch_lists_episodes_and_plays_via_mpv(self):
        from anime.services import archive
        from anime.storage import history
        from anime.ui import results_ui

        fetched = {
            'title': 'Monster - Legendado (portugues) PT-BR',
            'magnet': 'https://archive.org/download/monster-ptbr',
            'source_type': 'archive',
            'size': '579 MB',
            'seeders': '—',
            'leechers': '—',
            'downloads': '—',
            'date': '',
            'file_count': 1,
            'archive_files': [{
                'index': 0,
                'name': 'TIPE MKV/Monster - Chapter 11 - Kinderheim 511.mkv',
                'size': '579 MB',
                'url': 'https://archive.org/download/monster-ptbr/TIPE%20MKV/Monster%20-%20Chapter%2011%20-%20Kinderheim%20511.mkv',
            }],
        }

        class SyncThread:
            def __init__(self, target=None, args=(), daemon=None):
                self._target = target
                self._args = args

            def start(self):
                self._target(*self._args)

        proc = type('Proc', (), {'pid': 12345, 'stdout': None, 'returncode': 0, 'wait': lambda self: 0})()

        with tempfile.TemporaryDirectory() as home, \
                patch.object(Path, 'home', return_value=Path(home)), \
                patch.object(archive, 'fetch_item', return_value=dict(fetched)) as fetch_mock, \
                patch.object(results_ui.threading, 'Thread', SyncThread), \
                patch.object(GLib, 'idle_add', side_effect=lambda fn, *args: fn(*args)), \
                patch.object(results_ui.shutil, 'which', side_effect=lambda name: '/usr/bin/mpv' if name == 'mpv' else None), \
                patch.object(results_ui.subprocess, 'Popen', return_value=proc) as popen_mock:
            self.app.batch_search_query.set_text('https://archive.org/download/monster-ptbr')
            deadline = time.monotonic() + 2
            while not fetch_mock.called and time.monotonic() < deadline:
                GLib.MainContext.default().iteration(False)
                time.sleep(0.01)

            self.assertEqual(len(self.app.batch_results), 1)
            row = self.app.batch_list.get_row_at_index(0)
            self.assertIn('Internet Archive', row.get_subtitle())
            self.app.load_batch_episodes(self.app.batch_results[0])
            self.assertEqual(self.app.batch_view.get_visible_child_name(), 'episodes')
            self.assertEqual(len(self.app.batch_episode_files), 1)
            self.assertEqual(self.app.batch_episode_files[0][0], 11)

            self.app.play_batch_episode(self.app.batch_episode_files[0][2])
            popen_mock.assert_called_once()
            cmd = popen_mock.call_args.args[0]
            self.assertEqual(cmd[0], '/usr/bin/mpv')
            self.assertIn('--no-ytdl', cmd)
            self.assertIn('--quiet', cmd)
            self.assertIn('--msg-level=all=error', cmd)
            self.assertTrue(any(arg.startswith('--input-ipc-server=') for arg in cmd))
            self.assertEqual(cmd[-1], fetched['archive_files'][0]['url'])
            saved_history = history.load()
            self.assertEqual(saved_history[0]['stream_url'], fetched['archive_files'][0]['url'])
            self.assertEqual(saved_history[0]['episode_number'], 11)

    def test_smooth_scroll_installed_on_catalog_and_anime_scrollers(self):
        scrollers = (
            self.app.catalog_scrolled,
            self.app.anime_ep_scroll,
            self.app.episode_scroll,
            self.app.batch_scroll,
            self.app.batch_episode_scroll,
        )
        for scroller in scrollers:
            controllers = [
                c for c in scroller.observe_controllers()
                if isinstance(c, Gtk.EventControllerScroll)
                and c.get_propagation_phase() == Gtk.PropagationPhase.CAPTURE
                and c.get_flags() == Gtk.EventControllerScrollFlags.VERTICAL
            ]
            self.assertEqual(len(controllers), 1)

    def test_finish_batch_episodes_sorts_by_parsed_episode_number(self):
        files = [
            {'name': '[Judas] Horimiya - S01E13.mkv', 'size': '350 MB', 'index': 0},
            {'name': '[Judas] Horimiya - S01E02.mkv', 'size': '258 MB', 'index': 1},
            {'name': '[Judas] Horimiya - NCOP.mkv', 'size': '40 MB', 'index': 2},
            {'name': '[Judas] Horimiya - S01E01.mkv', 'size': '270 MB', 'index': 3},
        ]
        self.app.finish_batch_episodes(files, None, {'title': 'Horimiya Batch'})
        self.assertEqual(
            [(num, file['index']) for num, _name, file in self.app.batch_episode_files],
            [(1, 3), (2, 1), (13, 0), (3, 2)],
        )
        self.assertEqual(
            self.app.batch_episodes_above(self.app.batch_episode_files[2][2]),
            [1, 2],
        )

    def test_multi_season_batch_sorts_by_season_and_scopes_mal_sync(self):
        from anime.storage import history, settings, watch_progress
        from anime.ui import results_ui

        files = [
            {'name': '[Trix] Shingeki no Kyojin - AV1/Season 1/[Trix] Shingeki no Kyojin S01E02 (02).mkv', 'size': '331 MB', 'index': 0},
            {'name': '[Trix] Shingeki no Kyojin - AV1/Season 4/[Trix] Shingeki no Kyojin S04E01 (60).mkv', 'size': '253 MB', 'index': 1},
            {'name': '[Trix] Shingeki no Kyojin - AV1/Season 2/[Trix] Shingeki no Kyojin S02E01 (26).mkv', 'size': '418 MB', 'index': 2},
            {'name': '[Trix] Shingeki no Kyojin - AV1/OVAs/[Trix] Shingeki no Kyojin OVA 01.mkv', 'size': '150 MB', 'index': 3},
            {'name': '[Trix] Shingeki no Kyojin - AV1/Season 1/[Trix] Shingeki no Kyojin S01E01 (01).mkv', 'size': '339 MB', 'index': 4},
            {'name': '[Trix] Shingeki no Kyojin - AV1/Season 3/[Trix] Shingeki no Kyojin S03E01 (38).mkv', 'size': '212 MB', 'index': 5},
        ]
        batch_item = {'title': '[Trix] Shingeki no Kyojin (Complete Series + OVAs)', 'magnet': 'magnet:?xt=urn:btih:aot'}
        proc = type('Proc', (), {'pid': 12345, 'stdout': None, 'returncode': 0, 'wait': lambda self: 0})()

        with tempfile.TemporaryDirectory() as home, \
                patch.object(Path, 'home', return_value=Path(home)), \
                patch.object(results_ui.shutil, 'which', side_effect=lambda name: '/usr/bin/mpv' if name == 'mpv' else None), \
                patch.object(results_ui.torrent, 'find_streamer_executable', return_value='/usr/bin/anime-stream'), \
                patch.object(results_ui.subprocess, 'Popen', return_value=proc), \
                patch.object(self.app, 'queue_mal_sync') as mal_queue_mock:
            settings.set_watched_threshold_percent(0)
            self.app.current_anime = {
                'id': 16498,
                'title': {'english': 'Attack on Titan', 'romaji': 'Shingeki no Kyojin'},
                'episodes': 25,
            }
            self.app.current_episode_titles = {1: 'To You, in 2,000 Years'}
            self.app.selected_batch = batch_item
            self.app.finish_batch_episodes(files, None, batch_item)

            self.assertEqual(
                [file['index'] for _num, _name, file in self.app.batch_episode_files],
                [4, 0, 2, 5, 1, 3],
            )
            self.assertTrue(self.app.batch_has_multiple_seasons)
            self.assertEqual(self.app.batch_target_season, 1)
            self.assertEqual(list(self.app.batch_watched_badges.keys()), [1, 2])
            self.assertEqual(len(self.app.batch_watched_badges[1]), 1)

            self.app.finish_episode_titles(16498, {1: 'To You, in 2,000 Years'})
            self.assertIn('To You, in 2,000 Years', self.app.batch_episode_rows[0][2].get_title())
            self.assertNotIn('To You, in 2,000 Years', self.app.batch_episode_rows[2][2].get_title())

            # Playing Season 2 episode while viewing Season 1 must not sync Season 1 MAL/progress
            self.app.play_batch_episode(self.app.batch_episode_files[2][2])
            self.assertEqual(watch_progress.watched_episodes(16498), set())
            mal_queue_mock.assert_not_called()
            self.assertNotIn('episode_number', history.load()[0])

            # Playing Season 1 episode syncs Season 1 progress & MAL
            self.app.play_batch_episode(self.app.batch_episode_files[1][2])
            self.assertEqual(watch_progress.watched_episodes(16498), {2})
            mal_queue_mock.assert_called_once()
            self.assertEqual(mal_queue_mock.call_args.kwargs['push_through'], 2)
            self.assertTrue(self.app.batch_watched_badges[2][0].get_visible())

            # Switching to Season 2 entry targets Season 2 for MAL sync
            mal_queue_mock.reset_mock()
            self.app.current_anime = {
                'id': 20958,
                'title': {'english': 'Attack on Titan Season 2', 'romaji': 'Shingeki no Kyojin 2'},
                'episodes': 12,
            }
            self.app.finish_batch_episodes(files, None, batch_item)
            self.assertEqual(self.app.batch_target_season, 2)
            self.app.play_batch_episode(self.app.batch_episode_files[2][2])
            self.assertEqual(watch_progress.watched_episodes(20958), {1})
            mal_queue_mock.assert_called_once()
            self.assertEqual(mal_queue_mock.call_args.kwargs['push_through'], 1)

    def test_continuous_seasons_and_multi_arc_batches(self):
        from anime.storage import settings, watch_progress
        from anime.ui import results_ui

        self.app.current_anime = {
            'id': 21,
            'title': {'english': 'ONE PIECE', 'romaji': 'ONE PIECE'},
            'episodes': 1180,
        }
        self.app.active_query = 'ONE PIECE'
        ep_queries = self.app.default_query_sets('episode', 1)
        self.assertTrue(any(q.endswith(' S01E01') for q in ep_queries[0]))

        one_piece_files = [
            {'name': '[Anime Time] One Piece (0001-1071)/Season 01/[Anime Time] One Piece - 0001.mkv', 'size': '200 MB', 'index': 0},
            {'name': '[Anime Time] One Piece (0001-1071)/Season 02/[Anime Time] One Piece - 0063.mkv', 'size': '210 MB', 'index': 1},
        ]
        batch_item = {'title': 'One Piece Batch', 'magnet': 'magnet:?xt=urn:btih:op'}
        proc = type('Proc', (), {'pid': 12345, 'stdout': None, 'returncode': 0, 'wait': lambda self: 0})()

        with tempfile.TemporaryDirectory() as home, \
                patch.object(Path, 'home', return_value=Path(home)), \
                patch.object(results_ui.shutil, 'which', side_effect=lambda name: '/usr/bin/mpv' if name == 'mpv' else None), \
                patch.object(results_ui.torrent, 'find_streamer_executable', return_value='/usr/bin/anime-stream'), \
                patch.object(results_ui.subprocess, 'Popen', return_value=proc), \
                patch.object(self.app, 'queue_mal_sync') as mal_queue_mock:
            settings.set_watched_threshold_percent(0)
            self.app.selected_batch = batch_item
            self.app.finish_batch_episodes(one_piece_files, None, batch_item)
            self.assertFalse(self.app.batch_has_multiple_seasons)
            self.app.play_batch_episode(self.app.batch_episode_files[1][2])
            self.assertEqual(watch_progress.watched_episodes(21), {63})
            mal_queue_mock.assert_called_once()
            self.assertEqual(mal_queue_mock.call_args.kwargs['push_through'], 63)

            # Multi-arc batch without Sxx tags scopes progress by matching arc folder
            mal_queue_mock.reset_mock()
            demon_slayer_files = [
                {'name': 'Kimetsu no Yaiba/Kimetsu no Yaiba Yuukaku-hen/[DB]Kimetsu_-_01_(x265).mkv', 'size': '300 MB', 'index': 0},
                {'name': 'Kimetsu no Yaiba/Kimetsu no Yaiba Hashira Geiko-hen/[DB]Kimetsu_-_01_(x265).mkv', 'size': '300 MB', 'index': 1},
            ]
            self.app.current_anime = {
                'id': 166240,
                'title': {
                    'english': 'Demon Slayer: Kimetsu no Yaiba Hashira Training Arc',
                    'romaji': 'Kimetsu no Yaiba: Hashira Geiko-hen',
                },
                'episodes': 8,
            }
            self.app.finish_batch_episodes(demon_slayer_files, None, batch_item)
            self.assertTrue(self.app.batch_has_multiple_arcs)
            self.assertEqual(self.app.batch_target_arc, 'Kimetsu no Yaiba Hashira Geiko-hen')
            self.app.play_batch_episode(self.app.batch_episode_files[0][2])  # Yuukaku-hen
            self.assertEqual(watch_progress.watched_episodes(166240), set())
            mal_queue_mock.assert_not_called()
            self.app.play_batch_episode(self.app.batch_episode_files[1][2])  # Hashira Geiko-hen
            self.assertEqual(watch_progress.watched_episodes(166240), {1})
            mal_queue_mock.assert_called_once()

    def test_episode_and_batch_covers_render_with_kitsu_jikan_metadata(self):
        from gi.repository import GdkPixbuf
        from anime.ui import common

        pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 16, 9)
        pixbuf.fill(0x336699FF)
        _ok, png_bytes = pixbuf.save_to_bufferv('png', [], [])
        with tempfile.TemporaryDirectory() as home, \
                patch.object(Path, 'home', return_value=Path(home)):
            self.app.current_anime = {
                'id': 154587,
                'idMal': 52991,
                'title': {'english': "Frieren: Beyond Journey's End"},
                'episodes': 2,
            }
            self.app.populate_episodes(2)
            ep1_row = self.app.episode_rows[0][1]
            ep2_row = self.app.episode_rows[1][1]
            ep1_frame, ep1_pic, ep1_nb, ep1_cwb, ep1_bar, ep1_swb = self.app.episode_cover_widgets[id(ep1_row)]
            ep2_frame, ep2_pic, ep2_nb, _ep2_cwb, _ep2_bar, _ep2_swb = self.app.episode_cover_widgets[id(ep2_row)]
            self.assertFalse(ep1_frame.get_visible())
            self.assertTrue(ep1_nb.get_visible())

            files = [
                {'name': 'Frieren/Season 1/Frieren S01E01.mkv', 'size': '500 MB', 'index': 0},
                {'name': 'Frieren/Season 2/Frieren S02E01.mkv', 'size': '500 MB', 'index': 1},
            ]
            self.app.finish_batch_episodes(files, None, {'title': 'Frieren Complete'})
            batch_s1_row = self.app.batch_episode_rows[0][2]
            batch_s2_row = self.app.batch_episode_rows[1][2]
            batch_s1_frame, batch_s1_pic, batch_s1_nb, batch_s1_cwb, batch_s1_bar, batch_s1_swb = (
                self.app.batch_episode_cover_widgets[id(batch_s1_row)]
            )
            self.assertNotIn(id(batch_s2_row), self.app.batch_episode_cover_widgets)

            def fake_cached_cover(cache_key, number, url):
                p = Path(home) / f'{cache_key}-{number}.png'
                p.write_bytes(png_bytes)
                return p

            class ImmediatePool:
                def submit(self, fn, *args):
                    fut = concurrent.futures.Future()
                    fut.set_result(fn(*args))
                    return fut

            import concurrent.futures
            from anime.storage import watch_progress
            watch_progress.mark_watched(154587, 1)
            self.app.refresh_watched_episodes()
            with patch.object(common, 'IMAGE_POOL', ImmediatePool()), \
                    patch.object(self.app, 'cached_episode_cover', side_effect=fake_cached_cover), \
                    patch.object(common.GLib, 'idle_add', side_effect=lambda fn, *a: fn(*a)):
                self.app.finish_episode_titles(
                    154587,
                    {1: "The Journey's End"},
                    mal_id=52991,
                    covers={1: 'https://media.kitsu.app/ep1.png'},
                )

            self.assertEqual(ep1_row.get_title(), "1. The Journey's End")
            self.assertTrue(ep1_frame.get_visible())
            self.assertTrue(ep1_pic.get_visible())
            self.assertFalse(ep1_nb.get_visible())
            self.assertTrue(ep1_cwb.get_visible())
            self.assertTrue(ep1_bar.get_visible())
            self.assertFalse(ep1_swb.get_visible())
            self.assertIsNotNone(ep1_pic.get_paintable())
            self.assertFalse(ep2_frame.get_visible())
            self.assertTrue(ep2_nb.get_visible())
            self.assertTrue(batch_s1_frame.get_visible())
            self.assertTrue(batch_s1_pic.get_visible())
            self.assertFalse(batch_s1_nb.get_visible())
            self.assertTrue(batch_s1_cwb.get_visible())
            self.assertFalse(batch_s1_swb.get_visible())

    def test_batch_rows_show_nf_and_cr_source_badges(self):
        self.app.batch_results = [
            {'title': '[ToonsHub] Fool Night S01 1080p NF WEB-DL [BATCH]', 'magnet': 'magnet:?xt=urn:btih:nf', 'size': '5 GB'},
            {'title': '[SubsPlease] Frieren 01-28 (1080p CR WEB-DL) [Batch]', 'magnet': 'magnet:?xt=urn:btih:cr', 'size': '10 GB'},
            {'title': '[Judas] Frieren S01 (BD 1080p) [Batch]', 'magnet': 'magnet:?xt=urn:btih:bd', 'size': '8 GB'},
        ]
        self.app.render_batch_rows()

        def badge_states(row):
            labels = {}
            def walk(widget):
                if isinstance(widget, Gtk.Label) and widget.get_label() in ('NF', 'CR'):
                    labels[widget.get_label()] = widget.get_visible()
                child = widget.get_first_child()
                while child is not None:
                    walk(child)
                    child = child.get_next_sibling()
            walk(row)
            return labels

        self.assertEqual(badge_states(self.app.batch_list.get_row_at_index(0)), {'NF': True, 'CR': False})
        self.assertEqual(badge_states(self.app.batch_list.get_row_at_index(1)), {'NF': False, 'CR': True})
        self.assertEqual(badge_states(self.app.batch_list.get_row_at_index(2)), {'NF': False, 'CR': False})

    def test_catalog_load_more_transitions_and_chunks_cards(self):
        from anime.ui import catalog_ui

        def make_rows(start, count):
            return [
                {'id': idx, 'title': {'romaji': f'Anime {idx}'}, 'format': 'TV', 'seasonYear': 2025}
                for idx in range(start, start + count)
            ]

        def count_cards():
            total = 0
            child = self.app.catalog_grid.get_first_child()
            while child is not None:
                total += 1
                child = child.get_next_sibling()
            return total

        self.app.clear_list(self.app.catalog_grid)
        self.app.catalog_has_next = False
        self.app.catalog_page = 0
        self.app.busy = False

        # First page: 10 items should append chunked across idle iterations without freezing.
        self.app.finish_catalog(make_rows(1, 10), {'hasNextPage': True}, None, '', 1, True)
        self.assertEqual(count_cards(), catalog_ui._CATALOG_CHUNK_SIZE)
        while GLib.MainContext.default().iteration(False):
            pass
        self.assertEqual(count_cards(), 10)
        self.assertTrue(self.app.more_revealer.get_reveal_child())
        self.assertEqual(self.app.more_stack.get_visible_child_name(), 'button')

        # Trigger load_more: switch immediately to loading pill with active spinner.
        with patch.object(catalog_ui.threading, 'Thread') as thread_cls:
            self.app.load_more()
            thread_cls.return_value.start.assert_called_once()
        self.assertTrue(self.app.busy)
        self.assertTrue(self.app.more_revealer.get_reveal_child())
        self.assertEqual(self.app.more_stack.get_visible_child_name(), 'loading')
        self.assertTrue(self.app._more_spinner_active)

        # Second page completes with no further pages: cards append in chunks, then revealer hides.
        self.app.finish_catalog(make_rows(11, 8), {'hasNextPage': False}, None, '', 2, False)
        while GLib.MainContext.default().iteration(False):
            pass
        self.assertEqual(count_cards(), 18)
        self.assertFalse(self.app.more_revealer.get_reveal_child())
        self.assertFalse(self.app._more_spinner_active)

        # Verify custom vector spinner draws cleanly at multiple animation phases.
        import cairo

        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 24, 24)
        cr = cairo.Context(surface)
        for phase in (0.0, 0.35, 0.7, 1.35):
            self.app._more_spinner_phase = phase
            self.app._draw_more_spinner(self.app.more_spinner, cr, 24, 24)

    def test_batch_search_and_episode_loading_indicators_and_cancellation(self):
        import threading
        from anime.services import archive, torrent
        from anime.ui import results_ui
        from anime.ui.i18n import tr

        # 1. Batch search loading banner shows accurate source text & supports cancellation.
        with tempfile.TemporaryDirectory() as home, \
                patch.object(Path, 'home', return_value=Path(home)), \
                patch.object(results_ui.threading, 'Thread') as thread_cls:
            self.app.search_releases('https://archive.org/download/monster-ptbr', mode='batch', edited=True)
            thread_cls.return_value.start.assert_called_once()
            self.assertTrue(self.app.batch_search_loading_revealer.get_reveal_child())
            self.assertEqual(
                self.app.batch_search_loading_label.get_text(),
                tr('Carregando batch do Internet Archive…'),
            )
            self.assertEqual(self.app.batch_empty_status.get_title(), tr('Carregando batches…'))
            self.app.cancel_batch_search()
            self.assertFalse(self.app.busy)
            self.assertFalse(self.app.batch_search_loading_revealer.get_reveal_child())
            self.assertEqual(self.app.batch_empty_status.get_title(), tr('Nenhum batch salvo ainda'))

        # 2. Loading uncached Internet Archive batch enters loading view with progress & allows cancel.
        ia_batch = {
            'title': 'Monster Archive Batch',
            'magnet': 'https://archive.org/download/monster-ptbr',
            'source_type': 'archive',
        }
        started_worker = threading.Event()
        release_worker = threading.Event()

        def slow_ia_fetch(_url, on_status=None):
            if on_status:
                on_status('Lendo lista de arquivos do Internet Archive…')
            started_worker.set()
            release_worker.wait(timeout=2)
            return {
                'archive_files': [{'index': 0, 'name': 'Ep 01.mkv', 'size': '200 MB', 'url': 'https://archive.org/download/x/01.mkv'}],
                'file_count': 1,
            }

        with patch.object(archive, 'fetch_item', side_effect=slow_ia_fetch):
            self.app.load_batch_episodes(ia_batch)
            self.assertEqual(self.app.batch_view.get_visible_child_name(), 'loading')
            self.assertEqual(self.app.batch_loading_icon_stack.get_visible_child_name(), 'spinner')
            self.assertTrue(self.app._batch_spinner_active)
            self.assertEqual(self.app.batch_loading_source_badge.get_text(), 'Internet Archive')
            self.assertTrue(self.app.batch_loading_progress.get_visible())
            self.assertTrue(started_worker.wait(timeout=2))
            while GLib.MainContext.default().iteration(False):
                pass
            self.assertEqual(
                self.app.batch_loading_status.get_text(),
                tr('Lendo lista de arquivos do Internet Archive…'),
            )
            self.app.cancel_batch_episode_load()
            release_worker.set()
            self.assertEqual(self.app.batch_view.get_visible_child_name(), 'catalog')
            self.assertFalse(self.app._batch_spinner_active)

        # 3. Nyaa batch loading error switches loading card to error state with retry, then succeeds.
        nyaa_batch = {
            'title': '[SubsPlease] Show Batch',
            'magnet': 'magnet:?xt=urn:btih:abc',
            'torrent_url': 'https://nyaa.si/download/123.torrent',
        }
        with patch.object(torrent, 'list_video_files', side_effect=RuntimeError('Timeout de teste')):
            self.app.load_batch_episodes(nyaa_batch)
            deadline = time.monotonic() + 2
            while self.app.batch_loading_icon_stack.get_visible_child_name() != 'error' and time.monotonic() < deadline:
                GLib.MainContext.default().iteration(False)
                time.sleep(0.01)
            self.assertEqual(self.app.batch_view.get_visible_child_name(), 'loading')
            self.assertEqual(self.app.batch_loading_icon_stack.get_visible_child_name(), 'error')
            self.assertTrue(self.app.batch_loading_retry_button.get_visible())
            self.assertFalse(self.app.batch_loading_progress.get_visible())

        with patch.object(
            torrent,
            'list_video_files',
            return_value=[{'index': 0, 'name': 'Show - 01.mkv', 'size': '300 MB'}],
        ):
            self.app.retry_batch_episode_load()
            deadline = time.monotonic() + 2
            while self.app.batch_view.get_visible_child_name() != 'episodes' and time.monotonic() < deadline:
                GLib.MainContext.default().iteration(False)
                time.sleep(0.01)
            self.assertEqual(self.app.batch_view.get_visible_child_name(), 'episodes')
            self.assertEqual(len(self.app.batch_episode_files), 1)

    def test_archive_mpv_playback_stays_loading_until_ipc_reports_playing(self):
        import socket as pysocket
        import threading
        from anime.ui import results_ui
        from anime.ui.i18n import tr

        ia_url = 'https://archive.org/download/monster-ptbr/ep01.mkv'
        batch_item = {
            'title': 'Monster Archive',
            'magnet': 'https://archive.org/download/monster-ptbr',
            'source_type': 'archive',
        }
        allow_exit = threading.Event()

        class FakeProc:
            def __init__(self):
                self.pid = 424242
                self.stdout = None
                self.returncode = 0

            def poll(self):
                return None if not allow_exit.is_set() else 0

            def wait(self):
                allow_exit.wait(timeout=3)
                return 0

        fake_proc = FakeProc()
        captured_sock_path = {}
        server_ready = threading.Event()
        send_file_loaded = threading.Event()

        def fake_popen(cmd, **_kwargs):
            for arg in cmd:
                if arg.startswith('--input-ipc-server='):
                    captured_sock_path['path'] = arg.split('=', 1)[1]
            return fake_proc

        def ipc_server():
            sock_path = captured_sock_path['path']
            listener = pysocket.socket(pysocket.AF_UNIX, pysocket.SOCK_STREAM)
            listener.bind(sock_path)
            listener.listen(1)
            server_ready.set()
            conn, _ = listener.accept()
            with conn:
                conn.sendall(b'{"event":"property-change","id":4,"name":"cache-buffering-state","data":35}\n')
                send_file_loaded.wait(timeout=2)
                conn.sendall(b'{"event":"file-loaded"}\n')
            listener.close()

        with tempfile.TemporaryDirectory() as home, \
                patch.object(Path, 'home', return_value=Path(home)), \
                patch.object(results_ui.shutil, 'which', side_effect=lambda name: '/usr/bin/mpv' if name == 'mpv' else None), \
                patch.object(results_ui.subprocess, 'Popen', side_effect=fake_popen) as popen_mock:
            self.app.play_item(
                batch_item,
                file_index=0,
                file_name='Monster - 01.mkv',
                episode_number=1,
                stream_url=ia_url,
            )
            popen_mock.assert_called_once()
            self.assertIn('path', captured_sock_path)
            self.assertTrue(self.app.playback_revealer.get_reveal_child())
            self.assertTrue(self.app.playback_spinner.get_visible())
            self.assertTrue(self.app.playback_cancel_button.get_visible())
            self.assertEqual(self.app.playback_status_label.get_text(), tr('Conectando ao Internet Archive…'))

            # Double-clicking the same loading Internet Archive episode must not spawn a second mpv.
            self.app.play_item(
                batch_item,
                file_index=0,
                file_name='Monster - 01.mkv',
                episode_number=1,
                stream_url=ia_url,
            )
            popen_mock.assert_called_once()

            srv = threading.Thread(target=ipc_server, daemon=True)
            srv.start()
            self.assertTrue(server_ready.wait(timeout=2))

            deadline = time.monotonic() + 2
            while self.app.playback_status_label.get_text() != tr('Carregando stream no mpv…') and time.monotonic() < deadline:
                GLib.MainContext.default().iteration(False)
                time.sleep(0.01)

            # Still buffering -> spinner and cancel button remain active (not prematurely marked playing).
            self.assertTrue(self.app.playback_spinner.get_visible())
            self.assertTrue(self.app.playback_cancel_button.get_visible())

            send_file_loaded.set()
            deadline = time.monotonic() + 2
            while self.app.playback_status_label.get_text() != tr('Reproduzindo no mpv') and time.monotonic() < deadline:
                GLib.MainContext.default().iteration(False)
                time.sleep(0.01)
            self.assertEqual(self.app.playback_status_label.get_text(), tr('Reproduzindo no mpv'))
            self.assertFalse(self.app.playback_spinner.get_visible())
            self.assertFalse(self.app.playback_cancel_button.get_visible())

            allow_exit.set()
            srv.join(timeout=1)
            deadline = time.monotonic() + 2
            while self.app.playback_status_label.get_text() != tr('Reprodução concluída') and time.monotonic() < deadline:
                GLib.MainContext.default().iteration(False)
                time.sleep(0.01)

    def test_playback_settings_watched_threshold_and_resume_flow(self):
        import io
        from anime.storage import history, settings, watch_progress
        from anime.ui import results_ui
        from anime.ui.i18n import tr

        ia_url = 'https://archive.org/download/monster-ptbr/ep02.mkv'
        batch_item = {
            'title': 'Monster Archive',
            'magnet': 'https://archive.org/download/monster-ptbr',
            'source_type': 'archive',
        }

        with tempfile.TemporaryDirectory() as home, \
                patch.object(Path, 'home', return_value=Path(home)), \
                patch.object(self.app, 'queue_mal_sync') as mal_queue_mock:
            # 1. Settings UI updates resume_playback and watched_threshold_percent
            self.app.show_settings()
            self.app.resume_playback_switch.set_active(False)
            self.app.watched_threshold_spin.set_value(75)
            self.assertFalse(settings.resume_playback())
            self.assertEqual(settings.watched_threshold_percent(), 75)
            self.app.resume_playback_switch.set_active(True)
            self.app.watched_threshold_spin.set_value(80)
            self.app.settings_window.close()

            # 2. Torrent stream at 50% saves resume point WITHOUT marking watched
            class FakeStdoutProc:
                def __init__(self, lines):
                    self.pid = 777
                    self.stdout = io.StringIO(lines)
                    self.returncode = 0

                def wait(self):
                    return 0

            proc_50 = FakeStdoutProc(
                'STATUS:PLAYING Reproduzindo no mpv\n'
                'PROGRESS:700.00:1400.00:50.00\n'
            )
            with patch.object(results_ui.shutil, 'which', side_effect=lambda name: '/usr/bin/mpv' if name == 'mpv' else None), \
                    patch.object(results_ui.torrent, 'find_streamer_executable', return_value='/usr/bin/anime-stream'), \
                    patch.object(results_ui.subprocess, 'Popen', return_value=proc_50) as popen_mock:
                self.app.play_item(
                    {'title': 'Black Clover Batch', 'magnet': 'magnet:?xt=urn:btih:bc'},
                    file_index=0,
                    file_name='Black Clover - 02.mkv',
                    episode_number=2,
                )
                deadline = time.monotonic() + 2
                while watch_progress.get_resume_position(anime_id=100, episode_number=2) is None and time.monotonic() < deadline:
                    while GLib.MainContext.default().pending():
                        GLib.MainContext.default().iteration(False)
                    time.sleep(0.01)

            self.assertEqual(watch_progress.watched_episodes(100), set())
            mal_queue_mock.assert_not_called()
            saved = watch_progress.get_resume_position(anime_id=100, episode_number=2)
            self.assertIsNotNone(saved)
            self.assertEqual(saved['position'], 700.0)

            # UI rows show resume timestamp & thumbnail progress bar
            self.app.populate_episodes(4)
            row2 = self.app.episode_rows[1][1]
            self.assertIn('11:40', row2.get_subtitle())
            frame2, _pic2, _nb2, _cwb2, cbar2, _swb2 = self.app.episode_cover_widgets[id(row2)]
            resume_bar2 = self.app.episode_resume_bars[id(row2)]
            frame2.set_visible(True)
            self.app.refresh_watched_episodes()
            self.assertTrue(resume_bar2.get_visible())
            self.assertAlmostEqual(resume_bar2.get_fraction(), 0.5, places=2)
            self.assertFalse(cbar2.get_visible())

            # History row also shows resume button label
            self.app.refresh_history_page()
            hist_row = self.app.history_list.get_row_at_index(0)
            self.assertIn('11:40', hist_row.get_subtitle())
            self.assertEqual(history.load()[0]['position_seconds'], 700.0)

            # 3. Resuming direct URL passes --start=700.0 to mpv; reaching >=80% marks watched; EOF clears resume
            proc_direct = FakeStdoutProc('')
            with patch.object(results_ui.shutil, 'which', side_effect=lambda name: '/usr/bin/mpv' if name == 'mpv' else None), \
                    patch.object(results_ui.subprocess, 'Popen', return_value=proc_direct) as popen_mock:
                self.app.play_item(
                    batch_item,
                    file_index=1,
                    file_name='Monster - 02.mkv',
                    episode_number=2,
                    stream_url=ia_url,
                )
                cmd = popen_mock.call_args.args[0]
                self.assertIn('--start=700.0', cmd)
                self.assertIn(tr('Conectando ao Internet Archive (retomando em 11:40)…'), self.app.playback_status_label.get_text())

            # Torrent stream crossing 85% marks watched + queues MAL sync + clears resume on EOF
            proc_85 = FakeStdoutProc(
                'STATUS:PLAYING Reproduzindo no mpv\n'
                'PROGRESS:1190.00:1400.00:85.00\n'
                'STATUS:EOF\n'
            )
            with patch.object(results_ui.shutil, 'which', side_effect=lambda name: '/usr/bin/mpv' if name == 'mpv' else None), \
                    patch.object(results_ui.torrent, 'find_streamer_executable', return_value='/usr/bin/anime-stream'), \
                    patch.object(results_ui.subprocess, 'Popen', return_value=proc_85) as popen_mock:
                self.app.play_item(
                    {'title': 'Black Clover Batch', 'magnet': 'magnet:?xt=urn:btih:bc'},
                    file_index=0,
                    file_name='Black Clover - 02.mkv',
                    episode_number=2,
                )
                self.assertEqual(popen_mock.call_args.kwargs['env']['ANIME_NYAA_START_SECONDS'], '700.0')
                deadline = time.monotonic() + 2
                while 2 not in watch_progress.watched_episodes(100) and time.monotonic() < deadline:
                    while GLib.MainContext.default().pending():
                        GLib.MainContext.default().iteration(False)
                    time.sleep(0.01)
                while watch_progress.get_resume_position(anime_id=100, episode_number=2) is not None and time.monotonic() < deadline:
                    while GLib.MainContext.default().pending():
                        GLib.MainContext.default().iteration(False)
                    time.sleep(0.01)

            self.assertEqual(watch_progress.watched_episodes(100), {2})
            mal_queue_mock.assert_called_once()
            self.assertIsNone(watch_progress.get_resume_position(anime_id=100, episode_number=2))
            self.app.refresh_watched_episodes()
            self.assertFalse(resume_bar2.get_visible())
            self.assertTrue(cbar2.get_visible())

            # 4. Transient startup/seek progress spike before settling at 5% must NOT mark watched
            proc_spike = FakeStdoutProc(
                'STATUS:PLAYING Reproduzindo no mpv\n'
                'PROGRESS:32.00:35.00:91.00\n'
                'PROGRESS:71.00:1420.00:5.00\n'
            )
            with patch.object(results_ui.shutil, 'which', side_effect=lambda name: '/usr/bin/mpv' if name == 'mpv' else None), \
                    patch.object(results_ui.torrent, 'find_streamer_executable', return_value='/usr/bin/anime-stream'), \
                    patch.object(results_ui.subprocess, 'Popen', return_value=proc_spike):
                self.app.play_item(
                    {'title': 'Black Clover Batch', 'magnet': 'magnet:?xt=urn:btih:bc'},
                    file_index=2,
                    file_name='Black Clover - 03.mkv',
                    episode_number=3,
                )
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    saved_ep3 = watch_progress.get_resume_position(anime_id=100, episode_number=3)
                    if saved_ep3 and saved_ep3['position'] == 71.0:
                        break
                    while GLib.MainContext.default().pending():
                        GLib.MainContext.default().iteration(False)
                    time.sleep(0.01)

            self.assertEqual(watch_progress.watched_episodes(100), {2})
            saved_ep3 = watch_progress.get_resume_position(anime_id=100, episode_number=3)
            self.assertIsNotNone(saved_ep3)
            self.assertEqual(saved_ep3['position'], 71.0)
            row3 = self.app.episode_rows[2][1]
            frame3, _pic3, _nb3, cwb3, cbar3, _swb3 = self.app.episode_cover_widgets[id(row3)]
            resume_bar3 = self.app.episode_resume_bars[id(row3)]
            frame3.set_visible(True)
            self.app.refresh_watched_episodes()
            self.assertFalse(cwb3.get_visible())
            self.assertFalse(cbar3.get_visible())
            self.assertTrue(resume_bar3.get_visible())
            self.assertAlmostEqual(resume_bar3.get_fraction(), 0.05, places=2)

    def test_concurrent_download_local_reuse_and_episode_options_multisubs(self):
        import http.server
        import shutil
        import subprocess
        import threading
        from anime.services import downloader, media_probe
        from anime.ui import results_ui
        from anime.ui.i18n import tr

        ffmpeg = shutil.which('ffmpeg')
        if not ffmpeg:
            self.skipTest('ffmpeg is required to generate multi-sub test MKV')

        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            media_dir = Path(home) / 'src'
            media_dir.mkdir(parents=True, exist_ok=True)
            s1 = media_dir / 'pt.srt'
            s2 = media_dir / 'en.srt'
            meta = media_dir / 'chapters.txt'
            s1.write_text('1\n00:00:06,000 --> 00:00:09,000\nFala da Abertura PT\n', encoding='utf-8')
            s2.write_text('1\n00:00:06,000 --> 00:00:09,000\nOpening Line EN\n', encoding='utf-8')
            meta.write_text(
                ';FFMETADATA1\n'
                '[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=5000\ntitle=Chapter 01\n'
                '[CHAPTER]\nTIMEBASE=1/1000\nSTART=5000\nEND=15000\ntitle=OP\n'
                '[CHAPTER]\nTIMEBASE=1/1000\nSTART=15000\nEND=20000\ntitle=ED\n',
                encoding='utf-8',
            )
            mkv_path = media_dir / 'test_ep11.mkv'
            subprocess.run([
                ffmpeg, '-y',
                '-f', 'lavfi', '-i', 'color=c=black:s=160x90:d=20',
                '-f', 'lavfi', '-i', 'anullsrc=d=20',
                '-i', str(s1), '-i', str(s2), '-i', str(meta),
                '-map', '0:v', '-map', '1:a', '-map', '2:s', '-map', '3:s', '-map_metadata', '4',
                '-c:v', 'libx264', '-c:a', 'aac', '-c:s', 'ass', '-t', '20',
                '-metadata:s:s:0', 'language=por', '-metadata:s:s:0', 'title=Português (BR)',
                '-disposition:s:0', 'default',
                '-metadata:s:s:1', 'language=eng', '-metadata:s:s:1', 'title=English [Signs]',
                str(mkv_path),
            ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            mkv_bytes = mkv_path.read_bytes()

            class MediaHandler(http.server.BaseHTTPRequestHandler):
                def do_GET(self):
                    self.send_response(200)
                    self.send_header('Content-Length', str(len(mkv_bytes)))
                    self.end_headers()
                    self.wfile.write(mkv_bytes)

                def log_message(self, *args):
                    pass

            srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), MediaHandler)
            port = srv.server_address[1]
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                url = 'https://archive.org/download/monster-ptbr/ep11.mkv'
                local_http_url = f'http://127.0.0.1:{port}/ep11.mkv'
                files = [{'name': 'Monster - Chapter 11.mkv', 'size': '10 KB', 'index': 0, 'url': local_http_url}]
                batch = {'title': 'Monster Archive', 'magnet': 'https://archive.org/details/monster-ptbr', 'source_type': 'archive'}
                self.app.finish_batch_episodes(files, None, batch)

                # Simulate an independent active download to verify concurrency isolation
                other_ev = threading.Event()
                with self.app._download_manager_lock():
                    self.app._active_downloads_map()['other-dl'] = {
                        'hash': 'other-dl',
                        'title': 'Other Show - 01.mkv',
                        'percent': 40.0,
                        'status': 'downloading',
                        'status_text': 'Baixando… 40%',
                        'cancel_event': other_ev,
                    }

                # Download Ep 11 from batch row while active playback and another download coexist
                self.app.trigger_batch_episode_download(files[0])
                deadline = time.monotonic() + 5
                downloaded_path = None
                while time.monotonic() < deadline:
                    downloaded_path = self.app.find_downloaded_episode(
                        batch, file_index=0, file_name='Monster - Chapter 11.mkv', stream_url=local_http_url,
                    )
                    if downloaded_path is not None:
                        break
                    while GLib.MainContext.default().pending():
                        GLib.MainContext.default().iteration(False)
                    time.sleep(0.01)

                self.assertIsNotNone(downloaded_path)
                self.assertTrue(downloaded_path.is_file())
                # Concurrent download tracker was not clobbered
                self.assertIn('other-dl', self.app._active_downloads_map())

                # Verify local file reuse in play_item (does NOT stream remote URL)
                class FakeProc:
                    pid = 999
                    stdout = None
                    returncode = 0
                    def wait(self):
                        return 0

                with patch.object(results_ui.shutil, 'which', side_effect=lambda n: '/usr/bin/mpv' if n == 'mpv' else None), \
                        patch.object(results_ui.subprocess, 'Popen', return_value=FakeProc()) as popen_mock:
                    self.app.play_item(
                        batch,
                        file_index=0,
                        file_name='Monster - Chapter 11.mkv',
                        episode_number=11,
                        stream_url=local_http_url,
                        subtitle_sid=2,
                    )
                    cmd = popen_mock.call_args.args[0]
                    self.assertIn(str(downloaded_path), cmd)
                    self.assertNotIn(local_http_url, cmd)
                    self.assertIn('--sid=2', cmd)
                    self.assertIn(tr('Abrindo arquivo local no mpv…'), self.app.playback_status_label.get_text())
                    # Verify 'other-dl' download is still untouched during playback
                    self.assertIn('other-dl', self.app._active_downloads_map())

                # Open Episode Options dialog and verify multi-subs, OP/ED chapters, and cue preview
                with patch.object(media_probe, 'find_ffprobe', return_value=None):
                    self.app.open_batch_episode_options(files[0])
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        while GLib.MainContext.default().pending():
                            GLib.MainContext.default().iteration(False)
                        if self.app.episode_options_window is not None:
                            break
                        time.sleep(0.01)

                    self.assertIsNotNone(self.app.episode_options_window)
                    # Pump GLib loop briefly so background probe completes cleanly
                    probe_deadline = time.monotonic() + 0.3
                    while time.monotonic() < probe_deadline:
                        while GLib.MainContext.default().pending():
                            GLib.MainContext.default().iteration(False)
                        time.sleep(0.01)

                    # Direct probe verification on downloaded local file without ffprobe
                    probed = media_probe.probe_media(downloaded_path)
                    self.assertEqual(len(probed['subtitle_tracks']), 2)
                    self.assertEqual(probed['subtitle_tracks'][0]['language'], 'por')
                    self.assertEqual(probed['subtitle_tracks'][1]['language'], 'eng')
                    self.assertIsNotNone(probed['op_chapter'])
                    self.assertEqual(probed['op_chapter']['title'], 'OP')
                    op_cues = media_probe.extract_subtitle_cues(
                        downloaded_path,
                        subtitle_index=0,
                        start=probed['op_chapter']['start'],
                        end=probed['op_chapter']['end'],
                    )
                    self.assertEqual(len(op_cues), 1)
                    self.assertIn('Fala da Abertura PT', op_cues[0]['text'])
                    op_audio = media_probe.extract_audio_segment(
                        downloaded_path,
                        probed['op_chapter']['start'],
                        probed['op_chapter']['end'],
                        Path(downloaded_path).with_suffix('.wav'),
                    )
                    self.assertTrue(op_audio.is_file())
                    self.assertGreater(op_audio.stat().st_size, 0)
                    timing = media_probe.build_opening_timing_report(
                        downloaded_path,
                        probed['op_chapter']['start'],
                        probed['op_chapter']['end'],
                        audio_path=op_audio,
                        subtitle_tracks=probed['subtitle_tracks'],
                        selected_sub_index=0,
                    )
                    self.assertIn('00:00:01,000 --> 00:00:04,000', timing['srt_text'])
                    op_audio.unlink(missing_ok=True)
                    ed_timing = media_probe.build_segment_timing_report(
                        downloaded_path,
                        probed['ed_chapter']['start'],
                        probed['ed_chapter']['end'],
                        segment_role='ed',
                        subtitle_tracks=probed['subtitle_tracks'],
                    )
                    self.assertEqual(ed_timing['role'], 'ed')
                    self.assertIn('[Ending]', ed_timing['srt_text'])
                    self.app.episode_options_window.close()

                # Attach an edited .srt for remote HTTP playback without downloading
                custom_dl_hash = downloader.episode_download_hash(stream_url=local_http_url, file_name='Monster - Chapter 11.mkv')
                custom_srt = downloader.build_custom_subtitle_path('Monster Archive', 'Monster - Chapter 11.mkv', custom_dl_hash)
                custom_srt.parent.mkdir(parents=True, exist_ok=True)
                custom_srt.write_text('1\n00:00:05,000 --> 00:00:08,000\nCustom OP\n', encoding='utf-8')
                downloader.register_custom_subtitle(
                    custom_srt,
                    magnet=batch['magnet'],
                    file_index=0,
                    file_name='Monster - Chapter 11.mkv',
                    stream_url=local_http_url,
                )
                with patch('anime.ui.results_ui.subprocess.Popen') as mock_popen, \
                        patch('anime.ui.results_ui.shutil.which', return_value='/usr/bin/mpv'):
                    proc = mock_popen.return_value
                    proc.poll.return_value = None
                    proc.wait.return_value = 0
                    proc.stdout = None
                    proc.returncode = 0
                    self.app.play_item(
                        {
                            'title': 'Monster - Chapter 11.mkv',
                            'magnet': batch['magnet'],
                            'stream_url': local_http_url,
                        },
                        file_index=0,
                        file_name='Monster - Chapter 11.mkv',
                        stream_url=local_http_url,
                        use_local=False,
                    )
                    stream_cmd = mock_popen.call_args.args[0]
                    self.assertIn(local_http_url, stream_cmd)
                    self.assertIn(f'--sub-file={custom_srt}', stream_cmd)
                    # Passing both subtitle_file and subtitle_sid uses custom .srt primary + --secondary-sid
                    self.app._loading_direct_url = None
                    self.app.play_item(
                        {'title': 'Monster - Chapter 11.mkv', 'stream_url': local_http_url},
                        stream_url=local_http_url,
                        subtitle_sid=2,
                        subtitle_file=custom_srt,
                        use_local=False,
                    )
                    dual_cmd = mock_popen.call_args.args[0]
                    self.assertIn(f'--sub-file={custom_srt}', dual_cmd)
                    self.assertIn('--secondary-sid=2', dual_cmd)
                    self.assertIn('--secondary-sub-pos=100', dual_cmd)
                downloader.remove_custom_subtitle(
                    magnet=batch['magnet'], file_index=0, file_name='Monster - Chapter 11.mkv',
                    stream_url=local_http_url, delete_file=True,
                )
                self.assertEqual(
                    self.app._resolve_anime_title({'title': {'romaji': 'MONSTER', 'english': 'Monster'}}, {}),
                    'Monster',
                )

                self.assertEqual(url.startswith('https://'), True)
                self.app.cancel_active_download('other-dl')
                downloader.remove_download_record(
                    magnet=batch['magnet'], file_index=0, file_name='Monster - Chapter 11.mkv',
                    stream_url=local_http_url, delete_file=True,
                )
            finally:
                srv.shutdown()
                srv.server_close()

    def test_episode_options_op_ed_combos_and_separate_target_merge(self):
        from anime.services import downloader

        def find_widgets_by_id(root):
            found = {}
            stack = [root]
            while stack:
                w = stack.pop()
                if isinstance(w, Gtk.Buildable):
                    wid = Gtk.Buildable.get_buildable_id(w)
                    if wid:
                        found[wid] = w
                if hasattr(w, 'get_content'):
                    c = w.get_content()
                    if c is not None:
                        stack.append(c)
                if hasattr(w, 'get_titlebar') and callable(w.get_titlebar):
                    tb = w.get_titlebar()
                    if tb is not None:
                        stack.append(tb)
                if hasattr(w, 'get_first_child'):
                    child = w.get_first_child()
                    while child is not None:
                        stack.append(child)
                        child = child.get_next_sibling()
                if isinstance(w, Gtk.Frame) and w.get_child() is not None:
                    stack.append(w.get_child())
            return found

        def flush():
            ctx = GLib.MainContext.default()
            for _ in range(5):
                while ctx.pending():
                    ctx.iteration(False)
                time.sleep(0.01)

        fake_probe = {
            'subtitle_tracks': [
                {'sid': 1, 'subtitle_index': 0, 'codec': 'subrip', 'lang': 'por', 'title': 'PT-BR', 'is_text': True},
            ],
            'chapters': [
                {'title': 'Chapter 01', 'start': 0.0, 'end': 90.0},
                {'title': 'Opening', 'start': 90.0, 'end': 180.0, 'role': 'op'},
                {'title': 'Chapter 03', 'start': 180.0, 'end': 1320.0},
                {'title': 'Ending', 'start': 1320.0, 'end': 1410.0, 'role': 'ed'},
            ],
            'op_chapter': {'title': 'Opening', 'start': 90.0, 'end': 180.0, 'role': 'op'},
            'ed_chapter': {'title': 'Ending', 'start': 1320.0, 'end': 1410.0, 'role': 'ed'},
        }
        stream_url = 'https://archive.org/download/monster/Monster%20-%20Chapter%2014.mkv'
        item = {'title': 'Monster - Chapter 14.mkv', 'stream_url': stream_url}

        with tempfile.TemporaryDirectory() as home, \
                patch.object(Path, 'home', return_value=Path(home)), \
                patch('anime.services.media_probe.probe_media', return_value=fake_probe), \
                patch('anime.services.lastfm.episode_themes_by_role', return_value={}):
            self.app.open_episode_options(
                item,
                use_current_anime=True,
                file_name='Monster - Chapter 14.mkv',
                episode_number=14,
                stream_url=stream_url,
            )
            flush()
            win = self.app.episode_options_window
            self.assertIsNotNone(win)
            widgets = find_widgets_by_id(win)

            op_combo = widgets['op_chapter_combo']
            ed_combo = widgets['ed_chapter_combo']
            target_op = widgets['target_op_btn']
            target_ed = widgets['target_ed_btn']
            editor = widgets['op_timing_text']
            apply_btn = widgets['use_custom_sub_button']
            footer_lbl = widgets['footer_status_label']

            self.assertEqual(op_combo.get_selected(), 2)
            self.assertEqual(ed_combo.get_selected(), 4)

            # Apply ED relative SRT first — must shift by ED's 1320s, not OP's 90s
            target_ed.set_active(True)
            flush()
            editor.get_buffer().set_text('1\n00:00:02,000 --> 00:00:06,000\n{\\an8}For the love of life\nPelo amor à vida\n')
            apply_btn.emit('clicked')
            flush()

            dl_hash = downloader.episode_download_hash(file_name='Monster - Chapter 14.mkv', stream_url=stream_url)
            srt_path = downloader.find_custom_subtitle(file_name='Monster - Chapter 14.mkv', stream_url=stream_url)
            self.assertIsNotNone(srt_path)
            ed_written = srt_path.read_text(encoding='utf-8')
            self.assertIn('00:22:02,000 --> 00:22:06,000', ed_written)
            self.assertNotIn('00:01:32,000', ed_written)

            # Now apply OP — both OP and ED must stay combined in the same custom .srt
            target_op.set_active(True)
            flush()
            editor.get_buffer().set_text('1\n00:00:01,500 --> 00:00:04,000\n{\\an8}Grain\nGrão\n')
            apply_btn.emit('clicked')
            flush()

            merged = srt_path.read_text(encoding='utf-8')
            self.assertIn('00:01:31,500 --> 00:01:34,000', merged)
            self.assertIn('00:22:02,000 --> 00:22:06,000', merged)
            self.assertIn('{\\an8}For the love of life', merged)
            self.assertIn('OP + ED', footer_lbl.get_text())
            self.assertTrue(dl_hash)
            win.close()
            flush()

    def test_episode_options_local_file_delayed_probe_preserves_detected_op_ed(self):
        fake_probe = {
            'subtitle_tracks': [
                {'sid': 1, 'subtitle_index': 0, 'codec': 'subrip', 'lang': 'por', 'title': 'PT-BR', 'is_text': True},
            ],
            'chapters': [
                {'title': 'Chapter 07', 'start': 0.0, 'end': 36.0, 'duration': 36.0},
                {'title': 'Chapter 08', 'start': 36.0, 'end': 121.5, 'duration': 85.5, 'role': 'op'},
                {'title': 'Chapter 09', 'start': 121.5, 'end': 705.0, 'duration': 583.5},
                {'title': 'Chapter 11', 'start': 1346.9, 'end': 1418.4, 'duration': 71.5, 'role': 'ed'},
            ],
        }
        fake_probe['op_chapter'] = fake_probe['chapters'][1]
        fake_probe['ed_chapter'] = fake_probe['chapters'][3]

        def flush(rounds=5):
            ctx = GLib.MainContext.default()
            for _ in range(rounds):
                while ctx.pending():
                    ctx.iteration(False)
                time.sleep(0.015)

        def collect_widgets(root):
            found = {}
            stack = [root]
            while stack:
                w = stack.pop()
                if isinstance(w, Gtk.Buildable):
                    wid = Gtk.Buildable.get_buildable_id(w)
                    if wid:
                        found[wid] = w
                for attr in ('get_content', 'get_titlebar', 'get_child'):
                    if hasattr(w, attr):
                        c = getattr(w, attr)()
                        if c is not None:
                            stack.append(c)
                if hasattr(w, 'get_first_child'):
                    ch = w.get_first_child()
                    while ch is not None:
                        stack.append(ch)
                        ch = ch.get_next_sibling()
            return found

        probe_calls = []

        def slow_probe(*args, **kwargs):
            probe_calls.append(args[0])
            time.sleep(0.15)
            return fake_probe

        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            mkv = Path(home) / 'Monster - Chapter 14.mkv'
            mkv.write_bytes(b'x')
            url = 'https://archive.org/download/monster/Monster%20-%20Chapter%2014.mkv'
            with patch('anime.services.media_probe.probe_media', side_effect=slow_probe), \
                    patch('anime.services.lastfm.episode_themes_by_role', return_value={}), \
                    patch.object(self.app, 'find_downloaded_episode', return_value=mkv):
                self.app.open_episode_options(
                    {'title': 'Monster - Chapter 14.mkv', 'stream_url': url},
                    use_current_anime=True,
                    file_name='Monster - Chapter 14.mkv',
                    episode_number=14,
                    stream_url=url,
                )
                flush(rounds=20)
                win = self.app.episode_options_window
                widgets = collect_widgets(win)
                self.assertEqual(len(probe_calls), 1)
                self.assertEqual(widgets['op_chapter_combo'].get_selected(), 2)
                self.assertEqual(widgets['ed_chapter_combo'].get_selected(), 4)
                self.assertEqual(widgets['op_start_entry'].get_text(), '00:36')
                self.assertEqual(widgets['op_end_entry'].get_text(), '02:01.500')
                self.assertEqual(widgets['ed_start_entry'].get_text(), '22:26.900')
                self.assertEqual(widgets['ed_end_entry'].get_text(), '23:38.400')
                widgets['target_ed_btn'].set_active(True)
                flush()
                self.assertIn('22:26.900 → 23:38.400', widgets['target_window_label'].get_text())
                win.close()
                flush()

    def test_episode_options_remote_ai_prompt_shows_step_loading_feedback(self):
        fake_probe = {
            'subtitle_tracks': [
                {'sid': 1, 'subtitle_index': 0, 'codec': 'subrip', 'language': 'por', 'title': 'PT-BR', 'is_text': True},
            ],
            'chapters': [
                {'title': 'Opening', 'start': 90.0, 'end': 180.0, 'duration': 90.0, 'role': 'op'},
            ],
        }
        fake_probe['op_chapter'] = fake_probe['chapters'][0]

        def flush(rounds=4):
            ctx = GLib.MainContext.default()
            for _ in range(rounds):
                while ctx.pending():
                    ctx.iteration(False)
                time.sleep(0.015)

        def collect_widgets(root):
            found = {}
            stack = [root]
            while stack:
                w = stack.pop()
                if isinstance(w, Gtk.Buildable):
                    wid = Gtk.Buildable.get_buildable_id(w)
                    if wid:
                        found[wid] = w
                for attr in ('get_content', 'get_titlebar', 'get_child'):
                    if hasattr(w, attr):
                        c = getattr(w, attr)()
                        if c is not None:
                            stack.append(c)
                if hasattr(w, 'get_first_child'):
                    ch = w.get_first_child()
                    while ch is not None:
                        stack.append(ch)
                        ch = ch.get_next_sibling()
            return found

        observed_stages = []
        stage_gate = threading.Event()
        finish_gate = threading.Event()
        url = 'https://archive.org/download/monster/Monster%20-%20Chapter%2014.mkv'

        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            wav_path = Path(home) / 'op.wav'

            def slow_extract(src, start, end, dest):
                wav_path.write_bytes(b'RIFF0000WAVE')
                stage_gate.wait(timeout=2.0)
                return wav_path

            def fake_songrec(path):
                return {'title': 'Grain', 'artist': 'Kuniaki Haishima', 'label': 'Grain — Kuniaki Haishima'}

            def fake_timing_report(*args, **kwargs):
                cb = kwargs.get('on_stage')
                if cb:
                    cb('silence_detect', None)
                finish_gate.wait(timeout=2.0)
                return {
                    'srt_text': '1\n00:00:01,000 --> 00:00:05,000\n[OP Linha 1]\n',
                }

            with patch('anime.services.media_probe.probe_media', return_value=fake_probe), \
                    patch('anime.services.lastfm.episode_themes_by_role', return_value={}), \
                    patch('anime.services.media_probe.find_songrec', return_value='/usr/bin/songrec'), \
                    patch('anime.services.media_probe.extract_audio_segment', side_effect=slow_extract), \
                    patch('anime.services.media_probe.identify_song_with_songrec', side_effect=fake_songrec), \
                    patch('anime.services.media_probe.build_segment_timing_report', side_effect=fake_timing_report), \
                    patch.object(self.app, 'find_downloaded_episode', return_value=None):
                self.app.open_episode_options(
                    {'title': 'Monster - Chapter 14.mkv', 'stream_url': url},
                    use_current_anime=True,
                    file_name='Monster - Chapter 14.mkv',
                    episode_number=14,
                    stream_url=url,
                )
                flush(rounds=8)
                win = self.app.episode_options_window
                widgets = collect_widgets(win)
                loading_box = widgets['op_loading_box']
                stage_lbl = widgets['op_loading_stage_label']
                detail_lbl = widgets['op_loading_detail_label']
                prompt_btn = widgets['copy_ai_prompt_button']
                editor = widgets['op_timing_text']

                self.assertFalse(loading_box.get_visible())
                prompt_btn.emit('clicked')
                flush(rounds=3)

                self.assertTrue(loading_box.get_visible())
                self.assertFalse(prompt_btn.get_sensitive())
                observed_stages.append(stage_lbl.get_text())
                self.assertTrue(
                    ('1/3' in stage_lbl.get_text()) and (
                        'remoto' in stage_lbl.get_text() or 'remote' in stage_lbl.get_text()
                    ),
                    stage_lbl.get_text(),
                )
                self.assertTrue(
                    'não baixado' in detail_lbl.get_text().lower() or 'not downloaded' in detail_lbl.get_text().lower(),
                    detail_lbl.get_text(),
                )

                stage_gate.set()
                flush(rounds=5)
                observed_stages.append(stage_lbl.get_text())
                self.assertTrue('3/3' in stage_lbl.get_text() or '2/3' in stage_lbl.get_text(), stage_lbl.get_text())

                finish_gate.set()
                flush(rounds=8)
                self.assertFalse(loading_box.get_visible())
                self.assertTrue(prompt_btn.get_sensitive())
                buf = editor.get_buffer()
                text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True)
                self.assertIn('[OP Linha 1]', text)
                self.assertIn('Grain — Kuniaki Haishima', widgets['op_timing_info_label'].get_text())
                win.close()
                flush()

    def test_episode_options_ed_overlay_keeps_embedded_episode_subtitles_active(self):
        from anime.services import downloader

        fake_probe = {
            'subtitle_tracks': [
                {'sid': 1, 'subtitle_index': 0, 'codec': 'ass', 'language': 'eng', 'title': 'ENG', 'is_default': False, 'is_text': True},
                {'sid': 2, 'subtitle_index': 1, 'codec': 'ass', 'language': 'por', 'title': 'PT-BR', 'is_default': False, 'is_text': True},
            ],
            'chapters': [
                {'title': 'Chapter 01', 'start': 0.0, 'end': 90.0, 'duration': 90.0},
                {'title': 'Ending', 'start': 1320.0, 'end': 1410.0, 'duration': 90.0, 'role': 'ed'},
            ],
            'op_chapter': None,
        }
        fake_probe['ed_chapter'] = fake_probe['chapters'][1]

        def flush(rounds=6):
            ctx = GLib.MainContext.default()
            for _ in range(rounds):
                while ctx.pending():
                    ctx.iteration(False)
                time.sleep(0.015)

        def collect_widgets(root):
            found = {}
            stack = [root]
            while stack:
                w = stack.pop()
                if isinstance(w, Gtk.Buildable):
                    wid = Gtk.Buildable.get_buildable_id(w)
                    if wid:
                        found[wid] = w
                for attr in ('get_content', 'get_titlebar', 'get_child'):
                    if hasattr(w, attr):
                        c = getattr(w, attr)()
                        if c is not None:
                            stack.append(c)
                if hasattr(w, 'get_first_child'):
                    ch = w.get_first_child()
                    while ch is not None:
                        stack.append(ch)
                        ch = ch.get_next_sibling()
            return found

        stream_url = 'https://archive.org/download/monster/Monster%20-%20Chapter%2014.mkv'
        item = {'title': 'Monster - Chapter 14.mkv', 'stream_url': stream_url}

        with tempfile.TemporaryDirectory() as home, \
                patch.object(Path, 'home', return_value=Path(home)), \
                patch('anime.services.media_probe.probe_media', return_value=fake_probe), \
                patch('anime.services.lastfm.episode_themes_by_role', return_value={}):
            self.app.open_episode_options(
                item,
                use_current_anime=True,
                file_name='Monster - Chapter 14.mkv',
                episode_number=14,
                stream_url=stream_url,
            )
            flush()
            win = self.app.episode_options_window
            widgets = collect_widgets(win)
            widgets['target_ed_btn'].set_active(True)
            flush()
            widgets['op_timing_text'].get_buffer().set_text('1\n00:00:02,000 --> 00:00:06,000\nFor the love of life\n')
            widgets['use_custom_sub_button'].emit('clicked')
            flush()

            rec = downloader.find_custom_subtitle_record(file_name='Monster - Chapter 14.mkv', stream_url=stream_url)
            self.assertIsNotNone(rec)
            custom_srt = rec[0]
            self.assertEqual(rec[1].get('subtitle_sid'), 2)
            self.assertTrue(downloader.is_segment_custom_subtitle(custom_srt))

            # Playing directly from the episode row (subtitle_sid=None, subtitle_file=None) must keep embedded sid=2 PRIMARY
            # and mount the OP/ED .srt as SECONDARY so episode dialogue is preserved.
            with patch('anime.ui.results_ui.subprocess.Popen') as mock_popen, \
                    patch('anime.ui.results_ui.shutil.which', return_value='/usr/bin/mpv'):
                proc = mock_popen.return_value
                proc.poll.return_value = None
                proc.wait.return_value = 0
                proc.stdout = None
                proc.returncode = 0
                self.app._loading_direct_url = None
                self.app.play_item(
                    item,
                    file_name='Monster - Chapter 14.mkv',
                    stream_url=stream_url,
                    use_local=False,
                )
                cmd = mock_popen.call_args.args[0]
                self.assertIn('--sid=2', cmd)
                self.assertIn(f'--sub-file={custom_srt}', cmd)
                self.assertIn('--secondary-sid=auto', cmd)
                self.assertIn('--secondary-sub-pos=100', cmd)
                self.assertIn('--secondary-sub-ass-override=no', cmd)

            win.close()
            flush()

    def test_episode_options_torrent_magnet_probes_ai_prompt_and_releases_bridge(self):
        fake_probe = {
            'subtitle_tracks': [
                {'sid': 1, 'subtitle_index': 0, 'codec': 'ass', 'lang': 'eng', 'title': 'English', 'is_text': True},
            ],
            'chapters': [
                {'title': 'Opening', 'start': 90.0, 'end': 180.0, 'duration': 90.0, 'role': 'op'},
            ],
        }
        fake_probe['op_chapter'] = fake_probe['chapters'][0]

        def flush(rounds=5):
            ctx = GLib.MainContext.default()
            for _ in range(rounds):
                while ctx.pending():
                    ctx.iteration(False)
                time.sleep(0.015)

        def collect_widgets(root):
            found = {}
            stack = [root]
            while stack:
                w = stack.pop()
                if isinstance(w, Gtk.Buildable):
                    wid = Gtk.Buildable.get_buildable_id(w)
                    if wid:
                        found[wid] = w
                for attr in ('get_content', 'get_titlebar', 'get_child'):
                    if hasattr(w, attr):
                        c = getattr(w, attr)()
                        if c is not None:
                            stack.append(c)
                if hasattr(w, 'get_first_child'):
                    ch = w.get_first_child()
                    while ch is not None:
                        stack.append(ch)
                        ch = ch.get_next_sibling()
            return found

        magnet = 'magnet:?xt=urn:btih:nyatorrent04'
        bridge_url = 'http://127.0.0.1:46666/video'
        copied = []

        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            audio_wav = Path(home) / 'Monster_OP.wav'
            audio_wav.write_bytes(b'RIFFdemo')
            fake_report = {
                'duration': 90.0,
                'start_srt': '00:01:30,000',
                'end_srt': '00:03:00,000',
                'existing_sub_track': {'subtitle_index': 0, 'language': 'eng', 'title': 'English'},
                'relative_cues': [],
                'audio_segments': [],
                'srt_text': '1\n00:00:00,000 --> 00:00:05,000\n[Legenda]\n',
            }
            with (
                patch('anime.services.torrent.acquire_torrent_stream_url', return_value=bridge_url) as mock_acq,
                patch('anime.services.torrent.release_torrent_stream') as mock_rel,
                patch('anime.services.media_probe.probe_media', return_value=fake_probe) as mock_probe,
                patch('anime.services.media_probe.extract_audio_segment', return_value=audio_wav) as mock_audio,
                patch('anime.services.media_probe.find_songrec', return_value='/usr/bin/songrec'),
                patch('anime.services.media_probe.identify_song_with_songrec', return_value={'label': 'Kuniaki Haishima - Grain'}),
                patch('anime.services.media_probe.build_segment_timing_report', return_value=fake_report) as mock_report,
                patch('anime.services.lastfm.episode_themes_by_role', return_value={}),
                patch.object(Gdk.Clipboard, 'set', side_effect=lambda *args: copied.append(args[-1])),
                patch.object(self.app, 'find_downloaded_episode', return_value=None),
            ):
                self.app.open_episode_options(
                    {'title': '[Group] Monster - 04.mkv', 'magnet': magnet, 'file_index': 4},
                    use_current_anime=True,
                    file_index=4,
                    file_name='[Group] Monster - 04.mkv',
                    episode_number=4,
                )
                flush(rounds=20)
                win = self.app.episode_options_window
                widgets = collect_widgets(win)

                mock_acq.assert_called_once()
                self.assertEqual(mock_acq.call_args.args[:2], (magnet, 4))
                mock_probe.assert_called_once_with(bridge_url)
                self.assertEqual(widgets['op_chapter_combo'].get_selected(), 1)
                self.assertTrue(widgets['subtitle_track_dropdown'].get_sensitive())
                self.assertTrue(widgets['copy_ai_prompt_button'].get_sensitive())

                widgets['copy_ai_prompt_button'].emit('clicked')
                flush(rounds=20)

                self.assertEqual(mock_audio.call_args.args[0], bridge_url)
                self.assertEqual(mock_report.call_args.args[0], bridge_url)
                self.assertEqual(len(copied), 1)
                self.assertIn('Grain', copied[0])

                win.close()
                flush()
                mock_rel.assert_called_once()
                self.assertEqual(mock_rel.call_args.args[:2], (magnet, 4))

    def test_live_control_copy_file_to_clipboard_sets_gdk_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / 'Heavenly - OP.wav'
            wav.write_bytes(b'RIFFdemo')
            set_calls = []
            clipboard = self.app.window.get_clipboard()
            with patch.object(clipboard, 'set_content', side_effect=set_calls.append):
                res = self.app._execute_live_control_on_main('copy_file_to_clipboard', {'file_path': str(wav)})
            self.assertTrue(res['copied'])
            self.assertEqual(res['method'], 'gtk')
            self.assertEqual(res['file_name'], 'Heavenly - OP.wav')
            self.assertEqual(len(set_calls), 1)
            self.assertIsInstance(set_calls[0], Gdk.ContentProvider)

    def test_play_item_keeps_overlay_sub_file_when_explicit_subtitle_sid_passed(self):
        import json as _json
        from anime.services import downloader

        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            mkv = Path(home) / '[Erai-raws] Tengoku Daimakyou - 13.mkv'
            mkv.write_bytes(b'mkv-bytes')
            custom_srt = Path(home) / 'Tengoku Daimakyou - 13 - legenda.srt'
            custom_srt.write_text('1\n00:00:05,000 --> 00:00:09,000\n{\\an8}innocent arrogance\n', encoding='utf-8')
            Path(f'{custom_srt}.parts.json').write_text(
                _json.dumps({'op': custom_srt.read_text(encoding='utf-8')}),
                encoding='utf-8',
            )
            magnet = 'magnet:?xt=urn:btih:tengoku13'
            downloader.register_custom_subtitle(
                custom_srt,
                magnet=magnet,
                file_index=12,
                file_name=mkv.name,
                subtitle_sid=2,
            )

            with (
                patch('anime.ui.results_ui.subprocess.Popen') as mock_popen,
                patch('anime.ui.results_ui.shutil.which', return_value='/usr/bin/mpv'),
            ):
                proc = mock_popen.return_value
                proc.poll.return_value = None
                proc.wait.return_value = 0
                proc.stdout = None
                proc.returncode = 0

                # Simulate MCP play_episode passing explicit subtitle_sid=2 + file_path
                live_res = self.app._execute_live_control_on_main('play_episode', {
                    'file_path': str(mkv),
                    'magnet': magnet,
                    'file_index': 12,
                    'file_name': mkv.name,
                    'subtitle_sid': 2,
                    'use_local': True,
                })
                self.assertTrue(live_res['playing'])
                self.assertTrue(live_res['custom_subtitle_attached'])
                self.assertTrue(live_res['is_overlay'])
                cmd = mock_popen.call_args.args[0]
                self.assertIn('--sid=2', cmd)
                self.assertIn(f'--sub-file={custom_srt}', cmd)
                self.assertIn('--secondary-sid=auto', cmd)
                self.assertIn('--secondary-sub-pos=100', cmd)
                self.assertIn('--secondary-sub-ass-override=no', cmd)

            # Same check for non-downloaded torrent stream path when subtitle_sid=2 is passed explicitly
            with (
                patch('anime.services.torrent.find_streamer_executable', return_value='/usr/bin/anime-stream'),
                patch('anime.ui.results_ui.subprocess.Popen') as mock_popen,
                patch('anime.ui.results_ui.shutil.which', return_value='/usr/bin/mpv'),
            ):
                proc = mock_popen.return_value
                proc.poll.return_value = None
                proc.wait.return_value = 0
                proc.stdout = None
                proc.returncode = 0
                self.app.play_item(
                    {'title': mkv.name, 'magnet': magnet},
                    use_current_anime=False,
                    file_index=12,
                    file_name=mkv.name,
                    subtitle_sid=2,
                    use_local=False,
                )
                env = mock_popen.call_args.kwargs['env']
                self.assertEqual(env['ANIME_NYAA_SUBTITLE_FILE'], str(custom_srt))
                self.assertEqual(env['ANIME_NYAA_SUBTITLE_SID'], '2')
                self.assertEqual(env['ANIME_NYAA_SECONDARY_SID'], 'auto')

    def test_multi_mpv_concurrent_sessions_ipc_loading_and_selective_stop(self):
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            mkv = Path(home) / 'Show - 01.mkv'
            mkv.write_bytes(b'mkv')
            magnet = 'magnet:?xt=urn:btih:sg0'

            procs = []

            def _make_proc(*_args, **_kwargs):
                class _FakeProc:
                    def __init__(self, pid):
                        self.pid = pid
                        self.stdout = None
                        self.returncode = 0
                        self._done = threading.Event()

                    def poll(self):
                        return 0 if self._done.is_set() else None

                    def wait(self, timeout=None):
                        self._done.wait(timeout=timeout if timeout is not None else 5.0)
                        return 0

                    def terminate(self):
                        self._done.set()

                p = _FakeProc(50000 + len(procs))
                procs.append(p)
                return p

            with (
                patch('anime.services.torrent.find_streamer_executable', return_value='/usr/bin/anime-stream'),
                patch('anime.ui.results_ui.subprocess.Popen', side_effect=_make_proc) as mock_popen,
                patch('anime.ui.results_ui.shutil.which', return_value='/usr/bin/mpv'),
                patch('anime.application.os.killpg', side_effect=OSError('no pgid in test')),
            ):
                res1 = self.app._dispatch_live_control('play_episode', {
                    'file_path': str(mkv),
                    'file_name': mkv.name,
                    'episode_number': 1,
                })
                res2 = self.app._dispatch_live_control('play_episode', {
                    'magnet': magnet,
                    'file_index': 22,
                    'file_name': 'Steins;Gate 0 - 23.mkv',
                    'episode_number': 23,
                    'use_local': False,
                })
                sid1 = res1['session_id']
                sid2 = res2['session_id']
                self.assertNotEqual(sid1, sid2)
                self.assertEqual(res2['active_players_count'], 2)

                # Torrent launch must inherit the exact pre-assigned IPC socket
                torrent_env = mock_popen.call_args_list[1].kwargs['env']
                self.assertEqual(torrent_env['ANIME_NYAA_IPC_SOCKET'], res2['ipc_socket'])
                self.assertNotEqual(res1['ipc_socket'], res2['ipc_socket'])

                # Dismissing the 4s UI banner must NOT drop self.playback_process
                self.app.dismiss_playback_status(sid2)
                self.assertIsNotNone(self.app.playback_process)

                # Before socket binds on disk, get_state clearly reports phase='loading', ipc_ready=False
                state_loading = self.app._dispatch_live_control('get_state', {})
                self.assertEqual(state_loading['player_count'], 2)
                p2_loading = next(p for p in state_loading['players'] if p['session_id'] == sid2)
                self.assertEqual(p2_loading['phase'], 'loading')
                self.assertFalse(p2_loading['ipc_ready'])
                self.assertIn('loading_note', p2_loading)

                # player_control while loading gives clear loading message instead of 'no mpv active'
                with self.assertRaises(RuntimeError) as ctx:
                    self.app._dispatch_live_control('player_control', {
                        'action': 'pause',
                        'session_id': sid2,
                        'wait_seconds': 0,
                    })
                self.assertIn('ainda está carregando', str(ctx.exception))

                # Once sockets exist, both sessions report live IPC status independently
                Path(res1['ipc_socket']).write_text('', encoding='ascii')
                Path(res2['ipc_socket']).write_text('', encoding='ascii')
                with (
                    patch('anime.application.app_control.send_mpv_ipc_command', return_value=None) as mock_ipc_cmd,
                    patch('anime.application.app_control.query_mpv_status', return_value={'paused': True, 'position': 42.0, 'sid': 2}),
                ):
                    paused_1 = self.app._dispatch_live_control('player_control', {'action': 'pause', 'session_id': sid1})
                    self.assertEqual(paused_1['session_id'], sid1)
                    self.assertEqual(mock_ipc_cmd.call_args.args[0], res1['ipc_socket'])

                    # Close only session 1; session 2 stays alive
                    stop1 = self.app._dispatch_live_control('player_control', {'action': 'stop', 'session_id': sid1})
                    self.assertTrue(stop1['stopped'])
                    self.assertEqual(stop1['remaining_players'], 1)
                    self.assertEqual(procs[0].poll(), 0)
                    self.assertIsNone(procs[1].poll())

                    # Close remaining sessions via stop_all
                    stop_all = self.app._dispatch_live_control('player_control', {'action': 'stop_all'})
                    self.assertTrue(stop_all['stopped'])
                    self.assertEqual(stop_all['remaining_players'], 0)
                    self.assertEqual(procs[1].poll(), 0)

    @staticmethod
    def _flush_gtk():
        ctx = GLib.MainContext.default()
        for _ in range(10):
            if not ctx.pending():
                break
            ctx.iteration(False)

    def _registered_app(self):
        app = AnimeApp(smoke=True)
        app.register()
        app.do_activate()
        self._flush_gtk()
        return app

    def test_keyboard_actions_navigation_tabs_sidebar_and_alt_arrows(self):
        app = self._registered_app()
        try:
            self.assertIn('<Control>k', app.get_accels_for_action('win.focus-global-search'))
            self.assertIn('<Alt>Up', app.get_accels_for_action('win.prev-tab'))
            self.assertIn('<Alt>Down', app.get_accels_for_action('win.next-tab'))
            self.assertIn('F1', app.get_accels_for_action('app.shortcuts'))

            with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
                app.window.activate_action('win.nav-catalog', None)
                self.assertEqual(app.stack.get_visible_child_name(), 'catalog')

                # Catalog load-more via win.load-more and single-key M
                with patch.object(app, 'load_more') as mock_more:
                    app.window.activate_action('win.load-more', None)
                    self.assertTrue(app.handle_main_window_key(Gdk.KEY_m))
                    self.assertEqual(mock_more.call_count, 2)

                # Alt+Down / Alt+Up cycle vertical top-level sections when outside anime page
                app.window.activate_action('win.next-tab', None)
                self.assertEqual(app.stack.get_visible_child_name(), 'my-list')
                app.window.activate_action('win.next-tab', None)
                self.assertEqual(app.stack.get_visible_child_name(), 'history')
                app.window.activate_action('win.prev-tab', None)
                self.assertEqual(app.stack.get_visible_child_name(), 'my-list')

                # Sidebar toggle action
                initial_sidebar = app.sidebar_toggle.get_active()
                app.window.activate_action('win.toggle-sidebar', None)
                self.assertNotEqual(app.sidebar_toggle.get_active(), initial_sidebar)
                app.window.activate_action('win.toggle-sidebar', None)
                self.assertEqual(app.sidebar_toggle.get_active(), initial_sidebar)

                # Anime page tab actions + Alt+Up/Alt+Down cycling
                app.open_anime(self.sample_anime)
                self.assertEqual(app.anime_tabs.get_visible_child_name(), 'episodes')
                app.window.activate_action('win.next-tab', None)
                self.assertEqual(app.anime_tabs.get_visible_child_name(), 'batches')
                app.window.activate_action('win.prev-tab', None)
                self.assertEqual(app.anime_tabs.get_visible_child_name(), 'episodes')
                app.window.activate_action('win.tab-batches', None)
                self.assertEqual(app.anime_tabs.get_visible_child_name(), 'batches')
                app.window.activate_action('win.tab-episodes', None)
                self.assertEqual(app.anime_tabs.get_visible_child_name(), 'episodes')
        finally:
            app.window.close()

    def test_keyboard_back_navigation_returns_to_origin_and_respects_search_focus(self):
        app = self._registered_app()
        try:
            with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
                app.window.present()
                self._flush_gtk()
                app.open_anime(self.sample_anime, origin='my-list')
                with patch.object(app, 'search_releases'):
                    app.search_episode(2)
                self.assertEqual(app.episode_tab_stack.get_visible_child_name(), 'results')

                # Focus search entry: first Escape blurs focus without leaving results
                app.release_query.set_text('1080p')
                app.release_query.grab_focus()
                self._flush_gtk()
                self.assertIsNotNone(app.window.get_focus())
                self.assertTrue(app.handle_main_window_key(Gdk.KEY_Escape))
                self.assertEqual(app.episode_tab_stack.get_visible_child_name(), 'results')

                # Second Escape from results returns to episodes
                self.assertTrue(app.handle_main_window_key(Gdk.KEY_Escape))
                self.assertEqual(app.episode_tab_stack.get_visible_child_name(), 'episodes')

                # Escape from anime root returns to origin ('my-list')
                self.assertTrue(app.handle_main_window_key(Gdk.KEY_Escape))
                self.assertEqual(app.stack.get_visible_child_name(), 'my-list')
        finally:
            app.window.close()

    def test_keyboard_text_guard_and_focused_row_actions(self):
        app = self._registered_app()
        try:
            with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
                app.window.present()
                self._flush_gtk()
                # Guard: single-character shortcuts must not steal keys while typing in SearchEntry
                app.open_anime(self.sample_anime, origin='catalog')
                app.episode_search.grab_focus()
                self._flush_gtk()
                self.assertIsNotNone(app.window.get_focus())
                self.assertFalse(app.handle_main_window_key(Gdk.KEY_w))
                self.assertFalse(app.handle_main_window_key(Gdk.KEY_slash))
                self.assertFalse(app.handle_main_window_key(Gdk.KEY_question))

                # Clear SearchEntry via Escape -> shifts focus to episode list
                app.episode_search.set_text('01')
                self.assertTrue(app.handle_main_window_key(Gdk.KEY_Escape))
                self.assertEqual(app.episode_search.get_text(), '')

                # Focused episode row: W toggles watched, J/K navigates rows
                row0 = app.episode_list.get_row_at_index(0)
                row0.grab_focus()
                self._flush_gtk()
                self.assertIs(app.window.get_focus(), row0)
                self.assertTrue(app.handle_main_window_key(Gdk.KEY_w))
                self.assertIn(1, app.watched_episodes)
                self.assertTrue(app.handle_main_window_key(Gdk.KEY_w))
                self.assertNotIn(1, app.watched_episodes)

                self.assertTrue(app.handle_main_window_key(Gdk.KEY_j))
                self.assertIs(app.window.get_focus(), app.episode_list.get_row_at_index(1))
                self.assertTrue(app.handle_main_window_key(Gdk.KEY_k))
                self.assertIs(app.window.get_focus(), row0)

                # Release list: O opens options, D triggers download
                app.episode_tab_stack.set_visible_child_name('results')
                release = {'title': 'Rel 1', 'size': '1 GB', 'seeders': '5', 'leechers': '1', 'downloads': '10', 'magnet': 'magnet:?xt=urn:btih:abc'}
                app.finish_releases([release], None)
                rel_row = app.release_list.get_row_at_index(0)
                rel_row.grab_focus()
                self._flush_gtk()
                with (
                    patch.object(app, 'open_episode_options') as mock_opts,
                    patch.object(app, 'trigger_row_download') as mock_dl,
                ):
                    self.assertTrue(app.handle_main_window_key(Gdk.KEY_o))
                    mock_opts.assert_called_once_with(release)
                    self.assertTrue(app.handle_main_window_key(Gdk.KEY_d))
                    mock_dl.assert_called_once_with(release)

                # Batch list: F toggles favorite
                app.episode_tab_stack.set_visible_child_name('episodes')
                app.anime_tabs.set_visible_child_name('batches')
                batch = {'title': 'Batch 1', 'size': '10 GB', 'seeders': '3', 'leechers': '0', 'downloads': '20', 'magnet': 'magnet:?xt=urn:btih:def'}
                app.batch_results = [batch]
                app.render_batch_rows()
                batch_row = app.batch_list.get_row_at_index(0)
                batch_row.grab_focus()
                self._flush_gtk()
                with patch.object(app, 'toggle_batch_favorite') as mock_fav:
                    self.assertTrue(app.handle_main_window_key(Gdk.KEY_f))
                    mock_fav.assert_called_once_with(batch)

                # My List (grid view): Delete removes focused card
                from anime.storage import library, watch_progress
                library.toggle_anime(self.sample_anime)
                app.show_my_list()
                self.assertEqual(app.my_list_content_stack.get_visible_child_name(), 'grid')
                self.assertEqual(app.my_list_grid.get_valign(), Gtk.Align.START)
                self.assertFalse(app.my_list_grid.get_vexpand())
                grid_child = app.my_list_grid.get_child_at_index(0)
                card_btn = getattr(grid_child.get_child(), '_focus_target', None)
                card_btn.grab_focus()
                self._flush_gtk()
                self.assertTrue(app.handle_main_window_key(Gdk.KEY_Delete))
                self.assertEqual(len(library.load()['anime']), 0)
                self.assertEqual(app.my_list_content_stack.get_visible_child_name(), 'empty')

                # My List (list view + progress + filter): Delete removes focused row
                anime_with_progress = dict(self.sample_anime, episodes=12, averageScore=88, genres=['Drama', 'Action'])
                library.toggle_anime(anime_with_progress)
                watch_progress.set_watched(anime_with_progress['id'], [1, 2, 3], True)
                app.my_list_list_button.set_active(True)
                app.show_my_list()
                self.assertEqual(app.my_list_content_stack.get_visible_child_name(), 'list')
                app.my_list_search.set_text('zzzz-not-found')
                app.my_list_search.emit('search-changed')
                self._flush_gtk()
                self.assertEqual(app.my_list_content_stack.get_visible_child_name(), 'empty-filtered')
                app.clear_my_list_filters()
                app.my_list_search.emit('search-changed')
                self._flush_gtk()
                self.assertEqual(app.my_list_content_stack.get_visible_child_name(), 'list')
                lib_row = app.my_list_rows.get_row_at_index(0)
                lib_row.grab_focus()
                self._flush_gtk()
                self.assertTrue(app.handle_main_window_key(Gdk.KEY_Delete))
                self.assertEqual(len(library.load()['anime']), 0)
        finally:
            app.window.close()

    def test_shortcuts_window_and_modal_shortcuts(self):
        app = self._registered_app()
        try:
            with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
                # Open & close searchable Shortcuts window via app action
                app.activate_action('shortcuts', None)
                sw = app.shortcuts_window
                self.assertIsNotNone(sw)
                self.assertTrue(sw.get_visible())
                sw_ctrl = getattr(sw, '_modal_shortcut_controller', None)
                self.assertIsNotNone(sw_ctrl)
                handled = sw_ctrl.emit('key-pressed', Gdk.KEY_Escape, 0, Gdk.ModifierType(0))
                self.assertTrue(handled)
                self.assertIsNone(app.shortcuts_window)

                # Episode Options modal shortcuts: Alt+Down / Ctrl+3 / Escape
                ep_item = {'title': 'Ep 1', 'size': '500 MB', 'magnet': 'magnet:?xt=urn:btih:ep1'}
                with patch.object(app, '_refresh_episode_options_probe', create=True):
                    app.open_episode_options(ep_item)
                eo = app.episode_options_window
                self.assertIsNotNone(eo)
                self.assertTrue(eo.get_visible())
                eo_ctrl = getattr(eo, '_modal_shortcut_controller', None)
                self.assertIsNotNone(eo_ctrl)
                options_stack = eo.get_content().get_content()
                self.assertEqual(options_stack.get_visible_child_name(), 'download')
                self.assertTrue(eo_ctrl.emit('key-pressed', Gdk.KEY_Down, 0, Gdk.ModifierType.ALT_MASK))
                self.assertEqual(options_stack.get_visible_child_name(), 'chapters')
                self.assertTrue(eo_ctrl.emit('key-pressed', Gdk.KEY_3, 0, Gdk.ModifierType.CONTROL_MASK))
                self.assertEqual(options_stack.get_visible_child_name(), 'editor')
                self.assertTrue(eo_ctrl.emit('key-pressed', Gdk.KEY_Escape, 0, Gdk.ModifierType(0)))
                self.assertFalse(eo.get_visible())
        finally:
            app.window.close()

