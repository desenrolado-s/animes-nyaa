"""Local Japanese ASR transcription (faster-whisper / whisper-cli / whisper) for anime audio."""
from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable, Sequence

from ..storage import settings
from . import media_probe


def transcriber_capabilities() -> dict[str, Any]:
    """Detect available local Whisper transcription backends without loading models."""
    has_faster_whisper = importlib.util.find_spec('faster_whisper') is not None
    whisper_cpp = shutil.which('whisper-cli') or shutil.which('whisper.cpp')
    whisper_cli = shutil.which('whisper')
    backend = (
        'faster_whisper'
        if has_faster_whisper
        else ('whisper_cpp' if whisper_cpp else ('whisper_cli' if whisper_cli else 'none'))
    )
    return {
        'available': backend != 'none',
        'backend': backend,
        'faster_whisper': has_faster_whisper,
        'whisper_cpp': bool(whisper_cpp),
        'whisper_cli': bool(whisper_cli),
        'preferred_model': settings.learning_whisper_model(),
    }


def _transcribe_wav_faster_whisper(wav_path: Path, model_name: str) -> list[dict[str, Any]] | None:
    if importlib.util.find_spec('faster_whisper') is None:
        return None
    try:
        from faster_whisper import WhisperModel  # type: ignore[import-not-found]

        model = WhisperModel(model_name, device='cpu', compute_type='int8')
        segs, _info = model.transcribe(str(wav_path), language='ja', vad_filter=True)
        cues: list[dict[str, Any]] = []
        for seg in segs:
            txt = str(getattr(seg, 'text', '') or '').strip()
            if not txt:
                continue
            s = max(0.0, float(getattr(seg, 'start', 0.0) or 0.0))
            e = max(s + 0.2, float(getattr(seg, 'end', s + 1.0) or (s + 1.0)))
            cues.append({'start': round(s, 3), 'end': round(e, 3), 'text': txt})
        return cues or None
    except Exception:
        return None


def _transcribe_wav_whisper_cli(
    wav_path: Path,
    model_name: str,
    *,
    timeout: int = 300,
) -> list[dict[str, Any]] | None:
    whisper_bin = shutil.which('whisper')
    if not whisper_bin:
        return None
    with tempfile.TemporaryDirectory(prefix='anime-nyaa-jp-asr-') as tmp_dir:
        cmd = [
            whisper_bin,
            str(wav_path),
            '--language', 'Japanese',
            '--model', model_name,
            '--output_format', 'json',
            '--output_dir', tmp_dir,
        ]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
            json_path = Path(tmp_dir) / f'{wav_path.stem}.json'
            if res.returncode != 0 or not json_path.is_file():
                return None
            payload = json.loads(json_path.read_text(encoding='utf-8'))
            cues: list[dict[str, Any]] = []
            for seg in payload.get('segments') or ():
                txt = str(seg.get('text') or '').strip()
                if not txt:
                    continue
                s = max(0.0, float(seg.get('start') or 0.0))
                e = max(s + 0.2, float(seg.get('end') or (s + 1.0)))
                cues.append({'start': round(s, 3), 'end': round(e, 3), 'text': txt})
            return cues or None
        except Exception:
            return None


def _transcribe_wav_whisper_cpp(
    wav_path: Path,
    model_name: str,
    *,
    timeout: int = 300,
) -> list[dict[str, Any]] | None:
    bin_path = shutil.which('whisper-cli') or shutil.which('whisper.cpp')
    if not bin_path:
        return None
    model_candidates = [
        settings.learning_data_dir() / f'ggml-{model_name}.bin',
        Path(model_name),
    ]
    model_file = next((p for p in model_candidates if p.is_file()), None)
    with tempfile.TemporaryDirectory(prefix='anime-nyaa-wcpp-') as tmp_dir:
        out_base = Path(tmp_dir) / 'transcript'
        cmd = [bin_path, '-l', 'ja', '-osrt', '-of', str(out_base), '-f', str(wav_path)]
        if model_file is not None:
            cmd.extend(['-m', str(model_file)])
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
            srt_file = Path(f'{out_base}.srt')
            if res.returncode != 0 or not srt_file.is_file():
                return None
            return media_probe.parse_srt_cues(srt_file.read_text(encoding='utf-8'), max_cues=10000)
        except Exception:
            return None


def transcribe_wav_japanese(
    wav_path: str | Path,
    *,
    model_name: str | None = None,
    timeout: int = 300,
) -> list[dict[str, Any]]:
    """Transcribe a Japanese WAV file using whichever local Whisper backend is installed."""
    target = Path(wav_path)
    if not target.is_file():
        raise FileNotFoundError(f'Arquivo de áudio não encontrado: {target}')
    model = (model_name or settings.learning_whisper_model()).strip() or 'base'

    for fn in (
        lambda: _transcribe_wav_faster_whisper(target, model),
        lambda: _transcribe_wav_whisper_cpp(target, model, timeout=timeout),
        lambda: _transcribe_wav_whisper_cli(target, model, timeout=timeout),
    ):
        cues = fn()
        if cues:
            return cues
    raise RuntimeError(
        'Nenhum motor de transcrição local encontrado (instale `faster-whisper`, `whisper-cli` '
        'ou `openai-whisper`, ou importe uma legenda .srt/.ass).'
    )


