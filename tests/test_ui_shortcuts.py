"""UI tests for keyboard shortcuts, My List grid/list views, row actions, and shortcuts dialog."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests.ui_test_helpers import HAS_GTK, Gdk, Gtk, flush_gtk, make_sample_anime, registered_app


@unittest.skipUnless(HAS_GTK, 'GTK display is not available in headless offline test environment')
class ShortcutsAndMyListUITests(unittest.TestCase):
    def setUp(self):
        self.sample_anime = make_sample_anime()

    def test_keyboard_actions_navigation_tabs_sidebar_and_alt_arrows(self):
        app = registered_app()
        try:
            self.assertIn('<Control>k', app.get_accels_for_action('win.focus-global-search'))
            self.assertIn('<Alt>Up', app.get_accels_for_action('win.prev-tab'))
            self.assertIn('<Alt>Down', app.get_accels_for_action('win.next-tab'))
            self.assertIn('F1', app.get_accels_for_action('app.shortcuts'))

            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home, patch.object(Path, 'home', return_value=Path(home)):
                app.window.activate_action('win.nav-catalog', None)
                self.assertEqual(app.stack.get_visible_child_name(), 'catalog')

                # Catalog load-more via win.load-more and single-key M
                with patch.object(app, 'load_more') as mock_more:
                    app.window.activate_action('win.load-more', None)
                    self.assertTrue(app.handle_main_window_key(Gdk.KEY_m))
                    self.assertEqual(mock_more.call_count, 2)

                # Alt+Down / Alt+Up cycle vertical top-level sections when outside anime page
                app.window.activate_action('win.next-tab', None)
                self.assertEqual(app.stack.get_visible_child_name(), 'popular')
                app.window.activate_action('win.next-tab', None)
                self.assertEqual(app.stack.get_visible_child_name(), 'my-list')
                app.window.activate_action('win.next-tab', None)
                self.assertEqual(app.stack.get_visible_child_name(), 'history')
                app.window.activate_action('win.prev-tab', None)
                self.assertEqual(app.stack.get_visible_child_name(), 'my-list')
                app.window.activate_action('win.prev-tab', None)
                self.assertEqual(app.stack.get_visible_child_name(), 'popular')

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
        app = registered_app()
        try:
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home, patch.object(Path, 'home', return_value=Path(home)):
                app.window.present()
                flush_gtk()
                app.open_anime(self.sample_anime, origin='my-list')
                with patch.object(app, 'search_releases'):
                    app.search_episode(2)
                self.assertEqual(app.episode_tab_stack.get_visible_child_name(), 'results')

                # Focus search entry: first Escape blurs focus without leaving results
                app.release_query.set_text('1080p')
                app.release_query.grab_focus()
                flush_gtk()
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
        app = registered_app()
        try:
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home, patch.object(Path, 'home', return_value=Path(home)):
                app.window.present()
                flush_gtk()
                # Guard: single-character shortcuts must not steal keys while typing in SearchEntry
                app.open_anime(self.sample_anime, origin='catalog')
                app.episode_search.grab_focus()
                flush_gtk()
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
                flush_gtk()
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
                from anime.services.sources import BatchItem

                app.episode_tab_stack.set_visible_child_name('results')
                release = BatchItem(title='Rel 1', size='1 GB', seeders='5', leechers='1', downloads='10', magnet='magnet:?xt=urn:btih:abc')
                app.finish_releases([release], None)
                rel_row = app.release_list.get_row_at_index(0)
                rel_row.grab_focus()
                flush_gtk()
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
                batch = BatchItem(title='Batch 1', size='10 GB', seeders='3', leechers='0', downloads='20', magnet='magnet:?xt=urn:btih:def')
                app.batch_results = [batch]
                app.render_batch_rows()
                batch_row = app.batch_list.get_row_at_index(0)
                batch_row.grab_focus()
                flush_gtk()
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
                flush_gtk()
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
                flush_gtk()
                self.assertEqual(app.my_list_content_stack.get_visible_child_name(), 'empty-filtered')
                app.clear_my_list_filters()
                app.my_list_search.emit('search-changed')
                flush_gtk()
                self.assertEqual(app.my_list_content_stack.get_visible_child_name(), 'list')
                lib_row = app.my_list_rows.get_row_at_index(0)
                lib_row.grab_focus()
                flush_gtk()
                self.assertTrue(app.handle_main_window_key(Gdk.KEY_Delete))
                self.assertEqual(len(library.load()['anime']), 0)
        finally:
            app.window.close()

    def test_shortcuts_window_and_modal_shortcuts(self):
        app = registered_app()
        try:
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home, patch.object(Path, 'home', return_value=Path(home)):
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


if __name__ == '__main__':
    unittest.main()
