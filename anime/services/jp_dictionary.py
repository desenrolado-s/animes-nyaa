"""Pure-Python Japanese deinflector, core anime lexicon, and optional JMdict SQLite loader."""
from __future__ import annotations

import gzip
import sqlite3
import threading
import xml.etree.ElementTree as ET
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from ..storage import settings

# Default mirror for optional compact JMdict/KANJIDIC SQLite pack (user-initiated download)
OPTIONAL_JMDICT_PACK_URL = (
    'https://github.com/desenrolado-s/animes-nyaa/releases/latest/download/jmdict_pt_en.sqlite.gz'
)
EDRDG_JMDICT_URLS = (
    'https://www.edrdg.org/pub/Nihongo/JMdict_e.gz',
    'http://ftp.edrdg.org/pub/Nihongo/JMdict_e.gz',
)


@dataclass(frozen=True)
class DictEntry:
    lemma: str
    reading: str
    pos: str
    meaning_pt: str
    meaning_en: str
    jlpt_level: int | None
    freq_rank: int | None


@dataclass(frozen=True)
class DeinflectCandidate:
    lemma: str
    reasons: tuple[str, ...]
    pos_hint: str = ''


# (inflected_suffix, dictionary_suffix, pos_hint, label)
_DEINFLECT_RULES: tuple[tuple[str, str, str, str], ...] = (
    # Copula & polite endings
    ('でした', 'だ', 'copula', 'passado polido'),
    ('じゃない', 'だ', 'copula', 'negativo casual'),
    ('ではない', 'だ', 'copula', 'negativo formal'),
    ('だった', 'だ', 'copula', 'passado'),
    ('です', 'だ', 'copula', 'polido'),
    # Polite verb endings (-masu)
    ('ませんでした', 'る', 'verb', 'neg. passado polido'),
    ('ません', 'る', 'verb', 'neg. polido'),
    ('ました', 'る', 'verb', 'passado polido'),
    ('ましょう', 'る', 'verb', 'volitivo polido'),
    ('ます', 'る', 'verb', 'polido'),
    ('ました', 'う', 'verb', 'passado polido'),
    ('ます', 'う', 'verb', 'polido'),
    # Compound casual contractions
    ('てしまった', 'て', 'verb', 'acabou fazendo'),
    ('しまった', 'る', 'verb', 'acabou fazendo'),
    ('ちゃう', 'て', 'verb', 'contração -てしまう'),
    ('ちゃった', 'て', 'verb', 'passado -てしまう'),
    ('じゃう', 'で', 'verb', 'contração -でしまう'),
    ('じゃった', 'で', 'verb', 'passado -でしまう'),
    ('ている', 'て', 'verb', 'progressivo/estado'),
    ('ていた', 'て', 'verb', 'passado contínuo'),
    ('てる', 'て', 'verb', 'contração -ている'),
    ('てた', 'て', 'verb', 'passado -ている'),
    ('でいる', 'で', 'verb', 'progressivo/estado'),
    ('でる', 'で', 'verb', 'contração -でいる'),
    ('てみる', 'て', 'verb', 'tentar fazer'),
    ('ておく', 'て', 'verb', 'fazer antes'),
    ('とく', 'て', 'verb', 'contração -ておく'),
    ('てくる', 'て', 'verb', 'vir/passar a'),
    ('ていく', 'て', 'verb', 'ir/continuar'),
    ('なきゃ', 'ない', 'verb', 'obrigação casual'),
    ('なくちゃ', 'ない', 'verb', 'obrigação casual'),
    ('なければ', 'ない', 'verb', 'condicional obrigação'),
    # Ichidan (-ru) & common stems
    ('られなかった', 'る', 'verb', 'potencial/passivo neg. pas.'),
    ('られない', 'る', 'verb', 'potencial/passivo neg.'),
    ('られる', 'る', 'verb', 'potencial/passivo'),
    ('させた', 'る', 'verb', 'causativo passado'),
    ('させる', 'る', 'verb', 'causativo'),
    ('なかった', 'る', 'verb', 'negativo passado'),
    ('ない', 'る', 'verb', 'negativo'),
    ('たい', 'る', 'verb', 'desejo'),
    ('たかった', 'る', 'verb', 'desejo passado'),
    ('たら', 'る', 'verb', 'condicional'),
    ('れば', 'る', 'verb', 'condicional'),
    ('よう', 'る', 'verb', 'volitivo'),
    ('て', 'る', 'verb', 'forma -te'),
    ('た', 'る', 'verb', 'passado'),
    # Godan endings mapped back from te/ta/nai/masu stems
    ('った', 'う', 'verb', 'passado'),
    ('って', 'う', 'verb', 'forma -te'),
    ('った', 'つ', 'verb', 'passado'),
    ('って', 'つ', 'verb', 'forma -te'),
    ('った', 'る', 'verb', 'passado'),
    ('って', 'る', 'verb', 'forma -te'),
    ('いた', 'く', 'verb', 'passado'),
    ('いて', 'く', 'verb', 'forma -te'),
    ('いだ', 'ぐ', 'verb', 'passado'),
    ('いで', 'ぐ', 'verb', 'forma -te'),
    ('した', 'す', 'verb', 'passado'),
    ('して', 'す', 'verb', 'forma -te'),
    ('んだ', 'む', 'verb', 'passado'),
    ('んで', 'む', 'verb', 'forma -te'),
    ('んだ', 'ぶ', 'verb', 'passado'),
    ('んで', 'ぶ', 'verb', 'forma -te'),
    ('んだ', 'ぬ', 'verb', 'passado'),
    ('んで', 'ぬ', 'verb', 'forma -te'),
    # Godan -nai / -imasu stem restorations
    ('わない', 'う', 'verb', 'negativo'),
    ('かない', 'く', 'verb', 'negativo'),
    ('がない', 'ぐ', 'verb', 'negativo'),
    ('さない', 'す', 'verb', 'negativo'),
    ('たない', 'つ', 'verb', 'negativo'),
    ('なない', 'ぬ', 'verb', 'negativo'),
    ('ばない', 'ぶ', 'verb', 'negativo'),
    ('まない', 'む', 'verb', 'negativo'),
    ('らない', 'る', 'verb', 'negativo'),
    ('います', 'う', 'verb', 'polido'),
    ('きます', 'く', 'verb', 'polido'),
    ('ぎます', 'ぐ', 'verb', 'polido'),
    ('します', 'す', 'verb', 'polido'),
    ('ちます', 'つ', 'verb', 'polido'),
    ('びます', 'ぶ', 'verb', 'polido'),
    ('みます', 'む', 'verb', 'polido'),
    ('ります', 'る', 'verb', 'polido'),
    ('いたい', 'く', 'verb', 'desejo'),
    ('したい', 'す', 'verb', 'desejo'),
    ('みたい', 'む', 'verb', 'desejo'),
    ('りたい', 'る', 'verb', 'desejo'),
    # Irregular suru / kuru
    ('しなかった', 'する', 'verb', 'neg. passado'),
    ('しない', 'する', 'verb', 'negativo'),
    ('します', 'する', 'verb', 'polido'),
    ('した', 'する', 'verb', 'passado'),
    ('して', 'する', 'verb', 'forma -te'),
    ('できる', 'する', 'verb', 'potencial'),
    ('きない', 'くる', 'verb', 'negativo'),
    ('こない', 'くる', 'verb', 'negativo'),
    ('きます', 'くる', 'verb', 'polido'),
    ('きた', 'くる', 'verb', 'passado'),
    ('きて', 'くる', 'verb', 'forma -te'),
    ('来ない', '来る', 'verb', 'negativo'),
    ('来た', '来る', 'verb', 'passado'),
    ('来て', '来る', 'verb', 'forma -te'),
    # i-adjectives
    ('くなかった', 'い', 'adj-i', 'negativo passado'),
    ('くない', 'い', 'adj-i', 'negativo'),
    ('かった', 'い', 'adj-i', 'passado'),
    ('くて', 'い', 'adj-i', 'forma -te'),
    ('すぎる', 'い', 'adj-i', 'em excesso'),
    ('そう', 'い', 'adj-i', 'parece'),
    ('さ', 'い', 'adj-i', 'substantivação'),
)

