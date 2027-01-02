"""UI tests for Nyaa/Archive batch search, episode sorting, covers, badges, and loading indicators."""
import concurrent.futures
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from tests.ui_test_helpers import BaseUITestCase, GLib, Gtk
from anime.services.sources import BatchFile, BatchItem


class BatchViewUITests(BaseUITestCase):
    def test_batch_search_accepts_nyaa_view_link(self):
        from anime.services.sources import nyaa
        from anime.ui import results_ui

        fetched = BatchItem(
            title='Monster S01 MULTi 480p NF WEB-DL AAC2.0 x264-Tsundere-Raws',
            magnet='magnet:?xt=urn:btih:b61e54a5fd9e162df5826045d5018317ed11bf30',
            size='19.2 GiB',
            seeders='29',
            leechers='0',
            downloads='667',
            date='2026-06-28 04:53 UTC',
        )

        class SyncThread:
            def __init__(self, target=None, args=(), daemon=None):
                self._target = target
                self._args = args

            def start(self):
                self._target(*self._args)

        with tempfile.TemporaryDirectory() as home, \
                patch.object(Path, 'home', return_value=Path(home)), \
                patch.object(nyaa, 'fetch_view', return_value=fetched) as fetch_mock, \
                patch.object(results_ui.threading, 'Thread', SyncThread), \
                patch.object(GLib, 'idle_add', side_effect=lambda fn, *args: fn(*args)):
            self.app.batch_search_query.set_text('https://nyaa.si/view/2126205#comments')
            self.app.batch_search_extra.set_visible(True)
            self.app.batch_search_extra.set_text('1080p')
            self.app.search_edited_batches()

        fetch_mock.assert_called_once_with('https://nyaa.si/view/2126205')
        self.assertEqual(self.app.batch_search_query.get_text(), 'https://nyaa.si/view/2126205')
        self.assertEqual(len(self.app.batch_results), 1)
        self.assertTrue(self.app.batch_results[0].is_batch)
        row = self.app.batch_list.get_row_at_index(0)
        self.assertIsNotNone(row)
        self.assertEqual(row.get_title(), fetched.title)

    def test_edited_batch_search_keeps_non_standard_batch_titles(self):
        from anime.services.sources import nyaa
        from anime.ui import results_ui

        search_row = BatchItem(
            title='Monster S01 MULTi 480p NF WEB-DL AAC2.0 x264-Tsundere-Raws',
            magnet='magnet:?xt=urn:btih:b61e54a5fd9e162df5826045d5018317ed11bf30',
            size='19.2 GiB',
            seeders='29',
            leechers='0',
            downloads='667',
            date='2026-06-28 04:53 UTC',
        )

        class SyncThread:
            def __init__(self, target=None, args=(), daemon=None):
                self._target = target
                self._args = args

            def start(self):
                self._target(*self._args)

        with tempfile.TemporaryDirectory() as home, \
                patch.object(Path, 'home', return_value=Path(home)), \
                patch.object(nyaa, 'search', return_value=[search_row]) as search_mock, \
                patch.object(results_ui.threading, 'Thread', SyncThread), \
                patch.object(GLib, 'idle_add', side_effect=lambda fn, *args: fn(*args)):
            self.app.batch_search_query.set_text('Monster S01')
            self.app.search_edited_batches()

        search_mock.assert_called_once()
        self.assertEqual(len(self.app.batch_results), 1)
        self.assertEqual(self.app.batch_results[0].title, search_row.title)

    def test_default_batch_queries_include_season_code(self):
        self.app.current_anime = {'id': 19, 'title': {'english': 'Monster'}}
        self.assertEqual(
            self.app.default_query_sets('batch', None),
            [['Monster batch', 'Monster complete', 'Monster season', 'Monster S01', 'Monster S1', 'Monster BD', 'Monster']],
        )
        self.app.current_anime = {'id': 20, 'title': {'english': 'Show Season 2'}}
        self.assertEqual(
            self.app.default_query_sets('batch', None),
            [['Show Season 2 batch', 'Show Season 2 complete', 'Show Season 2 season', 'Show S02', 'Show S2', 'Show Season 2 BD', 'Show Season 2']],
        )

    def test_pasting_nyaa_link_auto_loads_even_when_busy(self):
        from anime.services.sources import nyaa
        from anime.ui import results_ui

        fetched = BatchItem(
            title='Monster.S01.rerip.480p.NF.WEB-DL.AAC2.0.x264.Dual.Audio.and.Multi.Subs-Emmid',
            magnet='magnet:?xt=urn:btih:0d97310b5654c77f4fab4487d5a3edc8173f758c',
            torrent_url='https://nyaa.si/download/1637315.torrent',
            size='11.8 GiB',
            seeders='3',
            leechers='0',
            downloads='1311',
            date='2023-02-13 22:41 UTC',
        )

        class SyncThread:
            def __init__(self, target=None, args=(), daemon=None):
                self._target = target
                self._args = args

            def start(self):
                self._target(*self._args)

        with tempfile.TemporaryDirectory() as home, \
                patch.object(Path, 'home', return_value=Path(home)), \
                patch.object(nyaa, 'fetch_view', return_value=fetched) as fetch_mock, \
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
        self.assertEqual(self.app.batch_results[0].title, fetched.title)
        self.assertFalse(self.app.busy)

    def test_pasting_archive_link_loads_batch_lists_episodes_and_plays_via_mpv(self):
        from anime.services.sources import archive
        from anime.storage import history
        from anime.ui import results_ui

        fetched = BatchItem(
            title='Monster - Legendado (portugues) PT-BR',
            magnet='https://archive.org/download/monster-ptbr',
            source_type='archive',
            size='579 MB',
            seeders='—',
            leechers='—',
            downloads='—',
            date='',
            file_count=1,
            archive_files=(BatchFile(
                index=0,
                name='TIPE MKV/Monster - Chapter 11 - Kinderheim 511.mkv',
                size='579 MB',
                url='https://archive.org/download/monster-ptbr/TIPE%20MKV/Monster%20-%20Chapter%2011%20-%20Kinderheim%20511.mkv',
            ),),
        )

        proc = type('Proc', (), {'pid': 12345, 'stdout': None, 'returncode': 0, 'poll': lambda self: 0, 'wait': lambda self: 0})()

        with tempfile.TemporaryDirectory() as home, \
                patch.object(Path, 'home', return_value=Path(home)), \
                patch.object(archive, 'fetch_item', return_value=fetched) as fetch_mock, \
                patch.object(results_ui.shutil, 'which', side_effect=lambda name: '/usr/bin/mpv' if name == 'mpv' else None), \
                patch.object(results_ui.subprocess, 'Popen', return_value=proc) as popen_mock:
            self.app.batch_search_query.set_text('https://archive.org/download/monster-ptbr')
            deadline = time.monotonic() + 2
            while (not fetch_mock.called or not self.app.batch_results) and time.monotonic() < deadline:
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
            self.assertEqual(cmd[-1], fetched.archive_files[0].url)
            saved_history = history.load()
            self.assertEqual(saved_history[0]['stream_url'], fetched.archive_files[0].url)
            self.assertEqual(saved_history[0]['episode_number'], 11)

    def test_finish_batch_episodes_sorts_by_parsed_episode_number(self):
        files = [
            BatchFile(name='[Judas] Horimiya - S01E13.mkv', size='350 MB', index=0),
            BatchFile(name='[Judas] Horimiya - S01E02.mkv', size='258 MB', index=1),
            BatchFile(name='[Judas] Horimiya - NCOP.mkv', size='40 MB', index=2),
            BatchFile(name='[Judas] Horimiya - S01E01.mkv', size='270 MB', index=3),
        ]
        self.app.finish_batch_episodes(files, None, BatchItem(title='Horimiya Batch', magnet='magnet:?xt=urn:btih:hori'))
        self.assertEqual(
            [(num, file.index) for num, _name, file in self.app.batch_episode_files],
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
            BatchFile(name='[Trix] Shingeki no Kyojin - AV1/Season 1/[Trix] Shingeki no Kyojin S01E02 (02).mkv', size='331 MB', index=0),
            BatchFile(name='[Trix] Shingeki no Kyojin - AV1/Season 4/[Trix] Shingeki no Kyojin S04E01 (60).mkv', size='253 MB', index=1),
            BatchFile(name='[Trix] Shingeki no Kyojin - AV1/Season 2/[Trix] Shingeki no Kyojin S02E01 (26).mkv', size='418 MB', index=2),
            BatchFile(name='[Trix] Shingeki no Kyojin - AV1/OVAs/[Trix] Shingeki no Kyojin OVA 01.mkv', size='150 MB', index=3),
            BatchFile(name='[Trix] Shingeki no Kyojin - AV1/Season 1/[Trix] Shingeki no Kyojin S01E01 (01).mkv', size='339 MB', index=4),
            BatchFile(name='[Trix] Shingeki no Kyojin - AV1/Season 3/[Trix] Shingeki no Kyojin S03E01 (38).mkv', size='212 MB', index=5),
        ]
        batch_item = BatchItem(title='[Trix] Shingeki no Kyojin (Complete Series + OVAs)', magnet='magnet:?xt=urn:btih:aot')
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
                [file.index for _num, _name, file in self.app.batch_episode_files],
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
            BatchFile(name='[Anime Time] One Piece (0001-1071)/Season 01/[Anime Time] One Piece - 0001.mkv', size='200 MB', index=0),
            BatchFile(name='[Anime Time] One Piece (0001-1071)/Season 02/[Anime Time] One Piece - 0063.mkv', size='210 MB', index=1),
        ]
        batch_item = BatchItem(title='One Piece Batch', magnet='magnet:?xt=urn:btih:op')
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
                BatchFile(name='Kimetsu no Yaiba/Kimetsu no Yaiba Yuukaku-hen/[DB]Kimetsu_-_01_(x265).mkv', size='300 MB', index=0),
                BatchFile(name='Kimetsu no Yaiba/Kimetsu no Yaiba Hashira Geiko-hen/[DB]Kimetsu_-_01_(x265).mkv', size='300 MB', index=1),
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
        from anime.storage import watch_progress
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
                BatchFile(name='Frieren/Season 1/Frieren S01E01.mkv', size='500 MB', index=0),
                BatchFile(name='Frieren/Season 2/Frieren S02E01.mkv', size='500 MB', index=1),
            ]
            self.app.finish_batch_episodes(files, None, BatchItem(title='Frieren Complete', magnet='magnet:?xt=urn:btih:frieren'))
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
            BatchItem(title='[ToonsHub] Fool Night S01 1080p NF WEB-DL [BATCH]', magnet='magnet:?xt=urn:btih:nf', size='5 GB'),
            BatchItem(title='[SubsPlease] Frieren 01-28 (1080p CR WEB-DL) [Batch]', magnet='magnet:?xt=urn:btih:cr', size='10 GB'),
            BatchItem(title='[Judas] Frieren S01 (BD 1080p) [Batch]', magnet='magnet:?xt=urn:btih:bd', size='8 GB'),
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

    def test_batch_rows_show_br_and_rip_badges(self):
        self.app.batch_results = [
            BatchItem(title='[Seicher] Houseki no Kuni - v2 [BD 1080p FLAC][Multi-Subs]', magnet='magnet:?xt=urn:btih:br1', size='26.3 GiB', seeders='12'),
            BatchItem(title='[Proxy Fansub] NHK ni Youkoso! [BD 1080p]', magnet='magnet:?xt=urn:btih:br2', size='7.1 GiB', seeders='0'),
            BatchItem(title='[OtherGroup] Show [1080p][PT-BR][Batch]', magnet='magnet:?xt=urn:btih:ptbr', size='5 GiB', seeders='5'),
            BatchItem(title='Archive Item', magnet='https://archive.org/download/example', size='5 GiB', seeders='0', source_type='archive'),
        ]
        self.app.render_batch_rows()

        def badge_states(row):
            labels = {}

            def walk(widget):
                if isinstance(widget, Gtk.Label) and widget.get_label() in ('BR', 'RIP'):
                    labels[widget.get_label()] = widget.get_visible()
                child = widget.get_first_child()
                while child is not None:
                    walk(child)
                    child = child.get_next_sibling()
            walk(row)
            return labels

        self.assertEqual(badge_states(self.app.batch_list.get_row_at_index(0)), {'BR': True, 'RIP': False})
        self.assertEqual(badge_states(self.app.batch_list.get_row_at_index(1)), {'BR': True, 'RIP': True})
        self.assertEqual(badge_states(self.app.batch_list.get_row_at_index(2)), {'BR': False, 'RIP': False})
        self.assertEqual(badge_states(self.app.batch_list.get_row_at_index(3)), {'BR': False, 'RIP': False})

    def test_batch_search_and_episode_loading_indicators_and_cancellation(self):
        from anime.services.sources import archive, torrent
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
        ia_batch = BatchItem(
            title='Monster Archive Batch',
            magnet='https://archive.org/download/monster-ptbr',
            source_type='archive',
        )
        started_worker = threading.Event()
        release_worker = threading.Event()

        def slow_ia_fetch(_url, on_status=None):
            if on_status:
                on_status('Lendo lista de arquivos do Internet Archive…')
            started_worker.set()
            release_worker.wait(timeout=2)
            return BatchItem(
                title='Monster Archive Batch',
                magnet='https://archive.org/download/monster-ptbr',
                source_type='archive',
                file_count=1,
                archive_files=(BatchFile(index=0, name='Ep 01.mkv', size='200 MB', url='https://archive.org/download/x/01.mkv'),),
            )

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
        nyaa_batch = BatchItem(
            title='[SubsPlease] Show Batch',
            magnet='magnet:?xt=urn:btih:abc',
            torrent_url='https://nyaa.si/download/123.torrent',
        )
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
            return_value=[BatchFile(index=0, name='Show - 01.mkv', size='300 MB')],
        ):
            self.app.retry_batch_episode_load()
            deadline = time.monotonic() + 2
            while self.app.batch_view.get_visible_child_name() != 'episodes' and time.monotonic() < deadline:
                GLib.MainContext.default().iteration(False)
                time.sleep(0.01)
            self.assertEqual(self.app.batch_view.get_visible_child_name(), 'episodes')
            self.assertEqual(len(self.app.batch_episode_files), 1)


if __name__ == '__main__':
    unittest.main()
