"""Feynman teaching & evaluation service for Japanese anime sentences and words.

Adapted from px-pokemon's Feynman loop for Anime Nyaa with an MCP-first workflow:
- Tasks queued as ``awaiting_ai`` can be inspected and graded by an external AI over MCP.
- Optional direct Gemini REST API grading when the user configures a Gemini API key.
- Deterministic offline concept-matching fallback works with zero network or dependencies.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Sequence
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from ..storage import jp_learning, settings
from . import jp_text

_WORD_TOKEN_RE = re.compile(r'[a-zA-Z0-9\u00c0-\u017f\u3040-\u30ff\u4e00-\u9fff]{2,}')
_STOPWORDS_PT = frozenset({
    'para', 'como', 'mais', 'muito', 'essa', 'esse', 'isso', 'este', 'esta',
    'isto', 'quando', 'onde', 'quem', 'qual', 'pelo', 'pela', 'com', 'sem',
    'uma', 'uns', 'umas', 'dos', 'das', 'nos', 'nas', 'que', 'por', 'porque',
    'significa', 'frase', 'palavra', 'japones', 'japonês', 'usar', 'anime',
})


@dataclass(frozen=True)
class FeynmanPrompt:
    task_id: int
    target_item_type: str
    target_item_id: int | None
    anilist_id: int | None
    anime_title: str
    prompt_text: str
    reference_text: str
    key_concepts: tuple[str, ...]


@dataclass(frozen=True)
class FeynmanEvaluation:
    task_id: int
    score: int
    understood: bool
    feedback: str
    evaluated_by: str
    status: str
    bonus_points: int


def points_from_score(score: int) -> int:
    """Convert a 0..50 Feynman score into XP/progress bonus points."""
    clamped = max(0, min(50, int(score)))
    if clamped >= 30:
        return 15 + clamped
    return max(5, clamped // 2)


def _extract_key_concepts(
    item_type: str,
    item: dict[str, Any],
    *,
    tokens: Sequence[dict[str, Any]] = (),
) -> tuple[str, ...]:
    concepts: list[str] = []
    if item_type == 'word':
        lemma = str(item.get('lemma') or '').strip()
        kana = str(item.get('reading') or item.get('reading_kana') or '').strip()
        romaji = str(item.get('romaji') or '').strip()
        pos = str(item.get('pos') or '').strip()
        meaning = str(item.get('meaning_pt') or item.get('meaning_en') or '').strip()
        for c in (lemma, kana, romaji, pos):
            if c and c not in concepts:
                concepts.append(c)
        for m in re.split(r'[;,/()]', meaning):
            part = m.strip()
            if len(part) >= 2 and part.lower() not in _STOPWORDS_PT and part not in concepts:
                concepts.append(part)
    else:
        trans = str(item.get('translation_pt') or item.get('translation_en') or '').strip()
        for tok in tokens:
            lemma = str(tok.get('lemma') or '').strip()
            m_pt = str(tok.get('meaning_pt') or '').strip()
            if lemma and len(lemma) >= 1 and lemma not in concepts:
                concepts.append(lemma)
            if m_pt:
                head = re.split(r'[;,/]', m_pt)[0].strip()
                if len(head) >= 2 and head not in concepts:
                    concepts.append(head)
        for word in _WORD_TOKEN_RE.findall(trans):
            low = word.lower()
            if low not in _STOPWORDS_PT and low not in {c.lower() for c in concepts}:
                concepts.append(word)
    return tuple(concepts[:10])


def create_feynman_prompt(
    *,
    target_item_type: str,
    item: dict[str, Any],
    store: jp_learning.JpLearningStore | None = None,
) -> FeynmanPrompt:
    """Create and persist an open-ended Feynman explanation prompt for a sentence or word."""
    target_store = store or jp_learning.default_store()
    itype = 'word' if str(target_item_type).strip().lower() == 'word' else 'sentence'

    if itype == 'word':
        item_id = int(item['word_id']) if item.get('word_id') is not None else None
        anilist_id = None
        anime_title = str(item.get('anime_title') or 'Vocabulário de Anime')
        lemma = str(item.get('lemma') or '').strip()
        kana = str(item.get('reading') or item.get('reading_kana') or '').strip()
        romaji = str(item.get('romaji') or '').strip()
        meaning = str(item.get('meaning_pt') or item.get('meaning_en') or '').strip()
        prompt_text = (
            f'Ensine esta palavra como se explicasse a um amigo: 「{lemma}」 '
            f'({kana} / {romaji}). O que ela significa, qual é sua classe gramatical '
            'e em que situação típica de anime você a usaria?'
        )
        reference_text = (
            f'{lemma} ({kana} / {romaji}) = {meaning or "vocabulário japonês"}.'
        )
        concepts = _extract_key_concepts('word', item)
    else:
        item_id = int(item['sentence_id']) if item.get('sentence_id') is not None else None
        anilist_id = int(item['anilist_id']) if item.get('anilist_id') is not None else None
        anime_title = str(item.get('anime_title') or 'Anime')
        ja_text = str(item.get('ja_text') or '').strip()
        kana = str(item.get('reading_kana') or '').strip()
        trans = str(item.get('translation_pt') or item.get('translation_en') or '').strip()
        tokens = item.get('words') or ()
        if not tokens and item_id is not None:
            detailed = target_store.get_sentence(item_id)
            if detailed:
                tokens = detailed.get('words') or ()
        prompt_text = (
            f'Explique com suas próprias palavras o sentido desta fala de {anime_title}: '
            f'「{ja_text}」 ({kana}). Qual é a ideia central, alguma partícula ou expressão '
            'importante e em que contexto você diria algo parecido?'
        )
        reference_text = (
            f'Fala: {ja_text} ({kana}). Significado de referência: '
            f'{trans or "interprete pelas palavras-chave da frase."}'
        )
        concepts = _extract_key_concepts('sentence', item, tokens=tokens)

    task_id = target_store.create_feynman_task(
        target_item_type=itype,
        target_item_id=item_id,
        anilist_id=anilist_id,
        anime_title=anime_title,
        prompt_text=prompt_text,
        reference_text=reference_text,
        key_concepts=concepts,
    )
    return FeynmanPrompt(
        task_id=task_id,
        target_item_type=itype,
        target_item_id=item_id,
        anilist_id=anilist_id,
        anime_title=anime_title,
        prompt_text=prompt_text,
        reference_text=reference_text,
        key_concepts=concepts,
    )


def evaluate_offline_text(
    *,
    task: dict[str, Any],
    user_answer: str,
) -> tuple[int, bool, str]:
    """Deterministically grade a user's Feynman explanation using concept & meaning overlap."""
    answer_raw = (user_answer or '').strip()
    if len(answer_raw) < 6:
        return (
            8,
            False,
            'Sua explicação ficou muito curta. Tente detalhar o significado principal '
            'e um exemplo de uso.',
        )

    answer_norm = jp_text.normalize_answer(answer_raw)
    ref_text = str(task.get('reference_text') or '')
    key_concepts = [str(c).strip() for c in (task.get('key_concepts') or ()) if str(c).strip()]

    # Build normalized matching tokens from key_concepts + reference words
    concept_hits: list[str] = []
    concept_misses: list[str] = []
    for concept in key_concepts:
        c_norm = jp_text.normalize_answer(concept)
        if not c_norm:
            continue
        if c_norm in answer_norm:
            concept_hits.append(concept)
        elif len(c_norm) >= 4 and c_norm[:4] in answer_norm:
            concept_hits.append(concept)
        else:
            concept_misses.append(concept)

    ref_words = {
        jp_text.normalize_answer(w)
        for w in _WORD_TOKEN_RE.findall(ref_text)
        if w.lower() not in _STOPWORDS_PT and len(w) >= 3
    }
    ans_words = {
        jp_text.normalize_answer(w)
        for w in _WORD_TOKEN_RE.findall(answer_raw)
        if len(w) >= 3
    }
    overlap = len(ref_words & ans_words)
    ref_ratio = (overlap / max(1, min(len(ref_words), 6))) if ref_words else 0.0
    concept_ratio = (
        len(concept_hits) / max(1, min(len(key_concepts), 4))
        if key_concepts
        else ref_ratio
    )
    combined_cov = max(concept_ratio, ref_ratio)
    depth_bonus = min(10.0, len(answer_raw) / 14.0)

    # Check if explanation mentions usage / nuance / grammar markers
    nuance_markers = (
        'particula', 'verbo', 'quando', 'contexto', 'formal', 'informal',
        'uso', 'expressao', 'passado', 'futuro', 'desejo', 'significa',
    )
    nuance_hits = sum(1 for m in nuance_markers if m in answer_norm)
    nuance_bonus = min(8.0, nuance_hits * 3.0)

    score = int(round(max(10.0, min(50.0, combined_cov * 32.0 + depth_bonus + nuance_bonus))))
    understood = score >= 30

    parts: list[str] = []
    if understood:
        parts.append(
            f'Boa explicação ({score}/50)! Você capturou a ideia principal da expressão.'
        )
    else:
        parts.append(
            f'Explicação parcial ({score}/50). Faltaram alguns pontos-chave da frase/palavra.'
        )
    if concept_hits:
        parts.append('Conceitos acertados: ' + ', '.join(concept_hits[:4]) + '.')
    if concept_misses and not understood:
        parts.append('Vale reforçar: ' + ', '.join(concept_misses[:4]) + '.')
    parts.append(f'Referência: {ref_text}')
    return score, understood, ' '.join(parts)


