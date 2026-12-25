"""Adaptive Japanese learning engine combining SM-2, Elo, HLR Memory AI, and Dex analytics."""
from __future__ import annotations

import random
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Sequence

from ..storage import jp_learning
from . import jp_memory_ai, jp_tokenizer

LEARNING_MODES: frozenset[str] = frozenset({'adaptive', 'ai', 'focus', 'review', 'new', 'hard'})
FOCUS_POOL_SIZE: int = 20
IMMEDIATE_RETRY_CHANCE: float = 0.45
SPEED_BONUS_THRESHOLD: float = 12.0

LEARNING_MODE_LABELS: dict[str, str] = {
    'adaptive': 'Adaptativo (IA)',
    'ai': 'IA (Memória)',
    'focus': 'Foco (Top 20)',
    'review': 'Revisão Espaçada',
    'new': 'Novos (i+1)',
    'hard': 'Reforço (Difíceis)',
}


@dataclass(frozen=True)
class LearningUpdateResult:
    progress: jp_learning.LearningProgressRecord
    quality: int
    is_new_item: bool
    previous_mastery: float
    user_elo: float
    elo_delta: float
    is_immediate_retry: bool = False
    predicted_recall: float | None = None
    predicted_half_life_days: float | None = None


@dataclass(frozen=True)
class AnimeLearningProgress:
    anilist_id: int | None
    anime_title: str
    cover_url: str
    episodes_watched: int
    sentences_count: int
    seen_sentences: int
    mastered_sentences: int
    avg_mastery: float


@dataclass(frozen=True)
class AtRiskItem:
    item_type: str
    item_id: int
    label: str
    sublabel: str
    recall_prob: float
    fast_recall_prob: float
    half_life_days: float
    give_up_risk: float


@dataclass(frozen=True)
class ConfusionPair:
    item_type: str
    target_id: int
    target_label: str
    confused_id: int
    confused_label: str
    count: int


@dataclass(frozen=True)
class UserLearningSummary:
    sentences_total: int
    sentences_seen: int
    sentences_mastered: int
    words_total: int
    words_seen: int
    words_mastered: int
    due_count: int
    total_attempts: int
    total_wins: int
    accuracy_rate: float
    avg_mastery: float
    elo_rating: float
    streak_days: int
    today_reviews: int
    daily_goal: int
    clean_wins: int
    no_hint_wins: int
    avg_time_seconds: float | None
    fastest_time_seconds: float | None
    predicted_avg_recall: float | None
    predicted_avg_half_life_days: float | None
    anime_progress: tuple[AnimeLearningProgress, ...] = ()
    at_risk_items: tuple[AtRiskItem, ...] = ()
    confusion_pairs: tuple[ConfusionPair, ...] = ()
    recommended_mode: str = 'adaptive'
    recommended_anime_id: int | None = None
    recommended_reason: str = ''


@dataclass(frozen=True)
class SelectedDrillItem:
    item_type: str
    item_id: int
    data: dict[str, Any]
    prediction: jp_memory_ai.MemoryPrediction
    initial_scaffolding_step: int
    retry_chance: float
    progress: jp_learning.LearningProgressRecord | None


def compute_quality(
    *,
    outcome: str,
    elapsed_seconds: float | None = None,
    extra_hints_used: int = 0,
    jumbled_used: bool = False,
    wrong_guesses: int = 0,
    close_guesses: int = 0,
    speed_threshold: float = SPEED_BONUS_THRESHOLD,
) -> int:
    """Map round performance to SM-2 quality (0..5)."""
    if outcome == 'win':
        fast = elapsed_seconds is not None and elapsed_seconds <= speed_threshold
        if fast and extra_hints_used == 0 and not jumbled_used and wrong_guesses == 0:
            return 5
        if extra_hints_used == 0 and not jumbled_used and wrong_guesses <= 1:
            return 4
        return 3
    if outcome == 'give_up':
        return 2 if close_guesses > 0 else 0
    return 2 if close_guesses > 0 else 1


def compute_mastery_score(
    *,
    attempts: int,
    wins: int,
    repetitions: int,
    ease_factor: float,
    hints_used_total: int,
    jumbles_used_total: int,
) -> float:
    """Compute [0.0, 1.0] mastery score combining accuracy, SM-2 reps, and help penalty."""
    if attempts <= 0:
        return 0.0
    win_rate = (wins + 0.5) / (attempts + 1.5)
    rep_factor = min(1.0, repetitions / 4.0)
    ef_factor = max(0.0, min(1.0, (ease_factor - 1.3) / 1.5))
    avg_helps = (hints_used_total + jumbles_used_total) / max(1, attempts)
    help_penalty = min(0.20, avg_helps * 0.05)
    raw = 0.50 * win_rate + 0.35 * rep_factor + 0.15 * ef_factor - help_penalty
    return round(max(0.0, min(1.0, raw)), 4)


