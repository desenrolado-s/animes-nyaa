"""Unit tests for jp_feynman, mpv_ipc subtitle observers, and MCP learning tools."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from anime.services import jp_feynman, mcp_core, mpv_ipc
from anime.storage import history, jp_learning, settings


class _DummyUrlResp:
    def __init__(self, body: dict):
        self._raw = json.dumps(body).encode('utf-8')

    def __enter__(self):
        return io.BytesIO(self._raw)

    def __exit__(self, *args):
        return False


class MpvSubtitleObserverTests(unittest.TestCase):
    def test_extract_subtitle_update_parses_text_and_timing(self):
        self.assertEqual(
            mpv_ipc.extract_subtitle_update(
                {'event': 'property-change', 'name': 'sub-text', 'data': '夢を守る！'}
            ),
            ('sub_text', '夢を守る！'),
        )
        self.assertEqual(
            mpv_ipc.extract_subtitle_update(
                {'event': 'property-change', 'name': 'sub-start', 'data': 12.5}
            ),
            ('sub_start', 12.5),
        )
        self.assertEqual(
            mpv_ipc.extract_subtitle_update(
                {'event': 'property-change', 'name': 'sub-end', 'data': -2}
            ),
            ('sub_end', 0.0),
        )
        self.assertIsNone(
            mpv_ipc.extract_subtitle_update(
                {'event': 'property-change', 'name': 'time-pos', 'data': 4.0}
            )
        )


class FeynmanTests(unittest.TestCase):
    def test_feynman_offline_and_gemini_grading(self):
        with tempfile.TemporaryDirectory() as tmpdir, patch.object(
            Path, 'home', return_value=Path(tmpdir)
        ):
            store = jp_learning.JpLearningStore(Path(tmpdir) / 'learn.db')
            sid = store.upsert_sentence_with_words(
                {
                    'archive_key': 'anilist:10:ep:1',
                    'anilist_id': 10,
                    'anime_title': 'Frieren',
                    'episode_number': 1,
                    'start_sec': 1.0,
                    'end_sec': 3.5,
                    'ja_text': '人間のことを知りたいです。',
                    'reading_kana': 'にんげんのことをしりたいです。',
                    'romaji': 'ningen no koto wo shiritai desu.',
                    'translation_pt': 'Eu quero conhecer sobre os humanos.',
                },
                [
                    {
                        'lemma': '人間',
                        'surface': '人間',
                        'reading_kana': 'にんげん',
                        'romaji': 'ningen',
                        'pos': 'substantivo',
                        'meaning_pt': 'humano; ser humano',
                        'jlpt_level': 4,
                        'position_idx': 0,
                    },
                ],
            )
            sentence = store.get_sentence(sid)
            self.assertIsNotNone(sentence)
            prompt = jp_feynman.create_feynman_prompt(
                target_item_type='sentence',
                item=sentence or {},
                store=store,
            )

            # Without Gemini API configured, submission queues for MCP evaluation
            queued = jp_feynman.submit_answer(
                prompt.task_id,
                (
                    'Nessa frase o personagem diz que quer conhecer os humanos: '
                    'にんげん significa ser humano, a partícula の conecta o contexto e o verbo traz desejo.'
                ),
                store=store,
                prefer_gemini=True,
                queue_for_mcp_if_no_api=True,
            )
            self.assertEqual(queued.status, 'awaiting_ai')
            self.assertEqual(queued.evaluated_by, 'pending_mcp')

            # Immediate offline evaluation grades rich explanation positively
            offline = jp_feynman.evaluate_offline_now(prompt.task_id, store=store)
            self.assertEqual(offline.status, 'evaluated')
            self.assertEqual(offline.evaluated_by, 'offline')
            self.assertTrue(offline.understood)
            self.assertGreaterEqual(offline.score, 30)

            # Gemini REST evaluation path when configured
            settings.set_learning_gemini_credentials(
                api_key='fake-gemini-key',
                model='gemini-2.5-flash',
            )
            prompt2 = jp_feynman.create_feynman_prompt(
                target_item_type='sentence',
                item=sentence or {},
                store=store,
            )
            gemini_payload = {
                'candidates': [{
                    'content': {
                        'parts': [{
                            'text': json.dumps({
                                'score': 46,
                                'understood': True,
                                'feedback': 'Excelente domínio de 人間 e da forma -tai.',
                            })
                        }]
                    }
                }]
            }
            with patch.object(
                jp_feynman,
                'urlopen',
                return_value=_DummyUrlResp(gemini_payload),
            ):
                gem_res = jp_feynman.submit_answer(
                    prompt2.task_id,
                    'Significa querer conhecer sobre os seres humanos.',
                    store=store,
                    prefer_gemini=True,
                )
            self.assertEqual(gem_res.evaluated_by, 'gemini')
            self.assertEqual(gem_res.score, 46)
            self.assertTrue(gem_res.understood)


class McpLearningToolsTests(unittest.TestCase):
    def _call_tool(self, server: mcp_core.AnimeMcpServer, name: str, args: dict) -> dict:
        resp = server.handle_message({
            'jsonrpc': '2.0',
            'id': 1,
            'method': 'tools/call',
            'params': {'name': name, 'arguments': args},
        })
        assert resp is not None
        res = resp['result']
        self.assertFalse(res.get('isError'), msg=res)
        return json.loads(res['content'][0]['text'])

    def test_mcp_learning_workflow_mine_drills_and_feynman(self):
        with tempfile.TemporaryDirectory() as tmpdir, patch.object(
            Path, 'home', return_value=Path(tmpdir)
        ):
            live_calls: list[tuple[str, dict]] = []

            def fake_live(action: str, params: dict) -> dict:
                live_calls.append((action, params))
                return {'refreshed': True}

            # Seed history.json before enabling learning to verify backfill
            history.record(
                {
                    'title': 'Frieren EP01.mkv',
                    'magnet': 'magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567',
                    'episode_number': 1,
                },
                anime={'id': 154587, 'display_title': 'Frieren', 'title': {'romaji': 'Frieren'}},
            )
            server = mcp_core.AnimeMcpServer(live_handler=fake_live)

            candidates = self._call_tool(
                server,
                'list_history_learning_candidates',
                {'backfill_from_history': True},
            )
            self.assertEqual(candidates['count'], 1)
            archive_key = candidates['episodes'][0]['archive_key']

            srt_jp = (
                "1\n00:00:02,000 --> 00:00:05,000\n夢を守るために戦う！\n\n"
                "2\n00:00:06,000 --> 00:00:09,000\n人間のことを知りたいです。\n"
            )
            mined = self._call_tool(
                server,
                'mine_episode_sentences',
                {
                    'archive_key': archive_key,
                    'japanese_srt_or_ass': srt_jp,
                    'extract_clips': False,
                },
            )
            self.assertEqual(mined['sentences_saved'], 2)
            self.assertEqual(mined['source_kind'], 'imported')
            self.assertEqual(mined['thumbs_extracted'], 0)
            tools = {t['name']: t for t in server.tool_definitions()}
            self.assertIn(
                'extract_thumbs',
                tools['mine_episode_sentences']['inputSchema']['properties'],
            )
            self.assertTrue(any(act == 'refresh_ui' for act, _ in live_calls))

            profile = self._call_tool(server, 'get_learning_profile', {'filter': 'all'})
            self.assertEqual(profile['profile']['total_sentences'], 2)
            self.assertGreaterEqual(len(profile['focus_sentences']), 2)

            target_sid = profile['focus_sentences'][0]['sentence_id']
            pushed = self._call_tool(
                server,
                'push_ai_training_session',
                {
                    'batch_title': 'Revisão Frieren Ep 1',
                    'drills': [{
                        'target_item_type': 'sentence',
                        'target_item_id': target_sid,
                        'drill_kind': 'translate',
                        'prompt_pt': 'Como você traduziria a fala abaixo?',
                        'prompt_ja': '夢を守るために戦う！',
                        'expected_answers': ['Luto para proteger os sonhos'],
                        'hints': ['夢 = sonho'],
                        'grammar_note': 'ために indica propósito ("para / a fim de").',
                    }],
                },
            )
            self.assertEqual(pushed['count'], 1)

            store = jp_learning.default_store()
            sent = store.get_sentence(target_sid) or {}
            f_prompt = jp_feynman.create_feynman_prompt(
                target_item_type='sentence',
                item=sent,
                store=store,
            )
            jp_feynman.submit_answer(
                f_prompt.task_id,
                'Significa lutar para proteger os sonhos usando ために.',
                store=store,
                prefer_gemini=False,
                queue_for_mcp_if_no_api=True,
            )

            pending = self._call_tool(
                server,
                'get_pending_feynman_tasks',
                {'status': 'awaiting_ai'},
            )
            self.assertEqual(pending['count'], 1)
            self.assertIn(sent['ja_text'], pending['tasks'][0]['prompt_text'])

            graded = self._call_tool(
                server,
                'submit_feynman_evaluation',
                {
                    'task_id': f_prompt.task_id,
                    'score': 44,
                    'understood': True,
                    'feedback': 'Perfeito! Você explicou bem ために.',
                },
            )
            self.assertEqual(graded['status'], 'evaluated')
            self.assertEqual(graded['evaluated_by'], 'mcp')

            # Resource & prompt sanity checks
            res = server.read_resource('anime://learning')
            self.assertEqual(res['contents'][0]['mimeType'], 'application/json')
            prompt = server.get_prompt('japanese_tutor_session', {'focus_anime': 'Frieren'})
            self.assertIn('push_ai_training_session', prompt['messages'][0]['content']['text'])


if __name__ == '__main__':
    unittest.main()
