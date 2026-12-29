"""UI tests for anime overview, episode rows, search traces, and catalog grid."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.ui_test_helpers import BaseUITestCase, GLib, Gtk


class OverviewAndCatalogLayoutTests(BaseUITestCase):
    def test_anime_overview_is_persistent_in_paned_start_child(self):
        self.assertIsNotNone(self.app.anime_paned.get_start_child())
        self.assertEqual(self.app.anime_paned.get_end_child(), self.app.anime_tabs)
        self.assertEqual(self.app.anime_tabs.get_visible_child_name(), 'episodes')
        self.assertEqual(self.app.episode_tab_stack.get_visible_child_name(), 'episodes')

    def test_episode_search_keeps_overview_visible(self):
        with patch.object(self.app, 'search_releases'):
            self.app.search_episode(1)
        self.assertEqual(self.app.stack.get_visible_child_name(), 'anime')
        self.assertEqual(self.app.anime_tabs.get_visible_child_name(), 'episodes')
        self.assertEqual(self.app.episode_tab_stack.get_visible_child_name(), 'results')
        self.assertIsNotNone(self.app.anime_paned.get_start_child())

    def test_episode_context_menu_updates_both_lists_with_filter(self):
        from anime.services.sources import BatchFile, BatchItem
        from anime.storage import watch_progress
        from anime.ui.i18n import tr

        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            self.app.populate_episodes(12)
            files = [BatchFile(name=f'Show - {n:02}.mkv', size='1 GB', index=n)
                     for n in range(1, 5)]
            self.app.finish_batch_episodes(files, None, BatchItem(title='Batch', magnet='magnet:?xt=urn:btih:ctx'))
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
        from anime.services.sources import BatchItem

        self.app.active_episode = None
        releases = [BatchItem(title='Release 1', size='1 GB', seeders='10', leechers='2', downloads='5', magnet='magnet:?')]
        self.app.finish_releases(releases, None)
        self.assertEqual(len(self.app.results), 1)

    def test_finish_releases_handles_valid_active_episode(self):
        from anime.services.sources import BatchItem

        self.app.active_episode = 1
        releases = [BatchItem(title='Release 1', size='1 GB', seeders='10', leechers='2', downloads='5', magnet='magnet:?')]
        self.app.finish_releases(releases, None)
        self.assertEqual(len(self.app.results), 1)

    def test_finish_releases_handles_special_markup_characters(self):
        from anime.services.sources import BatchItem

        self.app.active_episode = 1
        special_title = '1[喵萌奶茶屋&VCB-Studio] 夏日重现 / Summer Time Rendering <1080p>'
        releases = [BatchItem(title=special_title, size='1.3 GiB & fast', seeders='10', leechers='2', downloads='5', magnet='magnet:?')]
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

    def test_catalog_sliding_window_prunes_top_and_restores_on_scroll_up(self):
        from unittest.mock import MagicMock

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

        def first_card_tooltip():
            child = self.app.catalog_grid.get_first_child()
            return child.get_child().get_tooltip_text() if child is not None else None

        self.app.clear_list(self.app.catalog_grid)
        self.app.catalog_has_next = True
        self.app.catalog_page = 0
        self.app.busy = False

        # Load 3 pages of 40 items (120 total > _CATALOG_MAX_MOUNTED_CARDS).
        self.app.finish_catalog(make_rows(1, 40), {'hasNextPage': True}, None, '', 1, True)
        while GLib.MainContext.default().iteration(False):
            pass
        self.assertEqual(count_cards(), 40)
        self.assertEqual(self.app._catalog_window_start, 0)
        self.assertEqual(self.app._catalog_window_end, 40)

        self.app.finish_catalog(make_rows(41, 40), {'hasNextPage': True}, None, '', 2, False)
        while GLib.MainContext.default().iteration(False):
            pass

        self.app.finish_catalog(make_rows(81, 40), {'hasNextPage': True}, None, '', 3, False)
        while GLib.MainContext.default().iteration(False):
            pass

        # load_more buffers extra items without pruning top cards or pulling scroll down.
        self.assertEqual(len(self.app._catalog_items), 120)
        self.assertEqual(count_cards(), catalog_ui._CATALOG_MAX_MOUNTED_CARDS)
        self.assertEqual(count_cards(), len(self.app._catalog_mounted_cards))
        self.assertEqual(self.app._catalog_window_start, 0)
        self.assertEqual(self.app._catalog_window_end, catalog_ui._CATALOG_MAX_MOUNTED_CARDS)
        self.assertEqual(first_card_tooltip(), 'Anime 1')

        # Simulate scrolling near the bottom: buffered cards mount and top excess is trimmed.
        bottom_adj = MagicMock()
        bottom_adj.get_upper.return_value = 4000.0
        bottom_adj.get_page_size.return_value = 600.0
        bottom_adj.get_value.return_value = 3350.0
        self.app._update_catalog_window_for_scroll(bottom_adj, direction=1)
        self.assertGreater(self.app._catalog_window_start, 0)
        self.assertGreater(self.app._catalog_window_end, catalog_ui._CATALOG_MAX_MOUNTED_CARDS)
        self.assertLessEqual(count_cards(), catalog_ui._CATALOG_MAX_MOUNTED_CARDS)
        self.assertEqual(count_cards(), len(self.app._catalog_mounted_cards))
        self.assertEqual(
            first_card_tooltip(),
            f'Anime {self.app._catalog_window_start + 1}',
        )
        scrolled_end = self.app._catalog_window_end

        # Simulate scrolling back to the top: earlier cards return and bottom excess is trimmed.
        fake_adj = MagicMock()
        fake_adj.get_upper.return_value = 4000.0
        fake_adj.get_page_size.return_value = 600.0
        fake_adj.get_value.return_value = 0.0
        prev_start = self.app._catalog_window_start
        # Scrolling down (direction=1) near top must NOT prepend earlier cards.
        self.app._update_catalog_window_for_scroll(fake_adj, direction=1)
        self.assertEqual(self.app._catalog_window_start, prev_start)

        # Scrolling up (direction=-1) near top restores earlier cards and shifts smooth scroll.
        self.app._update_catalog_window_for_scroll(fake_adj, direction=-1)

        self.assertLess(self.app._catalog_window_start, prev_start)
        self.assertLess(self.app._catalog_window_end, scrolled_end)
        self.assertLessEqual(count_cards(), catalog_ui._CATALOG_MAX_MOUNTED_CARDS)
        self.assertEqual(count_cards(), len(self.app._catalog_mounted_cards))
        self.assertEqual(
            first_card_tooltip(),
            f'Anime {self.app._catalog_window_start + 1}',
        )

        # Detached widgets must ignore late cover completions.
        orphan_pic = Gtk.Picture()
        orphan_stack = Gtk.Stack()
        late_future = MagicMock()
        self.assertFalse(catalog_ui.CatalogUI.set_cover(orphan_pic, orphan_stack, late_future))
        late_future.result.assert_not_called()

    def test_catalog_load_more_at_bottom_advances_and_smooth_scrolls(self):
        from unittest.mock import MagicMock

        from anime.ui import catalog_ui

        def make_rows(start, count):
            return [
                {'id': idx, 'title': {'romaji': f'Anime {idx}'}, 'format': 'TV', 'seasonYear': 2025}
                for idx in range(start, start + count)
            ]

        self.app.clear_list(self.app.catalog_grid)
        self.app.catalog_has_next = True
        self.app.catalog_page = 0
        self.app.busy = False
        self.app.stack.set_visible_child_name('catalog')

        # Fill the mounted window to capacity (80 cards).
        self.app.finish_catalog(make_rows(1, 80), {'hasNextPage': True}, None, '', 1, True)
        while GLib.MainContext.default().iteration(False):
            pass
        self.assertEqual(
            len(self.app._catalog_mounted_cards), catalog_ui._CATALOG_MAX_MOUNTED_CARDS
        )
        self.assertEqual(self.app._catalog_window_end, catalog_ui._CATALOG_MAX_MOUNTED_CARDS)

        # Simulate being scrolled 100% to the bottom when pressing load_more.
        bottom_adj = MagicMock()
        bottom_adj.get_upper.return_value = 4000.0
        bottom_adj.get_page_size.return_value = 600.0
        bottom_adj.get_value.return_value = 3400.0
        smooth_scroll_spy = MagicMock(return_value=True)
        prev_scroller = getattr(self.app.catalog_scrolled, '_smooth_scroll_by', None)
        self.app.catalog_scrolled._smooth_scroll_by = smooth_scroll_spy
        try:
            with (
                patch.object(self.app.catalog_scrolled, 'get_vadjustment', return_value=bottom_adj),
                patch.object(catalog_ui.threading, 'Thread'),
            ):
                self.app.load_more()
                self.assertTrue(self.app._catalog_auto_advance_on_load)
                self.app.finish_catalog(
                    make_rows(81, 40), {'hasNextPage': True}, None, '', 2, False
                )
                while GLib.MainContext.default().iteration(False):
                    pass

            # Window advanced immediately and smooth scroll moved forward on idle.
            self.assertGreater(self.app._catalog_window_start, 0)
            self.assertGreater(self.app._catalog_window_end, catalog_ui._CATALOG_MAX_MOUNTED_CARDS)
            smooth_scroll_spy.assert_called_once()
            self.assertGreater(smooth_scroll_spy.call_args.args[0], 0.0)

            # Attempting to scroll down at bottom via edge-overshot schedules window advance.
            prev_end = self.app._catalog_window_end
            with patch.object(
                self.app.catalog_scrolled, 'get_vadjustment', return_value=bottom_adj
            ):
                self.app.catalog_scrolled.emit('edge-overshot', Gtk.PositionType.BOTTOM)
                while GLib.MainContext.default().iteration(False):
                    pass
            self.assertGreater(self.app._catalog_window_end, prev_end)

            # Calling load_more while scrolled to the top must buffer without advancing/scrolling.
            top_adj = MagicMock()
            top_adj.get_upper.return_value = 4000.0
            top_adj.get_page_size.return_value = 600.0
            top_adj.get_value.return_value = 0.0
            smooth_scroll_spy.reset_mock()
            end_before_top_load = self.app._catalog_window_end
            self.app.busy = False
            with (
                patch.object(self.app.catalog_scrolled, 'get_vadjustment', return_value=top_adj),
                patch.object(catalog_ui.threading, 'Thread'),
            ):
                self.app.load_more()
                self.assertFalse(self.app._catalog_auto_advance_on_load)
                self.app.finish_catalog(
                    make_rows(121, 40), {'hasNextPage': True}, None, '', 3, False
                )
                while GLib.MainContext.default().iteration(False):
                    pass
            self.assertEqual(self.app._catalog_window_end, end_before_top_load)
            smooth_scroll_spy.assert_not_called()
        finally:
            if prev_scroller is not None:
                self.app.catalog_scrolled._smooth_scroll_by = prev_scroller


if __name__ == '__main__':
    unittest.main()
