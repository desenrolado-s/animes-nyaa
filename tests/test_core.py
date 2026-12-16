"""Offline tests for the application's parsing and local persistence."""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from anime.services import anilist, archive, episode_titles, kitsu, lastfm, mpv_ipc, nyaa, torrent
from anime.storage import history, lastfm_progress, settings, watch_progress
from anime.ui.i18n import tr


class SearchParsingTests(unittest.TestCase):
    def test_nyaa_search_parses_torrent_row(self):
        html = '''<table><tr><td>Anime</td><td><a href="/view/1#comments" class="comments">2</a>
        <a href="/view/1">[Group] Show - 01</a></td>
        <td><a href="magnet:?xt=urn:btih:abc">magnet</a></td><td>1 GiB</td>
        <td>today</td><td>42</td><td>3</td><td>100</td></tr></table>'''
        parser = nyaa._SearchParser()
        parser.feed(html)
        self.assertEqual(parser.rows, [{
            'title': '[Group] Show - 01', 'magnet': 'magnet:?xt=urn:btih:abc',
            'size': '1 GiB', 'date': 'today', 'seeders': '42',
            'leechers': '3', 'downloads': '100',
        }])

    def test_episode_matching_and_batch_detection(self):
        self.assertTrue(nyaa.matches_episode('Show S02E003 1080p', 3))
        self.assertFalse(nyaa.matches_episode('Show S02E013 1080p', 3))
        self.assertTrue(nyaa.is_batch_title('Show Complete 01-24'))
        self.assertTrue(nyaa.is_batch_title(
            'Monster S01 MULTi 480p NF WEB-DL AAC2.0 x264-Tsundere-Raws (READNFO, Multi Subs)'
        ))
        self.assertTrue(nyaa.is_batch_title('Monster.2004.S01.1080p.BluRay.DUAL.FLAC.2.0.x264-Kitsune'))
        self.assertTrue(nyaa.is_batch_title('Pokemon Horizons The Series S01E124-E136 1080p NF WEB-DL'))
        self.assertTrue(nyaa.is_batch_title('Show S01-S02 1080p'))
        self.assertFalse(nyaa.is_batch_title('Show S01E01 1080p'))
        self.assertFalse(nyaa.is_batch_title('Show S01 E01 1080p'))
        self.assertFalse(nyaa.is_batch_title('Show S01 - 01 [1080p]'))
        self.assertFalse(nyaa.is_batch_title('Show S01 05 [1080p]'))
        self.assertFalse(nyaa.matches_episode('[SubsPlease] Show - 11 (1080p) [AAC2.0][AV1][10bit][DDP5.1]', 1))
        self.assertFalse(nyaa.matches_episode('[SubsPlease] Show - 11 (1080p) [AAC2.0][AV1][10bit][DDP5.1]', 2))
        self.assertFalse(nyaa.matches_episode('[SubsPlease] Show - 11 (1080p) [AAC2.0][AV1][10bit][DDP5.1]', 5))
        self.assertFalse(nyaa.matches_episode('[SubsPlease] Show - 11 (1080p) [AAC2.0][AV1][10bit][DDP5.1]', 10))
        self.assertTrue(nyaa.matches_episode('[SubsPlease] Show - 11v2 (1080p) [AV1]', 11))
        self.assertEqual(nyaa.strip_season_from_title('Solo Leveling Season 2 -Arise from the Shadow-'), 'Solo Leveling')
        self.assertEqual(
            nyaa.strip_season_from_title('Kaguya-sama: Love is War -Ultra Romantic-'),
            'Kaguya-sama: Love is War -Ultra Romantic-',
        )
        self.assertEqual(
            nyaa.streaming_sources('[Erai-raws] Fullmetal Alchemist - 01 ~ 64 [1080p NF WEB-DL]'),
            ['NF'],
        )
        self.assertEqual(
            nyaa.streaming_sources('[Anime Time] One Piece (0001-1071) [BD+CR] [1080p]'),
            ['CR'],
        )
        self.assertEqual(
            nyaa.streaming_sources('[Group] Show (NF + CR) [1080p]'),
            ['NF', 'CR'],
        )
        self.assertEqual(nyaa.streaming_sources('[Judas] Show (BD 1080p) [CRC32]'), [])

    def test_parse_view_url(self):
        self.assertEqual(nyaa.parse_view_url('https://nyaa.si/view/2126205'), 'https://nyaa.si/view/2126205')
        self.assertEqual(nyaa.parse_view_url('http://www.nyaa.si/view/2126205/#comments'), 'https://nyaa.si/view/2126205')
        self.assertEqual(nyaa.parse_view_url('  nyaa.si/view/2126205?tab=files  '), 'https://nyaa.si/view/2126205')
        self.assertEqual(nyaa.parse_view_url('https://nyaa.si/download/2126205.torrent'), 'https://nyaa.si/view/2126205')
        self.assertIsNone(nyaa.parse_view_url('Monster S01'))
        self.assertIsNone(nyaa.parse_view_url('https://nyaa.si/?q=Monster'))
        self.assertIsNone(nyaa.parse_view_url('https://example.com/view/2126205'))
        self.assertIsNone(nyaa.parse_view_url('https://nyaa.si/view/not-a-number'))

    def test_fetch_view_parses_torrent_page(self):
        html = '''
        <div class="panel panel-default">
            <div class="panel-heading">
                <h3 class="panel-title">
                    Monster S01 &amp; Extras [Tsundere-Raws]
                </h3>
            </div>
            <div class="panel-body">
                <div class="row">
                    <div class="col-md-1">Category:</div>
                    <div class="col-md-5"><a href="/?c=1_2">English-translated</a></div>
                    <div class="col-md-1">Date:</div>
                    <div class="col-md-5">2026-06-28 04:53 UTC</div>
                </div>
                <div class="row">
                    <div class="col-md-1">Submitter:</div>
                    <div class="col-md-5">Tsundere-Raws</div>
                    <div class="col-md-1">Seeders:</div>
                    <div class="col-md-5"><span style="color: green;">29</span></div>
                </div>
                <div class="row">
                    <div class="col-md-1">Information:</div>
                    <div class="col-md-5">No info</div>
                    <div class="col-md-1">Leechers:</div>
                    <div class="col-md-5"><span style="color: red;">0</span></div>
                </div>
                <div class="row">
                    <div class="col-md-1">File size:</div>
                    <div class="col-md-5">19.2 GiB</div>
                    <div class="col-md-1">Completed:</div>
                    <div class="col-md-5">667</div>
                </div>
            </div>
            <div class="panel-footer clearfix">
                <a href="/download/2126205.torrent">Download</a>
                <a href="magnet:?xt=urn:btih:abc123&amp;dn=Monster">Magnet</a>
            </div>
        </div>
        <div class="panel panel-default">
            <div class="panel-heading"><h3 class="panel-title">File list</h3></div>
        </div>'''
        with patch.object(nyaa, '_fetch_html', return_value=html) as fetch_mock:
            row = nyaa.fetch_view('https://nyaa.si/view/2126205#comments')
        fetch_mock.assert_called_once_with('https://nyaa.si/view/2126205')
        self.assertEqual(row, {
            'title': 'Monster S01 & Extras [Tsundere-Raws]',
            'magnet': 'magnet:?xt=urn:btih:abc123&dn=Monster',
            'torrent_url': 'https://nyaa.si/download/2126205.torrent',
            'seeders': '29',
            'leechers': '0',
            'downloads': '667',
            'size': '19.2 GiB',
            'date': '2026-06-28 04:53 UTC',
        })

    def test_torrent_bencode_extraction_preserves_video_indexes_and_falls_back(self):
        payload = (
            b'd4:infod5:filesl'
            b'd6:lengthi1024e4:pathl9:notes.txtee'
            b'd6:lengthi169000000e4:pathl13:Show - 01.mkvee'
            b'e4:name4:Showee'
        )
        with patch.object(torrent, 'download_torrent_file', return_value=payload):
            files = torrent.list_video_files('magnet:test', torrent_url='https://nyaa.si/download/1.torrent')
        self.assertEqual(files, [{'index': 1, 'name': 'Show/Show - 01.mkv', 'size': '169 MB'}])

        fallback = type('Result', (), {'returncode': 0,
                                      'stdout': '0 Show/Show - 01.mkv (1 GB)\n',
                                      'stderr': ''})()
        with patch.object(torrent, 'download_torrent_file', side_effect=OSError('offline')), \
                patch.object(torrent.shutil, 'which', return_value='/usr/bin/webtorrent'), \
                patch.object(torrent.subprocess, 'run', return_value=fallback):
            files = torrent.list_video_files('magnet:test', torrent_url='https://nyaa.si/download/1.torrent')
        self.assertEqual(files, [{'index': 0, 'name': 'Show/Show - 01.mkv', 'size': '1 GB'}])

    def test_fetch_view_rejects_incomplete_or_invalid_pages(self):
        with self.assertRaises(ValueError):
            nyaa.fetch_view('https://example.com/view/123')
        with patch.object(nyaa, '_fetch_html', return_value='<html><body>Not found</body></html>'):
            with self.assertRaises(ValueError):
                nyaa.fetch_view('https://nyaa.si/view/2126205')

    def test_archive_url_parsing_and_metadata_extraction(self):
        self.assertEqual(
            archive.parse_url('https://archive.org/download/monster-ptbr'),
            'https://archive.org/download/monster-ptbr',
        )
        self.assertEqual(
            archive.parse_url('https://www.archive.org/details/monster-ptbr/#top'),
            'https://archive.org/download/monster-ptbr',
        )
        self.assertEqual(
            archive.parse_url('archive.org/download/monster-ptbr/TIPE%20MKV/'),
            'https://archive.org/download/monster-ptbr/TIPE%20MKV',
        )
        self.assertIsNone(archive.parse_url('https://nyaa.si/view/2126205'))
        self.assertIsNone(archive.parse_url('https://archive.org/about/'))

        metadata = {
            'metadata': {'title': 'Monster PT-BR', 'date': '2024-01-01'},
            'files': [
                {'name': 'LEIA.txt', 'size': '100', 'source': 'original'},
                {'name': 'TIPE MKV/Monster - Chapter 11 - Kinderheim 511.mkv', 'size': '500000000', 'source': 'original'},
                {'name': 'TIPE MKV/Monster - Chapter 11 - Kinderheim 511.mp4', 'size': '300000000', 'source': 'derivative'},
                {'name': 'Other/Extra.mkv', 'size': '100000000', 'source': 'original'},
            ],
        }
        with patch.object(archive, '_fetch_metadata', return_value=metadata):
            item = archive.fetch_item('https://archive.org/download/monster-ptbr/TIPE%20MKV')
        self.assertEqual(item['title'], 'Monster PT-BR')
        self.assertEqual(item['source_type'], 'archive')
        self.assertEqual(item['magnet'], 'https://archive.org/download/monster-ptbr/TIPE%20MKV')
        self.assertEqual(item['file_count'], 1)
        self.assertEqual(item['size'], '500 MB')
        self.assertEqual(item['archive_files'], [{
            'index': 0,
            'name': 'TIPE MKV/Monster - Chapter 11 - Kinderheim 511.mkv',
            'size': '500 MB',
            'url': 'https://archive.org/download/monster-ptbr/TIPE%20MKV/Monster%20-%20Chapter%2011%20-%20Kinderheim%20511.mkv',
        }])
        self.assertEqual(torrent.episode_number('TIPE MKV/Monster - Chapter 11 - Kinderheim 511.mkv'), 11)
        self.assertEqual(torrent.episode_number('Monster - Chapter 55 - Room Number 402.mkv'), 55)

    def test_trusted_group_detection_and_sorting(self):
        self.assertTrue(nyaa.is_trusted_group('[Erai-raws] Jujutsu Kaisen - 01 [1080p]'))
        self.assertTrue(nyaa.is_trusted_group('(Erai-Raws) Jujutsu Kaisen - 01'))
        self.assertTrue(nyaa.is_trusted_group('[feibanyama] One Piece 1000'))
        self.assertFalse(nyaa.is_trusted_group('[OtherGroup] Bleach 01'))
        self.assertFalse(nyaa.is_trusted_group('[Not-Erai-Raws] Jujutsu Kaisen - 01'))
        self.assertFalse(nyaa.is_trusted_group('[Fake-feibanyama] One Piece 1000'))
        self.assertFalse(nyaa.is_trusted_group('[feibanyama-fake] One Piece 1000'))

        releases = [
            {'title': '[OtherGroup] Show - 01', 'seeders': 100},
            {'title': '[Erai-raws] Show - 01', 'seeders': 50},
            {'title': '[feibanyama] Show - 01', 'seeders': 30},
            {'title': '[Random] Show - 01', 'seeders': 120},
        ]
        sorted_releases = nyaa.sort_releases_by_trusted(releases)
        self.assertEqual(sorted_releases[0]['title'], '[Erai-raws] Show - 01')
        self.assertEqual(sorted_releases[1]['title'], '[feibanyama] Show - 01')
        self.assertEqual(sorted_releases[2]['title'], '[OtherGroup] Show - 01')
        self.assertEqual(sorted_releases[3]['title'], '[Random] Show - 01')

    def test_torrent_listing_filters_video_files_and_finds_episode(self):
        result = type('Result', (), {'returncode': 0,
                                    'stdout': '0 Show/Show - 01.mkv (1 GB)\n1 notes.txt (1 KB)\n',
                                    'stderr': ''})()
        with patch.object(torrent, 'find_streamer_executable', return_value='/usr/bin/anime-stream'), \
                patch.object(torrent.subprocess, 'run', return_value=result) as run_mock:
            self.assertEqual(torrent.list_video_files('magnet:test'), [
                {'index': 0, 'name': 'Show/Show - 01.mkv', 'size': '1 GB'}
            ])
            self.assertEqual(run_mock.call_args[0][0], ['/usr/bin/anime-stream', 'list', 'magnet:test'])

        with patch.object(torrent, 'find_streamer_executable', return_value=None), \
                patch.object(torrent.shutil, 'which', return_value='/usr/bin/webtorrent'), \
                patch.object(torrent.subprocess, 'run', return_value=result) as run_mock:
            self.assertEqual(torrent.list_video_files('magnet:test'), [
                {'index': 0, 'name': 'Show/Show - 01.mkv', 'size': '1 GB'}
            ])
            self.assertEqual(
                run_mock.call_args[0][0],
                ['/usr/bin/webtorrent', 'magnet:test', '--select', 'list', '--quiet', '--port', '0'],
            )
        self.assertEqual(torrent.episode_number('Show S02E03.mkv'), 3)
        self.assertEqual(
            torrent.episode_number(
                '[Erai-raws] Fullmetal Alchemist - Brotherhood - 01 ~ 64 (V2) [1080p NF WEB-DL AVC AAC][MultiSub]/'
                '[Erai-raws] Fullmetal Alchemist - Brotherhood - 02 [1080p NF WEB-DL AVC AAC][MultiSub][5909831A].mkv'
            ),
            2,
        )
        self.assertEqual(
            torrent.episode_number('Show - 01 ~ 24/Show - 09v2 [1080p].mkv'),
            9,
        )
        self.assertEqual(torrent.episode_number('Episode 07/video.mp4'), 7)
        self.assertIsNone(torrent.episode_number('Show.mp4'))
        self.assertEqual(
            torrent.parse_episode_info(
                '[Trix] Shingeki no Kyojin - AV1/Season 1/'
                '[Trix] Shingeki no Kyojin S01E01 (01) (BD 1080p AV1) [B77D7B1E].mkv'
            ),
            torrent.EpisodeInfo(season=1, episode=1, is_extra=False),
        )
        self.assertEqual(
            torrent.parse_episode_info(
                '[Trix] Shingeki no Kyojin - AV1/Season 2/'
                '[Trix] Shingeki no Kyojin S02E01 (26) (BD 1080p AV1) [674A7D1F].mkv'
            ),
            torrent.EpisodeInfo(season=2, episode=1, is_extra=False),
        )
        self.assertEqual(
            torrent.parse_episode_info('[Trix] Shingeki no Kyojin - AV1/OVAs/[Trix] Shingeki no Kyojin OVA 01.mkv'),
            torrent.EpisodeInfo(season=None, episode=1, is_extra=True),
        )
        self.assertEqual(
            torrent.parse_episode_info('Show/Season 3/05.mkv'),
            torrent.EpisodeInfo(season=3, episode=5, is_extra=False),
        )
        self.assertEqual(
            torrent.parse_episode_info('[Group] Special A - 01.mkv'),
            torrent.EpisodeInfo(season=None, episode=1, is_extra=False),
        )
        self.assertEqual(nyaa.season_number_from_title('Attack on Titan 2nd Season'), 2)
        self.assertEqual(
            torrent.parse_episode_info(
                'Kimetsu no Yaiba/Kimetsu no Yaiba Hashira Geiko-hen/'
                '[DB]Kimetsu no Yaiba Hashira Geiko-hen_-_01_(Dual Audio_10bit_BD1080p_x265).mkv'
            ),
            torrent.EpisodeInfo(season=None, episode=1, is_extra=False),
        )
        self.assertEqual(
            torrent.parse_episode_info(
                '[Anime Time] One Piece (0001-1071+Movies+Specials) [BD+CR] [1080p][AV1]/'
                'Season 01 - East Blue/[Anime Time] One Piece - 0001 - Pilot.mkv'
            ),
            torrent.EpisodeInfo(season=1, episode=1, is_extra=False),
        )
        self.assertEqual(
            torrent.parse_episode_info(
                '[Anime Time] One Piece (0001-1071+Movies+Specials)/'
                'Season 20/[Anime Time] One Piece - 1000 - Overwhelming Strength!.mkv'
            ),
            torrent.EpisodeInfo(season=20, episode=1000, is_extra=False),
        )
        self.assertEqual(
            torrent.parse_episode_info(
                '[Trix] Steins;Gate (COMPLETE) (BD 1080p AV1 Opus)/'
                'Steins;Gate - The Movie - Load Region of Deja Vu/'
                '[Trix] Steins;Gate - The Movie - Load Region of Deja Vu [88035558].mkv'
            ),
            torrent.EpisodeInfo(season=None, episode=None, is_extra=True),
        )
        self.assertEqual(
            torrent.parse_episode_info('[Judas] Jujutsu Kaisen (Season 1)/[Judas] Jujutsu Kaisen - S01SP1.mkv'),
            torrent.EpisodeInfo(season=1, episode=1, is_extra=True),
        )
        self.assertEqual(
            torrent.parse_episode_info('[Erai-raws] 86 Part 2/[Erai-raws] 86 Part 2 - 07_5 [1080p].mkv'),
            torrent.EpisodeInfo(season=None, episode=7, is_extra=True),
        )
        self.assertEqual(
            torrent.parse_episode_info('[Erai-raws] 86 Part 2/[Erai-raws] 86 Part 2 - SP [1080p].mkv'),
            torrent.EpisodeInfo(season=None, episode=None, is_extra=True),
        )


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
        import threading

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
        self.assertTrue(mpv_ipc.is_playback_started_msg({'event': 'file-loaded'}))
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
        from unittest.mock import MagicMock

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