def evaluate_with_gemini_rest(
    *,
    task: dict[str, Any],
    user_answer: str,
    api_key: str,
    model: str = 'gemini-2.5-flash',
    timeout: int = 18,
) -> tuple[int, bool, str] | None:
    """Call Gemini REST generateContent directly if an API key is configured; else None."""
    clean_key = (api_key or '').strip()
    if not clean_key:
        return None
    clean_model = (model or 'gemini-2.5-flash').strip()
    url = (
        'https://generativelanguage.googleapis.com/v1beta/models/'
        f'{clean_model}:generateContent?key={clean_key}'
    )
    instruction = (
        'Você é um tutor paciente de língua japonesa para falantes de Português.\n'
        'Avalie a explicação do aluno (Técnica de Feynman) comparando com a referência.\n'
        'Responda APENAS JSON válido no formato:\n'
        '{"score": <inteiro 0..50>, "understood": <boolean>, "feedback": "<até 3 frases curtas em PT-BR>"}\n\n'
        f"Anime: {task.get('anime_title') or 'Anime'}\n"
        f"Pergunta feita ao aluno: {task.get('prompt_text') or ''}\n"
        f"Referência esperada: {task.get('reference_text') or ''}\n"
        f"Conceitos-chave: {', '.join(task.get('key_concepts') or ())}\n"
        f"Explicação do aluno: {user_answer}\n"
    )
    payload = json.dumps({
        'contents': [{'role': 'user', 'parts': [{'text': instruction}]}],
        'generationConfig': {
            'temperature': 0.2,
            'responseMimeType': 'application/json',
        },
    }).encode('utf-8')
    req = Request(url, data=payload, headers={'Content-Type': 'application/json'}, method='POST')
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = json.loads(resp.read().decode('utf-8', errors='replace'))
        candidates = raw.get('candidates') or []
        parts = ((candidates[0] or {}).get('content') or {}).get('parts') or []
        text = ''.join(str(p.get('text') or '') for p in parts).strip()
        if not text:
            return None
        parsed = json.loads(text)
        score = max(0, min(50, int(parsed.get('score', 0))))
        understood = bool(parsed.get('understood', score >= 30))
        feedback = str(parsed.get('feedback') or '').strip()
        if not feedback:
            return None
        return score, understood, feedback
    except (HTTPError, URLError, ValueError, IndexError, TypeError, TimeoutError):
        return None