# Compact embedded anime/JLPT N5-N4 core lexicon (lemma, reading, pos, pt, en, jlpt, freq)
_CORE_LEXICON_ROWS: tuple[tuple[str, str, str, str, str, int, int], ...] = (
    # Particles & grammar markers
    ('は', 'は', 'particle', 'marcador de tópico', 'topic marker', 5, 1),
    ('が', 'が', 'particle', 'marcador de sujeito; mas', 'subject marker; but', 5, 2),
    ('を', 'を', 'particle', 'marcador de objeto direto', 'direct object marker', 5, 3),
    ('に', 'に', 'particle', 'para; em; a (destino/tempo)', 'to; in; at', 5, 4),
    ('で', 'で', 'particle', 'em (local de ação); com; por', 'at; by; with', 5, 5),
    ('へ', 'へ', 'particle', 'em direção a', 'toward; to', 5, 12),
    ('と', 'と', 'particle', 'e; com; citação', 'and; with; quote', 5, 6),
    ('の', 'の', 'particle', 'de (posse); nominalizador', 'of; possessive', 5, 7),
    ('も', 'も', 'particle', 'também; nem', 'also; too', 5, 8),
    ('から', 'から', 'particle', 'de; desde; porque', 'from; because', 5, 9),
    ('まで', 'まで', 'particle', 'até', 'until; up to', 5, 15),
    ('よ', 'よ', 'particle', 'ênfase (sabe / viu)', 'emphasis particle', 5, 18),
    ('ね', 'ね', 'particle', 'né; não é?', 'right?; isn’t it?', 5, 19),
    ('か', 'か', 'particle', 'pergunta; ou', 'question marker; or', 5, 10),
    ('けど', 'けど', 'conj', 'mas; porém', 'but; although', 5, 22),
    ('のに', 'のに', 'particle', 'apesar de; mesmo que', 'even though; despite', 4, 45),
    ('だけ', 'だけ', 'particle', 'apenas; só', 'only; just', 5, 34),
    ('なら', 'なら', 'particle', 'se; caso', 'if; in that case', 4, 48),
    ('だ', 'だ', 'copula', 'ser; é (casual)', 'to be (plain)', 5, 11),
    ('です', 'です', 'copula', 'ser; é (polido)', 'to be (polite)', 5, 13),
    # Pronouns & demonstratives
    ('私', 'わたし', 'pron', 'eu', 'I; me', 5, 20),
    ('僕', 'ぼく', 'pron', 'eu (masculino casual)', 'I; me (male casual)', 5, 42),
    ('俺', 'おれ', 'pron', 'eu (informal)', 'I; me (rough)', 4, 38),
    ('君', 'きみ', 'pron', 'você', 'you', 5, 44),
    ('あなた', 'あなた', 'pron', 'você', 'you', 5, 49),
    ('お前', 'おまえ', 'pron', 'você (informal)', 'you (informal)', 3, 75),
    ('彼', 'かれ', 'pron', 'ele', 'he; boyfriend', 5, 65),
    ('彼女', 'かのじょ', 'pron', 'ela; namorada', 'she; girlfriend', 5, 68),
    ('みんな', 'みんな', 'pron', 'todos; todo mundo', 'everyone', 5, 46),
    ('これ', 'これ', 'pron', 'isto', 'this', 5, 24),
    ('それ', 'それ', 'pron', 'isso', 'that', 5, 25),
    ('あれ', 'あれ', 'pron', 'aquilo', 'that over there', 5, 28),
    ('ここ', 'ここ', 'pron', 'aqui', 'here', 5, 29),
    ('そこ', 'そこ', 'pron', 'aí', 'there', 5, 31),
    ('何', 'なに', 'pron', 'o quê; qual', 'what', 5, 21),
    ('誰', 'だれ', 'pron', 'quem', 'who', 5, 35),
    ('どこ', 'どこ', 'pron', 'onde', 'where', 5, 36),
    ('いつ', 'いつ', 'pron', 'quando', 'when', 5, 40),
    ('なぜ', 'なぜ', 'adv', 'por quê', 'why', 4, 58),
    ('どう', 'どう', 'adv', 'como', 'how', 5, 33),
    # High-frequency verbs
    ('する', 'する', 'verb', 'fazer', 'to do', 5, 14),
    ('いる', 'いる', 'verb', 'existir; estar (ser vivo)', 'to exist; to be (animate)', 5, 16),
    ('ある', 'ある', 'verb', 'haver; ter; existir', 'to exist; to have', 5, 17),
    ('なる', 'なる', 'verb', 'tornar-se; virar', 'to become', 5, 26),
    ('行く', 'いく', 'verb', 'ir', 'to go', 5, 27),
    ('来る', 'くる', 'verb', 'vir', 'to come', 5, 30),
    ('見る', 'みる', 'verb', 'ver; assistir', 'to see; to watch', 5, 32),
    ('言う', 'いう', 'verb', 'dizer; falar', 'to say', 5, 23),
    ('思う', 'おもう', 'verb', 'pensar; achar', 'to think', 5, 37),
    ('知る', 'しる', 'verb', 'saber; conhecer', 'to know', 5, 39),
    ('聞く', 'きく', 'verb', 'ouvir; perguntar', 'to hear; to ask', 5, 41),
    ('食べる', 'たべる', 'verb', 'comer', 'to eat', 5, 52),
    ('飲む', 'のむ', 'verb', 'beber', 'to drink', 5, 62),
    ('話す', 'はなす', 'verb', 'conversar; falar', 'to speak; to talk', 5, 55),
    ('待つ', 'まつ', 'verb', 'esperar', 'to wait', 5, 60),
    ('持つ', 'もつ', 'verb', 'segurar; ter', 'to hold; to have', 5, 57),
    ('分かる', 'わかる', 'verb', 'entender; compreender', 'to understand', 5, 43),
    ('できる', 'できる', 'verb', 'poder; conseguir; saber fazer', 'to be able to', 5, 47),
    ('使う', 'つかう', 'verb', 'usar', 'to use', 5, 64),
    ('作る', 'つくる', 'verb', 'fazer; criar; construir', 'to make; to create', 5, 66),
    ('帰る', 'かえる', 'verb', 'voltar para casa', 'to return home', 5, 56),
    ('走る', 'はしる', 'verb', 'correr', 'to run', 5, 82),
    ('歩く', 'あるく', 'verb', 'andar; caminhar', 'to walk', 5, 85),
    ('死ぬ', 'しぬ', 'verb', 'morrer', 'to die', 5, 92),
    ('生きる', 'いきる', 'verb', 'viver', 'to live', 4, 88),
    ('守る', 'まもる', 'verb', 'proteger; defender', 'to protect', 4, 72),
    ('信じる', 'しんじる', 'verb', 'acreditar; confiar', 'to believe', 4, 76),
    ('忘れる', 'わすれる', 'verb', 'esquecer', 'to forget', 4, 78),
    ('覚える', 'おぼえる', 'verb', 'lembrar; memorizar', 'to remember', 5, 79),
    ('助ける', 'たすける', 'verb', 'ajudar; salvar', 'to help; to save', 4, 80),
    ('戦う', 'たたかう', 'verb', 'lutar; batalhar', 'to fight', 3, 95),
    ('勝つ', 'かつ', 'verb', 'vencer; ganhar', 'to win', 4, 84),
    ('負ける', 'まける', 'verb', 'perder; ser derrotado', 'to lose', 4, 86),
    ('逃げる', 'にげる', 'verb', 'fugir; escapar', 'to run away', 4, 90),
    ('笑う', 'わらう', 'verb', 'rir; sorrir', 'to laugh; to smile', 4, 91),
    ('泣く', 'なく', 'verb', 'chorar', 'to cry', 4, 93),
    ('諦める', 'あきらめる', 'verb', 'desistir', 'to give up', 3, 110),
    ('決める', 'きめる', 'verb', 'decidir', 'to decide', 4, 94),
    ('探す', 'さがす', 'verb', 'procurar', 'to search', 4, 96),
    ('見つける', 'みつける', 'verb', 'encontrar; descobrir', 'to find', 4, 97),
    ('始める', 'はじめる', 'verb', 'começar', 'to begin', 4, 98),
    ('終わる', 'おわる', 'verb', 'terminar; acabar', 'to end', 5, 99),
    ('頼む', 'たのむ', 'verb', 'pedir; implorar; confiar', 'to request; to ask', 4, 102),
    # Adjectives & adverbs
    ('いい', 'いい', 'adj-i', 'bom; legal', 'good', 5, 21),
    ('良い', 'よい', 'adj-i', 'bom', 'good', 5, 50),
    ('悪い', 'わるい', 'adj-i', 'ruim; mau', 'bad', 5, 70),
    ('大きい', 'おおきい', 'adj-i', 'grande', 'big', 5, 61),
    ('小さい', 'ちいさい', 'adj-i', 'pequeno', 'small', 5, 63),
    ('強い', 'つよい', 'adj-i', 'forte', 'strong', 5, 71),
    ('弱い', 'よわい', 'adj-i', 'fraco', 'weak', 5, 105),
    ('楽しい', 'たのしい', 'adj-i', 'divertido', 'fun; enjoyable', 5, 74),
    ('嬉しい', 'うれしい', 'adj-i', 'feliz; contente', 'happy; glad', 4, 83),
    ('悲しい', 'かなしい', 'adj-i', 'triste', 'sad', 4, 108),
    ('怖い', 'こわい', 'adj-i', 'assustador; com medo', 'scary', 4, 106),
    ('大丈夫', 'だいじょうぶ', 'adj-na', 'tudo bem; seguro', 'all right; okay', 5, 53),
    ('本当', 'ほんとう', 'noun', 'verdade; de verdade', 'truth; really', 5, 51),
    ('好き', 'すき', 'adj-na', 'gostar; querido', 'like; fond of', 5, 54),
    ('嫌い', 'きらい', 'adj-na', 'odiar; não gostar', 'dislike; hate', 5, 89),
    ('絶対', 'ぜったい', 'adv', 'absolutamente; com certeza', 'absolutely; definitely', 3, 104),
    ('もう', 'もう', 'adv', 'já; mais', 'already; anymore', 5, 38),
    ('まだ', 'まだ', 'adv', 'ainda', 'still; not yet', 5, 41),
    ('今', 'いま', 'noun', 'agora', 'now', 5, 29),
    ('今日', 'きょう', 'noun', 'hoje', 'today', 5, 59),
    ('明日', 'あした', 'noun', 'amanhã', 'tomorrow', 5, 69),
    ('昨日', 'きのう', 'noun', 'ontem', 'yesterday', 5, 77),
    # Core anime nouns & expressions
    ('人', 'ひと', 'noun', 'pessoa', 'person', 5, 22),
    ('時間', 'じかん', 'noun', 'tempo; hora', 'time', 5, 58),
    ('世界', 'せかい', 'noun', 'mundo', 'world', 4, 67),
    ('夢', 'ゆめ', 'noun', 'sonho', 'dream', 4, 87),
    ('心', 'こころ', 'noun', 'coração; mente', 'heart; mind', 4, 81),
    ('力', 'ちから', 'noun', 'força; poder', 'power; strength', 4, 73),
    ('仲間', 'なかま', 'noun', 'companheiro; aliado', 'companion; comrade', 3, 112),
    ('友達', 'ともだち', 'noun', 'amigo', 'friend', 5, 64),
    ('名前', 'なまえ', 'noun', 'nome', 'name', 5, 60),
    ('言葉', 'ことば', 'noun', 'palavra; idioma', 'word; language', 5, 79),
    ('約束', 'やくそく', 'noun', 'promessa', 'promise', 4, 115),
    ('覚悟', 'かくご', 'noun', 'determinação; preparo', 'resolve; readiness', 2, 130),
    ('秘密', 'ひみつ', 'noun', 'segredo', 'secret', 3, 128),
    ('理由', 'りゆう', 'noun', 'motivo; razão', 'reason', 4, 100),
    ('意味', 'いみ', 'noun', 'significado; sentido', 'meaning', 4, 101),
    ('学校', 'がっこう', 'noun', 'escola', 'school', 5, 68),
    ('先生', 'せんせい', 'noun', 'professor; mestre', 'teacher', 5, 62),
    ('学生', 'がくせい', 'noun', 'estudante', 'student', 5, 74),
    ('部屋', 'へや', 'noun', 'quarto; sala', 'room', 5, 83),
    ('家', 'いえ', 'noun', 'casa', 'house; home', 5, 67),
    ('声', 'こえ', 'noun', 'voz', 'voice', 4, 86),
    ('目', 'め', 'noun', 'olho', 'eye', 5, 63),
    ('手', 'て', 'noun', 'mão', 'hand', 5, 59),
    ('ありがとう', 'ありがとう', 'expr', 'obrigado', 'thank you', 5, 45),
    ('ごめん', 'ごめん', 'expr', 'desculpa', 'sorry', 5, 48),
    ('お願い', 'おねがい', 'expr', 'por favor; pedido', 'please; favor', 4, 65),
    ('頑張る', 'がんばる', 'verb', 'esforçar-se; dar o máximo', 'to do one’s best', 4, 75),
    ('図書館', 'としょかん', 'noun', 'biblioteca', 'library', 5, 118),
)