def apply_sm2(
    *,
    prev_repetitions: int,
    prev_ease_factor: float,
    prev_interval_days: float,
    quality: int,
    now: float,
) -> tuple[int, float, float, float]:
    """Run SM-2 update and return (repetitions, ease_factor, interval_days, next_review_at)."""
    q = max(0, min(5, int(quality)))
    new_ef = max(
        1.3,
        round(prev_ease_factor + (0.1 - (5 - q) * (0.08 + (5 - q) * 0.02)), 4),
    )
    if q >= 3:
        if prev_repetitions == 0:
            interval_days = 1.0
        elif prev_repetitions == 1:
            interval_days = 3.0
        else:
            interval_days = round(max(1.0, prev_interval_days * new_ef), 2)
        repetitions = prev_repetitions + 1
    else:
        repetitions = 0
        interval_days = 0.0
    next_review_at = now + (interval_days * 86400.0)
    return repetitions, new_ef, interval_days, next_review_at


def compute_jp_elo_update(
    *,
    user_elo: float,
    difficulty_prior: float,
    outcome: str,
    extra_hints_used: int,
    attempts_total: int,
    is_retry_win: bool,
) -> tuple[float, float]:
    """Update learner Elo rating based on item difficulty prior [0.08..0.95]."""
    if is_retry_win:
        return user_elo, 0.0
    item_rating = 450.0 + float(difficulty_prior) * 1100.0
    expected = 1.0 / (1.0 + 10.0 ** ((item_rating - user_elo) / 400.0))
    if outcome == 'win':
        actual = 1.0 if extra_hints_used == 0 else (0.70 if extra_hints_used == 1 else 0.45)
    else:
        actual = 0.0
    k = 42.0 if attempts_total < 20 else 26.0
    delta = round(k * (actual - expected), 1)
    new_elo = max(400.0, min(2400.0, round(user_elo + delta, 1)))
    return new_elo, round(new_elo - user_elo, 1)


def format_interval_pt(interval_days: float) -> str:
    """Format review interval in concise Portuguese."""
    if interval_days <= 0.0:
        return 'em breve'
    if interval_days < 1.0:
        hours = max(1, round(interval_days * 24))
        return f'{hours}h'
    days = round(interval_days)
    if days == 1:
        return '1 dia'
    if days < 30:
        return f'{days} dias'
    months = max(1, round(days / 30))
    return '1 mês' if months == 1 else f'{months} meses'


def format_learning_feedback(result: LearningUpdateResult, *, won: bool) -> str:
    """Build friendly post-round feedback combining mastery, Elo, and AI recall."""
    pct = round(result.progress.mastery_score * 100)
    elo_txt = f'Elo JP {round(result.user_elo)}'
    if result.elo_delta > 0:
        elo_txt += f' (+{result.elo_delta:.0f})'
    elif result.elo_delta < 0:
        elo_txt += f' ({result.elo_delta:.0f})'

    ai_note = ''
    if result.predicted_recall is not None and result.predicted_half_life_days is not None:
        ai_pct = round(result.predicted_recall * 100)
        hl_txt = format_interval_pt(result.predicted_half_life_days)
        ai_note = f' · Retenção IA {ai_pct}% (meia-vida {hl_txt})'

    if won:
        if result.is_immediate_retry:
            return (
                f'Acerto na repetição imediata! Maestria mantida em {pct}% '
                f'({elo_txt})'
            )
        prefix = 'Novo item!' if result.is_new_item else 'Evolução:'
        interval_str = format_interval_pt(result.progress.interval_days)
        if result.progress.mastery_score >= 0.85:
            return f'{prefix} Dominado ({pct}%) · {elo_txt} · Revisão em {interval_str}{ai_note}'
        return f'{prefix} Maestria {pct}% · {elo_txt} · Próxima em {interval_str}{ai_note}'
    return f'Reforço agendado para revisão em breve (Maestria: {pct}% · {elo_txt}){ai_note}'


def _progress_to_item_state(p: jp_learning.LearningProgressRecord) -> jp_memory_ai.ItemUserState:
    fails = p.timeouts + p.give_ups
    est_clean = max(0, p.wins - p.hints_used_total)
    return jp_memory_ai.ItemUserState(
        attempts=p.attempts,
        wins=p.wins,
        clean_wins=est_clean,
        fast_wins=est_clean,
        fails=fails,
        give_ups=p.give_ups,
        streak=p.repetitions,
        elapsed_sum=(p.avg_time_seconds or 0.0) * p.wins if p.avg_time_seconds else 0.0,
        elapsed_count=p.wins if p.avg_time_seconds else 0,
        last_elapsed_s=p.avg_time_seconds,
        last_was_clean=p.last_quality >= 4,
        last_was_fail=p.last_quality < 3 and p.attempts > 0,
        last_scaffolding_step=0,
        last_reviewed_at=p.last_reviewed_at if p.last_reviewed_at > 0 else None,
        sm2_repetitions=p.repetitions,
        sm2_ease_factor=p.ease_factor,
        sm2_interval_days=p.interval_days,
        sm2_next_review_at=p.next_review_at,
    )


