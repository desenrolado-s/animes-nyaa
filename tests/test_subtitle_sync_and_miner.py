"""Unit tests for Japanese subtitle parsing, synchronization, and episode mining."""
from __future__ import annotations

import io
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from anime.services import jp_audio_player, jp_miner, jp_subtitles, subtitle_sync
from anime.storage import jp_learning

_SAMPLE_ASS = """[Script Info]
Title: Sample Anime EP01

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:03.50,OP,,0,0,0,,主題歌の歌詞
Dialogue: 0,0:00:05.00,0:00:07.20,Default,,0,0,0,,{\\i1}おはようございます！{\\i0}\\N今日も頑張ろう。
Dialogue: 0,0:00:08.00,0:00:10.00,Signs,,0,0,0,,教室の黒板
Dialogue: 0,0:00:10.50,0:00:12.50,Default,,0,0,0,,{\\p1}m 0 0 l 100 0 100 100{\\p0}
Dialogue: 0,0:00:14.00,0:00:17.00,Default,,0,0,0,,夢を守るために戦う！
"""

_SAMPLE_VTT = """WEBVTT

00:02.500 --> 00:05.000
<b>ありがとう</b>ございます！

00:06.000 --> 00:09.000
約束を忘れません。
"""


class SubtitleParsingAndImportTests(unittest.TestCase):
    def test_ass_filters_non_dialogue_and_strips_tags(self):
        cues = jp_subtitles.parse_subtitle_text(_SAMPLE_ASS, filename='ep01.ass')
        self.assertEqual(len(cues), 2)
        self.assertEqual(cues[0]['text'], 'おはようございます！ 今日も頑張ろう。')
        self.assertAlmostEqual(cues[0]['start'], 5.0, places=2)
        self.assertEqual(cues[1]['text'], '夢を守るために戦う！')

    def test_vtt_and_zip_batch_import(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as zf:
            zf.writestr('Show - 01.ass', _SAMPLE_ASS.encode('utf-8'))
            zf.writestr('Show - 02.vtt', _SAMPLE_VTT.encode('utf-8'))
            zf.writestr('readme.txt', b'ignored')

        by_ep = jp_subtitles.extract_cues_from_zip_bytes(buf.getvalue())
        self.assertIn(1, by_ep)
        self.assertIn(2, by_ep)
        self.assertEqual(by_ep[2][0]['text'], 'ありがとうございます！')

        with tempfile.TemporaryDirectory() as tmpdir:
            zip_path = Path(tmpdir) / 'subs.zip'
            zip_path.write_bytes(buf.getvalue())
            loaded = jp_subtitles.import_local_subtitles(zip_path)
            self.assertEqual(set(loaded.keys()), {1, 2})

            folder = Path(tmpdir) / 'subs_dir'
            folder.mkdir()
            (folder / 'Anime E03.vtt').write_text(_SAMPLE_VTT, encoding='utf-8')
            loaded_dir = jp_subtitles.import_local_subtitles(folder)
            self.assertEqual(loaded_dir[3][1]['text'], '約束を忘れません。')


class SubtitleSyncTests(unittest.TestCase):
    def test_constant_offset_alignment_and_bilingual_pairing(self):
        # Reference timestamps are 8.5s later than Japanese track
        ref_cues = [
            {'start': 10.0 + i * 5.0, 'end': 12.2 + i * 5.0, 'text': f'Fala {i}'}
            for i in range(12)
        ]
        jp_cues = [
            {'start': 1.5 + i * 5.0, 'end': 3.7 + i * 5.0, 'text': f'セリフ{i}です'}
            for i in range(12)
        ]
        res = subtitle_sync.align_cues_to_reference(jp_cues, ref_cues)
        self.assertAlmostEqual(res.offset_seconds, 8.5, delta=0.5)
        self.assertGreater(res.confidence, 0.7)
        self.assertEqual(res.paired_count, 12)
        self.assertEqual(res.cues[0]['translation'], 'Fala 0')
        self.assertEqual(res.cues[-1]['translation'], 'Fala 11')

    def test_split_op_eyecatch_offset_alignment(self):
        # First 15 cues differ by +2.0s; second 15 cues differ by +11.0s
        ref_first = [
            {'start': 4.0 + i * 4.0, 'end': 5.8 + i * 4.0, 'text': f'Parte A {i}'}
            for i in range(15)
        ]
        ref_second = [
            {'start': 120.0 + i * 4.0, 'end': 121.8 + i * 4.0, 'text': f'Parte B {i}'}
            for i in range(15)
        ]
        jp_first = [
            {'start': 2.0 + i * 4.0, 'end': 3.8 + i * 4.0, 'text': f'前半{i}'}
            for i in range(15)
        ]
        jp_second = [
            {'start': 109.0 + i * 4.0, 'end': 110.8 + i * 4.0, 'text': f'後半{i}'}
            for i in range(15)
        ]
        res = subtitle_sync.align_cues_to_reference(
            jp_first + jp_second,
            ref_first + ref_second,
        )
        self.assertGreaterEqual(res.paired_count, 28)
        self.assertEqual(res.cues[0]['translation'], 'Parte A 0')
        self.assertEqual(res.cues[29]['translation'], 'Parte B 14')

    def test_audio_vad_segment_alignment(self):
        speech_segs = [
            {'start': 14.0 + i * 4.0, 'end': 16.0 + i * 4.0}
            for i in range(10)
        ]
        jp_cues = [
            {'start': 10.0 + i * 4.0, 'end': 12.0 + i * 4.0, 'text': f'音声{i}'}
            for i in range(10)
        ]
        res = subtitle_sync.align_cues_to_audio_segments(jp_cues, speech_segs)
        self.assertAlmostEqual(res.offset_seconds, 4.0, delta=0.5)
        self.assertGreater(res.confidence, 0.7)


class JpMinerTests(unittest.TestCase):
    def test_mine_embedded_episode_saves_sentences_words_and_clips(self):
        with tempfile.TemporaryDirectory() as tmpdir, patch.object(
            Path, 'home', return_value=Path(tmpdir)
        ):
            store = jp_learning.JpLearningStore(Path(tmpdir) / 'learn.db')
            fake_video = Path(tmpdir) / 'frieren_01.mkv'
            fake_video.write_bytes(b'fake-mkv')

            ep_record = {
                'archive_key': 'anilist:154587:ep:1',
                'anilist_id': 154587,
                'anime_title': 'Sousou no Frieren',
                'episode_number': 1,
                'episode_file': str(fake_video),
            }
            probe_payload = {
                'subtitle_tracks': [
                    {'subtitle_index': 0, 'language': 'por', 'title': 'Português', 'is_text': True},
                    {'subtitle_index': 1, 'language': 'jpn', 'title': '日本語', 'is_text': True},
                ]
            }
            pt_cues = [
                {'start': 5.0, 'end': 7.5, 'text': 'Eu quero saber mais sobre humanos.'},
                {'start': 9.0, 'end': 11.5, 'text': 'A aventura termina hoje.'},
            ]
            jp_cues = [
                {'start': 5.0, 'end': 7.5, 'text': '人間のことを知りたいです。'},
                {'start': 9.0, 'end': 11.5, 'text': '♪'},  # filtered SFX-only cue
                {'start': 9.1, 'end': 11.4, 'text': '冒険は今日で終わる。'},
            ]

            def fake_extract_subs(_src, *, subtitle_index=0):
                return pt_cues if subtitle_index == 0 else jp_cues

            def fake_extract_clip(_src, _start, _end, out_path, **_kwargs):
                p = Path(out_path).with_suffix('.flac')
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b'fLaC-mock')
                return p

            def fake_extract_thumb(_src, _ts, dest_path, **_kwargs):
                p = Path(dest_path)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b'\xff\xd8\xff\xe0MOCKJPEG')
                return p

            with (
                patch.object(
                    jp_miner.media_probe, 'probe_media', return_value=probe_payload
                ),
                patch.object(
                    jp_miner.media_probe,
                    'extract_all_subtitle_cues',
                    side_effect=fake_extract_subs,
                ),
                patch.object(
                    jp_miner.media_probe,
                    'extract_dialogue_clip',
                    side_effect=fake_extract_clip,
                ),
                patch.object(
                    jp_miner.media_probe,
                    'extract_frame_thumbnail',
                    side_effect=fake_extract_thumb,
                ),
            ):
                res = jp_miner.mine_episode(
                    ep_record,
                    store=store,
                    media_source=fake_video,
                    allow_online=False,
                    extract_clips=True,
                    extract_thumbs=True,
                )

            self.assertEqual(res.source_kind, 'embedded_jp')
            self.assertEqual(res.sentences_saved, 2)
            self.assertGreaterEqual(res.words_linked, 4)
            self.assertEqual(res.clips_extracted, 2)
            self.assertEqual(res.thumbs_extracted, 2)

            sentences = store.list_sentences(anilist_id=154587)
            self.assertEqual(len(sentences), 2)
            by_ja = {s['ja_text']: s for s in sentences}
            self.assertEqual(
                by_ja['人間のことを知りたいです。']['translation_pt'],
                'Eu quero saber mais sobre humanos.',
            )
            self.assertEqual(
                by_ja['冒険は今日で終わる。']['translation_pt'],
                'A aventura termina hoje.',
            )
            self.assertTrue(Path(sentences[0]['audio_clip_path']).is_file())
            self.assertTrue(Path(sentences[0]['thumb_path']).is_file())
            words = store.list_words(anilist_id=154587)
            self.assertTrue(any(w['lemma'] == '人間' for w in words))

    def test_mine_episode_online_provider_with_audio_vad_sync(self):
        with tempfile.TemporaryDirectory() as tmpdir, patch.object(
            Path, 'home', return_value=Path(tmpdir)
        ):
            store = jp_learning.JpLearningStore(Path(tmpdir) / 'learn.db')
            fake_video = Path(tmpdir) / 'naruto_01.mkv'
            fake_video.write_bytes(b'fake-mkv')

            ep_record = {
                'archive_key': 'anilist:20:ep:1',
                'anilist_id': 20,
                'anime_title': 'Naruto',
                'episode_number': 1,
            }
            cand = jp_subtitles.SubtitleCandidate(
                provider='jimaku',
                title='Naruto',
                filename='naruto_01.srt',
                url='https://example.invalid/naruto_01.srt',
                episode_number=1,
                score=9.5,
            )
            online_cues = [
                {'start': 10.0, 'end': 12.0, 'text': '俺の夢は火影だ！'},
                {'start': 14.0, 'end': 16.5, 'text': '絶対に諦めない！'},
            ]
            vad_segs = [
                {'start': 13.0, 'end': 15.0},
                {'start': 17.0, 'end': 19.5},
            ]

            with (
                patch.object(
                    jp_miner.media_probe,
                    'probe_media',
                    return_value={'subtitle_tracks': []},
                ),
                patch.object(
                    jp_miner.jp_subtitles,
                    'search_all_providers',
                    return_value=[cand],
                ),
                patch.object(
                    jp_miner.jp_subtitles,
                    'fetch_candidate_cues',
                    return_value=online_cues,
                ),
                patch.object(
                    jp_miner.media_probe,
                    'detect_audio_segments',
                    return_value=vad_segs,
                ),
            ):
                res = jp_miner.mine_episode(
                    ep_record,
                    store=store,
                    media_source=fake_video,
                    allow_online=True,
                    extract_clips=False,
                )

            self.assertEqual(res.source_kind, 'online_jimaku')
            self.assertAlmostEqual(res.sync_offset_seconds, 3.0, delta=0.5)
            self.assertEqual(res.sentences_saved, 2)

    def test_enforce_audio_cache_quota_protects_favorites_and_evicts_oldest(self):
        with tempfile.TemporaryDirectory() as tmpdir, patch.object(
            Path, 'home', return_value=Path(tmpdir)
        ):
            store = jp_learning.JpLearningStore(Path(tmpdir) / 'learn.db')
            media_root = jp_miner.settings.learning_media_dir() / '10' / 'ep_1'
            media_root.mkdir(parents=True, exist_ok=True)

            fav_clip = media_root / 'fav_oldest.flac'
            fav_thumb = media_root / 'fav_oldest.jpg'
            old_clip = media_root / 'old.flac'
            mid_clip = media_root / 'mid.flac'
            new_clip = media_root / 'new.flac'
            chunk = b'A' * (3 * 1024 * 1024)  # 3 MB each -> 15 MB total (> 10 MB min quota)
            for idx, p in enumerate((fav_clip, fav_thumb, old_clip, mid_clip, new_clip)):
                p.write_bytes(chunk)
                ts = 1000.0 + idx * 100.0
                os.utime(p, (ts, ts))

            sid = store.upsert_sentence_with_words(
                {
                    'archive_key': 'anilist:10:ep:1',
                    'anilist_id': 10,
                    'anime_title': 'Test',
                    'episode_number': 1,
                    'start_sec': 1.0,
                    'end_sec': 3.0,
                    'ja_text': '夢を守る。',
                    'audio_clip_path': str(fav_clip),
                    'thumb_path': str(fav_thumb),
                },
                (),
            )
            store.set_sentence_favorite(sid, True)

            removed = jp_miner.enforce_audio_cache_quota(store, limit_mb=10)
            self.assertEqual(removed, 2)
            self.assertTrue(fav_clip.exists())
            self.assertTrue(fav_thumb.exists())
            self.assertFalse(old_clip.exists())
            self.assertFalse(mid_clip.exists())
            self.assertTrue(new_clip.exists())


