"""Pure-Python causal HLR Memory AI predictor adapted from px-memory-ai for dynamic Japanese items."""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Iterable, Optional, Sequence


def _sigmoid(x: float) -> float:
    clamped = max(-30.0, min(30.0, float(x)))
    return 1.0 / (1.0 + math.exp(-clamped))


def _logit(p: float, eps: float = 1e-4) -> float:
    clamped = max(eps, min(1.0 - eps, float(p)))
    return math.log(clamped / (1.0 - clamped))


@dataclass(frozen=True)
class LearningEvent:
    """Chronological study attempt event for causal state reconstruction."""

    item_type: str  # 'sentence' | 'word'
    item_id: int
    group_id: str
    outcome: str  # 'win' | 'give_up' | 'timeout'
    elapsed_seconds: Optional[float]
    hints_used: int
    jumbled_used: bool
    wrong_guesses: int
    close_guesses: int
    scaffolding_step_reached: int
    is_retry: bool
    timestamp: float

    @property
    def is_clean_win(self) -> bool:
        return self.outcome == 'win' and self.hints_used == 0 and not self.jumbled_used

    @property
    def is_fast_clean_win(self) -> bool:
        return (
            self.is_clean_win
            and self.elapsed_seconds is not None
            and self.elapsed_seconds <= 12.0
        )

    @property
    def is_give_up(self) -> bool:
        return self.outcome == 'give_up'


@dataclass
class ItemUserState:
    """Causal accumulated state for a single item up to timestamp t."""

    attempts: int = 0
    wins: int = 0
    clean_wins: int = 0
    fast_wins: int = 0
    fails: int = 0
    give_ups: int = 0
    streak: int = 0
    elapsed_sum: float = 0.0
    elapsed_count: int = 0
    last_elapsed_s: Optional[float] = None
    last_was_clean: bool = False
    last_was_fail: bool = False
    last_scaffolding_step: int = 0
    last_reviewed_at: Optional[float] = None
    sm2_repetitions: int = 0
    sm2_ease_factor: float = 2.5
    sm2_interval_days: float = 0.0
    sm2_next_review_at: float = 0.0

    @property
    def avg_elapsed_s(self) -> Optional[float]:
        if self.elapsed_count <= 0:
            return None
        return self.elapsed_sum / self.elapsed_count


@dataclass
class UserGlobalState:
    """Rolling global user performance across all Japanese items."""

    attempts: int = 0
    clean_wins: int = 0
    give_ups: int = 0
    recent_clean: list[int] = field(default_factory=list)
    recent_giveup: list[int] = field(default_factory=list)


@dataclass(frozen=True)
class CandidateItem:
    """Candidate sentence or word evaluated for the next training step."""

    item_type: str
    item_id: int
    group_id: str
    difficulty_prior: float = 0.35
    is_i_plus_1: bool = False
    state: Optional[ItemUserState] = None
    is_due_sm2: bool = False


@dataclass(frozen=True)
class MemoryPrediction:
    """HLR forgetting curve prediction and selection priority for a candidate item."""

    item_type: str
    item_id: int
    recall_prob: float
    half_life_days: float
    give_up_risk: float
    fast_recall_prob: float
    item_difficulty: float
    priority_score: float


def _sm2_quality(ev: LearningEvent) -> int:
    if ev.outcome == 'win':
        fast = ev.elapsed_seconds is not None and ev.elapsed_seconds <= 12.0
        if fast and ev.hints_used == 0 and not ev.jumbled_used and ev.wrong_guesses == 0:
            return 5
        if ev.hints_used == 0 and not ev.jumbled_used and ev.wrong_guesses <= 1:
            return 4
        return 3
    if ev.outcome == 'give_up':
        return 2 if ev.close_guesses > 0 else 0
    return 2 if ev.close_guesses > 0 else 1


