"""Controller for the Episode Options modal (downloads, multi-subs, OP/ED editor)."""
from __future__ import annotations

from collections.abc import Mapping
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import gi

gi.require_version('Adw', '1')
gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk

from ..services import lastfm
from ..services.sources import BatchItem, downloader, item_get, torrent
from ..services.subtitles import media_probe, subtitle_parts
from ..storage import settings, watch_progress
from .i18n import tr
from .loader import load_ui

if TYPE_CHECKING:
    from .contracts import AnimeAppProtocol


def _format_elapsed(seconds: int) -> str:
    mins, secs = divmod(max(0, int(seconds)), 60)
    return f'{mins}:{secs:02d}'


def _clear_group_rows(group: Adw.PreferencesGroup, row_list: list[Any]) -> None:
    for old_row in row_list:
        group.remove(old_row)
    row_list.clear()


def _format_subtitle_track_title(track: dict[str, Any]) -> str:
    lang = str(track.get('language') or 'und').upper()
    title = str(track.get('title') or '').strip()
    num = int(track.get('sid') or 1)
    if title:
        return f'#{num} · {lang} · {title}'
    return f'#{num} · {lang}'


def _format_subtitle_track_subtitle(track: dict[str, Any]) -> str:
    parts = [str(track.get('codec') or 'unknown').upper()]
    if track.get('is_default'):
        parts.append(tr('padrão'))
    if track.get('is_forced'):
        parts.append(tr('forçada'))
    parts.append(tr('texto') if track.get('is_text') else tr('imagem — sem prévia em texto'))
    return ' · '.join(parts)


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


