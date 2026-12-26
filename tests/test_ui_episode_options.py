"""UI tests for Episode Options modal, downloads reuse, OP/ED chapters, overlays, and AI prompt extraction."""
import http.server
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from tests.ui_test_helpers import BaseUITestCase, Gdk, GLib, Gtk


def _flush_events(rounds: int = 5, delay: float = 0.015) -> None:
    ctx = GLib.MainContext.default()
    for _ in range(rounds):
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(delay)


def _collect_widgets_by_id(root) -> dict:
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


class EpisodeOptionsUITests(BaseUITestCase):
    def test_concurrent_download_local_reuse_and_episode_options_multisubs(self):
        from anime.services.sources import BatchFile, BatchItem, downloader
        from anime.services.subtitles import media_probe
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
                files = [BatchFile(name='Monster - Chapter 11.mkv', size='10 KB', index=0, url=local_http_url)]
                batch = BatchItem(title='Monster Archive', magnet='https://archive.org/details/monster-ptbr', source_type='archive')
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
                    magnet=batch.magnet,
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
                            'magnet': batch.magnet,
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
                    magnet=batch.magnet, file_index=0, file_name='Monster - Chapter 11.mkv',
                    stream_url=local_http_url, delete_file=True,
                )
                self.assertEqual(
                    self.app._resolve_anime_title({'title': {'romaji': 'MONSTER', 'english': 'Monster'}}, {}),
                    'Monster',
                )

                self.assertEqual(url.startswith('https://'), True)
                self.app.cancel_active_download('other-dl')
                downloader.remove_download_record(
                    magnet=batch.magnet, file_index=0, file_name='Monster - Chapter 11.mkv',
                    stream_url=local_http_url, delete_file=True,
                )
            finally:
                srv.shutdown()
                srv.server_close()

    def test_episode_options_op_ed_combos_and_separate_target_merge(self):
        from anime.services.sources import downloader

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
                patch('anime.services.subtitles.media_probe.probe_media', return_value=fake_probe), \
                patch('anime.services.lastfm.episode_themes_by_role', return_value={}):
            self.app.open_episode_options(
                item,
                use_current_anime=True,
                file_name='Monster - Chapter 14.mkv',
                episode_number=14,
                stream_url=stream_url,
            )
            _flush_events(delay=0.01)
            win = self.app.episode_options_window
            self.assertIsNotNone(win)
            widgets = _collect_widgets_by_id(win)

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
            _flush_events(delay=0.01)
            editor.get_buffer().set_text('1\n00:00:02,000 --> 00:00:06,000\n{\\an8}For the love of life\nPelo amor à vida\n')
            apply_btn.emit('clicked')
            _flush_events(delay=0.01)

            dl_hash = downloader.episode_download_hash(file_name='Monster - Chapter 14.mkv', stream_url=stream_url)
            srt_path = downloader.find_custom_subtitle(file_name='Monster - Chapter 14.mkv', stream_url=stream_url)
            self.assertIsNotNone(srt_path)
            ed_written = srt_path.read_text(encoding='utf-8')
            self.assertIn('00:22:02,000 --> 00:22:06,000', ed_written)
            self.assertNotIn('00:01:32,000', ed_written)

            # Now apply OP — both OP and ED must stay combined in the same custom .srt
            target_op.set_active(True)
            _flush_events(delay=0.01)
            editor.get_buffer().set_text('1\n00:00:01,500 --> 00:00:04,000\n{\\an8}Grain\nGrão\n')
            apply_btn.emit('clicked')
            _flush_events(delay=0.01)

            merged = srt_path.read_text(encoding='utf-8')
            self.assertIn('00:01:31,500 --> 00:01:34,000', merged)
            self.assertIn('00:22:02,000 --> 00:22:06,000', merged)
            self.assertIn('{\\an8}For the love of life', merged)
            self.assertIn('OP + ED', footer_lbl.get_text())
            self.assertTrue(dl_hash)
            win.close()
            _flush_events(delay=0.01)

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

        probe_calls = []

        def slow_probe(*args, **kwargs):
            probe_calls.append(args[0])
            time.sleep(0.15)
            return fake_probe

        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            mkv = Path(home) / 'Monster - Chapter 14.mkv'
            mkv.write_bytes(b'x')
            url = 'https://archive.org/download/monster/Monster%20-%20Chapter%2014.mkv'
            with patch('anime.services.subtitles.media_probe.probe_media', side_effect=slow_probe), \
                    patch('anime.services.lastfm.episode_themes_by_role', return_value={}), \
                    patch.object(self.app, 'find_downloaded_episode', return_value=mkv):
                self.app.open_episode_options(
                    {'title': 'Monster - Chapter 14.mkv', 'stream_url': url},
                    use_current_anime=True,
                    file_name='Monster - Chapter 14.mkv',
                    episode_number=14,
                    stream_url=url,
                )
                _flush_events(rounds=20)
                win = self.app.episode_options_window
                widgets = _collect_widgets_by_id(win)
                self.assertEqual(len(probe_calls), 1)
                self.assertEqual(widgets['op_chapter_combo'].get_selected(), 2)
                self.assertEqual(widgets['ed_chapter_combo'].get_selected(), 4)
                self.assertEqual(widgets['op_start_entry'].get_text(), '00:36')
                self.assertEqual(widgets['op_end_entry'].get_text(), '02:01.500')
                self.assertEqual(widgets['ed_start_entry'].get_text(), '22:26.900')
                self.assertEqual(widgets['ed_end_entry'].get_text(), '23:38.400')
                widgets['target_ed_btn'].set_active(True)
                _flush_events()
                self.assertIn('22:26.900 → 23:38.400', widgets['target_window_label'].get_text())
                win.close()
                _flush_events()

    def test_episode_options_remote_ai_prompt_shows_step_loading_feedback(self):
        fake_probe = {
            'subtitle_tracks': [
                {'sid': 1, 'subtitle_index': 0, 'codec': 'subrip', 'lang': 'por', 'title': 'PT-BR', 'is_text': True},
            ],
            'chapters': [
                {'title': 'Opening', 'start': 90.0, 'end': 180.0, 'duration': 90.0, 'role': 'op'},
            ],
        }
        fake_probe['op_chapter'] = fake_probe['chapters'][0]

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

            with patch('anime.services.subtitles.media_probe.probe_media', return_value=fake_probe), \
                    patch('anime.services.lastfm.episode_themes_by_role', return_value={}), \
                    patch('anime.services.subtitles.media_probe.find_songrec', return_value='/usr/bin/songrec'), \
                    patch('anime.services.subtitles.media_probe.extract_audio_segment', side_effect=slow_extract), \
                    patch('anime.services.subtitles.media_probe.identify_song_with_songrec', side_effect=fake_songrec), \
                    patch('anime.services.subtitles.media_probe.build_segment_timing_report', side_effect=fake_timing_report), \
                    patch.object(self.app, 'find_downloaded_episode', return_value=None):
                self.app.open_episode_options(
                    {'title': 'Monster - Chapter 14.mkv', 'stream_url': url},
                    use_current_anime=True,
                    file_name='Monster - Chapter 14.mkv',
                    episode_number=14,
                    stream_url=url,
                )
                _flush_events(rounds=8)
                win = self.app.episode_options_window
                widgets = _collect_widgets_by_id(win)
                loading_box = widgets['op_loading_box']
                stage_lbl = widgets['op_loading_stage_label']
                detail_lbl = widgets['op_loading_detail_label']
                prompt_btn = widgets['copy_ai_prompt_button']
                editor = widgets['op_timing_text']

                self.assertFalse(loading_box.get_visible())
                prompt_btn.emit('clicked')
                _flush_events(rounds=3)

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
                _flush_events(rounds=5)
                observed_stages.append(stage_lbl.get_text())
                self.assertTrue('3/3' in stage_lbl.get_text() or '2/3' in stage_lbl.get_text(), stage_lbl.get_text())

                finish_gate.set()
                _flush_events(rounds=8)
                self.assertFalse(loading_box.get_visible())
                self.assertTrue(prompt_btn.get_sensitive())
                buf = editor.get_buffer()
                text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True)
                self.assertIn('[OP Linha 1]', text)
                self.assertIn('Grain — Kuniaki Haishima', widgets['op_timing_info_label'].get_text())
                win.close()
                _flush_events(rounds=4)

    def test_episode_options_ed_overlay_keeps_embedded_episode_subtitles_active(self):
        from anime.services.sources import downloader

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

        stream_url = 'https://archive.org/download/monster/Monster%20-%20Chapter%2014.mkv'
        item = {'title': 'Monster - Chapter 14.mkv', 'stream_url': stream_url}

        with tempfile.TemporaryDirectory() as home, \
                patch.object(Path, 'home', return_value=Path(home)), \
                patch('anime.services.subtitles.media_probe.probe_media', return_value=fake_probe), \
                patch('anime.services.lastfm.episode_themes_by_role', return_value={}):
            self.app.open_episode_options(
                item,
                use_current_anime=True,
                file_name='Monster - Chapter 14.mkv',
                episode_number=14,
                stream_url=stream_url,
            )
            _flush_events(rounds=6)
            win = self.app.episode_options_window
            widgets = _collect_widgets_by_id(win)
            widgets['target_ed_btn'].set_active(True)
            _flush_events(rounds=6)
            widgets['op_timing_text'].get_buffer().set_text('1\n00:00:02,000 --> 00:00:06,000\nFor the love of life\n')
            widgets['use_custom_sub_button'].emit('clicked')
            _flush_events(rounds=6)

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
            _flush_events(rounds=6)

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
                patch('anime.services.sources.torrent.acquire_torrent_stream_url', return_value=bridge_url) as mock_acq,
                patch('anime.services.sources.torrent.release_torrent_stream') as mock_rel,
                patch('anime.services.subtitles.media_probe.probe_media', return_value=fake_probe) as mock_probe,
                patch('anime.services.subtitles.media_probe.extract_audio_segment', return_value=audio_wav) as mock_audio,
                patch('anime.services.subtitles.media_probe.find_songrec', return_value='/usr/bin/songrec'),
                patch('anime.services.subtitles.media_probe.identify_song_with_songrec', return_value={'label': 'Kuniaki Haishima - Grain'}),
                patch('anime.services.subtitles.media_probe.build_segment_timing_report', return_value=fake_report) as mock_report,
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
                _flush_events(rounds=20)
                win = self.app.episode_options_window
                widgets = _collect_widgets_by_id(win)

                mock_acq.assert_called_once()
                self.assertEqual(mock_acq.call_args.args[:2], (magnet, 4))
                mock_probe.assert_called_once_with(bridge_url)
                self.assertEqual(widgets['op_chapter_combo'].get_selected(), 1)
                self.assertTrue(widgets['subtitle_track_dropdown'].get_sensitive())
                self.assertTrue(widgets['copy_ai_prompt_button'].get_sensitive())

                widgets['copy_ai_prompt_button'].emit('clicked')
                _flush_events(rounds=20)

                self.assertEqual(mock_audio.call_args.args[0], bridge_url)
                self.assertEqual(mock_report.call_args.args[0], bridge_url)
                self.assertEqual(len(copied), 1)
                self.assertIn('Grain', copied[0])

                win.close()
                _flush_events()
                mock_rel.assert_called_once()
                self.assertEqual(mock_rel.call_args.args[:2], (magnet, 4))


if __name__ == '__main__':
    unittest.main()