def _rows_to_causal_events(rows: Sequence[dict[str, Any]]) -> list[jp_memory_ai.LearningEvent]:
    return [
        jp_memory_ai.LearningEvent(
            item_type=str(r['item_type']),
            item_id=int(r['item_id']),
            group_id=str(r.get('group_id') or ''),
            outcome=str(r['outcome']),
            elapsed_seconds=(
                float(r['elapsed_seconds']) if r.get('elapsed_seconds') is not None else None
            ),
            hints_used=int(r.get('hints_used') or 0),
            jumbled_used=bool(r.get('jumbled_used')),
            wrong_guesses=int(r.get('wrong_guesses') or 0),
            close_guesses=int(r.get('close_guesses') or 0),
            scaffolding_step_reached=int(r.get('scaffolding_step_reached') or 0),
            is_retry=bool(r.get('is_retry')),
            timestamp=float(r['created_at']),
        )
        for r in rows
    ]


class JpLearningEngine:
    """High-level adaptive trainer and progress analyzer backed by JpLearningStore."""

    def __init__(self, store: jp_learning.JpLearningStore | None = None) -> None:
        self._explicit_store = store

    @property
    def store(self) -> jp_learning.JpLearningStore:
        return self._explicit_store if self._explicit_store is not None else jp_learning.default_store()

    def _build_ai_context(
        self,
        *,
        item_type: str | None = None,
    ) -> tuple[
        jp_memory_ai.MemoryPredictor,
        dict[tuple[str, int], jp_learning.LearningProgressRecord],
        dict[tuple[str, int], jp_memory_ai.ItemUserState],
        jp_memory_ai.UserGlobalState,
    ]:
        progress_map = self.store.get_progress_map(item_type=item_type)
        raw_events = self.store.get_events(item_type=item_type)
        events = _rows_to_causal_events(raw_events)
        predictor = jp_memory_ai.MemoryPredictor()
        if events:
            predictor.fit_online_calibration(events)
            item_states, global_state = jp_memory_ai.replay_states_from_events(events)
        else:
            item_states = {}
            global_state = jp_memory_ai.UserGlobalState()
        for key, prog in progress_map.items():
            if key not in item_states:
                item_states[key] = _progress_to_item_state(prog)
        return predictor, progress_map, item_states, global_state

    def _build_candidates(
        self,
        *,
        target_type: str = 'sentence',
        anilist_id: int | None = None,
        jlpt_level: int | None = None,
        exclude_keys: set[tuple[str, int]] | None = None,
        now: float | None = None,
    ) -> tuple[
        list[jp_memory_ai.CandidateItem],
        dict[tuple[str, int], dict[str, Any]],
        dict[tuple[str, int], jp_learning.LearningProgressRecord],
        jp_memory_ai.MemoryPredictor,
        jp_memory_ai.UserGlobalState,
    ]:
        current_time = time.time() if now is None else now
        predictor, progress_map, item_states, global_state = self._build_ai_context()
        excluded = exclude_keys or set()

        known_lemmas: set[str] = set()
        if target_type in {'sentence', 'mixed'}:
            all_words = self.store.list_words(limit=5000)
            for w in all_words:
                prog = progress_map.get(('word', int(w['word_id'])))
                if prog is not None and prog.mastery_score >= 0.65:
                    known_lemmas.add(str(w['lemma']))

        raw_items_by_key: dict[tuple[str, int], dict[str, Any]] = {}
        candidates: list[jp_memory_ai.CandidateItem] = []

        if target_type in {'sentence', 'mixed'}:
            for s in self.store.list_sentences(anilist_id=anilist_id, jlpt_level=jlpt_level, limit=1500):
                sid = int(s['sentence_id'])
                key = ('sentence', sid)
                raw_items_by_key[key] = s
                if key in excluded:
                    continue
                prog = progress_map.get(key)
                st = item_states.get(key)
                # Quick i+1 estimation if words are linked
                is_ip1 = False
                if known_lemmas:
                    full_s = self.store.get_sentence(sid)
                    if full_s and full_s.get('words'):
                        lemmas = {str(w['lemma']) for w in full_s['words']}
                        unknown = lemmas - known_lemmas
                        is_ip1 = len(unknown) == 1 and len(lemmas) >= 2
                candidates.append(
                    jp_memory_ai.CandidateItem(
                        item_type='sentence',
                        item_id=sid,
                        group_id=str(s.get('anilist_id') or s.get('anime_title') or 'anime'),
                        difficulty_prior=float(s.get('difficulty_prior') or 0.35),
                        is_i_plus_1=is_ip1,
                        state=st,
                        is_due_sm2=(prog is not None and prog.next_review_at <= current_time),
                    )
                )

        if target_type in {'word', 'mixed'}:
            for w in self.store.list_words(anilist_id=anilist_id, jlpt_level=jlpt_level, limit=2500):
                wid = int(w['word_id'])
                key = ('word', wid)
                raw_items_by_key[key] = w
                if key in excluded:
                    continue
                prog = progress_map.get(key)
                st = item_states.get(key)
                candidates.append(
                    jp_memory_ai.CandidateItem(
                        item_type='word',
                        item_id=wid,
                        group_id=f"jlpt_{w.get('jlpt_level') or 'x'}",
                        difficulty_prior=float(w.get('difficulty_prior') or 0.30),
                        is_i_plus_1=False,
                        state=st,
                        is_due_sm2=(prog is not None and prog.next_review_at <= current_time),
                    )
                )

        # If exclude_keys filtered everything out, fall back to full pool
        if not candidates and raw_items_by_key:
            return self._build_candidates(
                target_type=target_type,
                anilist_id=anilist_id,
                jlpt_level=jlpt_level,
                exclude_keys=set(),
                now=current_time,
            )

        return candidates, raw_items_by_key, progress_map, predictor, global_state

    def select_next_item(
        self,
        *,
        target_type: str = 'sentence',
        mode: str = 'adaptive',
        anilist_id: int | None = None,
        jlpt_level: int | None = None,
        exclude_keys: set[tuple[str, int]] | None = None,
        memory_mode: bool = False,
        now: float | None = None,
        rng: random.Random | None = None,
    ) -> SelectedDrillItem | None:
        """Select the optimal next sentence or word for training."""
        current_time = time.time() if now is None else now
        eff_mode = mode if mode in LEARNING_MODES else 'adaptive'
        candidates, raw_by_key, progress_map, predictor, gstate = self._build_candidates(
            target_type=target_type,
            anilist_id=anilist_id,
            jlpt_level=jlpt_level,
            exclude_keys=exclude_keys,
            now=current_time,
        )
        if not candidates:
            return None

        picked_cand, pred = predictor.select_for_mode(
            mode='adaptive' if eff_mode == 'ai' else eff_mode,
            candidates=candidates,
            global_state=gstate,
            now=current_time,
            rng=rng,
            focus_limit=FOCUS_POOL_SIZE,
        )
        key = (picked_cand.item_type, picked_cand.item_id)
        if picked_cand.item_type == 'sentence':
            full_data = self.store.get_sentence(picked_cand.item_id) or raw_by_key[key]
        else:
            full_data = self.store.get_word(picked_cand.item_id) or raw_by_key[key]

        return SelectedDrillItem(
            item_type=picked_cand.item_type,
            item_id=picked_cand.item_id,
            data=full_data,
            prediction=pred,
            initial_scaffolding_step=predictor.suggest_initial_scaffolding_step(
                pred, gstate, memory_mode=memory_mode
            ),
            retry_chance=predictor.suggest_retry_chance(pred),
            progress=progress_map.get(key),
        )

    def select_specific_item(
        self,
        item_type: str,
        item_id: int,
        *,
        memory_mode: bool = False,
        now: float | None = None,
    ) -> SelectedDrillItem | None:
        """Build a SelectedDrillItem directly for a chosen sentence or word ID."""
        current_time = time.time() if now is None else now
        itype = 'word' if item_type == 'word' else 'sentence'
        full_data = (
            self.store.get_word(int(item_id))
            if itype == 'word'
            else self.store.get_sentence(int(item_id))
        )
        if not full_data:
            return None

        predictor, progress_map, item_states, gstate = self._build_ai_context()
        key = (itype, int(item_id))
        prog = progress_map.get(key)
        state = item_states.get(key) or jp_memory_ai.ItemUserState()
        group_id = (
            str(full_data.get('jlpt_level') or '')
            if itype == 'word'
            else str(full_data.get('anilist_id') or '')
        )
        cand = jp_memory_ai.CandidateItem(
            item_type=itype,
            item_id=int(item_id),
            group_id=group_id,
            state=state,
            difficulty_prior=float(full_data.get('difficulty_prior') or 0.35),
        )
        pred = predictor.predict_candidates(
            candidates=[cand], global_state=gstate, now=current_time
        )[0]
        return SelectedDrillItem(
            item_type=itype,
            item_id=int(item_id),
            data=full_data,
            prediction=pred,
            initial_scaffolding_step=predictor.suggest_initial_scaffolding_step(
                pred, gstate, memory_mode=memory_mode
            ),
            retry_chance=predictor.suggest_retry_chance(pred),
            progress=prog,
        )

    def record_outcome(
        self,
        *,
        item_type: str,
        item_id: int,
        group_id: str = '',
        difficulty_prior: float = 0.35,
        drill_kind: str = 'comprehension',
        learning_mode: str = 'adaptive',
        outcome: str,
        elapsed_seconds: float | None = None,
        extra_hints_used: int = 0,
        jumbled_used: bool = False,
        wrong_guesses: int = 0,
        close_guesses: int = 0,
        scaffolding_step_reached: int = 0,
        is_immediate_retry: bool = False,
        confused_with_ids: Sequence[int] = (),
        now: float | None = None,
    ) -> LearningUpdateResult:
        """Record a study attempt, updating SM-2, mastery, Elo, streak, and AI retention."""
        current_time = time.time() if now is None else now
        quality = compute_quality(
            outcome=outcome,
            elapsed_seconds=elapsed_seconds,
            extra_hints_used=extra_hints_used,
            jumbled_used=jumbled_used,
            wrong_guesses=wrong_guesses,
            close_guesses=close_guesses,
        )

        progress_map = self.store.get_progress_map(item_type=item_type)
        prev = progress_map.get((item_type, int(item_id)))
        is_new = prev is None

        if prev is None:
            prev_reps = 0
            prev_ef = 2.5
            prev_interval = 0.0
            prev_next_review = current_time
            prev_mastery = 0.0
            attempts = 0
            wins = 0
            timeouts = 0
            give_ups = 0
            total_wrong = 0
            total_close = 0
            hints_total = 0
            jumbles_total = 0
            best_time = None
            avg_time = None
            retry_attempts = 0
            retry_wins = 0
        else:
            prev_reps = prev.repetitions
            prev_ef = prev.ease_factor
            prev_interval = prev.interval_days
            prev_next_review = prev.next_review_at
            prev_mastery = prev.mastery_score
            attempts = prev.attempts
            wins = prev.wins
            timeouts = prev.timeouts
            give_ups = prev.give_ups
            total_wrong = prev.wrong_guesses
            total_close = prev.close_guesses
            hints_total = prev.hints_used_total
            jumbles_total = prev.jumbles_used_total
            best_time = prev.best_time_seconds
            avg_time = prev.avg_time_seconds
            retry_attempts = prev.retry_attempts
            retry_wins = prev.retry_wins

        is_retry_win = is_immediate_retry and outcome == 'win'
        if is_retry_win:
            reps = prev_reps
            ef = prev_ef
            interval_days = prev_interval
            next_review_at = min(prev_next_review, current_time)
        else:
            reps, ef, interval_days, next_review_at = apply_sm2(
                prev_repetitions=prev_reps,
                prev_ease_factor=prev_ef,
                prev_interval_days=prev_interval,
                quality=quality,
                now=current_time,
            )

        attempts += 1
        if is_immediate_retry:
            retry_attempts += 1
        if outcome == 'win':
            wins += 1
            if is_retry_win:
                retry_wins += 1
            if elapsed_seconds is not None:
                best_time = elapsed_seconds if best_time is None else min(best_time, elapsed_seconds)
                avg_time = (
                    elapsed_seconds
                    if avg_time is None
                    else ((avg_time * (wins - 1)) + elapsed_seconds) / wins
                )
        elif outcome == 'timeout':
            timeouts += 1
        elif outcome == 'give_up':
            give_ups += 1

        total_wrong += max(0, wrong_guesses)
        total_close += max(0, close_guesses)
        if not is_retry_win:
            hints_total += max(0, extra_hints_used)
            jumbles_total += 1 if jumbled_used else 0

        if is_retry_win:
            mastery = prev_mastery
        else:
            eff_attempts = max(0, attempts - retry_wins)
            eff_wins = max(0, wins - retry_wins)
            mastery = compute_mastery_score(
                attempts=eff_attempts,
                wins=eff_wins,
                repetitions=reps,
                ease_factor=ef,
                hints_used_total=hints_total,
                jumbles_used_total=jumbles_total,
            )

        profile = self.store.get_profile_stats()
        cur_elo = float(profile.get('elo_rating') or 720.0)
        total_profile_attempts = int(profile.get('attempts_total') or 0) + 1
        new_elo, elo_delta = compute_jp_elo_update(
            user_elo=cur_elo,
            difficulty_prior=difficulty_prior,
            outcome=outcome,
            extra_hints_used=extra_hints_used,
            attempts_total=total_profile_attempts,
            is_retry_win=is_retry_win,
        )

        # Daily streak update (UTC date)
        today_str = datetime.fromtimestamp(current_time, tz=timezone.utc).date().isoformat()
        last_date_str = str(profile.get('last_study_date') or '')
        streak_days = int(profile.get('streak_days') or 0)
        if last_date_str != today_str:
            if last_date_str:
                try:
                    delta_days = (date.fromisoformat(today_str) - date.fromisoformat(last_date_str)).days
                    streak_days = streak_days + 1 if delta_days == 1 else 1
                except ValueError:
                    streak_days = 1
            else:
                streak_days = 1

        updated = jp_learning.LearningProgressRecord(
            item_type=item_type,
            item_id=int(item_id),
            group_id=str(group_id or (prev.group_id if prev else '')),
            repetitions=reps,
            ease_factor=ef,
            interval_days=interval_days,
            next_review_at=next_review_at,
            last_reviewed_at=current_time,
            attempts=attempts,
            wins=wins,
            timeouts=timeouts,
            give_ups=give_ups,
            wrong_guesses=total_wrong,
            close_guesses=total_close,
            hints_used_total=hints_total,
            jumbles_used_total=jumbles_total,
            best_time_seconds=best_time,
            avg_time_seconds=avg_time,
            last_quality=quality,
            mastery_score=mastery,
            retry_attempts=retry_attempts,
            retry_wins=retry_wins,
        )
        confused_csv = ','.join(
            dict.fromkeys(str(int(cid)) for cid in confused_with_ids if int(cid) != int(item_id))
        )
        event_dict = {
            'drill_kind': drill_kind,
            'learning_mode': learning_mode,
            'outcome': outcome,
            'quality': quality,
            'elapsed_seconds': elapsed_seconds,
            'hints_used': extra_hints_used,
            'jumbled_used': jumbled_used,
            'wrong_guesses': wrong_guesses,
            'close_guesses': close_guesses,
            'scaffolding_step_reached': scaffolding_step_reached,
            'is_no_hint': outcome == 'win' and extra_hints_used == 0 and not jumbled_used,
            'is_retry': is_immediate_retry,
            'confused_with_ids': confused_csv,
            'created_at': current_time,
        }
        self.store.save_progress_and_event(
            progress=updated,
            event=event_dict,
            elo_rating=new_elo,
            attempts_total=total_profile_attempts,
            study_date_iso=today_str,
            streak_days=streak_days,
        )

        pred_recall: float | None = None
        pred_hl: float | None = None
        if not is_retry_win:
            predictor, _pm, item_states, gstate = self._build_ai_context(item_type=item_type)
            st = item_states.get((item_type, int(item_id))) or _progress_to_item_state(updated)
            pred = predictor.predict_candidates(
                candidates=[
                    jp_memory_ai.CandidateItem(
                        item_type=item_type,
                        item_id=int(item_id),
                        group_id=updated.group_id,
                        difficulty_prior=difficulty_prior,
                        state=st,
                        is_due_sm2=False,
                    )
                ],
                global_state=gstate,
                now=current_time + 86400.0,
            )[0]
            pred_recall = pred.recall_prob
            pred_hl = pred.half_life_days

        return LearningUpdateResult(
            progress=updated,
            quality=quality,
            is_new_item=is_new,
            previous_mastery=prev_mastery,
            user_elo=new_elo,
            elo_delta=elo_delta,
            is_immediate_retry=is_immediate_retry,
            predicted_recall=pred_recall,
            predicted_half_life_days=pred_hl,
        )

    def get_user_summary(self, *, now: float | None = None, daily_goal: int = 20) -> UserLearningSummary:
        """Build complete analytics summary mirroring CountryLearningStore.get_user_summary."""
        current_time = time.time() if now is None else now
        sentences = self.store.list_sentences(limit=5000)
        words = self.store.list_words(limit=10000)
        archived = self.store.list_archived_episodes(limit=500)
        profile = self.store.get_profile_stats()

        predictor, progress_map, item_states, gstate = self._build_ai_context()
        all_events = self.store.get_events()

        sent_progs = [p for (t, _), p in progress_map.items() if t == 'sentence']
        word_progs = [p for (t, _), p in progress_map.items() if t == 'word']
        all_progs = list(progress_map.values())

        sentences_seen = len(sent_progs)
        sentences_mastered = sum(1 for p in sent_progs if p.mastery_score >= 0.80)
        words_seen = len(word_progs)
        words_mastered = sum(1 for p in word_progs if p.mastery_score >= 0.80)
        due_count = sum(1 for p in all_progs if p.next_review_at <= current_time)

        total_attempts = sum(p.attempts for p in all_progs)
        total_wins = sum(p.wins for p in all_progs)
        accuracy_rate = (total_wins / total_attempts) if total_attempts > 0 else 0.0
        avg_mastery = (sum(p.mastery_score for p in all_progs) / len(all_progs)) if all_progs else 0.0

        clean_wins = sum(
            1 for e in all_events
            if e.get('outcome') == 'win' and not e.get('hints_used') and not e.get('jumbled_used')
        )
        no_hint_wins = sum(1 for e in all_events if e.get('outcome') == 'win' and not e.get('hints_used'))
        win_times = [
            float(e['elapsed_seconds'])
            for e in all_events
            if e.get('outcome') == 'win' and e.get('elapsed_seconds') is not None
        ]
        avg_time = (sum(win_times) / len(win_times)) if win_times else None
        fastest_time = min(win_times) if win_times else None

        day_start = datetime.fromtimestamp(current_time, tz=timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0
        ).timestamp()
        today_reviews = self.store.count_reviews_since(day_start)

        # Group progress per watched anime
        sentences_by_anime: dict[tuple[int | None, str], list[dict[str, Any]]] = {}
        for s in sentences:
            aid = int(s['anilist_id']) if s.get('anilist_id') is not None else None
            key = (aid, str(s.get('anime_title') or 'Anime'))
            sentences_by_anime.setdefault(key, []).append(s)

        eps_by_anime: dict[int | None, set[Any]] = {}
        covers_by_anime: dict[int | None, str] = {}
        for ep in archived:
            aid = int(ep['anilist_id']) if ep.get('anilist_id') is not None else None
            eps_by_anime.setdefault(aid, set()).add(ep.get('episode_number') or ep.get('archive_key'))
            if aid is not None and ep.get('cover_url') and aid not in covers_by_anime:
                covers_by_anime[aid] = str(ep['cover_url'])
            key = (aid, str(ep.get('anime_title') or 'Anime'))
            sentences_by_anime.setdefault(key, [])

        anime_prog_list: list[AnimeLearningProgress] = []
        for (aid, title), s_list in sentences_by_anime.items():
            seen_s = 0
            mast_s = 0
            masteries: list[float] = []
            for s in s_list:
                p = progress_map.get(('sentence', int(s['sentence_id'])))
                if p is not None:
                    seen_s += 1
                    masteries.append(p.mastery_score)
                    if p.mastery_score >= 0.80:
                        mast_s += 1
            anime_prog_list.append(
                AnimeLearningProgress(
                    anilist_id=aid,
                    anime_title=title,
                    cover_url=covers_by_anime.get(aid, ''),
                    episodes_watched=len(eps_by_anime.get(aid, ())),
                    sentences_count=len(s_list),
                    seen_sentences=seen_s,
                    mastered_sentences=mast_s,
                    avg_mastery=(sum(masteries) / len(masteries)) if masteries else 0.0,
                )
            )
        anime_prog_list.sort(key=lambda a: (-a.sentences_count, -a.episodes_watched, a.anime_title))

        # AI retention forecast & at-risk items
        sent_by_id = {int(s['sentence_id']): s for s in sentences}
        word_by_id = {int(w['word_id']): w for w in words}
        predicted_avg_recall: float | None = None
        predicted_avg_hl: float | None = None
        at_risk: list[AtRiskItem] = []

        if all_progs:
            cands: list[jp_memory_ai.CandidateItem] = []
            for p in all_progs:
                key = (p.item_type, p.item_id)
                meta = sent_by_id.get(p.item_id) if p.item_type == 'sentence' else word_by_id.get(p.item_id)
                diff = float((meta or {}).get('difficulty_prior') or 0.35)
                cands.append(
                    jp_memory_ai.CandidateItem(
                        item_type=p.item_type,
                        item_id=p.item_id,
                        group_id=p.group_id,
                        difficulty_prior=diff,
                        state=item_states.get(key) or _progress_to_item_state(p),
                        is_due_sm2=(p.next_review_at <= current_time),
                    )
                )
            preds = predictor.predict_candidates(candidates=cands, global_state=gstate, now=current_time)
            if preds:
                predicted_avg_recall = sum(pr.recall_prob for pr in preds) / len(preds)
                predicted_avg_hl = sum(pr.half_life_days for pr in preds) / len(preds)
                risk_sorted = sorted(
                    preds,
                    key=lambda pr: (pr.recall_prob * 0.7 + pr.fast_recall_prob * 0.3, -pr.give_up_risk),
                )[:6]
                for pr in risk_sorted:
                    if pr.item_type == 'sentence':
                        s = sent_by_id.get(pr.item_id)
                        lbl = str((s or {}).get('ja_text') or f'Frase #{pr.item_id}')
                        sub = str((s or {}).get('anime_title') or '')
                    else:
                        w = word_by_id.get(pr.item_id)
                        lbl = str((w or {}).get('lemma') or f'Palavra #{pr.item_id}')
                        sub = str((w or {}).get('meaning_pt') or (w or {}).get('reading') or '')
                    at_risk.append(
                        AtRiskItem(
                            item_type=pr.item_type,
                            item_id=pr.item_id,
                            label=lbl,
                            sublabel=sub,
                            recall_prob=pr.recall_prob,
                            fast_recall_prob=pr.fast_recall_prob,
                            half_life_days=pr.half_life_days,
                            give_up_risk=pr.give_up_risk,
                        )
                    )

        # Confusion pairs
        conf_counts: dict[tuple[str, int, int], int] = {}
        for ev in all_events:
            raw_csv = str(ev.get('confused_with_ids') or '')
            if not raw_csv:
                continue
            itype = str(ev.get('item_type') or 'word')
            tid = int(ev['item_id'])
            for part in raw_csv.split(','):
                part = part.strip()
                if not part:
                    continue
                try:
                    cid = int(part)
                except ValueError:
                    continue
                if cid != tid:
                    k = (itype, tid, cid)
                    conf_counts[k] = conf_counts.get(k, 0) + 1
        top_confusions: list[ConfusionPair] = []
        for (itype, tid, cid), cnt in sorted(conf_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:5]:
            if itype == 'word':
                t_lbl = str((word_by_id.get(tid) or {}).get('lemma') or f'#{tid}')
                c_lbl = str((word_by_id.get(cid) or {}).get('lemma') or f'#{cid}')
            else:
                t_lbl = str((sent_by_id.get(tid) or {}).get('ja_text') or f'#{tid}')
                c_lbl = str((sent_by_id.get(cid) or {}).get('ja_text') or f'#{cid}')
            top_confusions.append(
                ConfusionPair(
                    item_type=itype,
                    target_id=tid,
                    target_label=t_lbl,
                    confused_id=cid,
                    confused_label=c_lbl,
                    count=cnt,
                )
            )

        # AI mode recommendation
        rec_mode = 'adaptive'
        rec_anime_id: int | None = None
        rec_reason = 'Pratique frases e palavras do seu histórico no modo Adaptativo IA.'
        if not sentences and not words:
            rec_mode = 'new'
            rec_reason = 'Minere um episódio do seu histórico para criar seu primeiro baralho de estudo.'
        elif due_count >= 5 or (at_risk and at_risk[0].recall_prob < 0.78):
            rec_mode = 'review'
            rec_reason = f'{due_count} itens prontos para revisão espaçada antes que a retenção caia.'
        else:
            weak_animes = [a for a in anime_prog_list if a.sentences_count > 0 and a.avg_mastery < 0.75]
            if weak_animes:
                target_a = min(weak_animes, key=lambda a: a.avg_mastery)
                rec_mode = 'focus'
                rec_anime_id = target_a.anilist_id
                rec_reason = (
                    f'Modo Foco em {target_a.anime_title} '
                    f'(maestria atual {round(target_a.avg_mastery * 100)}%).'
                )
            elif (sentences_seen + words_seen) < (len(sentences) + len(words)):
                rec_mode = 'new'
                rec_reason = 'Você tem frases e palavras inéditas (i+1) prontas para descobrir.'

        return UserLearningSummary(
            sentences_total=len(sentences),
            sentences_seen=sentences_seen,
            sentences_mastered=sentences_mastered,
            words_total=len(words),
            words_seen=words_seen,
            words_mastered=words_mastered,
            due_count=due_count,
            total_attempts=total_attempts,
            total_wins=total_wins,
            accuracy_rate=accuracy_rate,
            avg_mastery=avg_mastery,
            elo_rating=float(profile.get('elo_rating') or 720.0),
            streak_days=int(profile.get('streak_days') or 0),
            today_reviews=today_reviews,
            daily_goal=int(daily_goal),
            clean_wins=clean_wins,
            no_hint_wins=no_hint_wins,
            avg_time_seconds=avg_time,
            fastest_time_seconds=fastest_time,
            predicted_avg_recall=predicted_avg_recall,
            predicted_avg_half_life_days=predicted_avg_hl,
            anime_progress=tuple(anime_prog_list),
            at_risk_items=tuple(at_risk),
            confusion_pairs=tuple(top_confusions),
            recommended_mode=rec_mode,
            recommended_anime_id=rec_anime_id,
            recommended_reason=rec_reason,
        )

    def build_confusion_distractors(
        self,
        *,
        item_type: str,
        target_id: int,
        limit: int = 3,
    ) -> list[dict[str, Any]]:
        """Pick realistic distractor words/sentences prioritizing user's past confusions."""
        events = self.store.get_events(item_type=item_type)
        confused_counts: dict[int, int] = {}
        for ev in events:
            if int(ev['item_id']) != int(target_id):
                continue
            for raw_id in str(ev.get('confused_with_ids') or '').split(','):
                raw_id = raw_id.strip()
                if raw_id.isdigit():
                    cid = int(raw_id)
                    if cid != int(target_id):
                        confused_counts[cid] = confused_counts.get(cid, 0) + 1
        ordered_ids = [cid for cid, _ in sorted(confused_counts.items(), key=lambda x: -x[1])]

        pool = self.store.list_words(limit=200) if item_type == 'word' else self.store.list_sentences(limit=200)
        id_key = 'word_id' if item_type == 'word' else 'sentence_id'
        by_id = {int(row[id_key]): row for row in pool}
        chosen: list[dict[str, Any]] = []
        seen = {int(target_id)}
        for cid in ordered_ids:
            if cid in by_id and cid not in seen:
                chosen.append(by_id[cid])
                seen.add(cid)
            if len(chosen) >= limit:
                return chosen
        for row in pool:
            rid = int(row[id_key])
            if rid not in seen:
                chosen.append(row)
                seen.add(rid)
            if len(chosen) >= limit:
                break
        return chosen


def infer_sentence_metadata(ja_text: str, known_lemmas: set[str] | frozenset[str] = frozenset()) -> dict[str, Any]:
    """Tokenize sentence and return storage-ready tokens, furigana, romaji, and difficulty."""
    tokens = jp_tokenizer.tokenize_sentence(ja_text)
    furi, kana, romaji = jp_tokenizer.build_furigana_and_romaji(tokens)
    metrics = jp_tokenizer.estimate_sentence_metrics(tokens, known_lemmas=known_lemmas)
    return {
        'tokens': jp_tokenizer.tokens_to_storage_dicts(tokens),
        'all_tokens': tokens,
        'ja_furigana': furi,
        'reading_kana': kana,
        'romaji': romaji,
        **metrics,
    }
