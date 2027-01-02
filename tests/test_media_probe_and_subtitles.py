"""Offline tests for media probing, OP/ED timing, custom subtitles, audio encoding, and LRCLIB."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from anime.services.playback import mpv_ipc
from anime.services.sources import downloader
from anime.services.subtitles import lyrics, media_probe


class MediaProbeAndSubtitlesTests(unittest.TestCase):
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

    def test_encode_audio_for_mcp_transcodes_large_wav_to_compact_format(self):
        with tempfile.TemporaryDirectory() as home:
            big_wav = Path(home) / 'Monster_OP.wav'
            big_wav.write_bytes(b'R' * 240)
            ran_cmds = []

            def _fake_run(cmd, **_kwargs):
                ran_cmds.append(cmd)
                Path(cmd[-1]).write_bytes(b'RIFFCOMPACT')
                return SimpleNamespace(returncode=0, stdout='', stderr='')

            with (
                patch('anime.services.subtitles.media_probe.find_ffmpeg', return_value='/usr/bin/ffmpeg'),
                patch('anime.services.subtitles.media_probe.subprocess.run', side_effect=_fake_run),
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
                patch('anime.services.subtitles.media_probe.find_ffmpeg', return_value='/usr/bin/ffmpeg'),
                patch('anime.services.subtitles.media_probe.subprocess.run', side_effect=_fake_run_fallback),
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
        with patch('anime.services.subtitles.lyrics._lrclib_request', return_value=fake_results):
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
                patch('anime.services.subtitles.media_probe.find_ffmpeg', return_value='/usr/bin/ffmpeg'),
                patch('anime.services.subtitles.media_probe.subprocess.run', side_effect=outputs),
            ):
                segs = media_probe.detect_audio_segments(wav)
            self.assertEqual(segs[0], {'start': 4.0, 'end': 20.0})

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


if __name__ == '__main__':
    unittest.main()
