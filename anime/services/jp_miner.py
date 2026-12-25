"""Episode sentence miner: acquires/syncs Japanese subtitles, extracts clips, and stores vocab."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

from ..storage import jp_learning, settings
from . import (
    downloader,
    jp_learning_engine,
    jp_subtitles,
    jp_text,
    jp_transcriber,
    media_probe,
    subtitle_sync,
)

_SFX_ONLY_RE = re.compile(r'^[\s♪♫（(【\[][^）)\]】]*[）)\]】\s♪♫]*$')
_SPEAKER_TAG_RE = re.compile(r'(?:^|\n)\s*[（(【\[][^）)\]】\n]{1,20}[）)\]】]\s*')
_SPEAKER_COLON_RE = re.compile(r'^[^\s:：]{1,12}[:：]\s*')
_CC_SYMBOLS_RE = re.compile(r'[＜＞➡⬅｟｠≪≫♪♫]+')
_TRAILING_SFX_RE = re.compile(
    r'(?:[。｡\.．\s]+)(?:あしおと|なきごえ|わらいごえ|笑い声|泣き声|足音|地響き|じひびき|ため息|拍手)$'
)
_SPONSOR_BUMPER_RE = re.compile(r'(?:ご覧のスポンサー|提供で|お送りします)')
_MAX_SENTENCES_PER_EPISODE = 45


def clean_subtitle_dialogue(text: str) -> str:
    """Strip Japanese closed-captioning speaker tags, broadcast arrows, and SFX markers."""
    cleaned = str(text or '').strip()
    if not cleaned:
        return ''
    cleaned = _SPEAKER_TAG_RE.sub(' ', cleaned)
    cleaned = _CC_SYMBOLS_RE.sub(' ', cleaned)
    cleaned = _SPEAKER_COLON_RE.sub('', cleaned.strip())
    cleaned = re.sub(r'\s*\r?\n\s*', ' ', cleaned)
    cleaned = re.sub(r'\s{2,}', ' ', cleaned).strip()
    cleaned = _TRAILING_SFX_RE.sub('', cleaned).strip()
    return cleaned


@dataclass(frozen=True)
class MiningResult:
    archive_key: str
    source_kind: str
    sentences_saved: int
    words_linked: int
    clips_extracted: int
    sync_offset_seconds: float
    sync_confidence: float
    subtitle_cues_total: int
    thumbs_extracted: int = 0


_JP_LETTER_RE = re.compile(r'[\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FFF々]')


def _is_pedagogical_sentence(text: str) -> bool:
    cleaned = clean_subtitle_dialogue(text)
    if len(cleaned) < 3 or len(cleaned) > 65:
        return False
    if len(_JP_LETTER_RE.findall(cleaned)) < 3:
        return False
    if _SFX_ONLY_RE.match(cleaned) or _SPONSOR_BUMPER_RE.search(cleaned):
        return False
    return True


def _select_best_candidates(
    cues: Sequence[dict[str, Any]],
    *,
    known_lemmas: set[str],
    max_sentences: int = _MAX_SENTENCES_PER_EPISODE,
) -> list[dict[str, Any]]:
    """Score and select diverse, i+1-friendly anime dialogue sentences."""
    filtered: list[tuple[float, int, dict[str, Any], dict[str, Any]]] = []
    seen_texts: set[str] = set()

    for idx, cue in enumerate(cues):
        ja = clean_subtitle_dialogue(str(cue.get('text') or ''))
        if not _is_pedagogical_sentence(ja):
            continue
        norm = jp_text.normalize_answer(ja)
        if not norm or norm in seen_texts:
            continue
        seen_texts.add(norm)

        meta = jp_learning_engine.infer_sentence_metadata(ja, known_lemmas=known_lemmas)
        length = len(ja)
        score = 0.0
        if 6 <= length <= 26:
            score += 4.0
        elif length <= 38:
            score += 2.0
        if meta.get('is_i_plus_1'):
            score += 5.0
        elif 1 <= int(meta.get('unknown_words_count') or 0) <= 3:
            score += 2.5
        if str(cue.get('translation') or '').strip():
            score += 2.0
        if jp_text.contains_kanji(ja):
            score += 1.0
        filtered.append((score, idx, {**cue, 'text': ja}, meta))

    filtered.sort(key=lambda item: (-item[0], item[1]))
    chosen = filtered[:max_sentences]
    chosen.sort(key=lambda item: item[1])  # restore chronological order
    return [
        {
            **cue,
            '_meta': meta,
            '_idx': idx,
        }
        for _score, idx, cue, meta in chosen
    ]


def enforce_audio_cache_quota(
    store: jp_learning.JpLearningStore,
    *,
    limit_mb: int | None = None,
) -> int:
    """Delete oldest cached dialogue audio clips when cache size exceeds configured MB quota."""
    quota_mb = limit_mb if limit_mb is not None else settings.learning_audio_cache_limit_mb()
    max_bytes = max(10, int(quota_mb)) * 1024 * 1024
    media_root = settings.learning_media_dir()
    if not media_root.is_dir():
        return 0

    files: list[tuple[float, int, Path]] = []
    total_bytes = 0
    for path in media_root.rglob('*'):
        if not path.is_file():
            continue
        try:
            st = path.stat()
        except OSError:
            continue
        total_bytes += st.st_size
        files.append((st.st_mtime, st.st_size, path))

    if total_bytes <= max_bytes:
        return 0

    # Protect favorited sentence clips and scene thumbnails
    protected: set[str] = set()
    for s in store.list_sentences(limit=5000):
        if s.get('is_favorite'):
            if s.get('audio_clip_path'):
                protected.add(str(s['audio_clip_path']))
            if s.get('thumb_path'):
                protected.add(str(s['thumb_path']))

    files.sort(key=lambda item: item[0])
    removed = 0
    for _mtime, size, path in files:
        if total_bytes <= max_bytes:
            break
        if str(path) in protected:
            continue
        try:
            path.unlink(missing_ok=True)
            total_bytes -= size
            removed += 1
        except OSError:
            pass
    return removed


def _resolve_episode_media_source(
    ep_record: dict[str, Any],
    *,
    explicit_source: str | Path | None = None,
) -> str | Path | None:
    if explicit_source:
        return explicit_source
    local = downloader.find_existing_download(
        magnet=ep_record.get('magnet') or None,
        file_index=ep_record.get('file_index'),
        file_name=ep_record.get('episode_file') or None,
        stream_url=ep_record.get('stream_url') or None,
    )
    if local is not None:
        return local
    s_url = str(ep_record.get('stream_url') or '').strip()
    if s_url:
        return s_url
    return None


def prepare_episode_japanese_subtitles(
    ep_record: dict[str, Any],
    *,
    media_source: str | Path | None = None,
    imported_cues: Sequence[dict[str, Any]] | None = None,
    allow_online: bool = True,
    allow_transcribe: bool = False,
    on_stage: Callable[[str], None] | None = None,
) -> tuple[str, subtitle_sync.SyncResult, list[dict[str, Any]]]:
    """Acquire and synchronize Japanese cues + optional PT/EN reference cues for an episode."""
    src = _resolve_episode_media_source(ep_record, explicit_source=media_source)
    probe_data: dict[str, Any] | None = None
    ref_cues: list[dict[str, Any]] = []

    if src is not None:
        if on_stage is not None:
            on_stage('Inspecionando faixas de legenda do episódio…')
        try:
            probe_data = media_probe.probe_media(src)
        except Exception:
            probe_data = None

    tracks = (probe_data or {}).get('subtitle_tracks') or []
    ref_track = media_probe.pick_reference_subtitle_track(tracks)
    if ref_track is not None and src is not None:
        try:
            ref_cues = media_probe.extract_all_subtitle_cues(
                src, subtitle_index=int(ref_track.get('subtitle_index', 0))
            )
        except Exception:
            ref_cues = []

    if not ref_cues and allow_online:
        ref_titles = [
            ep_record.get('anime_title') or '',
            ep_record.get('romaji_title') or '',
            ep_record.get('native_title') or '',
        ]
        try:
            ref_cands = jp_subtitles.search_reference_subtitles(
                titles=ref_titles,
                episode_number=ep_record.get('episode_number'),
            )
            for rc in ref_cands[:2]:
                fetched_ref = jp_subtitles.fetch_candidate_cues(rc)
                if fetched_ref:
                    ref_cues = fetched_ref
                    break
        except Exception:
            pass

    # 1) Explicit imported cues (file/folder/MCP)
    if imported_cues:
        sync_res = (
            subtitle_sync.align_cues_to_reference(imported_cues, ref_cues)
            if ref_cues
            else subtitle_sync.SyncResult(
                cues=[
                    {
                        'start': float(c['start']),
                        'end': float(c['end']),
                        'text': str(c['text']),
                        'translation': str(c.get('translation') or ''),
                    }
                    for c in imported_cues
                ],
                offset_seconds=0.0,
                confidence=1.0,
                paired_count=0,
            )
        )
        return 'imported', sync_res, ref_cues

    # 2) Embedded Japanese track inside MKV/MP4/stream
    jp_track = media_probe.pick_japanese_subtitle_track(tracks)
    if jp_track is not None and src is not None:
        if on_stage is not None:
            on_stage('Extraindo faixa de legenda japonesa embutida…')
        try:
            jp_cues = media_probe.extract_all_subtitle_cues(
                src, subtitle_index=int(jp_track.get('subtitle_index', 0))
            )
            if jp_cues:
                sync_res = subtitle_sync.align_cues_to_reference(jp_cues, ref_cues)
                return 'embedded_jp', sync_res, ref_cues
        except Exception:
            pass

    # 3) Multi-provider online JP subtitle search + auto-sync
    if allow_online and settings.learning_auto_fetch_jp_subs():
        if on_stage is not None:
            on_stage('Buscando legendas japonesas online (Jimaku / Kitsunekko / AnimeTosho)…')
        titles = [
            ep_record.get('anime_title') or '',
            ep_record.get('romaji_title') or '',
            ep_record.get('native_title') or '',
        ]
        cands = jp_subtitles.search_all_providers(
            anilist_id=ep_record.get('anilist_id'),
            titles=titles,
            magnet=ep_record.get('magnet') or None,
            episode_number=ep_record.get('episode_number'),
        )
        for cand in cands[:4]:
            jp_cues = jp_subtitles.fetch_candidate_cues(cand)
            if not jp_cues:
                continue
            if ref_cues:
                sync_res = subtitle_sync.align_cues_to_reference(jp_cues, ref_cues)
                return f'online_{cand.provider}', sync_res, ref_cues
            if src is not None and not media_probe.is_remote_source(src):
                if on_stage is not None:
                    on_stage('Sincronizando legenda JP com áudio do episódio…')
                speech = media_probe.detect_audio_segments(src)
                sync_res = subtitle_sync.align_cues_to_audio_segments(jp_cues, speech)
                return f'online_{cand.provider}', sync_res, ref_cues
            return f'online_{cand.provider}', subtitle_sync.align_cues_to_reference(jp_cues, ()), ref_cues

    # 4) Local Whisper ASR fallback
    if allow_transcribe and src is not None:
        if ref_cues:
            asr_cues = jp_transcriber.transcribe_dialogue_windows(
                src, ref_cues, on_stage=on_stage
            )
            return 'whisper', subtitle_sync.SyncResult(
                cues=asr_cues, offset_seconds=0.0, confidence=0.85, paired_count=len(asr_cues)
            ), ref_cues
        asr_cues = jp_transcriber.transcribe_episode_audio(src, on_stage=on_stage)
        return 'whisper', subtitle_sync.SyncResult(
            cues=asr_cues, offset_seconds=0.0, confidence=0.80, paired_count=0
        ), ref_cues

    return 'none', subtitle_sync.SyncResult(cues=[], offset_seconds=0.0, confidence=0.0, paired_count=0), ref_cues


def mine_cues_into_store(
    *,
    store: jp_learning.JpLearningStore,
    ep_record: dict[str, Any],
    cues: Sequence[dict[str, Any]],
    source_kind: str,
    sync_offset_seconds: float = 0.0,
    sync_confidence: float = 1.0,
    media_source: str | Path | None = None,
    extract_clips: bool = True,
    extract_thumbs: bool = True,
    max_sentences: int = _MAX_SENTENCES_PER_EPISODE,
    on_stage: Callable[[str], None] | None = None,
) -> MiningResult:
    """Filter, tokenize, optionally extract audio clips, and persist mined sentences."""
    archive_key = str(ep_record.get('archive_key') or '')
    anilist_id = ep_record.get('anilist_id')
    anime_title = str(ep_record.get('anime_title') or 'Anime')
    ep_num = ep_record.get('episode_number')

    # Known lemmas from user progress improve i+1 sentence prioritization
    prog_map = store.get_progress_map('word')
    known_lemmas: set[str] = set()
    for w in store.list_words(limit=5000):
        p = prog_map.get(('word', int(w['word_id'])))
        if p is not None and p.mastery_score >= 0.65:
            known_lemmas.add(str(w['lemma']))

    selected = _select_best_candidates(
        cues, known_lemmas=known_lemmas, max_sentences=max_sentences
    )
    src = _resolve_episode_media_source(ep_record, explicit_source=media_source)
    clip_dir = (
        settings.learning_media_dir()
        / str(anilist_id or 'misc')
        / f"ep_{ep_num or 'x'}"
    )

    saved_count = 0
    words_linked = 0
    clips_extracted = 0
    thumbs_extracted = 0

    for pos_idx, item in enumerate(selected):
        raw_idx = int(item['_idx'])
        prev_txt = str(cues[raw_idx - 1].get('text') or '').strip() if raw_idx > 0 else ''
        next_txt = str(cues[raw_idx + 1].get('text') or '').strip() if raw_idx + 1 < len(cues) else ''
        meta = item['_meta']
        start_s = float(item.get('start') or 0.0)
        end_s = max(start_s, float(item.get('end') or start_s))

        clip_path_str = ''
        thumb_path_str = ''
        if (extract_clips or extract_thumbs) and src is not None and end_s > start_s:
            clip_hash = hashlib.sha1(
                f"{archive_key}|{start_s:.2f}|{item['text']}".encode('utf-8')
            ).hexdigest()[:12]
            if extract_clips:
                if on_stage is not None and pos_idx % 8 == 0:
                    on_stage(f'Extraindo clipes e cenas ({pos_idx + 1}/{len(selected)})…')
                clip = media_probe.extract_dialogue_clip(
                    src, start_s, end_s, clip_dir / f'clip_{clip_hash}'
                )
                if clip is not None:
                    clip_path_str = str(clip)
                    clips_extracted += 1
            if extract_thumbs:
                thumb = media_probe.extract_frame_thumbnail(
                    src, (start_s + end_s) / 2.0, clip_dir / f'thumb_{clip_hash}.jpg'
                )
                if thumb is not None:
                    thumb_path_str = str(thumb)
                    thumbs_extracted += 1

        trans_text = str(item.get('translation') or item.get('translation_pt') or '').strip()
        sentence_payload = {
            'archive_key': archive_key,
            'anilist_id': anilist_id,
            'anime_title': anime_title,
            'episode_number': ep_num,
            'start_sec': start_s,
            'end_sec': end_s,
            'ja_text': item['text'],
            'ja_furigana': str(item.get('ja_furigana') or meta['ja_furigana']),
            'reading_kana': str(item.get('reading_kana') or meta['reading_kana']),
            'romaji': str(item.get('romaji') or meta['romaji']),
            'translation_pt': str(item.get('translation_pt') or trans_text),
            'translation_en': str(item.get('translation_en') or ''),
            'context_prev': prev_txt,
            'context_next': next_txt,
            'source_kind': source_kind,
            'sync_confidence': sync_confidence,
            'audio_clip_path': clip_path_str,
            'thumb_path': thumb_path_str,
            'jlpt_level': item.get('jlpt_level') or meta['jlpt_level'],
            'difficulty_prior': float(item.get('difficulty_prior') or meta['difficulty_prior']),
            'ai_explanation': str(item.get('ai_explanation') or ''),
        }
        tokens = item.get('tokens') or meta['tokens']
        store.upsert_sentence_with_words(sentence_payload, tokens)
        saved_count += 1
        words_linked += len(tokens)

    if archive_key:
        store.update_archive_mining_status(archive_key, subtitle_status=source_kind)
    if clips_extracted > 0 or thumbs_extracted > 0:
        enforce_audio_cache_quota(store)

    return MiningResult(
        archive_key=archive_key,
        source_kind=source_kind,
        sentences_saved=saved_count,
        words_linked=words_linked,
        clips_extracted=clips_extracted,
        sync_offset_seconds=sync_offset_seconds,
        sync_confidence=sync_confidence,
        subtitle_cues_total=len(cues),
        thumbs_extracted=thumbs_extracted,
    )


def mine_episode(
    ep_record: dict[str, Any],
    *,
    store: jp_learning.JpLearningStore | None = None,
    media_source: str | Path | None = None,
    imported_cues: Sequence[dict[str, Any]] | None = None,
    allow_online: bool = True,
    allow_transcribe: bool = False,
    extract_clips: bool = True,
    extract_thumbs: bool = True,
    max_sentences: int = _MAX_SENTENCES_PER_EPISODE,
    on_stage: Callable[[str], None] | None = None,
) -> MiningResult:
    """Acquire/sync Japanese subtitles for an archived episode and mine sentences & words."""
    target_store = store or jp_learning.default_store()
    source_kind, sync_res, _ref_cues = prepare_episode_japanese_subtitles(
        ep_record,
        media_source=media_source,
        imported_cues=imported_cues,
        allow_online=allow_online,
        allow_transcribe=allow_transcribe,
        on_stage=on_stage,
    )
    if not sync_res.cues:
        archive_key = str(ep_record.get('archive_key') or '')
        if archive_key:
            target_store.update_archive_mining_status(archive_key, subtitle_status='none')
        return MiningResult(
            archive_key=archive_key,
            source_kind='none',
            sentences_saved=0,
            words_linked=0,
            clips_extracted=0,
            sync_offset_seconds=0.0,
            sync_confidence=0.0,
            subtitle_cues_total=0,
            thumbs_extracted=0,
        )

    return mine_cues_into_store(
        store=target_store,
        ep_record=ep_record,
        cues=sync_res.cues,
        source_kind=source_kind,
        sync_offset_seconds=sync_res.offset_seconds,
        sync_confidence=sync_res.confidence,
        media_source=media_source,
        extract_clips=extract_clips,
        extract_thumbs=extract_thumbs,
        max_sentences=max_sentences,
        on_stage=on_stage,
    )
