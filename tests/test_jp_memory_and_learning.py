"""Tests for SQLite Japanese learning persistence, HLR memory AI, SM-2, and Elo."""
from __future__ import annotations

import random
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from anime.services import jp_learning_engine, jp_memory_ai
from anime.storage import history, jp_learning, settings


class JpLearningEngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name)
        self.patcher = patch.object(Path, 'home', return_value=self.home)
        self.patcher.start()
        self.store = jp_learning.JpLearningStore(self.home / 'test_jp.db')
        self.store.initialize()
        self.engine = jp_learning_engine.JpLearningEngine(store=self.store)

    def tearDown(self):
        self.patcher.stop()
        self.temp.cleanup()

    def test_learning_is_disabled_by_default_and_archives_only_when_enabled(self):
        self.assertFalse(settings.learning_enabled())
        item = {'title': 'Frieren EP01', 'magnet': 'magnet:?xt=urn:btih:1111'}
        anime = {'id': 154587, 'display_title': 'Sousou no Frieren'}
        history.record(item, anime, file_index=0, file_name='Frieren - 01.mkv', episode_number=1)
        self.assertEqual(jp_learning.default_store().list_archived_episodes(), [])

        settings.set_learning_enabled(True)
        self.assertTrue(settings.learning_enabled())
        history.record(item, anime, file_index=1, file_name='Frieren - 02.mkv', episode_number=2)
        archived = jp_learning.default_store().list_archived_episodes()
        self.assertEqual(len(archived), 1)
        self.assertEqual(archived[0]['episode_number'], 2)

        imported = jp_learning.default_store().backfill_from_history()
        self.assertGreaterEqual(imported, 2)
        self.assertEqual(len(jp_learning.default_store().list_archived_episodes()), 2)

    def test_sm2_elo_immediate_retry_and_confusion_pairs(self):
        meta1 = jp_learning_engine.infer_sentence_metadata('私は覚悟を決めた。')
        s1 = self.store.upsert_sentence_with_words(
            {
                'anilist_id': 10,
                'anime_title': 'Test Show',
                'episode_number': 1,
                'start_sec': 12.0,
                'end_sec': 15.0,
                'ja_text': '私は覚悟を決めた。',
                'translation_pt': 'Eu tomei uma decisão.',
                **meta1,
            },
            meta1['tokens'],
        )
        words = self.store.list_words()
        self.assertGreaterEqual(len(words), 2)
        w1 = int(words[0]['word_id'])
        w2 = int(words[1]['word_id'])

        now = 1_700_000_000.0
        # 1) First clean fast win advances SM-2 to 1 day & increases Elo
        r1 = self.engine.record_outcome(
            item_type='sentence',
            item_id=s1,
            group_id='10',
            difficulty_prior=0.40,
            outcome='win',
            elapsed_seconds=5.0,
            now=now,
        )
        self.assertTrue(r1.is_new_item)
        self.assertEqual(r1.progress.repetitions, 1)
        self.assertEqual(r1.progress.interval_days, 1.0)
        self.assertGreater(r1.elo_delta, 0.0)
        self.assertIsNotNone(r1.predicted_recall)
        self.assertIsNotNone(r1.predicted_half_life_days)

        # 2) Immediate retry win after a mistake must NOT advance SM-2 repetitions or mastery
        self.engine.record_outcome(
            item_type='word',
            item_id=w1,
            group_id='jlpt_5',
            outcome='give_up',
            confused_with_ids=[w2],
            now=now + 10.0,
        )
        before_retry = self.store.get_progress_map('word')[('word', w1)]
        retry_res = self.engine.record_outcome(
            item_type='word',
            item_id=w1,
            group_id='jlpt_5',
            outcome='win',
            elapsed_seconds=4.0,
            is_immediate_retry=True,
            now=now + 20.0,
        )
        self.assertTrue(retry_res.is_immediate_retry)
        self.assertEqual(retry_res.progress.repetitions, before_retry.repetitions)
        self.assertEqual(retry_res.progress.mastery_score, before_retry.mastery_score)
        self.assertEqual(retry_res.elo_delta, 0.0)

        summary = self.engine.get_user_summary(now=now + 30.0)
        self.assertEqual(summary.sentences_total, 1)
        self.assertEqual(summary.sentences_seen, 1)
        self.assertEqual(len(summary.confusion_pairs), 1)
        self.assertEqual(summary.confusion_pairs[0].target_id, w1)
        self.assertEqual(summary.confusion_pairs[0].confused_id, w2)

        distractors = self.engine.build_confusion_distractors(item_type='word', target_id=w1, limit=2)
        self.assertTrue(any(int(d['word_id']) == w2 for d in distractors))

    def test_hlr_decay_modes_and_online_calibration(self):
        # Populate 5 sentences with different mastery & due states
        sids = []
        for idx, text in enumerate(('私は行く。', '君を信じる。', '夢を守る。', '時間を待つ。', '絶対諦めない。'), start=1):
            meta = jp_learning_engine.infer_sentence_metadata(text)
            sid = self.store.upsert_sentence_with_words(
                {
                    'anilist_id': 77,
                    'anime_title': 'Frieren',
                    'episode_number': idx,
                    'start_sec': float(idx * 10),
                    'end_sec': float(idx * 10 + 3),
                    'ja_text': text,
                    'translation_pt': f'Frase {idx}',
                    **meta,
                },
                meta['tokens'],
            )
            sids.append(sid)

        base_ts = time.time() - 10 * 86400.0
        # Make sids[0] failed/weak and sids[1] strong
        for step in range(4):
            self.engine.record_outcome(
                item_type='sentence',
                item_id=sids[1],
                group_id='77',
                outcome='win',
                elapsed_seconds=4.0,
                now=base_ts + step * 86400.0,
            )
        self.engine.record_outcome(
            item_type='sentence',
            item_id=sids[0],
            group_id='77',
            outcome='give_up',
            now=base_ts,
        )

        # Unseen items should be picked in 'new' mode
        rng = random.Random(42)
        picked_new = self.engine.select_next_item(target_type='sentence', mode='new', rng=rng)
        self.assertIsNotNone(picked_new)
        self.assertIn(picked_new.item_id, sids[2:])

        # Weak/failed items should be prioritized in 'hard' mode
        picked_hard = self.engine.select_next_item(target_type='sentence', mode='hard', rng=rng)
        self.assertIsNotNone(picked_hard)
        self.assertEqual(picked_hard.item_id, sids[0])

        # Verify HLR forgetting decay lowers recall over time
        pred = jp_memory_ai.MemoryPredictor()
        state = jp_memory_ai.ItemUserState(
            attempts=3,
            wins=3,
            clean_wins=3,
            streak=3,
            last_was_clean=True,
            last_reviewed_at=base_ts,
            sm2_repetitions=3,
        )
        cand = jp_memory_ai.CandidateItem(item_type='sentence', item_id=1, group_id='77', state=state)
        gstate = jp_memory_ai.UserGlobalState(attempts=5, clean_wins=4)
        p_soon = pred.predict_candidates(candidates=[cand], global_state=gstate, now=base_ts + 3600.0)[0]
        p_later = pred.predict_candidates(candidates=[cand], global_state=gstate, now=base_ts + 20 * 86400.0)[0]
        self.assertGreater(p_soon.recall_prob, p_later.recall_prob)
