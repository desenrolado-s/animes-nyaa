"""Layered Japanese morphological tokenizer (optional SudachiPy/Fugashi or pure-Python DP)."""
from __future__ import annotations

import importlib.util
from dataclasses import dataclass
from typing import Any, Sequence

from . import jp_dictionary, jp_text

_PUNCT_CHARS = frozenset('。、！？「」『』（）()[]【】＜＞《》｟｠≪≫・…〜―—.,!? \t\n\r　')


def _compute_surface_reading(surface: str, lemma: str, lemma_reading: str) -> str:
    """Derive the inflected kana reading for `surface` from `lemma` and `lemma_reading`."""
    surf = (surface or '').strip()
    lem = (lemma or '').strip()
    lread = jp_text.katakana_to_hiragana((lemma_reading or '').strip())
    if not surf:
        return ''
    if surf == lem:
        return lread or surf
    if not jp_text.contains_kanji(surf):
        return jp_text.katakana_to_hiragana(surf)
    if lem in {'来る', 'くる'} and surf.startswith('来'):
        tail = jp_text.katakana_to_hiragana(surf[1:])
        if tail.startswith(('ない', 'よう', 'られ', 'させ', 'い')):
            return 'こ' + tail
        if tail.startswith(('る', 'れ')):
            return 'く' + tail
        return 'き' + tail
    last_kanji = max((idx for idx, ch in enumerate(lem) if _char_class(ch) == 'kanji'), default=-1)
    if last_kanji >= 0:
        stem = lem[:last_kanji + 1]
        lem_tail = jp_text.katakana_to_hiragana(lem[last_kanji + 1:])
        if surf.startswith(stem) and lread and (not lem_tail or lread.endswith(lem_tail)):
            stem_read = lread[:len(lread) - len(lem_tail)] if lem_tail else lread
            return stem_read + jp_text.katakana_to_hiragana(surf[len(stem):])
    return lread or surf


def _char_class(ch: str) -> str:
    if ch in _PUNCT_CHARS:
        return 'punct'
    code = ord(ch)
    if 0x4E00 <= code <= 0x9FFF or ch == '々':
        return 'kanji'
    if 0x3040 <= code <= 0x309F:
        return 'hiragana'
    if 0x30A0 <= code <= 0x30FF or ch == 'ー':
        return 'katakana'
    if ch.isascii() and ch.isalnum():
        return 'ascii'
    return 'other'


def _is_content_pos(pos: str) -> bool:
    return pos not in {'punct', 'symbol', ''}


@dataclass(frozen=True)
class TokenInfo:
    surface: str
    lemma: str
    reading: str
    reading_surface: str
    romaji: str
    pos: str
    meaning_pt: str
    meaning_en: str
    jlpt_level: int | None
    freq_rank: int | None
    kanji_chars: str
    difficulty_prior: float
    is_content_word: bool


def _jlpt_to_prior(jlpt_level: int | None, freq_rank: int | None) -> float:
    if jlpt_level == 5:
        base = 0.22
    elif jlpt_level == 4:
        base = 0.34
    elif jlpt_level == 3:
        base = 0.48
    elif jlpt_level == 2:
        base = 0.64
    elif jlpt_level == 1:
        base = 0.78
    else:
        base = 0.42
    if freq_rank is not None:
        if freq_rank <= 50:
            base -= 0.06
        elif freq_rank <= 200:
            base -= 0.02
        elif freq_rank >= 3000:
            base += 0.08
    return round(max(0.08, min(0.92, base)), 4)


def _has_optional_fugashi() -> bool:
    return importlib.util.find_spec('fugashi') is not None


def _has_optional_sudachi() -> bool:
    return importlib.util.find_spec('sudachipy') is not None