class EpisodeOptionsDialog:
    """Manages state and background workers for one Episode Options window."""

    def __init__(
        self,
        app: AnimeAppProtocol,
        item: BatchItem | Mapping[str, Any],
        *,
        use_current_anime: bool = True,
        file_index: int | None = None,
        file_name: str | None = None,
        episode_number: int | None = None,
        stream_url: str | None = None,
        track_progress: bool = True,
    ) -> None:
        self.app = app
        self.item: dict[str, Any] = (
            item.to_dict() if isinstance(item, BatchItem) else dict(item)
        )
        self.use_current_anime = use_current_anime
        self.file_index = file_index
        self.file_name = file_name
        self.episode_number = episode_number
        self.direct_url = stream_url or item_get(self.item, 'stream_url')
        self.track_progress = track_progress
        self.display_name = file_name or item_get(self.item, 'title') or tr('Episódio')
        self.dl_hash = app._episode_download_hash(
            self.item,
            file_index=file_index,
            file_name=file_name,
            stream_url=self.direct_url,
        )
        self.anime_id = (
            ((app.current_anime if use_current_anime else None) or {}).get('id')
            or item_get(self.item, 'anilist_id')
        )
        self.ep_num = episode_number
        if self.ep_num is None and file_name:
            self.ep_num = torrent.episode_number(file_name)

        # Dialog state
        self.closed = False
        self.selected_sid: int | None = None
        self.extract_tracks: list[dict[str, Any]] = []
        self.subtitle_rows: list[Any] = []
        self.chapter_rows: list[Any] = []
        self.chapter_controls: list[dict[str, Any]] = []
        self.chapters_list: list[dict[str, Any]] = []
        self.op_chapter: dict[str, Any] | None = None
        self.ed_chapter: dict[str, Any] | None = None
        self.op_manual = False
        self.ed_manual = False
        self.syncing_entries = False
        self.syncing_combos = False
        self.extracted_audio_paths: dict[str, Path | None] = {'op': None, 'ed': None}
        self.editor_is_relative = False
        self.last_op_output_path: Path | None = None
        self.custom_sub_path: Path | None = None
        self.custom_sub_parts: dict[str, str] = {}
        self.offline_label = tr('Não baixado')
        self.theme_summary = ''
        self.theme_by_role: dict[str, str] = {}
        self.songrec_by_role: dict[str, str] = {}
        self.probe: dict[str, Any] | None = None
        self.last_probed_source: str | None = None
        self.torrent_stream_url: str | None = None
        self.bridge_owner = f'episode-options-{id(self)}'
        self.bridge_cancel = threading.Event()
        self.editor_loading = False
        self.editor_loading_started_at = 0.0
        self.editor_loading_tick_source = 0
        self.editor_loading_is_remote = False
        self.editor_loading_note = ''

        self._bind_widgets()
        self._connect_signals()
        self._install_shortcuts()

    # Setup & signal wiring
    def _bind_widgets(self) -> None:
        builder = load_ui('episode_options_window')
        self.window = builder.get_object('episode_options_window')
        self.window.set_transient_for(self.app.window)
        self.options_stack = builder.get_object('options_stack')

        self.source_row = builder.get_object('source_row')
        self.download_state_row = builder.get_object('download_state_row')
        self.download_button = builder.get_object('download_button')
        self.delete_download_button = builder.get_object('delete_download_button')
        self.download_progress_box = builder.get_object('download_progress_box')
        self.download_progress_bar = builder.get_object('download_progress_bar')
        self.download_progress_label = builder.get_object('download_progress_label')
        self.subtitles_group = builder.get_object('subtitles_group')
        self.subtitle_track_dropdown = builder.get_object('subtitle_track_dropdown')
        self.subtitle_track_model = builder.get_object('subtitle_track_model')
        self.preview_subtitles_button = builder.get_object('preview_subtitles_button')
        self.edit_subtitles_button = builder.get_object('edit_subtitles_button')
        self.subtitle_preview_frame = builder.get_object('subtitle_preview_frame')
        self.subtitle_preview_text = builder.get_object('subtitle_preview_text')
        self.chapters_group = builder.get_object('chapters_group')
        self.op_chapter_combo = builder.get_object('op_chapter_combo')
        self.op_chapter_model = builder.get_object('op_chapter_model')
        self.ed_chapter_combo = builder.get_object('ed_chapter_combo')
        self.ed_chapter_model = builder.get_object('ed_chapter_model')
        self.op_start_entry = builder.get_object('op_start_entry')
        self.op_end_entry = builder.get_object('op_end_entry')
        self.ed_start_entry = builder.get_object('ed_start_entry')
        self.ed_end_entry = builder.get_object('ed_end_entry')
        self.custom_sub_row = builder.get_object('custom_sub_row')
        self.clear_custom_sub_button = builder.get_object('clear_custom_sub_button')
        self.target_op_btn = builder.get_object('target_op_btn')
        self.target_ed_btn = builder.get_object('target_ed_btn')
        self.target_ep_btn = builder.get_object('target_ep_btn')
        self.target_window_label = builder.get_object('target_window_label')
        self.extract_op_audio_button = builder.get_object('extract_op_audio_button')
        self.extract_op_timing_button = builder.get_object('extract_op_timing_button')
        self.copy_ai_prompt_button = builder.get_object('copy_ai_prompt_button')
        self.op_loading_box = builder.get_object('op_loading_box')
        self.op_loading_spinner = builder.get_object('op_loading_spinner')
        self.op_loading_stage_label = builder.get_object('op_loading_stage_label')
        self.op_loading_detail_label = builder.get_object('op_loading_detail_label')
        self.op_loading_progress = builder.get_object('op_loading_progress')
        self.op_timing_info_label = builder.get_object('op_timing_info_label')
        self.paste_ai_srt_button = builder.get_object('paste_ai_srt_button')
        self.copy_op_timing_button = builder.get_object('copy_op_timing_button')
        self.save_op_srt_button = builder.get_object('save_op_srt_button')
        self.copy_op_audio_button = builder.get_object('copy_op_audio_button')
        self.open_op_folder_button = builder.get_object('open_op_folder_button')
        self.use_custom_sub_button = builder.get_object('use_custom_sub_button')
        self.op_timing_frame = builder.get_object('op_timing_frame')
        self.op_timing_text = builder.get_object('op_timing_text')
        self.footer_status_label = builder.get_object('footer_status_label')
        self.play_now_button = builder.get_object('play_now_button')

        self.source_row.set_title(Path(self.display_name).name)
        size_text = str(self.item.get('size') or '').strip()
        origin_text = tr('Internet Archive') if self.direct_url else tr('BitTorrent / Nyaa')
        self.source_row.set_subtitle(f'{origin_text} · {size_text}' if size_text else origin_text)

    def _connect_signals(self) -> None:
        self.download_button.connect('clicked', self._on_download_clicked)
        self.delete_download_button.connect('clicked', self._on_delete_clicked)
        self.preview_subtitles_button.connect('clicked', lambda *_a: self._run_subtitle_extract(send_to_editor=False))
        self.edit_subtitles_button.connect('clicked', lambda *_a: self._run_subtitle_extract(send_to_editor=True))
        self.clear_custom_sub_button.connect('clicked', self._on_clear_custom_sub)

        def on_target_button_toggled(btn: Gtk.ToggleButton) -> None:
            if btn.get_active():
                self._refresh_target_ui()

        self.op_chapter_combo.connect('notify::selected', lambda *_a: self._on_chapter_combo_changed('op'))
        self.ed_chapter_combo.connect('notify::selected', lambda *_a: self._on_chapter_combo_changed('ed'))
        self.target_op_btn.connect('toggled', on_target_button_toggled)
        self.target_ed_btn.connect('toggled', on_target_button_toggled)
        self.target_ep_btn.connect('toggled', on_target_button_toggled)
        self.op_start_entry.connect('changed', lambda *_a: self._on_segment_entry_changed('op'))
        self.op_end_entry.connect('changed', lambda *_a: self._on_segment_entry_changed('op'))
        self.ed_start_entry.connect('changed', lambda *_a: self._on_segment_entry_changed('ed'))
        self.ed_end_entry.connect('changed', lambda *_a: self._on_segment_entry_changed('ed'))
        self.extract_op_audio_button.connect('clicked', lambda *_a: self._start_audio_extraction())
        self.extract_op_timing_button.connect('clicked', self._on_extract_op_timing)
        self.copy_ai_prompt_button.connect('clicked', self._on_copy_ai_prompt)
        self.paste_ai_srt_button.connect('clicked', self._on_paste_ai_srt)
        self.copy_op_timing_button.connect('clicked', self._on_copy_op_timing)
        self.save_op_srt_button.connect('clicked', self._on_save_op_srt)
        self.copy_op_audio_button.connect('clicked', self._on_copy_op_audio)
        self.open_op_folder_button.connect('clicked', self._on_open_op_folder)
        self.use_custom_sub_button.connect('clicked', self._on_use_custom_sub)
        self.play_now_button.connect('clicked', self._on_play_now)
        self.window.connect('close-request', self._on_close)

    def _install_shortcuts(self) -> None:
        def on_modal_extra_key(keyval: int, mods: Any) -> bool:
            from .shortcuts import cycle_view_stack_tab

            ctrl = bool(mods & Gdk.ModifierType.CONTROL_MASK)
            alt = bool(mods & Gdk.ModifierType.ALT_MASK)
            shift = bool(mods & Gdk.ModifierType.SHIFT_MASK)
            lower = Gdk.keyval_to_lower(keyval)

            if alt and not ctrl and keyval in (Gdk.KEY_Up, Gdk.KEY_KP_Up):
                return cycle_view_stack_tab(self.options_stack, -1)
            if alt and not ctrl and keyval in (Gdk.KEY_Down, Gdk.KEY_KP_Down):
                return cycle_view_stack_tab(self.options_stack, 1)
            if ctrl and not alt:
                if keyval in (Gdk.KEY_1, Gdk.KEY_KP_1):
                    self.options_stack.set_visible_child_name('download')
                    return True
                if keyval in (Gdk.KEY_2, Gdk.KEY_KP_2):
                    self.options_stack.set_visible_child_name('chapters')
                    return True
                if keyval in (Gdk.KEY_3, Gdk.KEY_KP_3):
                    self.options_stack.set_visible_child_name('editor')
                    return True
                if shift and lower == Gdk.KEY_d and self.download_button.get_sensitive():
                    self.download_button.emit('clicked')
                    return True
            return False

        self.app.install_modal_shortcuts(
            self.window,
            on_primary=lambda: self.play_now_button.emit('clicked'),
            on_save=lambda: self.save_op_srt_button.emit('clicked'),
            extra_handler=on_modal_extra_key,
        )

    def present(self) -> None:
        self._start_theme_lookup()
        self.app._active_episode_options_refresh = self._refresh_modal_state
        self.app.episode_options_window = self.window
        self.custom_sub_path = self.app.find_custom_subtitle_file(
            self.item,
            file_index=self.file_index,
            file_name=self.file_name,
            stream_url=self.direct_url,
        )
        self._load_custom_parts()
        self._refresh_custom_subtitle_state()
        if self.custom_sub_path is not None:
            try:
                self._set_editor_text(Path(self.custom_sub_path).read_text(encoding='utf-8'), is_relative=False)
                self._show_timing_info(tr(f'Legenda editada carregada ({Path(self.custom_sub_path).name}).'))
            except OSError:
                self._set_editor_text('1\n00:00:00,000 --> 00:00:05,000\n[Legenda]\n', is_relative=True)
        else:
            self._set_editor_text('1\n00:00:00,000 --> 00:00:05,000\n[Legenda]\n', is_relative=True)
            if not media_probe.find_songrec():
                self._show_timing_info(
                    tr('Dica: instale o `songrec` no sistema para identificar automaticamente músicas de Opening/Ending na geração de legendas.')
                )
        self._refresh_target_ui()
        self._refresh_modal_state()
        self._start_probe_if_needed()
        self.window.present()

    # Segment windows & chapter selection
    def _active_segment_role(self) -> str:
        if self.target_ed_btn.get_active():
            return 'ed'
        if self.target_ep_btn.get_active():
            return 'episode'
        return 'op'

    def _segment_entries(self, role: str) -> tuple[Gtk.Entry, Gtk.Entry]:
        return (self.ed_start_entry, self.ed_end_entry) if role == 'ed' else (self.op_start_entry, self.op_end_entry)

    def _fill_segment_entries(self, role: str, start_sec: float, end_sec: float) -> None:
        if role not in {'op', 'ed'}:
            return
        s_entry, e_entry = self._segment_entries(role)
        self.syncing_entries = True
        try:
            s_entry.set_text(media_probe.format_editable_timestamp(start_sec))
            e_entry.set_text(media_probe.format_editable_timestamp(end_sec))
        finally:
            self.syncing_entries = False

    def _current_segment_window(self, role: str) -> tuple[float, float] | None:
        if role not in {'op', 'ed'}:
            return None
        s_entry, e_entry = self._segment_entries(role)
        s_val = media_probe.parse_timestamp_seconds(s_entry.get_text())
        e_val = media_probe.parse_timestamp_seconds(e_entry.get_text())
        if s_val is not None and e_val is not None and e_val > s_val:
            return float(s_val), float(e_val)
        ch = self.ed_chapter if role == 'ed' else self.op_chapter
        if ch and float(ch.get('end') or 0) > float(ch.get('start') or 0):
            return float(ch['start']), float(ch['end'])
        return None

    def _update_footer_status(self) -> None:
        active_keys = [
            k.upper() if k in {'op', 'ed'} else tr('Episódio')
            for k in subtitle_parts.VALID_PART_ROLES
            if self.custom_sub_parts.get(k)
        ]
        if active_keys:
            sub_msg = tr(f"mpv: legenda {' + '.join(active_keys)}")
        elif self.custom_sub_path is not None:
            sub_msg = tr('mpv: legenda personalizada')
        else:
            sub_msg = tr('mpv: faixa interna')
        self.footer_status_label.set_text(f'{self.offline_label} · {sub_msg}')

    def _refresh_target_ui(self) -> None:
        role = self._active_segment_role()
        is_ep = role == 'episode'
        self.extract_op_audio_button.set_sensitive(not is_ep)
        self.extract_op_timing_button.set_sensitive(not is_ep)
        win = self._current_segment_window(role)
        if role == 'ed':
            self.use_custom_sub_button.set_label(tr('Aplicar ED no mpv'))
            if win:
                s_t = media_probe.format_editable_timestamp(win[0])
                e_t = media_probe.format_editable_timestamp(win[1])
                self.target_window_label.set_text(tr(f'Ending · {s_t} → {e_t}'))
            else:
                self.target_window_label.set_text(tr('Ending · defina o intervalo na aba OP/ED'))
        elif role == 'episode':
            self.use_custom_sub_button.set_label(tr('Aplicar no mpv'))
            self.target_window_label.set_text(tr('Episódio completo'))
        else:
            self.use_custom_sub_button.set_label(tr('Aplicar OP no mpv'))
            if win:
                s_t = media_probe.format_editable_timestamp(win[0])
                e_t = media_probe.format_editable_timestamp(win[1])
                self.target_window_label.set_text(tr(f'Opening · {s_t} → {e_t}'))
            else:
                self.target_window_label.set_text(tr('Opening · defina o intervalo na aba OP/ED'))
        # Keep editor_is_relative aligned with the newly active target window
        raw_txt = self._get_editor_text()
        if win and raw_txt.strip():
            self.editor_is_relative = media_probe.should_shift_relative_srt(
                raw_txt, win[0], win[1], explicit_relative=False,
            )
        else:
            self.editor_is_relative = False

    # Guard combo/entry programmatic updates so syncing does not trigger manual overrides.
    def _refresh_chapter_selections(self) -> None:
        op_ch = self.op_chapter
        ed_ch = self.ed_chapter
        chapters = self.chapters_list
        self.syncing_combos = True
        try:
            op_idx = (chapters.index(op_ch) + 1) if op_ch in chapters else 0
            ed_idx = (chapters.index(ed_ch) + 1) if ed_ch in chapters else 0
            self.op_chapter_combo.set_selected(op_idx)
            self.ed_chapter_combo.set_selected(ed_idx)
        finally:
            self.syncing_combos = False
        for ctrl in self.chapter_controls:
            ch = ctrl['chapter']
            if ch is op_ch:
                ch['role'] = 'op'
            elif ch is ed_ch:
                ch['role'] = 'ed'
            else:
                ch['role'] = None
            ctrl['row'].set_subtitle(_format_chapter_subtitle(ch))
            ctrl['op_btn'].remove_css_class('suggested-action')
            ctrl['ed_btn'].remove_css_class('suggested-action')
            if ch is op_ch:
                ctrl['op_btn'].add_css_class('suggested-action')
            if ch is ed_ch:
                ctrl['ed_btn'].add_css_class('suggested-action')
        self._refresh_target_ui()

    def _select_chapter_role(
        self,
        chapter: dict[str, Any] | None,
        role: str,
        *,
        force_set: bool = False,
    ) -> None:
        attr = 'ed_chapter' if role == 'ed' else 'op_chapter'
        other_attr = 'op_chapter' if role == 'ed' else 'ed_chapter'
        manual_attr = 'ed_manual' if role == 'ed' else 'op_manual'
        if chapter is None:
            setattr(self, attr, None)
        elif not force_set and getattr(self, attr) is chapter:
            setattr(self, attr, None)
        else:
            setattr(self, attr, chapter)
            setattr(self, manual_attr, False)
            if getattr(self, other_attr) is chapter:
                setattr(self, other_attr, None)
            self._fill_segment_entries(role, float(chapter['start']), float(chapter['end']))
            if role == 'ed':
                self.target_ed_btn.set_active(True)
            else:
                self.target_op_btn.set_active(True)
        self._refresh_chapter_selections()

    def _on_chapter_combo_changed(self, role: str) -> None:
        if self.syncing_combos:
            return
        combo = self.ed_chapter_combo if role == 'ed' else self.op_chapter_combo
        idx = int(combo.get_selected())
        if idx <= 0 or (idx - 1) >= len(self.chapters_list):
            self._select_chapter_role(None, role, force_set=True)
        else:
            self._select_chapter_role(self.chapters_list[idx - 1], role, force_set=True)

    def _on_segment_entry_changed(self, role: str) -> None:
        if self.syncing_entries:
            return
        attr = 'ed_chapter' if role == 'ed' else 'op_chapter'
        manual_attr = 'ed_manual' if role == 'ed' else 'op_manual'
        setattr(self, manual_attr, True)
        ch = getattr(self, attr)
        if ch is not None:
            s_entry, e_entry = self._segment_entries(role)
            s_val = media_probe.parse_timestamp_seconds(s_entry.get_text())
            e_val = media_probe.parse_timestamp_seconds(e_entry.get_text())
            if (
                s_val is None
                or e_val is None
                or abs(s_val - float(ch['start'])) > 0.25
                or abs(e_val - float(ch['end'])) > 0.25
            ):
                setattr(self, attr, None)
                self._refresh_chapter_selections()
                return
        self._refresh_target_ui()

    # Media probing, subtitle tracks & chapter rows
    def _populate_probe_results(
        self,
        probe_data: dict[str, Any] | None,
        error_msg: str | None = None,
        expected_source: str | None = None,
    ) -> bool:
        # Drop stale probe results if the dialog closed or switched sources.
        if self.closed:
            return False
        if expected_source is not None and self.last_probed_source != expected_source:
            return False
        _clear_group_rows(self.subtitles_group, self.subtitle_rows)
        _clear_group_rows(self.chapters_group, self.chapter_rows)

        self.syncing_combos = True
        try:
            self.op_chapter_model.splice(0, self.op_chapter_model.get_n_items(), [tr('Manual / Nenhum')])
            self.ed_chapter_model.splice(0, self.ed_chapter_model.get_n_items(), [tr('Manual / Nenhum')])
        finally:
            self.syncing_combos = False

        if error_msg or not probe_data:
            self.chapters_list = []
            self.op_chapter_combo.set_sensitive(False)
            self.ed_chapter_combo.set_sensitive(False)
            row = Adw.ActionRow(
                title=tr('Inspeção indisponível'),
                subtitle=error_msg or tr('Baixe o episódio para inspecionar faixas de legenda e capítulos.'),
            )
            self.subtitles_group.add(row)
            self.subtitle_rows.append(row)
            self.preview_subtitles_button.set_sensitive(False)
            self.edit_subtitles_button.set_sensitive(False)
            ch_row = Adw.ActionRow(
                title=tr('Capítulos não inspecionados'),
                subtitle=tr('Disponível para streams HTTP (com ffprobe) ou arquivos já baixados.'),
            )
            self.chapters_group.add(ch_row)
            self.chapter_rows.append(ch_row)
            return False

        self.probe = probe_data
        self._populate_subtitle_tracks(probe_data.get('subtitle_tracks') or [])
        self._populate_chapters(probe_data)
        return False

    def _populate_subtitle_tracks(self, tracks: list[dict[str, Any]]) -> None:
        while self.subtitle_track_model.get_n_items() > 0:
            self.subtitle_track_model.remove(0)
        self.subtitle_track_model.append(tr('Automática (primeira com falas)'))
        self.extract_tracks.clear()
        text_tracks = [t for t in tracks if t.get('is_text')]
        for t in text_tracks:
            self.extract_tracks.append(t)
            self.subtitle_track_model.append(_format_subtitle_track_title(t))
        self.subtitle_track_dropdown.set_sensitive(bool(text_tracks))
        self.subtitle_track_dropdown.set_selected(0)

        if not tracks:
            row = Adw.ActionRow(
                title=tr('Nenhuma legenda embutida encontrada'),
                subtitle=tr('Este arquivo não possui faixas de legenda internas.'),
            )
            self.subtitles_group.add(row)
            self.subtitle_rows.append(row)
            self.preview_subtitles_button.set_sensitive(False)
            self.edit_subtitles_button.set_sensitive(False)
            return

        default_row = Adw.ActionRow(
            title=tr('Padrão automático do mpv'),
            subtitle=tr('Mantém a escolha padrão do reprodutor.'),
        )
        default_radio = Gtk.CheckButton(valign=Gtk.Align.CENTER)
        default_radio.set_active(self.selected_sid is None)

        def on_default_radio_toggled(btn: Gtk.CheckButton) -> None:
            if not btn.get_active():
                return
            self.selected_sid = None
            self.subtitle_track_dropdown.set_selected(0)

        default_radio.connect('toggled', on_default_radio_toggled)
        default_row.add_prefix(default_radio)
        default_row.set_activatable_widget(default_radio)
        self.subtitles_group.add(default_row)
        self.subtitle_rows.append(default_row)

        first_text_sid = None
        for track in tracks:
            sid = int(track['sid'])
            if first_text_sid is None and track.get('is_text'):
                first_text_sid = sid
            row = Adw.ActionRow(
                title=_format_subtitle_track_title(track),
                subtitle=_format_subtitle_track_subtitle(track),
            )
            radio = Gtk.CheckButton(group=default_radio, valign=Gtk.Align.CENTER)
            radio.set_active(self.selected_sid == sid)

            def on_track_radio_toggled(
                btn: Gtk.CheckButton,
                target_sid: int = sid,
                target_track: dict[str, Any] = track,
            ) -> None:
                if not btn.get_active():
                    return
                self.selected_sid = target_sid
                if target_track in self.extract_tracks:
                    self.subtitle_track_dropdown.set_selected(self.extract_tracks.index(target_track) + 1)

            radio.connect('toggled', on_track_radio_toggled)
            row.add_prefix(radio)
            row.set_activatable_widget(radio)
            self.subtitles_group.add(row)
            self.subtitle_rows.append(row)
        self.preview_subtitles_button.set_sensitive(first_text_sid is not None)
        self.edit_subtitles_button.set_sensitive(first_text_sid is not None)

    def _populate_chapters(self, probe_data: dict[str, Any]) -> None:
        chapters = probe_data.get('chapters') or []
        self.chapter_controls.clear()
        self.chapters_list = list(chapters)
        op_ch = probe_data.get('op_chapter')
        ed_ch = probe_data.get('ed_chapter')
        self.op_chapter = op_ch
        self.ed_chapter = ed_ch
        if op_ch and not self.op_manual:
            self._fill_segment_entries('op', float(op_ch['start']), float(op_ch['end']))
        if ed_ch and not self.ed_manual:
            self._fill_segment_entries('ed', float(ed_ch['start']), float(ed_ch['end']))
        combo_items = [tr('Manual / Nenhum')]
        for ch in chapters:
            ch_title = str(ch.get('title') or tr('Capítulo'))
            s_lbl = watch_progress.format_timestamp(float(ch.get('start') or 0.0))
            e_lbl = watch_progress.format_timestamp(float(ch.get('end') or 0.0))
            combo_items.append(f'{ch_title} · {s_lbl} → {e_lbl}')
        self.syncing_combos = True
        try:
            self.op_chapter_model.splice(0, self.op_chapter_model.get_n_items(), combo_items)
            self.ed_chapter_model.splice(0, self.ed_chapter_model.get_n_items(), combo_items)
        finally:
            self.syncing_combos = False
        self.op_chapter_combo.set_sensitive(bool(chapters))
        self.ed_chapter_combo.set_sensitive(bool(chapters))
        if not chapters:
            ch_row = Adw.ActionRow(
                title=tr('Nenhum capítulo embutido no vídeo'),
                subtitle=tr('Não há marcadores de capítulo neste arquivo.'),
            )
            self.chapters_group.add(ch_row)
            self.chapter_rows.append(ch_row)
            self._refresh_chapter_selections()
            return
        for ch in chapters:
            ch_row = Adw.ActionRow(
                title=str(ch.get('title') or tr('Capítulo')),
                subtitle=_format_chapter_subtitle(ch),
            )
            actions_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4, valign=Gtk.Align.CENTER)
            op_btn = Gtk.Button(label='OP', tooltip_text=tr('Definir este capítulo como Opening'))
            op_btn.add_css_class('flat')
            op_btn.connect('clicked', lambda *_a, target_ch=ch: self._select_chapter_role(target_ch, 'op'))
            ed_btn = Gtk.Button(label='ED', tooltip_text=tr('Definir este capítulo como Ending'))
            ed_btn.add_css_class('flat')
            ed_btn.connect('clicked', lambda *_a, target_ch=ch: self._select_chapter_role(target_ch, 'ed'))
            actions_box.append(op_btn)
            actions_box.append(ed_btn)
            ch_row.add_suffix(actions_box)
            self.chapters_group.add(ch_row)
            self.chapter_rows.append(ch_row)
            self.chapter_controls.append({'chapter': ch, 'row': ch_row, 'op_btn': op_btn, 'ed_btn': ed_btn})
        self._refresh_chapter_selections()

    # Release any borrowed torrent HTTP bridge so peers aren't held after closing or playing.
    def _release_torrent_bridge(self) -> None:
        self.bridge_cancel.set()
        magnet_link = str(self.item.get('magnet') or '').strip()
        if magnet_link and not self.direct_url and self.torrent_stream_url:
            torrent.release_torrent_stream(magnet_link, self.file_index, owner=self.bridge_owner)
        self.torrent_stream_url = None

    def _start_probe_if_needed(self) -> None:
        local_file = self.app.find_downloaded_episode(
            self.item,
            file_index=self.file_index,
            file_name=self.file_name,
            stream_url=self.direct_url,
        )
        magnet_link = str(self.item.get('magnet') or '').strip()
        probe_target: str | Path | None = local_file if local_file else (self.direct_url or self.torrent_stream_url)
        if probe_target is None and not magnet_link:
            self.last_probed_source = None
            self._populate_probe_results(
                None,
                tr('Para torrents, informe um link magnet válido ou baixe o episódio.'),
            )
            return
        source_key = str(probe_target) if probe_target is not None else f'magnet:{magnet_link}:{self.file_index}'
        if source_key == self.last_probed_source:
            return
        self.last_probed_source = source_key
        self.bridge_cancel.clear()

        _clear_group_rows(self.subtitles_group, self.subtitle_rows)
        initial_sub = (
            str(probe_target.name)
            if isinstance(probe_target, Path)
            else tr('Conectando aos peers do torrent…' if (probe_target is None and magnet_link) else 'Consultando cabeçalho do vídeo…')
        )
        loading_row = Adw.ActionRow(
            title=tr('Analisando faixas de legenda e capítulos…'),
            subtitle=initial_sub,
        )
        self.subtitles_group.add(loading_row)
        self.subtitle_rows.append(loading_row)
        self.preview_subtitles_button.set_sensitive(False)
        self.edit_subtitles_button.set_sensitive(False)

        def probe_worker() -> None:
            try:
                target = probe_target
                if target is None and magnet_link:
                    def _on_bridge_status(msg: str) -> None:
                        if self.closed:
                            return
                        GLib.idle_add(lambda m=msg: (loading_row.set_subtitle(tr(m)), False)[1])

                    bridge_url = torrent.acquire_torrent_stream_url(
                        magnet_link,
                        self.file_index,
                        owner=self.bridge_owner,
                        on_status=_on_bridge_status,
                        cancel_event=self.bridge_cancel,
                    )
                    if self.closed:
                        torrent.release_torrent_stream(magnet_link, self.file_index, owner=self.bridge_owner)
                        return
                    self.torrent_stream_url = bridge_url
                    target = bridge_url
                    GLib.idle_add(lambda: (loading_row.set_subtitle(tr('Consultando cabeçalho do vídeo…')), False)[1])
                if target is None:
                    raise RuntimeError(tr('Fonte de mídia indisponível.'))
                data = media_probe.probe_media(target)
                GLib.idle_add(self._populate_probe_results, data, None, source_key)
            except Exception as exc:
                GLib.idle_add(self._populate_probe_results, None, str(exc), source_key)

        threading.Thread(target=probe_worker, daemon=True).start()

    # Download controls
    def _refresh_modal_state(self) -> None:
        if self.closed:
            return
        with self.app._download_manager_lock():
            active = self.app._active_downloads_map().get(self.dl_hash)
            is_downloading = bool(active and active.get('status') == 'downloading')
            pct = float(active.get('percent') or 0.0) if is_downloading else 0.0
            status_text = str(active.get('status_text') or '') if is_downloading else ''
        existing = None if is_downloading else self.app.find_downloaded_episode(
            self.item,
            file_index=self.file_index,
            file_name=self.file_name,
            stream_url=self.direct_url,
        )
        self.download_button.remove_css_class('destructive-action')
        self.download_button.remove_css_class('suggested-action')
        if is_downloading:
            self.download_state_row.set_subtitle(status_text or tr('Baixando…'))
            self.download_button.set_label(tr('Cancelar download'))
            self.download_button.add_css_class('destructive-action')
            self.download_button.set_sensitive(True)
            self.delete_download_button.set_visible(False)
            self.download_progress_box.set_visible(True)
            self.download_progress_bar.set_fraction(min(1.0, max(0.0, pct / 100.0)))
            self.download_progress_bar.set_text(f'{int(round(pct))}%')
            self.download_progress_label.set_text(status_text)
            self.play_now_button.set_label(tr('Assistir via stream'))
            self.offline_label = tr(f'Baixando ({int(round(pct))}%)')
        elif existing is not None:
            self.download_state_row.set_subtitle(tr(f'Baixado em {existing}'))
            self.download_button.set_label(tr('Já baixado'))
            self.download_button.set_sensitive(False)
            self.delete_download_button.set_visible(True)
            self.download_progress_box.set_visible(False)
            self.play_now_button.set_label(tr('Assistir arquivo local'))
            self.offline_label = tr('Arquivo local')
            if self.last_probed_source != str(existing):
                self._start_probe_if_needed()
        else:
            self.download_state_row.set_subtitle(tr('Não baixado'))
            self.download_button.set_label(tr('Baixar episódio'))
            self.download_button.add_css_class('suggested-action')
            self.download_button.set_sensitive(True)
            self.delete_download_button.set_visible(False)
            self.download_progress_box.set_visible(False)
            self.play_now_button.set_label(tr('Assistir com estas opções'))
            self.offline_label = tr('Não baixado')
        self._update_footer_status()

    def _on_download_clicked(self, *_args: Any) -> None:
        with self.app._download_manager_lock():
            active = self.app._active_downloads_map().get(self.dl_hash)
            is_downloading = bool(active and active.get('status') == 'downloading')
        if is_downloading:
            self.app.cancel_active_download(self.dl_hash)
        else:
            self.app.start_episode_download(
                self.item,
                use_current_anime=self.use_current_anime,
                file_index=self.file_index,
                file_name=self.file_name,
                episode_number=self.episode_number,
                stream_url=self.direct_url,
                track_progress=self.track_progress,
            )
        self._refresh_modal_state()

    def _on_delete_clicked(self, *_args: Any) -> None:
        downloader.remove_download_record(
            magnet=self.item.get('magnet'),
            file_index=self.file_index,
            file_name=self.file_name,
            stream_url=self.direct_url,
            delete_file=True,
        )
        self.last_probed_source = None
        self.probe = None
        self.app.refresh_download_indicators()
        self._start_probe_if_needed()
        self.app.show_notice(tr('Arquivo baixado removido.'))

    # Custom subtitle sidecar helpers & editor state
    def _custom_subtitle_target_path(self) -> Path:
        anime_title = self.app._resolve_anime_title(
            self.app.current_anime if self.use_current_anime else None,
            self.item,
        )
        return downloader.build_custom_subtitle_path(
            anime_title,
            str(self.display_name),
            self.dl_hash,
            fallback_title=anime_title,
        )

    def _active_srt_path(self) -> Path:
        return self.custom_sub_path or self._custom_subtitle_target_path()

    def _load_custom_parts(self) -> None:
        self.custom_sub_parts = subtitle_parts.load_subtitle_parts(self._active_srt_path())

    def _save_custom_parts(self) -> None:
        subtitle_parts.save_subtitle_parts(self._active_srt_path(), self.custom_sub_parts)

    def _refresh_custom_subtitle_state(self) -> None:
        custom_path = self.app.find_custom_subtitle_file(
            self.item,
            file_index=self.file_index,
            file_name=self.file_name,
            stream_url=self.direct_url,
        )
        self.custom_sub_path = custom_path
        if custom_path is not None:
            active_keys = [
                k.upper() if k in {'op', 'ed'} else tr('Episódio')
                for k in subtitle_parts.VALID_PART_ROLES
                if self.custom_sub_parts.get(k)
            ]
            if active_keys:
                self.custom_sub_row.set_subtitle(tr(f"Ativa no mpv ({' + '.join(active_keys)}): {custom_path.name}"))
            else:
                self.custom_sub_row.set_subtitle(tr(f'Ativa no mpv: {custom_path.name}'))
            self.clear_custom_sub_button.set_visible(True)
            self.last_op_output_path = custom_path
            self.open_op_folder_button.set_visible(True)
        else:
            self.custom_sub_row.set_subtitle(tr('Nenhuma legenda editada vinculada a este episódio'))
            self.clear_custom_sub_button.set_visible(False)
        self._update_footer_status()

    def _get_editor_text(self) -> str:
        buf = self.op_timing_text.get_buffer()
        return buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True)

    def _set_editor_text(self, text: str, *, is_relative: bool = False) -> None:
        self.op_timing_text.get_buffer().set_text(text)
        self.editor_is_relative = is_relative

    def _show_timing_info(self, message: str) -> None:
        self.op_timing_info_label.set_text(message)
        self.op_timing_info_label.set_visible(bool(message.strip()))

    # Editor loading UI
    def _set_editor_actions_sensitive(self, enabled: bool) -> None:
        self.extract_op_audio_button.set_sensitive(enabled)
        self.extract_op_timing_button.set_sensitive(enabled)
        self.copy_ai_prompt_button.set_sensitive(enabled)
        if not enabled:
            self.preview_subtitles_button.set_sensitive(False)
            self.edit_subtitles_button.set_sensitive(False)
        else:
            tracks = (self.probe or {}).get('subtitle_tracks') or []
            has_text = any(t.get('is_text') for t in tracks)
            self.preview_subtitles_button.set_sensitive(has_text)
            self.edit_subtitles_button.set_sensitive(has_text)

    def _update_editor_loading_detail(self) -> None:
        elapsed = int(time.monotonic() - (self.editor_loading_started_at or time.monotonic()))
        elapsed_text = _format_elapsed(elapsed)
        note = self.editor_loading_note.strip()
        if self.editor_loading_is_remote:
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
        self.op_loading_detail_label.set_text(detail)

    def _tick_editor_loading(self) -> bool:
        if self.closed or not self.editor_loading:
            self.editor_loading_tick_source = 0
            return False
        self.op_loading_progress.pulse()
        self._update_editor_loading_detail()
        return True

    def _stop_editor_loading_timer(self) -> None:
        if self.editor_loading_tick_source:
            GLib.source_remove(self.editor_loading_tick_source)
            self.editor_loading_tick_source = 0

    def _begin_editor_loading(self, stage: str, *, note: str = '', is_remote: bool = False) -> None:
        self._stop_editor_loading_timer()
        self.editor_loading = True
        self.editor_loading_started_at = time.monotonic()
        self.editor_loading_is_remote = bool(is_remote)
        self.editor_loading_note = note
        self._set_editor_actions_sensitive(False)
        self.op_timing_info_label.set_visible(False)
        self.op_loading_stage_label.set_text(stage)
        self._update_editor_loading_detail()
        self.op_loading_box.set_visible(True)
        self.op_loading_spinner.start()
        self.op_loading_progress.pulse()
        self.editor_loading_tick_source = GLib.timeout_add(120, self._tick_editor_loading)

    def _update_editor_loading(self, stage: str | None = None, note: str | None = None) -> bool:
        if self.closed or not self.editor_loading:
            return False
        if stage is not None:
            self.op_loading_stage_label.set_text(stage)
        if note is not None:
            self.editor_loading_note = note
        self._update_editor_loading_detail()
        return False

    def _end_editor_loading(self) -> None:
        self.editor_loading = False
        self._stop_editor_loading_timer()
        self.op_loading_spinner.stop()
        self.op_loading_box.set_visible(False)
        self._set_editor_actions_sensitive(True)

    # Subtitle extraction, preview & media source resolution
    def _selected_extract_track(self) -> dict[str, Any] | None:
        idx = int(self.subtitle_track_dropdown.get_selected())
        if idx > 0 and (idx - 1) < len(self.extract_tracks):
            return self.extract_tracks[idx - 1]
        return None

    def _selected_text_subtitle_index(self) -> tuple[int | None, bool]:
        explicit = self._selected_extract_track()
        if explicit is not None:
            return int(explicit['subtitle_index']), True
        tracks = (self.probe or {}).get('subtitle_tracks') or []
        if self.selected_sid is not None:
            match = next((t for t in tracks if int(t['sid']) == int(self.selected_sid)), None)
            if match and match.get('is_text'):
                return int(match['subtitle_index']), True
        first_text = next((t for t in tracks if t.get('is_text')), None)
        return (int(first_text['subtitle_index']), False) if first_text else (None, False)

    def _active_media_source(self) -> str | Path | None:
        local_file = self.app.find_downloaded_episode(
            self.item,
            file_index=self.file_index,
            file_name=self.file_name,
            stream_url=self.direct_url,
        )
        if local_file:
            return local_file
        return self.direct_url or self.torrent_stream_url

    def _can_stream_torrent_source(self) -> bool:
        return bool(
            str(self.item.get('magnet') or '').strip()
            and not self.direct_url
            and self.app.find_downloaded_episode(
                self.item,
                file_index=self.file_index,
                file_name=self.file_name,
                stream_url=self.direct_url,
            ) is None
        )

    def _resolve_source_in_worker(self, src_initial: str | Path | None) -> str | Path | None:
        if src_initial is not None:
            return src_initial
        magnet_link = str(self.item.get('magnet') or '').strip()
        if not magnet_link or self.direct_url:
            return None
        GLib.idle_add(
            self._update_editor_loading,
            None,
            tr('Conectando aos peers do torrent para acessar o trecho…'),
        )
        bridge_url = torrent.acquire_torrent_stream_url(
            magnet_link,
            self.file_index,
            owner=self.bridge_owner,
            cancel_event=self.bridge_cancel,
        )
        if self.closed:
            torrent.release_torrent_stream(magnet_link, self.file_index, owner=self.bridge_owner)
            return None
        self.torrent_stream_url = bridge_url
        return bridge_url

    def _segment_output_base_path(self, role: str, start_sec: float, end_sec: float) -> Path:
        anime_title = self.app._resolve_anime_title(
            self.app.current_anime if self.use_current_anime else None,
            self.item,
        )
        folder = settings.downloads_directory() / downloader.sanitize_folder_name(anime_title)
        ep_stem = downloader.sanitize_filename(Path(str(self.display_name)).stem)
        tag = 'ED' if role == 'ed' else 'OP'
        start_tag = media_probe.format_editable_timestamp(start_sec).replace(':', 'm').replace('.', '_')
        end_tag = media_probe.format_editable_timestamp(end_sec).replace(':', 'm').replace('.', '_')
        return folder / f'{ep_stem} - {tag} [{start_tag}-{end_tag}]'

    def _report_timing_stage(self, kind: str, info: Any) -> None:
        if self.closed:
            return
        if kind == 'subtitle_track' and isinstance(info, dict):
            sid = info.get('sid') or '?'
            lang = str(info.get('language') or 'und').upper()
            GLib.idle_add(
                self._update_editor_loading,
                None,
                tr(f'Lendo falas da faixa #{sid} ({lang})…'),
            )
        elif kind == 'silence_detect':
            GLib.idle_add(
                self._update_editor_loading,
                None,
                tr('Analisando pausas no áudio para gerar timings…'),
            )

    def _run_subtitle_extract(self, *, send_to_editor: bool) -> None:
        tracks = (self.probe or {}).get('subtitle_tracks') or []
        if not tracks:
            return
        chosen = self._selected_extract_track()
        if chosen is None and self.selected_sid is not None:
            chosen = next((t for t in tracks if int(t['sid']) == int(self.selected_sid)), None)
        if chosen is None:
            chosen = next((t for t in tracks if t.get('is_text')), tracks[0])
        if not chosen.get('is_text'):
            target_frame = self.op_timing_frame if send_to_editor else self.subtitle_preview_frame
            target_view = self.op_timing_text if send_to_editor else self.subtitle_preview_text
            target_frame.set_visible(True)
            target_view.get_buffer().set_text(
                tr('A faixa selecionada é baseada em imagem (PGS/VobSub) e não pode ser exibida como texto.')
            )
            return

        src = self._active_media_source()
        if src is None:
            return

        role = self._active_segment_role()
        start_sec = None
        end_sec = None
        if role in {'op', 'ed'}:
            win = self._current_segment_window(role)
            if not win:
                msg = (
                    tr('Nenhum capítulo de Opening foi identificado neste arquivo.')
                    if role == 'op'
                    else tr('Nenhum capítulo de Ending foi identificado neste arquivo.')
                )
                if not send_to_editor:
                    self.subtitle_preview_frame.set_visible(True)
                    self.subtitle_preview_text.get_buffer().set_text(msg)
                else:
                    self._show_timing_info(msg)
                return
            start_sec, end_sec = win

        is_remote = media_probe.is_remote_source(src)
        if send_to_editor:
            self._begin_editor_loading(
                tr('Carregando falas para o editor…'),
                note=tr('Baixando legenda da faixa selecionada…' if is_remote else 'Lendo legenda da faixa selecionada…'),
                is_remote=is_remote,
            )
        else:
            self._set_editor_actions_sensitive(False)
            self.subtitle_preview_frame.set_visible(True)
            self.subtitle_preview_text.get_buffer().set_text(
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
                if self.closed:
                    return False
                if send_to_editor:
                    self._end_editor_loading()
                else:
                    self._set_editor_actions_sensitive(True)
                if err_msg:
                    msg = tr(f'Não foi possível extrair a legenda: {err_msg}')
                    if send_to_editor:
                        self._show_timing_info(msg)
                    else:
                        self.subtitle_preview_text.get_buffer().set_text(msg)
                    return False
                if not cues:
                    empty_msg = tr('Nenhuma fala encontrada neste trecho para a faixa selecionada.')
                    if send_to_editor:
                        self._show_timing_info(empty_msg)
                    else:
                        self.subtitle_preview_text.get_buffer().set_text(empty_msg)
                    return False
                if send_to_editor:
                    self._set_editor_text(media_probe.cues_to_srt(cues), is_relative=False)
                    self._show_timing_info(
                        tr('Faixa carregada no editor interno (tempos originais do episódio). Edite e clique em “Usar no mpv”.')
                    )
                else:
                    lines = [
                        f"[{watch_progress.format_timestamp(c['start'])} → {watch_progress.format_timestamp(c['end'])}] {c['text']}"
                        for c in cues
                    ]
                    self.subtitle_preview_text.get_buffer().set_text('\n'.join(lines))
                return False

            GLib.idle_add(apply_text)

        threading.Thread(target=extract_worker, daemon=True).start()

    # Audio extraction, timing generation & AI prompt builder
    def _start_audio_extraction(self) -> None:
        role = self._active_segment_role()
        role_name = tr('Ending') if role == 'ed' else tr('Opening')
        role_tag = 'ED' if role == 'ed' else 'OP'
        win = self._current_segment_window(role)
        if not win:
            self._show_timing_info(tr(f'Selecione um capítulo {role_tag} ou informe Início e Fim da {role_name}.'))
            return
        src = self._active_media_source()
        can_torrent = self._can_stream_torrent_source()
        if src is None and not can_torrent:
            self._show_timing_info(tr(f'Para torrents, baixe o episódio primeiro para extrair o áudio da {role_name}.'))
            return
        start_sec, end_sec = win
        dest_wav = self._segment_output_base_path(role, start_sec, end_sec).with_suffix('.wav')
        is_remote = bool(can_torrent or (src is not None and media_probe.is_remote_source(src)))
        self._begin_editor_loading(
            tr(f'Extraindo áudio da {role_name}…'),
            note=tr('Conectando ao torrent / baixando apenas o trecho (.wav)…' if is_remote else 'Convertendo trecho para .wav…'),
            is_remote=is_remote,
        )

        def worker() -> None:
            err_msg = None
            saved_path: Path | None = None
            songrec_label = ''
            try:
                resolved_src = self._resolve_source_in_worker(src)
                if resolved_src is None:
                    raise RuntimeError(tr('Fonte de mídia indisponível.'))
                saved_path = media_probe.extract_audio_segment(resolved_src, start_sec, end_sec, dest_wav)
                if saved_path is not None and media_probe.find_songrec():
                    GLib.idle_add(
                        self._update_editor_loading,
                        tr('Identificando música (SongRec)…'),
                        tr('Reconhecendo a faixa pelo áudio extraído…'),
                    )
                    rec = media_probe.identify_song_with_songrec(saved_path)
                    songrec_label = (rec or {}).get('label') or ''
            except Exception as exc:
                err_msg = str(exc)

            def finish_audio() -> bool:
                if self.closed:
                    return False
                self._end_editor_loading()
                if saved_path is not None:
                    self.extracted_audio_paths[role] = saved_path
                    self.songrec_by_role[str(saved_path)] = songrec_label
                    self.last_op_output_path = saved_path
                    self.copy_op_audio_button.set_visible(True)
                    self.open_op_folder_button.set_visible(True)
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
                    self._show_timing_info('\n'.join(info_lines))
                    self.app.show_notice(tr(f'Áudio da {role_name} extraído: {saved_path.name}'))
                else:
                    self._show_timing_info(tr(f'Não foi possível extrair o áudio: {err_msg}'))
                return False

            GLib.idle_add(finish_audio)

        threading.Thread(target=worker, daemon=True).start()

    def _on_extract_op_timing(self, *_args: Any) -> None:
        role = self._active_segment_role()
        if role not in {'op', 'ed'}:
            self._show_timing_info(tr('Selecione Opening (OP) ou Ending (ED) no seletor de alvo acima.'))
            return
        role_name = tr('Ending') if role == 'ed' else tr('Opening')
        role_tag = 'ED' if role == 'ed' else 'OP'
        win = self._current_segment_window(role)
        if not win:
            self._show_timing_info(tr(f'Selecione um capítulo {role_tag} ou informe Início e Fim da {role_name}.'))
            return
        start_sec, end_sec = win
        src = self._active_media_source()
        tracks = (self.probe or {}).get('subtitle_tracks') or []
        sub_idx, strict_sub = self._selected_text_subtitle_index()
        extracted_audio = self.extracted_audio_paths.get(role)

        is_remote = bool(self._can_stream_torrent_source() or (src is not None and media_probe.is_remote_source(src)))
        self._begin_editor_loading(
            tr(f'Gerando timing da {role_name}…'),
            note=tr('Analisando legendas ou pausas do áudio…'),
            is_remote=is_remote,
        )

        def worker() -> None:
            try:
                resolved_src = self._resolve_source_in_worker(src)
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
                        on_stage=self._report_timing_stage,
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
                if self.closed:
                    return False
                self._end_editor_loading()
                if report is None:
                    self._show_timing_info(tr(f'Falha ao gerar timing: {err_msg}'))
                    return False
                self._set_editor_text(report['srt_text'].strip() + '\n', is_relative=True)
                if self.last_op_output_path:
                    self.open_op_folder_button.set_visible(True)

                if report.get('relative_cues'):
                    track_meta = report.get('existing_sub_track') or {}
                    track_label = _format_subtitle_track_title(track_meta) if track_meta else ''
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

                self._show_timing_info('\n'.join([
                    tr(f"Episódio (SRT): {report['start_srt']} → {report['end_srt']} ({report['duration']:.2f}s)"),
                    tr(f"Episódio (ASS): {report['start_ass']} → {report['end_ass']}"),
                    source_note,
                ]))
                return False

            GLib.idle_add(finish_timing)

        threading.Thread(target=worker, daemon=True).start()

    def _copy_prompt_with_audio(self, extracted_path: Path | None, *, missing_torrent_media: bool = False) -> None:
        role = self._active_segment_role()
        prompt_role = role if role in {'op', 'ed'} else 'op'
        win = self._current_segment_window(role)
        anime_title = self.app._resolve_anime_title(
            self.app.current_anime if self.use_current_anime else None,
            self.item,
        )
        role_theme = self.theme_by_role.get(prompt_role) or self.theme_summary or None
        songrec_song = self.songrec_by_role.get(str(extracted_path)) if extracted_path else None
        prompt_text = media_probe.build_ai_translation_prompt(
            anime_title=anime_title,
            segment_role=prompt_role,
            theme_summary=role_theme,
            songrec_song=songrec_song or None,
            srt_text=self._get_editor_text(),
            audio_filename=Path(extracted_path).name if extracted_path else None,
            segment_start=win[0] if win else None,
            segment_end=win[1] if win else None,
        )
        self.window.get_clipboard().set(prompt_text)
        if extracted_path and not self.last_op_output_path:
            self.last_op_output_path = extracted_path
        if extracted_path:
            self.copy_op_audio_button.set_visible(True)
            self.open_op_folder_button.set_visible(True)
            song_note = tr(f' Música: {songrec_song}.') if songrec_song else ''
            songrec_tip = (
                tr(' Dica: instale o `songrec` no sistema para identificar a música automaticamente.')
                if (not songrec_song and not media_probe.find_songrec())
                else ''
            )
            self._show_timing_info(
                tr(f'Prompt copiado!{song_note} Envie junto com o áudio ({Path(extracted_path).name}) usando “Copiar .wav” ou “Abrir pasta” e depois clique em “Colar da IA”.{songrec_tip}')
            )
        elif missing_torrent_media:
            self._show_timing_info(
                tr('Prompt copiado sem áudio/timings porque este episódio de torrent ainda não foi baixado — baixe-o na aba “Arquivo e Player” para extrair .wav e falas.')
            )
        else:
            self._show_timing_info(tr('Prompt copiado! Cole na IA, copie a resposta e clique em “Colar da IA”.'))
        self.app.show_notice(tr('Prompt para IA copiado para a área de transferência.'))

    # One-click prompt builder: auto-extract missing audio, SongRec tag, and timing skeleton.
    def _on_copy_ai_prompt(self, *_args: Any) -> None:
        role = self._active_segment_role()
        role_tag = 'ED' if role == 'ed' else 'OP'
        editor_txt = self._get_editor_text()
        extracted = self.extracted_audio_paths.get(role) if role in {'op', 'ed'} else None
        existing_audio = Path(extracted) if extracted and Path(extracted).is_file() else None
        win = self._current_segment_window(role)
        src = self._active_media_source()
        can_torrent = self._can_stream_torrent_source()
        has_streamable_src = src is not None or can_torrent
        is_placeholder = media_probe.is_placeholder_srt(editor_txt)

        need_audio = bool(is_placeholder and win is not None and role in {'op', 'ed'} and existing_audio is None and has_streamable_src)
        need_timing = bool(is_placeholder and win is not None and (has_streamable_src or existing_audio is not None))
        has_songrec = bool(media_probe.find_songrec())
        need_songrec = bool(
            has_songrec
            and (existing_audio is not None or need_audio)
            and (existing_audio is None or str(existing_audio) not in self.songrec_by_role)
        )

        if not (need_audio or need_songrec or need_timing):
            missing_torrent = bool(not has_streamable_src and existing_audio is None and is_placeholder and role in {'op', 'ed'})
            self._copy_prompt_with_audio(existing_audio, missing_torrent_media=missing_torrent)
            return

        total_steps = int(need_audio) + int(need_songrec) + int(need_timing)
        is_remote = bool(can_torrent or (src is not None and media_probe.is_remote_source(src)))
        tracks = (self.probe or {}).get('subtitle_tracks') or []
        sub_idx, strict_sub = self._selected_text_subtitle_index()
        dest_wav = (
            self._segment_output_base_path(role, win[0], win[1]).with_suffix('.wav')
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

        self._begin_editor_loading(initial_stage, note=initial_note, is_remote=is_remote)

        def ai_prompt_worker() -> None:
            audio_file = existing_audio
            songrec_label: str | None = None
            srt_out = ''
            err_msg: str | None = None
            step_num = 0
            resolved_src = src

            if need_audio or need_timing:
                try:
                    resolved_src = self._resolve_source_in_worker(src)
                except Exception as exc:
                    err_msg = str(exc)
                    resolved_src = None

            if err_msg is None and need_audio and win is not None and dest_wav is not None and resolved_src is not None:
                step_num += 1
                try:
                    audio_file = media_probe.extract_audio_segment(resolved_src, win[0], win[1], dest_wav)
                except Exception as exc:
                    err_msg = str(exc)

                def _record_audio(path_obj: Path | None) -> bool:
                    if self.closed or path_obj is None:
                        return False
                    self.extracted_audio_paths[role] = path_obj
                    self.last_op_output_path = path_obj
                    self.copy_op_audio_button.set_visible(True)
                    self.open_op_folder_button.set_visible(True)
                    return False

                if audio_file is not None:
                    GLib.idle_add(_record_audio, audio_file)

            if err_msg is None and need_songrec and audio_file is not None and audio_file.is_file():
                step_num += 1
                GLib.idle_add(
                    self._update_editor_loading,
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
                    self._update_editor_loading,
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
                        on_stage=self._report_timing_stage,
                    )
                    srt_out = (report.get('srt_text') or '').strip()
                except Exception:
                    srt_out = ''

            def finish_prompt() -> bool:
                if self.closed:
                    return False
                self._end_editor_loading()
                if err_msg is not None:
                    self._show_timing_info(tr(f'Não foi possível preparar o prompt (falha ao extrair áudio): {err_msg}'))
                    return False
                if songrec_label is not None and audio_file is not None:
                    self.songrec_by_role[str(audio_file)] = songrec_label
                if srt_out:
                    self._set_editor_text(srt_out + '\n', is_relative=True)
                self._copy_prompt_with_audio(audio_file)
                return False

            GLib.idle_add(finish_prompt)

        threading.Thread(target=ai_prompt_worker, daemon=True).start()

    # Clipboard, saving, applying & playback
    def _on_copy_op_audio(self, *_args: Any) -> None:
        role = self._active_segment_role()
        target = (
            self.extracted_audio_paths.get(role)
            if role in {'op', 'ed'}
            else (self.extracted_audio_paths.get('op') or self.extracted_audio_paths.get('ed'))
        )
        if not target or not Path(target).is_file():
            self._show_timing_info(tr('Extraia o áudio primeiro clicando em “Extrair áudio”.'))
            return
        path_obj = Path(target)
        if hasattr(self.app, 'copy_file_to_clipboard'):
            self.app.copy_file_to_clipboard(path_obj, show_toast=False)
        else:
            gfile = Gio.File.new_for_path(str(path_obj))
            file_val = GObject.Value(Gio.File, gfile)
            file_provider = Gdk.ContentProvider.new_for_value(file_val)
            uri_bytes = GLib.Bytes.new(f'{gfile.get_uri()}\r\n'.encode('utf-8'))
            uri_provider = Gdk.ContentProvider.new_for_bytes('text/uri-list', uri_bytes)
            self.window.get_clipboard().set_content(Gdk.ContentProvider.new_union([file_provider, uri_provider]))
        self._show_timing_info(tr(f'Arquivo de áudio copiado ({path_obj.name}). Cole no chat da IA ou use “Abrir pasta”.'))
        self.app.show_notice(tr(f'Áudio copiado: {path_obj.name}'))

    def _on_paste_ai_srt(self, *_args: Any) -> None:
        def _apply_clipboard(clip: Any, res: Any) -> None:
            try:
                raw_clip = clip.read_text_finish(res) or ''
            except Exception:
                self._show_timing_info(tr('Não foi possível ler texto da área de transferência. Use Ctrl+V direto no editor.'))
                return
            cleaned = media_probe.sanitize_ai_srt_response(raw_clip)
            if not cleaned:
                self._show_timing_info(tr('A área de transferência está vazia. Copie o .srt da IA primeiro.'))
                return
            role = self._active_segment_role()
            win = self._current_segment_window(role)
            is_rel = bool(
                win
                and media_probe.should_shift_relative_srt(
                    cleaned, win[0], win[1], explicit_relative=False,
                )
            )
            self._set_editor_text(cleaned, is_relative=is_rel)
            apply_lbl = self.use_custom_sub_button.get_label() or tr('Aplicar no mpv')
            self._show_timing_info(tr(f'Resposta da IA colada no editor. Clique em “{apply_lbl}” para aplicar.'))
            self.app.show_notice(tr('Legenda colada no editor.'))

        self.window.get_clipboard().read_text_async(None, _apply_clipboard)

    def _on_copy_op_timing(self, *_args: Any) -> None:
        srt_text = self._get_editor_text().strip()
        if not srt_text:
            return
        self.window.get_clipboard().set(srt_text + '\n')
        self._show_timing_info(tr('Conteúdo .srt copiado para a área de transferência.'))
        self.app.show_notice(tr('Timing .srt copiado para a área de transferência.'))

    def _on_save_op_srt(self, *_args: Any) -> None:
        srt_text = self._get_editor_text().strip()
        if not srt_text:
            return
        role = self._active_segment_role()
        seg_win = self._current_segment_window(role)
        if seg_win:
            srt_path = self._segment_output_base_path(role, seg_win[0], seg_win[1]).with_suffix('.srt')
        else:
            srt_path = self._custom_subtitle_target_path()
        srt_path.parent.mkdir(parents=True, exist_ok=True)
        srt_path.write_text(srt_text + '\n', encoding='utf-8')
        self.last_op_output_path = srt_path
        self.open_op_folder_button.set_visible(True)
        self._show_timing_info(tr(f'Arquivo .srt salvo em: {srt_path}'))
        self.app.show_notice(tr(f'Arquivo .srt salvo em: {srt_path.name}'))

    # Shift relative AI timestamps to the active OP/ED window and merge parts.
    def _on_use_custom_sub(self, *_args: Any) -> None:
        raw_text = media_probe.sanitize_ai_srt_response(self._get_editor_text()).strip()
        if not raw_text:
            return
        role = self._active_segment_role()
        final_text = raw_text
        shifted_applied = 0.0
        win = self._current_segment_window(role)
        if win and media_probe.should_shift_relative_srt(
            raw_text,
            win[0],
            win[1],
            explicit_relative=self.editor_is_relative,
        ):
            shifted_applied = float(win[0])
            final_text = media_probe.shift_srt_timestamps(raw_text, shifted_applied)
            self._set_editor_text(final_text.strip() + '\n', is_relative=False)

        merged_parts, merged_text = subtitle_parts.merge_subtitle_part(
            self.custom_sub_parts, role, final_text,
        )
        self.custom_sub_parts = merged_parts

        srt_path = self._custom_subtitle_target_path()
        srt_path.parent.mkdir(parents=True, exist_ok=True)
        srt_path.write_text(merged_text, encoding='utf-8')
        self._save_custom_parts()
        embedded_sid = self.selected_sid
        if embedded_sid is None and role in {'op', 'ed'}:
            embedded_sid = media_probe.pick_default_subtitle_sid(
                (self.probe or {}).get('subtitle_tracks')
            )
        downloader.register_custom_subtitle(
            srt_path,
            magnet=self.item.get('magnet'),
            file_index=self.file_index,
            file_name=self.file_name,
            stream_url=self.direct_url,
            anime_id=self.anime_id,
            episode_number=self.ep_num,
            source_type='archive' if self.direct_url else 'torrent',
            subtitle_sid=embedded_sid,
        )
        self._refresh_custom_subtitle_state()
        role_tag = role.upper() if role in {'op', 'ed'} else tr('Episódio')
        merged_note = tr(' (OP + ED combinadas)') if len(self.custom_sub_parts) > 1 else ''
        if shifted_applied > 0.0:
            offset_str = media_probe.format_srt_timestamp(shifted_applied)
            self._show_timing_info(tr(f'Legenda da {role_tag} deslocada em +{offset_str} e ativada no mpv{merged_note} ({srt_path.name}).'))
        else:
            self._show_timing_info(tr(f'Legenda da {role_tag} ativada no mpv{merged_note} ({srt_path.name}).'))
        self.app.show_notice(tr(f'Legenda vinculada ao mpv: {srt_path.name}'))

    def _on_clear_custom_sub(self, *_args: Any) -> None:
        subtitle_parts.delete_subtitle_parts(self._active_srt_path())
        self.custom_sub_parts = {}
        downloader.remove_custom_subtitle(
            magnet=self.item.get('magnet'),
            file_index=self.file_index,
            file_name=self.file_name,
            stream_url=self.direct_url,
            delete_file=True,
        )
        self._refresh_custom_subtitle_state()
        self._show_timing_info(tr('Legenda vinculada removida deste episódio.'))
        self.app.show_notice(tr('Legenda vinculada removida.'))

    def _on_open_op_folder(self, *_args: Any) -> None:
        target = (
            self.last_op_output_path
            or self.extracted_audio_paths.get('op')
            or self.extracted_audio_paths.get('ed')
        )
        if not target:
            return
        folder = Path(target).parent
        launcher = Gtk.FileLauncher(file=Gio.File.new_for_path(str(folder)))
        launcher.launch(self.window, None, lambda *_a: None)

    def _on_play_now(self, *_args: Any) -> None:
        sid = self.selected_sid
        custom_sub = self.custom_sub_path
        if sid is None and custom_sub is not None and downloader.is_segment_custom_subtitle(custom_sub):
            sid = media_probe.pick_default_subtitle_sid(
                (self.probe or {}).get('subtitle_tracks')
            )
        self.window.close()
        self._release_torrent_bridge()
        self.app.play_item(
            self.item,
            use_current_anime=self.use_current_anime,
            file_index=self.file_index,
            file_name=self.file_name,
            episode_number=self.episode_number,
            stream_url=self.direct_url,
            track_progress=self.track_progress,
            subtitle_sid=sid,
            subtitle_file=custom_sub,
        )

    def _start_theme_lookup(self) -> None:
        if not (self.anime_id and self.ep_num):
            return
        anime_id = self.anime_id
        ep_num = self.ep_num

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
                summary_parts.append(f'{role_key.upper()}: {label}')
            summary = ' · '.join(summary_parts)
            if not summary:
                return

            def add_theme_row() -> bool:
                if self.closed:
                    return False
                self.theme_summary = summary
                self.theme_by_role.update(role_labels)
                theme_row = Adw.ActionRow(
                    title=tr('Temas identificados (AnimeThemes)'),
                    subtitle=summary,
                )
                self.chapters_group.add(theme_row)
                self.chapter_rows.append(theme_row)
                return False

            GLib.idle_add(add_theme_row)

        threading.Thread(target=theme_worker, daemon=True).start()

    def _on_close(self, *_args: Any) -> bool:
        self.closed = True
        self._stop_editor_loading_timer()
        self._release_torrent_bridge()
        self.app._active_episode_options_refresh = None
        return False
