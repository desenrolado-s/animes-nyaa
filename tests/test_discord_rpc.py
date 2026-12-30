"""Unit tests for Discord Rich Presence IPC client, payload builder, and mpv presence controller."""
from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from anime.services import discord_rpc
from anime.services.playback import discord_presence
from anime.storage import settings


class _FakeDiscordRpcClient:
    """In-memory stub recording SET_ACTIVITY and clear calls for controller tests."""

    def __init__(self, *, succeed: bool = True) -> None:
        self.succeed = succeed
        self.connected = False
        self.activities: list[dict | None] = []
        self.clear_calls = 0
        self.closed = False
        self._event = threading.Event()
        self._lock = threading.Lock()

    def set_activity(self, activity: dict | None) -> bool:
        with self._lock:
            if not self.succeed:
                self.connected = False
                return False
            self.connected = True
            self.activities.append(activity)
            self._event.set()
            return True

    def clear_activity(self) -> bool:
        with self._lock:
            self.clear_calls += 1
            self.activities.append(None)
            self._event.set()
            return True

    def close(self) -> None:
        with self._lock:
            self.closed = True
            self.connected = False

    def wait_for(self, predicate, timeout: float = 3.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                if predicate(self.activities):
                    return True
                self._event.clear()
            self._event.wait(timeout=max(0.02, min(0.1, deadline - time.monotonic())))
        with self._lock:
            return bool(predicate(self.activities))


class DiscordRpcPayloadAndSettingsTests(unittest.TestCase):
    def test_settings_default_enabled_and_client_id_override(self):
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            self.assertTrue(settings.discord_rpc_enabled())
            settings.set_discord_rpc_enabled(False)
            self.assertFalse(settings.discord_rpc_enabled())
            settings.set_discord_rpc_enabled(True)
            self.assertTrue(settings.discord_rpc_enabled())

            self.assertFalse(settings.discord_rpc_show_paused())
            settings.set_discord_rpc_show_paused(True)
            self.assertTrue(settings.discord_rpc_show_paused())
            settings.set_discord_rpc_show_paused(False)
            self.assertFalse(settings.discord_rpc_show_paused())

            self.assertFalse(settings.discord_rpc_use_episode_cover())
            settings.set_discord_rpc_use_episode_cover(True)
            self.assertTrue(settings.discord_rpc_use_episode_cover())
            settings.set_discord_rpc_use_episode_cover(False)
            self.assertFalse(settings.discord_rpc_use_episode_cover())

            self.assertEqual(settings.discord_client_id(), '')
            settings.set_discord_client_id('123456789012345678')
            self.assertEqual(settings.discord_client_id(), '123456789012345678')
            settings.set_discord_client_id('')
            self.assertEqual(settings.discord_client_id(), '')

    def test_resolve_client_id_priority(self):
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            with patch.object(discord_rpc, 'DEFAULT_DISCORD_CLIENT_ID', '111'), \
                 patch.dict(os.environ, {}, clear=False):
                os.environ.pop('ANIME_NYAA_DISCORD_CLIENT_ID', None)
                self.assertEqual(discord_rpc.resolve_client_id(), '111')
                settings.set_discord_client_id('222')
                self.assertEqual(discord_rpc.resolve_client_id(), '222')
                with patch.dict(os.environ, {'ANIME_NYAA_DISCORD_CLIENT_ID': '333'}):
                    self.assertEqual(discord_rpc.resolve_client_id(), '333')
                    self.assertEqual(discord_rpc.resolve_client_id('444'), '444')

    def test_build_activity_payload_playing_paused_and_loading(self):
        playing = discord_rpc.build_activity_payload(
            anime_title='Frieren: Beyond Journey\'s End',
            episode_number=12,
            total_episodes=28,
            episode_title='A Real Hero',
            position=300.0,
            duration=1440.0,
            paused=False,
            phase='playing',
            cover_url='https://s4.anilist.co/file/anilistcdn/media/anime/cover/large/frieren.jpg',
            site_url='https://anilist.co/anime/154587',
            language='pt',
            now=1_700_000_000.0,
        )
        self.assertEqual(playing['type'], discord_rpc.ACTIVITY_TYPE_WATCHING)
        self.assertEqual(playing['status_display_type'], discord_rpc.STATUS_DISPLAY_TYPE_DETAILS)
        self.assertEqual(playing['details'], "Frieren: Beyond Journey's End")
        self.assertEqual(playing['state'], 'Ep. 12/28 — A Real Hero')
        self.assertEqual(playing['timestamps'], {'start': 1_699_999_700, 'end': 1_700_001_140})
        self.assertEqual(playing['assets']['large_image'], 'https://s4.anilist.co/file/anilistcdn/media/anime/cover/large/frieren.jpg')
        self.assertEqual(playing['buttons'], [{'label': 'Ver no AniList', 'url': 'https://anilist.co/anime/154587'}])

        with_ep_cover = discord_rpc.build_activity_payload(
            anime_title='Frieren',
            episode_number=12,
            phase='playing',
            cover_url='https://s4.anilist.co/file/anilistcdn/media/anime/cover/large/frieren.jpg',
            episode_cover_url='https://example.com/ep12.jpg',
            use_episode_cover=True,
            language='en',
        )
        self.assertEqual(with_ep_cover['assets']['large_image'], 'https://example.com/ep12.jpg')

        fallback_ep_cover = discord_rpc.build_activity_payload(
            anime_title='Frieren',
            episode_number=12,
            phase='playing',
            cover_url='https://s4.anilist.co/file/anilistcdn/media/anime/cover/large/frieren.jpg',
            episode_cover_url='',
            use_episode_cover=True,
            language='en',
        )
        self.assertEqual(
            fallback_ep_cover['assets']['large_image'],
            'https://s4.anilist.co/file/anilistcdn/media/anime/cover/large/frieren.jpg',
        )

        paused = discord_rpc.build_activity_payload(
            anime_title='Frieren',
            episode_number=12,
            total_episodes=28,
            position=522.0,
            duration=1450.0,
            paused=True,
            phase='playing',
            language='pt',
            now=1_700_000_000.0,
        )
        self.assertNotIn('timestamps', paused)
        self.assertEqual(paused['state'], 'Pausado • Ep. 12/28 (08:42 / 24:10)')

        paused_en = discord_rpc.build_activity_payload(
            anime_title='Frieren',
            episode_number=12,
            position=522.0,
            duration=1450.0,
            paused=True,
            phase='playing',
            language='en',
        )
        self.assertNotIn('timestamps', paused_en)
        self.assertEqual(paused_en['state'], 'Paused • Ep. 12 (08:42 / 24:10)')

        loading = discord_rpc.build_activity_payload(
            fallback_title='[SubsPlease] Frieren - 12 (1080p).mkv',
            episode_number=12,
            phase='loading',
            language='pt',
        )
        self.assertNotIn('timestamps', loading)
        self.assertNotIn('assets', loading)
        self.assertNotIn('buttons', loading)
        self.assertEqual(loading['state'], 'Carregando • Episódio 12')

    def test_build_activity_payload_clamps_long_and_short_strings(self):
        long_title = 'A' * 200
        payload = discord_rpc.build_activity_payload(anime_title=long_title, language='en')
        self.assertLessEqual(len(payload['details']), 128)
        self.assertTrue(payload['details'].endswith('…'))

        short_payload = discord_rpc.build_activity_payload(anime_title='X', language='en')
        self.assertGreaterEqual(len(short_payload['details']), 2)

    def test_build_activity_payload_rounds_timestamps_to_nearest_second(self):
        payload = discord_rpc.build_activity_payload(
            anime_title='Frieren',
            position=10.0,
            duration=100.0,
            phase='playing',
            language='en',
            now=1_700_000_000.9,
        )
        self.assertEqual(payload['timestamps'], {'start': 1_699_999_991, 'end': 1_700_000_091})


class DiscordIpcTransportTests(unittest.TestCase):
    def test_encode_and_recv_frame_roundtrip_over_fake_ipc_server(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            sock_path = os.path.join(tmpdir, 'discord-ipc-0')
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(sock_path)
            server.listen(1)

            received: list[tuple[int, dict]] = []

            def serve():
                conn, _ = server.accept()
                try:
                    op, body = discord_rpc.recv_frame(conn)
                    received.append((op, body))
                    conn.sendall(discord_rpc.encode_frame(discord_rpc.OP_PING, {'nonce': 'p1'}))
                    pong_op, pong_body = discord_rpc.recv_frame(conn)
                    received.append((pong_op, pong_body))
                    conn.sendall(discord_rpc.encode_frame(discord_rpc.OP_FRAME, {'evt': 'READY'}))

                    for _ in range(2):
                        op, body = discord_rpc.recv_frame(conn)
                        received.append((op, body))
                        conn.sendall(discord_rpc.encode_frame(discord_rpc.OP_FRAME, {'cmd': 'SET_ACTIVITY', 'evt': None}))
                except EOFError:
                    pass
                finally:
                    conn.close()
                    server.close()

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()

            client = discord_rpc.DiscordRpcClient(
                client_id='123456789012345678',
                socket_discovery=lambda: [sock_path],
            )
            activity = discord_rpc.build_activity_payload(anime_title='Cowboy Bebop', episode_number=1, language='en')
            self.assertTrue(client.set_activity(activity))
            self.assertTrue(client.clear_activity())
            client.close()
            thread.join(timeout=2.0)

            self.assertGreaterEqual(len(received), 4)
            self.assertEqual(received[0][0], discord_rpc.OP_HANDSHAKE)
            self.assertEqual(received[0][1]['client_id'], '123456789012345678')
            self.assertEqual(received[1][0], discord_rpc.OP_PONG)
            self.assertEqual(received[2][0], discord_rpc.OP_FRAME)
            self.assertEqual(received[2][1]['cmd'], 'SET_ACTIVITY')
            self.assertEqual(received[2][1]['args']['activity']['details'], 'Cowboy Bebop')
            self.assertEqual(received[3][1]['args']['activity'], None)

    def test_connect_returns_false_without_client_id(self):
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)), \
             patch.object(discord_rpc, 'DEFAULT_DISCORD_CLIENT_ID', ''):
            os.environ.pop('ANIME_NYAA_DISCORD_CLIENT_ID', None)
            client = discord_rpc.DiscordRpcClient(socket_discovery=lambda: [])
            self.assertFalse(client.connect())
            self.assertFalse(client.set_activity({'details': 'Test'}))