def update_item_state(state: ItemUserState, ev: LearningEvent) -> None:
    """Causally advance ItemUserState after observing event `ev`."""
    state.attempts += 1
    clean = ev.is_clean_win
    fast = ev.is_fast_clean_win

    if ev.outcome == 'win':
        state.wins += 1
        if not ev.is_retry:
            if clean:
                state.clean_wins += 1
                state.streak += 1
            else:
                state.streak = max(0, state.streak)
            if fast:
                state.fast_wins += 1
            if ev.elapsed_seconds is not None:
                state.elapsed_sum += ev.elapsed_seconds
                state.elapsed_count += 1
                state.last_elapsed_s = ev.elapsed_seconds
            state.last_was_clean = clean
            state.last_was_fail = False
    else:
        state.fails += 1
        if ev.outcome == 'give_up':
            state.give_ups += 1
        state.streak = 0
        state.last_was_clean = False
        state.last_was_fail = True

    state.last_scaffolding_step = ev.scaffolding_step_reached
    state.last_reviewed_at = ev.timestamp

    if not (ev.is_retry and ev.outcome == 'win'):
        q = _sm2_quality(ev)
        new_ef = max(
            1.3,
            round(state.sm2_ease_factor + (0.1 - (5 - q) * (0.08 + (5 - q) * 0.02)), 4),
        )
        if q >= 3:
            if state.sm2_repetitions == 0:
                interval = 1.0
            elif state.sm2_repetitions == 1:
                interval = 3.0
            else:
                interval = round(max(1.0, state.sm2_interval_days * new_ef), 2)
            state.sm2_repetitions += 1
        else:
            state.sm2_repetitions = 0
            interval = 0.0
        state.sm2_ease_factor = new_ef
        state.sm2_interval_days = interval
        state.sm2_next_review_at = ev.timestamp + interval * 86400.0


def update_user_global_state(gstate: UserGlobalState, ev: LearningEvent) -> None:
    gstate.attempts += 1
    if ev.is_clean_win:
        gstate.clean_wins += 1
    if ev.is_give_up:
        gstate.give_ups += 1
    gstate.recent_clean.append(1 if ev.is_clean_win else 0)
    gstate.recent_giveup.append(1 if ev.is_give_up else 0)
    if len(gstate.recent_clean) > 5:
        gstate.recent_clean.pop(0)
    if len(gstate.recent_giveup) > 5:
        gstate.recent_giveup.pop(0)


def replay_states_from_events(
    events: Sequence[LearningEvent],
) -> tuple[dict[tuple[str, int], ItemUserState], UserGlobalState]:
    """Reconstruct per-item and global states strictly causally from ordered events."""
    states: dict[tuple[str, int], ItemUserState] = {}
    gstate = UserGlobalState()
    for ev in sorted(events, key=lambda e: e.timestamp):
        st = states.setdefault((ev.item_type, ev.item_id), ItemUserState())
        update_item_state(st, ev)
        update_user_global_state(gstate, ev)
    return states, gstate


def compute_dt_days(state: Optional[ItemUserState], now: float) -> tuple[float, float]:
    if state is None or state.attempts == 0 or state.last_reviewed_at is None:
        return 0.0, 0.0
    dt_sec = max(60.0, now - state.last_reviewed_at)
    return dt_sec / 86400.0, 1.0