def _try_external_tokenize(
    text: str,
    dictionary: jp_dictionary.JpDictionary,
) -> list[TokenInfo] | None:
    """Use SudachiPy or Fugashi when installed on host, enriching with local dictionary glosses."""
    if _has_optional_sudachi():
        try:
            from sudachipy import dictionary as s_dict  # type: ignore[import-not-found]
            from sudachipy import tokenizer as s_tok  # type: ignore[import-not-found]

            tok = s_dict.Dictionary().create()
            mode = s_tok.Tokenizer.SplitMode.C
            tokens: list[TokenInfo] = []
            for m in tok.tokenize(text, mode):
                surf = m.surface()
                if not surf or surf.isspace():
                    continue
                lemma = m.dictionary_form() or surf
                reading_kata = m.reading_form() or surf
                reading = jp_text.katakana_to_hiragana(reading_kata)
                pos_parts = m.part_of_speech()
                pos = str(pos_parts[0] if pos_parts else '')
                if all(ch in _PUNCT_CHARS for ch in surf):
                    continue
                entries = dictionary.lookup_exact(lemma) or dictionary.lookup_exact(surf)
                best = entries[0] if entries else None
                jlpt = best.jlpt_level if best else None
                freq = best.freq_rank if best else None
                tokens.append(
                    TokenInfo(
                        surface=surf,
                        lemma=best.lemma if best else lemma,
                        reading=best.reading if best else reading,
                        reading_surface=reading,
                        romaji=jp_text.kana_to_hepburn(reading),
                        pos=best.pos if best else pos,
                        meaning_pt=best.meaning_pt if best else '',
                        meaning_en=best.meaning_en if best else '',
                        jlpt_level=jlpt,
                        freq_rank=freq,
                        kanji_chars=jp_text.extract_kanji_chars(best.lemma if best else lemma),
                        difficulty_prior=_jlpt_to_prior(jlpt, freq),
                        is_content_word=pos not in {'補助記号', '記号', '助詞', '助動詞'},
                    )
                )
            return tokens or None
        except Exception:
            pass

    if _has_optional_fugashi():
        try:
            import fugashi  # type: ignore[import-not-found]

            tagger = fugashi.Tagger()
            tokens = []
            for word in tagger(text):
                surf = str(word.surface or '').strip()
                if not surf or all(ch in _PUNCT_CHARS for ch in surf):
                    continue
                feat = word.feature
                lemma = str(getattr(feat, 'lemma', '') or surf)
                kana = str(getattr(feat, 'kana', '') or surf)
                reading = jp_text.katakana_to_hiragana(kana)
                pos = str(getattr(feat, 'pos1', '') or '')
                entries = dictionary.lookup_exact(lemma) or dictionary.lookup_exact(surf)
                best = entries[0] if entries else None
                jlpt = best.jlpt_level if best else None
                freq = best.freq_rank if best else None
                tokens.append(
                    TokenInfo(
                        surface=surf,
                        lemma=best.lemma if best else lemma,
                        reading=best.reading if best else reading,
                        reading_surface=reading,
                        romaji=jp_text.kana_to_hepburn(reading),
                        pos=best.pos if best else pos,
                        meaning_pt=best.meaning_pt if best else '',
                        meaning_en=best.meaning_en if best else '',
                        jlpt_level=jlpt,
                        freq_rank=freq,
                        kanji_chars=jp_text.extract_kanji_chars(best.lemma if best else lemma),
                        difficulty_prior=_jlpt_to_prior(jlpt, freq),
                        is_content_word=pos not in {'補助記号', '記号', '助詞', '助動詞'},
                    )
                )
            return tokens or None
        except Exception:
            pass
    return None


