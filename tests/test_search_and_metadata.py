"""Offline tests for Nyaa/Archive/torrent search parsing and episode metadata sources."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from anime.services.metadata import anilist, episode_titles, kitsu
from anime.services.sources import BatchFile, BatchItem, archive, nyaa, torrent


class SearchParsingTests(unittest.TestCase):
    def test_nyaa_search_parses_torrent_row(self):
        html = '''<table><tr><td>Anime</td><td><a href="/view/1#comments" class="comments">2</a>
        <a href="/view/1">[Group] Show - 01</a></td>
        <td><a href="magnet:?xt=urn:btih:abc">magnet</a></td><td>1 GiB</td>
        <td>today</td><td>42</td><td>3</td><td>100</td></tr></table>'''
        parser = nyaa._SearchParser()
        parser.feed(html)
        self.assertEqual(parser.rows, [BatchItem(
            title='[Group] Show - 01',
            magnet='magnet:?xt=urn:btih:abc',
            size='1 GiB',
            date='today',
            seeders='42',
            leechers='3',
            downloads='100',
        )])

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
        self.assertTrue(nyaa.matches_episode('[GSK_kun] Ao Haru Ride 01 [BDRip 1920x1080 x264 FLAC] [A1CEE1EB]', 1))
        self.assertFalse(nyaa.matches_episode('[GSK_kun] Ao Haru Ride 01 [BDRip 1920x1080 x264 FLAC] [A1CEE1EB]', 1080))
        self.assertFalse(nyaa.matches_episode('[GSK_kun] Ao Haru Ride 01 [BDRip 1920 x 1080 x264 FLAC] [A1CEE1EB]', 1080))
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
        self.assertEqual(
            nyaa.streaming_sources('[Group] Show [1080p DSNP WEB-DL]'),
            ['DSNP'],
        )
        self.assertEqual(
            nyaa.streaming_sources('[Group] Show (Disney+ WEB-DL) [1080p]'),
            ['DSNP'],
        )
        self.assertEqual(
            nyaa.streaming_sources('[Group] Show [1080p CRUN WEB-DL]'),
            ['CR'],
        )
        self.assertEqual(
            nyaa.streaming_sources('[Group] Show [1080p AMZN ATVP HMAX PCOK PMTP HULU]'),
            ['AMZN', 'ATVP', 'MAX', 'PCOK', 'PMTP', 'HULU'],
        )
        self.assertEqual(
            nyaa.streaming_sources('[Group] Show [1080p MAX WEB-DL]'),
            ['MAX'],
        )
        self.assertEqual(
            nyaa.streaming_sources('[Group] Show [1080p HBO Max]'),
            ['MAX'],
        )
        self.assertEqual(nyaa.streaming_sources('[Judas] Show (BD 1080p) [CRC32]'), [])

    def test_movie_batch_query_sets_and_filtering(self):
        self.assertTrue(nyaa.is_movie_media({'format': 'MOVIE'}))
        self.assertFalse(nyaa.is_movie_media({'format': 'TV'}))
        self.assertFalse(nyaa.is_movie_media(None))

        query_sets = nyaa.build_batch_query_sets(
            ['Neon Genesis Evangelion: The End of Evangelion', 'Shin Seiki Evangelion Movie'],
            is_movie=True,
        )
        self.assertEqual(
            query_sets,
            [
                ['Neon Genesis Evangelion: The End of Evangelion'],
                ['Shin Seiki Evangelion Movie'],
                ['The End of Evangelion'],
            ],
        )

        fake_results = [
            BatchItem(title='[Judas] Koe no Katachi [BD 1080p]', magnet='magnet:?xt=urn:btih:1', seeders='205'),
        ]
        with patch('anime.services.sources.nyaa.search', return_value=fake_results) as mock_search:
            rows, searched = nyaa.search_batches_for_queries([['A Silent Voice']], is_movie=True, limit=10)
        mock_search.assert_called_once_with('A Silent Voice', category='1_0', limit=10)
        self.assertEqual(searched, ['A Silent Voice'])
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0].is_batch)

        with patch('anime.services.sources.nyaa.search', return_value=fake_results):
            tv_rows, _ = nyaa.search_batches_for_queries([['A Silent Voice batch']], is_movie=False, limit=10)
        self.assertEqual(tv_rows, [])

        curly_sets = nyaa.build_batch_query_sets(['Howl\u2018s Moving Castle'], is_movie=True)
        self.assertEqual(curly_sets, [["Howl's Moving Castle"]])

        tv_sets = nyaa.build_batch_query_sets(['Welcome to the N-H-K', 'NHK ni Youkoso!'])
        self.assertIn('NHK ni Youkoso! S01', tv_sets[1])
        self.assertIn('NHK ni Youkoso! S1', tv_sets[1])

        self.assertIsNone(nyaa.season_number_from_title(None))
        self.assertEqual(nyaa.strip_season_from_title(None), '')

    def test_search_batches_for_queries_runs_all_groups_with_delay_and_dedups(self):
        english_item = BatchItem(
            title='[DeadFish] NHK ni Youkoso! - Batch [DVD][480p]',
            magnet='magnet:?xt=urn:btih:shared',
            seeders='0',
        )
        romaji_item = BatchItem(
            title='[Judas] NHK ni Youkoso! (Complete Series) [1080p]',
            magnet='magnet:?xt=urn:btih:romaji',
            seeders='20',
        )
        responses = {
            'Welcome to the N-H-K batch': [english_item],
            'NHK ni Youkoso! batch': [english_item, romaji_item],
        }
        with patch('anime.services.sources.nyaa.search', side_effect=lambda q, category='1_0', limit=50: responses.get(q, [])) as mock_search, \
                patch('anime.services.sources.nyaa.time.sleep') as mock_sleep:
            rows, searched = nyaa.search_batches_for_queries(
                [['Welcome to the N-H-K batch'], ['NHK ni Youkoso! batch']],
                delay=0.25,
            )
        self.assertEqual(searched, ['Welcome to the N-H-K batch', 'NHK ni Youkoso! batch'])
        self.assertEqual(mock_search.call_count, 2)
        mock_sleep.assert_called_once_with(0.25)
        self.assertEqual([row.magnet for row in rows], ['magnet:?xt=urn:btih:shared', 'magnet:?xt=urn:btih:romaji'])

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
        self.assertEqual(row, BatchItem(
            title='Monster S01 & Extras [Tsundere-Raws]',
            magnet='magnet:?xt=urn:btih:abc123&dn=Monster',
            torrent_url='https://nyaa.si/download/2126205.torrent',
            seeders='29',
            leechers='0',
            downloads='667',
            size='19.2 GiB',
            date='2026-06-28 04:53 UTC',
        ))

    def test_torrent_bencode_extraction_preserves_video_indexes_and_falls_back(self):
        payload = (
            b'd4:infod5:filesl'
            b'd6:lengthi1024e4:pathl9:notes.txtee'
            b'd6:lengthi169000000e4:pathl13:Show - 01.mkvee'
            b'e4:name4:Showee'
        )
        with patch.object(torrent, 'download_torrent_file', return_value=payload):
            files = torrent.list_video_files('magnet:test', torrent_url='https://nyaa.si/download/1.torrent')
        self.assertEqual(files, [
            BatchFile(index=1, name='Show/Show - 01.mkv', size='169 MB', size_bytes=169000000),
        ])

        fallback = type('Result', (), {'returncode': 0,
                                      'stdout': '0 Show/Show - 01.mkv (1 GB)\n',
                                      'stderr': ''})()
        with patch.object(torrent, 'download_torrent_file', side_effect=OSError('offline')), \
                patch.object(torrent, 'find_streamer_executable', return_value='/usr/bin/anime-stream'), \
                patch.object(torrent.subprocess, 'run', return_value=fallback):
            files = torrent.list_video_files('magnet:test', torrent_url='https://nyaa.si/download/1.torrent')
        self.assertEqual(files, [BatchFile(index=0, name='Show/Show - 01.mkv', size='1 GB')])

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
        self.assertIsInstance(item, BatchItem)
        self.assertEqual(item.title, 'Monster PT-BR')
        self.assertEqual(item.source_type, 'archive')
        self.assertEqual(item.magnet, 'https://archive.org/download/monster-ptbr/TIPE%20MKV')
        self.assertEqual(item.file_count, 1)
        self.assertEqual(item.size, '500 MB')
        self.assertEqual(item.archive_files, (BatchFile(
            index=0,
            name='TIPE MKV/Monster - Chapter 11 - Kinderheim 511.mkv',
            size='500 MB',
            url='https://archive.org/download/monster-ptbr/TIPE%20MKV/Monster%20-%20Chapter%2011%20-%20Kinderheim%20511.mkv',
            size_bytes=500000000,
        ),))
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
            BatchItem(title='[OtherGroup] Show - 01', magnet='m1', seeders='100'),
            BatchItem(title='[Erai-raws] Show - 01', magnet='m2', seeders='50'),
            BatchItem(title='[feibanyama] Show - 01', magnet='m3', seeders='30'),
            BatchItem(title='[Random] Show - 01', magnet='m4', seeders='120'),
        ]
        sorted_releases = nyaa.sort_releases_by_trusted(releases)
        self.assertEqual(sorted_releases[0].title, '[Erai-raws] Show - 01')
        self.assertEqual(sorted_releases[1].title, '[feibanyama] Show - 01')
        self.assertEqual(sorted_releases[2].title, '[OtherGroup] Show - 01')
        self.assertEqual(sorted_releases[3].title, '[Random] Show - 01')

    def test_torrent_listing_filters_video_files_and_finds_episode(self):
        result = type('Result', (), {'returncode': 0,
                                    'stdout': '0 Show/Show - 01.mkv (1 GB)\n1 notes.txt (1 KB)\n',
                                    'stderr': ''})()
        with patch.object(torrent, 'find_streamer_executable', return_value='/usr/bin/anime-stream'), \
                patch.object(torrent.subprocess, 'run', return_value=result) as run_mock:
            self.assertEqual(torrent.list_video_files('magnet:test'), [
                BatchFile(index=0, name='Show/Show - 01.mkv', size='1 GB')
            ])
            self.assertEqual(run_mock.call_args[0][0], ['/usr/bin/anime-stream', 'list', 'magnet:test'])

        with patch.object(torrent, 'find_streamer_executable', return_value=None):
            with self.assertRaises(RuntimeError):
                torrent.list_video_files('magnet:test')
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
        self.assertEqual(
            torrent.parse_episode_info(
                'Ao haru ride/[GSK_kun] Ao Haru Ride 01 [BDRip 1920x1080 x264 FLAC] [A1CEE1EB].mkv'
            ),
            torrent.EpisodeInfo(season=None, episode=1, is_extra=False),
        )
        self.assertEqual(
            torrent.parse_episode_info(
                'Ao haru ride/[GSK_kun] Ao Haru Ride 11 [BDRip 1920x1080 x264 FLAC] [4686B677].mkv'
            ),
            torrent.EpisodeInfo(season=None, episode=11, is_extra=False),
        )
        self.assertEqual(
            torrent.parse_episode_info(
                'Ao haru ride/[GSK_kun] Ao Haru Ride OVA 01 [BDRip 1920x1080 x264 FLAC] [1234ABCD].mkv'
            ),
            torrent.EpisodeInfo(season=None, episode=1, is_extra=True),
        )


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


class BatchParsingMatrixTests(unittest.TestCase):
    """Broad regression matrix covering real-world fansub, BD raw, scene, and multi-season batches."""

    def test_parse_episode_info_across_fansub_and_raw_batch_conventions(self):
        cases = [
            # Classic GSK / BDRip WxH / no separator
            (
                'Ao haru ride/[GSK_kun] Ao Haru Ride 01 [BDRip 1920x1080 x264 FLAC] [A1CEE1EB].mkv',
                torrent.EpisodeInfo(None, 1, False),
            ),
            (
                'Ao haru ride/[GSK_kun] Ao Haru Ride 04 [BDRip 1920x1080 x264 FLAC] [E8106E24].mkv',
                torrent.EpisodeInfo(None, 4, False),
            ),
            (
                'Ao haru ride/[GSK_kun] Ao Haru Ride 08 [BDRip 1920x1080 x264 FLAC] [E3529FD5].mkv',
                torrent.EpisodeInfo(None, 8, False),
            ),
            (
                'Ao haru ride/NC/[GSK_kun] Ao Haru Ride (Creditless OP) [BDRip 1920x1080 x264 FLAC] [D35B2BB2].mkv',
                torrent.EpisodeInfo(None, None, True),
            ),
            (
                'Ao haru ride/NC/[GSK_kun] Ao Haru Ride (Creditless ED) [BDRip 1920x1080 x264 FLAC] [94077D09].mkv',
                torrent.EpisodeInfo(None, None, True),
            ),
            # Real MAL Top 100 Nyaa regressions: CRC32 starting with E/ED, DivX, 320k bitrate, standalone _V2
            (
                '[Erai-raws] Black Clover (TV) - 026 [1080p][Multiple Subtitle][E720C810].mkv',
                torrent.EpisodeInfo(None, 26, False),
            ),
            (
                '[Erai-raws] Chiikawa - 001 [1080p][E9D06A67].mkv',
                torrent.EpisodeInfo(None, 1, False),
            ),
            (
                '[MTBB] Monogatari Series Off & Monster Season S1 (BD 1080p)/'
                '[MTBB] Monogatari Series Off & Monster Season - 12 (BD 1080p) [E9177DF9].mkv',
                torrent.EpisodeInfo(1, 12, False),
            ),
            (
                '[SZN & I-O] Hajime no Ippo New Challenger - 18[720p][ED06C10B] v2.mkv',
                torrent.EpisodeInfo(None, 18, False),
            ),
            (
                '[EG] Tengen Toppa Gurren Lagann BD/[EG]Gurren_Lagann_22_BD_V2(720p_10bit)[89529968].mkv',
                torrent.EpisodeInfo(None, 22, False),
            ),
            (
                '[EG] Tengen Toppa Gurren Lagann BD/[EG]Gurren_Lagann_02_BD(720p_10bit)[E7E4162F].mkv',
                torrent.EpisodeInfo(None, 2, False),
            ),
            (
                'Code Geass 2/[Zero-Raws] Code Geass Hangyaku no Lelouch R2 01 RAW (D-TBS DivX6.6 1280x720).avi',
                torrent.EpisodeInfo(None, 1, False),
            ),
            (
                'Code Geass 2/[Zero-Raws] Code Geass Hangyaku no Lelouch R2 04 RAW (D-TBS DivX6.8.2 1280x720).avi',
                torrent.EpisodeInfo(None, 4, False),
            ),
            (
                'Clannad After Story [1080p AAC 320k 5.1]/'
                '[Az] Clannad After Story - Another World - Kyou Chapter [1080p AAC 320k 5.1].mkv',
                torrent.EpisodeInfo(None, None, False),
            ),
            (
                'Clannad After Story [1080p AAC 320k 5.1]/'
                '[Az] Clannad After Story - Under the Green Tree - Recap [1080p AAC 320k 5.1].mkv',
                torrent.EpisodeInfo(None, None, True),
            ),
            (
                'Ao haru ride/[GSK_kun] Ao Haru Ride 12 [BDRip 1920x1080 x264 FLAC] [4686B677].mkv',
                torrent.EpisodeInfo(None, 12, False),
            ),
            (
                'Ao haru ride/[GSK_kun] Ao Haru Ride 00 [BDRip 1920x1080 x264 FLAC] [00000001].mkv',
                torrent.EpisodeInfo(None, 0, False),
            ),
            (
                'Ao haru ride/[GSK_kun] Ao Haru Ride 01v2 [BDRip 1920x1080 x264 FLAC] [A1CEE1EB].mkv',
                torrent.EpisodeInfo(None, 1, False),
            ),
            (
                'Ao haru ride/[GSK_kun] Ao Haru Ride OVA 01 [BDRip 1920x1080 x264 FLAC] [1234ABCD].mkv',
                torrent.EpisodeInfo(None, 1, True),
            ),
            (
                'Ao haru ride/[GSK_kun] Ao Haru Ride OAD 02 [BDRip 1920x1080 x264 FLAC] [1234ABCD].mkv',
                torrent.EpisodeInfo(None, 2, True),
            ),
            (
                r'Ao haru ride\Season 2\[GSK_kun] Ao Haru Ride 04 [BDRip 1920x1080 x264 FLAC].mkv',
                torrent.EpisodeInfo(2, 4, False),
            ),
            # WxH resolution variants
            ('[Group] Show 03 [BDRip 1280x720 x264 FLAC].mkv', torrent.EpisodeInfo(None, 3, False)),
            ('[Group] Show 04 [UHD BDRip 3840x2160 HEVC 10bit HDR10 FLAC].mkv', torrent.EpisodeInfo(None, 4, False)),
            ('[Group] Show 05 [BDRip 1920×1080 x264 FLAC].mkv', torrent.EpisodeInfo(None, 5, False)),
            ('[Group] Show 06 [WEB-DL 1920x1080p H.265 DDP 5.1].mkv', torrent.EpisodeInfo(None, 6, False)),
            ('[Group] Show 07 (1440x1080_BD_FLAC).mkv', torrent.EpisodeInfo(None, 7, False)),
            ('[Group] Show 08 [BD1920x1080 x264].mkv', torrent.EpisodeInfo(None, 8, False)),
            ('[Group] Show 09 [720x480 DVD x264 AC3].mkv', torrent.EpisodeInfo(None, 9, False)),
            # Classic fansubs: Coalgirls, Kamigami, Beatrice-Raws, Moozzi2, UTW, Doki, ReinForce, Commie
            (
                '[Coalgirls]_Toradora!_01_(1920x1080_Blu-Ray_FLAC)_[7B3F12A4].mkv',
                torrent.EpisodeInfo(None, 1, False),
            ),
            (
                '[Coalgirls]_Clannad_After_Story_05_(1280x720_Blu-ray_FLAC)_[1234ABCD].mkv',
                torrent.EpisodeInfo(None, 5, False),
            ),
            ('[Kamigami] Steins;Gate 01 [BD 1920x1080 x264 Hi10P FLAC].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[Kamigami] Steins;Gate 02 [BD 1920x1080 x264 Hi10 FLAC].mkv', torrent.EpisodeInfo(None, 2, False)),
            (
                '[Beatrice-Raws] Your Lie in April 01 [BDRip 1920x1080 x264 10-bit FLAC].mkv',
                torrent.EpisodeInfo(None, 1, False),
            ),
            (
                '[Beatrice-Raws] Your Lie in April 02 [BDRip 1920x1080 x264 8-bit FLAC].mkv',
                torrent.EpisodeInfo(None, 2, False),
            ),
            ('[Moozzi2] Ao Haru Ride 01 (BD 1920x1080 x.264 FLAC).mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[Moozzi2] Ao Haru Ride 01 (BD 1920x1080 x.265-10Bit FLAC).mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[Moozzi2] Ao Haru Ride 05 (BD 1920x1080 x.264 FLACx2).mkv', torrent.EpisodeInfo(None, 5, False)),
            ('[Moozzi2] Clannad - SP01 (BD 1920x1080 x.264 FLAC).mkv', torrent.EpisodeInfo(None, 1, True)),
            ('[Moozzi2] Clannad [SP01] (BD 1920x1080 x.264 FLAC).mkv', torrent.EpisodeInfo(None, 1, True)),
            (
                '[UTW]_Fate_Zero_-_01_[BD][h264-10bit][1080p][FLAC][9A1B2C3D].mkv',
                torrent.EpisodeInfo(None, 1, False),
            ),
            ('[Doki] Chihayafuru - 01 (1280x720 Hi10P BD FLAC) [12345678].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[ReinForce] K-On! 01 (BDRip 1920x1080 x264 FLAC).mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[ReinForce] K-On!! 05 (BDRip 1920x1080 x264 FLAC).mkv', torrent.EpisodeInfo(None, 5, False)),
            ('[Commie] Nisekoi - 01v2 [BD 1080p AAC] [DEADBEEF].mkv', torrent.EpisodeInfo(None, 1, False)),
            # VCB-Studio, Snow-Raws, Ohys-Raws, Kawaiika-Raws
            (
                '[VCB-Studio] Violet Evergarden [01][Ma10p_1080p][x265_flac].mkv',
                torrent.EpisodeInfo(None, 1, False),
            ),
            (
                '[VCB-Studio] Hibike! Euphonium [03][Ma10p_1080p][x265_2flac].mkv',
                torrent.EpisodeInfo(None, 3, False),
            ),
            (
                '[VCB-Studio] Kaguya-sama wa Kokurasetai [01][Ma444-10p_1080p][x265_flac].mkv',
                torrent.EpisodeInfo(None, 1, False),
            ),
            (
                '[VCB-Studio] Bakemonogatari [12][Ma10p_1080p][x265_flac].mkv',
                torrent.EpisodeInfo(None, 12, False),
            ),
            (
                '[VCB-Studio] Violet Evergarden/SPs/[VCB-Studio] Violet Evergarden [NCOP][Ma10p_1080p][x265_flac].mkv',
                torrent.EpisodeInfo(None, None, True),
            ),
            (
                '[VCB-Studio] Violet Evergarden/SPs/[VCB-Studio] Violet Evergarden [Menu01][Ma10p_1080p][x265_flac].mkv',
                torrent.EpisodeInfo(None, None, True),
            ),
            (
                '[VCB-Studio] Violet Evergarden/SPs/[VCB-Studio] Violet Evergarden [01][Ma10p_1080p][x265_flac].mkv',
                torrent.EpisodeInfo(None, None, True),
            ),
            (
                '[Snow-Raws] Sousou no Frieren 第01話 (BD 1920x1080 HEVC-YUV420P10 FLAC).mkv',
                torrent.EpisodeInfo(None, 1, False),
            ),
            (
                '[Snow-Raws] Sousou no Frieren 第28話 (BD 1920x1080 HEVC-YUV420P10 FLAC).mkv',
                torrent.EpisodeInfo(None, 28, False),
            ),
            ('[Ohys-Raws] Jujutsu Kaisen - 01 (MBS 1280x720 x264 AAC).mp4', torrent.EpisodeInfo(None, 1, False)),
            (
                '[Kawaiika-Raws] (2014) Ao Haru Ride 01 [BDRip 1920x1080 HEVC FLAC].mkv',
                torrent.EpisodeInfo(None, 1, False),
            ),
            # Tech noise: codecs, audio channels, bit depth, HDR, fps, 4K, CRC in parens
            ('[Group] Show 01 (Dual_Audio_BD1080p_x265_10bit).mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[Group] Show 02 [BDRip_1080p_x264_10bit_FLAC].mkv', torrent.EpisodeInfo(None, 2, False)),
            ('[Group] Show 03 [BDRip 1080p x264-10bit FLAC].mkv', torrent.EpisodeInfo(None, 3, False)),
            ('[Group] Show 04 [BDRip 1080p x265 10b FLAC].mkv', torrent.EpisodeInfo(None, 4, False)),
            ('[Group] Show 05 [BDRip 1080p x264 Hi444PP FLAC].mkv', torrent.EpisodeInfo(None, 5, False)),
            ('[Group] Show 06 [BDRip 1920x1080 x264 60fps FLAC].mkv', torrent.EpisodeInfo(None, 6, False)),
            ('[Group] Show 07 [BDRip 1920x1080 x264 24bit FLAC].mkv', torrent.EpisodeInfo(None, 7, False)),
            ('[Group] Show 08 [BDRip 1080p H264 AAC-2.0].mkv', torrent.EpisodeInfo(None, 8, False)),
            ('[Group] Show 09 [BDRip 1080p x265 AC3-5.1].mkv', torrent.EpisodeInfo(None, 9, False)),
            ('[Group] Show 10 [BDRip 1080p x265 Ma10p FLAC].mkv', torrent.EpisodeInfo(None, 10, False)),
            ('[Group] Show 11 [BDRip 1080p HEVC YUV420P10 FLAC].mkv', torrent.EpisodeInfo(None, 11, False)),
            ('[Group] Show 12 [BDRip 1080p x265 2FLAC].mkv', torrent.EpisodeInfo(None, 12, False)),
            ('[Group] Show 13 [BDRip 1080p x264 2xFLAC].mkv', torrent.EpisodeInfo(None, 13, False)),
            ('[Group] Show 14 [BDRip 1080p x265 Opus2.0].mkv', torrent.EpisodeInfo(None, 14, False)),
            ('[Group] Show 15 [BDRip 1080p x265 FLAC2.0].mkv', torrent.EpisodeInfo(None, 15, False)),
            ('[Group] Show 01 [BD 1080p VP9 Opus].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[Group] Show 01 [480p XviD MP3].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[Group] Show 01 [4K HDR10+ HEVC TrueHD 7.1].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[Group] Show 01 [1080p HEVC DTS-HD MA 5.1].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[Group] Show 01 [1080p x264 E-AC3 5.1].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[Group] Show 01 [1080p x264 AC-3 2.0].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[Group] Show 01 [1080p x264 LPCM 2.0].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[Group] Show 01 [1080p x264 23.976fps FLAC].mkv', torrent.EpisodeInfo(None, 1, False)),
            (
                '[Group] Show 01 (BD 1920x1080 x264 10bit FLAC 2.0) (A1CEE1EB).mkv',
                torrent.EpisodeInfo(None, 1, False),
            ),
            ('[Group] Show FLAC 01 [1080p].mkv', torrent.EpisodeInfo(None, 1, False)),
            # Tricky titles with numbers, decimals, years, hyphens, or "Extra"
            ('[SubsPlease] 2.5 Dimensional Seduction - 01 (1080p) [1A2B3C4D].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[SubsPlease] 2.5 Dimensional Seduction - 12 (1080p) [1A2B3C4D].mkv', torrent.EpisodeInfo(None, 12, False)),
            ('[SubsPlease] 2.5 Dimensional Seduction - 07.5 (1080p).mkv', torrent.EpisodeInfo(None, 7, True)),
            ('[SubsPlease] 2.5-jigen no Ririsa - 01 (1080p) [1A2B3C4D].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[SubsPlease] 16bit Sensation - Another Layer - 01 (1080p).mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[HorribleSubs] Mob Psycho 100 - 01 [1080p].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[HorribleSubs] Mob Psycho 100 II - 01 [1080p].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[Group] Mob Psycho 100 01 [1080p].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[Group] Mob Psycho 100 [01] [BD 1080p].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[SubsPlease] 86 - Eighty Six - 01 (1080p) [1A2B3C4D].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[Group] 86 - Eighty Six 01 [1080p].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[Erai-raws] 91 Days - 04 [1080p][Multiple Subtitle].mkv', torrent.EpisodeInfo(None, 4, False)),
            ('[Group] 91 Days 01 [1080p].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[Group] 3D Kanojo Real Girl 01 [1080p].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[Group] Extra Olympia Kyklos - 01 [1080p].mkv', torrent.EpisodeInfo(None, 1, False)),
            (
                '[Judas] 3-gatsu no Lion (Season 1)/[Judas] 3-gatsu no Lion - 01 [1080p][HEVC x265 10bit].mkv',
                torrent.EpisodeInfo(1, 1, False),
            ),
            (
                '[Judas] 3-gatsu no Lion (Season 2)/[Judas] 3-gatsu no Lion S02 - 01 [1080p][HEVC x265 10bit].mkv',
                torrent.EpisodeInfo(2, 1, False),
            ),
            (
                '[Judas] Steins;Gate 0/[Judas] Steins;Gate 0 - 01 [1080p][HEVC x265 10bit].mkv',
                torrent.EpisodeInfo(None, 1, False),
            ),
            ('[Group] Steins;Gate 0 05 [BD 1080p].mkv', torrent.EpisodeInfo(None, 5, False)),
            (
                '[Judas] Hunter x Hunter (2011) - 001 [1080p][HEVC x265 10bit][Dual-Audio].mkv',
                torrent.EpisodeInfo(None, 1, False),
            ),
            (
                '[Judas] Hunter x Hunter (2011) 001 [1080p][HEVC x265 10bit].mkv',
                torrent.EpisodeInfo(None, 1, False),
            ),
            (
                '[Group] Fullmetal Alchemist (2003) 01 [BDRip 1440x1080 x264 FLAC].mkv',
                torrent.EpisodeInfo(None, 1, False),
            ),
            (
                '[Group] Neon Genesis Evangelion 01 (1995) [BDRip 1440x1080 x264 FLAC].mkv',
                torrent.EpisodeInfo(None, 1, False),
            ),
            ('[Group] Psycho-Pass 2 - 01 [BD 1080p].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[Group] Psycho-Pass 2 01 [BD 1080p].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[Group] Code Geass R2 - 01 [BD 1080p].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[Group] Code Geass R2 01 [BD 1080p].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[Group] No. 6 - 01 [BD 1080p].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[Group] 07-Ghost - 01 [720p].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[Group] 07-Ghost 01 [720p].mkv', torrent.EpisodeInfo(None, 1, False)),
            # High episode numbers must not be mistaken for resolutions
            ('[SubsPlease] One Piece - 1080 (1080p) [1A2B3C4D].mkv', torrent.EpisodeInfo(None, 1080, False)),
            ('[Group] One Piece 1080 [BDRip 1920x1080 x264 FLAC].mkv', torrent.EpisodeInfo(None, 1080, False)),
            ('[Group] One Piece 720 [BDRip 1280x720 x264 FLAC].mkv', torrent.EpisodeInfo(None, 720, False)),
            ('[Group] Detective Conan - 1000 [1080p].mkv', torrent.EpisodeInfo(None, 1000, False)),
            ('[Group] Sazae-san 2500 [720p].mkv', torrent.EpisodeInfo(None, 2500, False)),
            # Explicit markers, separators, scene dots, seasons, extras, PT-BR
            ('[Group] Show - E01 - Room 402 [1080p].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[Group] Show E05 [1080p].mkv', torrent.EpisodeInfo(None, 5, False)),
            ('[Group] Show - #05 - Room 402 [1080p].mkv', torrent.EpisodeInfo(None, 5, False)),
            ('[Group] Show Ep.01 [1080p].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[Group] Show - 01 - 100 Years Later [1080p].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[Group] Show - 2nd Season - 01 [1080p].mkv', torrent.EpisodeInfo(2, 1, False)),
            ('[Group] Show S02 - 05 [1080p].mkv', torrent.EpisodeInfo(2, 5, False)),
            ('[Judas] Show - S01E01v2 [1080p][HEVC x265 10bit].mkv', torrent.EpisodeInfo(1, 1, False)),
            ('[Group] Show S1E01 [1080p].mkv', torrent.EpisodeInfo(1, 1, False)),
            ("JoJo's Bizarre Adventure - Part 3 - Stardust Crusaders - 01 [1080p].mkv", torrent.EpisodeInfo(None, 1, False)),
            ('Monster.2004.S01E01.1080p.BluRay.DUAL.FLAC.2.0.x264-Kitsune.mkv', torrent.EpisodeInfo(1, 1, False)),
            ('Monster.2004.S01.E01.1080p.BluRay.x264-Kitsune.mkv', torrent.EpisodeInfo(1, 1, False)),
            ('Cowboy.Bebop.1998.EP01.1080p.BluRay.x264-Group.mkv', torrent.EpisodeInfo(None, 1, False)),
            ('Death.Note.2006.01.1080p.BluRay.x264-Group.mkv', torrent.EpisodeInfo(None, 1, False)),
            ('Show/Season 1/Show - 01.mkv', torrent.EpisodeInfo(1, 1, False)),
            ('Show/Temporada 2/Show - 05.mkv', torrent.EpisodeInfo(2, 5, False)),
            ('Show/3rd Season/Show - 12.mkv', torrent.EpisodeInfo(3, 12, False)),
            ('Show/S02/01.mkv', torrent.EpisodeInfo(2, 1, False)),
            ('Show/Specials/Show - SP01.mkv', torrent.EpisodeInfo(None, 1, True)),
            ('Show/Creditless/OP 01.mkv', torrent.EpisodeInfo(None, 1, True)),
            ('Show/Extras/Show - NCOP1.mkv', torrent.EpisodeInfo(None, None, True)),
            ('Show/Extras/Show - NCED02.mkv', torrent.EpisodeInfo(None, None, True)),
            ('Show/Extras/Show - PV01.mkv', torrent.EpisodeInfo(None, None, True)),
            ('Show/Extras/Show - Menu 01.mkv', torrent.EpisodeInfo(None, None, True)),
            ('Show/OVAs/Show - OVA 01.mkv', torrent.EpisodeInfo(None, 1, True)),
            ('Show/OAD/Show - OAD 02.mkv', torrent.EpisodeInfo(None, 2, True)),
            ('Show/Movies/Show - The Movie [BD 1080p].mkv', torrent.EpisodeInfo(None, None, True)),
            ('Show/Show - 12.5 [1080p].mkv', torrent.EpisodeInfo(None, 12, True)),
            ('Show/Show - 12_5 [1080p].mkv', torrent.EpisodeInfo(None, 12, True)),
            ('Show/07.5.mkv', torrent.EpisodeInfo(None, 7, True)),
            ('Show/Show - S01E07.5 [1080p].mkv', torrent.EpisodeInfo(1, 7, True)),
            ('Show/Show - S01E00 [1080p].mkv', torrent.EpisodeInfo(1, 0, False)),
            ('Show/BDMV/STREAM/00001.m2ts', torrent.EpisodeInfo(None, 1, False)),
            ('[AnimesTelecine] Naruto Shippuden - Episódio 001 [720p].mkv', torrent.EpisodeInfo(None, 1, False)),
            ('[AnimesHouse] One Piece - Episodio 1000 [1080p].mp4', torrent.EpisodeInfo(None, 1000, False)),
            ('[FansubBR] Bleach - Capítulo 15 [BD 1080p].mkv', torrent.EpisodeInfo(None, 15, False)),
            ('[SubBR] Cavaleiros do Zodíaco - Ep 01 [480p].avi', torrent.EpisodeInfo(None, 1, False)),
            (
                '[Group] Show S01-S02 Complete/Season 2/[Group] Show 04 [BDRip 1920x1080 x264 10-bit].mkv',
                torrent.EpisodeInfo(2, 4, False),
            ),
        ]
        for path, expected in cases:
            with self.subTest(path=path):
                self.assertEqual(torrent.parse_episode_info(path), expected)

    def test_nyaa_matches_episode_is_batch_and_season_matrix(self):
        match_cases = [
            ('[GSK_kun] Ao Haru Ride 01 [BDRip 1920x1080 x264 FLAC] [A1CEE1EB]', 1, True),
            ('[GSK_kun] Ao Haru Ride 01 [BDRip 1920x1080 x264 FLAC] [A1CEE1EB]', 1080, False),
            ('[GSK_kun] Ao Haru Ride 01 [BDRip 1920x1080 x264 FLAC] [A1CEE1EB]', 1920, False),
            ('[Beatrice-Raws] Your Lie in April 01 [BDRip 1920x1080 x264 10-bit FLAC]', 1, True),
            ('[Beatrice-Raws] Your Lie in April 01 [BDRip 1920x1080 x264 10-bit FLAC]', 10, False),
            ('[Kamigami] Steins;Gate 01 [BD 1920x1080 x264 Hi10P FLAC]', 10, False),
            ('[Moozzi2] Ao Haru Ride 01 (BD 1920x1080 x.264 FLAC)', 1, True),
            ('[Moozzi2] Ao Haru Ride 01 (BD 1920x1080 x.264 FLAC)', 264, False),
            ('[Moozzi2] Ao Haru Ride 05 (BD 1920x1080 x.264 FLACx2)', 5, True),
            ('[Moozzi2] Ao Haru Ride 05 (BD 1920x1080 x.264 FLACx2)', 2, False),
            ('[Group] Show 01 [BDRip 1920x1080 x264 60fps FLAC]', 60, False),
            ('[Group] Show 01 [BDRip 1080p x264-10bit FLAC]', 10, False),
            ('[Group] Show 01 [BDRip 1080p H264 AAC-2.0]', 2, False),
            ('[Group] Show 01 [BDRip 1080p x265 AC3-5.1]', 5, False),
            ('[Group] Show 01 (Dual_Audio_BD1080p_x265_10bit)', 1080, False),
            ('[Group] Show 01 (Dual_Audio_BD1080p_x265_10bit)', 10, False),
            ('[Group] Show 01 [UHD BDRip 3840x2160 HEVC 10bit HDR10 FLAC]', 10, False),
            ('[Group] Show 01v2 [BDRip 1920x1080 x264 FLAC]', 1, True),
            ('[Group] Show 01v2 [BDRip 1920x1080 x264 FLAC]', 2, False),
            ('[VCB-Studio] Violet Evergarden [01][Ma10p_1080p][x265_flac]', 1, True),
            ('[VCB-Studio] Violet Evergarden [01][Ma10p_1080p][x265_flac]', 10, False),
            ('[VCB-Studio] Violet Evergarden [01][Ma10p_1080p][x265_flac]', 1080, False),
            ('[VCB-Studio] Violet Evergarden [01][Ma10p_1080p][x265_flac]', 265, False),
            ('[VCB-Studio] Kaguya-sama [01][Ma444-10p_1080p][x265_flac]', 10, False),
            ('[SubsPlease] 2.5 Dimensional Seduction - 01 (1080p)', 1, True),
            ('[SubsPlease] 2.5 Dimensional Seduction - 01 (1080p)', 2, False),
            ('[SubsPlease] 2.5 Dimensional Seduction - 01 (1080p)', 5, False),
            ('[Erai-raws] Black Clover (TV) - 026 [1080p][Multiple Subtitle][E720C810]', 26, True),
            ('[Erai-raws] Black Clover (TV) - 026 [1080p][Multiple Subtitle][E720C810]', 720, False),
            ('[GSK_kun] Ao Haru Ride 04 [BDRip 1920x1080 x264 FLAC] [E8106E24]', 4, True),
            ('[GSK_kun] Ao Haru Ride 04 [BDRip 1920x1080 x264 FLAC] [E8106E24]', 8106, False),
            ('[Zero-Raws] Code Geass Hangyaku no Lelouch R2 04 RAW (D-TBS DivX6.8.2 1280x720)', 4, True),
            ('[Zero-Raws] Code Geass Hangyaku no Lelouch R2 04 RAW (D-TBS DivX6.8.2 1280x720)', 6, False),
            ('[Az] Clannad After Story - Another World - Kyou Chapter [1080p AAC 320k 5.1]', 320, False),
            ('[EG]Gurren_Lagann_22_BD_V2(720p_10bit)[89529968]', 22, True),
            ('[EG]Gurren_Lagann_22_BD_V2(720p_10bit)[89529968]', 2, False),
        ]
        for title, ep, expected in match_cases:
            with self.subTest(title=title, episode=ep):
                self.assertEqual(nyaa.matches_episode(title, ep), expected)

        batch_title_cases = [
            ('[VCB-Studio] Violet Evergarden [Ma10p_1080p][BDRip][01-13+OVA]', True),
            ('[Erai-raws] Fullmetal Alchemist - Brotherhood - 01 ~ 64 [1080p]', True),
            ('[Judas] Steins;Gate (Season 1) [BD 1080p]', True),
            ('[Group] Show Complete [BD 1080p]', True),
            ('[Group] Show Batch [1080p]', True),
            ('[Group] Show S01 [BD 1080p]', True),
            ('[Group] Show S01-S03 [BD 1080p]', True),
            ('[Group] Show 12 Episodes [1080p]', True),
            ('[SubsPlease] Show - 01 (1080p) [1A2B3C4D]', False),
            ('[SubsPlease] 86 - Eighty Six - 01 (1080p) [1A2B3C4D]', False),
            ('[Beatrice-Raws] Your Lie in April 01 [BDRip 1920x1080 x264 10-bit FLAC]', False),
            ('[Group] Show S01E01 [1080p]', False),
            ('[Group] Show S01 - 05 [1080p]', False),
        ]
        for title, expected in batch_title_cases:
            with self.subTest(batch_title=title):
                self.assertEqual(nyaa.is_batch_title(title), expected)

        self.assertEqual(nyaa.season_number_from_title('Show 2nd Season - 01'), 2)
        self.assertEqual(nyaa.season_number_from_title('Show - 3rd Season'), 3)
        self.assertEqual(nyaa.season_number_from_title('Show Season 2'), 2)
        self.assertIsNone(nyaa.season_number_from_title('Show Season - 01'))

    def test_is_likely_batch_release_catches_multi_gib_bd_packs_without_single_episodes(self):
        cases = [
            ('[Cleo] Houseki no Kuni | Land of the Lustrous [Dual Audio 10bit BD1080p][HEVC-x265]', '4.5 GiB', True),
            ('[Arid] Land of the Lustrous [Dual-Audio][BDRip 1080p Hi10 FLAC] | Houseki no Kuni', '27.7 GiB', True),
            ('[Seicher] Houseki no Kuni - v2 [BD 1080p FLAC][Multi-Subs]', '26.3 GiB', True),
            ('[Nekomoe kissaten&VCB-Studio] Land of the Lustrous / Houseki no Kuni 10-bit 1080p HEVC BDRip [Fin]', '22.9 GiB', True),
            ('[U3-Project] Houseki no Kuni [BDMV][Vol.1~Vol.6 Fin][JP]', '95.1 GiB', True),
            ('[Erai-raws] Houseki no Kuni (TV) - 01~12 [1080p][Multiple Subtitle]', '6.9 GiB', True),
            ('[PAS] Houseki no Kuni (Land of the Lustrous) - Vol. 01 (BD 1080p TRI-AUDIO AAC)', '3.7 GiB', False),
            ('[Beatrice-Raws] Your Lie in April 01 [BDRip 1920x1080 x264 10-bit FLAC]', '2.4 GiB', False),
            ('[HorribleSubs] Houseki no Kuni - 11 [1080p].mkv', '1022.1 MiB', False),
            ('[Judas] Koe no Katachi [BD 1080p]', '', False),
            ('Land of the Lustrous (Houseki no Kuni) [OP.ED+Specials]', '3.6 GiB', False),
        ]
        for title, size, expected in cases:
            with self.subTest(title=title, size=size):
                item = BatchItem(title=title, magnet='magnet:?xt=urn:btih:test', size=size)
                self.assertEqual(nyaa.is_likely_batch_release(item), expected)

    def test_is_br_fansub_matches_only_known_br_fansub_tags(self):
        cases = [
            ('[Seicher] Houseki no Kuni - v2 [BD 1080p FLAC][Multi-Subs]', True),
            ('[Proxy Fansub] NHK ni Youkoso! [BD][1080p][H.265][OPUS][Pt-Br SoftSub]', True),
            ('[MDAN] Monster - 01 [1080p]', True),
            ('[PUNCH!] Naruto Shippuden - 500 [1080p]', True),
            ('[Proxy Fansub & Seicher] Show - Batch', True),
            ('(Hacchi Fansubs) Show - 01 [720p]', True),
            ('[Erai-raws] Houseki no Kuni (TV) - 01~12 [1080p][PT-BR]', False),
            ('[OtherGroup] Show - 01 [1080p][PT-BR]', False),
            ('[Group] One Punch Man - 01 [1080p]', False),
            ('[Judas] Frieren S01 (BD 1080p) [Batch]', False),
        ]
        for title, expected in cases:
            with self.subTest(title=title):
                self.assertEqual(nyaa.is_br_fansub(title), expected)


if __name__ == '__main__':
    unittest.main()
