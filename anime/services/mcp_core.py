"""Pure-Python Model Context Protocol (MCP) server core for Anime Nyaa."""
from __future__ import annotations

import base64
from collections.abc import Callable
import json
from pathlib import Path
import shutil
import subprocess
from typing import Any

from ..storage import history, library, settings, watch_progress
from . import (
    anilist,
    app_control,
    archive,
    downloader,
    lastfm,
    media_probe,
    nyaa,
    torrent,
)

MCP_PROTOCOL_VERSION = '2025-03-26'
SERVER_NAME = 'anime-nyaa'
SERVER_VERSION = '1.4.0'
MAX_AUDIO_BASE64_BYTES = 16 * 1024 * 1024

LiveHandler = Callable[[str, dict[str, Any]], dict[str, Any]]


def _summarize_anime(media: dict[str, Any]) -> dict[str, Any]:
    titles = media.get('title') if isinstance(media.get('title'), dict) else {}
    ep_titles, _covers = anilist.streaming_episodes_metadata(media)
    return {
        'id': media.get('id'),
        'idMal': media.get('idMal'),
        'display_title': anilist.display_title(media),
        'title': {
            'english': titles.get('english'),
            'romaji': titles.get('romaji'),
            'native': titles.get('native'),
        },
        'format': media.get('format'),
        'status': media.get('status'),
        'seasonYear': media.get('seasonYear'),
        'episodes': anilist.episode_count(media),
        'averageScore': media.get('averageScore'),
        'siteUrl': media.get('siteUrl'),
        'known_episode_titles_count': len(ep_titles),
    }


def _resolve_anime_media(anime_id: Any = None, query: str | None = None) -> dict[str, Any] | None:
    if anime_id is not None:
        try:
            target_id = int(anime_id)
        except (TypeError, ValueError) as exc:
            raise ValueError(f'anime_id inválido: {anime_id}') from exc
        for saved in library.load()['anime']:
            if isinstance(saved, dict) and saved.get('id') == target_id:
                return saved
        found = anilist.media_by_id(target_id)
        if found:
            return found
    q = str(query or '').strip()
    if q:
        results, _ = anilist.search(q, page=1)
        if results:
            return results[0]
    return None


def _resolve_source(
    *,
    file_path: str | None = None,
    stream_url: str | None = None,
    magnet: str | None = None,
    file_index: int | None = None,
    file_name: str | None = None,
) -> tuple[Path | None, str | None, str | Path | None]:
    """Return (local_path, direct_url, effective_source) for an episode."""
    local_path: Path | None = None
    if file_path:
        candidate = Path(file_path).expanduser()
        if not candidate.is_file():
            raise FileNotFoundError(f'Arquivo não encontrado: {candidate}')
        local_path = candidate
    else:
        local_path = downloader.find_existing_download(
            magnet=magnet,
            file_index=file_index,
            file_name=file_name,
            stream_url=stream_url,
        )
    direct_url = str(stream_url).strip() if stream_url else None
    effective = local_path if local_path is not None else direct_url
    return local_path, direct_url, effective


def _pick_segment_window(
    probe_data: dict[str, Any] | None,
    role: str,
    start: float | None,
    end: float | None,
) -> tuple[float, float] | None:
    if start is not None and end is not None:
        s_f, e_f = max(0.0, float(start)), float(end)
        if e_f <= s_f:
            raise ValueError('O fim do segmento (end) deve ser maior que o início (start).')
        return s_f, e_f
    if probe_data:
        key = 'ed_chapter' if role == 'ed' else 'op_chapter'
        chap = probe_data.get(key)
        if isinstance(chap, dict) and chap.get('end') is not None:
            s_f = max(0.0, float(chap.get('start') or 0.0))
            e_f = float(chap['end'])
            if e_f > s_f:
                return s_f, e_f
    return None