class EpisodeMetadataTests(unittest.TestCase):
    def test_kitsu_metadata_fetches_titles_covers_and_skips_placeholders(self):
        mapping_payload = {'included': [{'type': 'anime', 'id': '46474'}]}
        episodes_payload = {
            'data': [
                {
                    'attributes': {
                        'number': 1,
                        'canonicalTitle': 'Episode 1',
                        'titles': {'en': 'Episode 1'},
                        'thumbnail': {'small': 'https://media.kitsu.app/ep1.jpg'},
                    },
                },
                {
                    'attributes': {
                        'number': 2,
                        'canonicalTitle': "It Didn't Have to Be Magic",
                        'thumbnail': {'medium': 'https://media.kitsu.app/ep2.jpg'},
                    },
                },
            ],
            'links': {},
        }

        def fake_get_json(url, timeout=10):
            if '/mappings?' in url:
                return mapping_payload
            return episodes_payload

        with patch.object(kitsu, '_get_json', side_effect=fake_get_json):
            titles, covers = kitsu.get_episode_metadata(anilist_id=154587, mal_id=52991)

        self.assertEqual(titles, {2: "It Didn't Have to Be Magic"})
        self.assertEqual(covers, {1: 'https://media.kitsu.app/ep1.jpg', 2: 'https://media.kitsu.app/ep2.jpg'})

    def test_episode_metadata_merges_jikan_and_kitsu_with_cache_and_fallback(self):
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            with patch.object(
                episode_titles,
                '_fetch_jikan_metadata',
                return_value=({1: 'Jikan Ep 1'}, {1: 'https://cdn.myanimelist.net/ep1.jpg'}, {1: '2023-09-29'}),
            ), patch.object(
                kitsu,
                'get_episode_metadata_full',
                return_value=(
                    {1: 'Kitsu Ep 1', 2: 'Kitsu Ep 2'},
                    {1: 'https://media.kitsu.app/ep1.jpg', 2: 'https://media.kitsu.app/ep2.jpg'},
                    {2: '2023-10-06'},
                ),
            ):
                titles, covers = episode_titles.get_episode_metadata(mal_id=52991, anilist_id=154587)

            # Jikan title takes priority while Kitsu fills missing episode 2; Kitsu covers take priority
            self.assertEqual(titles, {1: 'Jikan Ep 1', 2: 'Kitsu Ep 2'})
            self.assertEqual(covers, {1: 'https://media.kitsu.app/ep1.jpg', 2: 'https://media.kitsu.app/ep2.jpg'})
            self.assertEqual(
                episode_titles.get_cached_airdates(mal_id=52991, anilist_id=154587),
                {1: '2023-09-29', 2: '2023-10-06'},
            )

            # Second call hits fresh local metadata cache without touching network
            with patch.object(episode_titles, '_fetch_jikan_metadata', side_effect=AssertionError('should use cache')), \
                    patch.object(kitsu, 'get_episode_metadata_full', side_effect=AssertionError('should use cache')):
                cached_titles, cached_covers = episode_titles.get_episode_metadata(mal_id=52991, anilist_id=154587)
            self.assertEqual(cached_titles, {1: 'Jikan Ep 1', 2: 'Kitsu Ep 2'})
            self.assertEqual(cached_covers, {1: 'https://media.kitsu.app/ep1.jpg', 2: 'https://media.kitsu.app/ep2.jpg'})

            # If Jikan fails completely, Kitsu still provides titles and covers
            with patch.object(episode_titles, '_fetch_jikan_metadata', side_effect=RuntimeError('jikan down')), \
                    patch.object(kitsu, 'get_episode_metadata_full', return_value=({1: 'Kitsu Only'}, {1: 'https://media.kitsu.app/only.jpg'}, {})):
                t2, c2 = episode_titles.get_episode_metadata(mal_id=99999, anilist_id=88888)
            self.assertEqual(t2, {1: 'Kitsu Only'})
            self.assertEqual(c2, {1: 'https://media.kitsu.app/only.jpg'})

    def test_anilist_streaming_episodes_and_progressive_update(self):
        media = {
            'streamingEpisodes': [
                {'title': 'Episode 1 - A Tiny Happenstance', 'thumbnail': 'https://img.example/1.jpg'},
                {'title': '2 - You Wear More Than One Face', 'thumbnail': 'https://img.example/2.jpg'},
            ],
        }
        seed_t, seed_c = anilist.streaming_episodes_metadata(media)
        self.assertEqual(seed_t, {1: 'A Tiny Happenstance', 2: 'You Wear More Than One Face'})
        self.assertEqual(seed_c, {1: 'https://img.example/1.jpg', 2: 'https://img.example/2.jpg'})

        updates = []
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            with patch.object(episode_titles, '_fetch_jikan_metadata', return_value=({}, {}, {})), \
                    patch.object(kitsu, 'get_episode_metadata_full', return_value=({3: 'Kitsu Ep 3'}, {3: 'https://media.kitsu.app/3.jpg'}, {3: '2026-01-03'})):
                t, c = episode_titles.get_episode_metadata(
                    mal_id=42897,
                    anilist_id=124080,
                    seed_titles=seed_t,
                    seed_covers=seed_c,
                    on_update=lambda ut, uc: updates.append((ut, uc)),
                )
        self.assertEqual(len(updates), 1)
        self.assertEqual(t, {1: 'A Tiny Happenstance', 2: 'You Wear More Than One Face', 3: 'Kitsu Ep 3'})
        self.assertEqual(c, {1: 'https://img.example/1.jpg', 2: 'https://img.example/2.jpg', 3: 'https://media.kitsu.app/3.jpg'})


if __name__ == '__main__':
    unittest.main()
