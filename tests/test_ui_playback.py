"""UI tests for mpv playback loading, IPC state, resume thresholds, clipboard, and multi-session control."""
import io
import json
from pathlib import Path
import socket as pysocket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from tests.ui_test_helpers import BaseUITestCase, Gdk, GLib, Gtk


class PlaybackUITests(BaseUITestCase):
    def test_archive_mpv_playback_stays_loading_until_ipc_reports_playing(self):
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
            listener.listen(4)
            listener.settimeout(0.1)
            server_ready.set()
            clients = []

            def handle_client(conn):
                with conn:
                    try:
                        conn.sendall(b'{"event":"property-change","id":4,"name":"cache-buffering-state","data":35}\n')
                        send_file_loaded.wait(timeout=3)
                        conn.sendall(b'{"event":"playback-restart"}\n')
                        allow_exit.wait(timeout=3)
                    except OSError:
                        pass

            try:
                while not allow_exit.is_set():
                    try:
                        conn, _ = listener.accept()
                    except pysocket.timeout:
                        continue
                    except OSError:
                        break
                    client_thread = threading.Thread(target=handle_client, args=(conn,), daemon=True)
                    client_thread.start()
                    clients.append(client_thread)
            finally:
                listener.close()
                for client_thread in clients:
                    client_thread.join(timeout=1)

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

            loading_states = (tr('Carregando stream no mpv…'), tr('Carregando vídeo no mpv… (35%)'))
            ctx = GLib.MainContext.default()
            deadline = time.monotonic() + 3
            while self.app.playback_status_label.get_text() not in loading_states and time.monotonic() < deadline:
                for _ in range(50):
                    if not ctx.pending():
                        break
                    ctx.iteration(False)
                time.sleep(0.01)
            self.assertIn(self.app.playback_status_label.get_text(), loading_states)

            # Still buffering -> spinner and cancel button remain active (not prematurely marked playing).
            self.assertTrue(self.app.playback_spinner.get_visible())
            self.assertTrue(self.app.playback_cancel_button.get_visible())

            send_file_loaded.set()
            deadline = time.monotonic() + 3
            while self.app.playback_status_label.get_text() != tr('Reproduzindo no mpv') and time.monotonic() < deadline:
                for _ in range(50):
                    if not ctx.pending():
                        break
                    ctx.iteration(False)
                time.sleep(0.01)
            self.assertEqual(self.app.playback_status_label.get_text(), tr('Reproduzindo no mpv'))
            self.assertFalse(self.app.playback_spinner.get_visible())
            self.assertFalse(self.app.playback_cancel_button.get_visible())

            allow_exit.set()
            srv.join(timeout=2)
            deadline = time.monotonic() + 3
            while self.app.playback_status_label.get_text() != tr('Reprodução concluída') and time.monotonic() < deadline:
                for _ in range(50):
                    if not ctx.pending():
                        break
                    ctx.iteration(False)
                time.sleep(0.01)

    def test_playback_settings_watched_threshold_and_resume_flow(self):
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

            # History row also shows resume badge label
            self.app.refresh_history_page()
            hist_row = self.app.history_list.get_row_at_index(0)
            row_labels = []
            stack = [hist_row]
            while stack:
                node = stack.pop()
                if isinstance(node, Gtk.Label):
                    row_labels.append(node.get_text())
                child = node.get_first_child()
                while child is not None:
                    stack.append(child)
                    child = child.get_next_sibling()
            self.assertTrue(any('11:40' in text for text in row_labels), row_labels)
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
        from anime.services.sources import downloader

        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            mkv = Path(home) / '[Erai-raws] Tengoku Daimakyou - 13.mkv'
            mkv.write_bytes(b'mkv-bytes')
            custom_srt = Path(home) / 'Tengoku Daimakyou - 13 - legenda.srt'
            custom_srt.write_text('1\n00:00:05,000 --> 00:00:09,000\n{\\an8}innocent arrogance\n', encoding='utf-8')
            Path(f'{custom_srt}.parts.json').write_text(
                json.dumps({'op': custom_srt.read_text(encoding='utf-8')}),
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
                patch('anime.services.sources.torrent.find_streamer_executable', return_value='/usr/bin/anime-stream'),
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
                patch('anime.services.sources.torrent.find_streamer_executable', return_value='/usr/bin/anime-stream'),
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

    def test_playback_cancel_button_dismisses_orphaned_and_multi_session_banners(self):
        class _FakeProc:
            def __init__(self, pid):
                self.pid = pid
                self.terminated = False

            def poll(self):
                return 0 if self.terminated else None

            def terminate(self):
                self.terminated = True

        proc1 = _FakeProc(61001)
        proc2 = _FakeProc(61002)

        with patch('anime.application.os.killpg', side_effect=OSError('no pgid in test')):
            # Dismissing after unregistering the session still closes the banner.
            self.app._register_playback_session(10, {'process': proc1})
            self.app.show_playback_status('Ep 10', 'Conectando aos peers…', proc1, session_id=10)
            self.assertTrue(self.app.playback_revealer.get_reveal_child())
            self.app._unregister_playback_session(10)
            self.app.dismiss_playback_status(10)
            self.assertFalse(self.app.playback_revealer.get_reveal_child())

            # Clicking X when no session is active still dismisses an orphaned banner.
            self.app.show_playback_status('Ep 10', 'Conectando aos peers…', None, session_id=10)
            self.app.current_playback_session_id = None
            self.app.playback_process = None
            self.app.playback_cancel_button.emit('clicked')
            self.assertFalse(self.app.playback_revealer.get_reveal_child())

            # Clicking X when another session is still running terminates the banner session and hides the banner.
            self.app._register_playback_session(11, {'process': proc1})
            self.app._register_playback_session(12, {'process': proc2})
            self.app.show_playback_status('Ep 12', 'Conectando aos peers…', proc2, session_id=12)
            self.app.playback_cancel_button.emit('clicked')
            self.assertFalse(self.app.playback_revealer.get_reveal_child())
            self.assertTrue(proc2.terminated)
            self.assertFalse(proc1.terminated)
            self.app._unregister_playback_session(11)


if __name__ == '__main__':
    unittest.main()
