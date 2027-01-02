"""Pure helpers for OP/ED/episode custom subtitle sidecar (.parts.json) files."""
from __future__ import annotations

import json
from pathlib import Path

from . import media_probe

VALID_PART_ROLES = ('op', 'ed', 'episode')


def parts_path_for(srt_path: str | Path) -> Path:
    return Path(f'{srt_path}.parts.json')


def load_subtitle_parts(srt_path: str | Path) -> dict[str, str]:
    p_path = parts_path_for(srt_path)
    if not p_path.is_file():
        return {}
    try:
        raw = json.loads(p_path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {
        str(k): str(v)
        for k, v in raw.items()
        if k in VALID_PART_ROLES and str(v).strip()
    }


def save_subtitle_parts(srt_path: str | Path, parts: dict[str, str]) -> Path:
    p_path = parts_path_for(srt_path)
    if not parts:
        p_path.unlink(missing_ok=True)
        return p_path
    p_path.parent.mkdir(parents=True, exist_ok=True)
    p_path.write_text(json.dumps(parts, ensure_ascii=False, indent=2), encoding='utf-8')
    return p_path


def delete_subtitle_parts(srt_path: str | Path) -> None:
    parts_path_for(srt_path).unlink(missing_ok=True)


def merge_subtitle_part(
    existing_parts: dict[str, str],
    role: str,
    srt_text: str,
) -> tuple[dict[str, str], str]:
    """Merge an OP/ED/episode SRT chunk without clobbering the opposite OP/ED part."""
    normalized = srt_text.strip() + '\n'
    if role in {'op', 'ed'}:
        merged_parts = {k: v for k, v in existing_parts.items() if k in {'op', 'ed'}}
        merged_parts[role] = normalized
        merged_text = media_probe.merge_srt_segments(list(merged_parts.values())) or normalized
        return merged_parts, merged_text.strip() + '\n'
    return {'episode': normalized}, normalized
