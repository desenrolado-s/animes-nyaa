"""Persistent personal anime list and per-anime favorite batches."""
from __future__ import annotations

from collections.abc import Mapping
import json
from pathlib import Path
from typing import Any

from ..services.sources.models import BatchItem, item_get


def library_path() -> Path:
    return Path.home() / '.local' / 'share' / 'anime-nyaa' / 'library.json'


def load() -> dict[str, Any]:
    try:
        value = json.loads(library_path().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {'anime': [], 'favorite_batches': {}}
    if not isinstance(value, dict):
        return {'anime': [], 'favorite_batches': {}}
    anime = value.get('anime')
    batches = value.get('favorite_batches')
    return {
        'anime': anime if isinstance(anime, list) else [],
        'favorite_batches': batches if isinstance(batches, dict) else {},
    }


def save(value: dict[str, Any]) -> None:
    path = library_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def anime_id(media: Mapping[str, Any] | None) -> str:
    value = (media or {}).get('id')
    return str(value) if value is not None else ''


def contains_anime(media: Mapping[str, Any] | None) -> bool:
    media_id = anime_id(media)
    return bool(media_id and any(anime_id(item) == media_id for item in load()['anime']))


def toggle_anime(media: Mapping[str, Any]) -> bool:
    data = load()
    media_id = anime_id(media)
    if not media_id:
        return False
    current = next((item for item in data['anime'] if anime_id(item) == media_id), None)
    if current:
        data['anime'] = [item for item in data['anime'] if anime_id(item) != media_id]
        save(data)
        return False
    saved = dict(media)
    titles = media.get('title') or {}
    saved['display_title'] = (
        media.get('display_title')
        or titles.get('english')
        or titles.get('romaji')
        or titles.get('native')
        or 'Anime sem título'
    )
    data['anime'].insert(0, saved)
    save(data)
    return True


def remove_anime(media: Mapping[str, Any] | None) -> None:
    media_id = anime_id(media)
    data = load()
    data['anime'] = [item for item in data['anime'] if anime_id(item) != media_id]
    save(data)


def update_anime_metadata(media: Mapping[str, Any]) -> None:
    """Refresh a saved anime record without changing its batch favorites."""
    media_id = anime_id(media)
    if not media_id:
        return
    data = load()
    for index, saved in enumerate(data['anime']):
        if anime_id(saved) == media_id:
            merged = dict(saved)
            merged.update(media)
            data['anime'][index] = merged
            save(data)
            return


def is_favorite_batch(
    media: Mapping[str, Any] | None,
    item: BatchItem | Mapping[str, Any] | None,
) -> bool:
    media_id = anime_id(media)
    magnet = item_get(item, 'magnet')
    return bool(media_id and magnet and any(
        batch.get('magnet') == magnet
        for batch in load()['favorite_batches'].get(media_id, [])
        if isinstance(batch, dict)
    ))


def favorite_batches(media: Mapping[str, Any] | None) -> list[BatchItem]:
    media_id = anime_id(media)
    if not media_id:
        return []
    saved = load()['favorite_batches'].get(media_id, [])
    rows: list[BatchItem] = []
    for raw in saved:
        if not isinstance(raw, dict) or not raw.get('magnet'):
            continue
        item = BatchItem.from_mapping(raw, default_title='Batch salvo')
        if not item.size:
            item.size = 'Tamanho desconhecido'
        if not item.seeders:
            item.seeders = '—'
        if not item.leechers:
            item.leechers = '—'
        if not item.downloads:
            item.downloads = '—'
        item.is_batch = True
        item.is_favorite = True
        rows.append(item)
    return rows


def toggle_favorite_batch(
    media: Mapping[str, Any] | None,
    item: BatchItem | Mapping[str, Any] | None,
) -> bool:
    media_id = anime_id(media)
    magnet = item_get(item, 'magnet')
    if not media_id or not magnet or item is None:
        return False
    data = load()
    favorites = data['favorite_batches'].setdefault(media_id, [])
    existing = next(
        (batch for batch in favorites if isinstance(batch, dict) and batch.get('magnet') == magnet),
        None,
    )
    if existing:
        data['favorite_batches'][media_id] = [
            batch for batch in favorites
            if not isinstance(batch, dict) or batch.get('magnet') != magnet
        ]
        if not data['favorite_batches'][media_id]:
            data['favorite_batches'].pop(media_id, None)
        save(data)
        return False
    batch_item = BatchItem.from_mapping(item, default_title='Batch sem título')
    batch_item.magnet = str(magnet)
    batch_item.is_favorite = True
    favorites.insert(0, batch_item.to_favorite_dict())
    save(data)
    return True
