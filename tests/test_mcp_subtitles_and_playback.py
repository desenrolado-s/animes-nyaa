"""Offline tests for MCP OP/ED extraction, subtitles, LRCLIB, torrent probing, and multi-player control."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from anime.services.sources import downloader
from anime.services.mcp_core import AnimeMcpServer


class McpSubtitlesAndPlaybackTests(unittest.TestCase):
    def test_extract_op_ed_clipboard_and_apply_merged_subtitles(self):
        srv = AnimeMcpServer()
        fake_probe = {
            'duration': 1420.0,
            'subtitle_tracks': [
                {'sid': 1, 'subtitle_index': 0, 'codec': 'ass', 'language': 'eng', 'title': 'ENG', 'is_default': False, 'is_text': True},
                {'sid': 2, 'subtitle_index': 1, 'codec': 'ass', 'language': 'por', 'title': 'PT-BR', 'is_default': False, 'is_text': True},
            ],
            'chapters': [
                {'title': 'Chapter 08', 'start': 36.0, 'end': 121.5, 'duration': 85.5, 'role': 'op'},
                {'title': 'Chapter 11', 'start': 1346.0, 'end': 1417.5, 'duration': 71.5, 'role': 'ed'},
            ],
            'op_chapter': {'title': 'Chapter 08', 'start': 36.0, 'end': 121.5, 'duration': 85.5, 'role': 'op'},
            'ed_chapter': {'title': 'Chapter 11', 'start': 1346.0, 'end': 1417.5, 'duration': 71.5, 'role': 'ed'},
        }
        stream_url = 'https://archive.org/download/monster/ep14.mkv'

        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            def fake_extract_audio(src, start, end, dest):
                Path(dest).parent.mkdir(parents=True, exist_ok=True)
                Path(dest).write_bytes(b'RIFFTESTWAVE')
                return Path(dest)

            with patch('anime.services.subtitles.media_probe.probe_media', return_value=fake_probe), \
                    patch('anime.services.subtitles.media_probe.extract_audio_segment', side_effect=fake_extract_audio), \
                    patch('anime.services.subtitles.media_probe.find_songrec', return_value='/usr/bin/songrec'), \
                    patch('anime.services.subtitles.media_probe.identify_song_with_songrec', return_value={'artist': 'David Sylvian', 'track': 'For the Love of Life', 'label': 'For the Love of Life (David Sylvian)'}), \
                    patch('anime.services.lastfm.episode_themes_by_role', return_value={'ed': {'artist': 'David Sylvian', 'track': 'For the Love of Life'}}), \
                    patch('anime.services.playback.app_control.copy_file_to_clipboard', return_value={'copied': True, 'method': 'gtk'}) as mock_clip, \
                    patch('anime.services.subtitles.media_probe.build_segment_timing_report', return_value={
                        'duration': 71.5,
                        'start_srt': '00:22:26,000',
                        'end_srt': '00:23:37,500',
                        'existing_sub_track': None,
                        'relative_cues': [],
                        'audio_segments': [{'start': 2.0, 'end': 8.0}],
                        'srt_text': '1\n00:00:02,000 --> 00:00:08,000\n[ED Linha 1]\n',
                    }):
                ext_resp = srv.handle_message({
                    'jsonrpc': '2.0',
                    'id': 20,
                    'method': 'tools/call',
                    'params': {
                        'name': 'extract_segment_for_ai',
                        'arguments': {
                            'segment_role': 'ed',
                            'stream_url': stream_url,
                            'file_name': 'Monster - 14.mkv',
                            'anime_id': 19,
                            'episode_number': 14,
                            'anime_title': 'Monster',
                            'copy_to_clipboard': True,
                        },
                    },
                })
                content = ext_resp['result']['content']
                self.assertEqual(len(content), 1)
                self.assertEqual(content[0]['type'], 'text')
                meta = json.loads(content[0]['text'])
                self.assertNotIn('audio_included', meta)
                self.assertTrue(meta['audio_copied_to_clipboard'])
                self.assertEqual(meta['clipboard_method'], 'gtk')
                self.assertEqual(meta['recommended_subtitle_sid'], 2)
                self.assertEqual(meta['songrec']['track'], 'For the Love of Life')
                self.assertTrue(Path(meta['audio_path']).is_file())
                mock_clip.assert_called_once()

            # AI applies ED and then OP separately -> both merged cleanly & subtitle_sid=2 saved
            with patch('anime.services.subtitles.media_probe.probe_media', return_value=fake_probe):
                ed_apply = srv.handle_message({
                    'jsonrpc': '2.0',
                    'id': 21,
                    'method': 'tools/call',
                    'params': {
                        'name': 'apply_custom_subtitle',
                        'arguments': {
                            'segment_role': 'ed',
                            'stream_url': stream_url,
                            'file_name': 'Monster - 14.mkv',
                            'anime_title': 'Monster',
                            'srt_text': '```srt\n1\n00:00:02,000 --> 00:00:06,000\n{\\an8}For the love of life\n\n2\n00:00:02,000 --> 00:00:06,000\nPelo amor à vida\n```',
                        },
                    },
                })
                ed_info = json.loads(ed_apply['result']['content'][0]['text'])
                self.assertEqual(ed_info['parts_active'], ['ed'])
                self.assertEqual(ed_info['subtitle_sid'], 2)
                self.assertTrue(ed_info['is_overlay'])

                op_apply = srv.handle_message({
                    'jsonrpc': '2.0',
                    'id': 22,
                    'method': 'tools/call',
                    'params': {
                        'name': 'apply_custom_subtitle',
                        'arguments': {
                            'segment_role': 'op',
                            'stream_url': stream_url,
                            'file_name': 'Monster - 14.mkv',
                            'anime_title': 'Monster',
                            'srt_text': '1\n00:00:01,000 --> 00:00:04,000\nGrain\n',
                        },
                    },
                })
                op_info = json.loads(op_apply['result']['content'][0]['text'])
                self.assertEqual(set(op_info['parts_active']), {'op', 'ed'})
                merged_txt = Path(op_info['srt_path']).read_text(encoding='utf-8')
                self.assertIn('00:00:37,000 --> 00:00:40,000', merged_txt)
                self.assertIn('00:22:28,000 --> 00:22:32,000', merged_txt)
                self.assertIn('{\\an8}For the love of life', merged_txt)

    def test_torrent_episode_probe_and_extract_via_http_bridge(self):
        fake_probe = {
            'format': {'duration': '1420.0'},
            'chapters': [
                {'title': 'Opening', 'start': 90.0, 'end': 180.0, 'duration': 90.0, 'role': 'op'},
                {'title': 'Ending', 'start': 1320.0, 'end': 1410.0, 'duration': 90.0, 'role': 'ed'},
            ],
            'op_chapter': {'title': 'Opening', 'start': 90.0, 'end': 180.0, 'duration': 90.0, 'role': 'op'},
            'ed_chapter': {'title': 'Ending', 'start': 1320.0, 'end': 1410.0, 'duration': 90.0, 'role': 'ed'},
            'subtitle_tracks': [
                {'sid': 1, 'subtitle_index': 0, 'codec': 'ass', 'lang': 'eng', 'title': 'English', 'is_text': True},
            ],
        }
        fake_cues = [
            {'index': 1, 'start': 1322.0, 'end': 1326.0, 'start_srt': '00:22:02,000', 'end_srt': '00:22:06,000', 'text': 'For the love of life'},
        ]
        magnet = 'magnet:?xt=urn:btih:monsterbatch999'

        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            audio_wav = Path(home) / 'Monster_ED.wav'
            audio_wav.write_bytes(b'RIFFdemo')
            fake_report = {
                'duration': 90.0,
                'start_srt': '00:22:00,000',
                'end_srt': '00:23:30,000',
                'existing_sub_track': {'subtitle_index': 0, 'language': 'eng', 'title': 'English'},
                'relative_cues': [{'start': 2.0, 'end': 6.0, 'text': 'For the love of life'}],
                'audio_segments': [],
                'srt_text': '1\n00:00:02,000 --> 00:00:06,000\nFor the love of life\n',
            }
            with (
                patch('anime.services.sources.torrent.acquire_torrent_stream_url', return_value='http://127.0.0.1:45555/video') as mock_acq,
                patch('anime.services.subtitles.media_probe.probe_media', return_value=fake_probe) as mock_probe,
                patch('anime.services.subtitles.media_probe.extract_subtitle_cues', return_value=fake_cues) as mock_cues,
                patch('anime.services.subtitles.media_probe.extract_audio_segment', return_value=audio_wav) as mock_audio,
                patch('anime.services.subtitles.media_probe.find_songrec', return_value='/usr/bin/songrec'),
                patch('anime.services.subtitles.media_probe.identify_song_with_songrec', return_value={'label': 'David Sylvian - For the Love of Life'}),
                patch('anime.services.subtitles.media_probe.build_segment_timing_report', return_value=fake_report),
                patch('anime.services.lastfm.episode_themes_by_role', return_value={}),
            ):
                srv = AnimeMcpServer()
                probe_res = json.loads(srv.handle_message({
                    'jsonrpc': '2.0',
                    'id': 41,
                    'method': 'tools/call',
                    'params': {
                        'name': 'probe_episode_media',
                        'arguments': {
                            'magnet': magnet,
                            'file_index': 2,
                            'file_name': '[Group] Monster - 02.mkv',
                        },
                    },
                })['result']['content'][0]['text'])
                self.assertTrue(probe_res['is_torrent_stream'])
                self.assertEqual(probe_res['source'], 'http://127.0.0.1:45555/video')
                self.assertEqual(probe_res['ed_chapter']['start'], 1320.0)
                mock_acq.assert_called_with(magnet, 2)
                mock_probe.assert_called_once_with('http://127.0.0.1:45555/video')

                cues_res = json.loads(srv.handle_message({
                    'jsonrpc': '2.0',
                    'id': 42,
                    'method': 'tools/call',
                    'params': {
                        'name': 'extract_subtitle_cues',
                        'arguments': {
                            'magnet': magnet,
                            'file_index': 2,
                            'subtitle_index': 0,
                            'start': 1320.0,
                            'end': 1410.0,
                        },
                    },
                })['result']['content'][0]['text'])
                self.assertEqual(cues_res['count'], 1)
                self.assertEqual(cues_res['cues'][0]['text'], 'For the love of life')
                mock_cues.assert_called_once_with('http://127.0.0.1:45555/video', subtitle_index=0, start=1320.0, end=1410.0)

                ai_res = json.loads(srv.handle_message({
                    'jsonrpc': '2.0',
                    'id': 43,
                    'method': 'tools/call',
                    'params': {
                        'name': 'extract_segment_for_ai',
                        'arguments': {
                            'segment_role': 'ed',
                            'magnet': magnet,
                            'file_index': 2,
                            'file_name': '[Group] Monster - 02.mkv',
                            'anime_title': 'Monster',
                        },
                    },
                })['result']['content'][0]['text'])
                self.assertEqual(ai_res['role'], 'ed')
                self.assertEqual(ai_res['audio_path'], str(audio_wav))
                self.assertIn('For the love of life', ai_res['srt_template'])
                self.assertEqual(ai_res['subtitling_guide']['next_step']['tool'], 'apply_custom_subtitle')
                self.assertEqual(mock_audio.call_args.args[0], 'http://127.0.0.1:45555/video')

    def test_apply_custom_subtitle_requires_segment_role(self):
        srv = AnimeMcpServer()
        tools = {t['name']: t for t in srv.tool_definitions()}
        apply_schema = tools['apply_custom_subtitle']['inputSchema']
        self.assertIn('segment_role', apply_schema['required'])
        self.assertNotIn('default', apply_schema['properties']['segment_role'])

        resp = srv.handle_message({
            'jsonrpc': '2.0',
            'id': 55,
            'method': 'tools/call',
            'params': {
                'name': 'apply_custom_subtitle',
                'arguments': {
                    'stream_url': 'https://archive.org/download/monster/ep01.mkv',
                    'file_name': 'Monster - 01.mkv',
                    'srt_text': '1\n00:00:01,000 --> 00:00:04,000\nOi\n',
                },
            },
        })
        self.assertTrue(resp['result']['isError'])
        self.assertIn('segment_role', resp['result']['content'][0]['text'])

    def test_file_path_restricted_to_downloads_directory(self):
        srv = AnimeMcpServer()
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as outside, \
                patch.object(Path, 'home', return_value=Path(home)):
            dl_dir = Path(home) / 'Downloads' / 'AnimeNyaa'
            dl_dir.mkdir(parents=True, exist_ok=True)
            inside_file = dl_dir / 'Monster - 01.wav'
            inside_file.write_bytes(b'RIFF')
            outside_file = Path(outside) / 'secret.txt'
            outside_file.write_text('secret', encoding='utf-8')
            symlink_escape = dl_dir / 'escape.wav'
            symlink_escape.symlink_to(outside_file)

            # Traversal via .., absolute path outside downloads, and symlink escape must all fail
            for bad_path in (str(outside_file), '../../etc/passwd', str(symlink_escape)):
                for tool_name, extra in (
                    ('copy_audio_to_clipboard', {}),
                    ('probe_episode_media', {}),
                    ('apply_custom_subtitle', {'segment_role': 'episode', 'srt_text': '1\n00:00:01,000 --> 00:00:02,000\nOi\n'}),
                    ('play_episode', {}),
                ):
                    resp = srv.handle_message({
                        'jsonrpc': '2.0',
                        'id': 99,
                        'method': 'tools/call',
                        'params': {
                            'name': tool_name,
                            'arguments': {'file_path': bad_path, **extra},
                        },
                    })
                    self.assertTrue(resp['result']['isError'], f'{tool_name} should reject {bad_path}')
                    self.assertIn('pasta de downloads', resp['result']['content'][0]['text'])

            # Valid file inside downloads directory succeeds
            with patch('anime.services.playback.app_control.copy_file_to_clipboard', return_value={'copied': True, 'method': 'gtk'}):
                ok_resp = srv.handle_message({
                    'jsonrpc': '2.0',
                    'id': 100,
                    'method': 'tools/call',
                    'params': {'name': 'copy_audio_to_clipboard', 'arguments': {'file_path': str(inside_file)}},
                })
            self.assertFalse(ok_resp['result']['isError'])
            self.assertTrue(json.loads(ok_resp['result']['content'][0]['text'])['copied'])

    def test_extract_segment_for_ai_populates_lrclib_synced_lyrics_and_search_tool(self):
        srv = AnimeMcpServer()
        fake_probe = {
            'duration': 1420.0,
            'subtitle_tracks': [],
            'chapters': [
                {'title': 'Opening', 'start': 0.0, 'end': 91.5, 'duration': 91.5, 'role': 'op'},
            ],
            'op_chapter': {'title': 'Opening', 'start': 0.0, 'end': 91.5, 'duration': 91.5, 'role': 'op'},
        }
        fake_lrclib = [
            {
                'id': 77,
                'trackName': 'innocent arrogance',
                'artistName': 'BiSH',
                'albumName': 'innocent arrogance',
                'duration': 91.0,
                'syncedLyrics': '[00:04.00]Kimi to ita kioku\n[00:10.50]Innocent arrogance\n',
                'plainLyrics': 'Kimi to ita kioku\nInnocent arrogance',
            },
        ]
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            def _fake_audio(src, start, end, dest):
                p = Path(dest)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b'RIFFTEST')
                return p

            with (
                patch('anime.services.subtitles.media_probe.probe_media', return_value=fake_probe),
                patch('anime.services.subtitles.media_probe.extract_audio_segment', side_effect=_fake_audio),
                patch('anime.services.subtitles.media_probe.find_songrec', return_value='/usr/bin/songrec'),
                patch('anime.services.subtitles.media_probe.identify_song_with_songrec', return_value={'artist': 'BiSH', 'track': 'innocent arrogance', 'label': 'innocent arrogance (BiSH)'}),
                patch('anime.services.subtitles.media_probe.build_segment_timing_report', return_value={
                    'duration': 91.5,
                    'start_srt': '00:00:00,000',
                    'end_srt': '00:01:31,500',
                    'existing_sub_track': None,
                    'relative_cues': [],
                    'audio_segments': [{'start': 4.0, 'end': 42.0}],
                    'srt_text': '1\n00:00:04,000 --> 00:00:42,000\n[OP Linha 1]\n',
                }),
                patch('anime.services.subtitles.lyrics._lrclib_request', return_value=fake_lrclib),
            ):
                ext_body = json.loads(srv.handle_message({
                    'jsonrpc': '2.0',
                    'id': 61,
                    'method': 'tools/call',
                    'params': {
                        'name': 'extract_segment_for_ai',
                        'arguments': {
                            'segment_role': 'op',
                            'stream_url': 'https://archive.org/download/td/ep01.mkv',
                            'file_name': 'TD - 01.mkv',
                        },
                    },
                })['result']['content'][0]['text'])
                self.assertEqual(ext_body['subtitling_guide']['mode'], 'sync_with_audio_and_lyrics_reference')
                self.assertIn('{\\an8}', ext_body['subtitling_guide']['srt_example'])
                self.assertEqual(ext_body['lyrics']['provider'], 'lrclib')
                self.assertEqual(ext_body['lyrics']['matched_from'], 'songrec')
                self.assertIn('Kimi to ita kioku', ext_body['lyrics']['synced_srt_in_window'])
                self.assertIn('LRCLIB', ext_body['ai_prompt'])

                guide_res = srv.handle_message({
                    'jsonrpc': '2.0',
                    'id': 610,
                    'method': 'resources/read',
                    'params': {'uri': 'anime://guide'},
                })
                self.assertIn('apply_custom_subtitle', guide_res['result']['contents'][0]['text'])

                # Calling with copy_to_clipboard=True copies .wav to clipboard without sending audio block
                with patch('anime.services.playback.app_control.copy_file_to_clipboard', return_value={
                    'copied': True,
                    'method': 'gtk',
                    'file_path': ext_body['audio_path'],
                    'file_name': 'TD - 01 - OP.wav',
                }) as mock_clip:
                    ext_clip_resp = srv.handle_message({
                        'jsonrpc': '2.0',
                        'id': 611,
                        'method': 'tools/call',
                        'params': {
                            'name': 'extract_segment_for_ai',
                            'arguments': {
                                'segment_role': 'op',
                                'stream_url': 'https://archive.org/download/td/ep01.mkv',
                                'file_name': 'TD - 01.mkv',
                                'copy_to_clipboard': True,
                            },
                        },
                    })
                    self.assertEqual(len(ext_clip_resp['result']['content']), 1)
                    ext_clip_body = json.loads(ext_clip_resp['result']['content'][0]['text'])
                    self.assertTrue(ext_clip_body['audio_copied_to_clipboard'])
                    self.assertEqual(ext_clip_body['clipboard_method'], 'gtk')
                    mock_clip.assert_called_once()

                    # Standalone copy_audio_to_clipboard reuses _last_audio_path automatically
                    clip_tool = json.loads(srv.handle_message({
                        'jsonrpc': '2.0',
                        'id': 612,
                        'method': 'tools/call',
                        'params': {'name': 'copy_audio_to_clipboard', 'arguments': {}},
                    })['result']['content'][0]['text'])
                    self.assertTrue(clip_tool['copied'])
                    self.assertEqual(mock_clip.call_count, 2)

                tool_body = json.loads(srv.handle_message({
                    'jsonrpc': '2.0',
                    'id': 62,
                    'method': 'tools/call',
                    'params': {
                        'name': 'search_song_lyrics',
                        'arguments': {'artist': 'BiSH', 'track': 'innocent arrogance', 'duration_seconds': 91.5},
                    },
                })['result']['content'][0]['text'])
                self.assertTrue(tool_body['found'])
                self.assertEqual(tool_body['lyrics']['artist_name'], 'BiSH')

    def test_multi_player_ipc_wait_and_stop_all_forwarding(self):
        captured: list[tuple[str, dict]] = []

        def _fake_live(action: str, params: dict):
            captured.append((action, params))
            if action == 'play_episode':
                sid = 2 if params.get('magnet') else 1
                return {'playing': True, 'session_id': sid, 'ipc_socket': f'/tmp/s{sid}.sock', 'active_players_count': sid}
            if action == 'player_control':
                if params.get('action') == 'stop_all':
                    return {'stopped': True, 'closed_session_ids': [1, 2], 'remaining_players': 0}
                return {'session_id': params.get('session_id') or 2, 'paused': True}
            return {'ok': True}

        srv = AnimeMcpServer(live_handler=_fake_live)
        play_res = json.loads(srv.handle_message({
            'jsonrpc': '2.0',
            'id': 71,
            'method': 'tools/call',
            'params': {
                'name': 'play_episode',
                'arguments': {'magnet': 'magnet:?xt=urn:btih:sg0ep23', 'file_index': 22, 'close_existing': False},
            },
        })['result']['content'][0]['text'])
        self.assertEqual(play_res['session_id'], 2)
        self.assertIn('10–60s', play_res['startup_hint'])

        ctl_res = json.loads(srv.handle_message({
            'jsonrpc': '2.0',
            'id': 72,
            'method': 'tools/call',
            'params': {'name': 'player_control', 'arguments': {'action': 'pause', 'session_id': 1, 'wait_seconds': 15}},
        })['result']['content'][0]['text'])
        self.assertEqual(ctl_res['session_id'], 1)
        self.assertEqual(captured[-1][1]['session_id'], 1)
        self.assertEqual(captured[-1][1]['wait_seconds'], 15)

        stop_all = json.loads(srv.handle_message({
            'jsonrpc': '2.0',
            'id': 73,
            'method': 'tools/call',
            'params': {'name': 'player_control', 'arguments': {'action': 'stop_all'}},
        })['result']['content'][0]['text'])
        self.assertEqual(stop_all['closed_session_ids'], [1, 2])

    def test_probe_episode_media_and_extract_reuse_live_mpv_ipc_and_proxy_stream(self):
        magnet = 'magnet:?xt=urn:btih:AABBCCDD11223344556677889900AABBCCDD1122'
        proxy_url = 'http://127.0.0.1:41883/stream'

        def _fake_live(action: str, _params: dict):
            if action == 'get_state':
                return {
                    'players': [{
                        'session_id': 6,
                        'is_current': True,
                        'process_alive': True,
                        'ipc_ready': True,
                        'ipc_socket': '/tmp/fake-knk-6.sock',
                        'magnet': magnet.lower(),
                        'file_index': 0,
                        'file_name': '[Kamigami] Kara no Kyoukai - 01 [BD 1080p].mkv',
                        'proxy_stream_url': proxy_url,
                    }],
                }
            return {}

        ipc_probe_payload = {
            'duration': 2990.0,
            'path': proxy_url,
            'subtitle_tracks': [
                {'stream_index': 2, 'subtitle_index': 0, 'sid': 1, 'language': 'eng', 'title': 'Dialogue', 'codec': 'ass', 'is_default': True, 'is_forced': False, 'is_text': True},
            ],
            'chapters': [
                {'index': 0, 'title': 'Part A', 'start': 0.0, 'end': 2780.0, 'duration': 2780.0, 'role': None},
                {'index': 1, 'title': 'ED', 'start': 2780.0, 'end': 2990.0, 'duration': 210.0, 'role': 'ed'},
            ],
            'op_chapter': None,
            'ed_chapter': {'index': 1, 'title': 'ED', 'start': 2780.0, 'end': 2990.0, 'duration': 210.0, 'role': 'ed'},
        }

        srv = AnimeMcpServer(live_handler=_fake_live)
        with (
            patch('anime.services.playback.app_control.probe_mpv_ipc', return_value=ipc_probe_payload) as mock_ipc_probe,
            patch('anime.services.sources.torrent.acquire_torrent_stream_url') as mock_acq,
            patch('anime.services.subtitles.media_probe.probe_media') as mock_ffprobe,
        ):
            probe_res = json.loads(srv.handle_message({
                'jsonrpc': '2.0',
                'id': 81,
                'method': 'tools/call',
                'params': {
                    'name': 'probe_episode_media',
                    'arguments': {'magnet': magnet, 'file_index': 0},
                },
            })['result']['content'][0]['text'])

            self.assertEqual(probe_res['probed_via'], 'mpv_ipc')
            self.assertTrue(probe_res['live_session_reused'])
            self.assertEqual(probe_res['source'], proxy_url)
            self.assertEqual(probe_res['ed_chapter']['start'], 2780.0)
            mock_ipc_probe.assert_called_once_with('/tmp/fake-knk-6.sock')
            mock_acq.assert_not_called()
            mock_ffprobe.assert_not_called()

            # Also check extract_subtitle_cues reuses live proxy_stream_url without acquire_torrent_stream_url
            with patch('anime.services.subtitles.media_probe.extract_subtitle_cues', return_value=[{'start': 2782.0, 'end': 2786.0, 'text': 'Oblivious'}]) as mock_cues:
                cues_res = json.loads(srv.handle_message({
                    'jsonrpc': '2.0',
                    'id': 82,
                    'method': 'tools/call',
                    'params': {
                        'name': 'extract_subtitle_cues',
                        'arguments': {'session_id': 6, 'subtitle_index': 0, 'start': 2780.0, 'end': 2990.0},
                    },
                })['result']['content'][0]['text'])
            self.assertEqual(cues_res['count'], 1)
            mock_cues.assert_called_once_with(proxy_url, subtitle_index=0, start=2780.0, end=2990.0)
            mock_acq.assert_not_called()

    def test_slow_torrent_probe_and_loading_mpv_avoid_deadline_exceeded(self):
        # 1) Live loading mpv without metadata returns pending_mpv_ipc instead of blocking on ffprobe
        def _loading_live(action: str, _params: dict):
            if action == 'get_state':
                return {
                    'players': [{
                        'session_id': 1,
                        'is_current': True,
                        'process_alive': True,
                        'ipc_ready': True,
                        'ipc_socket': '/tmp/loading-ep22.sock',
                        'phase': 'loading',
                        'status_text': 'Buffer do torrent: 2 peer(s) · 180 KiB/s · 2.4 MiB baixados…',
                        'elapsed_seconds': 24.5,
                        'magnet': 'magnet:?xt=urn:btih:str22ep',
                        'file_index': 21,
                        'proxy_stream_url': 'http://127.0.0.1:40525/stream',
                    }],
                }
            return {}

        srv_loading = AnimeMcpServer(live_handler=_loading_live)
        with (
            patch('anime.services.playback.app_control.probe_mpv_ipc', return_value={'duration': 0.0, 'subtitle_tracks': [], 'chapters': []}),
            patch('anime.services.subtitles.media_probe.probe_media') as mock_ffprobe,
        ):
            res_loading = json.loads(srv_loading.handle_message({
                'jsonrpc': '2.0',
                'id': 91,
                'method': 'tools/call',
                'params': {'name': 'probe_episode_media', 'arguments': {'session_id': 1, 'wait_seconds': 0.05}},
            })['result']['content'][0]['text'])
        self.assertFalse(res_loading['ready'])
        self.assertEqual(res_loading['status'], 'loading')
        self.assertEqual(res_loading['probed_via'], 'pending_mpv_ipc')
        self.assertIn('2 peer(s)', res_loading['status_text'])
        mock_ffprobe.assert_not_called()

        # 2) Cold torrent probe exceeding wait_seconds continues in background and serves cached result on retry
        release_worker = threading.Event()
        magnet = 'magnet:?xt=urn:btih:1122334455667788990011223344556677889900'
        fake_probe = {
            'duration': 1420.0,
            'subtitle_tracks': [
                {'stream_index': 2, 'subtitle_index': 0, 'sid': 1, 'language': 'por', 'title': 'PT-BR', 'codec': 'ass', 'is_default': True, 'is_forced': False, 'is_text': True},
            ],
            'chapters': [
                {'index': 0, 'title': 'Ending', 'start': 1320.0, 'end': 1410.0, 'duration': 90.0, 'role': 'ed'},
            ],
            'op_chapter': None,
            'ed_chapter': {'index': 0, 'title': 'Ending', 'start': 1320.0, 'end': 1410.0, 'duration': 90.0, 'role': 'ed'},
        }

        def _slow_probe(_url):
            release_worker.wait(timeout=3)
            return fake_probe

        srv_cold = AnimeMcpServer()
        with (
            patch('anime.services.sources.torrent.acquire_torrent_stream_url', return_value='http://127.0.0.1:46001/stream') as mock_acq,
            patch('anime.services.subtitles.media_probe.probe_media', side_effect=_slow_probe),
            patch('anime.services.lastfm.episode_themes_by_role', return_value={}),
        ):
            first = json.loads(srv_cold.handle_message({
                'jsonrpc': '2.0',
                'id': 92,
                'method': 'tools/call',
                'params': {'name': 'probe_episode_media', 'arguments': {'magnet': magnet, 'file_index': 21, 'wait_seconds': 0.05}},
            })['result']['content'][0]['text'])
            self.assertFalse(first['ready'])
            self.assertEqual(first['status'], 'probing')
            self.assertEqual(first['probed_via'], 'background_job')

            release_worker.set()
            time.sleep(0.05)

            second = json.loads(srv_cold.handle_message({
                'jsonrpc': '2.0',
                'id': 93,
                'method': 'tools/call',
                'params': {'name': 'probe_episode_media', 'arguments': {'magnet': magnet, 'file_index': 21, 'wait_seconds': 2.0}},
            })['result']['content'][0]['text'])
            self.assertTrue(second['ready'])
            self.assertEqual(second['ed_chapter']['start'], 1320.0)
            mock_acq.assert_called_once()

    def test_apply_custom_subtitle_ignores_loopback_proxy_and_hot_reloads_mpv(self):
        magnet = 'magnet:?xt=urn:btih:16cae483341021afb847bc6d38e49b60e5f81e2b'
        proxy_a = 'http://127.0.0.1:37121/stream'
        proxy_b = 'http://127.0.0.1:35907/stream'
        archive_url = 'https://archive.org/download/example/ep01.mkv'

        # Remote stream URLs keep their exact url| hash
        h_archive = downloader.episode_download_hash(magnet=magnet, stream_url=archive_url)
        h_magnet_only = downloader.episode_download_hash(magnet=magnet)
        self.assertNotEqual(h_archive, h_magnet_only)
        # Ephemeral loopback proxy URLs canonicalize to the magnet info-hash
        self.assertEqual(downloader.episode_download_hash(magnet=magnet, stream_url=proxy_a), h_magnet_only)
        self.assertEqual(downloader.episode_download_hash(magnet=magnet, stream_url=proxy_b), h_magnet_only)

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            fake_sock = tmp_path / 'mpv.sock'
            fake_sock.write_text('', encoding='utf-8')
            sent_cmds: list[list] = []
            track_state = {'loaded': False}
            srt_path_box = {'path': ''}

            def _fake_ipc(_sock, cmd, **_kw):
                sent_cmds.append(cmd)
                if cmd[0] == 'sub-add':
                    srt_path_box['path'] = cmd[1]
                    track_state['loaded'] = True
                    return None
                if cmd == ['get_property', 'track-list']:
                    tracks = [{'id': 12, 'type': 'sub', 'external': False, 'lang': 'pt-BR'}]
                    if track_state['loaded']:
                        tracks.append({
                            'id': 18,
                            'type': 'sub',
                            'external': True,
                            'external-filename': srt_path_box['path'],
                        })
                    return tracks
                return None

            def _fake_live(action: str, _params: dict):
                if action == 'get_state':
                    return {
                        'players': [{
                            'session_id': 2,
                            'is_current': True,
                            'process_alive': True,
                            'ipc_ready': True,
                            'ipc_socket': str(fake_sock),
                            'magnet': magnet,
                            'proxy_stream_url': proxy_b,
                        }],
                    }
                return {}

            srv = AnimeMcpServer(live_handler=_fake_live)
            with (
                patch('anime.services.playback.app_control.send_mpv_ipc_command', side_effect=_fake_ipc),
                patch('anime.services.sources.downloader.custom_subtitles_index_path', return_value=tmp_path / 'subtitles.json'),
                patch('anime.storage.settings.downloads_directory', return_value=tmp_path),
            ):
                res = json.loads(srv.handle_message({
                    'jsonrpc': '2.0',
                    'id': 101,
                    'method': 'tools/call',
                    'params': {
                        'name': 'apply_custom_subtitle',
                        'arguments': {
                            'magnet': magnet,
                            'stream_url': proxy_a,
                            'anime_title': 'Test Anime',
                            'episode_number': 2,
                            'segment_role': 'op',
                            'start': 59.0,
                            'end': 149.0,
                            'subtitle_sid': 12,
                            'srt_text': '1\n00:00:01,000 --> 00:00:04,000\n{\\an8}Test\n\n2\n00:00:01,000 --> 00:00:04,000\nTeste\n',
                        },
                    },
                })['result']['content'][0]['text'])

                self.assertTrue(res['is_overlay'])
                self.assertTrue(res['live_reloaded'])
                self.assertTrue(any(c[0] == 'sub-add' for c in sent_cmds))
                self.assertIn(['set_property', 'sid', 12], sent_cmds)
                self.assertIn(['set_property', 'secondary-sid', 18], sent_cmds)
                self.assertIn(['set_property', 'secondary-sub-pos', 100], sent_cmds)
                self.assertIn(['set_property', 'secondary-sub-ass-override', 'no'], sent_cmds)

                # Re-checking status with magnet alone (no proxy port) still finds it
                status = json.loads(srv.handle_message({
                    'jsonrpc': '2.0',
                    'id': 102,
                    'method': 'tools/call',
                    'params': {
                        'name': 'get_custom_subtitle_status',
                        'arguments': {'magnet': magnet},
                    },
                })['result']['content'][0]['text'])
                self.assertTrue(status['attached'])
                self.assertEqual(status['srt_path'], res['srt_path'])

    def test_extract_and_apply_ass_preserves_styles_and_replaces_primary_sid(self):
        from anime.services.subtitles import media_probe

        sample_ass = (
            '[Script Info]\n'
            'Title: Styled Anime\n'
            'ScriptType: v4.00+\n\n'
            '[V4+ Styles]\n'
            'Format: Name, Fontname, Fontsize, PrimaryColour\n'
            'Style: Default,Noto Sans,42,&H00FFFFFF\n\n'
            '[Events]\n'
            'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
            'Dialogue: 0,0:00:01.00,0:00:04.00,Default,,0,0,0,,{\\pos(100,200)}Oi mundo!\n'
        )
        magnet = 'magnet:?xt=urn:btih:ass1234567890abcdef'
        sent_cmds = []

        def fake_send_ipc(_sock, cmd, timeout=1.5):
            sent_cmds.append(cmd)
            if cmd == ['get_property', 'track-list']:
                if any(c[0] == 'sub-add' for c in sent_cmds):
                    return [{'id': 21, 'type': 'sub', 'external': True, 'external-filename': str(added_path['p'])}]
                return [{'id': 1, 'type': 'sub', 'external': False}]
            return None

        added_path = {'p': ''}
        with tempfile.TemporaryDirectory() as home, \
                patch.object(Path, 'home', return_value=Path(home)):
            srv = AnimeMcpServer()
            from anime.storage import settings

            fake_sock = Path(home) / 'mpv.sock'
            fake_sock.write_text('', encoding='utf-8')
            dl_dir = settings.downloads_directory()
            dl_dir.mkdir(parents=True, exist_ok=True)
            local_mkv = dl_dir / 'ep01.mkv'
            local_mkv.write_text('x', encoding='utf-8')

            with patch.object(
                media_probe, 'extract_subtitle_ass', return_value=sample_ass,
            ) as mock_extract:
                extracted = json.loads(srv.handle_message({
                    'jsonrpc': '2.0',
                    'id': 201,
                    'method': 'tools/call',
                    'params': {
                        'name': 'extract_subtitle_cues',
                        'arguments': {
                            'file_path': str(local_mkv),
                            'subtitle_index': 0,
                            'format': 'ass',
                        },
                    },
                })['result']['content'][0]['text'])
            mock_extract.assert_called_once()
            self.assertEqual(extracted['format'], 'ass')
            self.assertEqual(extracted['count'], 1)
            self.assertIn('[V4+ Styles]', extracted['ass_text'])

            # Reject ASS payload for OP/ED overlay role.
            err_resp = srv.handle_message({
                'jsonrpc': '2.0',
                'id': 202,
                'method': 'tools/call',
                'params': {
                    'name': 'apply_custom_subtitle',
                    'arguments': {
                        'magnet': magnet,
                        'file_name': 'Show - 01.mkv',
                        'segment_role': 'op',
                        'ass_text': sample_ass,
                    },
                },
            })
            self.assertTrue(err_resp['result'].get('isError'))

            live_state = {
                'running': True,
                'players': [{
                    'session_id': 7,
                    'magnet': magnet,
                    'file_name': 'Show - 01.mkv',
                    'ipc_ready': True,
                    'ipc_socket': str(fake_sock),
                }],
            }
            with patch.object(srv._bridge, 'call_live', return_value=live_state), \
                    patch('anime.services.playback.app_control.send_mpv_ipc_command', side_effect=fake_send_ipc):
                applied = json.loads(srv.handle_message({
                    'jsonrpc': '2.0',
                    'id': 203,
                    'method': 'tools/call',
                    'params': {
                        'name': 'apply_custom_subtitle',
                        'arguments': {
                            'magnet': magnet,
                            'file_name': 'Show - 01.mkv',
                            'anime_title': 'Styled Anime',
                            'segment_role': 'episode',
                            'ass_text': f'```ass\n{sample_ass}```',
                        },
                    },
                })['result']['content'][0]['text'])
                added_path['p'] = applied['subtitle_path']
                # Call reload explicitly once added_path is populated to assert exact sid command.
                reloaded = srv._subtitles.reload_live_custom_subtitle(
                    {'magnet': magnet, 'file_name': 'Show - 01.mkv'},
                    Path(applied['subtitle_path']),
                    is_overlay=False,
                    subtitle_sid=None,
                )

            saved = Path(applied['subtitle_path'])
            self.assertEqual(saved.suffix, '.ass')
            self.assertEqual(applied['format'], 'ass')
            self.assertFalse(applied['is_overlay'])
            self.assertTrue(reloaded)
            saved_text = saved.read_text(encoding='utf-8')
            self.assertIn('[V4+ Styles]', saved_text)
            self.assertIn('{\\pos(100,200)}Oi mundo!', saved_text)
            self.assertIn(['set_property', 'sid', 21], sent_cmds)
            self.assertFalse(any(c[:2] == ['set_property', 'secondary-sid'] for c in sent_cmds))

            status = json.loads(srv.handle_message({
                'jsonrpc': '2.0',
                'id': 204,
                'method': 'tools/call',
                'params': {
                    'name': 'get_custom_subtitle_status',
                    'arguments': {'magnet': magnet},
                },
            })['result']['content'][0]['text'])
            self.assertTrue(status['attached'])
            self.assertEqual(status['format'], 'ass')
            self.assertFalse(status['is_overlay'])

    def test_ass_chunked_merge_window_and_remote_srt_truncation_notice(self):
        from anime.services.subtitles import media_probe

        header = (
            '[Script Info]\n'
            'Title: Chunked\n\n'
            '[V4+ Styles]\n'
            'Format: Name, Fontname\n'
            'Style: Default,Arial\n\n'
            '[Events]\n'
            'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
        )
        chunk1 = header + (
            'Dialogue: 0,0:00:10.00,0:00:12.00,Default,,0,0,0,,Fala 1 corrigida\n'
            'Dialogue: 0,0:03:05.00,0:03:07.00,Default,,0,0,0,,Fora da janela 1\n'
        )
        chunk2 = header + (
            'Dialogue: 0,0:03:05.00,0:03:08.00,Default,,0,0,0,,Fala 2 corrigida\n'
        )

        # Merge chunk 1 (0..180) into empty file: drops the 03:05 leak from chunk1.
        after_c1 = media_probe.merge_ass_events_window('', chunk1, start=0.0, end=180.0)
        self.assertIn('Fala 1 corrigida', after_c1)
        self.assertNotIn('Fora da janela 1', after_c1)

        # Merge chunk 2 (180..360): keeps chunk 1 intact and adds chunk 2.
        after_c2 = media_probe.merge_ass_events_window(after_c1, chunk2, start=180.0, end=360.0)
        self.assertIn('[V4+ Styles]', after_c2)
        self.assertIn('Fala 1 corrigida', after_c2)
        self.assertIn('Fala 2 corrigida', after_c2)

        # Re-patching 0..180 replaces only 0..180 and keeps 180..360 intact.
        patch_c1 = header + 'Dialogue: 0,0:00:10.00,0:00:12.00,Default,,0,0,0,,Fala 1 v2\n'
        after_p = media_probe.merge_ass_events_window(after_c2, patch_c1, start=0.0, end=180.0)
        self.assertIn('Fala 1 v2', after_p)
        self.assertNotIn('Fala 1 corrigida', after_p)
        self.assertIn('Fala 2 corrigida', after_p)

        # Apply end-to-end via MCP apply_custom_subtitle with start/end windows.
        magnet = 'magnet:?xt=urn:btih:chunkass1234567890'
        with tempfile.TemporaryDirectory() as home, \
                patch.object(Path, 'home', return_value=Path(home)):
            srv = AnimeMcpServer()
            r1 = json.loads(srv.handle_message({
                'jsonrpc': '2.0',
                'id': 301,
                'method': 'tools/call',
                'params': {
                    'name': 'apply_custom_subtitle',
                    'arguments': {
                        'magnet': magnet,
                        'file_name': 'Show - 02.mkv',
                        'anime_title': 'Chunked',
                        'segment_role': 'episode',
                        'start': 0,
                        'end': 180,
                        'ass_text': chunk1,
                    },
                },
            })['result']['content'][0]['text'])
            r2 = json.loads(srv.handle_message({
                'jsonrpc': '2.0',
                'id': 302,
                'method': 'tools/call',
                'params': {
                    'name': 'apply_custom_subtitle',
                    'arguments': {
                        'magnet': magnet,
                        'file_name': 'Show - 02.mkv',
                        'anime_title': 'Chunked',
                        'segment_role': 'episode',
                        'start': 180,
                        'end': 360,
                        'ass_text': chunk2,
                    },
                },
            })['result']['content'][0]['text'])
            final_text = Path(r2['subtitle_path']).read_text(encoding='utf-8')
            self.assertEqual(r1['subtitle_path'], r2['subtitle_path'])
            self.assertIn('Fala 1 corrigida', final_text)
            self.assertIn('Fala 2 corrigida', final_text)

            # Verify remote SRT extraction without start/end reports truncated=True.
            with patch.object(
                media_probe, 'extract_subtitle_cues',
                return_value=[{'index': 1, 'start': 1.0, 'end': 3.0, 'text': 'Oi'}],
            ):
                ext = json.loads(srv.handle_message({
                    'jsonrpc': '2.0',
                    'id': 303,
                    'method': 'tools/call',
                    'params': {
                        'name': 'extract_subtitle_cues',
                        'arguments': {
                            'stream_url': 'https://archive.org/download/demo/ep01.mkv',
                            'subtitle_index': 0,
                            'format': 'srt',
                        },
                    },
                })['result']['content'][0]['text'])
            self.assertTrue(ext['truncated'])
            self.assertEqual(ext['max_seconds'], 180)
            self.assertIn('180s', ext['note'])

        # Verify timeout error on full remote ASS extraction recommends start/end & download_episode.
        import subprocess as sp
        with patch.object(media_probe, 'find_ffmpeg', return_value='/usr/bin/ffmpeg'), \
                patch.object(media_probe.subprocess, 'run', side_effect=sp.TimeoutExpired(['ffmpeg'], 240)):
            with self.assertRaises(RuntimeError) as ctx:
                media_probe.extract_subtitle_ass('http://127.0.0.1:40000/stream', subtitle_index=1)
            self.assertIn('start', str(ctx.exception))
            self.assertIn('download_episode', str(ctx.exception))


if __name__ == '__main__':
    unittest.main()
