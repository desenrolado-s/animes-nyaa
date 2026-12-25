"""Japanese script normalization, Romaji conversion, Furigana markup, and fuzzy matching."""
from __future__ import annotations

import difflib
import random
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from html import escape

# Katakana digraphs (yoon + foreign loanword sounds)
_DIGRAPHS: dict[str, str] = {
    'キャ': 'kya', 'キュ': 'kyu', 'キョ': 'kyo',
    'シャ': 'sha', 'シュ': 'shu', 'シェ': 'she', 'ショ': 'sho',
    'チャ': 'cha', 'チュ': 'chu', 'チェ': 'che', 'チョ': 'cho',
    'ニャ': 'nya', 'ニュ': 'nyu', 'ニェ': 'nye', 'ニョ': 'nyo',
    'ヒャ': 'hya', 'ヒュ': 'hyu', 'ヒョ': 'hyo',
    'ミャ': 'mya', 'ミュ': 'myu', 'ミョ': 'myo',
    'リャ': 'rya', 'リュ': 'ryu', 'リョ': 'ryo',
    'ギャ': 'gya', 'ギュ': 'gyu', 'ギョ': 'gyo',
    'ジャ': 'ja', 'ジュ': 'ju', 'ジェ': 'je', 'ジョ': 'jo',
    'ヂャ': 'ja', 'ヂュ': 'ju', 'ヂョ': 'jo',
    'ビャ': 'bya', 'ビュ': 'byu', 'ビョ': 'byo',
    'ピャ': 'pya', 'ピュ': 'pyu', 'ピョ': 'pyo',
    'ファ': 'fa', 'フィ': 'fi', 'フェ': 'fe', 'フォ': 'fo', 'フュ': 'fyu',
    'ティ': 'ti', 'トゥ': 'tu', 'テュ': 'tyu',
    'ディ': 'di', 'ドゥ': 'du', 'デュ': 'dyu',
    'ウィ': 'wi', 'ウェ': 'we', 'ウォ': 'wo',
    'ヴァ': 'va', 'ヴィ': 'vi', 'ヴェ': 've', 'ヴォ': 'vo', 'ヴュ': 'vyu',
    'ツァ': 'tsa', 'ツィ': 'tsi', 'ツェ': 'tse', 'ツォ': 'tso',
    'クァ': 'kwa', 'クィ': 'kwi', 'クェ': 'kwe', 'クォ': 'kwo',
    'グァ': 'gwa', 'スィ': 'si', 'ズィ': 'zi', 'イェ': 'ye',
}

_MONOGRAPHS: dict[str, str] = {
    'ア': 'a', 'イ': 'i', 'ウ': 'u', 'エ': 'e', 'オ': 'o',
    'カ': 'ka', 'キ': 'ki', 'ク': 'ku', 'ケ': 'ke', 'コ': 'ko',
    'サ': 'sa', 'シ': 'shi', 'ス': 'su', 'セ': 'se', 'ソ': 'so',
    'タ': 'ta', 'チ': 'chi', 'ツ': 'tsu', 'テ': 'te', 'ト': 'to',
    'ナ': 'na', 'ニ': 'ni', 'ヌ': 'nu', 'ネ': 'ne', 'ノ': 'no',
    'ハ': 'ha', 'ヒ': 'hi', 'フ': 'fu', 'ヘ': 'he', 'ホ': 'ho',
    'マ': 'ma', 'ミ': 'mi', 'ム': 'mu', 'メ': 'me', 'モ': 'mo',
    'ヤ': 'ya', 'ユ': 'yu', 'ヨ': 'yo',
    'ラ': 'ra', 'リ': 'ri', 'ル': 'ru', 'レ': 're', 'ロ': 'ro',
    'ワ': 'wa', 'ヰ': 'wi', 'ヱ': 'we', 'ヲ': 'wo', 'ン': 'n',
    'ガ': 'ga', 'ギ': 'gi', 'グ': 'gu', 'ゲ': 'ge', 'ゴ': 'go',
    'ザ': 'za', 'ジ': 'ji', 'ズ': 'zu', 'ゼ': 'ze', 'ゾ': 'zo',
    'ダ': 'da', 'ヂ': 'ji', 'ヅ': 'zu', 'デ': 'de', 'ド': 'do',
    'バ': 'ba', 'ビ': 'bi', 'ブ': 'bu', 'ベ': 'be', 'ボ': 'bo',
    'パ': 'pa', 'ピ': 'pi', 'プ': 'pu', 'ペ': 'pe', 'ポ': 'po',
    'ヴ': 'vu',
    'ァ': 'a', 'ィ': 'i', 'ゥ': 'u', 'ェ': 'e', 'ォ': 'o',
    'ャ': 'ya', 'ュ': 'yu', 'ョ': 'yo', 'ヮ': 'wa',
}