def _find_task(store: jp_learning.JpLearningStore, task_id: int) -> dict[str, Any]:
    for row in store.list_feynman_tasks(limit=200):
        if int(row['task_id']) == int(task_id):
            return row
    raise KeyError(f'Tarefa Feynman #{task_id} não encontrada.')


def submit_answer(
    task_id: int,
    user_answer: str,
    *,
    store: jp_learning.JpLearningStore | None = None,
    prefer_gemini: bool = True,
    queue_for_mcp_if_no_api: bool = True,
) -> FeynmanEvaluation:
    """Persist user explanation and grade via Gemini (if configured), MCP queue, or offline."""
    target_store = store or jp_learning.default_store()
    cleaned = (user_answer or '').strip()
    if not cleaned:
        raise ValueError('Escreva uma explicação antes de enviar.')

    target_store.submit_feynman_user_answer(task_id, cleaned)
    task = _find_task(target_store, task_id)

    if prefer_gemini:
        creds = settings.learning_gemini_credentials()
        if creds.get('api_key'):
            gem = evaluate_with_gemini_rest(
                task=task,
                user_answer=cleaned,
                api_key=str(creds['api_key']),
                model=str(creds.get('model') or 'gemini-2.5-flash'),
            )
            if gem is not None:
                score, understood, feedback = gem
                target_store.save_feynman_evaluation(
                    task_id,
                    score=score,
                    understood=understood,
                    feedback=feedback,
                    evaluated_by='gemini',
                )
                return FeynmanEvaluation(
                    task_id=task_id,
                    score=score,
                    understood=understood,
                    feedback=feedback,
                    evaluated_by='gemini',
                    status='evaluated',
                    bonus_points=points_from_score(score),
                )

    if queue_for_mcp_if_no_api:
        return FeynmanEvaluation(
            task_id=task_id,
            score=0,
            understood=False,
            feedback=(
                'Explicação salva! Uma IA conectada via MCP pode avaliá-la com feedback '
                'personalizado, ou clique em "Avaliar localmente agora".'
            ),
            evaluated_by='pending_mcp',
            status='awaiting_ai',
            bonus_points=0,
        )

    return evaluate_offline_now(task_id, store=target_store)


def evaluate_offline_now(
    task_id: int,
    *,
    store: jp_learning.JpLearningStore | None = None,
) -> FeynmanEvaluation:
    """Grade an already-submitted Feynman task immediately using offline heuristics."""
    target_store = store or jp_learning.default_store()
    task = _find_task(target_store, task_id)
    user_answer = str(task.get('user_answer') or '').strip()
    if not user_answer:
        raise ValueError('A tarefa Feynman ainda não recebeu uma resposta do aluno.')
    score, understood, feedback = evaluate_offline_text(task=task, user_answer=user_answer)
    target_store.save_feynman_evaluation(
        task_id,
        score=score,
        understood=understood,
        feedback=feedback,
        evaluated_by='offline',
    )
    return FeynmanEvaluation(
        task_id=task_id,
        score=score,
        understood=understood,
        feedback=feedback,
        evaluated_by='offline',
        status='evaluated',
        bonus_points=points_from_score(score),
    )