def _pure_python_dp_tokenize(
    text: str,
    dictionary: jp_dictionary.JpDictionary,
) -> list[TokenInfo]:
    """Segment Japanese text via shortest-cost lattice DP using dictionary + deinflection."""
    raw = (text or '').strip()
    n = len(raw)
    if n == 0:
        return []

    # DP state: dp[i] = (min_cost, prev_index, TokenInfo | None)
    inf = 10**9
    dp: list[tuple[float, int, TokenInfo | None]] = [(inf, -1, None)] * (n + 1)
    dp[0] = (0.0, -1, None)

    for i in range(n):
        base_cost = dp[i][0]
        if base_cost >= inf:
            continue

        ch = raw[i]
        cls = _char_class(ch)

        # 1) Skip punctuation / whitespace with near-zero cost
        if cls == 'punct':
            j = i + 1
            while j < n and _char_class(raw[j]) == 'punct':
                j += 1
            cand_cost = base_cost + 0.05
            if cand_cost < dp[j][0]:
                dp[j] = (cand_cost, i, None)
            continue

        # 2) Dictionary & deinflection prefix edges
        matches = dictionary.find_prefix_matches(raw[i:], max_len=12)
        for length, entry, deinf in matches:
            j = i + length
            surf = raw[i:j]
            # Reward longer known words & lower frequency rank; slightly penalize deep deinflection
            freq_bonus = 0.25 if (entry.freq_rank is not None and entry.freq_rank <= 100) else 0.0
            deinf_pen = 0.12 * len(deinf.reasons) if deinf else 0.0
            edge_cost = 1.0 - min(0.75, length * 0.18) - freq_bonus + deinf_pen
            if entry.pos in {'particle', 'copula'} and length == 1:
                edge_cost -= 0.15
            cand_cost = base_cost + max(0.08, edge_cost)
            if cand_cost < dp[j][0]:
                reading_surf = _compute_surface_reading(surf, entry.lemma, entry.reading)
                is_content = entry.pos not in {'particle', 'copula', 'conj', 'punct'}
                tok = TokenInfo(
                    surface=surf,
                    lemma=entry.lemma,
                    reading=entry.reading,
                    reading_surface=reading_surf,
                    romaji=jp_text.kana_to_hepburn(reading_surf),
                    pos=entry.pos,
                    meaning_pt=entry.meaning_pt,
                    meaning_en=entry.meaning_en,
                    jlpt_level=entry.jlpt_level,
                    freq_rank=entry.freq_rank,
                    kanji_chars=jp_text.extract_kanji_chars(entry.lemma),
                    difficulty_prior=_jlpt_to_prior(entry.jlpt_level, entry.freq_rank),
                    is_content_word=is_content,
                )
                dp[j] = (cand_cost, i, tok)

        # 3) Fallback script-run edges (Katakana loanwords, Kanji+okurigana, ASCII, single char)
        if cls == 'katakana':
            j = i + 1
            while j < n and _char_class(raw[j]) == 'katakana':
                j += 1
            surf = raw[i:j]
            cand_cost = base_cost + (1.35 if j - i >= 2 else 2.2)
            if cand_cost < dp[j][0]:
                reading = jp_text.katakana_to_hiragana(surf)
                dp[j] = (
                    cand_cost,
                    i,
                    TokenInfo(
                        surface=surf,
                        lemma=surf,
                        reading=reading,
                        reading_surface=reading,
                        romaji=jp_text.kana_to_hepburn(surf),
                        pos='noun',
                        meaning_pt='',
                        meaning_en='',
                        jlpt_level=None,
                        freq_rank=None,
                        kanji_chars='',
                        difficulty_prior=0.38,
                        is_content_word=True,
                    ),
                )
        elif cls == 'kanji':
            # Contiguous kanji compound up to 4 chars, optionally followed by okurigana
            j = i + 1
            while j < n and (j - i) < 4 and _char_class(raw[j]) == 'kanji':
                j += 1
            surf = raw[i:j]
            cand_cost = base_cost + (1.65 if len(surf) >= 2 else 2.3)
            if cand_cost < dp[j][0]:
                dp[j] = (
                    cand_cost,
                    i,
                    TokenInfo(
                        surface=surf,
                        lemma=surf,
                        reading=surf,
                        reading_surface=surf,
                        romaji='',
                        pos='noun',
                        meaning_pt='',
                        meaning_en='',
                        jlpt_level=3 if len(surf) >= 2 else 4,
                        freq_rank=None,
                        kanji_chars=jp_text.extract_kanji_chars(surf),
                        difficulty_prior=0.52,
                        is_content_word=True,
                    ),
                )

        # Single-character fallback guarantees reachability
        j = i + 1
        surf = raw[i:j]
        cand_cost = base_cost + 2.6
        if cand_cost < dp[j][0]:
            reading = jp_text.katakana_to_hiragana(surf) if cls == 'katakana' else surf
            dp[j] = (
                cand_cost,
                i,
                TokenInfo(
                    surface=surf,
                    lemma=surf,
                    reading=reading,
                    reading_surface=reading,
                    romaji=jp_text.kana_to_hepburn(reading),
                    pos='other',
                    meaning_pt='',
                    meaning_en='',
                    jlpt_level=None,
                    freq_rank=None,
                    kanji_chars=jp_text.extract_kanji_chars(surf),
                    difficulty_prior=0.45,
                    is_content_word=cls in {'kanji', 'katakana'},
                ),
            )

    # Backtrack winning path
    result: list[TokenInfo] = []
    idx = n
    while idx > 0:
        _, prev_idx, tok = dp[idx]
        if tok is not None:
            result.append(tok)
        idx = prev_idx
    result.reverse()
    return result