_VOWELS = frozenset('aeiou')
_DOUBLE_VOWEL_RE = re.compile(r'([aeiou])\1+')
_LABIAL_N_RE = re.compile(r'n([bpm])')
_FURIGANA_BRACKET_RE = re.compile(r'([\u4e00-\u9fff々ヶ]+)\[([^\[\]]+)\]')
_PAREN_NOTE_RE = re.compile(r'\([^)]*\)|（[^）]*）')
_SPLIT_ALT_RE = re.compile(r'[;/|、，,]+')


class GuessResult(Enum):
    EXACT = 'exact'
    CLOSE = 'close'
    WRONG = 'wrong'


@dataclass(frozen=True)
class AnswerMatch:
    display_name: str
    kind: str  # 'kana' | 'kanji' | 'romaji' | 'pt' | 'en'
    language_label: str
    is_alt: bool


def contains_kanji(text: str) -> bool:
    return any(0x4E00 <= ord(ch) <= 0x9FFF or ch == '々' for ch in text)


def contains_japanese(text: str) -> bool:
    for ch in text:
        code = ord(ch)
        if (
            0x3040 <= code <= 0x309F
            or 0x30A0 <= code <= 0x30FF
            or 0x4E00 <= code <= 0x9FFF
            or ch in '々ー'
        ):
            return True
    return False


def extract_kanji_chars(text: str) -> str:
    seen: list[str] = []
    for ch in text:
        if 0x4E00 <= ord(ch) <= 0x9FFF and ch not in seen:
            seen.append(ch)
    return ''.join(seen)


def hiragana_to_katakana(text: str) -> str:
    """Convert Hiragana characters to Katakana, preserving other characters."""
    chars: list[str] = []
    for ch in text:
        code = ord(ch)
        if 0x3041 <= code <= 0x3096:
            chars.append(chr(code + 0x60))
        else:
            chars.append(ch)
    return ''.join(chars)


def katakana_to_hiragana(text: str) -> str:
    """Convert Katakana characters to Hiragana, preserving long vowel mark and non-kana."""
    chars: list[str] = []
    for ch in text:
        code = ord(ch)
        if 0x30A1 <= code <= 0x30F6:
            chars.append(chr(code - 0x60))
        else:
            chars.append(ch)
    return ''.join(chars)


def _peek_kana_romaji(text: str, index: int) -> str | None:
    if index >= len(text):
        return None
    pair = text[index:index + 2]
    if pair in _DIGRAPHS:
        return _DIGRAPHS[pair]
    return _MONOGRAPHS.get(text[index])


def kana_to_hepburn(text: str, *, sentence_particles: bool = False) -> str:
    """Convert Hiragana/Katakana text to spaced/clean Hepburn Romaji."""
    normalized = unicodedata.normalize('NFKC', text or '')
    if sentence_particles:
        normalized = re.sub(r'(?<=[^\s])は(?=[\s、。！？]|$)', 'ワ', normalized)
        normalized = re.sub(r'(?<=[^\s])へ(?=[\s、。！？]|$)', 'エ', normalized)
    normalized = hiragana_to_katakana(normalized)

    out: list[str] = []
    i = 0
    n = len(normalized)
    while i < n:
        ch = normalized[i]
        if ch == 'ッ':
            next_r = _peek_kana_romaji(normalized, i + 1)
            if next_r:
                if next_r.startswith('ch'):
                    out.append('t')
                elif next_r[0] not in _VOWELS:
                    out.append(next_r[0])
            i += 1
            continue
        if ch == 'ー':
            if out:
                for c in reversed(out[-1]):
                    if c in _VOWELS:
                        out.append(c)
                        break
            i += 1
            continue
        if i + 1 < n and normalized[i:i + 2] in _DIGRAPHS:
            out.append(_DIGRAPHS[normalized[i:i + 2]])
            i += 2
            continue
        if ch in _MONOGRAPHS:
            out.append(_MONOGRAPHS[ch])
            i += 1
            continue
        if ch.isascii() and ch.isalnum():
            out.append(ch.lower())
        elif ch in (' ', '\t', '　') and out and out[-1] != ' ':
            out.append(' ')
        i += 1
    return ''.join(out).strip()


