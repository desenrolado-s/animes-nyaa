"""Unit tests for pure modules extracted during the dev refactor."""
from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from anime.services.playback import playback_sessions
from anime.services.sources import BatchFile, BatchItem, item_get
from anime.services.subtitles import subtitle_parts
from anime.services.mcp import BoundedJobRunner


class SubtitlePartsTests(unittest.TestCase):
    def test_load_save_merge_and_delete_parts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            srt_path = Path(tmp) / 'ep01.srt'
            self.assertEqual(subtitle_parts.load_subtitle_parts(srt_path), {})

            op_srt = '1\n00:00:01,000 --> 00:00:03,000\nOP line\n'
            parts, merged = subtitle_parts.merge_subtitle_part({}, 'op', op_srt)
            self.assertEqual(list(parts.keys()), ['op'])
            self.assertIn('OP line', merged)
            subtitle_parts.save_subtitle_parts(srt_path, parts)

            loaded = subtitle_parts.load_subtitle_parts(srt_path)
            self.assertEqual(list(loaded.keys()), ['op'])

            ed_srt = '1\n00:22:00,000 --> 00:22:02,000\nED line\n'
            parts, merged = subtitle_parts.merge_subtitle_part(loaded, 'ed', ed_srt)
            self.assertEqual(set(parts.keys()), {'op', 'ed'})
            self.assertIn('OP line', merged)
            self.assertIn('ED line', merged)

            # Replacing with 'episode' drops OP/ED parts cleanly.
            ep_srt = '1\n00:01:00,000 --> 00:01:02,000\nDialogue\n'
            ep_parts, ep_merged = subtitle_parts.merge_subtitle_part(parts, 'episode', ep_srt)
            self.assertEqual(list(ep_parts.keys()), ['episode'])
            self.assertEqual(ep_merged.strip(), ep_srt.strip())

            subtitle_parts.save_subtitle_parts(srt_path, {})
            self.assertFalse(subtitle_parts.parts_path_for(srt_path).exists())

            subtitle_parts.save_subtitle_parts(srt_path, ep_parts)
            self.assertTrue(subtitle_parts.parts_path_for(srt_path).exists())
            subtitle_parts.delete_subtitle_parts(srt_path)
            self.assertFalse(subtitle_parts.parts_path_for(srt_path).exists())


class PlaybackSessionManagerTests(unittest.TestCase):
    def test_register_update_unregister_and_snapshots(self) -> None:
        mgr = playback_sessions.PlaybackSessionManager()
        self.assertFalse(mgr.has_sessions())
        self.assertIsNone(mgr.snapshot_one())

        active = mgr.register(1, {'ipc_socket': '/tmp/s1.sock', 'phase': 'loading', 'title': 'Ep 1'})
        self.assertIsNotNone(active)
        self.assertEqual(mgr.current_id, 1)
        self.assertTrue(mgr.has_sessions())

        mgr.register(2, {'ipc_socket': '/tmp/s2.sock', 'phase': 'loading', 'title': 'Ep 2'})
        self.assertEqual(mgr.current_id, 2)

        was_cur, cur = mgr.update(1, phase='playing', position=12.5)
        self.assertFalse(was_cur)
        self.assertIsNone(cur)

        was_cur, cur = mgr.update(2, phase='playing', position=30.0)
        self.assertTrue(was_cur)
        assert cur is not None
        self.assertEqual(cur['position'], 30.0)

        all_snaps = mgr.snapshot_all()
        self.assertEqual([s['session_id'] for s in all_snaps], [1, 2])
        snap1 = mgr.snapshot_one(1)
        assert snap1 is not None
        self.assertEqual(snap1['position'], 12.5)

        removed, new_active = mgr.unregister(2)
        assert removed is not None and new_active is not None
        self.assertEqual(removed['session_id'], 2)
        self.assertEqual(new_active['session_id'], 1)
        self.assertEqual(mgr.current_id, 1)

        with self.assertRaises(ValueError):
            mgr.snapshot_one('not-an-id')

    def test_legacy_fallback_and_killpg_callback(self) -> None:
        calls: list[tuple[int, int]] = []
        mgr = playback_sessions.PlaybackSessionManager(
            killpg_fn=lambda pgid, sig: calls.append((pgid, sig)),
        )
        with patch(
            'anime.services.playback.playback_sessions.app_control.query_mpv_status',
            side_effect=FileNotFoundError('no sock'),
        ):
            state = mgr.assemble_live_state(
                {'active_page': 'catalog'},
                legacy_sock='/tmp/nonexistent-legacy.sock',
                legacy_info={'title': 'Legacy Ep', 'phase': 'playing'},
            )
        self.assertEqual(state['player_count'], 1)
        self.assertEqual(state['playback']['title'], 'Legacy Ep')
        self.assertFalse(state['playback']['ipc_ready'])

        class FakeProc:
            pid = 99999
            terminated = False

            def terminate(self) -> None:
                self.terminated = True

        proc = FakeProc()
        with patch('anime.services.playback.playback_sessions.os.getpgid', return_value=12345):
            mgr.terminate_process_group(proc)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], 12345)


