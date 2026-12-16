"""Offline tests for the Anime Nyaa MCP server (stdio, HTTP, live bridge, batches, and OP/ED flow)."""
from __future__ import annotations

import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen

from anime.services import app_control
from anime.services.mcp_core import AnimeMcpServer
from anime.services.mcp_transport import McpHttpServer, serve_stdio
from anime.storage import history, library, settings


class McpServerTests(unittest.TestCase):
    def test_stdio_handshake_tools_resources_and_prompts(self):
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            library.toggle_anime({'id': 19, 'title': {'english': 'Monster', 'romaji': 'MONSTER'}})
            req_lines = [
                json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-03-26'}}),
                json.dumps({'jsonrpc': '2.0', 'method': 'notifications/initialized'}),
                json.dumps({'jsonrpc': '2.0', 'id': 2, 'method': 'ping'}),
                json.dumps({'jsonrpc': '2.0', 'id': 3, 'method': 'tools/list'}),
                json.dumps({'jsonrpc': '2.0', 'id': 4, 'method': 'resources/read', 'params': {'uri': 'anime://library'}}),
                json.dumps({'jsonrpc': '2.0', 'id': 5, 'method': 'prompts/get', 'params': {'name': 'translate_anime_theme', 'arguments': {'anime_title': 'Monster', 'segment_role': 'ed'}}}),
            ]
            # Mix newline JSON and Content-Length framing on the 6th call
            raw_input = '\n'.join(req_lines[:-1]) + '\n'
            cl_body = req_lines[-1]
            raw_input += f'Content-Length: {len(cl_body)}\r\n\r\n{cl_body}'

            in_buf = io.StringIO(raw_input)
            out_buf = io.StringIO()
            rc = serve_stdio(AnimeMcpServer(), stdin=in_buf, stdout=out_buf)
            self.assertEqual(rc, 0)

            responses = [json.loads(line) for line in out_buf.getvalue().strip().splitlines()]
            self.assertEqual([r['id'] for r in responses], [1, 2, 3, 4, 5])
            self.assertEqual(responses[0]['result']['serverInfo']['name'], 'anime-nyaa')
            tool_names = {t['name'] for t in responses[2]['result']['tools']}
            self.assertIn('search_batches', tool_names)
            self.assertIn('list_batch_episodes', tool_names)
            self.assertIn('extract_segment_for_ai', tool_names)
            self.assertIn('apply_custom_subtitle', tool_names)
            self.assertIn('player_control', tool_names)
            self.assertIn('Monster', responses[3]['result']['contents'][0]['text'])
            self.assertIn('apply_custom_subtitle', responses[4]['result']['messages'][0]['content']['text'])

    def test_search_batches_and_list_batch_episodes_with_archive_and_nyaa(self):
        srv = AnimeMcpServer()
        fake_media = {
            'id': 19,
            'title': {'english': 'Monster', 'romaji': 'MONSTER'},
        }
        fake_batch = {
            'title': '[Judas] Monster (Batch)',
            'magnet': 'magnet:?xt=urn:btih:monsterbatch',
            'torrent_url': 'https://nyaa.si/download/123.torrent',
            'size': '12 GiB',
            'seeders': 40,
            'leechers': 2,
            'downloads': 500,
        }
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            library.toggle_favorite_batch(fake_media, fake_batch)
            with patch('anime.services.anilist.media_by_id', return_value=fake_media), \
                    patch('anime.services.nyaa.search', return_value=[{
                        'title': 'Monster Complete Batch 01-74',
                        'magnet': 'magnet:?xt=urn:btih:complete74',
                        'torrent_url': '',
                        'size': '20 GiB',
                        'seeders': 10,
                        'leechers': 1,
                        'downloads': 100,
                    }]):
                resp = srv.handle_message({
                    'jsonrpc': '2.0',
                    'id': 10,
                    'method': 'tools/call',
                    'params': {'name': 'search_batches', 'arguments': {'anime_id': 19}},
                })
            body = json.loads(resp['result']['content'][0]['text'])
            self.assertFalse(resp['result']['isError'])
            self.assertEqual(body['batches'][0]['magnet'], 'magnet:?xt=urn:btih:monsterbatch')
            self.assertTrue(body['batches'][0]['is_favorite'])
            self.assertTrue(any('batch' in q.lower() for q in body['searched_queries']))

            with patch('anime.services.torrent.list_video_files', return_value=[
                {'index': 1, 'name': 'Monster - 14.mkv', 'size': '400 MB', 'size_bytes': 400_000_000},
                {'index': 0, 'name': 'Monster - 01.mkv', 'size': '390 MB', 'size_bytes': 390_000_000},
            ]):
                list_resp = srv.handle_message({
                    'jsonrpc': '2.0',
                    'id': 11,
                    'method': 'tools/call',
                    'params': {'name': 'list_batch_episodes', 'arguments': {'magnet': 'magnet:?xt=urn:btih:monsterbatch'}},
                })
            ep_body = json.loads(list_resp['result']['content'][0]['text'])
            self.assertEqual([e['episode_number'] for e in ep_body['episodes']], [1, 14])

    def test_extract_op_ed_audio_base64_and_apply_merged_subtitles(self):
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

            with patch('anime.services.media_probe.probe_media', return_value=fake_probe), \
                    patch('anime.services.media_probe.extract_audio_segment', side_effect=fake_extract_audio), \
                    patch('anime.services.media_probe.find_songrec', return_value='/usr/bin/songrec'), \
                    patch('anime.services.media_probe.identify_song_with_songrec', return_value={'artist': 'David Sylvian', 'track': 'For the Love of Life', 'label': 'For the Love of Life (David Sylvian)'}), \
                    patch('anime.services.lastfm.episode_themes_by_role', return_value={'ed': {'artist': 'David Sylvian', 'track': 'For the Love of Life'}}), \
                    patch('anime.services.media_probe.build_segment_timing_report', return_value={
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
                            'include_audio_base64': True,
                        },
                    },
                })
                content = ext_resp['result']['content']
                self.assertEqual(len(content), 2)
                self.assertEqual(content[1]['type'], 'audio')
                self.assertEqual(content[1]['mimeType'], 'audio/wav')
                meta = json.loads(content[0]['text'])
                self.assertEqual(meta['recommended_subtitle_sid'], 2)
                self.assertEqual(meta['songrec']['track'], 'For the Love of Life')
                self.assertTrue(Path(meta['audio_path']).is_file())

            # AI applies ED and then OP separately -> both merged cleanly & subtitle_sid=2 saved
            with patch('anime.services.media_probe.probe_media', return_value=fake_probe):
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

    def test_http_transport_and_live_control_bridge_and_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = Path(tmp) / 'ctl.sock'
            received: list[tuple[str, dict]] = []

            def fake_live(action: str, params: dict):
                received.append((action, params))
                if action == 'get_state':
                    return {'current_anime': {'id': 19, 'title': 'Monster'}, 'playback': {'paused': False, 'sid': 2}}
                if action == 'player_control':
                    return {'paused': True, 'sid': 2, 'action': params.get('action')}
                return {'ok': True}

            ctl_srv = app_control.ControlSocketServer(fake_live, socket_path=sock_path)
            ctl_srv.start()

            def socket_forwarder(action: str, params: dict):
                res = app_control.send_control_command(action, params, socket_path=sock_path)
                return res['result'] if res and res.get('ok') else None

            mcp = AnimeMcpServer(live_handler=socket_forwarder)
            http_srv = McpHttpServer(mcp, port=0)
            http_srv.start()
            try:
                with urlopen(f'http://127.0.0.1:{http_srv.port}/health', timeout=3) as resp:
                    health = json.loads(resp.read().decode('utf-8'))
                self.assertTrue(health['ok'])

                req_payload = json.dumps({
                    'jsonrpc': '2.0',
                    'id': 99,
                    'method': 'tools/call',
                    'params': {'name': 'player_control', 'arguments': {'action': 'pause'}},
                }).encode('utf-8')
                req = Request(
                    http_srv.url,
                    data=req_payload,
                    headers={'Content-Type': 'application/json'},
                    method='POST',
                )
                with urlopen(req, timeout=3) as resp:
                    body = json.loads(resp.read().decode('utf-8'))
                self.assertEqual(body['id'], 99)
                self.assertTrue(json.loads(body['result']['content'][0]['text'])['paused'])
                self.assertEqual(received[-1], ('player_control', {'action': 'pause', 'value': None}))
            finally:
                http_srv.stop()
                ctl_srv.stop()

        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            srv = AnimeMcpServer()
            settings.set_mcp_http_port(48999)
            self.assertEqual(settings.mcp_http_port(), 48999)
            srv.handle_message({
                'jsonrpc': '2.0',
                'id': 31,
                'method': 'tools/call',
                'params': {'name': 'set_episode_watched', 'arguments': {'anime_id': 19, 'episode_numbers': [1, 2], 'watched': True}},
            })
            prog = json.loads(srv.handle_message({
                'jsonrpc': '2.0',
                'id': 32,
                'method': 'tools/call',
                'params': {'name': 'get_watch_progress', 'arguments': {'anime_id': 19}},
            })['result']['content'][0]['text'])
            self.assertEqual(prog['watched_episodes'], [1, 2])
            history.record(
                {'title': 'Monster - 01.mkv', 'magnet': 'magnet:?xt=urn:btih:monster01'},
                {'id': 19, 'title': {'english': 'Monster'}},
                episode_number=1,
            )
            hist = json.loads(srv.handle_message({
                'jsonrpc': '2.0',
                'id': 33,
                'method': 'tools/call',
                'params': {'name': 'get_history', 'arguments': {'limit': 5}},
            })['result']['content'][0]['text'])
            self.assertEqual(hist['total'], 1)


if __name__ == '__main__':
    unittest.main()