def transcribe_episode_audio(
    source: str | Path,
    *,
    start: float | None = None,
    end: float | None = None,
    model_name: str | None = None,
    on_stage: Callable[[str], None] | None = None,
    timeout: int = 360,
) -> list[dict[str, Any]]:
    """Extract episode audio and transcribe Japanese dialogue cues locally."""
    caps = transcriber_capabilities()
    if not caps['available']:
        raise RuntimeError(
            'Transcrição local indisponível: instale `faster-whisper` ou `whisper-cli` no sistema.'
        )
    ffmpeg = media_probe.find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError('ffmpeg não encontrado para extrair áudio para transcrição.')

    if on_stage is not None:
        on_stage('Extraindo faixa de áudio para transcrição japonesa…')

    with tempfile.TemporaryDirectory(prefix='anime-nyaa-transcribe-') as tmp_dir:
        wav_path = Path(tmp_dir) / 'episode_16k.wav'
        start_f = max(0.0, float(start or 0.0))
        target = str(source).strip()
        cmd = [ffmpeg, '-y', '-v', 'error', '-hide_banner', '-vn', '-sn', '-dn']
        if media_probe.is_remote_source(target):
            cmd.extend(['-probesize', '1048576', '-analyzeduration', '1000000'])
        if start is not None and start_f > 0.0:
            cmd.extend(['-ss', f'{start_f:.3f}'])
        if end is not None and float(end) > start_f:
            cmd.extend(['-t', f'{float(end) - start_f:.3f}'])
        cmd.extend(['-i', target, '-map', '0:a:0', '-ac', '1', '-ar', '16000', '-c:a', 'pcm_s16le', str(wav_path)])
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        if res.returncode != 0 or not wav_path.is_file():
            raise RuntimeError((res.stderr or 'Falha ao converter áudio para transcrição.')[-300:])

        if on_stage is not None:
            on_stage('Transcrevendo falas em japonês com Whisper…')
        cues = transcribe_wav_japanese(wav_path, model_name=model_name, timeout=timeout)
        if start_f > 0.0:
            return [
                {'start': round(c['start'] + start_f, 3), 'end': round(c['end'] + start_f, 3), 'text': c['text']}
                for c in cues
            ]
        return cues


def transcribe_dialogue_windows(
    source: str | Path,
    ref_cues: Sequence[dict[str, Any]],
    *,
    max_windows: int = 35,
    model_name: str | None = None,
    on_stage: Callable[[str], None] | None = None,
) -> list[dict[str, Any]]:
    """Transcribe targeted dialogue windows aligned with EN/PT cues for fast mining."""
    if not ref_cues:
        return transcribe_episode_audio(source, model_name=model_name, on_stage=on_stage)

    step = max(1, len(ref_cues) // max_windows)
    sampled = list(ref_cues[::step])[:max_windows]
    results: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix='anime-nyaa-win-asr-') as tmp_dir:
        tmp_root = Path(tmp_dir)
        for idx, ref in enumerate(sampled):
            if on_stage is not None and idx % 5 == 0:
                on_stage(f'Transcrevendo janela {idx + 1}/{len(sampled)}…')
            s = max(0.0, float(ref.get('start') or 0.0) - 0.15)
            e = max(s + 0.5, float(ref.get('end') or s) + 0.20)
            clip = media_probe.extract_dialogue_clip(source, s, e, tmp_root / f'win_{idx}')
            if clip is None:
                continue
            wav_target = clip
            if clip.suffix.lower() != '.wav':
                ffmpeg = media_probe.find_ffmpeg()
                if not ffmpeg:
                    continue
                wav_target = tmp_root / f'win_{idx}.wav'
                conv = subprocess.run(
                    [ffmpeg, '-y', '-v', 'error', '-i', str(clip), '-ac', '1', '-ar', '16000', str(wav_target)],
                    capture_output=True, text=True, timeout=20, check=False,
                )
                if conv.returncode != 0 or not wav_target.is_file():
                    continue
            try:
                cues = transcribe_wav_japanese(wav_target, model_name=model_name, timeout=30)
            except Exception:
                continue
            text = ' '.join(c['text'] for c in cues).strip()
            if text:
                results.append({
                    'start': round(float(ref.get('start') or 0.0), 3),
                    'end': round(float(ref.get('end') or 0.0), 3),
                    'text': text,
                    'translation': str(ref.get('text') or '').strip(),
                })
    return results
