"""Offline tests for downloads, torrent stream bridge, clipboard, and bundled ffmpeg discovery."""
import http.server
import io
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from anime.services.playback import app_control
from anime.services.sources import downloader, torrent
from anime.services.subtitles import media_probe
from anime.storage import settings


class DownloaderAndTorrentBridgeTests(unittest.TestCase):
    def test_cleanup_temporary_directory_preserves_downloads_directory(self):
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            temp_root = Path(home) / 'temp-storage'
            dl_dir = temp_root / 'anime-nyaa-saved'
            orphan_dir = temp_root / 'anime-nyaa-old-stream'
            dl_dir.mkdir(parents=True)
            orphan_dir.mkdir(parents=True)
            saved_ep = dl_dir / 'Monster - 11.mkv'
            saved_ep.write_bytes(b'video')
            (orphan_dir / 'junk.bin').write_bytes(b'x')
            old = time.time() - 3600
            os.utime(dl_dir, (old, old))
            os.utime(orphan_dir, (old, old))

            settings.set_temporary_directory(temp_root)
            settings.set_downloads_directory(dl_dir)
            self.assertEqual(settings.downloads_directory(), dl_dir.resolve())

            settings.cleanup_temporary_directory()

            self.assertTrue(saved_ep.is_file())
            self.assertFalse(orphan_dir.exists())

    def test_stable_download_hash_and_index_lookup(self):
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            dl_root = Path(home) / 'Downloads' / 'AnimeNyaa'
            self.assertEqual(settings.downloads_directory(), dl_root)

            # Canonical btih extraction ignores different trackers and base32 vs hex casing
            hex_hash = '0123456789abcdef0123456789abcdef01234567'
            m1 = f'magnet:?xt=urn:btih:{hex_hash.upper()}&dn=Monster&tr=http://t1.example'
            m2 = f'magnet:?xt=urn:btih:{hex_hash}&tr=http://t2.example'
            self.assertEqual(downloader.extract_info_hash(m1), hex_hash)
            self.assertEqual(
                downloader.episode_download_hash(magnet=m1, file_index=10, file_name='Monster/Ep 11.mkv'),
                downloader.episode_download_hash(magnet=m2, file_index=10, file_name='Monster/Ep 11.mkv'),
            )

            dl_hash = downloader.episode_download_hash(magnet=m1, file_index=10, file_name='Monster/Ep 11.mkv')
            target = downloader.build_download_path('Monster', 'Monster/Ep 11.mkv', dl_hash)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b'mkv-data')

            downloader.register_download(
                target,
                magnet=m1,
                file_index=10,
                file_name='Monster/Ep 11.mkv',
                anime_id=19,
                episode_number=11,
            )

            # Lookup matches both with and without filename (e.g. from History)
            self.assertEqual(
                downloader.find_existing_download(magnet=m2, file_index=10, file_name='Monster/Ep 11.mkv'),
                target,
            )
            self.assertEqual(
                downloader.find_existing_download(magnet=m2, file_index=10),
                target,
            )

            # Deleting local file prunes stale record cleanly
            target.unlink()
            self.assertIsNone(downloader.find_existing_download(magnet=m2, file_index=10))
            self.assertEqual(downloader.load_index(), {})

    def test_http_download_progress_and_cancellation(self):
        payload = b'A' * 128_000

        class FileHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), FileHandler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
                dest = Path(home) / 'Downloads' / 'ep01.mkv'
                events = []
                out = downloader.download_http_file(
                    f'http://127.0.0.1:{port}/ep01.mkv',
                    dest,
                    on_progress=lambda pct, dl, total, msg: events.append((pct, dl, total, msg)),
                )
                self.assertEqual(out, dest)
                self.assertEqual(dest.read_bytes(), payload)
                self.assertFalse(Path(f'{dest}.part').exists())
                self.assertTrue(any(pct == 100.0 for pct, _d, _t, _m in events))

                # Pre-cancelled download never creates final file or leaves .part
                dest2 = Path(home) / 'Downloads' / 'ep02.mkv'
                cancel_ev = threading.Event()
                cancel_ev.set()
                with self.assertRaises(RuntimeError):
                    downloader.download_http_file(
                        f'http://127.0.0.1:{port}/ep02.mkv',
                        dest2,
                        cancel_event=cancel_ev,
                    )
                self.assertFalse(dest2.exists())
                self.assertFalse(Path(f'{dest2}.part').exists())
        finally:
            srv.shutdown()
            srv.server_close()

    def test_torrent_stream_bridge_acquire_reuse_and_release(self):
        statuses = []
        created_procs = []

        class _FakeBridgeProc:
            def __init__(self):
                self.pid = 43210
                self.stdin = io.StringIO()
                self.stdout = io.StringIO(
                    'STATUS:Fetching torrent metadata...\n'
                    'STREAM_URL:http://127.0.0.1:44444/video\n'
                )
                self._rc = None

            def poll(self):
                return self._rc

            def terminate(self):
                self._rc = 0

            def wait(self, timeout=None):
                self._rc = 0
                return 0

        def _fake_popen(*args, **kwargs):
            proc = _FakeBridgeProc()
            proc._cmd = args[0]
            created_procs.append(proc)
            return proc

        try:
            with (
                tempfile.TemporaryDirectory() as home,
                patch.object(Path, 'home', return_value=Path(home)),
                patch('anime.services.sources.torrent.find_streamer_executable', return_value='/usr/bin/anime-stream'),
                patch('anime.services.sources.torrent._streamer_supports_serve', return_value=True),
                patch('anime.services.sources.torrent._terminate_process', side_effect=lambda p: p.terminate()),
                patch('anime.services.sources.torrent.subprocess.Popen', side_effect=_fake_popen),
            ):
                magnet = 'magnet:?xt=urn:btih:bridge123'
                url1 = torrent.acquire_torrent_stream_url(
                    magnet,
                    file_index=3,
                    owner='ui',
                    on_status=statuses.append,
                )
                url2 = torrent.acquire_torrent_stream_url(
                    magnet,
                    file_index=3,
                    owner='mcp',
                )
                self.assertEqual(url1, 'http://127.0.0.1:44444/video')
                self.assertEqual(url2, url1)
                self.assertEqual(len(created_procs), 1)
                self.assertEqual(created_procs[0]._cmd[:4], ['/usr/bin/anime-stream', 'serve', magnet, '3'])
                self.assertTrue(any('Fetching torrent metadata' in msg for msg in statuses))

                torrent.release_torrent_stream(magnet, file_index=3, owner='ui')
                self.assertIn((magnet, 3), torrent._ACTIVE_BRIDGES)

                torrent.release_torrent_stream(magnet, file_index=3, owner='mcp')
                self.assertNotIn((magnet, 3), torrent._ACTIVE_BRIDGES)
                self.assertEqual(created_procs[0].poll(), 0)
        finally:
            torrent.shutdown_torrent_streams()

    def test_app_control_copy_file_to_clipboard_live_and_wl_copy_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / 'Theme - OP.wav'
            wav.write_bytes(b'RIFFdemo')

            live_calls = []

            def _live(action, params):
                live_calls.append((action, params))
                return {'copied': True, 'method': 'gtk', 'file_path': params['file_path'], 'file_name': wav.name}

            res_live = app_control.copy_file_to_clipboard(wav, live_caller=_live)
            self.assertTrue(res_live['copied'])
            self.assertEqual(res_live['method'], 'gtk')
            self.assertEqual(live_calls[0][0], 'copy_file_to_clipboard')

            # Headless fallback to wl-copy when live app is absent
            captured = {}

            class _FakePipe(io.BytesIO):
                def close(self):
                    captured['stdin_bytes'] = self.getvalue()
                    super().close()

            class _FakeWlProc:
                def __init__(self):
                    self.stdin = _FakePipe()

                def poll(self):
                    return None

            fake_proc = _FakeWlProc()

            def _fake_popen(cmd, **kwargs):
                captured['cmd'] = cmd
                return fake_proc

            with (
                patch.dict(os.environ, {'WAYLAND_DISPLAY': 'wayland-0'}, clear=False),
                patch('anime.services.playback.app_control.send_control_command', return_value=None),
                patch('anime.services.playback.app_control.shutil.which', side_effect=lambda name: '/usr/bin/wl-copy' if name == 'wl-copy' else None),
                patch('anime.services.playback.app_control.subprocess.Popen', side_effect=_fake_popen),
            ):
                res_wl = app_control.copy_file_to_clipboard(wav)
            self.assertEqual(res_wl['method'], 'wl-copy')
            self.assertEqual(captured['cmd'], ['/usr/bin/wl-copy', '--type', 'text/uri-list'])
            self.assertIn(wav.resolve().as_uri().encode('utf-8'), captured['stdin_bytes'])

    def test_find_ffmpeg_prefers_host_binary_over_bundled_appimage_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundled_root = root / 'meipass'
            bundled_bin = bundled_root / 'bin'
            bundled_bin.mkdir(parents=True)
            bundled_ffmpeg = bundled_bin / 'ffmpeg'
            bundled_ffmpeg.write_text('#!/bin/sh\n', encoding='utf-8')
            bundled_ffmpeg.chmod(0o755)

            host_bin = root / 'host_usr_bin'
            host_bin.mkdir()
            host_ffmpeg = host_bin / 'ffmpeg'
            host_ffmpeg.write_text('#!/bin/sh\n', encoding='utf-8')
            host_ffmpeg.chmod(0o755)

            with patch.object(sys, '_MEIPASS', str(bundled_root), create=True):
                # When host PATH also has ffmpeg after _MEIPASS/bin, prefer host ffmpeg
                with patch.dict(os.environ, {'PATH': f'{bundled_bin}{os.pathsep}{host_bin}'}, clear=False):
                    self.assertEqual(media_probe.find_ffmpeg(), str(host_ffmpeg))
                # When host PATH has no ffmpeg, fall back to bundled minimal ffmpeg
                with patch.dict(os.environ, {'PATH': f'{bundled_bin}{os.pathsep}{root / "empty"}'}, clear=False):
                    self.assertEqual(media_probe.find_ffmpeg(), str(bundled_ffmpeg))


if __name__ == '__main__':
    unittest.main()
