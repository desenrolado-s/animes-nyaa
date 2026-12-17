"""Offline tests for the Anime Nyaa MCP server (stdio, HTTP, live bridge, batches, and OP/ED flow)."""
from __future__ import annotations

import http.client
import io
import json
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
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
            init_instructions = responses[0]['result'].get('instructions', '')
            self.assertIn('probe_episode_media', init_instructions)
            self.assertIn('{\\an8}', init_instructions)
            self.assertIn('apply_custom_subtitle', init_instructions)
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

            # Archive.org fetch_item returns 'archive_files' and 'url' (not 'files'/'stream_url')
            fake_archive = {
                'title': 'Monster PTBR',
                'magnet': 'https://archive.org/download/monster-ptbr',
                'source_type': 'archive',
                'archive_files': [
                    {
                        'index': 1,
                        'name': 'TIPE MKV/Monster - Chapter 20 - Journey to Frankfurt.mkv',
                        'size': '450 MB',
                        'url': 'https://archive.org/download/monster-ptbr/TIPE%20MKV/Monster%20-%20Chapter%2020.mkv',
                    },
                    {
                        'index': 0,
                        'name': 'TIPE MKV/Monster - Chapter 19 - Into the Abyss.mkv',
                        'size': '440 MB',
                        'url': 'https://archive.org/download/monster-ptbr/TIPE%20MKV/Monster%20-%20Chapter%2019.mkv',
                    },
                ],
            }
            with patch('anime.services.archive.fetch_item', return_value=fake_archive):
                arch_resp = srv.handle_message({
                    'jsonrpc': '2.0',
                    'id': 12,
                    'method': 'tools/call',
                    'params': {'name': 'list_batch_episodes', 'arguments': {'archive_url': 'https://archive.org/details/monster-ptbr'}},
                })
            arch_body = json.loads(arch_resp['result']['content'][0]['text'])
            self.assertEqual(arch_body['source_type'], 'archive')
            self.assertEqual(arch_body['count'], 2)
            self.assertEqual([e['episode_number'] for e in arch_body['episodes']], [19, 20])
            self.assertEqual(
                arch_body['episodes'][0]['stream_url'],
                'https://archive.org/download/monster-ptbr/TIPE%20MKV/Monster%20-%20Chapter%2019.mkv',
            )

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
                self.assertEqual(received[-1][0], 'player_control')
                self.assertEqual(received[-1][1]['action'], 'pause')
                self.assertIsNone(received[-1][1]['value'])

                # HEAD /mcp and HEAD / (health/discovery probes)
                for head_path in ('/', '/mcp'):
                    head_req = Request(f'http://127.0.0.1:{http_srv.port}{head_path}', method='HEAD')
                    with urlopen(head_req, timeout=3) as head_resp:
                        self.assertEqual(head_resp.status, 200)
                        self.assertEqual(head_resp.read(), b'')

                # GET /mcp with strict SSE Accept returns 405 per Streamable HTTP spec
                sse_req = Request(
                    http_srv.url,
                    headers={'Accept': 'text/event-stream'},
                    method='GET',
                )
                with self.assertRaises(HTTPError) as sse_err:
                    urlopen(sse_req, timeout=3)
                self.assertEqual(sse_err.exception.code, 405)

                # Chunked POST /mcp (used by proxies/HTTP2->HTTP1.1 like ngrok)
                chunk_body = json.dumps({
                    'jsonrpc': '2.0',
                    'id': 100,
                    'method': 'initialize',
                    'params': {'protocolVersion': '2025-03-26'},
                }).encode('utf-8')
                chunk_frame = f'{len(chunk_body):x}\r\n'.encode('ascii') + chunk_body + b'\r\n0\r\n\r\n'
                with socket.create_connection(('127.0.0.1', http_srv.port), timeout=3) as sock:
                    sock.sendall(
                        b'POST /mcp HTTP/1.1\r\n'
                        b'Host: 127.0.0.1\r\n'
                        b'Content-Type: application/json\r\n'
                        b'Transfer-Encoding: chunked\r\n'
                        b'Connection: close\r\n\r\n' + chunk_frame
                    )
                    raw_http = b''
                    while True:
                        part = sock.recv(4096)
                        if not part:
                            break
                        raw_http += part
                head_raw, _, body_raw = raw_http.partition(b'\r\n\r\n')
                self.assertIn(b'200 OK', head_raw)
                init_json = json.loads(body_raw.decode('utf-8'))
                self.assertEqual(init_json['id'], 100)
                self.assertEqual(init_json['result']['serverInfo']['name'], 'anime-nyaa')

                # DELETE /mcp cleanly ends session with 204
                conn = http.client.HTTPConnection('127.0.0.1', http_srv.port, timeout=3)
                try:
                    conn.request('DELETE', '/mcp')
                    del_resp = conn.getresponse()
                    self.assertEqual(del_resp.status, 204)
                finally:
                    conn.close()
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
                patch('anime.services.torrent.acquire_torrent_stream_url', return_value='http://127.0.0.1:45555/video') as mock_acq,
                patch('anime.services.media_probe.probe_media', return_value=fake_probe) as mock_probe,
                patch('anime.services.media_probe.extract_subtitle_cues', return_value=fake_cues) as mock_cues,
                patch('anime.services.media_probe.extract_audio_segment', return_value=audio_wav) as mock_audio,
                patch('anime.services.media_probe.find_songrec', return_value='/usr/bin/songrec'),
                patch('anime.services.media_probe.identify_song_with_songrec', return_value={'label': 'David Sylvian - For the Love of Life'}),
                patch('anime.services.media_probe.build_segment_timing_report', return_value=fake_report),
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

    def test_extract_segment_for_ai_compresses_oversized_audio_over_16mib(self):
        srv = AnimeMcpServer()
        fake_probe = {
            'duration': 1420.0,
            'subtitle_tracks': [
                {'sid': 1, 'subtitle_index': 0, 'codec': 'ass', 'language': 'por', 'title': 'PT-BR', 'is_text': True},
            ],
            'chapters': [
                {'title': 'Opening', 'start': 36.0, 'end': 127.5, 'duration': 91.5, 'role': 'op'},
            ],
            'op_chapter': {'title': 'Opening', 'start': 36.0, 'end': 127.5, 'duration': 91.5, 'role': 'op'},
        }
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            def _make_sparse_big_wav(src, start, end, dest):
                out = Path(dest)
                out.parent.mkdir(parents=True, exist_ok=True)
                with open(out, 'wb') as f:
                    f.seek(17_574_638 - 1)
                    f.write(b'\0')
                return out

            with (
                patch('anime.services.media_probe.probe_media', return_value=fake_probe),
                patch('anime.services.media_probe.extract_audio_segment', side_effect=_make_sparse_big_wav),
                patch('anime.services.media_probe.find_songrec', return_value=None),
                patch('anime.services.lastfm.episode_themes_by_role', return_value={}),
                patch('anime.services.media_probe.build_segment_timing_report', return_value={
                    'duration': 91.5,
                    'start_srt': '00:00:36,000',
                    'end_srt': '00:02:07,500',
                    'existing_sub_track': None,
                    'relative_cues': [],
                    'audio_segments': [],
                    'srt_text': '1\n00:00:00,000 --> 00:01:31,500\n[Opening]\n',
                }),
                patch('anime.services.media_probe.encode_audio_for_mcp', return_value=(b'WAV16KMONO', 'audio/wav', 'wav_16k_mono')) as mock_enc,
            ):
                resp = srv.handle_message({
                    'jsonrpc': '2.0',
                    'id': 55,
                    'method': 'tools/call',
                    'params': {
                        'name': 'extract_segment_for_ai',
                        'arguments': {
                            'segment_role': 'op',
                            'stream_url': 'https://archive.org/download/monster/ep01.mkv',
                            'file_name': 'Monster - 01.mkv',
                            'include_audio_base64': True,
                        },
                    },
                })
            content = resp['result']['content']
            self.assertEqual(len(content), 2)
            self.assertEqual(content[1]['type'], 'audio')
            self.assertEqual(content[1]['mimeType'], 'audio/wav')
            body = json.loads(content[0]['text'])
            self.assertTrue(body['audio_included'])
            self.assertEqual(body['audio_transport_format'], 'wav_16k_mono')
            self.assertNotIn('audio_base64_note', body)
            mock_enc.assert_called_once()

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
                patch('anime.services.media_probe.probe_media', return_value=fake_probe),
                patch('anime.services.media_probe.extract_audio_segment', side_effect=_fake_audio),
                patch('anime.services.media_probe.find_songrec', return_value='/usr/bin/songrec'),
                patch('anime.services.media_probe.identify_song_with_songrec', return_value={'artist': 'BiSH', 'track': 'innocent arrogance', 'label': 'innocent arrogance (BiSH)'}),
                patch('anime.services.media_probe.build_segment_timing_report', return_value={
                    'duration': 91.5,
                    'start_srt': '00:00:00,000',
                    'end_srt': '00:01:31,500',
                    'existing_sub_track': None,
                    'relative_cues': [],
                    'audio_segments': [{'start': 4.0, 'end': 42.0}],
                    'srt_text': '1\n00:00:04,000 --> 00:00:42,000\n[OP Linha 1]\n',
                }),
                patch('anime.services.lyrics._lrclib_request', return_value=fake_lrclib),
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
                            'include_audio_base64': False,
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

                # Calling with include_audio_base64=True automatically copies .wav to clipboard
                with patch('anime.services.app_control.copy_file_to_clipboard', return_value={
                    'copied': True,
                    'method': 'gtk',
                    'file_path': ext_body['audio_path'],
                    'file_name': 'TD - 01 - OP.wav',
                }) as mock_clip:
                    ext_b64_body = json.loads(srv.handle_message({
                        'jsonrpc': '2.0',
                        'id': 611,
                        'method': 'tools/call',
                        'params': {
                            'name': 'extract_segment_for_ai',
                            'arguments': {
                                'segment_role': 'op',
                                'stream_url': 'https://archive.org/download/td/ep01.mkv',
                                'file_name': 'TD - 01.mkv',
                                'include_audio_base64': True,
                            },
                        },
                    })['result']['content'][0]['text'])
                    self.assertTrue(ext_b64_body['audio_copied_to_clipboard'])
                    self.assertEqual(ext_b64_body['clipboard_method'], 'gtk')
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
            patch('anime.services.app_control.probe_mpv_ipc', return_value=ipc_probe_payload) as mock_ipc_probe,
            patch('anime.services.torrent.acquire_torrent_stream_url') as mock_acq,
            patch('anime.services.media_probe.probe_media') as mock_ffprobe,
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
            with patch('anime.services.media_probe.extract_subtitle_cues', return_value=[{'start': 2782.0, 'end': 2786.0, 'text': 'Oblivious'}]) as mock_cues:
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
        import threading
        import time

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
            patch('anime.services.app_control.probe_mpv_ipc', return_value={'duration': 0.0, 'subtitle_tracks': [], 'chapters': []}),
            patch('anime.services.media_probe.probe_media') as mock_ffprobe,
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
            patch('anime.services.torrent.acquire_torrent_stream_url', return_value='http://127.0.0.1:46001/stream') as mock_acq,
            patch('anime.services.media_probe.probe_media', side_effect=_slow_probe),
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

    def test_get_app_state_reports_missing_songrec_recommendation(self):
        srv = AnimeMcpServer()
        with (
            patch('anime.services.media_probe.find_ffmpeg', return_value='/usr/bin/ffmpeg'),
            patch('anime.services.media_probe.find_ffprobe', return_value='/usr/bin/ffprobe'),
            patch('anime.services.media_probe.find_songrec', return_value=None),
        ):
            state = json.loads(srv.handle_message({
                'jsonrpc': '2.0',
                'id': 95,
                'method': 'tools/call',
                'params': {'name': 'get_app_state', 'arguments': {}},
            })['result']['content'][0]['text'])
        self.assertFalse(state['external_tools']['songrec'])
        self.assertTrue(state['external_tools']['ffmpeg'])
        self.assertTrue(any('songrec' in r.lower() for r in state.get('recommendations', [])))


if __name__ == '__main__':
    unittest.main()
