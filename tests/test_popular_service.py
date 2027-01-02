"""Unit tests for the Jikan v4 popular and top-rated anime service."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError, URLError

from anime.services.metadata import popular


def _make_jikan_item(mal_id: int, *, title: str | None = None, **overrides) -> dict:
    item = {
        'mal_id': mal_id,
        'title': title or f'Anime {mal_id}',
        'title_english': f'English {mal_id}',
        'title_japanese': f'日本語 {mal_id}',
        'type': 'TV',
        'status': 'Finished Airing',
        'episodes': 12,
        'score': 8.75,
        'rank': mal_id,
        'popularity': mal_id * 2,
        'members': 1_000_000 - mal_id,
        'favorites': 50_000,
        'year': 2024,
        'synopsis': f'Synopsis for {mal_id}.',
        'genres': [{'name': 'Action'}, {'name': 'Fantasy'}],
        'url': f'https://myanimelist.net/anime/{mal_id}',
        'images': {
            'jpg': {
                'image_url': f'https://cdn.example/{mal_id}.jpg',
                'large_image_url': f'https://cdn.example/{mal_id}_large.jpg',
            }
        },
    }
    item.update(overrides)
    return item


class _FakeResponse:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload).encode('utf-8')

    def read(self, _limit: int = -1) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class PopularServiceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._home_patch = mock.patch.object(Path, 'home', return_value=Path(self._tmp.name))
        self._home_patch.start()
        popular.clear_cache(include_disk=True)

    def tearDown(self):
        popular.clear_cache(include_disk=True)
        self._home_patch.stop()
        self._tmp.cleanup()

    def test_normalize_entry_matches_catalog_and_ranking_keys(self):
        raw = _make_jikan_item(52991, title='Sousou no Frieren', score=9.31, rank=1, popularity=150)
        entry = popular.normalize_entry(raw)

        self.assertIsNotNone(entry)
        assert entry is not None
        self.assertEqual(entry['id'], 52991)
        self.assertEqual(entry['idMal'], 52991)
        self.assertEqual(entry['mal_id'], 52991)
        self.assertEqual(entry['title']['romaji'], 'Sousou no Frieren')
        self.assertEqual(entry['title']['english'], 'English 52991')
        self.assertEqual(entry['display_title'], 'English 52991')
        self.assertEqual(entry['coverImage']['large'], 'https://cdn.example/52991_large.jpg')
        self.assertEqual(entry['image_url'], 'https://cdn.example/52991_large.jpg')
        self.assertEqual(entry['format'], 'TV')
        self.assertEqual(entry['media_type'], 'TV')
        self.assertEqual(entry['status'], 'FINISHED')
        self.assertEqual(entry['seasonYear'], 2024)
        self.assertEqual(entry['year'], 2024)
        self.assertEqual(entry['episodes'], 12)
        self.assertEqual(entry['score'], 9.31)
        self.assertEqual(entry['averageScore'], 93)
        self.assertEqual(entry['rank'], 1)
        self.assertEqual(entry['popularity'], 150)
        self.assertEqual(entry['genres'], ['Action', 'Fantasy'])
        self.assertEqual(entry['description'], 'Synopsis for 52991.')
        self.assertEqual(entry['synopsis'], 'Synopsis for 52991.')
        self.assertEqual(entry['source'], 'jikan')

    def test_normalize_entry_rejects_missing_or_invalid_mal_id(self):
        self.assertIsNone(popular.normalize_entry({}))
        self.assertIsNone(popular.normalize_entry({'mal_id': 0}))
        self.assertIsNone(popular.normalize_entry({'mal_id': True}))
        self.assertIsNone(popular.normalize_entry({'mal_id': 'abc'}))

    def test_normalize_entry_falls_back_to_aired_year_and_webp(self):
        raw = _make_jikan_item(
            1,
            year=None,
            aired={'prop': {'from': {'year': 1998}}},
            images={'webp': {'large_image_url': 'https://cdn.example/1.webp'}},
            title_english='',
        )
        entry = popular.normalize_entry(raw)
        assert entry is not None
        self.assertEqual(entry['year'], 1998)
        self.assertEqual(entry['seasonYear'], 1998)
        self.assertEqual(entry['image_url'], 'https://cdn.example/1.webp')
        self.assertEqual(entry['display_title'], 'Anime 1')

    def test_fetch_page_uses_bypopularity_filter_for_popular_ranking(self):
        captured_urls: list[str] = []

        def fake_urlopen(request, timeout=15):
            captured_urls.append(request.full_url)
            return _FakeResponse({
                'data': [_make_jikan_item(1), _make_jikan_item(2)],
                'pagination': {'has_next_page': True, 'last_visible_page': 10},
            })

        with mock.patch.object(popular, 'urlopen', side_effect=fake_urlopen):
            top_items, top_info = popular.fetch_page(popular.RANKING_TOP, 1)
            pop_items, pop_info = popular.fetch_page(popular.RANKING_POPULAR, 2)

        self.assertEqual(len(top_items), 2)
        self.assertTrue(top_info['hasNextPage'])
        self.assertNotIn('filter=bypopularity', captured_urls[0])
        self.assertIn('page=1', captured_urls[0])

        self.assertEqual(len(pop_items), 2)
        self.assertEqual(pop_info['currentPage'], 2)
        self.assertIn('filter=bypopularity', captured_urls[1])
        self.assertIn('page=2', captured_urls[1])

    def test_fetch_ranking_paginates_to_100_plus_deduplicates_and_reports_pages(self):
        pages = {}
        for page_num in range(1, 6):
            start = (page_num - 1) * 25 + 1
            items = [_make_jikan_item(i) for i in range(start, start + 25)]
            if page_num == 2:
                # Inject a duplicate from page 1 to verify deduplication.
                items[0] = _make_jikan_item(1)
            pages[page_num] = {
                'data': items,
                'pagination': {'has_next_page': page_num < 10, 'last_visible_page': 10},
            }

        def fake_urlopen(request, timeout=15):
            page_num = int(request.full_url.split('page=')[1].split('&')[0])
            return _FakeResponse(pages[page_num])

        progress: list[tuple[int, int, bool]] = []

        with (
            mock.patch.object(popular, '_fetch_mal_ranking', side_effect=RuntimeError('offline')),
            mock.patch.object(popular, 'urlopen', side_effect=fake_urlopen),
        ):
            result = popular.fetch_ranking(
                popular.RANKING_TOP,
                min_items=100,
                max_pages=5,
                request_interval=0,
                on_page=lambda items, page, has_more: progress.append((page, len(items), has_more)),
            )

        # Page 1: 25, Page 2: +24 (dup removed -> 49), Page 3: 74, Page 4: 99, Page 5: 124
        self.assertEqual(len(result), 124)
        self.assertEqual(len({item['mal_id'] for item in result}), 124)
        self.assertEqual([p[0] for p in progress], [1, 2, 3, 4, 5])
        self.assertTrue(progress[0][2])
        self.assertFalse(progress[-1][2])

    def test_fetch_ranking_uses_memory_and_disk_cache(self):
        call_count = 0

        def fake_urlopen(request, timeout=15):
            nonlocal call_count
            call_count += 1
            page_num = int(request.full_url.split('page=')[1].split('&')[0])
            start = (page_num - 1) * 25 + 1
            return _FakeResponse({
                'data': [_make_jikan_item(i) for i in range(start, start + 25)],
                'pagination': {'has_next_page': page_num < 4, 'last_visible_page': 4},
            })

        with (
            mock.patch.object(popular, '_fetch_mal_ranking', side_effect=RuntimeError('offline')),
            mock.patch.object(popular, 'urlopen', side_effect=fake_urlopen),
        ):
            first = popular.fetch_ranking(
                popular.RANKING_POPULAR,
                min_items=100,
                max_pages=4,
                request_interval=0,
            )
            self.assertEqual(len(first), 100)
            self.assertEqual(call_count, 4)

            # Second call should hit in-memory cache.
            second = popular.fetch_ranking(popular.RANKING_POPULAR, min_items=100)
            self.assertEqual(len(second), 100)
            self.assertEqual(call_count, 4)

            # Clearing only memory cache should hit disk cache.
            popular.clear_cache(popular.RANKING_POPULAR, include_disk=False)
            third = popular.fetch_ranking(popular.RANKING_POPULAR, min_items=100)
            self.assertEqual(len(third), 100)
            self.assertEqual(call_count, 4)

    def test_parse_mal_ranking_html_extracts_official_fields(self):
        sample_html = """
        <tr class="ranking-list">
          <td class="rank ac"><span class="lightLink top-anime-rank-text rank1">1</span></td>
          <td class="title al">
            <a class="hoverinfo_trigger" href="https://myanimelist.net/anime/16498/Shingeki_no_Kyojin">
              <img data-src="https://cdn.myanimelist.net/r/50x70/images/anime/10/47347.jpg?s=abc" />
            </a>
            <div class="detail">
              <h3 class="fl-l fs14 fw-b anime_ranking_h3">
                <a href="https://myanimelist.net/anime/16498/Shingeki_no_Kyojin"
                >Shingeki no Kyojin &amp; Co</a>
              </h3>
              <div class="information di-ib mt4">
                TV (25 eps)<br>
                Apr 2013 - Sep 2013<br>
                4,468,642 members
              </div>
            </div>
          </td>
          <td class="score ac">
            <div class="js-top-ranking-score-col">
              <span class="text on score-label score-8">8.58</span>
            </div>
          </td>
        </tr>
        """
        items = popular._parse_mal_ranking_html(sample_html, ranking=popular.RANKING_POPULAR)
        self.assertEqual(len(items), 1)
        entry = items[0]
        self.assertEqual(entry['mal_id'], 16498)
        self.assertEqual(entry['display_title'], 'Shingeki no Kyojin & Co')
        self.assertEqual(entry['popularity'], 1)
        self.assertIsNone(entry['rank'])
        self.assertEqual(entry['members'], 4468642)
        self.assertEqual(entry['score'], 8.58)
        self.assertEqual(entry['averageScore'], 86)
        self.assertEqual(entry['episodes'], 25)
        self.assertEqual(entry['year'], 2013)
        self.assertEqual(entry['media_type'], 'TV')
        self.assertEqual(entry['source'], 'myanimelist')
        self.assertEqual(entry['image_url'], 'https://cdn.myanimelist.net/images/anime/10/47347.jpg')

    def test_retries_on_http_429_and_recovers(self):
        attempts = 0

        def fake_urlopen(request, timeout=15):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise HTTPError(
                    request.full_url,
                    429,
                    'Too Many Requests',
                    hdrs={'Retry-After': '0'},
                    fp=None,
                )
            return _FakeResponse({
                'data': [_make_jikan_item(10)],
                'pagination': {'has_next_page': False, 'last_visible_page': 1},
            })

        with (
            mock.patch.object(popular, 'urlopen', side_effect=fake_urlopen),
            mock.patch.object(popular.time, 'sleep'),
        ):
            items, _info = popular.fetch_page(popular.RANKING_TOP, 1, max_retries=3)

        self.assertEqual(attempts, 2)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['mal_id'], 10)

    def test_fetch_ranking_falls_back_to_stale_cache_on_page1_error(self):
        cache_path = popular._cache_path(popular.RANKING_TOP)
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        stale_entry = popular.normalize_entry(_make_jikan_item(42))
        cache_path.write_text(
            json.dumps({
                'ranking': popular.RANKING_TOP,
                'fetched_at': time.time() - (popular.CACHE_TTL + 3600),
                'items': [stale_entry],
            }),
            encoding='utf-8',
        )

        with mock.patch.object(popular, 'urlopen', side_effect=URLError('offline')):
            result = popular.fetch_ranking(
                popular.RANKING_TOP,
                min_items=1,
                max_pages=1,
                max_retries=1,
            )

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['mal_id'], 42)

    def test_fetch_ranking_returns_partial_results_if_later_page_fails(self):
        def fake_urlopen(request, timeout=15):
            if 'page=1' in request.full_url:
                return _FakeResponse({
                    'data': [_make_jikan_item(i) for i in range(1, 26)],
                    'pagination': {'has_next_page': True, 'last_visible_page': 4},
                })
            raise URLError('network drop')

        with (
            mock.patch.object(popular, '_fetch_mal_ranking', side_effect=RuntimeError('offline')),
            mock.patch.object(popular, 'urlopen', side_effect=fake_urlopen),
        ):
            result = popular.fetch_ranking(
                popular.RANKING_TOP,
                min_items=100,
                max_pages=4,
                request_interval=0,
                max_retries=1,
            )

        self.assertEqual(len(result), 25)
        self.assertIsNone(popular.get_cached_ranking(popular.RANKING_TOP))

    def test_invalid_ranking_raises_value_error(self):
        with self.assertRaises(ValueError):
            popular.fetch_page('unknown')


if __name__ == '__main__':
    unittest.main()