def kana_to_romaji_variants(text: str, *, sentence_particles: bool = False) -> set[str]:
    """Generate common Hepburn & learner-friendly Romaji variants for kana input."""
    base = kana_to_hepburn(text, sentence_particles=sentence_particles).replace(' ', '')
    if not base:
        return set()

    variants: set[str] = {base}
    # Long vowel simplifications and common spelling alternatives
    for current in list(variants):
        collapsed = _DOUBLE_VOWEL_RE.sub(r'\1', current)
        variants.add(collapsed)
        for cur in (current, collapsed):
            if 'ou' in cur:
                variants.add(cur.replace('ou', 'o'))
            if 'ei' in cur:
                variants.add(cur.replace('ei', 'e'))
            if 'wo' in cur:
                variants.add(cur.replace('wo', 'o'))

    # Consonant romanization variants (Hepburn vs Kunrei/IME)
    replacements = (
        ('tch', 'cch'),
        ('shi', 'si'),
        ('chi', 'ti'),
        ('tsu', 'tu'),
        ('fu', 'hu'),
        ('ji', 'zi'),
        ('sha', 'sya'),
        ('shu', 'syu'),
        ('sho', 'syo'),
        ('cha', 'tya'),
        ('chu', 'tyu'),
        ('cho', 'tyo'),
        ('ja', 'zya'),
        ('ju', 'zyu'),
        ('jo', 'zyo'),
    )
    for src, dst in replacements:
        for current in list(variants):
            if src in current:
                variants.add(current.replace(src, dst))

    for current in list(variants):
        if _LABIAL_N_RE.search(current):
            variants.add(_LABIAL_N_RE.sub(r'm\1', current))

    variants.discard('')
    return variants


def strip_furigana(marked_text: str) -> str:
    """Convert `漢字[かんじ]` markup into plain Kanji text `漢字`."""
    return _FURIGANA_BRACKET_RE.sub(r'\1', marked_text or '')


def furigana_to_kana(marked_text: str) -> str:
    """Convert `漢字[かんじ]` markup into pure reading text `かんじ`."""
    return _FURIGANA_BRACKET_RE.sub(r'\2', marked_text or '')


def furigana_to_pango(marked_text: str) -> str:
    """Format `漢字[かんじ]` as readable GTK Pango markup with inline furigana."""
    raw = marked_text or ''
    parts: list[str] = []
    cursor = 0
    for match in _FURIGANA_BRACKET_RE.finditer(raw):
        if match.start() > cursor:
            parts.append(escape(raw[cursor:match.start()]))
        kanji = escape(match.group(1))
        reading = escape(match.group(2))
        parts.append(f'{kanji}<span size="small" alpha="72%">({reading})</span>')
        cursor = match.end()
    if cursor < len(raw):
        parts.append(escape(raw[cursor:]))
    return ''.join(parts)


def _strip_latin_diacritics(text: str) -> str:
    result: list[str] = []
    for ch in text:
        if 'LATIN' in unicodedata.name(ch, ''):
            for sub in unicodedata.normalize('NFKD', ch):
                if unicodedata.category(sub) != 'Mn':
                    result.append(sub)
        else:
            result.append(ch)
    return ''.join(result)


def normalize_answer(text: str) -> str:
    """Normalize Japanese (Kanji/Kana) or Latin (Romaji/PT/EN) text for comparison."""
    if not text:
        return ''
    cleaned = unicodedata.normalize('NFKC', text.strip()).casefold()
    cleaned = hiragana_to_katakana(cleaned)
    cleaned = _strip_latin_diacritics(cleaned)
    return ''.join(ch for ch in cleaned if unicodedata.category(ch)[0] in {'L', 'N'})


def _is_ascii_latin(text: str) -> bool:
    return bool(text) and all(ch.isascii() and ch.isalnum() for ch in text)


