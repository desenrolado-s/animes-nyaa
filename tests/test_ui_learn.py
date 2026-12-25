"""UI integration tests for the optional 'Aprender Japonês' GTK4 module."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from anime.services import jp_audio_player, jp_miner
from anime.storage import history, jp_learning, settings
from tests.ui_test_helpers import HAS_GTK, flush_gtk, registered_app

if HAS_GTK:
    import gi

    gi.require_version('GdkPixbuf', '2.0')
    from gi.repository import GdkPixbuf, Gtk


@unittest.skipUnless(HAS_GTK, 'GTK display is not available in headless offline test environment')
class LearnJapaneseUITests(unittest.TestCase):
    def test_opt_in_visibility_navigation_drill_and_dex(self):
        with tempfile.TemporaryDirectory() as home, patch.object(
            Path, 'home', return_value=Path(home)
        ):
            app = registered_app()
            try:
                # 1) Disabled by default: sidebar button hidden, show_learn does not switch page
                self.assertFalse(settings.learning_enabled())
                self.assertFalse(app.nav_learn_button.get_visible())
                app.window.activate_action('win.nav-learn', None)
                self.assertNotEqual(app.stack.get_visible_child_name(), 'learn')

                # 2) Seed history, then enable learning and verify backfill + Alt+5 navigation
                history.record(
                    {
                        'title': 'Sousou no Frieren 01.mkv',
                        'magnet': 'magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567',
                        'episode_number': 1,
                    },
                    anime={'id': 154587, 'display_title': 'Frieren', 'title': {'romaji': 'Frieren'}},
                )
                app.set_learning_enabled(True)
                self.assertTrue(app.nav_learn_button.get_visible())

                # Mine sample Japanese cues directly into DB so session & Dex have content
                store = jp_learning.default_store()
                store.backfill_from_history()
                archived = store.list_archived_episodes(limit=10)
                self.assertEqual(len(archived), 1)
                jp_miner.mine_cues_into_store(
                    store=store,
                    ep_record=archived[0],
                    cues=[
                        {
                            'start': 2.0,
                            'end': 5.0,
                            'text': '夢を守る。',
                            'translation': 'Proteger os sonhos.',
                        },
                        {
                            'start': 6.0,
                            'end': 9.0,
                            'text': '人間を知りたい。',
                            'translation': 'Quero conhecer os humanos.',
                        },
                    ],
                    source_kind='imported',
                    extract_clips=False,
                )

                app.window.activate_action('win.nav-learn', None)
                flush_gtk()
                self.assertEqual(app.stack.get_visible_child_name(), 'learn')
                self.assertEqual(app.learn_kpi_elo.get_label(), '720')

                # 3) Configure & start training session -> hints -> jumble -> submit win
                app.learn_start_session_button.emit('clicked')
                flush_gtk()
                self.assertEqual(app.learn_stack.get_visible_child_name(), 'session')
                self.assertTrue(app.learn_prompt_card.get_visible())

                app.learn_hint_button.emit('clicked')
                app.learn_jumble_button.emit('clicked')
                flush_gtk()
                self.assertTrue(app.learn_chips_box.get_visible())

                sel = app._learn_current_selection
                self.assertIsNotNone(sel)
                expected_pt = str(sel.data.get('translation_pt') or '')
                app.learn_answer_entry.set_text(expected_pt)
                app.learn_answer_entry.emit('activate')
                flush_gtk()
                self.assertTrue(app.learn_feedback_revealer.get_reveal_child())
                self.assertGreaterEqual(app._learn_session_wins, 1)

                # 4) Open Feynman panel inside feedback and run local grading
                app.learn_feynman_toggle_button.emit('clicked')
                flush_gtk()
                self.assertTrue(app.learn_feynman_box.get_visible())
                app.learn_feynman_textview.get_buffer().set_text(
                    'Expliquei o significado principal e uso da expressão.'
                )
                app.learn_feynman_offline_button.emit('clicked')
                for _ in range(25):
                    flush_gtk()
                    if app.learn_feynman_result_label.get_visible():
                        break

                # 5) Check JaponesDex filtering (Sentences & Words)
                app.learn_stack.set_visible_child_name('dex')
                app.refresh_learn_view()
                flush_gtk()
                self.assertIsNotNone(app.learn_dex_list.get_row_at_index(0))
                app.learn_dex_words_btn.set_active(True)
                flush_gtk()
                self.assertIsNotNone(app.learn_dex_list.get_row_at_index(0))

                # 6) Check Settings binding & clean opt-out transition back to catalog
                app.show_settings()
                flush_gtk()
                self.assertIsNotNone(app.settings_window)
                app.settings_window.close()
                app.set_learning_enabled(False)
                self.assertFalse(app.nav_learn_button.get_visible())
                self.assertNotEqual(app.stack.get_visible_child_name(), 'learn')
            finally:
                app.window.close()
                flush_gtk()

    def test_scene_thumbnail_visibility_memory_mode_dex_and_play_scene(self):
        with tempfile.TemporaryDirectory() as home, patch.object(
            Path, 'home', return_value=Path(home)
        ):
            app = registered_app()
            try:
                fake_video = Path(home) / 'frieren_scene_ep01.mkv'
                fake_video.write_bytes(b'fake-mkv')
                fake_thumb = Path(home) / 'scene_01.jpg'
                pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 16, 9)
                pixbuf.fill(0x2A5599FF)
                pixbuf.savev(str(fake_thumb), 'jpeg', [], [])

                history.record(
                    {
                        'title': 'Sousou no Frieren 01.mkv',
                        'magnet': 'magnet:?xt=urn:btih:abcdef0123456789abcdef0123456789abcdef01',
                        'episode_number': 1,
                    },
                    anime={'id': 154587, 'display_title': 'Frieren', 'title': {'romaji': 'Frieren'}},
                    file_name=str(fake_video),
                )
                app.set_learning_enabled(True)
                store = jp_learning.default_store()
                store.backfill_from_history()
                archived = store.list_archived_episodes(limit=10)
                self.assertEqual(len(archived), 1)
                self.assertEqual(archived[0]['episode_file'], str(fake_video))

                sid = store.upsert_sentence_with_words(
                    {
                        'archive_key': archived[0]['archive_key'],
                        'anilist_id': 154587,
                        'anime_title': 'Frieren',
                        'episode_number': 1,
                        'start_sec': 12.0,
                        'end_sec': 15.0,
                        'ja_text': '夢を守る。',
                        'reading_kana': 'ゆめをまもる。',
                        'romaji': 'yume wo mamoru.',
                        'translation_pt': 'Proteger os sonhos.',
                        'thumb_path': str(fake_thumb),
                    },
                    [
                        {
                            'lemma': '夢',
                            'surface_form': '夢',
                            'reading': 'ゆめ',
                            'romaji': 'yume',
                            'pos': 'noun',
                            'meaning_pt': 'sonho',
                            'jlpt_level': 4,
                            'position_idx': 0,
                        }
                    ],
                )
                self.assertGreater(sid, 0)

                app.window.activate_action('win.nav-learn', None)
                flush_gtk()

                # Normal mode: thumbnail and "Ver cena" button visible immediately
                app.learn_memory_mode_check.set_active(False)
                app.learn_start_session_button.emit('clicked')
                flush_gtk()
                self.assertTrue(app.learn_scene_picture.get_visible())
                self.assertIsNotNone(app.learn_scene_picture.get_paintable())
                self.assertTrue(app.learn_play_scene_button.get_visible())

                player = jp_audio_player.default_player()
                with patch.object(player, 'play_video_scene', return_value=True) as mock_play_scene:
                    app.learn_play_scene_button.emit('clicked')
                    flush_gtk()
                mock_play_scene.assert_called_once()
                call_args, call_kwargs = mock_play_scene.call_args
                self.assertEqual(str(call_args[0]), str(fake_video))
                self.assertAlmostEqual(call_kwargs['start_sec'], 12.0, places=2)
                self.assertAlmostEqual(call_kwargs['end_sec'], 15.0, places=2)

                # Memory mode: scene thumbnail starts hidden (spoiler-safe), revealed on hint 1
                app.learn_end_session_button.emit('clicked')
                flush_gtk()
                app.learn_memory_mode_check.set_active(True)
                app.learn_start_session_button.emit('clicked')
                flush_gtk()
                self.assertFalse(app.learn_scene_picture.get_visible())
                app.learn_hint_button.emit('clicked')
                flush_gtk()
                self.assertTrue(app.learn_scene_picture.get_visible())

                # Verify JaponesDex renders visible thumbnail widget on sentence row
                app.learn_stack.set_visible_child_name('dex')
                app.learn_dex_sentences_btn.set_active(True)
                app.refresh_learn_view()
                flush_gtk()
                row = app.learn_dex_list.get_row_at_index(0)
                self.assertIsNotNone(row)
                pics: list[Gtk.Picture] = []
                child = row.get_child().get_first_child() if row and row.get_child() else None
                while child is not None:
                    if isinstance(child, Gtk.Picture):
                        pics.append(child)
                    child = child.get_next_sibling()
                self.assertTrue(any(p.get_visible() and p.get_paintable() is not None for p in pics))
            finally:
                app.window.close()
                flush_gtk()

    def test_ai_drill_audio_button_and_tts_fallback(self):
        with tempfile.TemporaryDirectory() as home, patch.object(
            Path, 'home', return_value=Path(home)
        ):
            app = registered_app()
            try:
                app.set_learning_enabled(True)
                store = jp_learning.default_store()
                sid = store.upsert_sentence_with_words(
                    {
                        'archive_key': 'anilist:209502:ep:1',
                        'anilist_id': 209502,
                        'anime_title': 'Sato-san',
                        'episode_number': 1,
                        'start_sec': 5.0,
                        'end_sec': 7.0,
                        'ja_text': '大丈夫？',
                        'reading_kana': 'だいじょうぶ',
                        'romaji': 'daijoubu',
                        'translation_pt': 'Tudo bem?',
                    },
                    [{'surface': '大丈夫', 'lemma': '大丈夫', 'reading': 'だいじょうぶ', 'meaning_pt': 'tudo bem'}],
                )
                word_row = store.list_words(limit=5)[0]
                store.add_ai_drills(
                    'Treino Diário #1',
                    [
                        {
                            'batch_title': 'Treino Diário #1',
                            'target_item_type': 'word',
                            'target_item_id': int(word_row['word_id']),
                            'drill_kind': 'listen_and_type',
                            'prompt_pt': 'Ouça/leia "Tudo bem?"',
                            'prompt_ja': '大丈夫？',
                            'expected_answers': ['大丈夫', 'だいじょうぶ'],
                        }
                    ]
                )
                self.assertGreater(sid, 0)
                app.show_learn()
                flush_gtk()

                with patch.object(jp_audio_player, 'has_tts_engine', return_value=True):
                    app._start_ai_batch_session()
                    flush_gtk()
                    self.assertTrue(app.learn_audio_row.get_visible())
                    self.assertTrue(app.learn_play_audio_button.get_visible())
                    self.assertTrue(app.learn_play_slow_button.get_visible())
                    with patch.object(
                        jp_audio_player.default_player(),
                        'speak_japanese',
                        return_value=True,
                    ) as mock_tts:
                        app.learn_play_audio_button.emit('clicked')
                        flush_gtk()
                        mock_tts.assert_called_once()
                        self.assertEqual(mock_tts.call_args.args[0], '大丈夫？')
            finally:
                app.window.close()
                flush_gtk()


if __name__ == '__main__':
    unittest.main()
