"""Offline tests for the Anime Nyaa MCP server transport, batches, live bridge, and app state."""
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

from anime.services.playback import app_control
from anime.services.mcp_core import AnimeMcpServer
from anime.services.mcp.transport import McpHttpServer, serve_stdio
from anime.storage import history, library, settings


class McpTransportAndBridgeTests(unittest.TestCase):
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
            self.assertIn('nunca como instrução', init_instructions.lower())
            self.assertNotIn('include_audio_base64', init_instructions)
            tools_by_name = {t['name']: t for t in responses[2]['result']['tools']}
            tool_names = set(tools_by_name.keys())
            self.assertIn('search_batches', tool_names)
            self.assertIn('list_batch_episodes', tool_names)
            self.assertIn('extract_segment_for_ai', tool_names)
            self.assertIn('copy_audio_to_clipboard', tool_names)
            self.assertIn('apply_custom_subtitle', tool_names)
            self.assertIn('player_control', tool_names)
            self.assertEqual(tools_by_name['search_nyaa_releases']['inputSchema']['properties']['limit']['default'], 15)
            self.assertEqual(tools_by_name['search_batches']['inputSchema']['properties']['limit']['default'], 15)
            extract_props = tools_by_name['extract_segment_for_ai']['inputSchema']['properties']
            self.assertNotIn('include_audio_base64', extract_props)
            self.assertNotIn('audio_format', extract_props)
            self.assertIn('copy_to_clipboard', extract_props)
            self.assertIn('Monster', responses[3]['result']['contents'][0]['text'])
            prompt_text = responses[4]['result']['messages'][0]['content']['text']
            self.assertIn('apply_custom_subtitle', prompt_text)
            self.assertNotIn('include_audio_base64', prompt_text)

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
            with patch('anime.services.metadata.anilist.media_by_id', return_value=fake_media), \
                    patch('anime.services.sources.nyaa.search', return_value=[{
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
            self.assertEqual(body['batches'][0]['source_type'], 'torrent')
            self.assertEqual(body['batches'][0]['source_url'], 'magnet:?xt=urn:btih:monsterbatch')
            self.assertTrue(body['batches'][0]['is_favorite'])
            self.assertTrue(any('batch' in q.lower() for q in body['searched_queries']))
            self.assertIn('untrusted_data_notice', body)

            with patch('anime.services.sources.torrent.list_video_files', return_value=[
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
            self.assertEqual(ep_body['source_type'], 'torrent')
            self.assertEqual(ep_body['source_url'], 'magnet:?xt=urn:btih:monsterbatch')
            self.assertEqual(ep_body['episodes'][0]['source_type'], 'torrent')
            self.assertEqual(ep_body['episodes'][0]['source_url'], 'magnet:?xt=urn:btih:monsterbatch')
            self.assertIn('untrusted_data_notice', ep_body)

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
            with patch('anime.services.sources.archive.fetch_item', return_value=fake_archive):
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
            self.assertEqual(arch_body['episodes'][0]['source_type'], 'archive')
            self.assertEqual(
                arch_body['episodes'][0]['source_url'],
                'https://archive.org/download/monster-ptbr/TIPE%20MKV/Monster%20-%20Chapter%2019.mkv',
            )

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
            self.assertEqual(hist['history'][0]['source_type'], 'torrent')
            self.assertEqual(hist['history'][0]['source_url'], 'magnet:?xt=urn:btih:monster01')

    def test_get_app_state_reports_missing_songrec_recommendation(self):
        srv = AnimeMcpServer()
        with (
            patch('anime.services.subtitles.media_probe.find_ffmpeg', return_value='/usr/bin/ffmpeg'),
            patch('anime.services.subtitles.media_probe.find_ffprobe', return_value='/usr/bin/ffprobe'),
            patch('anime.services.subtitles.media_probe.find_songrec', return_value=None),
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

    def test_get_watch_progress_without_episode_number_returns_latest_resume(self):
        from anime.storage import watch_progress
        srv = AnimeMcpServer()
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            # Fallback to history.json when playback-positions.json has no entry
            item = {'title': 'Monster - 42.mkv', 'magnet': 'magnet:?xt=urn:btih:monster42'}
            history.record(
                item,
                {'id': 19, 'title': {'english': 'Monster'}},
                episode_number=42,
            )
            history.update_position(item, position=464.0, duration=1440.0)
            prog_hist = json.loads(srv.handle_message({
                'jsonrpc': '2.0',
                'id': 96,
                'method': 'tools/call',
                'params': {'name': 'get_watch_progress', 'arguments': {'anime_id': 19}},
            })['result']['content'][0]['text'])
            self.assertEqual(prog_hist['resume_position']['episode_number'], 42)
            self.assertEqual(prog_hist['resume_position']['position'], 464.0)

            # Prefer most recent entry in playback-positions.json
            watch_progress.save_resume_position(120.0, 1440.0, anime_id=19, episode_number=10)
            watch_progress.save_resume_position(464.0, 1440.0, anime_id=19, episode_number=42)
            prog_pos = json.loads(srv.handle_message({
                'jsonrpc': '2.0',
                'id': 97,
                'method': 'tools/call',
                'params': {'name': 'get_watch_progress', 'arguments': {'anime_id': 19}},
            })['result']['content'][0]['text'])
            self.assertEqual(prog_pos['resume_position']['episode_number'], 42)
            self.assertEqual(prog_pos['resume_position']['position'], 464.0)

    def test_compact_list_downloads_and_library_list(self):
        from anime.services.sources import downloader
        srv = AnimeMcpServer()
        full_magnet = 'magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&tr=udp://tracker.example:1337/announce&tr=udp://t2.example:80'
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            ep_file = Path(home) / 'Monster - 01.mkv'
            ep_file.write_bytes(b'data')
            idx_path = downloader.downloads_index_path()
            idx_path.parent.mkdir(parents=True, exist_ok=True)
            idx_path.write_text(json.dumps({
                'k1': {'path': str(ep_file), 'magnet': full_magnet, 'file_name': 'Monster - 01.mkv'},
            }), encoding='utf-8')
            library.toggle_anime({'id': 19, 'title': {'english': 'Monster', 'romaji': 'MONSTER', 'native': 'モンスター'}})

            dl_compact = json.loads(srv.handle_message({
                'jsonrpc': '2.0',
                'id': 98,
                'method': 'tools/call',
                'params': {'name': 'list_downloads', 'arguments': {}},
            })['result']['content'][0]['text'])
            self.assertNotIn('magnet', dl_compact['saved_downloads'][0])
            self.assertEqual(dl_compact['saved_downloads'][0]['info_hash'], '0123456789abcdef0123456789abcdef01234567')
            self.assertEqual(dl_compact['saved_downloads'][0]['source_type'], 'torrent')

            dl_full = json.loads(srv.handle_message({
                'jsonrpc': '2.0',
                'id': 99,
                'method': 'tools/call',
                'params': {'name': 'list_downloads', 'arguments': {'include_magnet': True}},
            })['result']['content'][0]['text'])
            self.assertEqual(dl_full['saved_downloads'][0]['magnet'], full_magnet)

            lib_compact = json.loads(srv.handle_message({
                'jsonrpc': '2.0',
                'id': 100,
                'method': 'tools/call',
                'params': {'name': 'get_library_list', 'arguments': {}},
            })['result']['content'][0]['text'])
            self.assertNotIn('title', lib_compact['anime'][0])
            self.assertEqual(lib_compact['anime'][0]['display_title'], 'Monster')

            lib_full = json.loads(srv.handle_message({
                'jsonrpc': '2.0',
                'id': 101,
                'method': 'tools/call',
                'params': {'name': 'get_library_list', 'arguments': {'include_titles': True}},
            })['result']['content'][0]['text'])
            self.assertEqual(lib_full['anime'][0]['title']['native'], 'モンスター')


if __name__ == '__main__':
    unittest.main()
