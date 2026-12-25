"""Concurrent episode downloader manager and Episode Options dialog (multi-subs & OP/ED)."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import gi

gi.require_version('Adw', '1')
gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk

from ..services import downloader, lastfm, media_probe, torrent
from ..storage import settings, watch_progress
from .i18n import tr
from .loader import load_ui

if TYPE_CHECKING:
    from .contracts import AnimeAppProtocol


class EpisodeOptionsUI:
    if TYPE_CHECKING:
        download_revealer: Gtk.Revealer
        download_title_label: Gtk.Label
        download_status_label: Gtk.Label
        download_cancel_button: Gtk.Button

    def _download_manager_lock(self: AnimeAppProtocol) -> threading.RLock:
        lock = getattr(self, '_downloads_lock', None)
        if lock is None:
            lock = threading.RLock()
            self._downloads_lock = lock
        return lock

    @staticmethod
    def _resolve_anime_title(anime_obj: Any, item_obj: dict[str, Any] | None) -> str:
        item_dict = item_obj if isinstance(item_obj, dict) else {}
        candidates = [
            (anime_obj or {}).get('display_title') if isinstance(anime_obj, dict) else None,
            (anime_obj or {}).get('title') if isinstance(anime_obj, dict) else None,
            item_dict.get('display_title'),
            item_dict.get('anime_title'),
            item_dict.get('title'),
        ]
        for cand in candidates:
            if isinstance(cand, dict):
                text = cand.get('english') or cand.get('romaji') or cand.get('native')
                if text and str(text).strip():
                    return str(text).strip()
            elif cand and str(cand).strip():
                return str(cand).strip()
        return 'Anime'

    def _active_downloads_map(self: AnimeAppProtocol) -> dict[str, dict[str, Any]]:
        mapping = getattr(self, 'active_downloads', None)
        if mapping is None:
            mapping = {}
            self.active_downloads = mapping
        return mapping

    def _episode_download_hash(
        self: AnimeAppProtocol,
        item: dict[str, Any],
        *,
        file_index: int | None = None,
        file_name: str | None = None,
        stream_url: str | None = None,
    ) -> str:
        direct_url = stream_url or (item.get('stream_url') if isinstance(item, dict) else None)
        magnet = item.get('magnet') if isinstance(item, dict) else None
        return downloader.episode_download_hash(
            magnet=magnet,
            file_index=file_index,
            file_name=file_name,
            stream_url=direct_url,
        )

    def find_downloaded_episode(
        self: AnimeAppProtocol,
        item: dict[str, Any],
        *,
        file_index: int | None = None,
        file_name: str | None = None,
        stream_url: str | None = None,
    ) -> Path | None:
        direct_url = stream_url or (item.get('stream_url') if isinstance(item, dict) else None)
        magnet = item.get('magnet') if isinstance(item, dict) else None
        return downloader.find_existing_download(
            magnet=magnet,
            file_index=file_index,
            file_name=file_name,
            stream_url=direct_url,
        )

    def find_custom_subtitle_file(
        self: AnimeAppProtocol,
        item: dict[str, Any],
        *,
        file_index: int | None = None,
        file_name: str | None = None,
        stream_url: str | None = None,
    ) -> Path | None:
        direct_url = stream_url or (item.get('stream_url') if isinstance(item, dict) else None)
        magnet = item.get('magnet') if isinstance(item, dict) else None
        return downloader.find_custom_subtitle(
            magnet=magnet,
            file_index=file_index,
            file_name=file_name,
            stream_url=direct_url,
        )

    def _refresh_download_banner(self: AnimeAppProtocol) -> bool:
        if not hasattr(self, 'download_revealer'):
            return False
        with self._download_manager_lock():
            tasks = [t for t in self._active_downloads_map().values() if t.get('status') == 'downloading']
        if not tasks:
            self.download_revealer.set_reveal_child(False)
            return False
        active = tasks[0]
        extra = f' (+{len(tasks) - 1})' if len(tasks) > 1 else ''
        self.download_title_label.set_text(f"{active['title']}{extra}")
        self.download_status_label.set_text(active.get('status_text') or tr('Baixando…'))
        self.download_revealer.set_reveal_child(True)
        return False

    def cancel_active_download(self: AnimeAppProtocol, dl_hash: str | None = None) -> None:
        target_task = None
        with self._download_manager_lock():
            tasks = self._active_downloads_map()
            if dl_hash and dl_hash in tasks:
                target_task = tasks[dl_hash]
            else:
                for candidate in tasks.values():
                    if candidate.get('status') == 'downloading':
                        target_task = candidate
                        break
        if target_task is None:
            return
        cancel_event = target_task.get('cancel_event')
        if cancel_event is not None:
            cancel_event.set()
        target_task['status_text'] = tr('Cancelando download…')
        self._refresh_download_banner()
        self.refresh_download_indicators()

    def _sync_download_button_widget(
        self: AnimeAppProtocol,
        button: Gtk.Button | None,
        item: dict[str, Any],
        *,
        file_index: int | None = None,
        file_name: str | None = None,
        stream_url: str | None = None,
    ) -> None:
        if button is None:
            return
        dl_hash = self._episode_download_hash(
            item, file_index=file_index, file_name=file_name, stream_url=stream_url,
        )
        with self._download_manager_lock():
            active = self._active_downloads_map().get(dl_hash)
            is_downloading = bool(active and active.get('status') == 'downloading')
            pct = float(active.get('percent') or 0.0) if is_downloading else 0.0
        existing = None if is_downloading else self.find_downloaded_episode(
            item, file_index=file_index, file_name=file_name, stream_url=stream_url,
        )
        button.remove_css_class('success')
        button.remove_css_class('accent')
        if is_downloading:
            button.set_icon_name('process-stop-symbolic')
            button.add_css_class('accent')
            button.set_tooltip_text(tr(f'Baixando ({int(round(pct))}%) — clique para cancelar'))
        elif existing is not None:
            button.set_icon_name('emblem-ok-symbolic')
            button.add_css_class('success')
            button.set_tooltip_text(tr(f'Baixado em {existing.name} (clique para opções)'))
        else:
            button.set_icon_name('folder-download-symbolic')
            button.set_tooltip_text(tr('Baixar episódio'))

    def refresh_download_indicators(self: AnimeAppProtocol) -> bool:
        batch = getattr(self, 'selected_batch', None)
        if batch:
            for _num, _fn, row, file in getattr(self, 'batch_episode_rows', []):
                btn = getattr(self, 'batch_download_buttons', {}).get(id(row))
                self._sync_download_button_widget(
                    btn,
                    batch,
                    file_index=file.get('index'),
                    file_name=file.get('name'),
                    stream_url=file.get('url'),
                )
        for item, btn in getattr(self, 'release_download_buttons', []):
            self._sync_download_button_widget(
                btn,
                item,
                file_index=item.get('file_index'),
                file_name=item.get('file_name') or item.get('title'),
                stream_url=item.get('stream_url'),
            )
        modal_refresh = getattr(self, '_active_episode_options_refresh', None)
        if callable(modal_refresh):
            modal_refresh()
        return False

    def trigger_row_download(
        self: AnimeAppProtocol,
        item: dict[str, Any],
        *,
        file_index: int | None = None,
        file_name: str | None = None,
        episode_number: int | None = None,
        stream_url: str | None = None,
        track_progress: bool = True,
    ) -> None:
        dl_hash = self._episode_download_hash(
            item, file_index=file_index, file_name=file_name, stream_url=stream_url,
        )
        with self._download_manager_lock():
            active = self._active_downloads_map().get(dl_hash)
            if active and active.get('status') == 'downloading':
                self.cancel_active_download(dl_hash)
                return
        existing = self.find_downloaded_episode(
            item, file_index=file_index, file_name=file_name, stream_url=stream_url,
        )
        if existing is not None:
            self.open_episode_options(
                item,
                file_index=file_index,
                file_name=file_name,
                episode_number=episode_number,
                stream_url=stream_url,
                track_progress=track_progress,
            )
            return
        self.start_episode_download(
            item,
            file_index=file_index,
            file_name=file_name,
            episode_number=episode_number,
            stream_url=stream_url,
            track_progress=track_progress,
        )

    def start_episode_download(
        self: AnimeAppProtocol,
        item: dict[str, Any],
        *,
        use_current_anime: bool = True,
        file_index: int | None = None,
        file_name: str | None = None,
        episode_number: int | None = None,
        stream_url: str | None = None,
        track_progress: bool = True,
    ) -> str | None:
        direct_url = stream_url or item.get('stream_url')
        dl_hash = self._episode_download_hash(
            item, file_index=file_index, file_name=file_name, stream_url=direct_url,
        )
        if not dl_hash:
            self.show_notice(tr('Não foi possível identificar a fonte deste episódio.'))
            return None

        existing = self.find_downloaded_episode(
            item, file_index=file_index, file_name=file_name, stream_url=direct_url,
        )
        if existing is not None:
            self.show_notice(tr(f'Episódio já baixado em {existing.name}.'))
            self.refresh_download_indicators()
            return dl_hash

        anime = self.current_anime if use_current_anime else None
        anime_id = (anime or {}).get('id') or item.get('anilist_id')
        anime_title = self._resolve_anime_title(anime, item)
        display_name = file_name or item.get('title') or 'episode.mkv'
        if track_progress and episode_number is None and file_name:
            episode_number = torrent.episode_number(file_name)

        dest_path = downloader.build_download_path(
            anime_title,
            display_name,
            dl_hash,
            fallback_title=item.get('title', 'Anime'),
        )
        cancel_event = threading.Event()
        task: dict[str, Any] = {
            'hash': dl_hash,
            'title': Path(display_name).name,
            'dest_path': dest_path,
            'percent': 0.0,
            'downloaded': 0,
            'total': 0,
            'status': 'downloading',
            'status_text': tr('Preparando download…'),
            'cancel_event': cancel_event,
            'process': None,
        }

        with self._download_manager_lock():
            tasks = self._active_downloads_map()
            existing_active = tasks.get(dl_hash)
            if existing_active and existing_active.get('status') == 'downloading':
                self.show_notice(tr('Este episódio já está sendo baixado.'))
                return dl_hash
            tasks[dl_hash] = task

        self._refresh_download_banner()
        self.refresh_download_indicators()

        def on_progress(pct: float, downloaded: int, total: int, status_msg: str) -> None:
            with self._download_manager_lock():
                task['percent'] = pct
                task['downloaded'] = downloaded
                task['total'] = total
                task['status_text'] = tr(status_msg)
            GLib.idle_add(self._refresh_download_banner)
            GLib.idle_add(self.refresh_download_indicators)

        def worker() -> None:
            try:
                if direct_url:
                    final_path = downloader.download_http_file(
                        direct_url,
                        dest_path,
                        on_progress=on_progress,
                        cancel_event=cancel_event,
                    )
                else:
                    final_path = downloader.download_torrent_file(
                        item['magnet'],
                        file_index,
                        dest_path,
                        child_env=self._child_environment() if hasattr(self, '_child_environment') else None,
                        on_progress=on_progress,
                        cancel_event=cancel_event,
                        process_callback=lambda proc: task.__setitem__('process', proc),
                    )
                downloader.register_download(
                    final_path,
                    magnet=item.get('magnet'),
                    file_index=file_index,
                    file_name=file_name or final_path.name,
                    stream_url=direct_url,
                    anime_id=anime_id if track_progress else None,
                    episode_number=episode_number if track_progress else None,
                    source_type='archive' if direct_url else 'torrent',
                )
                with self._download_manager_lock():
                    task['status'] = 'completed'
                    task['status_text'] = tr('Download concluído')
                GLib.idle_add(self.show_notice, tr(f'Download concluído: {final_path.name}'))
            except Exception as error:
                cancelled = cancel_event.is_set()
                with self._download_manager_lock():
                    task['status'] = 'cancelled' if cancelled else 'failed'
                    task['status_text'] = str(error)
                if cancelled:
                    GLib.idle_add(self.show_notice, tr('Download cancelado.'))
                else:
                    GLib.idle_add(self.show_notice, tr(f'Falha ao baixar {Path(display_name).name}: {error}'))
            finally:
                with self._download_manager_lock():
                    if self._active_downloads_map().get(dl_hash) is task:
                        self._active_downloads_map().pop(dl_hash, None)
                GLib.idle_add(self._refresh_download_banner)
                GLib.idle_add(self.refresh_download_indicators)

        threading.Thread(target=worker, daemon=True).start()
        return dl_hash

    @staticmethod
    def _format_subtitle_track_title(track: dict[str, Any]) -> str:
        lang = str(track.get('language') or 'und').upper()
        title = str(track.get('title') or '').strip()
        num = int(track.get('sid') or 1)
        if title:
            return f'#{num} · {lang} · {title}'
        return f'#{num} · {lang}'

    @staticmethod
    def _format_subtitle_track_subtitle(track: dict[str, Any]) -> str:
        parts = [str(track.get('codec') or 'unknown').upper()]
        if track.get('is_default'):
            parts.append(tr('padrão'))
        if track.get('is_forced'):
            parts.append(tr('forçada'))
        parts.append(tr('texto') if track.get('is_text') else tr('imagem — sem prévia em texto'))
        return ' · '.join(parts)

    @staticmethod
    def _format_chapter_subtitle(chapter: dict[str, Any]) -> str:
        start = watch_progress.format_timestamp(chapter.get('start', 0))
        end = watch_progress.format_timestamp(chapter.get('end', 0))
        dur = int(round(float(chapter.get('duration') or 0)))
        role = chapter.get('role')
        base = f'{start} → {end} ({dur}s)'
        if role == 'op':
            return tr(f'Opening detectada · {base}')
        if role == 'ed':
            return tr(f'Ending detectada · {base}')
        return base

    def open_episode_options(
        self: AnimeAppProtocol,
        item: dict[str, Any],
        *,
        use_current_anime: bool = True,
        file_index: int | None = None,
        file_name: str | None = None,
        episode_number: int | None = None,
        stream_url: str | None = None,
        track_progress: bool = True,
    ) -> None:
        direct_url = stream_url or item.get('stream_url')
        dl_hash = self._episode_download_hash(
            item, file_index=file_index, file_name=file_name, stream_url=direct_url,
        )
        builder = load_ui('episode_options_window')
        window = builder.get_object('episode_options_window')
        window.set_transient_for(self.window)
        options_stack = builder.get_object('options_stack')

        source_row = builder.get_object('source_row')
        download_state_row = builder.get_object('download_state_row')
        download_button = builder.get_object('download_button')
        delete_download_button = builder.get_object('delete_download_button')
        download_progress_box = builder.get_object('download_progress_box')
        download_progress_bar = builder.get_object('download_progress_bar')
        download_progress_label = builder.get_object('download_progress_label')
        subtitles_group = builder.get_object('subtitles_group')
        subtitle_track_dropdown = builder.get_object('subtitle_track_dropdown')
        subtitle_track_model = builder.get_object('subtitle_track_model')
        preview_subtitles_button = builder.get_object('preview_subtitles_button')
        edit_subtitles_button = builder.get_object('edit_subtitles_button')
        subtitle_preview_frame = builder.get_object('subtitle_preview_frame')
        subtitle_preview_text = builder.get_object('subtitle_preview_text')
        chapters_group = builder.get_object('chapters_group')
        op_chapter_combo = builder.get_object('op_chapter_combo')
        op_chapter_model = builder.get_object('op_chapter_model')
        ed_chapter_combo = builder.get_object('ed_chapter_combo')
        ed_chapter_model = builder.get_object('ed_chapter_model')
        op_start_entry = builder.get_object('op_start_entry')
        op_end_entry = builder.get_object('op_end_entry')
        ed_start_entry = builder.get_object('ed_start_entry')
        ed_end_entry = builder.get_object('ed_end_entry')
        custom_sub_row = builder.get_object('custom_sub_row')
        clear_custom_sub_button = builder.get_object('clear_custom_sub_button')
        target_op_btn = builder.get_object('target_op_btn')
        target_ed_btn = builder.get_object('target_ed_btn')
        target_ep_btn = builder.get_object('target_ep_btn')
        target_window_label = builder.get_object('target_window_label')
        extract_op_audio_button = builder.get_object('extract_op_audio_button')
        extract_op_timing_button = builder.get_object('extract_op_timing_button')
        copy_ai_prompt_button = builder.get_object('copy_ai_prompt_button')
        op_loading_box = builder.get_object('op_loading_box')
        op_loading_spinner = builder.get_object('op_loading_spinner')
        op_loading_stage_label = builder.get_object('op_loading_stage_label')
        op_loading_detail_label = builder.get_object('op_loading_detail_label')
        op_loading_progress = builder.get_object('op_loading_progress')
        op_timing_info_label = builder.get_object('op_timing_info_label')
        paste_ai_srt_button = builder.get_object('paste_ai_srt_button')
        copy_op_timing_button = builder.get_object('copy_op_timing_button')
        save_op_srt_button = builder.get_object('save_op_srt_button')
        copy_op_audio_button = builder.get_object('copy_op_audio_button')
        open_op_folder_button = builder.get_object('open_op_folder_button')
        use_custom_sub_button = builder.get_object('use_custom_sub_button')
        op_timing_frame = builder.get_object('op_timing_frame')
        op_timing_text = builder.get_object('op_timing_text')
        footer_status_label = builder.get_object('footer_status_label')
        play_now_button = builder.get_object('play_now_button')

        display_name = file_name or item.get('title') or tr('Episódio')
        source_row.set_title(Path(display_name).name)
        size_text = str(item.get('size') or '').strip()
        origin_text = tr('Internet Archive') if direct_url else tr('BitTorrent / Nyaa')
        source_row.set_subtitle(f'{origin_text} · {size_text}' if size_text else origin_text)

        state: dict[str, Any] = {
            'closed': False,
            'selected_sid': None,
            'extract_tracks': [],
            'subtitle_rows': [],
            'chapter_rows': [],
            'chapter_controls': [],
            'chapters_list': [],
            'op_chapter': None,
            'ed_chapter': None,
            'op_manual': False,
            'ed_manual': False,
            'syncing_entries': False,
            'syncing_combos': False,
            'extracted_audio_paths': {'op': None, 'ed': None},
            'editor_is_relative': False,
            'last_op_output_path': None,
            'custom_sub_path': None,
            'custom_sub_parts': {},
            'offline_label': tr('Não baixado'),
            'theme_summary': '',
            'theme_by_role': {},
            'songrec_by_role': {},
            'probe': None,
            'last_probed_source': None,
            'torrent_stream_url': None,
            'bridge_owner': '',
            'bridge_cancel': threading.Event(),
            'editor_loading': False,
            'editor_loading_started_at': 0.0,
            'editor_loading_tick_source': 0,
            'editor_loading_is_remote': False,
            'editor_loading_note': '',
        }
        state['bridge_owner'] = f'episode-options-{id(state)}'

        def clear_group_rows(group: Adw.PreferencesGroup, row_list: list[Any]) -> None:
            for old_row in row_list:
                group.remove(old_row)
            row_list.clear()

        def active_segment_role() -> str:
            if target_ed_btn.get_active():
                return 'ed'
            if target_ep_btn.get_active():
                return 'episode'
            return 'op'

        def segment_entries(role: str) -> tuple[Gtk.Entry, Gtk.Entry]:
            return (ed_start_entry, ed_end_entry) if role == 'ed' else (op_start_entry, op_end_entry)

        def fill_segment_entries(role: str, start_sec: float, end_sec: float) -> None:
            if role not in {'op', 'ed'}:
                return
            s_entry, e_entry = segment_entries(role)
            state['syncing_entries'] = True
            try:
                s_entry.set_text(media_probe.format_editable_timestamp(start_sec))
                e_entry.set_text(media_probe.format_editable_timestamp(end_sec))
            finally:
                state['syncing_entries'] = False

        def current_segment_window(role: str) -> tuple[float, float] | None:
            if role not in {'op', 'ed'}:
                return None
            s_entry, e_entry = segment_entries(role)
            s_val = media_probe.parse_timestamp_seconds(s_entry.get_text())
            e_val = media_probe.parse_timestamp_seconds(e_entry.get_text())
            if s_val is not None and e_val is not None and e_val > s_val:
                return float(s_val), float(e_val)
            ch = state.get('ed_chapter' if role == 'ed' else 'op_chapter')
            if ch and float(ch.get('end') or 0) > float(ch.get('start') or 0):
                return float(ch['start']), float(ch['end'])
            return None

        def current_op_window() -> tuple[float, float] | None:
            return current_segment_window('op')

        def current_ed_window() -> tuple[float, float] | None:
            return current_segment_window('ed')

        def update_footer_status() -> None:
            parts = state.get('custom_sub_parts') or {}
            active_keys = [k.upper() if k in {'op', 'ed'} else tr('Episódio') for k in ('op', 'ed', 'episode') if parts.get(k)]
            if active_keys:
                sub_msg = tr(f"mpv: legenda {' + '.join(active_keys)}")
            elif state.get('custom_sub_path') is not None:
                sub_msg = tr('mpv: legenda personalizada')
            else:
                sub_msg = tr('mpv: faixa interna')
            footer_status_label.set_text(f"{state['offline_label']} · {sub_msg}")

        def refresh_target_ui() -> None:
            role = active_segment_role()
            is_ep = role == 'episode'
            extract_op_audio_button.set_sensitive(not is_ep)
            extract_op_timing_button.set_sensitive(not is_ep)
            if role == 'ed':
                use_custom_sub_button.set_label(tr('Aplicar ED no mpv'))
                win = current_ed_window()
                if win:
                    s_t = media_probe.format_editable_timestamp(win[0])
                    e_t = media_probe.format_editable_timestamp(win[1])
                    target_window_label.set_text(tr(f'Ending · {s_t} → {e_t}'))
                else:
                    target_window_label.set_text(tr('Ending · defina o intervalo na aba OP/ED'))
            elif role == 'episode':
                use_custom_sub_button.set_label(tr('Aplicar no mpv'))
                target_window_label.set_text(tr('Episódio completo'))
            else:
                use_custom_sub_button.set_label(tr('Aplicar OP no mpv'))
                win = current_op_window()
                if win:
                    s_t = media_probe.format_editable_timestamp(win[0])
                    e_t = media_probe.format_editable_timestamp(win[1])
                    target_window_label.set_text(tr(f'Opening · {s_t} → {e_t}'))
                else:
                    target_window_label.set_text(tr('Opening · defina o intervalo na aba OP/ED'))
            # Keep editor_is_relative aligned with the newly active target window
            raw_txt = op_timing_text.get_buffer().get_text(
                op_timing_text.get_buffer().get_start_iter(),
                op_timing_text.get_buffer().get_end_iter(),
                True,
            )
            win = current_segment_window(role)
            if win and raw_txt.strip():
                state['editor_is_relative'] = media_probe.should_shift_relative_srt(
                    raw_txt, win[0], win[1], explicit_relative=False,
                )
            else:
                state['editor_is_relative'] = False

        def refresh_chapter_selections() -> None:
            op_ch = state.get('op_chapter')
            ed_ch = state.get('ed_chapter')
            chapters = state['chapters_list']
            state['syncing_combos'] = True
            try:
                op_idx = (chapters.index(op_ch) + 1) if op_ch in chapters else 0
                ed_idx = (chapters.index(ed_ch) + 1) if ed_ch in chapters else 0
                op_chapter_combo.set_selected(op_idx)
                ed_chapter_combo.set_selected(ed_idx)
            finally:
                state['syncing_combos'] = False
            for ctrl in state['chapter_controls']:
                ch = ctrl['chapter']
                if ch is op_ch:
                    ch['role'] = 'op'
                elif ch is ed_ch:
                    ch['role'] = 'ed'
                else:
                    ch['role'] = None
                ctrl['row'].set_subtitle(self._format_chapter_subtitle(ch))
                ctrl['op_btn'].remove_css_class('suggested-action')
                ctrl['ed_btn'].remove_css_class('suggested-action')
                if ch is op_ch:
                    ctrl['op_btn'].add_css_class('suggested-action')
                if ch is ed_ch:
                    ctrl['ed_btn'].add_css_class('suggested-action')
            refresh_target_ui()

        def select_chapter_role(chapter: dict[str, Any] | None, role: str, *, force_set: bool = False) -> None:
            key = 'ed_chapter' if role == 'ed' else 'op_chapter'
            other_key = 'op_chapter' if role == 'ed' else 'ed_chapter'
            manual_key = 'ed_manual' if role == 'ed' else 'op_manual'
            if chapter is None:
                state[key] = None
            elif not force_set and state.get(key) is chapter:
                state[key] = None
            else:
                state[key] = chapter
                state[manual_key] = False
                if state.get(other_key) is chapter:
                    state[other_key] = None
                fill_segment_entries(role, float(chapter['start']), float(chapter['end']))
                if role == 'ed':
                    target_ed_btn.set_active(True)
                else:
                    target_op_btn.set_active(True)
            refresh_chapter_selections()

        def on_chapter_combo_changed(role: str) -> None:
            if state['syncing_combos']:
                return
            combo = ed_chapter_combo if role == 'ed' else op_chapter_combo
            idx = int(combo.get_selected())
            chapters = state['chapters_list']
            if idx <= 0 or (idx - 1) >= len(chapters):
                select_chapter_role(None, role, force_set=True)
            else:
                select_chapter_role(chapters[idx - 1], role, force_set=True)

        def on_segment_entry_changed(role: str) -> None:
            if state['syncing_entries']:
                return
            key = 'ed_chapter' if role == 'ed' else 'op_chapter'
            manual_key = 'ed_manual' if role == 'ed' else 'op_manual'
            state[manual_key] = True
            ch = state.get(key)
            if ch is not None:
                s_entry, e_entry = segment_entries(role)
                s_val = media_probe.parse_timestamp_seconds(s_entry.get_text())
                e_val = media_probe.parse_timestamp_seconds(e_entry.get_text())
                if s_val is None or e_val is None or abs(s_val - float(ch['start'])) > 0.25 or abs(e_val - float(ch['end'])) > 0.25:
                    state[key] = None
                    refresh_chapter_selections()
                    return
            refresh_target_ui()

        def populate_probe_results(
            probe_data: dict[str, Any] | None,
            error_msg: str | None = None,
            expected_source: str | None = None,
        ) -> bool:
            if state['closed']:
                return False
            if expected_source is not None and state['last_probed_source'] != expected_source:
                return False
            clear_group_rows(subtitles_group, state['subtitle_rows'])
            clear_group_rows(chapters_group, state['chapter_rows'])

            state['syncing_combos'] = True
            try:
                op_chapter_model.splice(0, op_chapter_model.get_n_items(), [tr('Manual / Nenhum')])
                ed_chapter_model.splice(0, ed_chapter_model.get_n_items(), [tr('Manual / Nenhum')])
            finally:
                state['syncing_combos'] = False

            if error_msg or not probe_data:
                state['chapters_list'] = []
                op_chapter_combo.set_sensitive(False)
                ed_chapter_combo.set_sensitive(False)
                row = Adw.ActionRow(
                    title=tr('Inspeção indisponível'),
                    subtitle=error_msg or tr('Baixe o episódio para inspecionar faixas de legenda e capítulos.'),
                )
                subtitles_group.add(row)
                state['subtitle_rows'].append(row)
                preview_subtitles_button.set_sensitive(False)
                edit_subtitles_button.set_sensitive(False)
                ch_row = Adw.ActionRow(
                    title=tr('Capítulos não inspecionados'),
                    subtitle=tr('Disponível para streams HTTP (com ffprobe) ou arquivos já baixados.'),
                )
                chapters_group.add(ch_row)
                state['chapter_rows'].append(ch_row)
                return False

            state['probe'] = probe_data
            tracks = probe_data.get('subtitle_tracks') or []
            while subtitle_track_model.get_n_items() > 0:
                subtitle_track_model.remove(0)
            subtitle_track_model.append(tr('Automática (primeira com falas)'))
            state['extract_tracks'].clear()
            text_tracks = [t for t in tracks if t.get('is_text')]
            for t in text_tracks:
                state['extract_tracks'].append(t)
                subtitle_track_model.append(self._format_subtitle_track_title(t))
            subtitle_track_dropdown.set_sensitive(bool(text_tracks))
            subtitle_track_dropdown.set_selected(0)
            if not tracks:
                row = Adw.ActionRow(
                    title=tr('Nenhuma legenda embutida encontrada'),
                    subtitle=tr('Este arquivo não possui faixas de legenda internas.'),
                )
                subtitles_group.add(row)
                state['subtitle_rows'].append(row)
                preview_subtitles_button.set_sensitive(False)
                edit_subtitles_button.set_sensitive(False)
            else:
                default_row = Adw.ActionRow(
                    title=tr('Padrão automático do mpv'),
                    subtitle=tr('Mantém a escolha padrão do reprodutor.'),
                )
                default_radio = Gtk.CheckButton(valign=Gtk.Align.CENTER)
                default_radio.set_active(state['selected_sid'] is None)
                def on_default_radio_toggled(btn: Gtk.CheckButton) -> None:
                    if not btn.get_active():
                        return
                    state['selected_sid'] = None
                    subtitle_track_dropdown.set_selected(0)

                default_radio.connect('toggled', on_default_radio_toggled)
                default_row.add_prefix(default_radio)
                default_row.set_activatable_widget(default_radio)
                subtitles_group.add(default_row)
                state['subtitle_rows'].append(default_row)

                first_text_sid = None
                for track in tracks:
                    sid = int(track['sid'])
                    if first_text_sid is None and track.get('is_text'):
                        first_text_sid = sid
                    row = Adw.ActionRow(
                        title=self._format_subtitle_track_title(track),
                        subtitle=self._format_subtitle_track_subtitle(track),
                    )
                    radio = Gtk.CheckButton(group=default_radio, valign=Gtk.Align.CENTER)
                    radio.set_active(state['selected_sid'] == sid)

                    def on_track_radio_toggled(btn: Gtk.CheckButton, target_sid: int = sid, target_track: dict[str, Any] = track) -> None:
                        if not btn.get_active():
                            return
                        state['selected_sid'] = target_sid
                        if target_track in state['extract_tracks']:
                            subtitle_track_dropdown.set_selected(state['extract_tracks'].index(target_track) + 1)

                    radio.connect('toggled', on_track_radio_toggled)
                    row.add_prefix(radio)
                    row.set_activatable_widget(radio)
                    subtitles_group.add(row)
                    state['subtitle_rows'].append(row)
                preview_subtitles_button.set_sensitive(first_text_sid is not None)
                edit_subtitles_button.set_sensitive(first_text_sid is not None)

            chapters = probe_data.get('chapters') or []
            state['chapter_controls'].clear()
            state['chapters_list'] = list(chapters)
            state['op_chapter'] = probe_data.get('op_chapter')
            state['ed_chapter'] = probe_data.get('ed_chapter')
            if state['op_chapter'] and not state['op_manual']:
                fill_segment_entries('op', float(state['op_chapter']['start']), float(state['op_chapter']['end']))
            if state['ed_chapter'] and not state['ed_manual']:
                fill_segment_entries('ed', float(state['ed_chapter']['start']), float(state['ed_chapter']['end']))
            combo_items = [tr('Manual / Nenhum')]
            for ch in chapters:
                ch_title = str(ch.get('title') or tr('Capítulo'))
                s_lbl = watch_progress.format_timestamp(float(ch.get('start') or 0.0))
                e_lbl = watch_progress.format_timestamp(float(ch.get('end') or 0.0))
                combo_items.append(f'{ch_title} · {s_lbl} → {e_lbl}')
            state['syncing_combos'] = True
            try:
                op_chapter_model.splice(0, op_chapter_model.get_n_items(), combo_items)
                ed_chapter_model.splice(0, ed_chapter_model.get_n_items(), combo_items)
            finally:
                state['syncing_combos'] = False
            op_chapter_combo.set_sensitive(bool(chapters))
            ed_chapter_combo.set_sensitive(bool(chapters))
            if not chapters:
                ch_row = Adw.ActionRow(
                    title=tr('Nenhum capítulo embutido no vídeo'),
                    subtitle=tr('Não há marcadores de capítulo neste arquivo.'),
                )
                chapters_group.add(ch_row)
                state['chapter_rows'].append(ch_row)
                refresh_chapter_selections()
            else:
                for ch in chapters:
                    ch_row = Adw.ActionRow(
                        title=str(ch.get('title') or tr('Capítulo')),
                        subtitle=self._format_chapter_subtitle(ch),
                    )
                    actions_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4, valign=Gtk.Align.CENTER)
                    op_btn = Gtk.Button(label='OP', tooltip_text=tr('Definir este capítulo como Opening'))
                    op_btn.add_css_class('flat')
                    op_btn.connect('clicked', lambda *_a, target_ch=ch: select_chapter_role(target_ch, 'op'))
                    ed_btn = Gtk.Button(label='ED', tooltip_text=tr('Definir este capítulo como Ending'))
                    ed_btn.add_css_class('flat')
                    ed_btn.connect('clicked', lambda *_a, target_ch=ch: select_chapter_role(target_ch, 'ed'))
                    actions_box.append(op_btn)
                    actions_box.append(ed_btn)
                    ch_row.add_suffix(actions_box)
                    chapters_group.add(ch_row)
                    state['chapter_rows'].append(ch_row)
                    state['chapter_controls'].append({'chapter': ch, 'row': ch_row, 'op_btn': op_btn, 'ed_btn': ed_btn})
                refresh_chapter_selections()
            return False

        def release_torrent_bridge() -> None:
            state['bridge_cancel'].set()
            magnet_link = str(item.get('magnet') or '').strip()
            if magnet_link and not direct_url and state.get('torrent_stream_url'):
                torrent.release_torrent_stream(magnet_link, file_index, owner=state['bridge_owner'])
            state['torrent_stream_url'] = None

        def start_probe_if_needed() -> None:
            local_file = self.find_downloaded_episode(
                item, file_index=file_index, file_name=file_name, stream_url=direct_url,
            )
            magnet_link = str(item.get('magnet') or '').strip()
            probe_target: str | Path | None = local_file if local_file else (direct_url or state.get('torrent_stream_url'))
            if probe_target is None and not magnet_link:
                state['last_probed_source'] = None
                populate_probe_results(
                    None,
                    tr('Para torrents, informe um link magnet válido ou baixe o episódio.'),
                )
                return
            source_key = str(probe_target) if probe_target is not None else f'magnet:{magnet_link}:{file_index}'
            if source_key == state['last_probed_source']:
                return
            state['last_probed_source'] = source_key
            state['bridge_cancel'].clear()

            clear_group_rows(subtitles_group, state['subtitle_rows'])
            initial_sub = (
                str(probe_target.name)
                if isinstance(probe_target, Path)
                else tr('Conectando aos peers do torrent…' if (probe_target is None and magnet_link) else 'Consultando cabeçalho do vídeo…')
            )
            loading_row = Adw.ActionRow(
                title=tr('Analisando faixas de legenda e capítulos…'),
                subtitle=initial_sub,
            )
            subtitles_group.add(loading_row)
            state['subtitle_rows'].append(loading_row)
            preview_subtitles_button.set_sensitive(False)
            edit_subtitles_button.set_sensitive(False)

            def probe_worker() -> None:
                try:
                    target = probe_target
                    if target is None and magnet_link:
                        def _on_bridge_status(msg: str) -> None:
                            if state['closed']:
                                return
                            GLib.idle_add(lambda m=msg: (loading_row.set_subtitle(tr(m)), False)[1])

                        bridge_url = torrent.acquire_torrent_stream_url(
                            magnet_link,
                            file_index,
                            owner=state['bridge_owner'],
                            on_status=_on_bridge_status,
                            cancel_event=state['bridge_cancel'],
                        )
                        if state['closed']:
                            torrent.release_torrent_stream(magnet_link, file_index, owner=state['bridge_owner'])
                            return
                        state['torrent_stream_url'] = bridge_url
                        target = bridge_url
                        GLib.idle_add(lambda: (loading_row.set_subtitle(tr('Consultando cabeçalho do vídeo…')), False)[1])
                    if target is None:
                        raise RuntimeError(tr('Fonte de mídia indisponível.'))
                    data = media_probe.probe_media(target)
                    GLib.idle_add(populate_probe_results, data, None, source_key)
                except Exception as exc:
                    GLib.idle_add(populate_probe_results, None, str(exc), source_key)

            threading.Thread(target=probe_worker, daemon=True).start()

        def refresh_modal_state() -> None:
            if state['closed']:
                return
            with self._download_manager_lock():
                active = self._active_downloads_map().get(dl_hash)
                is_downloading = bool(active and active.get('status') == 'downloading')
                pct = float(active.get('percent') or 0.0) if is_downloading else 0.0
                status_text = str(active.get('status_text') or '') if is_downloading else ''
            existing = None if is_downloading else self.find_downloaded_episode(
                item, file_index=file_index, file_name=file_name, stream_url=direct_url,
            )
            download_button.remove_css_class('destructive-action')
            download_button.remove_css_class('suggested-action')
            if is_downloading:
                download_state_row.set_subtitle(status_text or tr('Baixando…'))
                download_button.set_label(tr('Cancelar download'))
                download_button.add_css_class('destructive-action')
                download_button.set_sensitive(True)
                delete_download_button.set_visible(False)
                download_progress_box.set_visible(True)
                download_progress_bar.set_fraction(min(1.0, max(0.0, pct / 100.0)))
                download_progress_bar.set_text(f'{int(round(pct))}%')
                download_progress_label.set_text(status_text)
                play_now_button.set_label(tr('Assistir via stream'))
                state['offline_label'] = tr(f'Baixando ({int(round(pct))}%)')
            elif existing is not None:
                download_state_row.set_subtitle(tr(f'Baixado em {existing}'))
                download_button.set_label(tr('Já baixado'))
                download_button.set_sensitive(False)
                delete_download_button.set_visible(True)
                download_progress_box.set_visible(False)
                play_now_button.set_label(tr('Assistir arquivo local'))
                state['offline_label'] = tr('Arquivo local')
                if state['last_probed_source'] != str(existing):
                    start_probe_if_needed()
            else:
                download_state_row.set_subtitle(tr('Não baixado'))
                download_button.set_label(tr('Baixar episódio'))
                download_button.add_css_class('suggested-action')
                download_button.set_sensitive(True)
                delete_download_button.set_visible(False)
                download_progress_box.set_visible(False)
                play_now_button.set_label(tr('Assistir com estas opções'))
                state['offline_label'] = tr('Não baixado')
            update_footer_status()

        def on_download_clicked(*_args) -> None:
            with self._download_manager_lock():
                active = self._active_downloads_map().get(dl_hash)
                is_downloading = bool(active and active.get('status') == 'downloading')
            if is_downloading:
                self.cancel_active_download(dl_hash)
            else:
                self.start_episode_download(
                    item,
                    use_current_anime=use_current_anime,
                    file_index=file_index,
                    file_name=file_name,
                    episode_number=episode_number,
                    stream_url=direct_url,
                    track_progress=track_progress,
                )
            refresh_modal_state()

        def on_delete_clicked(*_args) -> None:
            downloader.remove_download_record(
                magnet=item.get('magnet'),
                file_index=file_index,
                file_name=file_name,
                stream_url=direct_url,
                delete_file=True,
            )
            state['last_probed_source'] = None
            state['probe'] = None
            self.refresh_download_indicators()
            start_probe_if_needed()
            self.show_notice(tr('Arquivo baixado removido.'))

        def custom_subtitle_target_path() -> Path:
            anime_title = self._resolve_anime_title(
                self.current_anime if use_current_anime else None,
                item,
            )
            return downloader.build_custom_subtitle_path(
                anime_title,
                str(display_name),
                dl_hash,
                fallback_title=anime_title,
            )

        def custom_parts_path() -> Path:
            target = state.get('custom_sub_path') or custom_subtitle_target_path()
            return Path(str(target) + '.parts.json')

        def load_custom_parts() -> None:
            p_path = custom_parts_path()
            parts: dict[str, str] = {}
            if p_path.is_file():
                try:
                    raw = json.loads(p_path.read_text(encoding='utf-8'))
                    if isinstance(raw, dict):
                        parts = {
                            str(k): str(v)
                            for k, v in raw.items()
                            if k in {'op', 'ed', 'episode'} and str(v).strip()
                        }
                except (OSError, json.JSONDecodeError):
                    parts = {}
            state['custom_sub_parts'] = parts

        def save_custom_parts() -> None:
            parts = state.get('custom_sub_parts') or {}
            p_path = custom_parts_path()
            if not parts:
                p_path.unlink(missing_ok=True)
                return
            p_path.parent.mkdir(parents=True, exist_ok=True)
            p_path.write_text(json.dumps(parts, ensure_ascii=False, indent=2), encoding='utf-8')

        def refresh_custom_subtitle_state() -> None:
            custom_path = self.find_custom_subtitle_file(
                item, file_index=file_index, file_name=file_name, stream_url=direct_url,
            )
            state['custom_sub_path'] = custom_path
            if custom_path is not None:
                parts = state.get('custom_sub_parts') or {}
                active_keys = [k.upper() if k in {'op', 'ed'} else tr('Episódio') for k in ('op', 'ed', 'episode') if parts.get(k)]
                if active_keys:
                    custom_sub_row.set_subtitle(tr(f"Ativa no mpv ({' + '.join(active_keys)}): {custom_path.name}"))
                else:
                    custom_sub_row.set_subtitle(tr(f'Ativa no mpv: {custom_path.name}'))
                clear_custom_sub_button.set_visible(True)
                state['last_op_output_path'] = custom_path
                open_op_folder_button.set_visible(True)
            else:
                custom_sub_row.set_subtitle(tr('Nenhuma legenda editada vinculada a este episódio'))
                clear_custom_sub_button.set_visible(False)
            update_footer_status()

        def get_editor_text() -> str:
            buf = op_timing_text.get_buffer()
            return buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True)

        def set_editor_text(text: str, *, is_relative: bool = False) -> None:
            op_timing_text.get_buffer().set_text(text)
            state['editor_is_relative'] = is_relative

        def show_timing_info(message: str) -> None:
            op_timing_info_label.set_text(message)
            op_timing_info_label.set_visible(bool(message.strip()))

        def _format_elapsed(seconds: int) -> str:
            mins, secs = divmod(max(0, int(seconds)), 60)
            return f'{mins}:{secs:02d}'

        def set_editor_actions_sensitive(enabled: bool) -> None:
            extract_op_audio_button.set_sensitive(enabled)
            extract_op_timing_button.set_sensitive(enabled)
            copy_ai_prompt_button.set_sensitive(enabled)
            if not enabled:
                preview_subtitles_button.set_sensitive(False)
                edit_subtitles_button.set_sensitive(False)
            else:
                tracks = (state.get('probe') or {}).get('subtitle_tracks') or []
                has_text = any(t.get('is_text') for t in tracks)
                preview_subtitles_button.set_sensitive(has_text)
                edit_subtitles_button.set_sensitive(has_text)

        def update_editor_loading_detail() -> None:
            elapsed = int(time.monotonic() - float(state.get('editor_loading_started_at') or time.monotonic()))
            elapsed_text = _format_elapsed(elapsed)
            note = str(state.get('editor_loading_note') or '').strip()
            if state.get('editor_loading_is_remote'):
                if elapsed >= 25:
                    detail = tr(f'Tempo: {elapsed_text} · Link remoto ainda respondendo… Baixe o episódio para resposta instantânea.')
                elif elapsed >= 10:
                    detail = (
                        tr(f'Tempo: {elapsed_text} · Vídeo não baixado — {note} (pode levar alguns segundos)')
                        if note
                        else tr(f'Tempo: {elapsed_text} · Vídeo não baixado — aguardando servidor remoto…')
                    )
                elif note:
                    detail = tr(f'Tempo: {elapsed_text} · Vídeo não baixado — {note}')
                else:
                    detail = tr(f'Tempo: {elapsed_text} · Vídeo não baixado — buscando dados do servidor…')
            elif note:
                detail = tr(f'Tempo: {elapsed_text} · {note}')
            else:
                detail = tr(f'Tempo decorrido: {elapsed_text}')
            op_loading_detail_label.set_text(detail)

        def tick_editor_loading() -> bool:
            if state['closed'] or not state.get('editor_loading'):
                state['editor_loading_tick_source'] = 0
                return False
            op_loading_progress.pulse()
            update_editor_loading_detail()
            return True

        def stop_editor_loading_timer() -> None:
            source_id = int(state.get('editor_loading_tick_source') or 0)
            if source_id:
                GLib.source_remove(source_id)
                state['editor_loading_tick_source'] = 0

        def begin_editor_loading(stage: str, *, note: str = '', is_remote: bool = False) -> None:
            stop_editor_loading_timer()
            state['editor_loading'] = True
            state['editor_loading_started_at'] = time.monotonic()
            state['editor_loading_is_remote'] = bool(is_remote)
            state['editor_loading_note'] = note
            set_editor_actions_sensitive(False)
            op_timing_info_label.set_visible(False)
            op_loading_stage_label.set_text(stage)
            update_editor_loading_detail()
            op_loading_box.set_visible(True)
            op_loading_spinner.start()
            op_loading_progress.pulse()
            state['editor_loading_tick_source'] = GLib.timeout_add(120, tick_editor_loading)

        def update_editor_loading(stage: str | None = None, note: str | None = None) -> bool:
            if state['closed'] or not state.get('editor_loading'):
                return False
            if stage is not None:
                op_loading_stage_label.set_text(stage)
            if note is not None:
                state['editor_loading_note'] = note
            update_editor_loading_detail()
            return False

        def end_editor_loading() -> None:
            state['editor_loading'] = False
            stop_editor_loading_timer()
            op_loading_spinner.stop()
            op_loading_box.set_visible(False)
            set_editor_actions_sensitive(True)

        def selected_extract_track() -> dict[str, Any] | None:
            idx = int(subtitle_track_dropdown.get_selected())
            if idx > 0 and (idx - 1) < len(state['extract_tracks']):
                return state['extract_tracks'][idx - 1]
            return None

        def run_subtitle_extract(*, send_to_editor: bool) -> None:
            probe_data = state.get('probe') or {}
            tracks = probe_data.get('subtitle_tracks') or []
            if not tracks:
                return
            chosen = selected_extract_track()
            if chosen is None and state['selected_sid'] is not None:
                chosen = next((t for t in tracks if int(t['sid']) == int(state['selected_sid'])), None)
            if chosen is None:
                chosen = next((t for t in tracks if t.get('is_text')), tracks[0])
            if not chosen.get('is_text'):
                target_frame = op_timing_frame if send_to_editor else subtitle_preview_frame
                target_view = op_timing_text if send_to_editor else subtitle_preview_text
                target_frame.set_visible(True)
                target_view.get_buffer().set_text(
                    tr('A faixa selecionada é baseada em imagem (PGS/VobSub) e não pode ser exibida como texto.')
                )
                return

            src = active_media_source()
            if src is None:
                return

            role = active_segment_role()
            start_sec = None
            end_sec = None
            if role == 'op':
                op_win = current_op_window()
                if not op_win:
                    if not send_to_editor:
                        subtitle_preview_frame.set_visible(True)
                        subtitle_preview_text.get_buffer().set_text(
                            tr('Nenhum capítulo de Opening foi identificado neste arquivo.')
                        )
                    else:
                        show_timing_info(tr('Nenhum capítulo de Opening foi identificado neste arquivo.'))
                    return
                start_sec, end_sec = op_win
            elif role == 'ed':
                ed_win = current_ed_window()
                if not ed_win:
                    if not send_to_editor:
                        subtitle_preview_frame.set_visible(True)
                        subtitle_preview_text.get_buffer().set_text(
                            tr('Nenhum capítulo de Ending foi identificado neste arquivo.')
                        )
                    else:
                        show_timing_info(tr('Nenhum capítulo de Ending foi identificado neste arquivo.'))
                    return
                start_sec, end_sec = ed_win

            is_remote = media_probe.is_remote_source(src)
            if send_to_editor:
                begin_editor_loading(
                    tr('Carregando falas para o editor…'),
                    note=tr('Baixando legenda da faixa selecionada…' if is_remote else 'Lendo legenda da faixa selecionada…'),
                    is_remote=is_remote,
                )
            else:
                set_editor_actions_sensitive(False)
                subtitle_preview_frame.set_visible(True)
                subtitle_preview_text.get_buffer().set_text(
                    tr('Baixando falas da legenda do link remoto…' if is_remote else 'Extraindo falas da legenda…')
                )
            sub_idx = int(chosen['subtitle_index'])

            def extract_worker() -> None:
                err_msg = None
                cues: list[dict[str, Any]] = []
                try:
                    cues = media_probe.extract_subtitle_cues(
                        src,
                        subtitle_index=sub_idx,
                        start=start_sec,
                        end=end_sec,
                    )
                except Exception as exc:
                    err_msg = str(exc)

                def apply_text() -> bool:
                    if state['closed']:
                        return False
                    if send_to_editor:
                        end_editor_loading()
                    else:
                        set_editor_actions_sensitive(True)
                    if err_msg:
                        msg = tr(f'Não foi possível extrair a legenda: {err_msg}')
                        if send_to_editor:
                            show_timing_info(msg)
                        else:
                            subtitle_preview_text.get_buffer().set_text(msg)
                        return False
                    if not cues:
                        empty_msg = tr('Nenhuma fala encontrada neste trecho para a faixa selecionada.')
                        if send_to_editor:
                            show_timing_info(empty_msg)
                        else:
                            subtitle_preview_text.get_buffer().set_text(empty_msg)
                        return False
                    if send_to_editor:
                        set_editor_text(media_probe.cues_to_srt(cues), is_relative=False)
                        show_timing_info(
                            tr('Faixa carregada no editor interno (tempos originais do episódio). Edite e clique em “Usar no mpv”.')
                        )
                    else:
                        lines = [
                            f"[{watch_progress.format_timestamp(c['start'])} → {watch_progress.format_timestamp(c['end'])}] {c['text']}"
                            for c in cues
                        ]
                        subtitle_preview_text.get_buffer().set_text('\n'.join(lines))
                    return False

                GLib.idle_add(apply_text)

            threading.Thread(target=extract_worker, daemon=True).start()

        def on_preview_subtitles(*_args) -> None:
            run_subtitle_extract(send_to_editor=False)

        def on_edit_subtitles(*_args) -> None:
            run_subtitle_extract(send_to_editor=True)

        def active_media_source() -> str | Path | None:
            local_file = self.find_downloaded_episode(
                item, file_index=file_index, file_name=file_name, stream_url=direct_url,
            )
            if local_file:
                return local_file
            return direct_url or state.get('torrent_stream_url')

        def can_stream_torrent_source() -> bool:
            return bool(
                str(item.get('magnet') or '').strip()
                and not direct_url
                and self.find_downloaded_episode(
                    item, file_index=file_index, file_name=file_name, stream_url=direct_url,
                ) is None
            )

        def resolve_source_in_worker(src_initial: str | Path | None) -> str | Path | None:
            if src_initial is not None:
                return src_initial
            magnet_link = str(item.get('magnet') or '').strip()
            if not magnet_link or direct_url:
                return None
            GLib.idle_add(
                update_editor_loading,
                None,
                tr('Conectando aos peers do torrent para acessar o trecho…'),
            )
            bridge_url = torrent.acquire_torrent_stream_url(
                magnet_link,
                file_index,
                owner=state['bridge_owner'],
                cancel_event=state['bridge_cancel'],
            )
            if state['closed']:
                torrent.release_torrent_stream(magnet_link, file_index, owner=state['bridge_owner'])
                return None
            state['torrent_stream_url'] = bridge_url
            return bridge_url

        def segment_output_base_path(role: str, start_sec: float, end_sec: float) -> Path:
            anime_title = self._resolve_anime_title(
                self.current_anime if use_current_anime else None,
                item,
            )
            folder = settings.downloads_directory() / downloader.sanitize_folder_name(anime_title)
            ep_stem = downloader.sanitize_filename(Path(str(display_name)).stem)
            tag = 'ED' if role == 'ed' else 'OP'
            start_tag = media_probe.format_editable_timestamp(start_sec).replace(':', 'm').replace('.', '_')
            end_tag = media_probe.format_editable_timestamp(end_sec).replace(':', 'm').replace('.', '_')
            return folder / f'{ep_stem} - {tag} [{start_tag}-{end_tag}]'

        def selected_text_subtitle_index() -> tuple[int | None, bool]:
            explicit = selected_extract_track()
            if explicit is not None:
                return int(explicit['subtitle_index']), True
            probe_data = state.get('probe') or {}
            tracks = probe_data.get('subtitle_tracks') or []
            if state['selected_sid'] is not None:
                match = next((t for t in tracks if int(t['sid']) == int(state['selected_sid'])), None)
                if match and match.get('is_text'):
                    return int(match['subtitle_index']), True
            first_text = next((t for t in tracks if t.get('is_text')), None)
            return (int(first_text['subtitle_index']), False) if first_text else (None, False)

        def _report_timing_stage(kind: str, info: Any) -> None:
            if state['closed']:
                return
            if kind == 'subtitle_track' and isinstance(info, dict):
                sid = info.get('sid') or '?'
                lang = str(info.get('language') or 'und').upper()
                GLib.idle_add(
                    update_editor_loading,
                    None,
                    tr(f'Lendo falas da faixa #{sid} ({lang})…'),
                )
            elif kind == 'silence_detect':
                GLib.idle_add(
                    update_editor_loading,
                    None,
                    tr('Analisando pausas no áudio para gerar timings…'),
                )

        def start_audio_extraction() -> None:
            role = active_segment_role()
            role_name = tr('Ending') if role == 'ed' else tr('Opening')
            role_tag = 'ED' if role == 'ed' else 'OP'
            win = current_segment_window(role)
            if not win:
                show_timing_info(tr(f'Selecione um capítulo {role_tag} ou informe Início e Fim da {role_name}.'))
                return
            src = active_media_source()
            can_torrent = can_stream_torrent_source()
            if src is None and not can_torrent:
                show_timing_info(tr(f'Para torrents, baixe o episódio primeiro para extrair o áudio da {role_name}.'))
                return
            start_sec, end_sec = win
            dest_wav = segment_output_base_path(role, start_sec, end_sec).with_suffix('.wav')
            is_remote = bool(can_torrent or (src is not None and media_probe.is_remote_source(src)))
            begin_editor_loading(
                tr(f'Extraindo áudio da {role_name}…'),
                note=tr('Conectando ao torrent / baixando apenas o trecho (.wav)…' if is_remote else 'Convertendo trecho para .wav…'),
                is_remote=is_remote,
            )

            def worker() -> None:
                err_msg = None
                saved_path: Path | None = None
                songrec_label = ''
                try:
                    resolved_src = resolve_source_in_worker(src)
                    if resolved_src is None:
                        raise RuntimeError(tr('Fonte de mídia indisponível.'))
                    saved_path = media_probe.extract_audio_segment(resolved_src, start_sec, end_sec, dest_wav)
                    if saved_path is not None and media_probe.find_songrec():
                        GLib.idle_add(
                            update_editor_loading,
                            tr('Identificando música (SongRec)…'),
                            tr('Reconhecendo a faixa pelo áudio extraído…'),
                        )
                        rec = media_probe.identify_song_with_songrec(saved_path)
                        songrec_label = (rec or {}).get('label') or ''
                except Exception as exc:
                    err_msg = str(exc)

                def finish_audio() -> bool:
                    if state['closed']:
                        return False
                    end_editor_loading()
                    if saved_path is not None:
                        state['extracted_audio_paths'][role] = saved_path
                        state['songrec_by_role'][str(saved_path)] = songrec_label
                        state['last_op_output_path'] = saved_path
                        copy_op_audio_button.set_visible(True)
                        open_op_folder_button.set_visible(True)
                        s_srt = media_probe.format_srt_timestamp(start_sec)
                        e_srt = media_probe.format_srt_timestamp(end_sec)
                        dur_s = end_sec - start_sec
                        info_lines = [
                            tr(f'Áudio da {role_name} salvo em: {saved_path}'),
                            tr(f'Trecho no episódio: {s_srt} → {e_srt} ({dur_s:.2f}s)'),
                        ]
                        if songrec_label:
                            info_lines.append(tr(f'Música identificada (SongRec): {songrec_label}'))
                        elif not media_probe.find_songrec():
                            info_lines.append(tr('Dica: instale o `songrec` no sistema para identificar automaticamente a música desta OP/ED.'))
                        info_lines.append(tr('Use “Prompt p/ IA” e “Copiar .wav” (ou “Abrir pasta”) para enviar à IA.'))
                        show_timing_info('\n'.join(info_lines))
                        self.show_notice(tr(f'Áudio da {role_name} extraído: {saved_path.name}'))
                    else:
                        show_timing_info(tr(f'Não foi possível extrair o áudio: {err_msg}'))
                    return False

                GLib.idle_add(finish_audio)

            threading.Thread(target=worker, daemon=True).start()

        def on_extract_op_audio(*_args) -> None:
            start_audio_extraction()

        def on_extract_op_timing(*_args) -> None:
            role = active_segment_role()
            if role not in {'op', 'ed'}:
                show_timing_info(tr('Selecione Opening (OP) ou Ending (ED) no seletor de alvo acima.'))
                return
            role_name = tr('Ending') if role == 'ed' else tr('Opening')
            role_tag = 'ED' if role == 'ed' else 'OP'
            win = current_segment_window(role)
            if not win:
                show_timing_info(tr(f'Selecione um capítulo {role_tag} ou informe Início e Fim da {role_name}.'))
                return
            start_sec, end_sec = win
            src = active_media_source()
            probe_data = state.get('probe') or {}
            tracks = probe_data.get('subtitle_tracks') or []
            sub_idx, strict_sub = selected_text_subtitle_index()
            extracted_audio = state['extracted_audio_paths'].get(role)

            is_remote = bool(can_stream_torrent_source() or (src is not None and media_probe.is_remote_source(src)))
            begin_editor_loading(
                tr(f'Gerando timing da {role_name}…'),
                note=tr('Analisando legendas ou pausas do áudio…'),
                is_remote=is_remote,
            )

            def worker() -> None:
                try:
                    resolved_src = resolve_source_in_worker(src)
                    if resolved_src is not None:
                        report = media_probe.build_segment_timing_report(
                            resolved_src,
                            start_sec,
                            end_sec,
                            segment_role=role,
                            audio_path=extracted_audio,
                            subtitle_tracks=tracks,
                            selected_sub_index=sub_idx,
                            strict_track=strict_sub,
                            on_stage=_report_timing_stage,
                        )
                    else:
                        dur_s = end_sec - start_sec
                        lbl = 'Ending' if role == 'ed' else 'Opening'
                        srt_text = f"1\n{media_probe.format_srt_timestamp(0.0)} --> {media_probe.format_srt_timestamp(dur_s)}\n[{lbl}]\n"
                        report = {
                            'role': role,
                            'start_srt': media_probe.format_srt_timestamp(start_sec),
                            'end_srt': media_probe.format_srt_timestamp(end_sec),
                            'duration': dur_s,
                            'start_ass': media_probe.format_ass_timestamp(start_sec),
                            'end_ass': media_probe.format_ass_timestamp(end_sec),
                            'existing_sub_track': None,
                            'relative_cues': [],
                            'audio_segments': [],
                            'srt_text': srt_text,
                        }
                    err_msg = None
                except Exception as exc:
                    report = None
                    err_msg = str(exc)

                def finish_timing() -> bool:
                    if state['closed']:
                        return False
                    end_editor_loading()
                    if report is None:
                        show_timing_info(tr(f'Falha ao gerar timing: {err_msg}'))
                        return False
                    set_editor_text(report['srt_text'].strip() + '\n', is_relative=True)
                    if state.get('last_op_output_path'):
                        open_op_folder_button.set_visible(True)

                    if report.get('relative_cues'):
                        track_meta = report.get('existing_sub_track') or {}
                        track_label = self._format_subtitle_track_title(track_meta) if track_meta else ''
                        source_note = (
                            tr(f'Timings extraídos da faixa {track_label} (ajustados para 00:00).')
                            if track_label
                            else tr('Timings extraídos da faixa de legenda encontrada no trecho (ajustados para 00:00).')
                        )
                    elif report.get('audio_segments'):
                        cnt = len(report['audio_segments'])
                        source_note = tr(f'{cnt} trechos detectados automaticamente pelas pausas do áudio (relativos a 00:00).')
                    else:
                        source_note = tr('Modelo inicial gerado para o intervalo completo (sincronizado a partir de 00:00).')

                    show_timing_info('\n'.join([
                        tr(f"Episódio (SRT): {report['start_srt']} → {report['end_srt']} ({report['duration']:.2f}s)"),
                        tr(f"Episódio (ASS): {report['start_ass']} → {report['end_ass']}"),
                        source_note,
                    ]))
                    return False

                GLib.idle_add(finish_timing)

            threading.Thread(target=worker, daemon=True).start()

        def _copy_prompt_with_audio(extracted_path: Path | None, *, missing_torrent_media: bool = False) -> None:
            role = active_segment_role()
            prompt_role = role if role in {'op', 'ed'} else 'op'
            win = current_segment_window(role)
            anime_title = self._resolve_anime_title(
                self.current_anime if use_current_anime else None,
                item,
            )
            role_theme = state['theme_by_role'].get(prompt_role) or state.get('theme_summary') or None
            songrec_song = state['songrec_by_role'].get(str(extracted_path)) if extracted_path else None
            prompt_text = media_probe.build_ai_translation_prompt(
                anime_title=anime_title,
                segment_role=prompt_role,
                theme_summary=role_theme,
                songrec_song=songrec_song or None,
                srt_text=get_editor_text(),
                audio_filename=Path(extracted_path).name if extracted_path else None,
                segment_start=win[0] if win else None,
                segment_end=win[1] if win else None,
            )
            window.get_clipboard().set(prompt_text)
            if extracted_path and not state.get('last_op_output_path'):
                state['last_op_output_path'] = extracted_path
            if extracted_path:
                copy_op_audio_button.set_visible(True)
                open_op_folder_button.set_visible(True)
                song_note = tr(f' Música: {songrec_song}.') if songrec_song else ''
                songrec_tip = (
                    tr(' Dica: instale o `songrec` no sistema para identificar a música automaticamente.')
                    if (not songrec_song and not media_probe.find_songrec())
                    else ''
                )
                show_timing_info(
                    tr(f'Prompt copiado!{song_note} Envie junto com o áudio ({Path(extracted_path).name}) usando “Copiar .wav” ou “Abrir pasta” e depois clique em “Colar da IA”.{songrec_tip}')
                )
            elif missing_torrent_media:
                show_timing_info(
                    tr('Prompt copiado sem áudio/timings porque este episódio de torrent ainda não foi baixado — baixe-o na aba “Arquivo e Player” para extrair .wav e falas.')
                )
            else:
                show_timing_info(tr('Prompt copiado! Cole na IA, copie a resposta e clique em “Colar da IA”.'))
            self.show_notice(tr('Prompt para IA copiado para a área de transferência.'))

        def on_copy_ai_prompt(*_args) -> None:
            role = active_segment_role()
            role_tag = 'ED' if role == 'ed' else 'OP'
            editor_txt = get_editor_text()
            extracted = state['extracted_audio_paths'].get(role) if role in {'op', 'ed'} else None
            existing_audio = Path(extracted) if extracted and Path(extracted).is_file() else None
            win = current_segment_window(role)
            src = active_media_source()
            can_torrent = can_stream_torrent_source()
            has_streamable_src = src is not None or can_torrent
            is_placeholder = media_probe.is_placeholder_srt(editor_txt)

            need_audio = bool(is_placeholder and win is not None and role in {'op', 'ed'} and existing_audio is None and has_streamable_src)
            need_timing = bool(is_placeholder and win is not None and (has_streamable_src or existing_audio is not None))
            has_songrec = bool(media_probe.find_songrec())
            need_songrec = bool(
                has_songrec
                and (existing_audio is not None or need_audio)
                and (existing_audio is None or str(existing_audio) not in state['songrec_by_role'])
            )

            if not (need_audio or need_songrec or need_timing):
                missing_torrent = bool(not has_streamable_src and existing_audio is None and is_placeholder and role in {'op', 'ed'})
                _copy_prompt_with_audio(existing_audio, missing_torrent_media=missing_torrent)
                return

            total_steps = int(need_audio) + int(need_songrec) + int(need_timing)
            is_remote = bool(can_torrent or (src is not None and media_probe.is_remote_source(src)))
            probe_data = state.get('probe') or {}
            tracks = probe_data.get('subtitle_tracks') or []
            sub_idx, strict_sub = selected_text_subtitle_index()
            dest_wav = (
                segment_output_base_path(role, win[0], win[1]).with_suffix('.wav')
                if (need_audio and win is not None)
                else None
            )

            if need_audio:
                initial_stage = tr(
                    f'Etapa 1/{total_steps} · Extraindo áudio ({role_tag}) do link remoto…'
                    if is_remote
                    else f'Etapa 1/{total_steps} · Extraindo áudio ({role_tag})…'
                )
                initial_note = tr('Baixando apenas o trecho selecionado (.wav)…' if is_remote else 'Convertendo trecho para .wav…')
            elif need_songrec:
                initial_stage = tr(f'Etapa 1/{total_steps} · Identificando música (SongRec)…')
                initial_note = tr('Reconhecendo a faixa pelo áudio…')
            else:
                initial_stage = tr(f'Etapa 1/{total_steps} · Detectando falas e timing ({role_tag})…')
                initial_note = tr('Analisando legendas ou pausas do áudio…')

            begin_editor_loading(initial_stage, note=initial_note, is_remote=is_remote)

            def ai_prompt_worker() -> None:
                audio_file = existing_audio
                songrec_label: str | None = None
                srt_out = ''
                err_msg: str | None = None
                step_num = 0
                resolved_src = src

                if need_audio or need_timing:
                    try:
                        resolved_src = resolve_source_in_worker(src)
                    except Exception as exc:
                        err_msg = str(exc)
                        resolved_src = None

                if err_msg is None and need_audio and win is not None and dest_wav is not None and resolved_src is not None:
                    step_num += 1
                    try:
                        saved = media_probe.extract_audio_segment(resolved_src, win[0], win[1], dest_wav)
                        audio_file = saved
                    except Exception as exc:
                        err_msg = str(exc)

                    def _record_audio(path_obj: Path | None) -> bool:
                        if state['closed'] or path_obj is None:
                            return False
                        state['extracted_audio_paths'][role] = path_obj
                        state['last_op_output_path'] = path_obj
                        copy_op_audio_button.set_visible(True)
                        open_op_folder_button.set_visible(True)
                        return False

                    if audio_file is not None:
                        GLib.idle_add(_record_audio, audio_file)

                if err_msg is None and need_songrec and audio_file is not None and audio_file.is_file():
                    step_num += 1
                    GLib.idle_add(
                        update_editor_loading,
                        tr(f'Etapa {step_num}/{total_steps} · Identificando música (SongRec)…'),
                        tr('Reconhecendo a faixa pelo áudio extraído…'),
                    )
                    try:
                        rec = media_probe.identify_song_with_songrec(audio_file)
                        songrec_label = (rec or {}).get('label') or ''
                    except Exception:
                        songrec_label = ''

                if err_msg is None and need_timing and win is not None:
                    step_num += 1
                    GLib.idle_add(
                        update_editor_loading,
                        tr(f'Etapa {step_num}/{total_steps} · Detectando falas e timing ({role_tag})…'),
                        tr('Analisando legendas ou pausas do áudio…'),
                    )
                    try:
                        report = media_probe.build_segment_timing_report(
                            resolved_src if resolved_src is not None else audio_file,
                            win[0],
                            win[1],
                            segment_role=role,
                            audio_path=audio_file,
                            subtitle_tracks=tracks,
                            selected_sub_index=sub_idx,
                            strict_track=strict_sub,
                            on_stage=_report_timing_stage,
                        )
                        srt_out = (report.get('srt_text') or '').strip()
                    except Exception:
                        srt_out = ''

                def finish_prompt() -> bool:
                    if state['closed']:
                        return False
                    end_editor_loading()
                    if err_msg is not None:
                        show_timing_info(tr(f'Não foi possível preparar o prompt (falha ao extrair áudio): {err_msg}'))
                        return False
                    if songrec_label is not None and audio_file is not None:
                        state['songrec_by_role'][str(audio_file)] = songrec_label
                    if srt_out:
                        set_editor_text(srt_out + '\n', is_relative=True)
                    _copy_prompt_with_audio(audio_file)
                    return False

                GLib.idle_add(finish_prompt)

            threading.Thread(target=ai_prompt_worker, daemon=True).start()

        def on_copy_op_audio(*_args) -> None:
            role = active_segment_role()
            audio_paths = state['extracted_audio_paths']
            target = audio_paths.get(role) if role in {'op', 'ed'} else (audio_paths.get('op') or audio_paths.get('ed'))
            if not target or not Path(target).is_file():
                show_timing_info(tr('Extraia o áudio primeiro clicando em “Extrair áudio”.'))
                return
            path_obj = Path(target)
            if hasattr(self, 'copy_file_to_clipboard'):
                self.copy_file_to_clipboard(path_obj, show_toast=False)
            else:
                gfile = Gio.File.new_for_path(str(path_obj))
                file_val = GObject.Value(Gio.File, gfile)
                file_provider = Gdk.ContentProvider.new_for_value(file_val)
                uri_bytes = GLib.Bytes.new(f'{gfile.get_uri()}\r\n'.encode('utf-8'))
                uri_provider = Gdk.ContentProvider.new_for_bytes('text/uri-list', uri_bytes)
                window.get_clipboard().set_content(Gdk.ContentProvider.new_union([file_provider, uri_provider]))
            show_timing_info(tr(f'Arquivo de áudio copiado ({path_obj.name}). Cole no chat da IA ou use “Abrir pasta”.'))
            self.show_notice(tr(f'Áudio copiado: {path_obj.name}'))

        def on_paste_ai_srt(*_args) -> None:
            def _apply_clipboard(clip, res) -> None:
                try:
                    raw_clip = clip.read_text_finish(res) or ''
                except Exception:
                    show_timing_info(tr('Não foi possível ler texto da área de transferência. Use Ctrl+V direto no editor.'))
                    return
                cleaned = media_probe.sanitize_ai_srt_response(raw_clip)
                if not cleaned:
                    show_timing_info(tr('A área de transferência está vazia. Copie o .srt da IA primeiro.'))
                    return
                role = active_segment_role()
                win = current_segment_window(role)
                is_rel = bool(
                    win
                    and media_probe.should_shift_relative_srt(
                        cleaned, win[0], win[1], explicit_relative=False,
                    )
                )
                set_editor_text(cleaned, is_relative=is_rel)
                apply_lbl = use_custom_sub_button.get_label() or tr('Aplicar no mpv')
                show_timing_info(tr(f'Resposta da IA colada no editor. Clique em “{apply_lbl}” para aplicar.'))
                self.show_notice(tr('Legenda colada no editor.'))

            window.get_clipboard().read_text_async(None, _apply_clipboard)

        def on_copy_op_timing(*_args) -> None:
            srt_text = get_editor_text().strip()
            if not srt_text:
                return
            window.get_clipboard().set(srt_text + '\n')
            show_timing_info(tr('Conteúdo .srt copiado para a área de transferência.'))
            self.show_notice(tr('Timing .srt copiado para a área de transferência.'))

        def on_save_op_srt(*_args) -> None:
            srt_text = get_editor_text().strip()
            if not srt_text:
                return
            role = active_segment_role()
            seg_win = current_segment_window(role)
            if seg_win:
                srt_path = segment_output_base_path(role, seg_win[0], seg_win[1]).with_suffix('.srt')
            else:
                srt_path = custom_subtitle_target_path()
            srt_path.parent.mkdir(parents=True, exist_ok=True)
            srt_path.write_text(srt_text + '\n', encoding='utf-8')
            state['last_op_output_path'] = srt_path
            open_op_folder_button.set_visible(True)
            show_timing_info(tr(f'Arquivo .srt salvo em: {srt_path}'))
            self.show_notice(tr(f'Arquivo .srt salvo em: {srt_path.name}'))

        def on_use_custom_sub(*_args) -> None:
            raw_text = media_probe.sanitize_ai_srt_response(get_editor_text()).strip()
            if not raw_text:
                return
            role = active_segment_role()
            final_text = raw_text
            shifted_applied = 0.0
            win = current_segment_window(role)
            if win and media_probe.should_shift_relative_srt(
                raw_text,
                win[0],
                win[1],
                explicit_relative=bool(state.get('editor_is_relative')),
            ):
                shifted_applied = float(win[0])
                final_text = media_probe.shift_srt_timestamps(raw_text, shifted_applied)
                set_editor_text(final_text.strip() + '\n', is_relative=False)

            if role in {'op', 'ed'}:
                parts = {k: v for k, v in (state.get('custom_sub_parts') or {}).items() if k in {'op', 'ed'}}
                parts[role] = final_text.strip() + '\n'
                state['custom_sub_parts'] = parts
                merged_text = media_probe.merge_srt_segments(list(parts.values())) or (final_text.strip() + '\n')
            else:
                state['custom_sub_parts'] = {'episode': final_text.strip() + '\n'}
                merged_text = final_text.strip() + '\n'

            srt_path = custom_subtitle_target_path()
            srt_path.parent.mkdir(parents=True, exist_ok=True)
            srt_path.write_text(merged_text.strip() + '\n', encoding='utf-8')
            save_custom_parts()
            embedded_sid = state.get('selected_sid')
            if embedded_sid is None and role in {'op', 'ed'}:
                embedded_sid = media_probe.pick_default_subtitle_sid(
                    (state.get('probe') or {}).get('subtitle_tracks')
                )
            downloader.register_custom_subtitle(
                srt_path,
                magnet=item.get('magnet'),
                file_index=file_index,
                file_name=file_name,
                stream_url=direct_url,
                anime_id=anime_id,
                episode_number=ep_num,
                source_type='archive' if direct_url else 'torrent',
                subtitle_sid=embedded_sid,
            )
            refresh_custom_subtitle_state()
            role_tag = role.upper() if role in {'op', 'ed'} else tr('Episódio')
            merged_note = tr(' (OP + ED combinadas)') if len(state['custom_sub_parts']) > 1 else ''
            if shifted_applied > 0.0:
                offset_str = media_probe.format_srt_timestamp(shifted_applied)
                show_timing_info(tr(f'Legenda da {role_tag} deslocada em +{offset_str} e ativada no mpv{merged_note} ({srt_path.name}).'))
            else:
                show_timing_info(tr(f'Legenda da {role_tag} ativada no mpv{merged_note} ({srt_path.name}).'))
            self.show_notice(tr(f'Legenda vinculada ao mpv: {srt_path.name}'))

        def on_clear_custom_sub(*_args) -> None:
            p_path = custom_parts_path()
            p_path.unlink(missing_ok=True)
            state['custom_sub_parts'] = {}
            downloader.remove_custom_subtitle(
                magnet=item.get('magnet'),
                file_index=file_index,
                file_name=file_name,
                stream_url=direct_url,
                delete_file=True,
            )
            refresh_custom_subtitle_state()
            show_timing_info(tr('Legenda vinculada removida deste episódio.'))
            self.show_notice(tr('Legenda vinculada removida.'))

        def on_open_op_folder(*_args) -> None:
            audio_paths = state['extracted_audio_paths']
            target = state.get('last_op_output_path') or audio_paths.get('op') or audio_paths.get('ed')
            if not target:
                return
            folder = Path(target).parent
            launcher = Gtk.FileLauncher(file=Gio.File.new_for_path(str(folder)))
            launcher.launch(window, None, lambda *_a: None)

        def on_play_now(*_args) -> None:
            sid = state.get('selected_sid')
            custom_sub = state.get('custom_sub_path')
            if sid is None and custom_sub is not None and downloader.is_segment_custom_subtitle(custom_sub):
                sid = media_probe.pick_default_subtitle_sid(
                    (state.get('probe') or {}).get('subtitle_tracks')
                )
            window.close()
            release_torrent_bridge()
            self.play_item(
                item,
                use_current_anime=use_current_anime,
                file_index=file_index,
                file_name=file_name,
                episode_number=episode_number,
                stream_url=direct_url,
                track_progress=track_progress,
                subtitle_sid=sid,
                subtitle_file=custom_sub,
            )

        # Optional AnimeThemes OP/ED title enrichment (read-only)
        anime_id = ((self.current_anime if use_current_anime else None) or {}).get('id') or item.get('anilist_id')
        ep_num = episode_number
        if ep_num is None and file_name:
            ep_num = torrent.episode_number(file_name)
        if anime_id and ep_num:
            def theme_worker() -> None:
                try:
                    by_role = lastfm.episode_themes_by_role(anime_id, ep_num)
                except Exception:
                    return
                if not by_role:
                    return
                role_labels: dict[str, str] = {}
                summary_parts: list[str] = []
                for role_key in ('op', 'ed'):
                    info = by_role.get(role_key)
                    if not info or not info.get('track'):
                        continue
                    artist = str(info.get('artist') or '').strip()
                    label = f"{info['track']} ({artist})" if artist else str(info['track'])
                    role_labels[role_key] = label
                    summary_parts.append(f"{role_key.upper()}: {label}")
                summary = ' · '.join(summary_parts)
                if summary:
                    def add_theme_row() -> bool:
                        if state['closed']:
                            return False
                        state['theme_summary'] = summary
                        state['theme_by_role'].update(role_labels)
                        theme_row = Adw.ActionRow(
                            title=tr('Temas identificados (AnimeThemes)'),
                            subtitle=summary,
                        )
                        chapters_group.add(theme_row)
                        state['chapter_rows'].append(theme_row)
                        return False
                    GLib.idle_add(add_theme_row)

            threading.Thread(target=theme_worker, daemon=True).start()

        def on_close(*_args) -> bool:
            state['closed'] = True
            stop_editor_loading_timer()
            release_torrent_bridge()
            self._active_episode_options_refresh = None
            return False

        download_button.connect('clicked', on_download_clicked)
        delete_download_button.connect('clicked', on_delete_clicked)
        preview_subtitles_button.connect('clicked', on_preview_subtitles)
        edit_subtitles_button.connect('clicked', on_edit_subtitles)
        clear_custom_sub_button.connect('clicked', on_clear_custom_sub)
        def on_target_button_toggled(btn: Gtk.ToggleButton) -> None:
            if btn.get_active():
                refresh_target_ui()

        op_chapter_combo.connect('notify::selected', lambda *_a: on_chapter_combo_changed('op'))
        ed_chapter_combo.connect('notify::selected', lambda *_a: on_chapter_combo_changed('ed'))
        target_op_btn.connect('toggled', on_target_button_toggled)
        target_ed_btn.connect('toggled', on_target_button_toggled)
        target_ep_btn.connect('toggled', on_target_button_toggled)
        op_start_entry.connect('changed', lambda *_a: on_segment_entry_changed('op'))
        op_end_entry.connect('changed', lambda *_a: on_segment_entry_changed('op'))
        ed_start_entry.connect('changed', lambda *_a: on_segment_entry_changed('ed'))
        ed_end_entry.connect('changed', lambda *_a: on_segment_entry_changed('ed'))
        extract_op_audio_button.connect('clicked', on_extract_op_audio)
        extract_op_timing_button.connect('clicked', on_extract_op_timing)
        copy_ai_prompt_button.connect('clicked', on_copy_ai_prompt)
        paste_ai_srt_button.connect('clicked', on_paste_ai_srt)
        copy_op_timing_button.connect('clicked', on_copy_op_timing)
        save_op_srt_button.connect('clicked', on_save_op_srt)
        copy_op_audio_button.connect('clicked', on_copy_op_audio)
        open_op_folder_button.connect('clicked', on_open_op_folder)
        use_custom_sub_button.connect('clicked', on_use_custom_sub)
        play_now_button.connect('clicked', on_play_now)
        window.connect('close-request', on_close)

        def on_modal_extra_key(keyval: int, mods: Any) -> bool:
            from gi.repository import Gdk

            from .shortcuts import cycle_view_stack_tab

            ctrl = bool(mods & Gdk.ModifierType.CONTROL_MASK)
            alt = bool(mods & Gdk.ModifierType.ALT_MASK)
            shift = bool(mods & Gdk.ModifierType.SHIFT_MASK)
            lower = Gdk.keyval_to_lower(keyval)

            if alt and not ctrl and keyval in (Gdk.KEY_Up, Gdk.KEY_KP_Up):
                return cycle_view_stack_tab(options_stack, -1)
            if alt and not ctrl and keyval in (Gdk.KEY_Down, Gdk.KEY_KP_Down):
                return cycle_view_stack_tab(options_stack, 1)
            if ctrl and not alt:
                if keyval in (Gdk.KEY_1, Gdk.KEY_KP_1):
                    options_stack.set_visible_child_name('download')
                    return True
                if keyval in (Gdk.KEY_2, Gdk.KEY_KP_2):
                    options_stack.set_visible_child_name('chapters')
                    return True
                if keyval in (Gdk.KEY_3, Gdk.KEY_KP_3):
                    options_stack.set_visible_child_name('editor')
                    return True
                if shift and lower == Gdk.KEY_d and download_button.get_sensitive():
                    download_button.emit('clicked')
                    return True
            return False

        self.install_modal_shortcuts(
            window,
            on_primary=lambda: play_now_button.emit('clicked'),
            on_save=lambda: save_op_srt_button.emit('clicked'),
            extra_handler=on_modal_extra_key,
        )

        self._active_episode_options_refresh = refresh_modal_state
        self.episode_options_window = window
        state['custom_sub_path'] = self.find_custom_subtitle_file(
            item, file_index=file_index, file_name=file_name, stream_url=direct_url,
        )
        load_custom_parts()
        refresh_custom_subtitle_state()
        if state.get('custom_sub_path') is not None:
            try:
                set_editor_text(Path(state['custom_sub_path']).read_text(encoding='utf-8'), is_relative=False)
                show_timing_info(tr(f"Legenda editada carregada ({Path(state['custom_sub_path']).name})."))
            except OSError:
                set_editor_text('1\n00:00:00,000 --> 00:00:05,000\n[Legenda]\n', is_relative=True)
        else:
            set_editor_text('1\n00:00:00,000 --> 00:00:05,000\n[Legenda]\n', is_relative=True)
            if not media_probe.find_songrec():
                show_timing_info(
                    tr('Dica: instale o `songrec` no sistema para identificar automaticamente músicas de Opening/Ending na geração de legendas.')
                )
        refresh_target_ui()
        refresh_modal_state()
        start_probe_if_needed()
        window.present()