def tokenize_sentence(
    text: str,
    *,
    dictionary: jp_dictionary.JpDictionary | None = None,
) -> list[TokenInfo]:
    """Tokenize a Japanese sentence into vocabulary tokens with readings and glosses."""
    cleaned = (text or '').strip()
    if not cleaned:
        return []
    dic = dictionary or jp_dictionary.default_dictionary()
    external = _try_external_tokenize(cleaned, dic)
    if external is not None:
        return external
    return _pure_python_dp_tokenize(cleaned, dic)


def build_furigana_and_romaji(tokens: Sequence[TokenInfo]) -> tuple[str, str, str]:
    """Build (furigana_markup, reading_kana, romaji) from a sentence's tokens."""
    furi_parts: list[str] = []
    kana_parts: list[str] = []
    romaji_parts: list[str] = []
    for tok in tokens:
        if jp_text.contains_kanji(tok.surface) and tok.reading_surface and tok.reading_surface != tok.surface:
            furi_parts.append(f'{tok.surface}[{tok.reading_surface}]')
            kana_parts.append(tok.reading_surface)
        else:
            furi_parts.append(tok.surface)
            kana_parts.append(tok.reading_surface or tok.surface)
        rom = jp_text.kana_to_hepburn(tok.reading_surface or tok.surface, sentence_particles=True)
        if rom:
            romaji_parts.append(rom)
    return ''.join(furi_parts), ''.join(kana_parts), ' '.join(romaji_parts)


def estimate_sentence_metrics(
    tokens: Sequence[TokenInfo],
    *,
    known_lemmas: set[str] | frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Compute JLPT estimate, unknown word count, i+1 flag, and difficulty prior [0.1, 0.95]."""
    content_tokens = [t for t in tokens if t.is_content_word]
    jlpt_vals = [t.jlpt_level for t in content_tokens if t.jlpt_level is not None]
    jlpt_estimate = min(jlpt_vals) if jlpt_vals else 4

    unique_content_lemmas = list(dict.fromkeys(t.lemma for t in content_tokens))
    unknown_lemmas = [lm for lm in unique_content_lemmas if lm not in known_lemmas]
    unknown_count = len(unknown_lemmas)
    is_i_plus_1 = unknown_count == 1 and len(unique_content_lemmas) >= 2

    avg_tok_diff = (
        sum(t.difficulty_prior for t in content_tokens) / len(content_tokens)
        if content_tokens
        else 0.35
    )
    len_penalty = min(0.25, len(tokens) * 0.018)
    kanji_count = sum(len(t.kanji_chars) for t in tokens)
    kanji_penalty = min(0.18, kanji_count * 0.02)
    diff_prior = round(max(0.10, min(0.95, 0.55 * avg_tok_diff + len_penalty + kanji_penalty)), 4)

    return {
        'jlpt_level': jlpt_estimate,
        'content_word_count': len(unique_content_lemmas),
        'unknown_words_count': unknown_count,
        'unknown_lemmas': unknown_lemmas,
        'is_i_plus_1': is_i_plus_1,
        'difficulty_prior': diff_prior,
    }


def tokens_to_storage_dicts(tokens: Sequence[TokenInfo]) -> list[dict[str, Any]]:
    """Serialize TokenInfo sequence into dicts accepted by JpLearningStore."""
    return [
        {
            'surface': t.surface,
            'lemma': t.lemma,
            'reading': t.reading,
            'reading_surface': t.reading_surface,
            'romaji': t.romaji,
            'pos': t.pos,
            'meaning_pt': t.meaning_pt,
            'meaning_en': t.meaning_en,
            'jlpt_level': t.jlpt_level,
            'freq_rank': t.freq_rank,
            'kanji_chars': t.kanji_chars,
            'difficulty_prior': t.difficulty_prior,
        }
        for t in tokens
        if t.is_content_word
    ]
