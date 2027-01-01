"""Offline tests for persistence, Last.fm progress, and playback status/resume."""
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

from anime.services import lastfm
from anime.services.playback import mpv_ipc
from anime.services.sources import archive, torrent
from anime.storage import history, lastfm_progress, settings, watch_progress
from anime.ui.i18n import tr


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name)
        self.patcher = patch.object(Path, 'home', return_value=self.home)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.temp.cleanup()

    def test_settings_preserve_existing_values_and_secure_credentials(self):
        settings.set_temporary_directory('/tmp/media')
        settings.set_lastfm_credentials('key', 'secret', session_key='session',
                                        username='listener', enabled=False)
        self.assertEqual(settings.temporary_directory(), Path('/tmp/media'))
        self.assertEqual(settings.lastfm_credentials()['username'], 'listener')
        self.assertFalse(settings.lastfm_credentials()['enabled'])
        self.assertEqual(settings.settings_path().stat().st_mode & 0o777, 0o600)

    def test_cleanup_temporary_directory_removes_stale_folders(self):
        custom_dir = self.home / 'custom_downloads'
        custom_dir.mkdir(parents=True, exist_ok=True)
        settings.set_temporary_directory(str(custom_dir))

        # 1. Directory with dead PID -> should be removed
        dead_dir = custom_dir / 'anime-nyaa-dead'
        dead_dir.mkdir(parents=True, exist_ok=True)
        (dead_dir / 'session.pid').write_text('999999')

        # 2. Directory with active PID (current test process) -> must be preserved
        live_dir = custom_dir / 'anime-nyaa-live'
        live_dir.mkdir(parents=True, exist_ok=True)
        (live_dir / 'session.pid').write_text(str(os.getpid()))

        # 3. Old directory without PID -> should be removed
        stale_dir = custom_dir / 'anime-nyaa-stale123'
        stale_dir.mkdir(parents=True, exist_ok=True)
        (stale_dir / 'sample.mkv').write_text('dummy')

        # Patch time so stale_dir exceeds min_age_seconds
        with patch('time.time', return_value=time.time() + 1000):
            settings.cleanup_temporary_directory(min_age_seconds=300)

        self.assertFalse(dead_dir.exists())
        self.assertFalse(stale_dir.exists())
        self.assertTrue(live_dir.exists())

    def test_watch_progress_and_history_round_trip(self):
        self.assertTrue(watch_progress.mark_watched(12, 4))
        self.assertEqual(watch_progress.watched_episodes(12), {4})
        item = {'title': 'Release', 'magnet': 'magnet:test'}
        history.record(item, {'id': 12, 'display_title': 'Show'},
                       file_index=3, file_name='Show - 04.mkv', episode_number=4)
        entry = history.load()[0]
        self.assertEqual(entry['episode_number'], 4)
        self.assertEqual(entry['anilist_id'], 12)

    def test_bulk_watch_updates_preserve_other_episodes_and_anime(self):
        watch_progress.mark_watched(12, 8)
        watch_progress.mark_watched(13, 2)
        self.assertTrue(watch_progress.set_watched(12, [1, 2, 3], True))
        self.assertTrue(watch_progress.set_watched(12, [2, 3], False))
        self.assertEqual(watch_progress.watched_episodes(12), {1, 8})
        self.assertEqual(watch_progress.watched_episodes(13), {2})
        self.assertFalse(watch_progress.set_watched(None, [1], True))
        self.assertFalse(watch_progress.set_watched(12, [0, -1, True], True))

    def test_lastfm_progress_claim_can_retry_until_submitted(self):
        self.assertTrue(lastfm_progress.claim(12, 4))
        self.assertFalse(lastfm_progress.claim(12, 4))
        lastfm_progress.release(12, 4)
        self.assertTrue(lastfm_progress.claim(12, 4))
        lastfm_progress.mark_submitted(12, 4)
        self.assertFalse(lastfm_progress.claim(12, 4))