class BoundedJobRunnerTests(unittest.TestCase):
    def test_deduplicates_background_job_and_returns_pending_then_result(self) -> None:
        runner = BoundedJobRunner()
        gate = threading.Event()
        calls = 0

        def worker(set_stage):
            nonlocal calls
            calls += 1
            set_stage('working')
            gate.wait(timeout=2.0)
            return {'ok': True}

        done1, res1 = runner.run(
            ('k', 1),
            worker,
            wait_seconds=0.02,
            pending_status='probing',
            pending_probed_via='background_job',
            retry_note='retry',
            cache_ttl=10.0,
        )
        self.assertFalse(done1)
        self.assertEqual(res1['status'], 'probing')
        self.assertEqual(res1['stage'], 'working')

        gate.set()
        done2, res2 = runner.run(
            ('k', 1),
            worker,
            wait_seconds=2.0,
            pending_status='probing',
            pending_probed_via='background_job',
            retry_note='retry',
            cache_ttl=10.0,
        )
        self.assertTrue(done2)
        self.assertEqual(res2, {'ok': True})
        self.assertEqual(calls, 1)

    def test_probe_cache_roundtrip_and_expiry(self) -> None:
        runner = BoundedJobRunner()
        runner.store_cached_probe(('url', 'http://example/ep1'), {'duration': 1420.0})
        self.assertEqual(
            runner.get_cached_probe(('url', 'http://example/ep1'), max_age=60.0),
            {'duration': 1420.0},
        )
        time.sleep(0.01)
        self.assertIsNone(runner.get_cached_probe(('url', 'http://example/ep1'), max_age=0.0))


class SourceModelsTests(unittest.TestCase):
    def test_batch_file_and_item_roundtrip_and_helpers(self) -> None:
        raw_file = {
            'index': 2,
            'name': 'Show/Ep 03.mkv',
            'size': '500 MB',
            'url': 'https://archive.org/download/show/Ep%2003.mkv',
            'size_bytes': '500000000',
        }
        bf = BatchFile.from_mapping(raw_file)
        self.assertEqual(bf.index, 2)
        self.assertEqual(bf.size_bytes, 500_000_000)
        self.assertEqual(bf.effective_url, raw_file['url'])
        self.assertEqual(bf.to_dict()['size_bytes'], 500_000_000)
        self.assertIs(BatchFile.from_mapping(bf), bf)

        item = BatchItem.from_mapping({
            'title': 'Show Archive',
            'magnet': 'https://archive.org/download/show',
            'source_type': 'archive',
            'seeders': 12,
            'file_count': '1',
            'archive_files': [raw_file],
        })
        self.assertEqual(item.source_url, 'https://archive.org/download/show')
        self.assertEqual(item.seeders, '12')
        self.assertEqual(item.file_count, 1)
        self.assertEqual(len(item.archive_files), 1)
        self.assertIn('archive_files', item.to_dict())
        self.assertNotIn('archive_files', item.to_favorite_dict())
        self.assertEqual(item_get(item, 'title'), 'Show Archive')
        self.assertEqual(item_get(item, 'source_url'), 'https://archive.org/download/show')
        self.assertEqual(item_get({'title': 'Dict'}, 'title'), 'Dict')
        self.assertEqual(item_get(None, 'title', 'fallback'), 'fallback')
        self.assertIs(BatchItem.from_mapping(item), item)


if __name__ == '__main__':
    unittest.main()