class JpAudioPlayerSceneTests(unittest.TestCase):
    def test_play_video_scene_builds_mpv_command_and_guards_missing_file(self):
        player = jp_audio_player.JpAudioPlayer()
        with tempfile.TemporaryDirectory() as tmpdir:
            missing = Path(tmpdir) / 'missing.mkv'
            self.assertFalse(player.play_video_scene(missing, start_sec=1.0, end_sec=3.0))

            fake_video = Path(tmpdir) / 'ep01.mkv'
            fake_video.write_bytes(b'video')

            class _FakeProc:
                def wait(self):
                    return 0

            with (
                patch.object(jp_audio_player.shutil, 'which', return_value='/usr/bin/mpv'),
                patch.object(
                    jp_audio_player.subprocess,
                    'Popen',
                    return_value=_FakeProc(),
                ) as mock_popen,
            ):
                ok = player.play_video_scene(fake_video, start_sec=10.0, end_sec=12.5, speed=1.0)
            self.assertTrue(ok)
            cmd = mock_popen.call_args.args[0]
            self.assertEqual(cmd[0], '/usr/bin/mpv')
            self.assertIn('--keep-open=no', cmd)
            self.assertIn('--force-window=yes', cmd)
            self.assertIn('--start=9.50', cmd)
            self.assertIn('--end=13.30', cmd)
            self.assertIn('--speed=1.00', cmd)
            self.assertEqual(cmd[-1], str(fake_video))

    def test_clean_subtitle_dialogue_and_pedagogical_filter(self):
        self.assertEqual(
            jp_miner.clean_subtitle_dialogue('（教師）取っておいてくれ'),
            '取っておいてくれ',
        )
        self.assertEqual(
            jp_miner.clean_subtitle_dialogue('＜俺が働く店は➡'),
            '俺が働く店は',
        )
        self.assertEqual(
            jp_miner.clean_subtitle_dialogue('とうさんごめん｡なきごえ'),
            'とうさんごめん',
        )
        self.assertFalse(jp_miner._is_pedagogical_sentence('（女性）うっ！'))
        self.assertFalse(jp_miner._is_pedagogical_sentence('お送りします＞'))
        self.assertTrue(jp_miner._is_pedagogical_sentence('（教師）取っておいてくれ'))


if __name__ == '__main__':
    unittest.main()
