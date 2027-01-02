"""MCP tools for media probing, OP/ED extraction, lyrics, and custom subtitles."""
from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ...storage import settings
from .. import lastfm
from ..metadata import anilist
from ..playback import app_control
from ..sources import downloader, torrent
from ..subtitles import lyrics, media_probe, subtitle_parts
from .helpers import _pick_segment_window, _resolve_anime_media, _resolve_download_file_path
from .jobs import BoundedJobRunner
from .live_bridge import LiveAppBridge


class SubtitleTools:
    """Stateful handler group sharing the live bridge, job cache, and last audio clip path."""

    def __init__(self, bridge: LiveAppBridge, jobs: BoundedJobRunner) -> None:
        self._bridge = bridge
        self._jobs = jobs
        self._last_audio_path: Path | None = None

    def probe_episode_media(self, args: dict[str, Any]) -> dict[str, Any]:
        wait_seconds = self._jobs.effective_wait_seconds(args.get('wait_seconds'), default=20.0)
        local_path, direct_url, src, live_player = self._bridge.resolve_episode_source(
            args, allow_torrent_stream=False,
        )
        source_key = self._bridge.source_cache_key(args, live_player)
        anime_id = args.get('anime_id')
        ep_num = args.get('episode_number')

        def _fetch_themes() -> dict[str, Any]:
            if anime_id is None or ep_num is None:
                return {}
            try:
                return lastfm.episode_themes_by_role(int(anime_id), int(ep_num))
            except Exception:
                return {}

        def _build_probe_response(
            probe_data: dict[str, Any],
            *,
            probed_via: str,
            eff_src: str | Path | None,
            lp: dict[str, Any] | None,
            lp_path: Path | None,
            d_url: str | None,
        ) -> dict[str, Any]:
            self._jobs.store_cached_probe(source_key, probe_data)
            eff_magnet = args.get('magnet') or (lp.get('magnet') if lp else None)
            recommended_sid = media_probe.pick_default_subtitle_sid(probe_data.get('subtitle_tracks'))
            return {
                'ready': True,
                'source': str(eff_src or ''),
                'probed_via': probed_via,
                'live_session_reused': lp is not None,
                'is_local': lp_path is not None,
                'is_remote': media_probe.is_remote_source(eff_src) if eff_src is not None else False,
                'is_torrent_stream': bool(lp_path is None and d_url is None and eff_magnet),
                'recommended_subtitle_sid': recommended_sid,
                'themes': _fetch_themes(),
                'subtitle_workflow_hint': {
                    'op_or_ed': 'Chame `extract_segment_for_ai(segment_role="op"|"ed", copy_to_clipboard=true)` (peça ao usuário Ctrl+V no chat para sincronizar o áudio) e aplique com `apply_custom_subtitle(segment_role="op"|"ed", subtitle_sid=recommended_subtitle_sid)`.',
                    'full_episode_dialogue': 'Para corrigir frases ou traduzir preservando estilos ASS/SSA originais (fontes, cores, \\pos, typesetting), use `extract_subtitle_cues(subtitle_index=..., format="ass", start=0, end=180)` em pedaços de 3 minutos (ou sem start/end se o arquivo já estiver baixado) e aplique cada trecho com `apply_custom_subtitle(segment_role="episode", ass_text=..., start=..., end=...)` — o servidor mescla só os `Dialogue:` da janela [start, end) preservando estilos e o resto do episódio. Em stream remoto, `format="srt"` sem start/end é truncado em 180s.',
                },
                **probe_data,
            }

        ipc_result = self._bridge.probe_live_player_ipc(live_player)
        if ipc_result is not None:
            probe_data, mpv_path = ipc_result
            eff_src = (
                src
                or self._bridge.usable_live_proxy_url(live_player)
                or mpv_path
                or (live_player or {}).get('stream_url')
                or args.get('magnet')
            )
            return _build_probe_response(
                probe_data,
                probed_via='mpv_ipc',
                eff_src=eff_src,
                lp=live_player,
                lp_path=local_path,
                d_url=direct_url,
            )

        # If an active mpv session is still loading the stream, poll IPC briefly rather than
        # launching a competing/blocking ffprobe call that blows the MCP client deadline.
        if (
            live_player is not None
            and live_player.get('process_alive', True)
            and str(live_player.get('phase') or '') == 'loading'
        ):
            poll_limit = min(wait_seconds, 18.0)
            deadline = time.monotonic() + poll_limit
            while time.monotonic() < deadline:
                time.sleep(0.5)
                refreshed = self._bridge.find_matching_live_player(args)
                if refreshed is not None:
                    live_player = refreshed
                ipc_retry = self._bridge.probe_live_player_ipc(live_player)
                if ipc_retry is not None:
                    probe_data, mpv_path = ipc_retry
                    eff_src = (
                        src
                        or self._bridge.usable_live_proxy_url(live_player)
                        or mpv_path
                        or (live_player or {}).get('stream_url')
                        or args.get('magnet')
                    )
                    return _build_probe_response(
                        probe_data,
                        probed_via='mpv_ipc',
                        eff_src=eff_src,
                        lp=live_player,
                        lp_path=local_path,
                        d_url=direct_url,
                    )
                if live_player and str(live_player.get('phase') or '') != 'loading':
                    break
            if live_player and str(live_player.get('phase') or '') == 'loading':
                return {
                    'ready': False,
                    'status': 'loading',
                    'probed_via': 'pending_mpv_ipc',
                    'live_session_reused': True,
                    'session_id': live_player.get('session_id'),
                    'source': str(live_player.get('proxy_stream_url') or live_player.get('stream_url') or ''),
                    'elapsed_seconds': live_player.get('elapsed_seconds'),
                    'status_text': live_player.get('status_text'),
                    'retry_after_seconds': 15,
                    'note': 'O player mpv ainda está aguardando o buffer inicial do torrent/stream. Aguarde ~15s e chame `probe_episode_media` novamente (ou consulte `get_app_state`), ou baixe o episódio com `download_episode`.',
                }

        if src is None and not (args.get('magnet') or (live_player and live_player.get('magnet'))):
            raise ValueError('Fonte de mídia indisponível. Informe file_path, stream_url, magnet ou session_id.')

        def _probe_worker(set_stage: Callable[[str], None]) -> dict[str, Any]:
            set_stage('Conectando ao stream/torrent…')
            lp_path, d_url, resolved_src, matched_lp = self._bridge.resolve_episode_source(
                args, allow_torrent_stream=True,
            )
            if resolved_src is None:
                raise ValueError('Fonte de mídia indisponível. Informe file_path, stream_url, magnet ou session_id.')
            set_stage('Lendo capítulos e faixas de legenda (ffprobe)…')
            pdata = media_probe.probe_media(resolved_src)
            return _build_probe_response(
                pdata,
                probed_via='ffprobe',
                eff_src=resolved_src,
                lp=matched_lp,
                lp_path=lp_path,
                d_url=d_url,
            )

        # Local files are fast; run remote/torrent probes with bounded background wait.
        if local_path is not None and src is not None:
            return _build_probe_response(
                media_probe.probe_media(src),
                probed_via='ffprobe',
                eff_src=src,
                lp=live_player,
                lp_path=local_path,
                d_url=direct_url,
            )

        _done, payload = self._jobs.run(
            ('probe', source_key),
            _probe_worker,
            wait_seconds=wait_seconds,
            pending_status='probing',
            pending_probed_via='background_job',
            retry_note='A conexão/leitura do cabeçalho no torrent continua em background para evitar timeout do cliente MCP. Aguarde ~15s e chame `probe_episode_media` novamente com os mesmos parâmetros.',
            cache_ttl=300.0,
        )
        return payload

    def extract_segment_for_ai(self, args: dict[str, Any]) -> dict[str, Any]:
        role = 'ed' if str(args.get('segment_role') or 'op').lower() == 'ed' else 'op'
        role_tag = 'ED' if role == 'ed' else 'OP'
        wait_seconds = self._jobs.effective_wait_seconds(args.get('wait_seconds'), default=20.0)
        local_path, _direct_url, _src_fast, live_player = self._bridge.resolve_episode_source(
            args, allow_torrent_stream=False,
        )
        source_key = self._bridge.source_cache_key(args, live_player)

        if _src_fast is None and not (
            args.get('magnet')
            or (live_player and (live_player.get('magnet') or live_player.get('proxy_stream_url')))
        ):
            ipc_check = self._bridge.probe_live_player_ipc(live_player)
            if not (ipc_check and ipc_check[1]):
                raise ValueError('Fonte de mídia indisponível. Informe file_path, stream_url, magnet ou session_id.')

        def _extract_worker(set_stage: Callable[[str], None]) -> dict[str, Any]:
            set_stage('Abrindo stream/fonte do episódio…')
            lp_path, _d_url, src, lp = self._bridge.resolve_episode_source(
                args, allow_torrent_stream=True,
            )
            if src is None:
                ipc_check = self._bridge.probe_live_player_ipc(lp)
                if ipc_check and ipc_check[1]:
                    src = ipc_check[1]
            if src is None:
                raise ValueError('Fonte de mídia indisponível. Informe file_path, stream_url, magnet ou session_id.')

            need_probe = args.get('start') is None or args.get('end') is None or args.get('subtitle_index') is None
            probe_data: dict[str, Any] = {}
            if need_probe:
                ipc_result = self._bridge.probe_live_player_ipc(lp)
                if ipc_result is not None:
                    probe_data = ipc_result[0]
                else:
                    cached = self._jobs.get_cached_probe(source_key)
                    if cached is not None:
                        probe_data = cached
                    else:
                        set_stage('Inspecionando capítulos e legendas…')
                        probe_data = media_probe.probe_media(src)
                        self._jobs.store_cached_probe(source_key, probe_data)
            win = _pick_segment_window(probe_data, role, args.get('start'), args.get('end'))
            if win is None:
                raise ValueError(f'Não foi possível detectar o intervalo de {role_tag}. Passe start e end em segundos.')
            start_s, end_s = win

            anime_title = str(args.get('anime_title') or '').strip()
            if not anime_title and args.get('anime_id') is not None:
                media = _resolve_anime_media(anime_id=args.get('anime_id'))
                if media:
                    anime_title = anilist.display_title(media)
            anime_title = anime_title or 'Anime'

            display_name = str(args.get('file_name') or (lp_path.name if lp_path else Path(str(src)).name) or 'Episode')
            extract_audio = bool(args.get('extract_audio', True))
            identify_song = bool(args.get('identify_song', True))

            audio_path: Path | None = None
            if extract_audio:
                set_stage(f'Extraindo áudio de {role_tag}…')
                folder = settings.downloads_directory() / downloader.sanitize_folder_name(anime_title)
                ep_stem = downloader.sanitize_filename(Path(display_name).stem)
                s_tag = media_probe.format_editable_timestamp(start_s).replace(':', 'm').replace('.', '_')
                e_tag = media_probe.format_editable_timestamp(end_s).replace(':', 'm').replace('.', '_')
                dest_wav = folder / f'{ep_stem} - {role_tag} [{s_tag}-{e_tag}].wav'
                audio_path = media_probe.extract_audio_segment(src, start_s, end_s, dest_wav)

            songrec_info: dict[str, str] | None = None
            if identify_song and audio_path is not None and media_probe.find_songrec():
                set_stage('Identificando música (SongRec)…')
                songrec_info = media_probe.identify_song_with_songrec(audio_path)

            theme_summary = ''
            role_theme: dict[str, Any] = {}
            if args.get('anime_id') is not None and args.get('episode_number') is not None:
                try:
                    by_role = lastfm.episode_themes_by_role(int(args['anime_id']), int(args['episode_number']))
                    role_theme = by_role.get(role) or {}
                    if role_theme.get('track'):
                        art = str(role_theme.get('artist') or '').strip()
                        theme_summary = f"{role_theme['track']} ({art})" if art else str(role_theme['track'])
                except Exception:
                    role_theme = {}
                    theme_summary = ''

            tracks = probe_data.get('subtitle_tracks') or []
            sub_idx = args.get('subtitle_index')
            set_stage('Extraindo legendas/timings do segmento…')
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
            lyrics_info: dict[str, Any] | None = None
            if not report.get('relative_cues') and (songrec_info or role_theme):
                try:
                    lyrics_info = lyrics.lookup_segment_lyrics(
                        songrec=songrec_info,
                        animethemes=role_theme,
                        anime_title=anime_title,
                        duration_seconds=float(report.get('duration') or (end_s - start_s)),
                    )
                except Exception:
                    lyrics_info = None

            whisper_cues: list[dict[str, Any]] | None = None
            if not report.get('relative_cues') and audio_path is not None and audio_path.is_file():
                try:
                    whisper_cues = lyrics.transcribe_audio_optional(audio_path)
                except Exception:
                    whisper_cues = None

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
                lyrics_info=lyrics_info,
            )

            if audio_path is not None and audio_path.is_file():
                self._last_audio_path = audio_path

            should_copy_clipboard = bool(args.get('copy_to_clipboard', False))
            audio_copied_to_clipboard = False
            clipboard_method: str | None = None
            clipboard_error: str | None = None
            if should_copy_clipboard and audio_path is not None and audio_path.is_file():
                try:
                    clip_res = app_control.copy_file_to_clipboard(audio_path, live_caller=self._bridge.call_live)
                    audio_copied_to_clipboard = bool(clip_res.get('copied'))
                    clipboard_method = clip_res.get('method')
                except Exception as exc:
                    clipboard_error = str(exc)

            recommended_sid = media_probe.pick_default_subtitle_sid(tracks)
            has_existing_cues = bool(report.get('relative_cues'))
            has_synced_lrc = bool((lyrics_info or {}).get('synced_cues_in_window'))
            has_plain_lyrics = bool((lyrics_info or {}).get('plain_lyrics'))
            if has_existing_cues:
                guide_mode = 'translate_existing_cues'
            elif whisper_cues:
                guide_mode = 'translate_whisper_transcript'
            elif has_synced_lrc or has_plain_lyrics:
                guide_mode = 'sync_with_audio_and_lyrics_reference'
            else:
                guide_mode = 'transcribe_audio'

            subtitling_guide = {
                'mode': guide_mode,
                'timing_base': 'relative_to_00:00:00,000',
                'max_end_srt': report.get('duration') and media_probe.format_srt_timestamp(float(report['duration'])),
                'op_ed_bilingual_rule': (
                    'Para cada verso, crie 2 entradas .srt com o mesmo timestamp: '
                    '1) `{\\an8}<letra original/romaji>` no topo e 2) `<tradução PT-BR>` embaixo.'
                ),
                'srt_example': (
                    '1\n00:00:04,000 --> 00:00:08,500\n{\\an8}Letra original / romaji\n\n'
                    '2\n00:00:04,000 --> 00:00:08,500\nTradução natural em Português (Brasil)'
                ),
                'audio_client_fallback': (
                    'O .wav já foi copiado para a área de transferência do usuário (Ctrl+V)! '
                    'Peça ao usuário para pressionar Ctrl+V aqui no chat antes de sincronizar o .srt.'
                    if audio_copied_to_clipboard
                    else 'O MCP não envia áudio diretamente. Se precisar ouvir o .wav para sincronizar (sem legenda embutida), '
                    'chame `copy_audio_to_clipboard` para copiar o arquivo ao clipboard do usuário e peça Ctrl+V no chat.'
                ),
                'next_step': {
                    'tool': 'apply_custom_subtitle',
                    'segment_role': role,
                    'recommended_subtitle_sid': recommended_sid,
                    'note': 'Mantenha segment_role="op"|"ed" e auto_shift=true para preservar diálogos do episódio e mesclar OP+ED.',
                },
            }

            payload: dict[str, Any] = {
                'ready': True,
                'role': role,
                'segment_start': start_s,
                'segment_end': end_s,
                'duration': report.get('duration'),
                'start_srt': report.get('start_srt'),
                'end_srt': report.get('end_srt'),
                'recommended_subtitle_sid': recommended_sid,
                'existing_sub_track': report.get('existing_sub_track'),
                'relative_cues': report.get('relative_cues'),
                'audio_segments': report.get('audio_segments'),
                'srt_template': report.get('srt_text'),
                'audio_path': str(audio_path) if audio_path else None,
                'audio_copied_to_clipboard': audio_copied_to_clipboard,
                'clipboard_method': clipboard_method,
                'songrec_available': bool(media_probe.find_songrec()),
                'songrec': songrec_info,
                'animethemes_summary': theme_summary or None,
                'lyrics': lyrics_info,
                'whisper_cues': whisper_cues,
                'subtitling_guide': subtitling_guide,
                'ai_prompt': ai_prompt,
            }
            if not payload['songrec_available'] and not songrec_info:
                payload['songrec_note'] = (
                    'songrec não está instalado no sistema. Avise ao usuário que instalar `songrec` '
                    'permite identificar automaticamente a música da OP/ED e melhora a busca de letras no LRCLIB.'
                )
            if clipboard_error:
                payload['clipboard_error'] = clipboard_error

            return {'data': payload}

        if local_path is not None and _src_fast is not None:
            return _extract_worker(lambda _s: None)

        job_key = (
            'extract_segment',
            source_key,
            role,
            args.get('start'),
            args.get('end'),
            args.get('subtitle_index'),
            bool(args.get('extract_audio', True)),
            bool(args.get('identify_song', True)),
            bool(args.get('copy_to_clipboard', False)),
        )
        done, res = self._jobs.run(
            job_key,
            _extract_worker,
            wait_seconds=wait_seconds,
            pending_status='extracting',
            pending_probed_via='background_job',
            retry_note='A extração de áudio/legendas continua rodando em background para evitar timeout do cliente MCP. Aguarde ~15s e chame `extract_segment_for_ai` novamente.',
            cache_ttl=0.0,
        )
        return res if done else {'data': res}

    def copy_audio_to_clipboard(self, args: dict[str, Any]) -> dict[str, Any]:
        raw_path = str(args.get('file_path') or '').strip()
        if raw_path:
            target = _resolve_download_file_path(raw_path)
        elif self._last_audio_path is not None:
            target = _resolve_download_file_path(self._last_audio_path)
        else:
            raise ValueError(
                'Nenhum arquivo de áudio informado nem extraído recentemente. '
                'Chame extract_segment_for_ai primeiro ou passe file_path.'
            )
        res = app_control.copy_file_to_clipboard(target, live_caller=self._bridge.call_live)
        return {
            **res,
            'hint': 'Arquivo copiado para a área de transferência do usuário. Peça para ele pressionar Ctrl+V no chat.',
        }

    def search_song_lyrics(self, args: dict[str, Any]) -> dict[str, Any]:
        artist = str(args.get('artist') or '').strip() or None
        track = str(args.get('track') or '').strip() or None
        query = str(args.get('query') or '').strip() or None
        if not any((artist, track, query)):
            raise ValueError('Informe artist, track ou query para buscar a letra da música.')
        dur = float(args['duration_seconds']) if args.get('duration_seconds') is not None else None
        res = lyrics.search_lrclib_lyrics(
            artist=artist,
            track=track,
            query=query,
            duration_seconds=dur,
        )
        return {'found': res is not None, 'lyrics': res}

    def extract_subtitle_cues(self, args: dict[str, Any]) -> dict[str, Any]:
        wait_seconds = self._jobs.effective_wait_seconds(args.get('wait_seconds'), default=20.0)
        local_path, _direct_url, _src_fast, live_player = self._bridge.resolve_episode_source(
            args, allow_torrent_stream=False,
        )
        source_key = self._bridge.source_cache_key(args, live_player)
        sub_idx = int(args.get('subtitle_index') or 0)
        start = float(args['start']) if args.get('start') is not None else None
        end = float(args['end']) if args.get('end') is not None else None
        fmt = str(args.get('format') or 'srt').strip().lower()
        if fmt not in {'srt', 'ass'}:
            raise ValueError("format deve ser 'srt' ou 'ass'.")

        if _src_fast is None and not (
            args.get('magnet')
            or (live_player and (live_player.get('magnet') or live_player.get('proxy_stream_url')))
        ):
            ipc_check = self._bridge.probe_live_player_ipc(live_player)
            if not (ipc_check and ipc_check[1]):
                raise ValueError('Fonte de mídia indisponível.')

        def _cues_worker(set_stage: Callable[[str], None]) -> dict[str, Any]:
            set_stage('Abrindo stream/fonte do episódio…')
            _lp, _du, src, lp = self._bridge.resolve_episode_source(
                args, allow_torrent_stream=True,
            )
            if src is None:
                ipc_check = self._bridge.probe_live_player_ipc(lp)
                if ipc_check and ipc_check[1]:
                    src = ipc_check[1]
            if src is None:
                raise ValueError('Fonte de mídia indisponível.')
            if fmt == 'ass':
                set_stage(f'Extraindo legenda ASS #{sub_idx} preservando estilos…')
                ass_text = media_probe.extract_subtitle_ass(
                    src, subtitle_index=sub_idx, start=start, end=end,
                )
                return {
                    'ready': True,
                    'subtitle_index': sub_idx,
                    'format': 'ass',
                    'start': start,
                    'end': end,
                    'count': media_probe.count_ass_dialogues(ass_text),
                    'ass_text': ass_text,
                }
            set_stage(f'Extraindo falas da legenda #{sub_idx}…')
            is_remote = media_probe.is_remote_source(src)
            truncated = bool(is_remote and start is None and end is None)
            cues = media_probe.extract_subtitle_cues(src, subtitle_index=sub_idx, start=start, end=end)
            payload: dict[str, Any] = {
                'ready': True,
                'subtitle_index': sub_idx,
                'format': 'srt',
                'count': len(cues),
                'cues': cues,
                'srt_text': media_probe.cues_to_srt(cues),
            }
            if truncated:
                payload['truncated'] = True
                payload['max_seconds'] = 180
                payload['note'] = (
                    'Prévia remota limitada aos primeiros 180s para evitar timeout. '
                    'Não substitua o episódio inteiro com este SRT; passe start/end (ex.: 0..180, 180..360) '
                    'ou baixe o episódio com download_episode.'
                )
            return payload

        if local_path is not None and _src_fast is not None:
            return _cues_worker(lambda _s: None)

        job_key = ('extract_cues', source_key, sub_idx, fmt, start, end)
        _done, res = self._jobs.run(
            job_key,
            _cues_worker,
            wait_seconds=wait_seconds,
            pending_status='extracting',
            pending_probed_via='background_job',
            retry_note='A extração da legenda continua em background para evitar timeout do cliente MCP. Aguarde ~15s e chame `extract_subtitle_cues` novamente.',
            cache_ttl=0.0,
        )
        return res

    def apply_custom_subtitle(self, args: dict[str, Any]) -> dict[str, Any]:
        raw_ass_input = str(args.get('ass_text') or '').strip()
        raw_srt_input = str(args.get('srt_text') or '').strip()
        raw_input = raw_ass_input or raw_srt_input
        raw_text = media_probe.sanitize_ai_subtitle_response(raw_input).strip()
        if not raw_text:
            raise ValueError('srt_text ou ass_text vazio após limpeza.')
        raw_role = args.get('segment_role')
        if raw_role is None or not str(raw_role).strip():
            raise ValueError("segment_role é obrigatório e deve ser 'op', 'ed' ou 'episode'.")
        role = str(raw_role).strip().lower()
        if role not in {'op', 'ed', 'episode'}:
            raise ValueError("segment_role deve ser 'op', 'ed' ou 'episode'.")
        is_ass = bool(raw_ass_input) or media_probe.is_ass_subtitle(raw_text)
        if is_ass and role in {'op', 'ed'}:
            raise ValueError("Para OP/ED (segment_role='op'|'ed'), envie srt_text; ass_text só é suportado para segment_role='episode'.")

        magnet = args.get('magnet')
        file_index = int(args['file_index']) if args.get('file_index') is not None else None
        raw_file_path = args.get('file_path')
        validated_file_path = _resolve_download_file_path(raw_file_path) if raw_file_path else None
        file_name = args.get('file_name') or (validated_file_path.name if validated_file_path else None)
        stream_url = args.get('stream_url')
        if not (stream_url or magnet or file_name):
            raise ValueError('Informe identificadores do episódio (stream_url, magnet ou file_name).')
        # Ignore loopback proxy URLs when a magnet exists so keys stay stable.
        reg_stream_url = None if (magnet and downloader.is_loopback_proxy_url(stream_url)) else stream_url

        anime_title = str(args.get('anime_title') or '').strip()
        if not anime_title and args.get('anime_id') is not None:
            media = _resolve_anime_media(anime_id=args.get('anime_id'))
            if media:
                anime_title = anilist.display_title(media)
        anime_title = anime_title or 'Anime'
        ep_label = str(file_name or Path(str(reg_stream_url or 'Episode')).name)

        dl_hash = downloader.episode_download_hash(
            magnet=magnet,
            file_index=file_index,
            file_name=file_name,
            stream_url=reg_stream_url,
        )
        desired_ext = 'ass' if is_ass else 'srt'
        existing_path = downloader.find_custom_subtitle(
            magnet=magnet,
            file_index=file_index,
            file_name=file_name,
            stream_url=reg_stream_url,
        )
        if existing_path is not None and existing_path.suffix.lstrip('.').lower() == desired_ext:
            srt_path = existing_path
        else:
            srt_path = downloader.build_custom_subtitle_path(
                anime_title, ep_label, dl_hash, fallback_title=anime_title, ext=desired_ext,
            )

        start = float(args['start']) if args.get('start') is not None else None
        end = float(args['end']) if args.get('end') is not None else None
        subtitle_sid = int(args['subtitle_sid']) if args.get('subtitle_sid') is not None else None

        # Auto-resolve OP/ED chapter window and default embedded sid when available
        if role in {'op', 'ed'} and ((args.get('auto_shift', True) and start is None) or subtitle_sid is None):
            local_path, _direct_url, src, live_player = self._bridge.resolve_episode_source(
                args, allow_torrent_stream=False,
            )
            source_key = self._bridge.source_cache_key(args, live_player)
            probe_data: dict[str, Any] = {}
            ipc_result = self._bridge.probe_live_player_ipc(live_player)
            if ipc_result is not None:
                probe_data = ipc_result[0]
            else:
                cached = self._jobs.get_cached_probe(source_key)
                if cached is not None:
                    probe_data = cached
                else:
                    if src is None:
                        local_path, _direct_url, src, live_player = self._bridge.resolve_episode_source(
                            args, allow_torrent_stream=True,
                        )
                    if src is not None and (local_path is not None or start is None or subtitle_sid is None):
                        try:
                            probe_data = media_probe.probe_media(src)
                            self._jobs.store_cached_probe(source_key, probe_data)
                        except Exception:
                            probe_data = {}
            if probe_data:
                if start is None and end is None:
                    win = _pick_segment_window(probe_data, role, None, None)
                    if win:
                        start, end = win
                if subtitle_sid is None:
                    subtitle_sid = media_probe.pick_default_subtitle_sid(probe_data.get('subtitle_tracks'))

        shifted_by = 0.0
        srt_path.parent.mkdir(parents=True, exist_ok=True)
        if is_ass:
            # Preserve ASS/SSA scripts verbatim (styles, fonts, positioning, typesetting).
            # When start/end are supplied, merge only Dialogue events inside [start, end)
            # so chunked 3-minute edits never clobber the rest of the episode.
            merged_parts: dict[str, str] = {}
            if start is not None and end is not None:
                existing_ass = (
                    srt_path.read_text(encoding='utf-8', errors='replace')
                    if srt_path.is_file()
                    else ''
                )
                merged_text = media_probe.merge_ass_events_window(
                    existing_ass, raw_text, start=start, end=end,
                )
            else:
                merged_text = raw_text.strip() + '\n'
            srt_path.write_text(merged_text, encoding='utf-8')
            subtitle_parts.delete_subtitle_parts(srt_path)
            if existing_path is not None and existing_path != srt_path:
                subtitle_parts.delete_subtitle_parts(existing_path)
        else:
            final_text = raw_text
            if args.get('auto_shift', True) and start is not None:
                seg_end = end if end is not None else (start + 150.0)
                if media_probe.should_shift_relative_srt(raw_text, start, seg_end, explicit_relative=False):
                    shifted_by = start
                    final_text = media_probe.shift_srt_timestamps(raw_text, start)

            # Track OP/ED/episode chunks in a sidecar .parts.json so updating OP never clobbers ED.
            existing_parts = subtitle_parts.load_subtitle_parts(existing_path or srt_path)
            merged_parts, merged_text = subtitle_parts.merge_subtitle_part(existing_parts, role, final_text)
            srt_path.write_text(merged_text, encoding='utf-8')
            subtitle_parts.save_subtitle_parts(srt_path, merged_parts)

        ep_num = int(args['episode_number']) if args.get('episode_number') is not None else torrent.episode_number(ep_label)
        downloader.register_custom_subtitle(
            srt_path,
            magnet=magnet,
            file_index=file_index,
            file_name=file_name,
            stream_url=reg_stream_url,
            anime_id=args.get('anime_id'),
            episode_number=ep_num,
            source_type='archive' if reg_stream_url else 'torrent',
            subtitle_sid=subtitle_sid,
        )
        self._bridge.call_live('refresh_ui', {})
        is_overlay = False if is_ass else downloader.is_segment_custom_subtitle(srt_path)
        live_reloaded = self.reload_live_custom_subtitle(
            args,
            srt_path,
            is_overlay=is_overlay,
            subtitle_sid=subtitle_sid,
        )
        return {
            'srt_path': str(srt_path),
            'subtitle_path': str(srt_path),
            'format': desired_ext,
            'parts_active': ['episode'] if is_ass else list(merged_parts.keys()),
            'shifted_by_seconds': shifted_by,
            'subtitle_sid': subtitle_sid,
            'is_overlay': is_overlay,
            'live_reloaded': live_reloaded,
        }

    def reload_live_custom_subtitle(
        self,
        args: dict[str, Any],
        srt_path: Path,
        *,
        is_overlay: bool,
        subtitle_sid: int | None,
    ) -> bool:
        """Hot-load or reload a custom .srt in the matching running mpv instance via IPC."""
        try:
            live_player = self._bridge.find_matching_live_player(args)
            if not live_player or not live_player.get('ipc_ready'):
                return False
            ipc_sock = str(live_player.get('ipc_socket') or '').strip()
            if not ipc_sock or not Path(ipc_sock).exists():
                return False

            def _find_ext_track_id(track_list: Any) -> int | None:
                if not isinstance(track_list, list):
                    return None
                target_str = str(srt_path)
                target_name = srt_path.name
                for track in track_list:
                    if not isinstance(track, dict) or track.get('type') != 'sub' or not track.get('external'):
                        continue
                    ext_fn = str(track.get('external-filename') or '')
                    if ext_fn == target_str or (ext_fn and Path(ext_fn).name == target_name):
                        tid = track.get('id')
                        if isinstance(tid, int):
                            return tid
                return None

            tracks = app_control.send_mpv_ipc_command(ipc_sock, ['get_property', 'track-list'])
            ext_id = _find_ext_track_id(tracks)
            if ext_id is not None:
                app_control.send_mpv_ipc_command(ipc_sock, ['sub-reload', ext_id])
            else:
                app_control.send_mpv_ipc_command(ipc_sock, ['sub-add', str(srt_path), 'auto', srt_path.name])
                tracks = app_control.send_mpv_ipc_command(ipc_sock, ['get_property', 'track-list'])
                ext_id = _find_ext_track_id(tracks)
            if ext_id is None:
                return False

            # Keep embedded dialogue primary (sid); layer OP/ED as secondary track.
            if is_overlay:
                if subtitle_sid is not None and int(subtitle_sid) > 0:
                    app_control.send_mpv_ipc_command(ipc_sock, ['set_property', 'sid', int(subtitle_sid)])
                app_control.send_mpv_ipc_command(ipc_sock, ['set_property', 'secondary-sid', int(ext_id)])
                app_control.send_mpv_ipc_command(ipc_sock, ['set_property', 'secondary-sub-pos', 100])
                app_control.send_mpv_ipc_command(ipc_sock, ['set_property', 'secondary-sub-ass-override', 'no'])
            else:
                app_control.send_mpv_ipc_command(ipc_sock, ['set_property', 'sid', int(ext_id)])
            return True
        except Exception:
            return False

    def get_custom_subtitle_status(self, args: dict[str, Any]) -> dict[str, Any]:
        raw_file_path = args.get('file_path')
        eff_name = args.get('file_name') or (Path(raw_file_path).name if raw_file_path else None)
        rec = downloader.find_custom_subtitle_record(
            magnet=args.get('magnet'),
            file_index=args.get('file_index'),
            file_name=eff_name,
            stream_url=args.get('stream_url'),
        )
        if rec is None:
            return {'attached': False}
        srt_path, meta = rec
        fmt = srt_path.suffix.lstrip('.').lower() or 'srt'
        parts = subtitle_parts.load_subtitle_parts(srt_path)
        parts_keys = [k for k in subtitle_parts.VALID_PART_ROLES if parts.get(k)]
        if fmt in {'ass', 'ssa'} and not parts_keys:
            parts_keys = ['episode']
        preview = srt_path.read_text(encoding='utf-8', errors='replace')[:4000]
        return {
            'attached': True,
            'srt_path': str(srt_path),
            'subtitle_path': str(srt_path),
            'format': fmt,
            'parts': parts_keys,
            'is_overlay': False if fmt in {'ass', 'ssa'} else downloader.is_segment_custom_subtitle(srt_path),
            'subtitle_sid': meta.get('subtitle_sid'),
            'srt_preview': preview,
            'text_preview': preview,
        }

    def remove_custom_subtitle(self, args: dict[str, Any]) -> dict[str, Any]:
        rec = downloader.find_custom_subtitle_record(
            magnet=args.get('magnet'),
            file_index=args.get('file_index'),
            file_name=args.get('file_name'),
            stream_url=args.get('stream_url'),
        )
        if rec is not None:
            subtitle_parts.delete_subtitle_parts(rec[0])
        removed = downloader.remove_custom_subtitle(
            magnet=args.get('magnet'),
            file_index=args.get('file_index'),
            file_name=args.get('file_name'),
            stream_url=args.get('stream_url'),
            delete_file=bool(args.get('delete_file', True)),
        )
        if removed:
            self._bridge.call_live('refresh_ui', {})
        return {'removed': bool(removed)}