class LastFmTests(unittest.TestCase):
    def test_episode_range_selection_returns_opening_and_ending(self):
        themes = [
            {'type': 'OP', 'sequence': 1, 'title': 'Opening', 'artist': 'Singer', 'episodes': ['1-12']},
            {'type': 'ED', 'sequence': 1, 'title': 'Ending', 'artist': 'Band', 'episodes': ['7-12']},
        ]
        with patch.object(lastfm, '_themes', return_value=themes):
            self.assertEqual(lastfm.episode_tracks(99, 8), [
                {'artist': 'Singer', 'track': 'Opening'},
                {'artist': 'Band', 'track': 'Ending'},
            ])

    def test_authorization_url_encodes_token(self):
        self.assertIn('token=a+b', lastfm.authorization_url('key', 'a b'))


class PlaybackStatusTests(unittest.TestCase):
    def test_status_translations(self):
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            settings.set_language('en')
            self.assertEqual(tr('Cancelar reprodução'), 'Cancel playback')
            self.assertEqual(tr('Conectando ao WebTorrent…'), 'Connecting to WebTorrent…')
            self.assertEqual(tr('Conectando aos peers do torrent…'), 'Connecting to torrent peers…')
            self.assertEqual(tr('Conectado a 5 peer(s)…'), 'Connected to 5 peer(s)…')
            self.assertEqual(tr('Reproduzindo no mpv'), 'Playing in mpv')
            self.assertEqual(tr('Reprodução cancelada.'), 'Playback cancelled.')
            self.assertEqual(tr('Conectando ao Internet Archive…'), 'Connecting to Internet Archive…')
            self.assertEqual(tr('Carregando vídeo no mpv… (42%)'), 'Buffering video in mpv… (42%)')
            self.assertEqual(tr('mpv encerrou com código 2.'), 'mpv exited with code 2.')
            self.assertEqual(
                tr('Tempo decorrido: 0:18 · Batches grandes podem demorar um pouco, mas o carregamento continua ativo.'),
                'Elapsed time: 0:18 · Large batches can take a while, but loading is still active.',
            )
            settings.set_language('pt')
            self.assertEqual(tr('Cancelar reprodução'), 'Cancelar reprodução')

    def test_archive_and_torrent_progress_and_cancellation(self):
        statuses = []
        metadata = {
            'metadata': {'title': 'Sample'},
            'files': [{'name': 'ep01.mkv', 'size': '1000', 'source': 'original'}],
        }
        with patch.object(archive, '_fetch_metadata', return_value=metadata):
            archive.fetch_item('https://archive.org/download/sample-id', on_status=statuses.append)
        self.assertGreaterEqual(len(statuses), 2)

        cancel_event = threading.Event()
        cancel_event.set()
        with self.assertRaises(RuntimeError):
            torrent.list_video_files('magnet:?xt=urn:btih:abc', cancel_event=cancel_event)

        self.assertFalse(mpv_ipc.is_playback_started_msg({'error': 'success', 'request_id': 4, 'data': 0}))
        self.assertTrue(mpv_ipc.is_playback_started_msg({'error': 'success', 'request_id': 1, 'data': 0.5}))
        self.assertFalse(mpv_ipc.is_playback_started_msg({'event': 'file-loaded'}))
        self.assertTrue(mpv_ipc.is_playback_started_msg({'event': 'playback-restart'}))
        self.assertEqual(
            mpv_ipc.extract_buffering_pct({'event': 'property-change', 'name': 'cache-buffering-state', 'data': 67}),
            67,
        )
        self.assertEqual(
            mpv_ipc.extract_progress_update({'event': 'property-change', 'name': 'duration', 'data': 1420.5}),
            ('duration', 1420.5),
        )
        self.assertEqual(
            mpv_ipc.extract_progress_update({'error': 'success', 'request_id': 6, 'data': 82.0}),
            ('percent', 82.0),
        )
        self.assertTrue(mpv_ipc.is_eof_reached_msg({'event': 'property-change', 'name': 'eof-reached', 'data': True}))
        self.assertEqual(mpv_ipc.parse_progress_line('PROGRESS:342.50:1420.00:24.12'), (342.5, 1420.0, 24.12))

    def test_resume_positions_and_playback_settings_round_trip(self):
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            self.assertTrue(settings.resume_playback())
            self.assertEqual(settings.watched_threshold_percent(), 80)

            settings.set_resume_playback(False)
            settings.set_watched_threshold_percent(85)
            self.assertFalse(settings.resume_playback())
            self.assertEqual(settings.watched_threshold_percent(), 85)

            settings.set_watched_threshold_percent(150)
            self.assertEqual(settings.watched_threshold_percent(), 100)

            # Positions under 5s are ignored
            self.assertFalse(
                watch_progress.save_resume_position(
                    3.0, 1400.0, anime_id=10, episode_number=2, stream_url='https://archive.org/download/a/02.mkv',
                )
            )
            self.assertIsNone(
                watch_progress.get_resume_position(
                    anime_id=10, episode_number=2, stream_url='https://archive.org/download/a/02.mkv',
                )
            )

            # Meaningful position persists under both exact URL/file and episode keys
            self.assertTrue(
                watch_progress.save_resume_position(
                    420.0, 1400.0, anime_id=10, episode_number=2, stream_url='https://archive.org/download/a/02.mkv',
                )
            )
            by_ep = watch_progress.get_resume_position(anime_id=10, episode_number=2)
            self.assertIsNotNone(by_ep)
            self.assertEqual(by_ep['position'], 420.0)
            self.assertAlmostEqual(by_ep['percent'], 30.0, places=1)

            # Near-end (>=95% or last 15s) clears resume position automatically
            self.assertFalse(
                watch_progress.save_resume_position(
                    1390.0, 1400.0, anime_id=10, episode_number=2, stream_url='https://archive.org/download/a/02.mkv',
                )
            )
            self.assertIsNone(watch_progress.get_resume_position(anime_id=10, episode_number=2))

    def test_session_isolation_ignores_stale_events(self):
        class PlaybackSessionTracker:
            def __init__(self):
                self.current_playback_session_id = 2
                self.playback_status_label = MagicMock()
                self.playback_revealer = MagicMock()

            def update_playback_status(self, status_text, is_playing=False, session_id=None):
                if session_id is not None and session_id != self.current_playback_session_id:
                    return False
                self.playback_status_label.set_text(status_text)
                return False

            def dismiss_playback_status(self, session_id=None):
                if session_id is not None and session_id != self.current_playback_session_id:
                    return False
                self.playback_revealer.set_reveal_child(False)
                return False

        tracker = PlaybackSessionTracker()
        # Stale event and dismiss for session 1 should be ignored
        tracker.update_playback_status('Old message', is_playing=False, session_id=1)
        tracker.playback_status_label.set_text.assert_not_called()
        tracker.dismiss_playback_status(session_id=1)
        tracker.playback_revealer.set_reveal_child.assert_not_called()

        # Current event and dismiss for session 2 should be applied
        tracker.update_playback_status('New message', is_playing=False, session_id=2)
        tracker.playback_status_label.set_text.assert_called_with('New message')
        tracker.dismiss_playback_status(session_id=2)
        tracker.playback_revealer.set_reveal_child.assert_called_with(False)

    def test_settings_load_caches_by_mtime_and_returns_isolated_copies(self):
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            settings.clear_cache()
            settings.set_language('pt')
            first = settings.load()
            self.assertEqual(first.get('language'), 'pt')

            # Mutating returned dict must not corrupt cached state.
            first['language'] = 'mutated'
            first['nested'] = {'a': 1}
            with patch.object(Path, 'read_text', side_effect=AssertionError('unexpected disk read')):
                second = settings.load()
                self.assertEqual(second.get('language'), 'pt')
                self.assertNotIn('nested', second)

            # Updating through setter refreshes cache immediately.
            settings.set_language('en')
            self.assertEqual(settings.language(), 'en')
            settings.clear_cache()

    def test_playback_banner_dismiss_after_unregister_and_cancel_edge_cases(self):
        from anime.application import AnimeApp
        from anime.services.playback import playback_sessions

        class _Harness:
            show_playback_status = AnimeApp.show_playback_status
            update_playback_status = AnimeApp.update_playback_status
            dismiss_playback_status = AnimeApp.dismiss_playback_status
            terminate_playback_session = AnimeApp.terminate_playback_session
            cancel_current_playback = AnimeApp.cancel_current_playback
            _apply_active_session_aliases = AnimeApp._apply_active_session_aliases
            _register_playback_session = AnimeApp._register_playback_session
            _unregister_playback_session = AnimeApp._unregister_playback_session
            _playback_sessions_snapshot = AnimeApp._playback_sessions_snapshot
            _get_playback_session_snapshot = AnimeApp._get_playback_session_snapshot
            _terminate_process_group = AnimeApp._terminate_process_group

            def __init__(self):
                self._session_manager = playback_sessions.PlaybackSessionManager(
                    killpg_fn=lambda _pgid, _sig: (_ for _ in ()).throw(OSError('no pgid')),
                )
                self._playback_sessions = self._session_manager.sessions
                self.cancelled_playback_sessions = self._session_manager.cancelled
                self.current_playback_session_id = None
                self._playback_banner_session_id = None
                self.playback_process = None
                self.playback_dismiss_timeout = 0
                self._loading_direct_url = None
                self._active_mpv_ipc_socket = None
                self._active_playback_info = None
                self.playback_title_label = MagicMock()
                self.playback_status_label = MagicMock()
                self.playback_spinner = MagicMock()
                self.playback_cancel_button = MagicMock()
                self.playback_revealer = MagicMock()
                self.notices = []

            def show_notice(self, msg):
                self.notices.append(msg)

        app = _Harness()
        proc1 = MagicMock(pid=1001)
        proc2 = MagicMock(pid=1002)

        # 1) Dismiss still closes the banner after the session was already unregistered.
        app._register_playback_session(1, {'process': proc1})
        app.show_playback_status('Ep 1', 'Conectando…', proc1, session_id=1)
        app._unregister_playback_session(1)
        self.assertIsNone(app.current_playback_session_id)
        app.dismiss_playback_status(1)
        app.playback_revealer.set_reveal_child.assert_called_with(False)
        app.playback_spinner.stop.assert_called()

        # 2) Clicking X on an orphaned banner with no active session still closes it.
        app.playback_revealer.reset_mock()
        app.show_playback_status('Ep 1', 'Conectando…', None, session_id=1)
        app.current_playback_session_id = None
        app.playback_process = None
        res = app.cancel_current_playback()
        self.assertFalse(res['stopped'])
        app.playback_revealer.set_reveal_child.assert_called_with(False)

        # 3) Cancelling the banner session while another session stays alive still hides the banner.
        app.playback_revealer.reset_mock()
        app._register_playback_session(1, {'process': proc1})
        app._register_playback_session(2, {'process': proc2})
        app.show_playback_status('Ep 2', 'Conectando…', proc2, session_id=2)
        res = app.cancel_current_playback()
        self.assertTrue(res['stopped'])
        self.assertEqual(res['session_id'], 2)
        self.assertEqual(res['remaining_players'], 1)
        proc2.terminate.assert_called_once()
        proc1.terminate.assert_not_called()
        app.playback_revealer.set_reveal_child.assert_called_with(False)


if __name__ == '__main__':
    unittest.main()