class AnimeMcpServer:
    """Stateless JSON-RPC 2.0 MCP server exposing Anime Nyaa tools, resources, and prompts."""

    def __init__(self, live_handler: LiveHandler | None = None) -> None:
        self._live_handler = live_handler

    def _call_live(self, action: str, params: dict[str, Any] | None = None, *, timeout: float = 10.0) -> dict[str, Any] | None:
        if self._live_handler is not None:
            return self._live_handler(action, params or {})
        res = app_control.send_control_command(action, params or {}, timeout=timeout)
        if res is None:
            return None
        if not res.get('ok'):
            raise RuntimeError(res.get('error') or f'Live app error for action: {action}')
        return res.get('result') if isinstance(res.get('result'), dict) else {}

    # ------------------------------------------------------------------
    # Catalog & Batches
    # ------------------------------------------------------------------

    def _tool_search_anime(self, args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get('query') or '').strip()
        page = max(1, int(args.get('page') or 1))
        sort_trending = bool(args.get('sort_trending', not bool(query)))
        items, page_info = anilist.trending(page=page) if (sort_trending or not query) else anilist.search(query, page=page)
        return {
            'results': [_summarize_anime(m) for m in items],
            'page_info': page_info,
        }

    def _tool_search_nyaa_releases(self, args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get('query') or '').strip()
        if not query:
            raise ValueError('Informe query para buscar releases no Nyaa.')
        category = str(args.get('category') or '1_0')
        limit = max(1, min(100, int(args.get('limit') or 50)))
        rows = nyaa.sort_releases_by_trusted(nyaa.search(query, category=category, limit=limit))
        return {'query': query, 'count': len(rows), 'releases': rows}

    def _tool_search_batches(self, args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get('query') or '').strip()
        anime_id = args.get('anime_id')
        category = str(args.get('category') or '1_0')
        limit = max(1, min(100, int(args.get('limit') or 50)))
        edited = bool(args.get('edited', False))
        include_favorites = bool(args.get('include_favorites', True))

        media = _resolve_anime_media(anime_id=anime_id) if anime_id is not None else None
        favorites: list[dict[str, Any]] = library.favorite_batches(media) if (media and include_favorites) else []
        fav_magnets = {f.get('magnet') for f in favorites if f.get('magnet')}

        view_url = nyaa.parse_view_url(query) if query else None
        archive_url = archive.parse_url(query) if (query and not view_url) else None
        searched_queries: list[str] = []
        rows: list[dict[str, Any]] = []

        if view_url:
            searched_queries.append(view_url)
            item = nyaa.fetch_view(view_url)
            item['is_batch'] = True
            rows.append(item)
        elif archive_url:
            searched_queries.append(archive_url)
            item = archive.fetch_item(archive_url)
            item['is_batch'] = True
            rows.append(item)
        else:
            if media is not None:
                titles_dict = media.get('title') if isinstance(media.get('title'), dict) else {}
                raw_titles = [titles_dict.get(k, '') for k in ('english', 'romaji', 'native')]
                query_sets = [[query]] if (edited and query) else nyaa.build_batch_query_sets(raw_titles, fallback_query=query)
            else:
                if not query:
                    raise ValueError('Informe query, anime_id ou uma URL do Nyaa/Internet Archive.')
                query_sets = [[query]] if edited else nyaa.build_batch_query_sets([query])

            rows, searched_queries = nyaa.search_batches_for_queries(
                query_sets,
                category=category,
                edited=edited,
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
            mag = str(fav.get('magnet') or '')
            entry = dict(fav)
            entry['is_favorite'] = True
            if mag:
                seen.add(mag)
            merged.append(entry)
        for r in rows:
            mag = str(r.get('magnet') or '')
            if mag and mag in seen:
                continue
            if mag:
                seen.add(mag)
            entry = dict(r)
            entry['is_favorite'] = bool(mag and mag in fav_magnets)
            merged.append(entry)

        return {
            'anime': _summarize_anime(media) if media else None,
            'searched_queries': searched_queries,
            'count': len(merged),
            'batches': merged,
        }

    def _tool_list_batch_episodes(self, args: dict[str, Any]) -> dict[str, Any]:
        archive_url = str(args.get('archive_url') or '').strip()
        magnet = str(args.get('magnet') or '').strip()
        torrent_url = str(args.get('torrent_url') or '').strip() or None

        if not archive_url and magnet:
            parsed_ia = archive.parse_url(magnet)
            if parsed_ia:
                archive_url = parsed_ia

        if archive_url:
            item = archive.fetch_item(archive_url)
            raw_files = item.get('files') or []
            batch_magnet = item.get('magnet') or archive_url
            source_type = 'archive'
        elif magnet or torrent_url:
            raw_files = torrent.list_video_files(magnet, torrent_url=torrent_url)
            batch_magnet = magnet
            source_type = 'torrent'
        else:
            raise ValueError('Informe magnet, torrent_url ou archive_url.')

        enriched: list[dict[str, Any]] = []
        for entry in raw_files:
            fname = str(entry.get('name') or '')
            ep_info = torrent.parse_episode_info(fname)
            fidx = entry.get('index')
            s_url = entry.get('stream_url')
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
                'size': entry.get('size'),
                'size_bytes': entry.get('size_bytes'),
                'episode_number': ep_info.episode,
                'season': ep_info.season,
                'extra': bool(ep_info.is_extra),
                'stream_url': s_url,
                'magnet': batch_magnet,
                'source_type': source_type,
                'downloaded_path': str(dl_path) if dl_path else None,
                'custom_subtitle_path': str(sub_path) if sub_path else None,
            })

        enriched.sort(key=lambda e: (
            1 if e['extra'] else 0,
            e['season'] if e['season'] is not None else 9999,
            e['episode_number'] if e['episode_number'] is not None else 9999,
            str(e['name']).lower(),
        ))
        return {'source_type': source_type, 'count': len(enriched), 'episodes': enriched}

    def _tool_toggle_favorite_batch(self, args: dict[str, Any]) -> dict[str, Any]:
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

    # ------------------------------------------------------------------
    # OP/ED Discovery, Extraction & Subtitling
    # ------------------------------------------------------------------

    def _tool_probe_episode_media(self, args: dict[str, Any]) -> dict[str, Any]:
        local_path, direct_url, src = _resolve_source(
            file_path=args.get('file_path'),
            stream_url=args.get('stream_url'),
            magnet=args.get('magnet'),
            file_index=args.get('file_index'),
            file_name=args.get('file_name'),
        )
        if src is None:
            raise ValueError('Fonte de mídia não disponível localmente nem via stream_url HTTP. Baixe o episódio primeiro.')
        probe_data = media_probe.probe_media(src)
        recommended_sid = media_probe.pick_default_subtitle_sid(probe_data.get('subtitle_tracks'))
        themes: dict[str, Any] = {}
        anime_id = args.get('anime_id')
        ep_num = args.get('episode_number')
        if anime_id is not None and ep_num is not None:
            try:
                themes = lastfm.episode_themes_by_role(int(anime_id), int(ep_num))
            except Exception:
                themes = {}
        return {
            'source': str(src),
            'is_local': local_path is not None,
            'is_remote': media_probe.is_remote_source(src),
            'recommended_subtitle_sid': recommended_sid,
            'themes': themes,
            **probe_data,
        }

    def _tool_extract_segment_for_ai(self, args: dict[str, Any]) -> dict[str, Any]:
        role = 'ed' if str(args.get('segment_role') or 'op').lower() == 'ed' else 'op'
        role_tag = 'ED' if role == 'ed' else 'OP'
        local_path, direct_url, src = _resolve_source(
            file_path=args.get('file_path'),
            stream_url=args.get('stream_url'),
            magnet=args.get('magnet'),
            file_index=args.get('file_index'),
            file_name=args.get('file_name'),
        )
        if src is None:
            raise ValueError('Fonte de mídia indisponível. Baixe o episódio ou passe stream_url / file_path.')

        need_probe = args.get('start') is None or args.get('end') is None or args.get('subtitle_index') is None
        probe_data = media_probe.probe_media(src) if need_probe else {}
        win = _pick_segment_window(probe_data, role, args.get('start'), args.get('end'))
        if win is None:
            raise ValueError(f'Não foi possível detectar o intervalo de {role_tag}. Passe start e end em segundos.')
        start_s, end_s = win

        anime_title = str(args.get('anime_title') or '').strip()
        if not anime_title and args.get('anime_id') is not None:
            media = _resolve_anime_media(anime_id=args.get('anime_id'))
            if media:
                anime_title = anilist.display_title(media)
        if not anime_title:
            anime_title = 'Anime'

        display_name = str(args.get('file_name') or (local_path.name if local_path else Path(str(src)).name) or 'Episode')
        extract_audio = bool(args.get('extract_audio', True))
        identify_song = bool(args.get('identify_song', True))
        include_b64 = bool(args.get('include_audio_base64', False))

        audio_path: Path | None = None
        if extract_audio:
            folder = settings.downloads_directory() / downloader.sanitize_folder_name(anime_title)
            ep_stem = downloader.sanitize_filename(Path(display_name).stem)
            s_tag = media_probe.format_editable_timestamp(start_s).replace(':', 'm').replace('.', '_')
            e_tag = media_probe.format_editable_timestamp(end_s).replace(':', 'm').replace('.', '_')
            dest_wav = folder / f'{ep_stem} - {role_tag} [{s_tag}-{e_tag}].wav'
            audio_path = media_probe.extract_audio_segment(src, start_s, end_s, dest_wav)

        songrec_info: dict[str, str] | None = None
        if identify_song and audio_path is not None and media_probe.find_songrec():
            songrec_info = media_probe.identify_song_with_songrec(audio_path)

        theme_summary = ''
        if args.get('anime_id') is not None and args.get('episode_number') is not None:
            try:
                by_role = lastfm.episode_themes_by_role(int(args['anime_id']), int(args['episode_number']))
                role_theme = by_role.get(role) or {}
                if role_theme.get('track'):
                    art = str(role_theme.get('artist') or '').strip()
                    theme_summary = f"{role_theme['track']} ({art})" if art else str(role_theme['track'])
            except Exception:
                theme_summary = ''

        tracks = probe_data.get('subtitle_tracks') or []
        sub_idx = args.get('subtitle_index')
        report = media_probe.build_segment_timing_report(
            src,
            start_s,
            end_s,
            segment_role=role,
            audio_path=audio_path,
            subtitle_tracks=tracks,
            selected_sub_index=int(sub_idx) if sub_idx is not None else None,
            strict_track=sub_idx is not None,
        )
        song_label = (songrec_info or {}).get('label') or ''
        ai_prompt = media_probe.build_ai_translation_prompt(
            anime_title=anime_title,
            segment_role=role,
            theme_summary=theme_summary or None,
            songrec_song=song_label or None,
            srt_text=report.get('srt_text') or '',
            audio_filename=audio_path.name if audio_path else None,
            segment_start=start_s,
            segment_end=end_s,
        )

        audio_b64: str | None = None
        audio_mime: str | None = None
        audio_b64_omitted_reason: str | None = None
        if include_b64 and audio_path is not None and audio_path.is_file():
            size_bytes = audio_path.stat().st_size
            if size_bytes <= MAX_AUDIO_BASE64_BYTES:
                audio_b64 = base64.b64encode(audio_path.read_bytes()).decode('ascii')
                audio_mime = 'audio/x-matroska' if audio_path.suffix.lower() == '.mka' else 'audio/wav'
            else:
                audio_b64_omitted_reason = f'Audio file ({size_bytes} bytes) exceeds 16 MiB base64 limit; read directly from audio_path.'

        payload: dict[str, Any] = {
            'role': role,
            'segment_start': start_s,
            'segment_end': end_s,
            'duration': report.get('duration'),
            'start_srt': report.get('start_srt'),
            'end_srt': report.get('end_srt'),
            'recommended_subtitle_sid': media_probe.pick_default_subtitle_sid(tracks),
            'existing_sub_track': report.get('existing_sub_track'),
            'relative_cues': report.get('relative_cues'),
            'audio_segments': report.get('audio_segments'),
            'srt_template': report.get('srt_text'),
            'audio_path': str(audio_path) if audio_path else None,
            'songrec': songrec_info,
            'animethemes_summary': theme_summary or None,
            'ai_prompt': ai_prompt,
        }
        if audio_b64_omitted_reason:
            payload['audio_base64_note'] = audio_b64_omitted_reason

        result: dict[str, Any] = {'data': payload}
        if audio_b64 and audio_mime:
            result['_mcp_audio'] = {'data': audio_b64, 'mimeType': audio_mime}
        return result

    def _tool_extract_subtitle_cues(self, args: dict[str, Any]) -> dict[str, Any]:
        _local_path, _direct_url, src = _resolve_source(
            file_path=args.get('file_path'),
            stream_url=args.get('stream_url'),
            magnet=args.get('magnet'),
            file_index=args.get('file_index'),
            file_name=args.get('file_name'),
        )
        if src is None:
            raise ValueError('Fonte de mídia indisponível.')
        sub_idx = int(args.get('subtitle_index') or 0)
        start = float(args['start']) if args.get('start') is not None else None
        end = float(args['end']) if args.get('end') is not None else None
        cues = media_probe.extract_subtitle_cues(src, subtitle_index=sub_idx, start=start, end=end)
        return {
            'subtitle_index': sub_idx,
            'count': len(cues),
            'cues': cues,
            'srt_text': media_probe.cues_to_srt(cues),
        }

    def _tool_apply_custom_subtitle(self, args: dict[str, Any]) -> dict[str, Any]:
        raw_text = media_probe.sanitize_ai_srt_response(str(args.get('srt_text') or '')).strip()
        if not raw_text:
            raise ValueError('srt_text vazio após limpeza.')
        role = str(args.get('segment_role') or 'ed').lower()
        if role not in {'op', 'ed', 'episode'}:
            raise ValueError("segment_role deve ser 'op', 'ed' ou 'episode'.")

        magnet = args.get('magnet')
        file_index = int(args['file_index']) if args.get('file_index') is not None else None
        file_name = args.get('file_name')
        stream_url = args.get('stream_url')
        if not (stream_url or (magnet and (file_index is not None or file_name)) or file_name):
            raise ValueError('Informe identificadores do episódio (stream_url, ou magnet + file_index/file_name).')

        anime_title = str(args.get('anime_title') or '').strip()
        if not anime_title and args.get('anime_id') is not None:
            media = _resolve_anime_media(anime_id=args.get('anime_id'))
            if media:
                anime_title = anilist.display_title(media)
        anime_title = anime_title or 'Anime'
        ep_label = str(file_name or Path(str(stream_url or 'Episode')).name)

        dl_hash = downloader.episode_download_hash(
            magnet=magnet,
            file_index=file_index,
            file_name=file_name,
            stream_url=stream_url,
        )
        srt_path = downloader.find_custom_subtitle(
            magnet=magnet,
            file_index=file_index,
            file_name=file_name,
            stream_url=stream_url,
        ) or downloader.build_custom_subtitle_path(anime_title, ep_label, dl_hash, fallback_title=anime_title)

        start = float(args['start']) if args.get('start') is not None else None
        end = float(args['end']) if args.get('end') is not None else None
        subtitle_sid = int(args['subtitle_sid']) if args.get('subtitle_sid') is not None else None

        # Auto-resolve OP/ED chapter window and default embedded sid when available
        if role in {'op', 'ed'} and ((args.get('auto_shift', True) and start is None) or subtitle_sid is None):
            local_path, _direct_url, src = _resolve_source(
                file_path=args.get('file_path'),
                stream_url=stream_url,
                magnet=magnet,
                file_index=file_index,
                file_name=file_name,
            )
            if src is not None and (local_path is not None or start is None or subtitle_sid is None):
                try:
                    probe_data = media_probe.probe_media(src)
                except Exception:
                    probe_data = {}
                if start is None and end is None:
                    win = _pick_segment_window(probe_data, role, None, None)
                    if win:
                        start, end = win
                if subtitle_sid is None:
                    subtitle_sid = media_probe.pick_default_subtitle_sid(probe_data.get('subtitle_tracks'))

        final_text = raw_text
        shifted_by = 0.0
        if args.get('auto_shift', True) and start is not None:
            seg_end = end if end is not None else (start + 150.0)
            if media_probe.should_shift_relative_srt(raw_text, start, seg_end, explicit_relative=False):
                shifted_by = start
                final_text = media_probe.shift_srt_timestamps(raw_text, start)

        parts_path = Path(f'{srt_path}.parts.json')
        parts: dict[str, str] = {}
        if parts_path.is_file():
            try:
                loaded = json.loads(parts_path.read_text(encoding='utf-8'))
                if isinstance(loaded, dict):
                    parts = {k: str(v) for k, v in loaded.items() if k in {'op', 'ed', 'episode'} and str(v).strip()}
            except (OSError, json.JSONDecodeError):
                parts = {}

        if role in {'op', 'ed'}:
            merged_parts = {k: v for k, v in parts.items() if k in {'op', 'ed'}}
            merged_parts[role] = final_text.strip() + '\n'
            merged_text = media_probe.merge_srt_segments(list(merged_parts.values())) or (final_text.strip() + '\n')
        else:
            merged_parts = {'episode': final_text.strip() + '\n'}
            merged_text = final_text.strip() + '\n'

        srt_path.parent.mkdir(parents=True, exist_ok=True)
        srt_path.write_text(merged_text.strip() + '\n', encoding='utf-8')
        parts_path.write_text(json.dumps(merged_parts, ensure_ascii=False, indent=2), encoding='utf-8')

        ep_num = int(args['episode_number']) if args.get('episode_number') is not None else torrent.episode_number(ep_label)
        downloader.register_custom_subtitle(
            srt_path,
            magnet=magnet,
            file_index=file_index,
            file_name=file_name,
            stream_url=stream_url,
            anime_id=args.get('anime_id'),
            episode_number=ep_num,
            source_type='archive' if stream_url else 'torrent',
            subtitle_sid=subtitle_sid,
        )
        self._call_live('refresh_ui', {})
        return {
            'srt_path': str(srt_path),
            'parts_active': list(merged_parts.keys()),
            'shifted_by_seconds': shifted_by,
            'subtitle_sid': subtitle_sid,
            'is_overlay': downloader.is_segment_custom_subtitle(srt_path),
        }

    def _tool_get_custom_subtitle_status(self, args: dict[str, Any]) -> dict[str, Any]:
        rec = downloader.find_custom_subtitle_record(
            magnet=args.get('magnet'),
            file_index=args.get('file_index'),
            file_name=args.get('file_name'),
            stream_url=args.get('stream_url'),
        )
        if rec is None:
            return {'attached': False}
        srt_path, meta = rec
        parts_path = Path(f'{srt_path}.parts.json')
        parts_keys: list[str] = []
        if parts_path.is_file():
            try:
                loaded = json.loads(parts_path.read_text(encoding='utf-8'))
                if isinstance(loaded, dict):
                    parts_keys = [k for k in ('op', 'ed', 'episode') if str(loaded.get(k) or '').strip()]
            except (OSError, json.JSONDecodeError):
                pass
        return {
            'attached': True,
            'srt_path': str(srt_path),
            'parts': parts_keys,
            'is_overlay': downloader.is_segment_custom_subtitle(srt_path),
            'subtitle_sid': meta.get('subtitle_sid'),
            'srt_preview': srt_path.read_text(encoding='utf-8', errors='replace')[:4000],
        }

    def _tool_remove_custom_subtitle(self, args: dict[str, Any]) -> dict[str, Any]:
        rec = downloader.find_custom_subtitle_record(
            magnet=args.get('magnet'),
            file_index=args.get('file_index'),
            file_name=args.get('file_name'),
            stream_url=args.get('stream_url'),
        )
        if rec is not None:
            Path(f'{rec[0]}.parts.json').unlink(missing_ok=True)
        removed = downloader.remove_custom_subtitle(
            magnet=args.get('magnet'),
            file_index=args.get('file_index'),
            file_name=args.get('file_name'),
            stream_url=args.get('stream_url'),
            delete_file=bool(args.get('delete_file', True)),
        )
        if removed:
            self._call_live('refresh_ui', {})
        return {'removed': bool(removed)}

    # ------------------------------------------------------------------
    # Downloads, Library, Progress & History
    # ------------------------------------------------------------------

    def _tool_download_episode(self, args: dict[str, Any]) -> dict[str, Any]:
        magnet = args.get('magnet')
        file_index = int(args['file_index']) if args.get('file_index') is not None else None
        file_name = str(args.get('file_name') or '').strip()
        stream_url = str(args.get('stream_url') or '').strip() or None
        if not file_name:
            raise ValueError('Informe file_name para salvar o episódio.')

        existing = downloader.find_existing_download(
            magnet=magnet,
            file_index=file_index,
            file_name=file_name,
            stream_url=stream_url,
        )
        if existing is not None:
            return {'status': 'already_downloaded', 'path': str(existing)}

        anime_title = str(args.get('anime_title') or '').strip()
        if not anime_title and args.get('anime_id') is not None:
            media = _resolve_anime_media(anime_id=args.get('anime_id'))
            if media:
                anime_title = anilist.display_title(media)
        anime_title = anime_title or 'Anime'

        if args.get('background', True):
            live_res = self._call_live('start_download', {
                'magnet': magnet,
                'file_index': file_index,
                'file_name': file_name,
                'stream_url': stream_url,
                'anime_title': anime_title,
                'anime_id': args.get('anime_id'),
                'episode_number': args.get('episode_number'),
            })
            if live_res is not None:
                return live_res

        dl_hash = downloader.episode_download_hash(
            magnet=magnet, file_index=file_index, file_name=file_name, stream_url=stream_url,
        )
        dest_path = downloader.build_download_path(anime_title, file_name, dl_hash, fallback_title=anime_title)
        if stream_url:
            final_path = downloader.download_http_file(stream_url, dest_path)
        elif magnet:
            final_path = downloader.download_torrent_file(magnet, file_index, dest_path)
        else:
            raise ValueError('Informe stream_url ou magnet para baixar o episódio.')
        downloader.register_download(
            final_path,
            magnet=magnet,
            file_index=file_index,
            file_name=file_name,
            stream_url=stream_url,
            anime_id=args.get('anime_id'),
            episode_number=args.get('episode_number'),
            source_type='archive' if stream_url else 'torrent',
        )
        self._call_live('refresh_ui', {})
        return {'status': 'completed', 'path': str(final_path)}

    def _tool_list_downloads(self, _args: dict[str, Any]) -> dict[str, Any]:
        live_state = self._call_live('get_state', {})
        index_path = downloader.downloads_index_path()
        saved: list[dict[str, Any]] = []
        seen_paths: set[str] = set()
        if index_path.is_file():
            try:
                raw = json.loads(index_path.read_text(encoding='utf-8'))
                if isinstance(raw, dict):
                    for entry in raw.values():
                        if isinstance(entry, dict) and entry.get('path') and entry['path'] not in seen_paths:
                            if Path(entry['path']).is_file():
                                seen_paths.add(entry['path'])
                                saved.append(entry)
            except (OSError, json.JSONDecodeError):
                pass
        return {
            'downloads_directory': str(settings.downloads_directory()),
            'active_downloads': (live_state or {}).get('active_downloads', []),
            'saved_downloads': saved,
        }

    def _tool_get_library_list(self, _args: dict[str, Any]) -> dict[str, Any]:
        items = library.load()['anime']
        return {'count': len(items), 'anime': [_summarize_anime(m) for m in items if isinstance(m, dict)]}

    def _tool_set_library_anime(self, args: dict[str, Any]) -> dict[str, Any]:
        media = _resolve_anime_media(anime_id=args.get('anime_id'), query=args.get('query'))
        if media is None:
            raise ValueError('Anime não encontrado no AniList.')
        desired = bool(args.get('in_list', True))
        already = library.contains_anime(media)
        if desired and not already:
            library.toggle_anime(media)
        elif not desired and already:
            library.remove_anime(media)
        self._call_live('refresh_ui', {})
        return {'anime': _summarize_anime(media), 'in_list': library.contains_anime(media)}

    def _tool_get_watch_progress(self, args: dict[str, Any]) -> dict[str, Any]:
        anime_id = args.get('anime_id')
        watched = sorted(watch_progress.watched_episodes(int(anime_id))) if anime_id is not None else []
        resume = watch_progress.get_resume_position(
            anime_id=anime_id,
            episode_number=args.get('episode_number'),
            magnet=args.get('magnet'),
            file_index=args.get('file_index'),
            stream_url=args.get('stream_url'),
        )
        return {
            'anime_id': anime_id,
            'watched_episodes': watched,
            'resume_position': resume,
        }

    def _tool_set_episode_watched(self, args: dict[str, Any]) -> dict[str, Any]:
        anime_id = args.get('anime_id')
        nums = args.get('episode_numbers')
        if anime_id is None or not isinstance(nums, list) or not nums:
            raise ValueError('Informe anime_id e episode_numbers (lista de inteiros).')
        watched = bool(args.get('watched', True))
        watch_progress.set_watched(int(anime_id), [int(n) for n in nums], watched)
        self._call_live('refresh_ui', {})
        return {
            'anime_id': int(anime_id),
            'watched_episodes': sorted(watch_progress.watched_episodes(int(anime_id))),
        }

    def _tool_get_history(self, args: dict[str, Any]) -> dict[str, Any]:
        limit = max(1, min(100, int(args.get('limit') or 30)))
        rows = history.load()
        return {'total': len(rows), 'history': rows[:limit]}

    # ------------------------------------------------------------------
    # Live App & mpv Playback Control
    # ------------------------------------------------------------------

    def _tool_get_app_state(self, _args: dict[str, Any]) -> dict[str, Any]:
        live_state = self._call_live('get_state', {})
        if live_state is None:
            return {
                'gui_running': False,
                'mcp_http_enabled': settings.mcp_http_enabled(),
                'mcp_http_port': settings.mcp_http_port(),
            }
        return {'gui_running': True, **live_state}

    def _tool_open_anime_in_app(self, args: dict[str, Any]) -> dict[str, Any]:
        media = _resolve_anime_media(anime_id=args.get('anime_id'), query=args.get('query'))
        if media is None:
            raise ValueError('Informe um anime_id válido ou query que corresponda a um anime.')
        live_res = self._call_live('open_anime', {
            'media': media,
            'tab': args.get('tab'),
            'episode_number': args.get('episode_number'),
        })
        if live_res is None:
            raise RuntimeError('A janela gráfica do Anime Nyaa não está aberta no momento.')
        return {'opened': _summarize_anime(media), **live_res}

    def _tool_play_episode(self, args: dict[str, Any]) -> dict[str, Any]:
        play_params = {
            'file_path': args.get('file_path'),
            'stream_url': args.get('stream_url'),
            'magnet': args.get('magnet'),
            'file_index': args.get('file_index'),
            'file_name': args.get('file_name'),
            'episode_number': args.get('episode_number'),
            'anime_id': args.get('anime_id'),
            'anime_title': args.get('anime_title'),
            'subtitle_sid': args.get('subtitle_sid'),
            'use_local': bool(args.get('use_local', True)),
        }
        live_res = self._call_live('play_episode', play_params)
        if live_res is not None:
            return {'launched_in': 'gui_app', **live_res}

        # Headless fallback when GUI app is not open (local file or direct stream_url)
        _local_path, direct_url, src = _resolve_source(
            file_path=args.get('file_path'),
            stream_url=args.get('stream_url'),
            magnet=args.get('magnet'),
            file_index=args.get('file_index'),
            file_name=args.get('file_name'),
        )
        if src is None:
            raise RuntimeError('Abra o app Anime Nyaa para reproduzir streams de torrent ou informe file_path / stream_url.')
        mpv = shutil.which('mpv')
        if not mpv:
            raise RuntimeError('mpv não encontrado no sistema.')
        cmd = [mpv, '--quiet', '--loop=no', '--ontop']
        sub = downloader.find_custom_subtitle(
            magnet=args.get('magnet'),
            file_index=args.get('file_index'),
            file_name=args.get('file_name'),
            stream_url=direct_url,
        )
        sid = args.get('subtitle_sid')
        if sub and downloader.is_segment_custom_subtitle(sub):
            if sid is None:
                rec = downloader.find_custom_subtitle_record(
                    magnet=args.get('magnet'),
                    file_index=args.get('file_index'),
                    file_name=args.get('file_name'),
                    stream_url=direct_url,
                )
                sid = (rec[1].get('subtitle_sid') if rec else None) or media_probe.pick_default_subtitle_sid(
                    media_probe.probe_media(src).get('subtitle_tracks')
                )
            if sid:
                cmd.extend([f'--sid={int(sid)}', f'--sub-file={sub}', '--secondary-sid=auto', '--secondary-sub-pos=100', '--secondary-sub-ass-override=no'])
            else:
                cmd.append(f'--sub-file={sub}')
        elif sub:
            cmd.append(f'--sub-file={sub}')
        elif sid:
            cmd.append(f'--sid={int(sid)}')
        cmd.append(str(src))
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return {'launched_in': 'headless_mpv', 'pid': proc.pid, 'source': str(src)}

    def _tool_player_control(self, args: dict[str, Any]) -> dict[str, Any]:
        action = str(args.get('action') or 'get_status').strip()
        live_res = self._call_live('player_control', {'action': action, 'value': args.get('value')})
        if live_res is None:
            raise RuntimeError('A janela do Anime Nyaa não está aberta ou nenhum mpv ativo foi iniciado por ela.')
        return live_res

    # ------------------------------------------------------------------
    # Schema Catalog & JSON-RPC Dispatch
    # ------------------------------------------------------------------

    def tool_definitions(self) -> list[dict[str, Any]]:
        return [
            {
                'name': 'search_anime',
                'description': 'Busca animes no catálogo AniList (ou lista os trending se query estiver vazia).',
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'query': {'type': 'string', 'description': 'Título do anime (vazio = trending)'},
                        'page': {'type': 'integer', 'minimum': 1, 'default': 1},
                        'sort_trending': {'type': 'boolean', 'default': False},
                    },
                },
            },
            {
                'name': 'search_nyaa_releases',
                'description': 'Busca releases individuais de episódios no Nyaa ordenadas por grupos confiáveis.',
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'query': {'type': 'string'},
                        'category': {'type': 'string', 'default': '1_0'},
                        'limit': {'type': 'integer', 'default': 50},
                    },
                    'required': ['query'],
                },
            },
            {
                'name': 'search_batches',
                'description': 'Busca batches completos/temporadas no Nyaa (com heurísticas batch/complete/season), aceita links do Nyaa ou Internet Archive e inclui batches favoritos do anime.',
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'query': {'type': 'string', 'description': 'Nome do anime, termos customizados ou URL Nyaa/Archive.org'},
                        'anime_id': {'type': 'integer', 'description': 'ID AniList para buscar todos os títulos e batches favoritos'},
                        'category': {'type': 'string', 'default': '1_0'},
                        'limit': {'type': 'integer', 'default': 50},
                        'edited': {'type': 'boolean', 'default': False},
                        'include_favorites': {'type': 'boolean', 'default': True},
                    },
                },
            },
            {
                'name': 'list_batch_episodes',
                'description': 'Lista os arquivos de vídeo dentro de um batch (magnet/.torrent do Nyaa ou URL do Internet Archive) com número do episódio, status de download local e legenda vinculada.',
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'magnet': {'type': 'string'},
                        'torrent_url': {'type': 'string'},
                        'archive_url': {'type': 'string'},
                    },
                },
            },
            {
                'name': 'toggle_favorite_batch',
                'description': 'Adiciona ou remove um batch dos favoritos de um anime.',
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'anime_id': {'type': 'integer'},
                        'anime_title': {'type': 'string'},
                        'batch_item': {'type': 'object'},
                    },
                    'required': ['anime_id', 'batch_item'],
                },
            },
            {
                'name': 'probe_episode_media',
                'description': 'Inspeciona capítulos, Opening/Ending detectadas automaticamente, faixas de legenda (Multi-Subs) e temas do AnimeThemes.',
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'file_path': {'type': 'string'},
                        'stream_url': {'type': 'string'},
                        'magnet': {'type': 'string'},
                        'file_index': {'type': 'integer'},
                        'file_name': {'type': 'string'},
                        'anime_id': {'type': 'integer'},
                        'episode_number': {'type': 'integer'},
                    },
                },
            },
            {
                'name': 'extract_segment_for_ai',
                'description': 'Prepara Opening (op) ou Ending (ed) para tradução/legendagem por IA: extrai áudio .wav (opcional base64), identifica música via SongRec + AnimeThemes, extrai falas/timings sincronizados a partir de 00:00 e devolve template .srt + metadados.',
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'segment_role': {'type': 'string', 'enum': ['op', 'ed'], 'default': 'op'},
                        'file_path': {'type': 'string'},
                        'stream_url': {'type': 'string'},
                        'magnet': {'type': 'string'},
                        'file_index': {'type': 'integer'},
                        'file_name': {'type': 'string'},
                        'start': {'type': 'number', 'description': 'Início opcional em segundos (se omitido usa capítulo OP/ED detectado)'},
                        'end': {'type': 'number', 'description': 'Fim opcional em segundos'},
                        'subtitle_index': {'type': 'integer', 'description': 'Índice da faixa de legenda fonte'},
                        'extract_audio': {'type': 'boolean', 'default': True},
                        'identify_song': {'type': 'boolean', 'default': True},
                        'include_audio_base64': {'type': 'boolean', 'default': False},
                        'anime_id': {'type': 'integer'},
                        'episode_number': {'type': 'integer'},
                        'anime_title': {'type': 'string'},
                    },
                },
            },
            {
                'name': 'extract_subtitle_cues',
                'description': 'Extrai falas em formato JSON e .srt de qualquer faixa de legenda embutida (episódio inteiro ou janela start/end).',
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'file_path': {'type': 'string'},
                        'stream_url': {'type': 'string'},
                        'magnet': {'type': 'string'},
                        'file_index': {'type': 'integer'},
                        'file_name': {'type': 'string'},
                        'subtitle_index': {'type': 'integer', 'default': 0},
                        'start': {'type': 'number'},
                        'end': {'type': 'number'},
                    },
                },
            },
            {
                'name': 'apply_custom_subtitle',
                'description': 'Salva a legenda .srt gerada pela IA e vincula ao episódio no mpv. Faz auto-shift de 00:00 para o tempo real no episódio, combina OP e ED separadamente sem apagar o outro trecho e preserva a legenda embutida dos diálogos do episódio como faixa primária.',
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'srt_text': {'type': 'string'},
                        'segment_role': {'type': 'string', 'enum': ['op', 'ed', 'episode'], 'default': 'ed'},
                        'anime_title': {'type': 'string'},
                        'anime_id': {'type': 'integer'},
                        'episode_number': {'type': 'integer'},
                        'file_path': {'type': 'string'},
                        'file_name': {'type': 'string'},
                        'stream_url': {'type': 'string'},
                        'magnet': {'type': 'string'},
                        'file_index': {'type': 'integer'},
                        'start': {'type': 'number'},
                        'end': {'type': 'number'},
                        'subtitle_sid': {'type': 'integer'},
                        'auto_shift': {'type': 'boolean', 'default': True},
                    },
                    'required': ['srt_text'],
                },
            },
            {
                'name': 'get_custom_subtitle_status',
                'description': 'Verifica se há legenda personalizada vinculada ao episódio, partes ativas (op/ed/episode) e prévia do .srt.',
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'file_name': {'type': 'string'},
                        'stream_url': {'type': 'string'},
                        'magnet': {'type': 'string'},
                        'file_index': {'type': 'integer'},
                    },
                },
            },
            {
                'name': 'remove_custom_subtitle',
                'description': 'Remove a legenda personalizada vinculada a um episódio.',
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'file_name': {'type': 'string'},
                        'stream_url': {'type': 'string'},
                        'magnet': {'type': 'string'},
                        'file_index': {'type': 'integer'},
                        'delete_file': {'type': 'boolean', 'default': True},
                    },
                },
            },
            {
                'name': 'download_episode',
                'description': 'Baixa um episódio (Internet Archive HTTP ou torrent) para a pasta de downloads sem duplicar se já existir.',
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'file_name': {'type': 'string'},
                        'stream_url': {'type': 'string'},
                        'magnet': {'type': 'string'},
                        'file_index': {'type': 'integer'},
                        'anime_title': {'type': 'string'},
                        'anime_id': {'type': 'integer'},
                        'episode_number': {'type': 'integer'},
                        'background': {'type': 'boolean', 'default': True},
                    },
                    'required': ['file_name'],
                },
            },
            {
                'name': 'list_downloads',
                'description': 'Lista downloads ativos e episódios já baixados no disco.',
                'inputSchema': {'type': 'object', 'properties': {}},
            },
            {
                'name': 'get_library_list',
                'description': 'Lista todos os animes salvos em Minha Lista.',
                'inputSchema': {'type': 'object', 'properties': {}},
            },
            {
                'name': 'set_library_anime',
                'description': 'Adiciona ou remove um anime de Minha Lista.',
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'anime_id': {'type': 'integer'},
                        'query': {'type': 'string'},
                        'in_list': {'type': 'boolean', 'default': True},
                    },
                },
            },
            {
                'name': 'get_watch_progress',
                'description': 'Consulta episódios marcados como assistidos e o ponto de retomada (Continuar de…).',
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'anime_id': {'type': 'integer'},
                        'episode_number': {'type': 'integer'},
                        'magnet': {'type': 'string'},
                        'file_index': {'type': 'integer'},
                        'stream_url': {'type': 'string'},
                    },
                },
            },
            {
                'name': 'set_episode_watched',
                'description': 'Marca ou desmarca uma lista de episódios como assistidos para um anime_id.',
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'anime_id': {'type': 'integer'},
                        'episode_numbers': {'type': 'array', 'items': {'type': 'integer'}},
                        'watched': {'type': 'boolean', 'default': True},
                    },
                    'required': ['anime_id', 'episode_numbers'],
                },
            },
            {
                'name': 'get_history',
                'description': 'Lista o histórico recente de reprodução.',
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'limit': {'type': 'integer', 'default': 30},
                    },
                },
            },
            {
                'name': 'get_app_state',
                'description': 'Inspeciona se a janela gráfica está aberta, anime atual, status do mpv ao vivo (posição, duração, faixas) e downloads ativos.',
                'inputSchema': {'type': 'object', 'properties': {}},
            },
            {
                'name': 'open_anime_in_app',
                'description': 'Abre um anime na janela gráfica do Anime Nyaa (opcionalmente indo direto para a aba Batches).',
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'anime_id': {'type': 'integer'},
                        'query': {'type': 'string'},
                        'tab': {'type': 'string', 'enum': ['episodes', 'batches']},
                        'episode_number': {'type': 'integer'},
                    },
                },
            },
            {
                'name': 'play_episode',
                'description': 'Reproduz um episódio no mpv (usando o app GTK aberto com histórico/progresso/resume ou mpv direto em modo headless) já aplicando legendas OP/ED vinculadas.',
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'file_path': {'type': 'string'},
                        'stream_url': {'type': 'string'},
                        'magnet': {'type': 'string'},
                        'file_index': {'type': 'integer'},
                        'file_name': {'type': 'string'},
                        'episode_number': {'type': 'integer'},
                        'anime_id': {'type': 'integer'},
                        'anime_title': {'type': 'string'},
                        'subtitle_sid': {'type': 'integer'},
                        'use_local': {'type': 'boolean', 'default': True},
                    },
                },
            },
            {
                'name': 'player_control',
                'description': 'Controla a reprodução ativa do mpv via IPC JSON (get_status, pause, resume, toggle_pause, seek, seek_absolute, set_subtitle_sid, set_secondary_sid, stop).',
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'action': {
                            'type': 'string',
                            'enum': ['get_status', 'pause', 'resume', 'toggle_pause', 'seek', 'seek_absolute', 'set_subtitle_sid', 'set_secondary_sid', 'stop'],
                            'default': 'get_status',
                        },
                        'value': {'description': 'Segundos para seek/seek_absolute ou ID da faixa para set_subtitle_sid / set_secondary_sid'},
                    },
                    'required': ['action'],
                },
            },
        ]

    def _tool_handlers(self) -> dict[str, Callable[[dict[str, Any]], dict[str, Any]]]:
        return {
            'search_anime': self._tool_search_anime,
            'search_nyaa_releases': self._tool_search_nyaa_releases,
            'search_batches': self._tool_search_batches,
            'list_batch_episodes': self._tool_list_batch_episodes,
            'toggle_favorite_batch': self._tool_toggle_favorite_batch,
            'probe_episode_media': self._tool_probe_episode_media,
            'extract_segment_for_ai': self._tool_extract_segment_for_ai,
            'extract_subtitle_cues': self._tool_extract_subtitle_cues,
            'apply_custom_subtitle': self._tool_apply_custom_subtitle,
            'get_custom_subtitle_status': self._tool_get_custom_subtitle_status,
            'remove_custom_subtitle': self._tool_remove_custom_subtitle,
            'download_episode': self._tool_download_episode,
            'list_downloads': self._tool_list_downloads,
            'get_library_list': self._tool_get_library_list,
            'set_library_anime': self._tool_set_library_anime,
            'get_watch_progress': self._tool_get_watch_progress,
            'set_episode_watched': self._tool_set_episode_watched,
            'get_history': self._tool_get_history,
            'get_app_state': self._tool_get_app_state,
            'open_anime_in_app': self._tool_open_anime_in_app,
            'play_episode': self._tool_play_episode,
            'player_control': self._tool_player_control,
        }

    def resource_definitions(self) -> list[dict[str, Any]]:
        return [
            {
                'uri': 'anime://state',
                'name': 'Live App & Playback State',
                'mimeType': 'application/json',
                'description': 'Estado ao vivo da janela do Anime Nyaa, downloads e player mpv.',
            },
            {
                'uri': 'anime://library',
                'name': 'My List Library',
                'mimeType': 'application/json',
                'description': 'Lista de animes salvos em Minha Lista.',
            },
            {
                'uri': 'anime://history',
                'name': 'Playback History',
                'mimeType': 'application/json',
                'description': 'Histórico recente de episódios assistidos.',
            },
        ]

    def read_resource(self, uri: str) -> dict[str, Any]:
        if uri == 'anime://state':
            data = self._tool_get_app_state({})
        elif uri == 'anime://library':
            data = self._tool_get_library_list({})
        elif uri == 'anime://history':
            data = self._tool_get_history({'limit': 50})
        else:
            raise KeyError(f'Recurso MCP desconhecido: {uri}')
        return {
            'contents': [{
                'uri': uri,
                'mimeType': 'application/json',
                'text': json.dumps(data, ensure_ascii=False, indent=2),
            }],
        }

    def prompt_definitions(self) -> list[dict[str, Any]]:
        return [
            {
                'name': 'translate_anime_theme',
                'description': 'Guia completo para a IA identificar a OP ou ED, extrair áudio/timings, traduzir para Português (BR) com letra original no topo (\\an8) e aplicar no mpv.',
                'arguments': [
                    {'name': 'anime_title', 'description': 'Nome do anime', 'required': True},
                    {'name': 'segment_role', 'description': 'op ou ed', 'required': False},
                    {'name': 'target_language', 'description': 'Idioma alvo (padrão Português (Brasil))', 'required': False},
                ],
            },
        ]

    def get_prompt(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        if name != 'translate_anime_theme':
            raise KeyError(f'Prompt MCP desconhecido: {name}')
        args = arguments or {}
        title = str(args.get('anime_title') or 'Anime')
        role = 'ed' if str(args.get('segment_role') or 'op').lower() == 'ed' else 'op'
        lang = str(args.get('target_language') or 'Português (Brasil)')
        text = (
            f'Traduza a {"Ending (ED)" if role == "ed" else "Opening (OP)"} de "{title}" para {lang} usando as ferramentas MCP do anime-nyaa:\n'
            '1. Se ainda não tiver os dados do episódio, chame `search_anime` e `search_batches` + `list_batch_episodes` para localizar o episódio.\n'
            '2. Chame `extract_segment_for_ai` com `segment_role="{role}"` (e `include_audio_base64=true` se precisar ouvir o áudio).\n'
            '3. Gere um .srt com timestamps relativos a 00:00:00,000 colocando a letra original no topo com {\\an8} e a tradução embaixo sem {\\an8}.\n'
            '4. Aplique no episódio com `apply_custom_subtitle` mantendo `segment_role="{role}"` para combinar OP + ED sem perder os diálogos originais do anime.\n'
            '5. Se o usuário quiser assistir agora, chame `play_episode`.'
        )
        return {
            'description': f'Fluxo de legendagem de {role.upper()} para {title}',
            'messages': [
                {'role': 'user', 'content': {'type': 'text', 'text': text}},
            ],
        }

    def handle_message(self, msg: Any) -> dict[str, Any] | None:
        """Process one JSON-RPC 2.0 request or notification and return response (None for notifications)."""
        if not isinstance(msg, dict):
            return {
                'jsonrpc': '2.0',
                'id': None,
                'error': {'code': -32600, 'message': 'Invalid Request'},
            }
        req_id = msg.get('id')
        is_notification = 'id' not in msg
        method = str(msg.get('method') or '')
        params = msg.get('params') if isinstance(msg.get('params'), dict) else {}

        def ok(result: Any) -> dict[str, Any] | None:
            if is_notification:
                return None
            return {'jsonrpc': '2.0', 'id': req_id, 'result': result}

        def err(code: int, message: str) -> dict[str, Any] | None:
            if is_notification:
                return None
            return {'jsonrpc': '2.0', 'id': req_id, 'error': {'code': code, 'message': message}}

        if method == 'initialize':
            client_proto = str(params.get('protocolVersion') or MCP_PROTOCOL_VERSION)
            return ok({
                'protocolVersion': client_proto if client_proto in {'2024-11-05', '2025-03-26'} else MCP_PROTOCOL_VERSION,
                'capabilities': {
                    'tools': {'listChanged': False},
                    'resources': {'subscribe': False, 'listChanged': False},
                    'prompts': {'listChanged': False},
                },
                'serverInfo': {'name': SERVER_NAME, 'version': SERVER_VERSION},
            })
        if method in ('notifications/initialized', 'notifications/cancelled'):
            return None
        if method == 'ping':
            return ok({})
        if method == 'tools/list':
            return ok({'tools': self.tool_definitions()})
        if method == 'tools/call':
            name = str(params.get('name') or '')
            arguments = params.get('arguments') if isinstance(params.get('arguments'), dict) else {}
            handlers = self._tool_handlers()
            fn = handlers.get(name)
            if fn is None:
                return err(-32601, f'Ferramenta desconhecida: {name}')
            try:
                out = fn(arguments)
                audio_block = out.pop('_mcp_audio', None) if isinstance(out, dict) else None
                body = out.get('data') if (isinstance(out, dict) and '_mcp_audio' not in out and set(out.keys()) == {'data'}) else out
                content: list[dict[str, Any]] = [{
                    'type': 'text',
                    'text': json.dumps(body, ensure_ascii=False, indent=2),
                }]
                if isinstance(audio_block, dict) and audio_block.get('data'):
                    content.append({
                        'type': 'audio',
                        'data': audio_block['data'],
                        'mimeType': audio_block.get('mimeType') or 'audio/wav',
                    })
                return ok({'content': content, 'isError': False})
            except Exception as exc:
                return ok({
                    'content': [{'type': 'text', 'text': str(exc)}],
                    'isError': True,
                })
        if method == 'resources/list':
            return ok({'resources': self.resource_definitions()})
        if method == 'resources/read':
            uri = str(params.get('uri') or '')
            try:
                return ok(self.read_resource(uri))
            except KeyError as exc:
                return err(-32602, str(exc))
        if method == 'prompts/list':
            return ok({'prompts': self.prompt_definitions()})
        if method == 'prompts/get':
            prompt_name = str(params.get('name') or '')
            prompt_args = params.get('arguments') if isinstance(params.get('arguments'), dict) else {}
            try:
                return ok(self.get_prompt(prompt_name, prompt_args))
            except KeyError as exc:
                return err(-32602, str(exc))
        return err(-32601, f'Method not found: {method}')
