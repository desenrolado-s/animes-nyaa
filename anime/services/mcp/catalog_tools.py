"""MCP tools for AniList catalog search, Nyaa releases, and batch browsing."""
from __future__ import annotations

from typing import Any

from ...storage import library
from ..metadata import anilist
from ..sources import BatchFile, BatchItem, archive, downloader, nyaa, torrent
from .helpers import _resolve_anime_media, _summarize_anime, _with_source_fields
from .schemas import UNTRUSTED_DATA_NOTICE


def search_anime(args: dict[str, Any]) -> dict[str, Any]:
    query = str(args.get('query') or '').strip()
    page = max(1, int(args.get('page') or 1))
    sort_trending = bool(args.get('sort_trending', not bool(query)))
    items, page_info = (
        anilist.trending(page=page)
        if (sort_trending or not query)
        else anilist.search(query, page=page)
    )
    return {
        'results': [_summarize_anime(m) for m in items],
        'page_info': page_info,
    }


def search_nyaa_releases(args: dict[str, Any]) -> dict[str, Any]:
    query = str(args.get('query') or '').strip()
    if not query:
        raise ValueError('Informe query para buscar releases no Nyaa.')
    category = str(args.get('category') or '1_0')
    limit = max(1, min(100, int(args.get('limit') or 15)))
    rows = nyaa.sort_releases_by_trusted(nyaa.search(query, category=category, limit=limit))
    return {
        'query': query,
        'count': len(rows),
        'untrusted_data_notice': UNTRUSTED_DATA_NOTICE,
        'releases': [row.to_dict() for row in rows],
    }


def search_batches(args: dict[str, Any]) -> dict[str, Any]:
    query = str(args.get('query') or '').strip()
    anime_id = args.get('anime_id')
    category = str(args.get('category') or '1_0')
    limit = max(1, min(100, int(args.get('limit') or 15)))
    edited = bool(args.get('edited', False))
    include_favorites = bool(args.get('include_favorites', True))

    media = _resolve_anime_media(anime_id=anime_id) if anime_id is not None else None
    favorites: list[BatchItem] = (
        library.favorite_batches(media) if (media and include_favorites) else []
    )
    fav_magnets = {f.magnet for f in favorites if f.magnet}

    view_url = nyaa.parse_view_url(query) if query else None
    archive_url = archive.parse_url(query) if (query and not view_url) else None
    searched_queries: list[str] = []
    rows: list[BatchItem] = []

    if view_url:
        searched_queries.append(view_url)
        item = nyaa.fetch_view(view_url)
        item.is_batch = True
        rows.append(item)
    elif archive_url:
        searched_queries.append(archive_url)
        item = archive.fetch_item(archive_url)
        item.is_batch = True
        rows.append(item)
    else:
        is_movie = nyaa.is_movie_media(media)
        if media is not None:
            raw_titles_dict = media.get('title')
            titles_dict: dict[str, Any] = (
                raw_titles_dict if isinstance(raw_titles_dict, dict) else {}
            )
            raw_titles = [titles_dict.get(k, '') for k in ('english', 'romaji', 'native')]
            query_sets = (
                [[query]] if (edited and query)
                else nyaa.build_batch_query_sets(raw_titles, fallback_query=query, is_movie=is_movie)
            )
        else:
            if not query:
                raise ValueError('Informe query, anime_id ou uma URL do Nyaa/Internet Archive.')
            query_sets = [[query]] if edited else nyaa.build_batch_query_sets([query])

        rows, searched_queries = nyaa.search_batches_for_queries(
            query_sets,
            category=category,
            edited=edited,
            is_movie=is_movie,
            limit=limit,
        )
        # Fallback to raw query without batch regex filter if strict batch filter found nothing
        if not rows and query and not edited:
            searched_queries.append(query)
            for res in nyaa.sort_releases_by_trusted(nyaa.search(query, category=category, limit=limit)):
                rows.append(res)

    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for fav in favorites:
        mag = fav.magnet
        entry = _with_source_fields(fav)
        entry['is_favorite'] = True
        if mag:
            seen.add(mag)
        merged.append(entry)
    for r in rows:
        mag = r.magnet
        if mag and mag in seen:
            continue
        if mag:
            seen.add(mag)
        entry = _with_source_fields(r)
        entry['is_favorite'] = bool(mag and mag in fav_magnets)
        merged.append(entry)

    return {
        'anime': _summarize_anime(media) if media else None,
        'searched_queries': searched_queries,
        'count': len(merged),
        'untrusted_data_notice': UNTRUSTED_DATA_NOTICE,
        'batches': merged,
    }


def list_batch_episodes(args: dict[str, Any]) -> dict[str, Any]:
    archive_url = str(args.get('archive_url') or '').strip()
    magnet = str(args.get('magnet') or '').strip()
    torrent_url = str(args.get('torrent_url') or '').strip() or None

    if not archive_url and magnet:
        parsed_ia = archive.parse_url(magnet)
        if parsed_ia:
            archive_url = parsed_ia

    raw_files: list[BatchFile]
    if archive_url:
        item = archive.fetch_item(archive_url)
        raw_files = list(item.archive_files)
        batch_magnet = item.magnet or archive_url
        source_type = 'archive'
    elif magnet or torrent_url:
        raw_files = torrent.list_video_files(magnet, torrent_url=torrent_url)
        batch_magnet = magnet
        source_type = 'torrent'
    else:
        raise ValueError('Informe magnet, torrent_url ou archive_url.')

    enriched: list[dict[str, Any]] = []
    for entry in raw_files:
        fname = entry.name
        ep_info = torrent.parse_episode_info(fname)
        fidx = entry.index
        s_url = entry.effective_url
        dl_path = downloader.find_existing_download(
            magnet=batch_magnet,
            file_index=fidx,
            file_name=fname,
            stream_url=s_url,
        )
        sub_path = downloader.find_custom_subtitle(
            magnet=batch_magnet,
            file_index=fidx,
            file_name=fname,
            stream_url=s_url,
        )
        enriched.append({
            'index': fidx,
            'name': fname,
            'size': entry.size,
            'size_bytes': entry.size_bytes,
            'episode_number': ep_info.episode,
            'season': ep_info.season,
            'extra': bool(ep_info.is_extra),
            'source_type': source_type,
            'source_url': str(s_url or batch_magnet or '').strip() or None,
            'stream_url': s_url,
            'magnet': batch_magnet,
            'downloaded_path': str(dl_path) if dl_path else None,
            'custom_subtitle_path': str(sub_path) if sub_path else None,
        })

    enriched.sort(key=lambda e: (
        1 if e['extra'] else 0,
        e['season'] if e['season'] is not None else 9999,
        e['episode_number'] if e['episode_number'] is not None else 9999,
        str(e['name']).lower(),
    ))
    return {
        'source_type': source_type,
        'source_url': str(batch_magnet or archive_url or '').strip() or None,
        'count': len(enriched),
        'untrusted_data_notice': UNTRUSTED_DATA_NOTICE,
        'episodes': enriched,
    }


def toggle_favorite_batch(args: dict[str, Any]) -> dict[str, Any]:
    anime_id = args.get('anime_id')
    batch_item = args.get('batch_item')
    if anime_id is None or not isinstance(batch_item, dict):
        raise ValueError('Informe anime_id e batch_item.')
    media = _resolve_anime_media(anime_id=anime_id) or {
        'id': int(anime_id),
        'title': {'english': str(args.get('anime_title') or 'Anime')},
    }
    favorited = library.toggle_favorite_batch(media, batch_item)
    return {'anime_id': int(anime_id), 'favorited': bool(favorited)}