class MemoryPredictor:
    """Pure-Python Half-Life Regression (HLR) memory model with online user calibration."""

    def __init__(
        self,
        *,
        init_bias: float = 0.20,
        hl_bias: float = 0.90,
        giveup_bias: float = -1.35,
        fast_bias: float = -0.15,
    ) -> None:
        self.init_bias = float(init_bias)
        self.hl_bias = float(hl_bias)
        self.giveup_bias = float(giveup_bias)
        self.fast_bias = float(fast_bias)

    def fit_online_calibration(self, events: Sequence[LearningEvent]) -> None:
        """Lightly calibrate global recall & half-life biases from user's own history."""
        if len(events) < 12:
            return
        # Replay causally to compute residual between base prediction and actual clean wins
        states: dict[tuple[str, int], ItemUserState] = {}
        gstate = UserGlobalState()
        err_sum = 0.0
        n = 0
        for ev in sorted(events, key=lambda e: e.timestamp):
            if ev.is_retry:
                continue
            key = (ev.item_type, ev.item_id)
            st = states.get(key)
            cand = CandidateItem(
                item_type=ev.item_type,
                item_id=ev.item_id,
                group_id=ev.group_id,
                state=st,
            )
            pred = self._predict_one(cand, gstate, now=ev.timestamp)
            target = 1.0 if ev.is_clean_win else 0.0
            err_sum += target - pred.recall_prob
            n += 1
            if st is None:
                st = ItemUserState()
                states[key] = st
            update_item_state(st, ev)
            update_user_global_state(gstate, ev)
        if n > 0:
            mean_err = err_sum / n
            self.init_bias = max(-0.8, min(1.0, 0.20 + 1.15 * mean_err))
            self.hl_bias = max(0.15, min(1.65, 0.90 + 0.85 * mean_err))

    def _predict_one(
        self,
        cand: CandidateItem,
        global_state: UserGlobalState,
        *,
        now: float,
    ) -> MemoryPrediction:
        dt_days, is_seen = compute_dt_days(cand.state, now)
        s = cand.state or ItemUserState()

        diff = max(0.05, min(0.95, float(cand.difficulty_prior)))
        prior_logit = _logit(1.0 - diff)
        avg_elapsed = s.avg_elapsed_s if s.avg_elapsed_s is not None else 8.0
        last_elapsed = s.last_elapsed_s if s.last_elapsed_s is not None else 8.0

        r5_n = len(global_state.recent_clean)
        r5_clean = (sum(global_state.recent_clean) + 1.0) / (r5_n + 2.0)
        r5_giveup = (sum(global_state.recent_giveup) + 0.3) / (r5_n + 2.0)
        u_global_clean = (global_state.clean_wins + 2.0) / (global_state.attempts + 4.0)
        ui_clean_rate = (s.clean_wins + 1.0) / (s.attempts + 2.0)

        # Initial recall logit (p0)
        init_logit = (
            self.init_bias
            + 0.75 * prior_logit
            + 0.65 * (ui_clean_rate - 0.5)
            + 0.45 * (u_global_clean - 0.5)
            + 0.35 * (r5_clean - 0.5)
            + 0.22 * min(s.streak, 8)
            + (0.30 if s.last_was_clean else 0.0)
            - (0.55 if s.last_was_fail else 0.0)
            - 0.20 * math.log1p(s.fails)
            - 0.15 * min(3, s.last_scaffolding_step)
        )
        p0 = _sigmoid(init_logit)

        # Half-life in days (grows with clean streak and SM-2 reps, shrinks on fails/difficulty)
        log_hl = (
            self.hl_bias
            + 0.55 * min(s.streak, 8)
            + 0.42 * math.log1p(s.clean_wins)
            + 0.22 * (s.sm2_ease_factor - 2.5)
            - 0.45 * math.log1p(s.fails)
            - 0.75 * (diff - 0.35)
        )
        log_hl = max(-3.0, min(4.2, log_hl))
        half_life = math.exp(log_hl)

        eff_dt = max(1e-4, dt_days) if is_seen > 0.5 else 0.0
        decay = 2.0 ** (-eff_dt / half_life)
        recall_prob = max(1e-4, min(1.0 - 1e-4, p0 * decay))

        # Give-up risk
        gu_logit = (
            self.giveup_bias
            + 1.35 * (diff - 0.35)
            + 1.25 * r5_giveup
            + (0.85 if s.last_was_fail else 0.0)
            - 0.70 * ui_clean_rate
            - 0.25 * min(s.streak, 6)
        )
        give_up_risk = max(1e-4, min(1.0 - 1e-4, _sigmoid(gu_logit)))

        # Fast recall (fluency)
        fast_cond_logit = (
            self.fast_bias
            + 0.95 * (1.0 - min(avg_elapsed, 20.0) / 20.0)
            + 0.55 * (1.0 - min(last_elapsed, 20.0) / 20.0)
            + 0.30 * min(s.streak, 6)
            - 0.65 * diff
        )
        fast_recall_prob = max(1e-4, min(recall_prob, recall_prob * _sigmoid(fast_cond_logit)))

        # Adaptive selection priority score (from px_memory_ai)
        recent_gu_rate = (sum(global_state.recent_giveup) + 0.2) / (len(global_state.recent_giveup) + 2.0)
        frustrated = recent_gu_rate >= 0.40
        beginner = global_state.attempts < 25

        if is_seen <= 0.5:
            i_plus_1_boost = 1.4 if cand.is_i_plus_1 else 0.0
            if frustrated or beginner:
                score = 4.5 * (1.0 - diff) + 0.5 + i_plus_1_boost
            else:
                score = 3.2 - 1.4 * abs(diff - 0.35) + i_plus_1_boost
        else:
            need_recall = max(0.0, 1.0 - recall_prob)
            hesitation = max(0.0, recall_prob - fast_recall_prob) * 0.75
            due_boost = 2.0 if cand.is_due_sm2 else 0.0
            if recall_prob >= 0.94 and fast_recall_prob >= 0.88 and not cand.is_due_sm2:
                score = 0.15 + 0.5 * (1.0 - fast_recall_prob)
            else:
                score = 1.0 + 7.5 * need_recall + 3.0 * hesitation + due_boost
            if frustrated and give_up_risk > 0.45:
                score *= 0.65

        return MemoryPrediction(
            item_type=cand.item_type,
            item_id=cand.item_id,
            recall_prob=round(recall_prob, 4),
            half_life_days=round(half_life, 4),
            give_up_risk=round(give_up_risk, 4),
            fast_recall_prob=round(fast_recall_prob, 4),
            item_difficulty=round(diff, 4),
            priority_score=round(max(0.05, score), 4),
        )

    def predict_candidates(
        self,
        *,
        candidates: Sequence[CandidateItem],
        global_state: UserGlobalState,
        now: float,
    ) -> list[MemoryPrediction]:
        return [self._predict_one(cand, global_state, now=now) for cand in candidates]

    def select_for_mode(
        self,
        *,
        mode: str,
        candidates: Sequence[CandidateItem],
        global_state: UserGlobalState,
        now: float,
        rng: Optional[random.Random] = None,
        focus_limit: int = 20,
    ) -> tuple[CandidateItem, MemoryPrediction]:
        """Select next Japanese sentence or word using px-memory-ai adaptive policies."""
        if not candidates:
            raise ValueError('Nenhum candidato disponível para treino.')
        preds = self.predict_candidates(candidates=candidates, global_state=global_state, now=now)
        pairs = list(zip(candidates, preds, strict=True))
        chooser = rng or random

        recent_gu_rate = (sum(global_state.recent_giveup) + 0.2) / (len(global_state.recent_giveup) + 2.0)
        frustrated = recent_gu_rate >= 0.40

        if mode == 'focus':
            def _focus_urgency(pair: tuple[CandidateItem, MemoryPrediction]) -> tuple[float, float]:
                cand, p = pair
                unseen_bonus = 0.22 if (cand.state is None or cand.state.attempts == 0) else 0.0
                urgency = (
                    (1.0 - p.recall_prob)
                    + 0.45 * max(0.0, p.recall_prob - p.fast_recall_prob)
                    + 0.35 * p.give_up_risk
                    + unseen_bonus
                )
                return (-urgency, -p.item_difficulty)

            ordered = sorted(pairs, key=_focus_urgency)
            cohort = ordered[: min(focus_limit, len(ordered))]
            weights = [p.priority_score for _, p in cohort]
            idx = chooser.choices(range(len(cohort)), weights=weights, k=1)[0]
            return cohort[idx]

        if mode == 'new':
            unseen = [(c, p) for c, p in pairs if c.state is None or c.state.attempts == 0]
            pool = unseen if unseen else sorted(pairs, key=lambda x: x[1].recall_prob)[: max(1, len(pairs) // 4)]
            if unseen:
                beginner = global_state.attempts < 25 or frustrated
                weights = [
                    max(
                        0.1,
                        (4.5 * (1.0 - p.item_difficulty) if beginner else 3.5 - 1.5 * abs(p.item_difficulty - 0.32))
                        + (1.6 if c.is_i_plus_1 else 0.0),
                    )
                    for c, p in pool
                ]
            else:
                weights = [p.priority_score for _, p in pool]
            idx = chooser.choices(range(len(pool)), weights=weights, k=1)[0]
            return pool[idx]

        if mode == 'review':
            at_risk = [
                (c, p)
                for c, p in pairs
                if c.state is not None
                and c.state.attempts > 0
                and (p.recall_prob < 0.85 or p.fast_recall_prob < 0.78 or c.is_due_sm2)
            ]
            if at_risk:
                pool = at_risk
            else:
                seen = [(c, p) for c, p in pairs if c.state is not None and c.state.attempts > 0]
                pool = seen if seen else pairs
            weights = [p.priority_score for _, p in pool]
            idx = chooser.choices(range(len(pool)), weights=weights, k=1)[0]
            return pool[idx]

        if mode == 'hard':
            hard = [
                (c, p)
                for c, p in pairs
                if c.state is not None
                and c.state.attempts > 0
                and (
                    p.recall_prob < 0.78
                    or p.fast_recall_prob < 0.70
                    or p.give_up_risk >= 0.25
                    or c.state.fails > 0
                )
            ]
            if hard:
                pool = hard
            else:
                seen = [(c, p) for c, p in pairs if c.state is not None and c.state.attempts > 0]
                pool = seen if seen else pairs
            weights = [
                max(0.1, p.priority_score * (1.0 + p.give_up_risk + p.item_difficulty))
                for _, p in pool
            ]
            idx = chooser.choices(range(len(pool)), weights=weights, k=1)[0]
            return pool[idx]

        # 'adaptive' or 'ai'
        weights = [p.priority_score for _, p in pairs]
        idx = chooser.choices(range(len(pairs)), weights=weights, k=1)[0]
        return pairs[idx]

    @staticmethod
    def suggest_initial_scaffolding_step(
        prediction: MemoryPrediction,
        global_state: UserGlobalState,
        *,
        memory_mode: bool = False,
    ) -> int:
        """Suggest initial scaffolding (0=raw kanji/audio, 1=furigana shown) when give-up risk is high."""
        if memory_mode:
            return 0
        recent_gu = sum(global_state.recent_giveup) / max(1, len(global_state.recent_giveup))
        if (
            prediction.give_up_risk >= 0.45
            and prediction.recall_prob < 0.45
            and (recent_gu >= 0.30 or prediction.item_difficulty >= 0.45)
        ):
            return 1
        return 0

    @staticmethod
    def suggest_retry_chance(prediction: MemoryPrediction) -> float:
        """Compute adaptive [0.25, 0.70] probability to immediately re-queue a missed item."""
        base = 0.25 + 0.35 * (1.0 - prediction.recall_prob) + 0.15 * prediction.give_up_risk
        return round(max(0.25, min(0.70, base)), 4)


def build_default_global_state(attempts: int, wins: int, give_ups: int) -> UserGlobalState:
    return UserGlobalState(attempts=attempts, clean_wins=wins, give_ups=give_ups)


def is_causal_event_ready(events: Iterable[LearningEvent]) -> bool:
    return any(True for _ in events)