class DiscordPresenceControllerTests(unittest.TestCase):
    def test_parse_mpv_presence_msg(self):
        self.assertEqual(
            discord_presence.parse_mpv_presence_msg({'event': 'property-change', 'name': 'pause', 'data': True}),
            {'paused': True},
        )
        self.assertEqual(
            discord_presence.parse_mpv_presence_msg({'event': 'property-change', 'name': 'paused-for-cache', 'data': True}),
            {'buffering': True},
        )
        self.assertEqual(
            discord_presence.parse_mpv_presence_msg({'event': 'property-change', 'name': 'time-pos', 'data': 42.5}),
            {'position': 42.5, 'phase': 'playing'},
        )
        self.assertEqual(
            discord_presence.parse_mpv_presence_msg({'error': 'success', 'request_id': 4, 'data': 1440.0}),
            {'duration': 1440.0},
        )
        self.assertEqual(
            discord_presence.parse_mpv_presence_msg({'event': 'playback-restart'}),
            {'phase': 'playing', 'force_sync': True},
        )

    def test_controller_tracks_mpv_ipc_pause_resume_seek_and_cleanup(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            mpv_sock_path = os.path.join(tmpdir, 'mpv.sock')
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(mpv_sock_path)
            server.listen(1)

            conn_ready = threading.Event()
            send_queue: list[dict] = []
            send_cond = threading.Condition()
            stop_server = threading.Event()

            def mpv_server():
                conn, _ = server.accept()
                conn.settimeout(0.2)
                conn_ready.set()
                try:
                    try:
                        conn.recv(4096)
                    except socket.timeout:
                        pass
                    while not stop_server.is_set():
                        with send_cond:
                            while not send_queue and not stop_server.is_set():
                                send_cond.wait(timeout=0.1)
                            batch = list(send_queue)
                            send_queue.clear()
                        for msg in batch:
                            conn.sendall((json.dumps(msg) + '\n').encode('utf-8'))
                except OSError:
                    pass
                finally:
                    conn.close()
                    server.close()

            def emit_mpv(msg: dict) -> None:
                with send_cond:
                    send_queue.append(msg)
                    send_cond.notify_all()

            srv_thread = threading.Thread(target=mpv_server, daemon=True)
            srv_thread.start()

            fake_client = _FakeDiscordRpcClient()
            enabled_flag = [True]
            show_paused_flag = [True]
            controller = discord_presence.DiscordPresenceController(
                client=fake_client,
                is_enabled=lambda: enabled_flag[0],
                show_when_paused=lambda: show_paused_flag[0],
                debounce_seconds=0.02,
                drift_threshold_seconds=3.0,
            )
            try:
                controller.on_session_started(1, {
                    'anime_title': 'Mob Psycho 100',
                    'episode_number': 5,
                    'total_episodes': 12,
                    'ipc_socket': mpv_sock_path,
                    'phase': 'loading',
                })
                self.assertTrue(conn_ready.wait(timeout=2.0))

                emit_mpv({'error': 'success', 'request_id': 4, 'data': 1440.0})
                emit_mpv({'event': 'property-change', 'name': 'time-pos', 'data': 120.0})
                self.assertTrue(fake_client.wait_for(
                    lambda acts: any(a and 'timestamps' in a for a in acts),
                ))

                emit_mpv({'event': 'property-change', 'name': 'pause', 'data': True})
                self.assertTrue(fake_client.wait_for(
                    lambda acts: bool(acts) and acts[-1] is not None and 'timestamps' not in acts[-1]
                    and ('Pausado' in acts[-1]['state'] or 'Paused' in acts[-1]['state']),
                ))

                emit_mpv({'event': 'property-change', 'name': 'pause', 'data': False})
                self.assertTrue(fake_client.wait_for(
                    lambda acts: bool(acts) and acts[-1] is not None and 'timestamps' in acts[-1],
                ))
                before_seek_start = fake_client.activities[-1]['timestamps']['start']

                emit_mpv({'event': 'property-change', 'name': 'time-pos', 'data': 420.0})
                self.assertTrue(fake_client.wait_for(
                    lambda acts: bool(acts) and acts[-1] is not None
                    and 'timestamps' in acts[-1]
                    and abs(acts[-1]['timestamps']['start'] - before_seek_start) >= 200,
                ))

                enabled_flag[0] = False
                controller.set_enabled(False)
                self.assertTrue(fake_client.wait_for(lambda acts: bool(acts) and acts[-1] is None))

                enabled_flag[0] = True
                controller.set_enabled(True)
                self.assertTrue(fake_client.wait_for(lambda acts: bool(acts) and acts[-1] is not None))

                controller.on_session_ended(1)
                self.assertTrue(fake_client.wait_for(lambda acts: bool(acts) and acts[-1] is None))
            finally:
                stop_server.set()
                with send_cond:
                    send_cond.notify_all()
                controller.shutdown()
                srv_thread.join(timeout=2.0)

    def test_controller_switches_between_multiple_sessions(self):
        fake_client = _FakeDiscordRpcClient()
        controller = discord_presence.DiscordPresenceController(
            client=fake_client,
            is_enabled=lambda: True,
            debounce_seconds=0.02,
        )
        try:
            controller.on_session_started(1, {'anime_title': 'Anime One', 'episode_number': 1, 'phase': 'playing', 'duration': 1400.0})
            self.assertTrue(fake_client.wait_for(lambda acts: any(a and a['details'] == 'Anime One' for a in acts)))

            controller.on_session_started(2, {'anime_title': 'Anime Two', 'episode_number': 2, 'phase': 'playing', 'duration': 1400.0})
            self.assertTrue(fake_client.wait_for(lambda acts: bool(acts) and acts[-1] is not None and acts[-1]['details'] == 'Anime Two'))

            controller.on_session_ended(2)
            self.assertTrue(fake_client.wait_for(lambda acts: bool(acts) and acts[-1] is not None and acts[-1]['details'] == 'Anime One'))

            controller.on_session_ended(1)
            self.assertTrue(fake_client.wait_for(lambda acts: bool(acts) and acts[-1] is None))
        finally:
            controller.shutdown()

    def test_controller_clears_presence_on_pause_when_show_paused_disabled(self):
        fake_client = _FakeDiscordRpcClient()
        show_paused_flag = [False]
        controller = discord_presence.DiscordPresenceController(
            client=fake_client,
            is_enabled=lambda: True,
            show_when_paused=lambda: show_paused_flag[0],
            debounce_seconds=0.02,
        )
        try:
            controller.on_session_started(1, {
                'anime_title': 'Vinland Saga',
                'episode_number': 3,
                'phase': 'playing',
                'position': 100.0,
                'duration': 1440.0,
            })
            self.assertTrue(fake_client.wait_for(
                lambda acts: bool(acts) and acts[-1] is not None and 'timestamps' in acts[-1],
            ))

            controller.on_session_updated(1, paused=True)
            self.assertTrue(fake_client.wait_for(lambda acts: bool(acts) and acts[-1] is None))

            show_paused_flag[0] = True
            controller.set_show_when_paused(True)
            self.assertTrue(fake_client.wait_for(
                lambda acts: bool(acts) and acts[-1] is not None and 'timestamps' not in acts[-1]
                and ('Pausado' in acts[-1]['state'] or 'Paused' in acts[-1]['state']),
            ))

            show_paused_flag[0] = False
            controller.set_show_when_paused(False)
            self.assertTrue(fake_client.wait_for(lambda acts: bool(acts) and acts[-1] is None))

            controller.on_session_updated(1, paused=False, position=105.0)
            self.assertTrue(fake_client.wait_for(
                lambda acts: bool(acts) and acts[-1] is not None and 'timestamps' in acts[-1],
            ))
        finally:
            controller.shutdown()

    def test_controller_ignores_stale_progress_when_ipc_connected_and_resyncs_small_drift(self):
        fake_client = _FakeDiscordRpcClient()
        controller = discord_presence.DiscordPresenceController(
            client=fake_client,
            is_enabled=lambda: True,
            debounce_seconds=0.02,
            drift_threshold_seconds=1.5,
            drift_resync_cooldown_seconds=0.0,
        )
        try:
            controller.on_session_started(1, {
                'anime_title': 'Frieren',
                'episode_number': 1,
                'phase': 'playing',
                'position': 100.0,
                'duration': 1440.0,
            })
            self.assertTrue(fake_client.wait_for(lambda acts: len(acts) >= 1 and acts[-1] is not None))
            initial_count = len(fake_client.activities)

            controller.on_session_updated(1, ipc_connected=True, _from_ipc=True)
            controller.on_session_updated(1, position=90.0)
            time.sleep(0.08)
            self.assertEqual(len(fake_client.activities), initial_count)

            controller.on_session_updated(1, position=102.5, _from_ipc=True)
            self.assertTrue(fake_client.wait_for(lambda acts: len(acts) > initial_count))
        finally:
            controller.shutdown()

    def test_controller_hides_presence_while_loading_until_playing(self):
        fake_client = _FakeDiscordRpcClient()
        controller = discord_presence.DiscordPresenceController(
            client=fake_client,
            is_enabled=lambda: True,
            debounce_seconds=0.02,
        )
        try:
            controller.on_session_started(1, {
                'anime_title': 'Frieren',
                'episode_number': 2,
                'phase': 'loading',
            })
            time.sleep(0.08)
            self.assertEqual(fake_client.activities, [])

            controller.on_session_updated(1, phase='playing', position=1.0, duration=1440.0)
            self.assertTrue(fake_client.wait_for(
                lambda acts: bool(acts) and acts[-1] is not None and acts[-1]['details'] == 'Frieren',
            ))

            controller.on_session_started(2, {
                'anime_title': 'Frieren',
                'episode_number': 3,
                'phase': 'loading',
            })
            self.assertTrue(fake_client.wait_for(lambda acts: bool(acts) and acts[-1] is None))
        finally:
            controller.shutdown()

    def test_anilist_button_setting_and_controller_toggle(self):
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            settings.clear_cache()
            self.assertTrue(settings.discord_rpc_show_anilist_button())
            settings.set_discord_rpc_show_anilist_button(False)
            self.assertFalse(settings.discord_rpc_show_anilist_button())
            settings.set_discord_rpc_show_anilist_button(True)
            self.assertTrue(settings.discord_rpc_show_anilist_button())
            settings.clear_cache()

        hidden = discord_rpc.build_activity_payload(
            anime_title='Frieren',
            episode_number=1,
            site_url='https://anilist.co/anime/154587',
            show_anilist_button=False,
            language='pt',
        )
        self.assertNotIn('buttons', hidden)

        show_flag = [True]
        fake_client = _FakeDiscordRpcClient()
        controller = discord_presence.DiscordPresenceController(
            client=fake_client,
            is_enabled=lambda: True,
            show_anilist_button=lambda: show_flag[0],
            debounce_seconds=0.02,
        )
        try:
            controller.on_session_started(1, {
                'anime_title': 'Frieren',
                'episode_number': 1,
                'site_url': 'https://anilist.co/anime/154587',
                'phase': 'playing',
                'position': 10.0,
                'duration': 1440.0,
            })
            self.assertTrue(fake_client.wait_for(
                lambda acts: bool(acts) and acts[-1] is not None and 'buttons' in acts[-1],
            ))

            show_flag[0] = False
            controller.set_show_anilist_button(False)
            self.assertTrue(fake_client.wait_for(
                lambda acts: bool(acts) and acts[-1] is not None and 'buttons' not in acts[-1],
            ))
        finally:
            controller.shutdown()


if __name__ == '__main__':
    unittest.main()
