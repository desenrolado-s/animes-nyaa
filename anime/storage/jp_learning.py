"""SQLite persistence for Japanese learning sentences, vocabulary, events, and AI drills."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Sequence

from . import history as history_storage
from . import settings


def _safe_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def learning_db_path() -> Path:
    """Return the path to the persistent Japanese learning SQLite database."""
    return settings.learning_data_dir() / 'japanese_learning.db'


def build_archive_key(
    *,
    anilist_id: Any = None,
    episode_number: int | None = None,
    magnet: str | None = None,
    file_index: int | None = None,
    stream_url: str | None = None,
    episode_file: str | None = None,
    title: str | None = None,
) -> str:
    """Build a deterministic identifier for a watched episode across history & streams."""
    if anilist_id is not None and isinstance(episode_number, int) and episode_number > 0:
        return f'anilist:{int(anilist_id)}:ep:{episode_number}'
    s_url = str(stream_url or '').strip()
    if s_url:
        digest = hashlib.sha1(s_url.encode('utf-8')).hexdigest()[:16]
        return f'url:{digest}'
    mag = str(magnet or '').strip()
    if mag:
        idx = file_index if file_index is not None else -1
        seed = f'{mag}|{idx}|{episode_file or ""}'
        digest = hashlib.sha1(seed.encode('utf-8')).hexdigest()[:16]
        return f'torrent:{digest}'
    fallback = f'{title or ""}|{episode_file or ""}|{episode_number or ""}'
    digest = hashlib.sha1(fallback.encode('utf-8')).hexdigest()[:16]
    return f'misc:{digest}'


def build_sentence_key(
    *,
    anilist_id: Any,
    episode_number: int | None,
    start_sec: float,
    ja_text: str,
) -> str:
    """Build a deduplication key for a mined Japanese sentence."""
    norm_ja = ''.join(str(ja_text or '').split())
    bucket = int(round(max(0.0, float(start_sec or 0.0)) * 2.0))
    seed = f'{anilist_id or ""}|{episode_number or ""}|{bucket}|{norm_ja}'
    return hashlib.sha1(seed.encode('utf-8')).hexdigest()[:24]


@dataclass(frozen=True)
class LearningProgressRecord:
    item_type: str  # 'sentence' | 'word'
    item_id: int
    group_id: str
    repetitions: int
    ease_factor: float
    interval_days: float
    next_review_at: float
    last_reviewed_at: float
    attempts: int
    wins: int
    timeouts: int
    give_ups: int
    wrong_guesses: int
    close_guesses: int
    hints_used_total: int
    jumbles_used_total: int
    best_time_seconds: float | None
    avg_time_seconds: float | None
    last_quality: int
    mastery_score: float
    retry_attempts: int = 0
    retry_wins: int = 0


class JpLearningStore:
    """Thread-safe SQLite store for Japanese sentence mining, vocab, SM-2/HLR progress, and MCP."""

    def __init__(self, db_path: Path | None = None) -> None:
        self._explicit_path = Path(db_path) if db_path is not None else None
        self._lock = threading.RLock()
        self._initialized_paths: set[str] = set()

    @property
    def db_path(self) -> Path:
        return self._explicit_path if self._explicit_path is not None else learning_db_path()

    @contextmanager
    def _session(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _connect(self) -> sqlite3.Connection:
        path = self.db_path
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys = ON')
        path_key = str(path)
        if path_key not in self._initialized_paths:
            conn.execute('PRAGMA journal_mode = WAL')
            self._create_tables(conn)
            self._initialized_paths.add(path_key)
        return conn

    @staticmethod
    def _ensure_column(
        conn: sqlite3.Connection,
        table: str,
        column: str,
        definition: str,
    ) -> None:
        cols = {str(r['name']) for r in conn.execute(f'PRAGMA table_info({table})').fetchall()}
        if column not in cols:
            conn.execute(f'ALTER TABLE {table} ADD COLUMN {column} {definition}')

    def _create_tables(self, conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS watched_episodes_archive (
                archive_key TEXT PRIMARY KEY,
                anilist_id INTEGER,
                anime_title TEXT NOT NULL,
                romaji_title TEXT NOT NULL DEFAULT '',
                native_title TEXT NOT NULL DEFAULT '',
                cover_url TEXT NOT NULL DEFAULT '',
                episode_number INTEGER,
                episode_file TEXT NOT NULL DEFAULT '',
                release TEXT NOT NULL DEFAULT '',
                magnet TEXT NOT NULL DEFAULT '',
                stream_url TEXT NOT NULL DEFAULT '',
                file_index INTEGER,
                last_watched_at TEXT NOT NULL,
                subtitle_status TEXT NOT NULL DEFAULT 'pending',
                mined_count INTEGER NOT NULL DEFAULT 0,
                updated_at REAL NOT NULL DEFAULT 0.0
            );
            CREATE INDEX IF NOT EXISTS idx_archive_anilist_ep
                ON watched_episodes_archive (anilist_id, episode_number);
            CREATE INDEX IF NOT EXISTS idx_archive_recent
                ON watched_episodes_archive (updated_at DESC);

            CREATE TABLE IF NOT EXISTS sentences (
                sentence_id INTEGER PRIMARY KEY AUTOINCREMENT,
                sentence_key TEXT UNIQUE NOT NULL,
                archive_key TEXT NOT NULL DEFAULT '',
                anilist_id INTEGER,
                anime_title TEXT NOT NULL DEFAULT '',
                episode_number INTEGER,
                start_sec REAL NOT NULL DEFAULT 0.0,
                end_sec REAL NOT NULL DEFAULT 0.0,
                ja_text TEXT NOT NULL,
                ja_furigana TEXT NOT NULL DEFAULT '',
                reading_kana TEXT NOT NULL DEFAULT '',
                romaji TEXT NOT NULL DEFAULT '',
                translation_pt TEXT NOT NULL DEFAULT '',
                translation_en TEXT NOT NULL DEFAULT '',
                context_prev TEXT NOT NULL DEFAULT '',
                context_next TEXT NOT NULL DEFAULT '',
                source_kind TEXT NOT NULL DEFAULT 'manual',
                sync_confidence REAL NOT NULL DEFAULT 1.0,
                audio_clip_path TEXT NOT NULL DEFAULT '',
                thumb_path TEXT NOT NULL DEFAULT '',
                jlpt_level INTEGER,
                difficulty_prior REAL NOT NULL DEFAULT 0.35,
                ai_explanation TEXT NOT NULL DEFAULT '',
                is_favorite INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_sentences_anime_ep
                ON sentences (anilist_id, episode_number);

            CREATE TABLE IF NOT EXISTS words (
                word_id INTEGER PRIMARY KEY AUTOINCREMENT,
                lemma TEXT NOT NULL,
                reading TEXT NOT NULL,
                romaji TEXT NOT NULL DEFAULT '',
                pos TEXT NOT NULL DEFAULT '',
                meaning_pt TEXT NOT NULL DEFAULT '',
                meaning_en TEXT NOT NULL DEFAULT '',
                jlpt_level INTEGER,
                freq_rank INTEGER,
                kanji_chars TEXT NOT NULL DEFAULT '',
                difficulty_prior REAL NOT NULL DEFAULT 0.30,
                example_sentence_id INTEGER,
                created_at REAL NOT NULL,
                UNIQUE(lemma, reading)
            );
            CREATE INDEX IF NOT EXISTS idx_words_lemma ON words (lemma);
            CREATE INDEX IF NOT EXISTS idx_words_jlpt ON words (jlpt_level);

            CREATE TABLE IF NOT EXISTS sentence_words (
                sentence_id INTEGER NOT NULL,
                word_id INTEGER NOT NULL,
                surface_form TEXT NOT NULL,
                reading_surface TEXT NOT NULL DEFAULT '',
                position_idx INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (sentence_id, word_id, position_idx),
                FOREIGN KEY (sentence_id) REFERENCES sentences(sentence_id) ON DELETE CASCADE,
                FOREIGN KEY (word_id) REFERENCES words(word_id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_sentence_words_word
                ON sentence_words (word_id, sentence_id);

            CREATE TABLE IF NOT EXISTS learning_progress (
                item_type TEXT NOT NULL,
                item_id INTEGER NOT NULL,
                group_id TEXT NOT NULL DEFAULT '',
                repetitions INTEGER NOT NULL DEFAULT 0,
                ease_factor REAL NOT NULL DEFAULT 2.5,
                interval_days REAL NOT NULL DEFAULT 0.0,
                next_review_at REAL NOT NULL DEFAULT 0.0,
                last_reviewed_at REAL NOT NULL DEFAULT 0.0,
                attempts INTEGER NOT NULL DEFAULT 0,
                wins INTEGER NOT NULL DEFAULT 0,
                timeouts INTEGER NOT NULL DEFAULT 0,
                give_ups INTEGER NOT NULL DEFAULT 0,
                wrong_guesses INTEGER NOT NULL DEFAULT 0,
                close_guesses INTEGER NOT NULL DEFAULT 0,
                hints_used_total INTEGER NOT NULL DEFAULT 0,
                jumbles_used_total INTEGER NOT NULL DEFAULT 0,
                best_time_seconds REAL,
                avg_time_seconds REAL,
                last_quality INTEGER NOT NULL DEFAULT 0,
                mastery_score REAL NOT NULL DEFAULT 0.0,
                retry_attempts INTEGER NOT NULL DEFAULT 0,
                retry_wins INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (item_type, item_id)
            );
            CREATE INDEX IF NOT EXISTS idx_learning_progress_review
                ON learning_progress (item_type, next_review_at);

            CREATE TABLE IF NOT EXISTS learning_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_type TEXT NOT NULL,
                item_id INTEGER NOT NULL,
                group_id TEXT NOT NULL DEFAULT '',
                drill_kind TEXT NOT NULL DEFAULT 'comprehension',
                learning_mode TEXT NOT NULL DEFAULT 'adaptive',
                outcome TEXT NOT NULL,
                quality INTEGER NOT NULL,
                elapsed_seconds REAL,
                hints_used INTEGER NOT NULL DEFAULT 0,
                jumbled_used INTEGER NOT NULL DEFAULT 0,
                wrong_guesses INTEGER NOT NULL DEFAULT 0,
                close_guesses INTEGER NOT NULL DEFAULT 0,
                scaffolding_step_reached INTEGER NOT NULL DEFAULT 0,
                is_no_hint INTEGER NOT NULL DEFAULT 0,
                is_retry INTEGER NOT NULL DEFAULT 0,
                confused_with_ids TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_learning_events_time
                ON learning_events (created_at ASC, id ASC);
            CREATE INDEX IF NOT EXISTS idx_learning_events_item
                ON learning_events (item_type, item_id, created_at DESC);

            CREATE TABLE IF NOT EXISTS user_profile_stats (
                profile_id INTEGER PRIMARY KEY CHECK (profile_id = 1),
                elo_rating REAL NOT NULL DEFAULT 720.0,
                attempts_total INTEGER NOT NULL DEFAULT 0,
                daily_goal INTEGER NOT NULL DEFAULT 20,
                streak_days INTEGER NOT NULL DEFAULT 0,
                last_study_date TEXT NOT NULL DEFAULT '',
                updated_at REAL NOT NULL DEFAULT 0.0
            );
            INSERT OR IGNORE INTO user_profile_stats (profile_id) VALUES (1);

            CREATE TABLE IF NOT EXISTS ai_drills (
                drill_id INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_title TEXT NOT NULL,
                target_item_type TEXT NOT NULL DEFAULT 'sentence',
                target_item_id INTEGER,
                drill_kind TEXT NOT NULL DEFAULT 'multiple_choice',
                prompt_pt TEXT NOT NULL,
                prompt_ja TEXT NOT NULL DEFAULT '',
                expected_answers_json TEXT NOT NULL DEFAULT '[]',
                choices_json TEXT NOT NULL DEFAULT '[]',
                hints_json TEXT NOT NULL DEFAULT '[]',
                grammar_note TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT 'mcp',
                status TEXT NOT NULL DEFAULT 'pending',
                result_outcome TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                completed_at REAL
            );
            CREATE INDEX IF NOT EXISTS idx_ai_drills_status
                ON ai_drills (status, created_at DESC);

            CREATE TABLE IF NOT EXISTS feynman_tasks (
                task_id INTEGER PRIMARY KEY AUTOINCREMENT,
                target_item_type TEXT NOT NULL DEFAULT 'sentence',
                target_item_id INTEGER,
                anilist_id INTEGER,
                anime_title TEXT NOT NULL DEFAULT '',
                prompt_text TEXT NOT NULL,
                reference_text TEXT NOT NULL DEFAULT '',
                key_concepts_json TEXT NOT NULL DEFAULT '[]',
                user_answer TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'prompted',
                score INTEGER,
                understood INTEGER,
                ai_feedback TEXT NOT NULL DEFAULT '',
                evaluated_by TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                submitted_at REAL,
                evaluated_at REAL
            );
            CREATE INDEX IF NOT EXISTS idx_feynman_status
                ON feynman_tasks (status, created_at DESC);
            """
        )
        conn.commit()

    def initialize(self) -> None:
        with self._lock, self._session() as conn:
            conn.execute('SELECT 1')

    # ------------------------------------------------------------------
    # Watched Episodes Archive
    # ------------------------------------------------------------------

    def archive_watched_episode(
        self,
        entry: dict[str, Any],
        *,
        anime: dict[str, Any] | None = None,
    ) -> str:
        """Upsert a watched episode into the unlimited SQLite learning archive."""
        titles = (anime or {}).get('title') if isinstance((anime or {}).get('title'), dict) else {}
        anilist_id = _safe_int(entry.get('anilist_id')) or _safe_int((anime or {}).get('id'))
        raw_ep = _safe_int(entry.get('episode_number'))
        ep_int = raw_ep if raw_ep is not None and raw_ep > 0 else None
        raw_fidx = _safe_int(entry.get('file_index'))
        anime_title = str(
            (anime or {}).get('display_title')
            or entry.get('title')
            or titles.get('english')
            or titles.get('romaji')
            or 'Anime'
        ).strip()
        archive_key = build_archive_key(
            anilist_id=anilist_id,
            episode_number=ep_int,
            magnet=entry.get('magnet'),
            file_index=entry.get('file_index'),
            stream_url=entry.get('stream_url'),
            episode_file=entry.get('episode_file'),
            title=anime_title,
        )
        now = time.time()
        watched_at = str(entry.get('watched_at') or datetime.now(timezone.utc).isoformat())
        with self._lock, self._session() as conn:
            conn.execute(
                """
                INSERT INTO watched_episodes_archive (
                    archive_key, anilist_id, anime_title, romaji_title, native_title,
                    cover_url, episode_number, episode_file, release, magnet,
                    stream_url, file_index, last_watched_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(archive_key) DO UPDATE SET
                    anilist_id = COALESCE(excluded.anilist_id, watched_episodes_archive.anilist_id),
                    anime_title = CASE
                        WHEN excluded.anime_title != '' THEN excluded.anime_title
                        ELSE watched_episodes_archive.anime_title
                    END,
                    romaji_title = CASE
                        WHEN excluded.romaji_title != '' THEN excluded.romaji_title
                        ELSE watched_episodes_archive.romaji_title
                    END,
                    native_title = CASE
                        WHEN excluded.native_title != '' THEN excluded.native_title
                        ELSE watched_episodes_archive.native_title
                    END,
                    cover_url = CASE
                        WHEN excluded.cover_url != '' THEN excluded.cover_url
                        ELSE watched_episodes_archive.cover_url
                    END,
                    episode_number = COALESCE(excluded.episode_number, watched_episodes_archive.episode_number),
                    episode_file = CASE
                        WHEN excluded.episode_file != '' THEN excluded.episode_file
                        ELSE watched_episodes_archive.episode_file
                    END,
                    release = CASE
                        WHEN excluded.release != '' THEN excluded.release
                        ELSE watched_episodes_archive.release
                    END,
                    magnet = CASE
                        WHEN excluded.magnet != '' THEN excluded.magnet
                        ELSE watched_episodes_archive.magnet
                    END,
                    stream_url = CASE
                        WHEN excluded.stream_url != '' THEN excluded.stream_url
                        ELSE watched_episodes_archive.stream_url
                    END,
                    file_index = COALESCE(excluded.file_index, watched_episodes_archive.file_index),
                    last_watched_at = excluded.last_watched_at,
                    updated_at = excluded.updated_at
                """,
                (
                    archive_key,
                    anilist_id,
                    anime_title,
                    str(titles.get('romaji') or ''),
                    str(titles.get('native') or ''),
                    str(entry.get('cover_url') or ''),
                    ep_int,
                    str(entry.get('episode_file') or ''),
                    str(entry.get('release') or ''),
                    str(entry.get('magnet') or ''),
                    str(entry.get('stream_url') or ''),
                    raw_fidx,
                    watched_at,
                    now,
                ),
            )
            conn.commit()
        return archive_key

    def backfill_from_history(self) -> int:
        """Import existing rows from history.json into watched_episodes_archive."""
        rows = history_storage.load()
        count = 0
        for row in reversed(rows):
            if not isinstance(row, dict):
                continue
            self.archive_watched_episode(row)
            count += 1
        return count

    def list_archived_episodes(
        self,
        *,
        limit: int = 100,
        anilist_id: int | None = None,
        unmined_only: bool = False,
    ) -> list[dict[str, Any]]:
        """List archived watched episodes ordered by most recently watched."""
        clauses: list[str] = []
        params: list[Any] = []
        if anilist_id is not None:
            clauses.append('w.anilist_id = ?')
            params.append(int(anilist_id))
        if unmined_only:
            clauses.append('w.mined_count = 0')
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ''
        params.append(max(1, min(500, int(limit))))
        with self._lock, self._session() as conn:
            rows = conn.execute(
                f"""
                SELECT w.*,
                       (SELECT COUNT(*) FROM sentences s WHERE s.archive_key = w.archive_key)
                           AS sentences_count
                FROM watched_episodes_archive w
                {where}
                ORDER BY w.last_watched_at DESC, w.updated_at DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def get_archived_episode(self, archive_key: str) -> dict[str, Any] | None:
        key = str(archive_key or '').strip()
        if not key:
            return None
        with self._lock, self._session() as conn:
            row = conn.execute(
                'SELECT * FROM watched_episodes_archive WHERE archive_key = ?',
                (key,),
            ).fetchone()
        return dict(row) if row is not None else None

    def update_archive_mining_status(
        self,
        archive_key: str,
        *,
        subtitle_status: str | None = None,
        mined_count: int | None = None,
    ) -> None:
        with self._lock, self._session() as conn:
            if subtitle_status is not None and mined_count is not None:
                conn.execute(
                    """
                    UPDATE watched_episodes_archive
                    SET subtitle_status = ?, mined_count = ?, updated_at = ?
                    WHERE archive_key = ?
                    """,
                    (subtitle_status, max(0, int(mined_count)), time.time(), archive_key),
                )
            elif subtitle_status is not None:
                conn.execute(
                    """
                    UPDATE watched_episodes_archive
                    SET subtitle_status = ?, updated_at = ?
                    WHERE archive_key = ?
                    """,
                    (subtitle_status, time.time(), archive_key),
                )
            elif mined_count is not None:
                conn.execute(
                    """
                    UPDATE watched_episodes_archive
                    SET mined_count = ?, updated_at = ?
                    WHERE archive_key = ?
                    """,
                    (max(0, int(mined_count)), time.time(), archive_key),
                )
            conn.commit()

    # ------------------------------------------------------------------
    # Sentences, Vocabulary & Links
    # ------------------------------------------------------------------

    def upsert_sentence_with_words(
        self,
        sentence: dict[str, Any],
        tokens: Sequence[dict[str, Any]] = (),
    ) -> int:
        """Insert or update a mined Japanese sentence and its linked vocabulary lemmas."""
        anilist_id = sentence.get('anilist_id')
        ep_num = sentence.get('episode_number')
        ep_int = int(ep_num) if isinstance(ep_num, int) and ep_num > 0 else None
        start_sec = float(sentence.get('start_sec') or 0.0)
        end_sec = max(start_sec, float(sentence.get('end_sec') or start_sec))
        ja_text = str(sentence.get('ja_text') or '').strip()
        if not ja_text:
            raise ValueError('ja_text cannot be empty')

        s_key = str(
            sentence.get('sentence_key')
            or build_sentence_key(
                anilist_id=anilist_id,
                episode_number=ep_int,
                start_sec=start_sec,
                ja_text=ja_text,
            )
        )
        now = float(sentence.get('created_at') or time.time())

        with self._lock, self._session() as conn:
            conn.execute(
                """
                INSERT INTO sentences (
                    sentence_key, archive_key, anilist_id, anime_title, episode_number,
                    start_sec, end_sec, ja_text, ja_furigana, reading_kana, romaji,
                    translation_pt, translation_en, context_prev, context_next,
                    source_kind, sync_confidence, audio_clip_path, thumb_path,
                    jlpt_level, difficulty_prior, ai_explanation, is_favorite, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(sentence_key) DO UPDATE SET
                    archive_key = CASE WHEN excluded.archive_key != '' THEN excluded.archive_key ELSE sentences.archive_key END,
                    ja_furigana = CASE WHEN excluded.ja_furigana != '' THEN excluded.ja_furigana ELSE sentences.ja_furigana END,
                    reading_kana = CASE WHEN excluded.reading_kana != '' THEN excluded.reading_kana ELSE sentences.reading_kana END,
                    romaji = CASE WHEN excluded.romaji != '' THEN excluded.romaji ELSE sentences.romaji END,
                    translation_pt = CASE WHEN excluded.translation_pt != '' THEN excluded.translation_pt ELSE sentences.translation_pt END,
                    translation_en = CASE WHEN excluded.translation_en != '' THEN excluded.translation_en ELSE sentences.translation_en END,
                    context_prev = CASE WHEN excluded.context_prev != '' THEN excluded.context_prev ELSE sentences.context_prev END,
                    context_next = CASE WHEN excluded.context_next != '' THEN excluded.context_next ELSE sentences.context_next END,
                    source_kind = CASE WHEN excluded.source_kind != '' THEN excluded.source_kind ELSE sentences.source_kind END,
                    sync_confidence = excluded.sync_confidence,
                    audio_clip_path = CASE WHEN excluded.audio_clip_path != '' THEN excluded.audio_clip_path ELSE sentences.audio_clip_path END,
                    thumb_path = CASE WHEN excluded.thumb_path != '' THEN excluded.thumb_path ELSE sentences.thumb_path END,
                    jlpt_level = COALESCE(excluded.jlpt_level, sentences.jlpt_level),
                    difficulty_prior = excluded.difficulty_prior,
                    ai_explanation = CASE WHEN excluded.ai_explanation != '' THEN excluded.ai_explanation ELSE sentences.ai_explanation END
                """,
                (
                    s_key,
                    str(sentence.get('archive_key') or ''),
                    int(anilist_id) if anilist_id is not None else None,
                    str(sentence.get('anime_title') or 'Anime'),
                    ep_int,
                    round(start_sec, 3),
                    round(end_sec, 3),
                    ja_text,
                    str(sentence.get('ja_furigana') or ''),
                    str(sentence.get('reading_kana') or ''),
                    str(sentence.get('romaji') or ''),
                    str(sentence.get('translation_pt') or ''),
                    str(sentence.get('translation_en') or ''),
                    str(sentence.get('context_prev') or ''),
                    str(sentence.get('context_next') or ''),
                    str(sentence.get('source_kind') or 'manual'),
                    float(sentence.get('sync_confidence') or 1.0),
                    str(sentence.get('audio_clip_path') or ''),
                    str(sentence.get('thumb_path') or ''),
                    int(sentence['jlpt_level']) if sentence.get('jlpt_level') is not None else None,
                    float(sentence.get('difficulty_prior') or 0.35),
                    str(sentence.get('ai_explanation') or ''),
                    1 if sentence.get('is_favorite') else 0,
                    now,
                ),
            )
            row = conn.execute(
                'SELECT sentence_id FROM sentences WHERE sentence_key = ?',
                (s_key,),
            ).fetchone()
            sentence_id = int(row['sentence_id'])

            if tokens:
                conn.execute('DELETE FROM sentence_words WHERE sentence_id = ?', (sentence_id,))
                for idx, tok in enumerate(tokens):
                    lemma = str(tok.get('lemma') or tok.get('surface') or '').strip()
                    reading = str(tok.get('reading') or lemma).strip()
                    if not lemma:
                        continue
                    conn.execute(
                        """
                        INSERT INTO words (
                            lemma, reading, romaji, pos, meaning_pt, meaning_en,
                            jlpt_level, freq_rank, kanji_chars, difficulty_prior,
                            example_sentence_id, created_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(lemma, reading) DO UPDATE SET
                            romaji = CASE WHEN excluded.romaji != '' THEN excluded.romaji ELSE words.romaji END,
                            pos = CASE WHEN excluded.pos != '' THEN excluded.pos ELSE words.pos END,
                            meaning_pt = CASE WHEN excluded.meaning_pt != '' THEN excluded.meaning_pt ELSE words.meaning_pt END,
                            meaning_en = CASE WHEN excluded.meaning_en != '' THEN excluded.meaning_en ELSE words.meaning_en END,
                            jlpt_level = COALESCE(words.jlpt_level, excluded.jlpt_level),
                            freq_rank = COALESCE(words.freq_rank, excluded.freq_rank),
                            example_sentence_id = COALESCE(words.example_sentence_id, excluded.example_sentence_id)
                        """,
                        (
                            lemma,
                            reading,
                            str(tok.get('romaji') or ''),
                            str(tok.get('pos') or ''),
                            str(tok.get('meaning_pt') or ''),
                            str(tok.get('meaning_en') or ''),
                            int(tok['jlpt_level']) if tok.get('jlpt_level') is not None else None,
                            int(tok['freq_rank']) if tok.get('freq_rank') is not None else None,
                            str(tok.get('kanji_chars') or ''),
                            float(tok.get('difficulty_prior') or 0.30),
                            sentence_id,
                            now,
                        ),
                    )
                    w_row = conn.execute(
                        'SELECT word_id FROM words WHERE lemma = ? AND reading = ?',
                        (lemma, reading),
                    ).fetchone()
                    if w_row is not None:
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO sentence_words (
                                sentence_id, word_id, surface_form, reading_surface, position_idx
                            )
                            VALUES (?, ?, ?, ?, ?)
                            """,
                            (
                                sentence_id,
                                int(w_row['word_id']),
                                str(tok.get('surface') or lemma),
                                str(tok.get('reading_surface') or reading),
                                idx,
                            ),
                        )

            archive_key = str(sentence.get('archive_key') or '').strip()
            if archive_key:
                cnt_row = conn.execute(
                    'SELECT COUNT(*) AS cnt FROM sentences WHERE archive_key = ?',
                    (archive_key,),
                ).fetchone()
                conn.execute(
                    """
                    UPDATE watched_episodes_archive
                    SET mined_count = ?, updated_at = ?
                    WHERE archive_key = ?
                    """,
                    (int(cnt_row['cnt'] or 0), now, archive_key),
                )
            conn.commit()
        return sentence_id

    def get_sentence(self, sentence_id: int) -> dict[str, Any] | None:
        with self._lock, self._session() as conn:
            row = conn.execute(
                'SELECT * FROM sentences WHERE sentence_id = ?',
                (int(sentence_id),),
            ).fetchone()
            if row is None:
                return None
            out = dict(row)
            tok_rows = conn.execute(
                """
                SELECT sw.position_idx, sw.surface_form, sw.reading_surface, w.*
                FROM sentence_words sw
                JOIN words w ON w.word_id = sw.word_id
                WHERE sw.sentence_id = ?
                ORDER BY sw.position_idx ASC
                """,
                (int(sentence_id),),
            ).fetchall()
            out['words'] = [dict(t) for t in tok_rows]
        return out

    def list_sentences(
        self,
        *,
        anilist_id: int | None = None,
        jlpt_level: int | None = None,
        search: str | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if anilist_id is not None:
            clauses.append('anilist_id = ?')
            params.append(int(anilist_id))
        if jlpt_level is not None:
            clauses.append('jlpt_level = ?')
            params.append(int(jlpt_level))
        if search and search.strip():
            like = f'%{search.strip()}%'
            clauses.append(
                '(ja_text LIKE ? OR reading_kana LIKE ? OR romaji LIKE ? '
                'OR translation_pt LIKE ? OR translation_en LIKE ? OR anime_title LIKE ?)'
            )
            params.extend([like] * 6)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ''
        params.append(max(1, min(5000, int(limit))))
        with self._lock, self._session() as conn:
            rows = conn.execute(
                f'SELECT * FROM sentences {where} ORDER BY created_at DESC, sentence_id DESC LIMIT ?',
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def get_word(self, word_id: int) -> dict[str, Any] | None:
        with self._lock, self._session() as conn:
            row = conn.execute(
                'SELECT * FROM words WHERE word_id = ?',
                (int(word_id),),
            ).fetchone()
            if row is None:
                return None
            out = dict(row)
            ex_rows = conn.execute(
                """
                SELECT s.* FROM sentences s
                JOIN sentence_words sw ON sw.sentence_id = s.sentence_id
                WHERE sw.word_id = ?
                GROUP BY s.sentence_id
                ORDER BY s.created_at DESC
                LIMIT 10
                """,
                (int(word_id),),
            ).fetchall()
            out['examples'] = [dict(e) for e in ex_rows]
        return out

    def list_words(
        self,
        *,
        anilist_id: int | None = None,
        jlpt_level: int | None = None,
        search: str | None = None,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        join_sql = ''
        if anilist_id is not None:
            join_sql = (
                'JOIN sentence_words sw ON sw.word_id = w.word_id '
                'JOIN sentences s ON s.sentence_id = sw.sentence_id'
            )
            clauses.append('s.anilist_id = ?')
            params.append(int(anilist_id))
        if jlpt_level is not None:
            clauses.append('w.jlpt_level = ?')
            params.append(int(jlpt_level))
        if search and search.strip():
            like = f'%{search.strip()}%'
            clauses.append(
                '(w.lemma LIKE ? OR w.reading LIKE ? OR w.romaji LIKE ? '
                'OR w.meaning_pt LIKE ? OR w.meaning_en LIKE ?)'
            )
            params.extend([like] * 5)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ''
        params.append(max(1, min(10000, int(limit))))
        with self._lock, self._session() as conn:
            rows = conn.execute(
                f"""
                SELECT w.*, COUNT(DISTINCT sw2.sentence_id) AS occurrence_count
                FROM words w
                {join_sql}
                LEFT JOIN sentence_words sw2 ON sw2.word_id = w.word_id
                {where}
                GROUP BY w.word_id
                ORDER BY occurrence_count DESC, COALESCE(w.freq_rank, 999999) ASC, w.word_id ASC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def set_sentence_favorite(self, sentence_id: int, favorite: bool) -> None:
        with self._lock, self._session() as conn:
            conn.execute(
                'UPDATE sentences SET is_favorite = ? WHERE sentence_id = ?',
                (1 if favorite else 0, int(sentence_id)),
            )
            conn.commit()

    def clear_stale_audio_clip(self, sentence_id: int) -> None:
        with self._lock, self._session() as conn:
            conn.execute(
                "UPDATE sentences SET audio_clip_path = '' WHERE sentence_id = ?",
                (int(sentence_id),),
            )
            conn.commit()

    def set_sentence_thumb(self, sentence_id: int, thumb_path: str) -> None:
        with self._lock, self._session() as conn:
            conn.execute(
                'UPDATE sentences SET thumb_path = ? WHERE sentence_id = ?',
                (str(thumb_path or ''), int(sentence_id)),
            )
            conn.commit()

    # ------------------------------------------------------------------
    # Progress, Events & Profile
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_progress(row: sqlite3.Row) -> LearningProgressRecord:
        return LearningProgressRecord(
            item_type=str(row['item_type']),
            item_id=int(row['item_id']),
            group_id=str(row['group_id'] or ''),
            repetitions=int(row['repetitions']),
            ease_factor=float(row['ease_factor']),
            interval_days=float(row['interval_days']),
            next_review_at=float(row['next_review_at']),
            last_reviewed_at=float(row['last_reviewed_at']),
            attempts=int(row['attempts']),
            wins=int(row['wins']),
            timeouts=int(row['timeouts']),
            give_ups=int(row['give_ups']),
            wrong_guesses=int(row['wrong_guesses']),
            close_guesses=int(row['close_guesses']),
            hints_used_total=int(row['hints_used_total']),
            jumbles_used_total=int(row['jumbles_used_total']),
            best_time_seconds=(
                float(row['best_time_seconds']) if row['best_time_seconds'] is not None else None
            ),
            avg_time_seconds=(
                float(row['avg_time_seconds']) if row['avg_time_seconds'] is not None else None
            ),
            last_quality=int(row['last_quality']),
            mastery_score=float(row['mastery_score']),
            retry_attempts=int(row['retry_attempts']),
            retry_wins=int(row['retry_wins']),
        )

    def get_progress_map(self, item_type: str | None = None) -> dict[tuple[str, int], LearningProgressRecord]:
        with self._lock, self._session() as conn:
            if item_type is not None:
                rows = conn.execute(
                    'SELECT * FROM learning_progress WHERE item_type = ?',
                    (item_type,),
                ).fetchall()
            else:
                rows = conn.execute('SELECT * FROM learning_progress').fetchall()
        return {(str(r['item_type']), int(r['item_id'])): self._row_to_progress(r) for r in rows}

    def get_events(self, *, item_type: str | None = None, limit: int | None = None) -> list[dict[str, Any]]:
        clauses = []
        params: list[Any] = []
        if item_type is not None:
            clauses.append('item_type = ?')
            params.append(item_type)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ''
        limit_sql = ''
        if limit is not None:
            limit_sql = 'LIMIT ?'
            params.append(max(1, int(limit)))
        with self._lock, self._session() as conn:
            rows = conn.execute(
                f'SELECT * FROM learning_events {where} ORDER BY created_at ASC, id ASC {limit_sql}',
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def get_profile_stats(self) -> dict[str, Any]:
        with self._lock, self._session() as conn:
            row = conn.execute('SELECT * FROM user_profile_stats WHERE profile_id = 1').fetchone()
            return dict(row) if row is not None else {
                'profile_id': 1,
                'elo_rating': 720.0,
                'attempts_total': 0,
                'daily_goal': settings.learning_daily_goal(),
                'streak_days': 0,
                'last_study_date': '',
                'updated_at': 0.0,
            }

    def save_progress_and_event(
        self,
        *,
        progress: LearningProgressRecord,
        event: dict[str, Any],
        elo_rating: float,
        attempts_total: int,
        study_date_iso: str,
        streak_days: int,
    ) -> None:
        with self._lock, self._session() as conn:
            conn.execute(
                """
                INSERT INTO learning_progress (
                    item_type, item_id, group_id, repetitions, ease_factor, interval_days,
                    next_review_at, last_reviewed_at, attempts, wins, timeouts, give_ups,
                    wrong_guesses, close_guesses, hints_used_total, jumbles_used_total,
                    best_time_seconds, avg_time_seconds, last_quality, mastery_score,
                    retry_attempts, retry_wins
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(item_type, item_id) DO UPDATE SET
                    group_id = excluded.group_id,
                    repetitions = excluded.repetitions,
                    ease_factor = excluded.ease_factor,
                    interval_days = excluded.interval_days,
                    next_review_at = excluded.next_review_at,
                    last_reviewed_at = excluded.last_reviewed_at,
                    attempts = excluded.attempts,
                    wins = excluded.wins,
                    timeouts = excluded.timeouts,
                    give_ups = excluded.give_ups,
                    wrong_guesses = excluded.wrong_guesses,
                    close_guesses = excluded.close_guesses,
                    hints_used_total = excluded.hints_used_total,
                    jumbles_used_total = excluded.jumbles_used_total,
                    best_time_seconds = excluded.best_time_seconds,
                    avg_time_seconds = excluded.avg_time_seconds,
                    last_quality = excluded.last_quality,
                    mastery_score = excluded.mastery_score,
                    retry_attempts = excluded.retry_attempts,
                    retry_wins = excluded.retry_wins
                """,
                (
                    progress.item_type,
                    progress.item_id,
                    progress.group_id,
                    progress.repetitions,
                    progress.ease_factor,
                    progress.interval_days,
                    progress.next_review_at,
                    progress.last_reviewed_at,
                    progress.attempts,
                    progress.wins,
                    progress.timeouts,
                    progress.give_ups,
                    progress.wrong_guesses,
                    progress.close_guesses,
                    progress.hints_used_total,
                    progress.jumbles_used_total,
                    progress.best_time_seconds,
                    progress.avg_time_seconds,
                    progress.last_quality,
                    progress.mastery_score,
                    progress.retry_attempts,
                    progress.retry_wins,
                ),
            )
            conn.execute(
                """
                INSERT INTO learning_events (
                    item_type, item_id, group_id, drill_kind, learning_mode, outcome,
                    quality, elapsed_seconds, hints_used, jumbled_used, wrong_guesses,
                    close_guesses, scaffolding_step_reached, is_no_hint, is_retry,
                    confused_with_ids, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    progress.item_type,
                    progress.item_id,
                    progress.group_id,
                    str(event.get('drill_kind') or 'comprehension'),
                    str(event.get('learning_mode') or 'adaptive'),
                    str(event.get('outcome') or 'win'),
                    int(event.get('quality') or 0),
                    event.get('elapsed_seconds'),
                    max(0, int(event.get('hints_used') or 0)),
                    1 if event.get('jumbled_used') else 0,
                    max(0, int(event.get('wrong_guesses') or 0)),
                    max(0, int(event.get('close_guesses') or 0)),
                    max(0, int(event.get('scaffolding_step_reached') or 0)),
                    1 if event.get('is_no_hint') else 0,
                    1 if event.get('is_retry') else 0,
                    str(event.get('confused_with_ids') or ''),
                    float(event.get('created_at') or time.time()),
                ),
            )
            conn.execute(
                """
                UPDATE user_profile_stats
                SET elo_rating = ?, attempts_total = ?, streak_days = ?,
                    last_study_date = ?, updated_at = ?
                WHERE profile_id = 1
                """,
                (
                    float(elo_rating),
                    int(attempts_total),
                    int(streak_days),
                    study_date_iso,
                    float(event.get('created_at') or time.time()),
                ),
            )
            conn.commit()

    def count_reviews_since(self, since_ts: float) -> int:
        with self._lock, self._session() as conn:
            row = conn.execute(
                'SELECT COUNT(*) AS cnt FROM learning_events WHERE created_at >= ?',
                (float(since_ts),),
            ).fetchone()
            return int(row['cnt'] or 0) if row is not None else 0

    # ------------------------------------------------------------------
    # AI Drills (MCP) & Feynman Tasks
    # ------------------------------------------------------------------

    def add_ai_drills(self, batch_title: str, drills: Sequence[dict[str, Any]], *, source: str = 'mcp') -> list[int]:
        now = time.time()
        ids: list[int] = []
        with self._lock, self._session() as conn:
            for item in drills:
                cur = conn.execute(
                    """
                    INSERT INTO ai_drills (
                        batch_title, target_item_type, target_item_id, drill_kind,
                        prompt_pt, prompt_ja, expected_answers_json, choices_json,
                        hints_json, grammar_note, source, status, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                    """,
                    (
                        str(batch_title or 'Treino Personalizado IA').strip(),
                        str(item.get('target_item_type') or 'sentence'),
                        int(item['target_item_id']) if item.get('target_item_id') is not None else None,
                        str(item.get('drill_kind') or 'translate'),
                        str(item.get('prompt_pt') or '').strip(),
                        str(item.get('prompt_ja') or '').strip(),
                        json.dumps(list(item.get('expected_answers') or ()), ensure_ascii=False),
                        json.dumps(list(item.get('choices') or ()), ensure_ascii=False),
                        json.dumps(list(item.get('hints') or ()), ensure_ascii=False),
                        str(item.get('grammar_note') or '').strip(),
                        str(source or 'mcp'),
                        now,
                    ),
                )
                ids.append(int(cur.lastrowid))
            conn.commit()
        return ids

    def list_ai_drills(self, *, status: str | None = 'pending', limit: int = 100) -> list[dict[str, Any]]:
        with self._lock, self._session() as conn:
            if status:
                rows = conn.execute(
                    'SELECT * FROM ai_drills WHERE status = ? ORDER BY created_at DESC, drill_id ASC LIMIT ?',
                    (status, max(1, int(limit))),
                ).fetchall()
            else:
                rows = conn.execute(
                    'SELECT * FROM ai_drills ORDER BY created_at DESC, drill_id ASC LIMIT ?',
                    (max(1, int(limit)),),
                ).fetchall()
        out = []
        for r in rows:
            item = dict(r)
            for field in ('expected_answers', 'choices', 'hints'):
                raw = item.pop(f'{field}_json', '[]')
                try:
                    item[field] = json.loads(raw)
                except ValueError:
                    item[field] = []
            out.append(item)
        return out

    def complete_ai_drill(self, drill_id: int, outcome: str) -> None:
        with self._lock, self._session() as conn:
            conn.execute(
                """
                UPDATE ai_drills
                SET status = 'completed', result_outcome = ?, completed_at = ?
                WHERE drill_id = ?
                """,
                (str(outcome), time.time(), int(drill_id)),
            )
            conn.commit()

    def create_feynman_task(
        self,
        *,
        target_item_type: str,
        target_item_id: int | None,
        anilist_id: int | None,
        anime_title: str,
        prompt_text: str,
        reference_text: str,
        key_concepts: Sequence[str] = (),
    ) -> int:
        now = time.time()
        with self._lock, self._session() as conn:
            cur = conn.execute(
                """
                INSERT INTO feynman_tasks (
                    target_item_type, target_item_id, anilist_id, anime_title,
                    prompt_text, reference_text, key_concepts_json, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 'prompted', ?)
                """,
                (
                    target_item_type,
                    int(target_item_id) if target_item_id is not None else None,
                    int(anilist_id) if anilist_id is not None else None,
                    str(anime_title or ''),
                    str(prompt_text),
                    str(reference_text),
                    json.dumps(list(key_concepts), ensure_ascii=False),
                    now,
                ),
            )
            conn.commit()
            return int(cur.lastrowid)

    def submit_feynman_user_answer(self, task_id: int, user_answer: str) -> None:
        with self._lock, self._session() as conn:
            conn.execute(
                """
                UPDATE feynman_tasks
                SET user_answer = ?, status = 'awaiting_ai', submitted_at = ?
                WHERE task_id = ?
                """,
                (str(user_answer or '').strip(), time.time(), int(task_id)),
            )
            conn.commit()

    def save_feynman_evaluation(
        self,
        task_id: int,
        *,
        score: int,
        understood: bool,
        feedback: str,
        evaluated_by: str,
    ) -> dict[str, Any] | None:
        now = time.time()
        with self._lock, self._session() as conn:
            conn.execute(
                """
                UPDATE feynman_tasks
                SET status = 'evaluated', score = ?, understood = ?,
                    ai_feedback = ?, evaluated_by = ?, evaluated_at = ?
                WHERE task_id = ?
                """,
                (
                    max(0, min(50, int(score))),
                    1 if understood else 0,
                    str(feedback or '').strip(),
                    str(evaluated_by or 'mcp'),
                    now,
                    int(task_id),
                ),
            )
            conn.commit()
            row = conn.execute('SELECT * FROM feynman_tasks WHERE task_id = ?', (int(task_id),)).fetchone()
            return self._decode_feynman_row(row) if row is not None else None

    @staticmethod
    def _decode_feynman_row(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        try:
            item['key_concepts'] = json.loads(item.pop('key_concepts_json', '[]'))
        except ValueError:
            item['key_concepts'] = []
        return item

    def list_feynman_tasks(self, *, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock, self._session() as conn:
            if status:
                rows = conn.execute(
                    'SELECT * FROM feynman_tasks WHERE status = ? ORDER BY created_at DESC LIMIT ?',
                    (status, max(1, int(limit))),
                ).fetchall()
            else:
                rows = conn.execute(
                    'SELECT * FROM feynman_tasks ORDER BY created_at DESC LIMIT ?',
                    (max(1, int(limit)),),
                ).fetchall()
        return [self._decode_feynman_row(r) for r in rows]


_DEFAULT_STORE_LOCK = threading.Lock()
_DEFAULT_STORES: dict[str, JpLearningStore] = {}


def default_store() -> JpLearningStore:
    """Return a cached JpLearningStore keyed by the active learning DB path."""
    path_key = str(learning_db_path())
    with _DEFAULT_STORE_LOCK:
        store = _DEFAULT_STORES.get(path_key)
        if store is None:
            store = JpLearningStore(Path(path_key))
            store.initialize()
            _DEFAULT_STORES[path_key] = store
        return store