class JpDictionary:
    """In-memory core anime lexicon + optional on-demand JMdict SQLite lookup."""

    def __init__(self, jmdict_db_path: Path | None = None) -> None:
        self._explicit_db_path = Path(jmdict_db_path) if jmdict_db_path is not None else None
        self._lock = threading.RLock()
        self._by_lemma: dict[str, list[DictEntry]] = {}
        self._by_reading: dict[str, list[DictEntry]] = {}
        self._all_keys: set[str] = set()
        self._build_core_index()

    def _build_core_index(self) -> None:
        for lemma, reading, pos, pt, en, jlpt, freq in _CORE_LEXICON_ROWS:
            entry = DictEntry(
                lemma=lemma,
                reading=reading,
                pos=pos,
                meaning_pt=pt,
                meaning_en=en,
                jlpt_level=jlpt,
                freq_rank=freq,
            )
            self._by_lemma.setdefault(lemma, []).append(entry)
            self._by_reading.setdefault(reading, []).append(entry)
            self._all_keys.add(lemma)
            self._all_keys.add(reading)

    @property
    def optional_pack_path(self) -> Path:
        if self._explicit_db_path is not None:
            return self._explicit_db_path
        return settings.learning_data_dir() / 'jmdict.db'

    def has_optional_pack(self) -> bool:
        p = self.optional_pack_path
        return p.is_file() and p.stat().st_size > 0

    def _query_optional_pack(self, term: str) -> list[DictEntry]:
        path = self.optional_pack_path
        if not path.is_file():
            return []
        try:
            with closing(sqlite3.connect(f'file:{path}?mode=ro', uri=True)) as conn:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    """
                    SELECT lemma, reading, pos, meaning_pt, meaning_en, jlpt_level, freq_rank
                    FROM entries
                    WHERE lemma = ? OR reading = ?
                    ORDER BY COALESCE(freq_rank, 999999) ASC
                    LIMIT 8
                    """,
                    (term, term),
                ).fetchall()
                return [
                    DictEntry(
                        lemma=str(r['lemma']),
                        reading=str(r['reading']),
                        pos=str(r['pos'] or ''),
                        meaning_pt=str(r['meaning_pt'] or ''),
                        meaning_en=str(r['meaning_en'] or ''),
                        jlpt_level=int(r['jlpt_level']) if r['jlpt_level'] is not None else None,
                        freq_rank=int(r['freq_rank']) if r['freq_rank'] is not None else None,
                    )
                    for r in rows
                ]
        except sqlite3.Error:
            return []

    def lookup_exact(self, term: str) -> list[DictEntry]:
        cleaned = (term or '').strip()
        if not cleaned:
            return []
        hits = list(self._by_lemma.get(cleaned) or self._by_reading.get(cleaned) or ())
        if self.has_optional_pack():
            seen = {(h.lemma, h.reading) for h in hits}
            for ext in self._query_optional_pack(cleaned):
                if (ext.lemma, ext.reading) not in seen:
                    hits.append(ext)
                    seen.add((ext.lemma, ext.reading))
        return hits

    def deinflect(self, surface: str, *, max_depth: int = 3) -> list[DeinflectCandidate]:
        """Generate candidate dictionary lemmas by iteratively stripping Japanese inflections."""
        cleaned = (surface or '').strip()
        if not cleaned:
            return []
        seen: dict[str, DeinflectCandidate] = {
            cleaned: DeinflectCandidate(lemma=cleaned, reasons=(), pos_hint='')
        }
        queue: list[DeinflectCandidate] = [seen[cleaned]]
        depth = 0
        while queue and depth < max_depth:
            next_queue: list[DeinflectCandidate] = []
            for cand in queue:
                for inf_suf, dict_suf, pos_hint, label in _DEINFLECT_RULES:
                    if len(cand.lemma) <= len(inf_suf) and cand.lemma != inf_suf:
                        continue
                    if not cand.lemma.endswith(inf_suf):
                        continue
                    stem = cand.lemma[: len(cand.lemma) - len(inf_suf)]
                    rebuilt = stem + dict_suf
                    if not rebuilt or rebuilt in seen:
                        continue
                    next_cand = DeinflectCandidate(
                        lemma=rebuilt,
                        reasons=(*cand.reasons, label),
                        pos_hint=pos_hint,
                    )
                    seen[rebuilt] = next_cand
                    next_queue.append(next_cand)
            queue = next_queue
            depth += 1
        return list(seen.values())

    def lookup_with_deinflection(self, surface: str) -> tuple[DictEntry | None, DeinflectCandidate | None]:
        """Resolve an inflected Japanese surface form to its best dictionary entry."""
        for cand in self.deinflect(surface):
            entries = self.lookup_exact(cand.lemma)
            if entries:
                if cand.pos_hint:
                    preferred = [e for e in entries if e.pos == cand.pos_hint]
                    if preferred:
                        return preferred[0], cand
                return entries[0], cand
        return None, None

    def find_prefix_matches(self, text: str, *, max_len: int = 12) -> list[tuple[int, DictEntry, DeinflectCandidate | None]]:
        """Find all dictionary or deinflectable spans starting at index 0 of `text`."""
        limit = min(len(text), max_len)
        matches: list[tuple[int, DictEntry, DeinflectCandidate | None]] = []
        for end in range(limit, 0, -1):
            sub = text[:end]
            entry, cand = self.lookup_with_deinflection(sub)
            if entry is not None:
                matches.append((end, entry, cand))
        return matches

    def has_word_candidate(self, surface: str) -> bool:
        if surface in self._all_keys:
            return True
        entry, _ = self.lookup_with_deinflection(surface)
        return entry is not None