def _levenshtein_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ch_a in enumerate(a, start=1):
        curr = [i]
        for j, ch_b in enumerate(b, start=1):
            cost = 0 if ch_a == ch_b else 1
            curr.append(min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def _is_close_match(normalized: str, accepted_answers: Mapping[str, AnswerMatch]) -> bool:
    if len(normalized) < 3:
        return False
    guess_is_latin = _is_ascii_latin(normalized)
    for answer in accepted_answers:
        if len(answer) < 3:
            continue
        if _is_ascii_latin(answer) != guess_is_latin:
            continue
        if abs(len(normalized) - len(answer)) > 4:
            continue
        ratio = difflib.SequenceMatcher(None, normalized, answer).ratio()
        dist = _levenshtein_distance(normalized, answer)
        if ratio >= 0.80 or (len(answer) >= 5 and dist <= 1) or (len(answer) >= 9 and dist <= 2):
            return True
    return False


def _split_meaning_glosses(text: str) -> list[str]:
    if not text:
        return []
    candidates: list[str] = []
    full_no_parens = _PAREN_NOTE_RE.sub('', text).strip()
    for base in (text.strip(), full_no_parens):
        if base:
            candidates.append(base)
        for piece in _SPLIT_ALT_RE.split(base):
            cleaned = piece.strip()
            if len(cleaned) >= 2:
                candidates.append(cleaned)
    return list(dict.fromkeys(candidates))


def build_accepted_answers_map(
    *,
    ja_text: str = '',
    reading_kana: str = '',
    romaji: str = '',
    translation_pt: str = '',
    translation_en: str = '',
    extra_answers: Sequence[str] = (),
    is_sentence: bool = False,
) -> dict[str, AnswerMatch]:
    """Build normalized answer lookup map accepting kana, kanji, romaji, and translations."""
    answers: dict[str, AnswerMatch] = {}

    def _register(raw: str, display: str, kind: str, label: str, *, is_alt: bool) -> None:
        norm = normalize_answer(raw)
        if not norm:
            return
        answers.setdefault(
            norm,
            AnswerMatch(
                display_name=display or raw,
                kind=kind,
                language_label=label,
                is_alt=is_alt,
            ),
        )

    if reading_kana:
        _register(reading_kana, reading_kana, 'kana', 'Kana', is_alt=False)
        for variant in sorted(kana_to_romaji_variants(reading_kana, sentence_particles=is_sentence)):
            _register(variant, variant, 'romaji', 'Romaji', is_alt=True)

    if ja_text:
        _register(ja_text, ja_text, 'kanji', 'Japonês', is_alt=bool(reading_kana))
        if not reading_kana and not contains_kanji(ja_text):
            for variant in sorted(kana_to_romaji_variants(ja_text, sentence_particles=is_sentence)):
                _register(variant, variant, 'romaji', 'Romaji', is_alt=True)

    if romaji:
        _register(romaji, romaji, 'romaji', 'Romaji', is_alt=True)

    for gloss in _split_meaning_glosses(translation_pt):
        _register(gloss, gloss, 'pt', 'Português', is_alt=False)

    for gloss in _split_meaning_glosses(translation_en):
        _register(gloss, gloss, 'en', 'Inglês', is_alt=True)

    for extra in extra_answers:
        _register(str(extra), str(extra), 'alt', 'Alternativa', is_alt=True)

    return answers


def match_jp_guess(
    raw_guess: str,
    answer_map: Mapping[str, AnswerMatch],
) -> tuple[GuessResult, AnswerMatch | None]:
    """Evaluate a learner's answer against accepted Japanese, Romaji, and gloss matches."""
    stripped = (raw_guess or '').strip()
    if not stripped:
        return GuessResult.WRONG, None
    normalized = normalize_answer(stripped)
    if not normalized:
        return GuessResult.WRONG, None
    if normalized in answer_map:
        return GuessResult.EXACT, answer_map[normalized]
    if _is_close_match(normalized, answer_map):
        return GuessResult.CLOSE, None
    return GuessResult.WRONG, None


def jumble_jp_segments(
    segments: Sequence[str],
    *,
    rng: random.Random | None = None,
) -> list[str]:
    """Shuffle Japanese sentence words or kana syllables, ensuring non-identical order when possible."""
    clean = [str(seg).strip() for seg in segments if str(seg).strip()]
    if len(clean) <= 1:
        return clean
    chooser = rng or random.Random()
    if len(set(clean)) <= 1:
        return clean
    for _ in range(20):
        candidate = list(clean)
        chooser.shuffle(candidate)
        if candidate != clean:
            return candidate
    return [clean[-1], *clean[:-1]]
