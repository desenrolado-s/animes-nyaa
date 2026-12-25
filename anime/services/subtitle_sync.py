"""Pure-Python subtitle timestamp synchronization and bilingual cue pairing."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence


@dataclass(frozen=True)
class SyncResult:
    cues: list[dict[str, Any]]
    offset_seconds: float
    confidence: float
    paired_count: int


def _intervals_to_bins(
    intervals: Sequence[dict[str, Any]],
    *,
    step: float = 0.25,
    offset: float = 0.0,
) -> set[int]:
    bins: set[int] = set()
    for iv in intervals:
        s = max(0.0, float(iv.get('start') or 0.0) + offset)
        e = max(s + 0.05, float(iv.get('end') or s) + offset)
        b0 = int(s / step)
        b1 = int(e / step)
        for b in range(b0, min(b1 + 1, b0 + 200)):
            bins.add(b)
    return bins


def _cues_iou(
    source_intervals: Sequence[dict[str, Any]],
    target_bins: set[int],
    *,
    step: float = 0.25,
    offset: float = 0.0,
) -> float:
    src_bins = _intervals_to_bins(source_intervals, step=step, offset=offset)
    if not src_bins or not target_bins:
        return 0.0
    inter = len(src_bins & target_bins)
    union = len(src_bins | target_bins)
    return (inter / union) if union > 0 else 0.0


def _estimate_best_offset(
    source_intervals: Sequence[dict[str, Any]],
    target_intervals: Sequence[dict[str, Any]],
    *,
    max_shift_seconds: float = 180.0,
    step: float = 0.25,
) -> tuple[float, float]:
    """Estimate optimal constant shift `offset` (target ≈ source + offset) via IoU + histogram."""
    if not source_intervals or not target_intervals:
        return 0.0, 0.0

    # 1) Histogram voting on cue start differences to gather top offset hypotheses
    votes: dict[float, int] = {0.0: 1}
    src_sample = source_intervals[:180]
    tgt_sample = target_intervals[:220]
    for s in src_sample:
        s_start = float(s.get('start') or 0.0)
        for t in tgt_sample:
            diff = float(t.get('start') or 0.0) - s_start
            if abs(diff) > max_shift_seconds:
                continue
            bucket = round(diff / 0.5) * 0.5
            votes[bucket] = votes.get(bucket, 0) + 1

    top_hypotheses = [
        off for off, _ in sorted(votes.items(), key=lambda kv: (-kv[1], abs(kv[0])))[:24]
    ]
    # Include fine 0.25s neighborhood around the top 4 coarse offsets
    candidates: set[float] = {0.0}
    for off in top_hypotheses[:4]:
        for d in (-0.5, -0.25, 0.0, 0.25, 0.5):
            candidates.add(round(off + d, 2))
    candidates.update(top_hypotheses)

    target_bins = _intervals_to_bins(target_intervals, step=step, offset=0.0)
    if not target_bins:
        return 0.0, 0.0

    best_offset = 0.0
    best_iou = -1.0
    for off in sorted(candidates, key=abs):
        iou = _cues_iou(source_intervals, target_bins, step=step, offset=off)
        if iou > best_iou + 1e-4:
            best_iou = iou
            best_offset = off

    confidence = round(max(0.0, min(1.0, best_iou * 1.65)), 3)
    return best_offset, confidence


def _shift_cues(cues: Sequence[dict[str, Any]], offset: float) -> list[dict[str, Any]]:
    shifted: list[dict[str, Any]] = []
    for cue in cues:
        s = max(0.0, float(cue.get('start') or 0.0) + offset)
        e = max(s + 0.1, float(cue.get('end') or s) + offset)
        shifted.append({**cue, 'start': round(s, 3), 'end': round(e, 3)})
    return shifted


def _pair_with_reference(
    jp_cues: Sequence[dict[str, Any]],
    ref_cues: Sequence[dict[str, Any]],
    *,
    tolerance: float = 0.45,
) -> tuple[list[dict[str, Any]], int]:
    """Attach overlapping EN/PT reference translation strings onto synchronized Japanese cues."""
    paired: list[dict[str, Any]] = []
    paired_count = 0
    ref_list = sorted(ref_cues, key=lambda c: float(c.get('start') or 0.0))
    for jp in jp_cues:
        js = float(jp['start'])
        je = float(jp['end'])
        matches: list[tuple[float, str]] = []
        for ref in ref_list:
            rs = float(ref.get('start') or 0.0)
            re_ = float(ref.get('end') or rs)
            if rs > je + tolerance:
                break
            if re_ < js - tolerance:
                continue
            overlap = min(je + tolerance, re_ + tolerance) - max(js - tolerance, rs - tolerance)
            if overlap > 0:
                matches.append((overlap, str(ref.get('text') or '').strip()))
        matches.sort(key=lambda m: -m[0])
        trans_parts: list[str] = []
        for _ov, txt in matches:
            if txt and txt not in trans_parts:
                trans_parts.append(txt)
        trans = ' '.join(trans_parts[:2]).strip()
        if trans:
            paired_count += 1
        paired.append({
            'start': js,
            'end': je,
            'text': str(jp['text']).strip(),
            'translation': trans,
        })
    return paired, paired_count


def align_cues_to_reference(
    jp_cues: Sequence[dict[str, Any]],
    ref_cues: Sequence[dict[str, Any]],
) -> SyncResult:
    """Align Japanese cues to an episode's PT/EN cues, handling OP/eyecatch split offsets."""
    if not jp_cues:
        return SyncResult(cues=[], offset_seconds=0.0, confidence=0.0, paired_count=0)
    if not ref_cues:
        plain = [
            {'start': float(c['start']), 'end': float(c['end']), 'text': c['text'], 'translation': ''}
            for c in jp_cues
        ]
        return SyncResult(cues=plain, offset_seconds=0.0, confidence=0.0, paired_count=0)

    ref_bins = _intervals_to_bins(ref_cues, step=0.25, offset=0.0)
    global_offset, global_conf = _estimate_best_offset(jp_cues, ref_cues)
    synced = _shift_cues(jp_cues, global_offset)
    global_iou = _cues_iou(synced, ref_bins, step=0.25, offset=0.0)

    # Check if splitting around a mid-episode gap (OP/eyecatch cut shift) improves overall IoU
    if len(jp_cues) >= 24:
        sorted_jp = sorted(jp_cues, key=lambda c: float(c['start']))
        max_end = max(float(c['end']) for c in sorted_jp)
        mid = max_end * 0.45
        best_gap = 0.0
        for idx in range(len(sorted_jp) - 1):
            t_cur = float(sorted_jp[idx]['end'])
            t_next = float(sorted_jp[idx + 1]['start'])
            gap = t_next - t_cur
            if 0.15 * max_end <= t_next <= 0.85 * max_end and gap > best_gap:
                best_gap = gap
                mid = (t_cur + t_next) * 0.5
        first_jp = [c for c in sorted_jp if float(c['start']) < mid]
        second_jp = [c for c in sorted_jp if float(c['start']) >= mid]
        first_ref = [c for c in ref_cues if float(c['start']) < mid + global_offset + 35.0]
        second_ref = [c for c in ref_cues if float(c['start']) >= mid + global_offset - 5.0]
        if len(first_jp) >= 8 and len(second_jp) >= 8 and first_ref and second_ref:
            off1, conf1 = _estimate_best_offset(first_jp, first_ref)
            off2, conf2 = _estimate_best_offset(second_jp, second_ref)
            if abs(off2 - off1) >= 1.5:
                split_cues = _shift_cues(first_jp, off1) + _shift_cues(second_jp, off2)
                split_iou = _cues_iou(split_cues, ref_bins, step=0.25, offset=0.0)
                if split_iou > global_iou + 0.04:
                    synced = split_cues
                    global_offset = round((off1 + off2) / 2.0, 2)
                    global_conf = round(max(global_conf, min(1.0, split_iou * 1.65)), 3)

    paired, paired_count = _pair_with_reference(synced, ref_cues)
    return SyncResult(
        cues=paired,
        offset_seconds=round(global_offset, 2),
        confidence=global_conf,
        paired_count=paired_count,
    )


def align_cues_to_audio_segments(
    jp_cues: Sequence[dict[str, Any]],
    speech_segments: Sequence[dict[str, float]],
) -> SyncResult:
    """Align Japanese cues against FFmpeg silencedetect speech intervals when no text track exists."""
    if not jp_cues:
        return SyncResult(cues=[], offset_seconds=0.0, confidence=0.0, paired_count=0)
    if not speech_segments:
        plain = [
            {'start': float(c['start']), 'end': float(c['end']), 'text': c['text'], 'translation': ''}
            for c in jp_cues
        ]
        return SyncResult(cues=plain, offset_seconds=0.0, confidence=0.0, paired_count=0)

    offset, conf = _estimate_best_offset(jp_cues, speech_segments)
    synced = _shift_cues(jp_cues, offset)
    out = [
        {'start': float(c['start']), 'end': float(c['end']), 'text': c['text'], 'translation': ''}
        for c in synced
    ]
    return SyncResult(cues=out, offset_seconds=round(offset, 2), confidence=conf, paired_count=0)
