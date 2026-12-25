"""Tests for Japanese text normalization, Romaji variants, deinflection, and tokenization."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from anime.services import jp_dictionary, jp_text, jp_tokenizer


class JpTextTests(unittest.TestCase):
    def test_kana_to_hepburn_and_variants(self):
        self.assertEqual(jp_text.kana_to_hepburn('リザードン'), 'rizaadon')
        variants = jp_text.kana_to_romaji_variants('図書館')
        self.assertEqual(variants, set())  # Kanji has no direct kana mapping
        toshokan = jp_text.kana_to_romaji_variants('としょかん')
        self.assertIn('toshokan', toshokan)
        self.assertIn('tosyokan', toshokan)
        tokyo = jp_text.kana_to_romaji_variants('とうきょう')
        self.assertIn('toukyou', tokyo)
        self.assertIn('tokyo', tokyo)
        shinbun = jp_text.kana_to_romaji_variants('しんぶん')
        self.assertIn('shinbun', shinbun)
        self.assertIn('shimbun', shinbun)

    def test_furigana_helpers_and_pango_escaping(self):
        marked = '私[わたし]は覚悟[かくご]を決[き]めた'
        self.assertEqual(jp_text.strip_furigana(marked), '私は覚悟を決めた')
        self.assertEqual(jp_text.furigana_to_kana(marked), 'わたしはかくごをきめた')
        pango = jp_text.furigana_to_pango(marked)
        self.assertIn('私<span', pango)
        self.assertIn('(わたし)', pango)
        self.assertIn('(かくご)', pango)

    def test_match_jp_guess_accepts_kana_romaji_pt_and_close_typos(self):
        answer_map = jp_text.build_accepted_answers_map(
            ja_text='覚悟',
            reading_kana='かくご',
            translation_pt='determinação; preparo',
            translation_en='resolve',
        )
        res_exact, match = jp_text.match_jp_guess('kakugo', answer_map)
        self.assertIs(res_exact, jp_text.GuessResult.EXACT)
        self.assertIsNotNone(match)
        self.assertEqual(match.kind, 'romaji')

        res_pt, _ = jp_text.match_jp_guess('determinacao', answer_map)
        self.assertIs(res_pt, jp_text.GuessResult.EXACT)

        res_kana, _ = jp_text.match_jp_guess('カクゴ', answer_map)
        self.assertIs(res_kana, jp_text.GuessResult.EXACT)

        res_close, _ = jp_text.match_jp_guess('determinasao', answer_map)
        self.assertIs(res_close, jp_text.GuessResult.CLOSE)

        res_wrong, _ = jp_text.match_jp_guess('batata', answer_map)
        self.assertIs(res_wrong, jp_text.GuessResult.WRONG)

    def test_jumble_jp_segments_changes_order_when_possible(self):
        segs = ['私', 'は', '覚悟', 'を', '決めた']
        shuffled = jp_text.jumble_jp_segments(segs)
        self.assertEqual(sorted(shuffled), sorted(segs))
        self.assertNotEqual(shuffled, segs)


class JpDictionaryAndTokenizerTests(unittest.TestCase):
    def test_deinflection_resolves_conjugated_verbs_and_adjectives(self):
        with tempfile.TemporaryDirectory() as tmpdir, patch.object(Path, 'home', return_value=Path(tmpdir)):
            dic = jp_dictionary.JpDictionary()
            entry, cand = dic.lookup_with_deinflection('食べたくなかった')
            self.assertIsNotNone(entry)
            self.assertEqual(entry.lemma, '食べる')
            self.assertIsNotNone(cand)

            entry2, _ = dic.lookup_with_deinflection('信じられない')
            self.assertIsNotNone(entry2)
            self.assertEqual(entry2.lemma, '信じる')

            entry3, _ = dic.lookup_with_deinflection('諦めた')
            self.assertIsNotNone(entry3)
            self.assertEqual(entry3.lemma, '諦める')

    def test_pure_python_tokenizer_segments_sentence_and_scores_i_plus_1(self):
        with tempfile.TemporaryDirectory() as tmpdir, patch.object(Path, 'home', return_value=Path(tmpdir)):
            dic = jp_dictionary.JpDictionary()
            with patch.object(jp_tokenizer, '_has_optional_sudachi', return_value=False), \
                 patch.object(jp_tokenizer, '_has_optional_fugashi', return_value=False):
                tokens = jp_tokenizer.tokenize_sentence('私は覚悟を決めた。', dictionary=dic)
            lemmas = [t.lemma for t in tokens]
            self.assertIn('私', lemmas)
            self.assertIn('覚悟', lemmas)
            self.assertIn('決める', lemmas)

            furi, kana, romaji = jp_tokenizer.build_furigana_and_romaji(tokens)
            self.assertIn('覚悟[かくご]', furi)
            self.assertIn('かくご', kana)
            self.assertIn('kakugo', romaji.replace(' ', ''))

            metrics = jp_tokenizer.estimate_sentence_metrics(tokens, known_lemmas={'私', '決める'})
            self.assertEqual(metrics['unknown_words_count'], 1)
            self.assertTrue(metrics['is_i_plus_1'])
            self.assertEqual(metrics['unknown_lemmas'], ['覚悟'])

    def test_download_optional_jmdict_falls_back_to_edrdg_xml_and_indexes_sqlite(self):
        import gzip
        import io
        from urllib.error import HTTPError

        sample_xml = '''<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE JMdict [
<!ENTITY n "noun (common) (futsuumeishi)">
]>
<JMdict>
<entry>
  <ent_seq>1500000</ent_seq>
  <k_ele><keb>魔法少女</keb><ke_pri>nf08</ke_pri></k_ele>
  <r_ele><reb>まほうしょうじょ</reb><re_pri>nf08</re_pri></r_ele>
  <sense><pos>&n;</pos><gloss xml:lang="eng">magical girl</gloss></sense>
</entry>
</JMdict>'''.encode('utf-8')
        gz_buf = io.BytesIO()
        with gzip.GzipFile(fileobj=gz_buf, mode='wb') as gz:
            gz.write(sample_xml)
        gz_bytes = gz_buf.getvalue()

        class _FakeResp:
            def __init__(self, data: bytes):
                self._bio = io.BytesIO(data)
                self.headers = {'Content-Length': str(len(data))}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, n: int = -1) -> bytes:
                return self._bio.read(n)

        def fake_urlopen(req, timeout=90):
            url = getattr(req, 'full_url', str(req))
            if 'github.com' in url:
                raise HTTPError(url, 404, 'Not Found', {}, None)
            return _FakeResp(gz_bytes)

        with tempfile.TemporaryDirectory() as tmpdir, patch.object(
            Path, 'home', return_value=Path(tmpdir)
        ), patch.object(jp_dictionary, 'urlopen', side_effect=fake_urlopen):
            out = jp_dictionary.download_optional_jmdict_pack()
            self.assertTrue(out.is_file())
            dic = jp_dictionary.JpDictionary()
            self.assertTrue(dic.has_optional_pack())
            hits = dic.lookup_exact('魔法少女')
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0].reading, 'まほうしょうじょ')
            self.assertEqual(hits[0].meaning_en, 'magical girl')
            self.assertEqual(hits[0].pos, 'substantivo')
            self.assertEqual(hits[0].freq_rank, 3600)

    def test_conjugated_surface_reading_and_prolonged_sound_mark(self):
        self.assertEqual(
            jp_tokenizer._compute_surface_reading('取っておいて', '取っておく', 'とっておく'),
            'とっておいて',
        )
        self.assertEqual(
            jp_tokenizer._compute_surface_reading('抱き締めて', '抱き締める', 'だきしめる'),
            'だきしめて',
        )
        self.assertEqual(
            jp_tokenizer._compute_surface_reading('来て', '来る', 'くる'),
            'きて',
        )
        tokens = jp_tokenizer.tokenize_sentence('食べてどーも')
        furi, kana, _romaji = jp_tokenizer.build_furigana_and_romaji(tokens)
        self.assertIn('食べて[たべて]', furi)
        self.assertIn('たべて', kana)
        self.assertIn('どーも', kana)