def _map_jmdict_pos(raw_pos: str) -> str:
    lowered = (raw_pos or '').lower()
    if 'verb' in lowered:
        return 'verbo'
    if 'noun' in lowered:
        return 'substantivo'
    if 'adjective' in lowered or 'adj-' in lowered:
        return 'adjetivo'
    if 'adverb' in lowered:
        return 'advérbio'
    if 'particle' in lowered:
        return 'partícula'
    if 'pronoun' in lowered:
        return 'pronome'
    if 'expression' in lowered:
        return 'expressão'
    return (raw_pos or '')[:32]


def _parse_pri_rank(pri_tags: list[str]) -> int | None:
    best: int | None = None
    for tag in pri_tags:
        clean = (tag or '').strip().lower()
        val: int | None = None
        if clean.startswith('nf') and clean[2:].isdigit():
            val = int(clean[2:]) * 450
        elif clean in {'ichi1', 'news1'}:
            val = 800
        elif clean in {'spec1', 'gai1'}:
            val = 1500
        elif clean in {'ichi2', 'news2', 'spec2', 'gai2'}:
            val = 4500
        if val is not None and (best is None or val < best):
            best = val
    return best


def _compile_jmdict_xml_to_sqlite(
    xml_stream: Any,
    sqlite_dest: Path,
    *,
    on_progress: Callable[[float, str], None] | None = None,
) -> int:
    """Stream-parse an EDRDG JMdict XML file into a compact indexed SQLite database."""
    if on_progress is not None:
        on_progress(55.0, 'Indexando verbetes do JMdict para SQLite…')
    total_rows = 0
    batch: list[tuple[str, str, str, str, str, int | None, int | None]] = []

    with closing(sqlite3.connect(sqlite_dest)) as conn:
        conn.execute('PRAGMA journal_mode = OFF')
        conn.execute('PRAGMA synchronous = OFF')
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS entries (
                lemma TEXT NOT NULL,
                reading TEXT NOT NULL,
                pos TEXT NOT NULL DEFAULT '',
                meaning_pt TEXT NOT NULL DEFAULT '',
                meaning_en TEXT NOT NULL DEFAULT '',
                jlpt_level INTEGER,
                freq_rank INTEGER
            )
            """
        )

        for _ev, elem in ET.iterparse(xml_stream, events=('end',)):
            if elem.tag != 'entry':
                continue
            kanji_forms = [
                k.text.strip()
                for k in elem.findall('./k_ele/keb')
                if k.text and k.text.strip()
            ]
            kana_forms = [
                r.text.strip()
                for r in elem.findall('./r_ele/reb')
                if r.text and r.text.strip()
            ]
            if not kana_forms:
                elem.clear()
                continue
            pri_tags = [
                p.text.strip()
                for p in (*elem.findall('./k_ele/ke_pri'), *elem.findall('./r_ele/re_pri'))
                if p.text
            ]
            freq_rank = _parse_pri_rank(pri_tags)

            pos_raw = ''
            glosses_en: list[str] = []
            glosses_pt: list[str] = []
            for sense in elem.findall('./sense'):
                if not pos_raw:
                    pos_node = sense.find('./pos')
                    if pos_node is not None and pos_node.text:
                        pos_raw = _map_jmdict_pos(pos_node.text)
                for gloss in sense.findall('./gloss'):
                    txt = (gloss.text or '').strip()
                    if not txt:
                        continue
                    lang = (
                        gloss.attrib.get('{http://www.w3.org/XML/1998/namespace}lang')
                        or gloss.attrib.get('lang')
                        or 'eng'
                    ).lower()
                    if lang == 'por' and len(glosses_pt) < 4:
                        glosses_pt.append(txt)
                    elif lang == 'eng' and len(glosses_en) < 4:
                        glosses_en.append(txt)

            meaning_pt = '; '.join(dict.fromkeys(glosses_pt))
            meaning_en = '; '.join(dict.fromkeys(glosses_en))
            if not (meaning_pt or meaning_en):
                elem.clear()
                continue

            primary_reading = kana_forms[0]
            lemmas = kanji_forms or [primary_reading]
            for lemma in lemmas[:3]:
                batch.append((lemma, primary_reading, pos_raw, meaning_pt, meaning_en, None, freq_rank))
                total_rows += 1

            elem.clear()
            if len(batch) >= 4000:
                conn.executemany(
                    'INSERT INTO entries (lemma, reading, pos, meaning_pt, meaning_en, jlpt_level, freq_rank) '
                    'VALUES (?, ?, ?, ?, ?, ?, ?)',
                    batch,
                )
                batch.clear()
                if on_progress is not None and total_rows % 24000 == 0:
                    on_progress(min(94.0, 55.0 + total_rows / 6000.0), f'Indexando JMdict ({total_rows} formas)…')

        if batch:
            conn.executemany(
                'INSERT INTO entries (lemma, reading, pos, meaning_pt, meaning_en, jlpt_level, freq_rank) '
                'VALUES (?, ?, ?, ?, ?, ?, ?)',
                batch,
            )
        if on_progress is not None:
            on_progress(96.0, 'Criando índices de busca rápida…')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_entries_lemma ON entries (lemma)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_entries_reading ON entries (reading)')
        conn.commit()
    return total_rows


def import_jmdict_file(
    source_path: str | Path,
    *,
    dest_path: Path | None = None,
    on_progress: Callable[[float, str], None] | None = None,
) -> Path:
    """Import a local JMdict SQLite (.db), .sqlite.gz, .xml, or official EDRDG JMdict_e.gz."""
    src = Path(source_path).expanduser()
    if not src.is_file():
        raise FileNotFoundError(f'Arquivo JMdict não encontrado: {src}')
    target = dest_path or (settings.learning_data_dir() / 'jmdict.db')
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_db = target.with_suffix('.db.part')
    tmp_db.unlink(missing_ok=True)

    try:
        magic = src.read_bytes()[:16]
        if magic.startswith(b'SQLite format 3'):
            tmp_db.write_bytes(src.read_bytes())
        elif magic[:2] == b'\x1f\x8b':
            with gzip.open(src, 'rb') as gz_in:
                head = gz_in.peek(32) if hasattr(gz_in, 'peek') else gz_in.read(32)
            if head.startswith(b'SQLite format 3'):
                with gzip.open(src, 'rb') as gz_in, tmp_db.open('wb') as db_out:
                    while True:
                        blk = gz_in.read(65536)
                        if not blk:
                            break
                        db_out.write(blk)
            else:
                with gzip.open(src, 'rb') as gz_xml:
                    _compile_jmdict_xml_to_sqlite(gz_xml, tmp_db, on_progress=on_progress)
        else:
            with src.open('rb') as xml_in:
                _compile_jmdict_xml_to_sqlite(xml_in, tmp_db, on_progress=on_progress)
        tmp_db.replace(target)
        if on_progress is not None:
            on_progress(100.0, 'Dicionário JMdict pronto.')
        return target
    finally:
        tmp_db.unlink(missing_ok=True)


def _download_to_file(
    url: str,
    dest: Path,
    *,
    label: str,
    timeout: int,
    on_progress: Callable[[float, str], None] | None,
) -> None:
    req = Request(url, headers={'User-Agent': 'AnimeNyaa/1.0 (desktop app)'})
    with urlopen(req, timeout=timeout) as resp, dest.open('wb') as out:
        total = int(resp.headers.get('Content-Length') or 0)
        downloaded = 0
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            out.write(chunk)
            downloaded += len(chunk)
            if on_progress is not None and total > 0:
                on_progress(min(50.0, downloaded / total * 50.0), f'{label} ({downloaded // 1024} KB)…')


def download_optional_jmdict_pack(
    url: str = OPTIONAL_JMDICT_PACK_URL,
    *,
    dest_path: Path | None = None,
    on_progress: Callable[[float, str], None] | None = None,
    timeout: int = 90,
) -> Path:
    """Download JMdict (prebuilt pack or official EDRDG JMdict_e.gz) into local SQLite."""
    target = dest_path or (settings.learning_data_dir() / 'jmdict.db')
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_dl = target.with_suffix('.dl.part')

    urls = [url] if url != OPTIONAL_JMDICT_PACK_URL else [OPTIONAL_JMDICT_PACK_URL, *EDRDG_JMDICT_URLS]
    last_err: Exception | None = None
    try:
        for candidate_url in urls:
            tmp_dl.unlink(missing_ok=True)
            is_edrdg = 'edrdg.org' in candidate_url
            lbl = 'Baixando JMdict oficial (EDRDG)' if is_edrdg else 'Baixando pacote JMdict'
            if on_progress is not None:
                on_progress(0.0, f'{lbl}…')
            try:
                _download_to_file(
                    candidate_url,
                    tmp_dl,
                    label=lbl,
                    timeout=timeout,
                    on_progress=on_progress,
                )
                return import_jmdict_file(tmp_dl, dest_path=target, on_progress=on_progress)
            except (HTTPError, URLError, OSError, ET.ParseError) as exc:
                if isinstance(exc, HTTPError):
                    try:
                        exc.close()
                    except Exception:
                        pass
                last_err = exc
                continue
        if last_err is not None:
            raise last_err
        raise RuntimeError('Nenhuma fonte JMdict disponível.')
    finally:
        tmp_dl.unlink(missing_ok=True)


_DEFAULT_DICTIONARY: JpDictionary | None = None
_DEFAULT_DICT_LOCK = threading.Lock()


def default_dictionary() -> JpDictionary:
    global _DEFAULT_DICTIONARY
    with _DEFAULT_DICT_LOCK:
        if _DEFAULT_DICTIONARY is None:
            _DEFAULT_DICTIONARY = JpDictionary()
        return _DEFAULT_DICTIONARY
