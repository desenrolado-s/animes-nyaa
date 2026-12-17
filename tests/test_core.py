"""Offline tests for the application's parsing and local persistence."""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from anime.services import anilist, archive, downloader, episode_titles, kitsu, lastfm, media_probe, mpv_ipc, nyaa, torrent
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


class DownloaderAndMediaProbeTests(unittest.TestCase):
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
        import http.server
        import threading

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

    def test_media_probe_parses_multisubs_generic_chapters_and_srt_cues(self):
        stderr_sample = """Input #0, matroska,webm, from '/tmp/Monster - Chapter 11.mkv':
  Duration: 00:24:00.00, start: 0.000000, bitrate: 2500 kb/s
  Chapters:
    Chapter #0:0: start 0.000000, end 60.000000
      Metadata:
        title           : Chapter 01
    Chapter #0:1: start 60.000000, end 150.000000
      Metadata:
        title           : Chapter 02
    Chapter #0:2: start 150.000000, end 1300.000000
      Metadata:
        title           : Chapter 03
    Chapter #0:3: start 1300.000000, end 1390.000000
      Metadata:
        title           : Chapter 04
  Stream #0:0: Video: h264 (High), yuv420p, 1920x1080
  Stream #0:1(jpn): Audio: aac
  Stream #0:2(por): Subtitle: ass (ssa) (default)
    Metadata:
      title           : Português (Brasil)
  Stream #0:3(eng): Subtitle: subrip
    Metadata:
      title           : English [Full]
  Stream #0:4(jpn): Subtitle: hdmv_pgs_subtitle
    Metadata:
      title           : Japanese PGS
"""
        parsed = media_probe.parse_ffmpeg_probe_output(stderr_sample)
        self.assertAlmostEqual(parsed['duration'], 1440.0)
        self.assertEqual(len(parsed['subtitle_tracks']), 3)
        self.assertEqual(parsed['subtitle_tracks'][0]['language'], 'por')
        self.assertEqual(parsed['subtitle_tracks'][0]['sid'], 1)
        self.assertTrue(parsed['subtitle_tracks'][0]['is_default'])
        self.assertTrue(parsed['subtitle_tracks'][0]['is_text'])
        self.assertEqual(parsed['subtitle_tracks'][1]['language'], 'eng')
        self.assertEqual(parsed['subtitle_tracks'][1]['sid'], 2)
        self.assertFalse(parsed['subtitle_tracks'][2]['is_text'])

        self.assertIsNotNone(parsed['op_chapter'])
        self.assertEqual(parsed['op_chapter']['title'], 'Chapter 02')
        self.assertEqual(parsed['op_chapter']['role'], 'op')
        self.assertIsNotNone(parsed['ed_chapter'])
        self.assertEqual(parsed['ed_chapter']['title'], 'Chapter 04')
        self.assertEqual(parsed['ed_chapter']['role'], 'ed')

        srt_sample = (
            "1\n00:00:30,000 --> 00:00:35,000\n<i>Prologue</i>\n\n"
            "2\n00:01:05,000 --> 00:01:12,000\n{\\pos(10,10)}Opening Line\n\n"
            "3\n00:22:00,000 --> 00:22:05,000\nEnding Line\n"
        )
        op_cues = media_probe.parse_srt_cues(srt_sample, start_filter=60.0, end_filter=150.0)
        self.assertEqual(len(op_cues), 1)
        self.assertEqual(op_cues[0]['text'], 'Opening Line')
        ed_cues = media_probe.parse_srt_cues(srt_sample, start_filter=1300.0, end_filter=1390.0)
        self.assertEqual(len(ed_cues), 1)
        self.assertEqual(ed_cues[0]['text'], 'Ending Line')

    def test_probe_media_uses_45s_timeout_for_remote_links(self):
        recorded_timeouts = []
        recorded_cmds = []

        class FakeResult:
            returncode = 0
            stdout = '{"format": {"duration": "1440.0"}, "streams": [], "chapters": []}'
            stderr = ''

        def fake_run(cmd, **kwargs):
            recorded_cmds.append(cmd)
            recorded_timeouts.append(kwargs.get('timeout'))
            return FakeResult()

        with patch.object(media_probe, 'find_ffprobe', return_value='/usr/bin/ffprobe'), \
                patch.object(media_probe, 'find_ffmpeg', return_value='/usr/bin/ffmpeg'), \
                patch.object(media_probe.subprocess, 'run', side_effect=fake_run):
            media_probe.probe_media('https://archive.org/download/monster/ep01.mkv')
            media_probe.probe_media('/tmp/local_ep01.mkv')
            media_probe.extract_subtitle_cues('https://archive.org/download/monster/ep01.mkv', start=1300.0, end=1370.0)
            media_probe.extract_subtitle_cues('/tmp/local_ep01.mkv', start=1300.0, end=1370.0)

        self.assertEqual(recorded_timeouts, [45, 15, 90, 20])
        self.assertIn('-vn', recorded_cmds[2])
        self.assertIn('-an', recorded_cmds[2])
        self.assertIn('-dn', recorded_cmds[2])

    def test_opening_timing_audio_extraction_and_silence_segments(self):
        self.assertAlmostEqual(media_probe.parse_timestamp_seconds('01:30'), 90.0)
        self.assertAlmostEqual(media_probe.parse_timestamp_seconds('00:01:30,500'), 90.5)
        self.assertIsNone(media_probe.parse_timestamp_seconds('bad-time'))
        self.assertEqual(media_probe.format_srt_timestamp(90.5), '00:01:30,500')
        self.assertEqual(media_probe.format_ass_timestamp(90.5), '0:01:30.50')
        self.assertEqual(media_probe.format_editable_timestamp(90.0), '01:30')

        silence_stderr = (
            '[Parsed_silencedetect_0] silence_start: 2.0\n'
            '[Parsed_silencedetect_0] silence_end: 3.5 | silence_duration: 1.5\n'
            '[Parsed_silencedetect_0] silence_start: 8.0\n'
            '[Parsed_silencedetect_0] silence_end: 10.0 | silence_duration: 2.0\n'
        )
        segments = media_probe.parse_silence_detect_segments(silence_stderr, total_duration=12.0)
        self.assertEqual(
            segments,
            [
                {'start': 0.0, 'end': 2.0},
                {'start': 3.5, 'end': 8.0},
                {'start': 10.0, 'end': 12.0},
            ],
        )

        with tempfile.TemporaryDirectory() as tmp:
            dest_wav = Path(tmp) / 'op.wav'

            def fake_wav_run(cmd, **kwargs):
                class Res:
                    returncode = 0
                    stderr = ''
                    stdout = ''
                Path(cmd[-1]).write_bytes(b'RIFFdemo')
                return Res()

            with patch.object(media_probe, 'find_ffmpeg', return_value='/usr/bin/ffmpeg'), \
                    patch.object(media_probe.subprocess, 'run', side_effect=fake_wav_run):
                out = media_probe.extract_audio_segment('/tmp/ep01.mkv', 60.0, 150.0, dest_wav)
            self.assertEqual(out, dest_wav)
            self.assertTrue(dest_wav.is_file())

        # Timing report shifts existing OP cues to 00:00 base when subtitles are present in OP
        sample_tracks = [{'subtitle_index': 0, 'sid': 1, 'is_text': True, 'language': 'eng'}]
        with patch.object(
            media_probe, 'extract_subtitle_cues',
            return_value=[{'start': 62.5, 'end': 66.0, 'text': 'Opening lyric'}],
        ):
            report = media_probe.build_opening_timing_report(
                '/tmp/ep01.mkv', 60.0, 150.0, subtitle_tracks=sample_tracks, selected_sub_index=0,
            )
        self.assertEqual(report['start_srt'], '00:01:00,000')
        self.assertEqual(report['end_srt'], '00:02:30,000')
        self.assertIn('00:00:02,500 --> 00:00:06,000\nOpening lyric', report['srt_text'])

        # Without OP subtitles, falls back to silence-detected voiced segments
        with patch.object(media_probe, 'extract_subtitle_cues', return_value=[]), \
                patch.object(media_probe, 'detect_audio_segments', return_value=[{'start': 1.0, 'end': 5.0}]):
            report2 = media_probe.build_opening_timing_report(
                '/tmp/ep01.mkv', 60.0, 150.0, subtitle_tracks=sample_tracks,
            )
            report_ed = media_probe.build_segment_timing_report(
                '/tmp/ep01.mkv', 1290.0, 1380.0, segment_role='ed', subtitle_tracks=sample_tracks,
            )
        self.assertIn('00:00:01,000 --> 00:00:05,000\n[OP Linha 1]', report2['srt_text'])
        self.assertEqual(report_ed['role'], 'ed')
        self.assertIn('00:00:01,000 --> 00:00:05,000\n[ED Linha 1]', report_ed['srt_text'])

        # Shift & SRT formatting + hash-linked custom subtitle persistence
        raw_srt = media_probe.cues_to_srt([{'start': 1.5, 'end': 4.0, 'text': 'Lyric'}])
        self.assertEqual(raw_srt, '1\n00:00:01,500 --> 00:00:04,000\nLyric\n')
        shifted = media_probe.shift_srt_timestamps(raw_srt, 90.0)
        self.assertEqual(shifted, '1\n00:01:31,500 --> 00:01:34,000\nLyric\n')

        # AI response cleanup, relative auto-offset detection, and AI prompt helpers
        cleaned = media_probe.sanitize_ai_srt_response(
            'Aqui está a tradução:\n```srt\n1\n00:00:02,000 --> 00:00:06,000\nLinha traduzida\n```\n'
        )
        self.assertEqual(cleaned, '1\n00:00:02,000 --> 00:00:06,000\nLinha traduzida\n')
        self.assertTrue(media_probe.should_shift_relative_srt(cleaned, 1346.0, 1418.0))
        self.assertFalse(media_probe.should_shift_relative_srt(shifted, 90.0, 180.0))

        ai_prompt_srt = media_probe.build_ai_translation_prompt(
            anime_title='Monster', segment_role='ed', theme_summary='For the Love of Life', srt_text=cleaned,
        )
        self.assertIn('Monster', ai_prompt_srt)
        self.assertIn('For the Love of Life', ai_prompt_srt)
        self.assertIn('Linha traduzida', ai_prompt_srt)
        self.assertIn('{\\an8}', ai_prompt_srt)

        bilingual_srt = (
            '1\n00:00:02,000 --> 00:00:06,000\nLentamente\n\n'
            '2\n00:00:02,000 --> 00:00:06,000\nAnd slowly\n'
        )
        bilingual_prompt = media_probe.build_ai_translation_prompt(anime_title='Monster', srt_text=bilingual_srt)
        self.assertIn('mesmo timestamp', bilingual_prompt)

        multi_tracks = [
            {'subtitle_index': 0, 'sid': 1, 'is_text': True, 'language': 'spa'},
            {'subtitle_index': 1, 'sid': 2, 'is_text': True, 'language': 'eng'},
        ]
        seen_sub_indices = []

        def fake_extract(src, *, subtitle_index=0, **kw):
            seen_sub_indices.append(subtitle_index)
            return [] if subtitle_index == 1 else [{'start': 61.0, 'end': 64.0, 'text': 'ES'}]

        with patch.object(media_probe, 'extract_subtitle_cues', side_effect=fake_extract), \
                patch.object(media_probe, 'detect_audio_segments', return_value=[]):
            strict_res = media_probe.build_segment_timing_report(
                '/tmp/ep01.mkv', 60.0, 150.0, subtitle_tracks=multi_tracks, selected_sub_index=1, strict_track=True,
            )
        self.assertEqual(seen_sub_indices, [1])
        self.assertIsNone(strict_res['existing_sub_track'])

        ai_prompt_audio = media_probe.build_ai_translation_prompt(
            anime_title='Monster', segment_role='ed', srt_text='1\n00:00:00,000 --> 00:00:05,000\n[Legenda]\n',
            audio_filename='ep14 - ED.wav',
        )
        self.assertIn('ep14 - ED.wav', ai_prompt_audio)
        self.assertIn('00:00:00,000', ai_prompt_audio)

        multi_placeholder = (
            '1\n00:00:01,000 --> 00:00:05,000\n[ED Linha 1]\n\n'
            '2\n00:00:06,500 --> 00:00:12,000\n[ED Linha 2]\n'
        )
        self.assertTrue(media_probe.is_placeholder_srt(multi_placeholder))
        ai_prompt_silences = media_probe.build_ai_translation_prompt(
            anime_title='Monster', segment_role='ed', srt_text=multi_placeholder,
            audio_filename='ep14 - ED.wav',
            segment_start=1346.945, segment_end=1418.450,
        )
        self.assertIn('Ouça o áudio extraído', ai_prompt_silences)
        self.assertIn('[ED Linha 1]', ai_prompt_silences)
        self.assertIn('00:22:26,945 --> 00:23:38,450', ai_prompt_silences)
        self.assertIn('00:01:11,505', ai_prompt_silences)

        # SongRec JSON + plain-text parsing and combined AnimeThemes + SongRec prompt metadata
        song_json = '{"track": {"title": "For the Love of Life", "subtitle": "David Sylvian"}, "matches": [{}]}'
        parsed_song = media_probe.parse_songrec_output(song_json)
        self.assertEqual(
            parsed_song,
            {'artist': 'David Sylvian', 'track': 'For the Love of Life', 'label': 'For the Love of Life (David Sylvian)'},
        )
        self.assertIsNone(media_probe.parse_songrec_output('{"matches": []}'))
        self.assertEqual(
            media_probe.parse_songrec_output('David Sylvian - For the Love of Life')['label'],
            'For the Love of Life (David Sylvian)',
        )
        combined_prompt = media_probe.build_ai_translation_prompt(
            anime_title='Monster',
            segment_role='ed',
            theme_summary='For the Love of Life (David Sylvian)',
            songrec_song='Make It Home (Fujiko Heming)',
            srt_text=cleaned,
        )
        self.assertIn('SongRec/Shazam', combined_prompt)
        self.assertIn('Make It Home (Fujiko Heming)', combined_prompt)
        self.assertIn('AnimeThemes: For the Love of Life (David Sylvian)', combined_prompt)

        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            dl_hash = downloader.episode_download_hash(stream_url='https://archive.org/download/monster/ep01.mkv')
            sub_path = downloader.build_custom_subtitle_path('Monster', 'ep01.mkv', dl_hash)
            sub_path.parent.mkdir(parents=True, exist_ok=True)
            sub_path.write_text(shifted, encoding='utf-8')
            downloader.register_custom_subtitle(
                sub_path,
                stream_url='https://archive.org/download/monster/ep01.mkv',
                file_name='ep01.mkv',
            )
            self.assertEqual(
                downloader.find_custom_subtitle(stream_url='https://archive.org/download/monster/ep01.mkv'),
                sub_path,
            )
            self.assertTrue(
                downloader.remove_custom_subtitle(
                    stream_url='https://archive.org/download/monster/ep01.mkv',
                    delete_file=True,
                )
            )
            self.assertIsNone(
                downloader.find_custom_subtitle(stream_url='https://archive.org/download/monster/ep01.mkv')
            )

        # Merge separate OP + ED segments preserving chronological order and {\an8} tags
        op_seg = '1\n00:01:32,000 --> 00:01:36,000\n{\\an8}OP Top\nOP Traducao\n'
        ed_seg = '1\n00:22:02,000 --> 00:22:06,500\n{\\an8}ED Top\nED Traducao\n'
        merged_srt = media_probe.merge_srt_segments([ed_seg, op_seg])
        self.assertIn('{\\an8}OP Top', merged_srt)
        self.assertIn('{\\an8}ED Top', merged_srt)
        merged_cues = media_probe.parse_srt_cues(merged_srt)
        self.assertEqual(len(merged_cues), 2)
        self.assertAlmostEqual(merged_cues[0]['start'], 92.0, places=2)
        self.assertIn('OP Top', merged_cues[0]['text'])
        self.assertAlmostEqual(merged_cues[1]['start'], 1322.0, places=2)
        self.assertIn('ED Top', merged_cues[1]['text'])

    def test_overlay_subtitle_preserves_embedded_episode_track_helpers(self):
        from anime.services import downloader, media_probe, mpv_ipc

        self.assertEqual(
            media_probe.pick_default_subtitle_sid([
                {'sid': 1, 'language': 'jpn', 'is_default': False, 'is_text': True},
                {'sid': 2, 'language': 'por', 'is_default': False, 'is_text': True},
                {'sid': 3, 'language': 'eng', 'is_default': True, 'is_text': True},
            ]),
            3,
        )
        self.assertEqual(
            media_probe.pick_default_subtitle_sid([
                {'sid': 1, 'language': 'jpn', 'is_default': False, 'is_text': True},
                {'sid': 2, 'language': 'por', 'is_default': False, 'is_text': True},
            ]),
            2,
        )
        self.assertEqual(
            mpv_ipc.pick_ipc_overlay_tracks(
                [
                    {'id': 1, 'type': 'video'},
                    {'id': 1, 'type': 'sub', 'external': False, 'default': False, 'lang': 'eng', 'selected': False},
                    {'id': 2, 'type': 'sub', 'external': False, 'default': False, 'lang': 'por', 'selected': False},
                    {'id': 3, 'type': 'sub', 'external': True, 'external-filename': '/tmp/custom.srt', 'selected': True, 'main-selection': 0},
                ],
                '/tmp/custom.srt',
            ),
            (2, 3),
        )
        # Already dual-configured -> no change needed
        self.assertIsNone(
            mpv_ipc.pick_ipc_overlay_tracks(
                [
                    {'id': 1, 'type': 'sub', 'external': False, 'selected': True, 'main-selection': 0},
                    {'id': 2, 'type': 'sub', 'external': True, 'external-filename': '/tmp/custom.srt', 'selected': True, 'main-selection': 1},
                ],
                '/tmp/custom.srt',
            ),
        )

        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            srt = Path(home) / 'ep01.custom.srt'
            srt.write_text('1\n00:22:00,000 --> 00:22:05,000\nEnding\n', encoding='utf-8')
            parts = Path(f'{srt}.parts.json')
            self.assertFalse(downloader.is_segment_custom_subtitle(srt))
            parts.write_text('{"ed": "1\\n00:22:00,000 --> 00:22:05,000\\nEnding\\n"}', encoding='utf-8')
            self.assertTrue(downloader.is_segment_custom_subtitle(srt))
            parts.write_text('{"episode": "1\\n00:00:01,000 --> 00:00:03,000\\nDialogue\\n"}', encoding='utf-8')
            self.assertFalse(downloader.is_segment_custom_subtitle(srt))
            downloader.register_custom_subtitle(
                srt,
                stream_url='https://archive.org/download/monster/ep01.mkv',
                file_name='ep01.mkv',
                subtitle_sid=2,
            )
            rec = downloader.find_custom_subtitle_record(
                stream_url='https://archive.org/download/monster/ep01.mkv',
                file_name='ep01.mkv',
            )
            self.assertIsNotNone(rec)
            self.assertEqual(rec[1].get('subtitle_sid'), 2)

    def test_torrent_stream_bridge_acquire_reuse_and_release(self):
        import io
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
                patch('anime.services.torrent.find_streamer_executable', return_value='/usr/bin/anime-stream'),
                patch('anime.services.torrent._streamer_supports_serve', return_value=True),
                patch('anime.services.torrent._terminate_process', side_effect=lambda p: p.terminate()),
                patch('anime.services.torrent.subprocess.Popen', side_effect=_fake_popen),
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

    def test_encode_audio_for_mcp_transcodes_large_wav_to_compact_format(self):
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as home:
            big_wav = Path(home) / 'Monster_OP.wav'
            big_wav.write_bytes(b'R' * 240)
            ran_cmds = []

            def _fake_run(cmd, **_kwargs):
                ran_cmds.append(cmd)
                Path(cmd[-1]).write_bytes(b'RIFFCOMPACT')
                return SimpleNamespace(returncode=0, stdout='', stderr='')

            with (
                patch('anime.services.media_probe.find_ffmpeg', return_value='/usr/bin/ffmpeg'),
                patch('anime.services.media_probe.subprocess.run', side_effect=_fake_run),
            ):
                data, mime, preset = media_probe.encode_audio_for_mcp(
                    big_wav,
                    max_bytes=120,
                    soft_target_bytes=80,
                )
            self.assertEqual(data, b'RIFFCOMPACT')
            self.assertEqual(mime, 'audio/wav')
            self.assertEqual(preset, 'wav_16k_mono')
            self.assertEqual(len(ran_cmds), 1)
            self.assertIn('16000', ran_cmds[0])

            # Fallback to smaller mp3 when 16k mono wav still exceeds max_bytes
            ran_cmds.clear()

            def _fake_run_fallback(cmd, **_kwargs):
                ran_cmds.append(cmd)
                out_file = Path(cmd[-1])
                if out_file.suffix == '.wav':
                    out_file.write_bytes(b'W' * 150)
                else:
                    out_file.write_bytes(b'MP3OK')
                return SimpleNamespace(returncode=0, stdout='', stderr='')

            with (
                patch('anime.services.media_probe.find_ffmpeg', return_value='/usr/bin/ffmpeg'),
                patch('anime.services.media_probe.subprocess.run', side_effect=_fake_run_fallback),
            ):
                data, mime, preset = media_probe.encode_audio_for_mcp(
                    big_wav,
                    max_bytes=120,
                    soft_target_bytes=80,
                )
            self.assertEqual(data, b'MP3OK')
            self.assertEqual(mime, 'audio/mpeg')
            self.assertEqual(preset, 'mp3_64k')
            self.assertEqual(len(ran_cmds), 2)

    def test_lyrics_lrc_parser_lrclib_ranking_and_adaptive_audio_segments(self):
        from types import SimpleNamespace
        from anime.services import lyrics

        parsed = lyrics.parse_lrc_lyrics(
            '[ti:innocent arrogance]\n'
            '[00:05.50]First line here\n'
            '[00:12.00][01:38.00]Repeated chorus\n',
            segment_duration=90.0,
        )
        self.assertEqual(len(parsed), 3)
        self.assertEqual(parsed[0]['text'], 'First line here')
        self.assertEqual(parsed[0]['start_srt'], '00:00:05,500')
        self.assertEqual(parsed[0]['end'], 12.0)

        fake_results = [
            {
                'id': 1,
                'trackName': 'innocent arrogance',
                'artistName': 'BiSH',
                'duration': 240.0,
                'syncedLyrics': '[00:10.00]Full version line\n',
                'plainLyrics': 'Full version line',
            },
            {
                'id': 2,
                'trackName': 'innocent arrogance (TV Size)',
                'artistName': 'BiSH',
                'duration': 90.0,
                'syncedLyrics': '[00:08.50]TV version line\n[00:14.00]Second TV line\n',
                'plainLyrics': 'TV version line\nSecond TV line',
            },
        ]
        with patch('anime.services.lyrics._lrclib_request', return_value=fake_results):
            found = lyrics.search_lrclib_lyrics(artist='BiSH', track='innocent arrogance', duration_seconds=91.5)
        self.assertIsNotNone(found)
        self.assertEqual(found['id'], 2)
        self.assertTrue(found['tv_size_match'])
        self.assertIn('TV version line', found['synced_srt_in_window'])

        # Adaptive detect_audio_segments fallback when standard -26dB finds nothing
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / 'op.wav'
            wav.write_bytes(b'RIFFdemo')
            outputs = [
                SimpleNamespace(returncode=0, stderr='Duration: 00:01:30.00, bitrate: 1536 kb/s\n'),
                SimpleNamespace(returncode=0, stderr='[Parsed_volumedetect_0] mean_volume: -14.0 dB\n'),
                SimpleNamespace(
                    returncode=0,
                    stderr=(
                        '[Parsed_silencedetect_0] silence_start: 0.0\n'
                        '[Parsed_silencedetect_0] silence_end: 4.0\n'
                        '[Parsed_silencedetect_0] silence_start: 20.0\n'
                        '[Parsed_silencedetect_0] silence_end: 21.0\n'
                    ),
                ),
            ]
            with (
                patch('anime.services.media_probe.find_ffmpeg', return_value='/usr/bin/ffmpeg'),
                patch('anime.services.media_probe.subprocess.run', side_effect=outputs),
            ):
                segs = media_probe.detect_audio_segments(wav)
            self.assertEqual(segs[0], {'start': 4.0, 'end': 20.0})

    def test_app_control_copy_file_to_clipboard_live_and_wl_copy_fallback(self):
        import io
        from anime.services import app_control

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
                patch('anime.services.app_control.send_control_command', return_value=None),
                patch('anime.services.app_control.shutil.which', side_effect=lambda name: '/usr/bin/wl-copy' if name == 'wl-copy' else None),
                patch('anime.services.app_control.subprocess.Popen', side_effect=_fake_popen),
            ):
                res_wl = app_control.copy_file_to_clipboard(wav)
            self.assertEqual(res_wl['method'], 'wl-copy')
            self.assertEqual(captured['cmd'], ['/usr/bin/wl-copy', '--type', 'text/uri-list'])
            self.assertIn(wav.resolve().as_uri().encode('utf-8'), captured['stdin_bytes'])

    def test_probe_media_loopback_flags_timeout_and_mpv_ipc_normalization(self):
        recorded_cmds = []
        recorded_timeouts = []

        class FakeResult:
            returncode = 0
            stdout = '{"format": {"duration": "2890.0"}, "streams": [], "chapters": []}'
            stderr = ''

        def fake_run(cmd, **kwargs):
            recorded_cmds.append(cmd)
            recorded_timeouts.append(kwargs.get('timeout'))
            return FakeResult()

        with patch.object(media_probe, 'find_ffprobe', return_value='/usr/bin/ffprobe'), \
                patch.object(media_probe.subprocess, 'run', side_effect=fake_run):
            media_probe.probe_media('http://127.0.0.1:41883/stream')

        self.assertEqual(recorded_timeouts, [90])
        self.assertIn('-probesize', recorded_cmds[0])
        self.assertIn('1048576', recorded_cmds[0])
        self.assertIn('-analyzeduration', recorded_cmds[0])
        self.assertIn('1000000', recorded_cmds[0])
        self.assertIn('-reconnect', recorded_cmds[0])

        with patch.object(media_probe, 'find_ffprobe', return_value='/usr/bin/ffprobe'), \
                patch.object(
                    media_probe.subprocess,
                    'run',
                    side_effect=media_probe.subprocess.TimeoutExpired(cmd=['ffprobe'], timeout=90),
                ):
            with self.assertRaises(RuntimeError) as ctx:
                media_probe.probe_media('http://127.0.0.1:41883/stream')
            self.assertIn('IPC', str(ctx.exception))

        parsed = media_probe.parse_mpv_ipc_probe(
            duration=2900.0,
            track_list=[
                {'id': 1, 'type': 'video', 'codec': 'hevc'},
                {'id': 1, 'type': 'sub', 'ff-index': 2, 'lang': 'eng', 'title': 'English', 'codec': 'ass', 'default': True, 'external': False},
                {'id': 2, 'type': 'sub', 'ff-index': 3, 'lang': 'por', 'title': 'PT-BR', 'codec': 'subrip', 'external': False},
                {'id': 3, 'type': 'sub', 'lang': 'por', 'title': 'External Overlay', 'codec': 'srt', 'external': True},
            ],
            chapter_list=[
                {'title': 'Part A', 'time': 0.0},
                {'title': 'Ending', 'time': 2760.0},
            ],
        )
        self.assertEqual(parsed['duration'], 2900.0)
        self.assertEqual(len(parsed['subtitle_tracks']), 2)
        self.assertEqual(parsed['subtitle_tracks'][0]['stream_index'], 2)
        self.assertEqual(parsed['subtitle_tracks'][1]['subtitle_index'], 1)
        self.assertEqual(parsed['chapters'][0]['end'], 2760.0)
        self.assertEqual(parsed['chapters'][1]['end'], 2900.0)
        self.assertEqual(parsed['ed_chapter']['start'], 2760.0)

        # Loopback torrent proxy audio extraction uses 240s timeout and HTTP reconnect flags
        audio_cmds = []
        audio_timeouts = []
        with tempfile.TemporaryDirectory() as tmp:
            dest_wav = Path(tmp) / 'ed.wav'

            def _fake_audio_run(cmd, **kwargs):
                audio_cmds.append(cmd)
                audio_timeouts.append(kwargs.get('timeout'))
                Path(cmd[-1]).write_bytes(b'RIFFtest')
                return FakeResult()

            with patch.object(media_probe, 'find_ffmpeg', return_value='/usr/bin/ffmpeg'), \
                    patch.object(media_probe.subprocess, 'run', side_effect=_fake_audio_run):
                out_wav = media_probe.extract_audio_segment('http://127.0.0.1:39429/stream', 1315.94, 1406.933, dest_wav)
            self.assertEqual(out_wav, dest_wav)
        self.assertEqual(audio_timeouts, [240])
        self.assertIn('-reconnect', audio_cmds[0])
        self.assertIn('-probesize', audio_cmds[0])

    def test_find_ffmpeg_prefers_host_binary_over_bundled_appimage_dir(self):
        import sys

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
