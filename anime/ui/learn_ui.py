"""GTK4 UI mixin for the optional 'Aprender Japonês' anime immersion module."""
from __future__ import annotations

import hashlib
import shutil
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from gi.repository import Gio, GLib, Gtk

from ..services import (
    downloader,
    jp_audio_player,
    jp_dictionary,
    jp_feynman,
    jp_learning_engine,
    jp_miner,
    jp_subtitles,
    jp_text,
    jp_transcriber,
    media_probe,
)
from ..storage import jp_learning, settings
from .i18n import tr
from .loader import bind_widgets, load_ui

if TYPE_CHECKING:
    from gi.repository import Adw

    from .contracts import AnimeAppProtocol

# Referenced verbatim so scripts/bundle-gtk-icons.sh bundles every icon used by learn*.blp
_LEARN_SYMBOLIC_ICONS = (
    'accessories-dictionary-symbolic',
    'media-playback-start-symbolic',
    'media-view-subtitles-symbolic',
    'view-refresh-symbolic',
    'view-grid-symbolic',
    'starred-symbolic',
    'audio-volume-high-symbolic',
    'audio-headphones-symbolic',
    'video-display-symbolic',
    'view-reveal-symbolic',
    'dialog-question-symbolic',
)

_JLPT_OPTIONS = (None, 5, 4, 3, 2, 1)
_JLPT_LABELS = ('Todos os níveis', 'JLPT N5', 'JLPT N4', 'JLPT N3', 'JLPT N2', 'JLPT N1')


def _clear_listbox(listbox: Gtk.ListBox) -> None:
    while True:
        row = listbox.get_row_at_index(0)
        if row is None:
            break
        listbox.remove(row)


def _clear_flowbox(flowbox: Gtk.FlowBox) -> None:
    while True:
        child = flowbox.get_child_at_index(0)
        if child is None:
            break
        flowbox.remove(child)


class LearnJapaneseUI:
    if TYPE_CHECKING:
        learn_page: Gtk.Box
        learn_switcher: Adw.ViewSwitcher
        learn_refresh_button: Gtk.Button
        learn_stack: Adw.ViewStack
        learn_kpi_elo: Gtk.Label
        learn_kpi_streak: Gtk.Label
        learn_kpi_goal: Gtk.Label
        learn_kpi_mastered: Gtk.Label
        learn_kpi_due: Gtk.Label
        learn_kpi_recall: Gtk.Label
        learn_rec_title: Gtk.Label
        learn_rec_reason: Gtk.Label
        learn_rec_start_button: Gtk.Button
        learn_target_sentences_btn: Gtk.ToggleButton
        learn_target_words_btn: Gtk.ToggleButton
        learn_target_mixed_btn: Gtk.ToggleButton
        learn_anime_dropdown: Gtk.DropDown
        learn_jlpt_dropdown: Gtk.DropDown
        learn_mode_adaptive_btn: Gtk.ToggleButton
        learn_mode_ai_btn: Gtk.ToggleButton
        learn_mode_focus_btn: Gtk.ToggleButton
        learn_mode_review_btn: Gtk.ToggleButton
        learn_mode_new_btn: Gtk.ToggleButton
        learn_mode_hard_btn: Gtk.ToggleButton
        learn_memory_mode_check: Gtk.CheckButton
        learn_infinite_mode_check: Gtk.CheckButton
        learn_start_ai_batch_button: Gtk.Button
        learn_start_session_button: Gtk.Button
        learn_ai_inbox_card: Gtk.Box
        learn_ai_inbox_title: Gtk.Label
        learn_ai_inbox_detail: Gtk.Label
        learn_session_mode_pill: Gtk.Label
        learn_session_retry_pill: Gtk.Label
        learn_session_memory_pill: Gtk.Label
        learn_session_progress_label: Gtk.Label
        learn_end_session_button: Gtk.Button
        learn_session_empty_card: Gtk.Box
        learn_goto_dashboard_button: Gtk.Button
        learn_prompt_card: Gtk.Box
        learn_prompt_meta_label: Gtk.Label
        learn_favorite_button: Gtk.ToggleButton
        learn_audio_row: Gtk.Box
        learn_play_audio_button: Gtk.Button
        learn_play_slow_button: Gtk.Button
        learn_play_scene_button: Gtk.Button
        learn_audio_status_label: Gtk.Label
        learn_scene_picture: Gtk.Picture
        learn_prompt_main_label: Gtk.Label
        learn_prompt_hint_label: Gtk.Label
        learn_chips_box: Gtk.FlowBox
        learn_answer_entry: Gtk.Entry
        learn_submit_button: Gtk.Button
        learn_hint_button: Gtk.Button
        learn_jumble_button: Gtk.Button
        learn_give_up_button: Gtk.Button
        learn_feedback_revealer: Gtk.Revealer
        learn_feedback_card: Gtk.Box
        learn_feedback_title: Gtk.Label
        learn_feedback_detail: Gtk.Label
        learn_feynman_toggle_button: Gtk.Button
        learn_next_button: Gtk.Button
        learn_feynman_box: Gtk.Box
        learn_feynman_prompt_label: Gtk.Label
        learn_feynman_textview: Gtk.TextView
        learn_feynman_submit_button: Gtk.Button
        learn_feynman_offline_button: Gtk.Button
        learn_feynman_result_label: Gtk.Label
        learn_backfill_button: Gtk.Button
        learn_import_file_button: Gtk.Button
        learn_import_folder_button: Gtk.Button
        learn_mining_spinner: Gtk.Spinner
        learn_hist_search_entry: Gtk.SearchEntry
        learn_hist_unmined_check: Gtk.CheckButton
        learn_mining_status_label: Gtk.Label
        learn_history_list: Gtk.ListBox
        learn_dex_at_risk_label: Gtk.Label
        learn_dex_confusions_label: Gtk.Label
        learn_dex_sentences_btn: Gtk.ToggleButton
        learn_dex_words_btn: Gtk.ToggleButton
        learn_dex_search_entry: Gtk.SearchEntry
        learn_dex_jlpt_dropdown: Gtk.DropDown
        learn_export_tsv_button: Gtk.Button
        learn_dex_count_label: Gtk.Label
        learn_dex_list: Gtk.ListBox

    def _init_learn_state(self: AnimeAppProtocol) -> None:
        self._learn_initialized = True
        self._learn_engine_instance: jp_learning_engine.JpLearningEngine | None = None
        self._learn_anime_filter_ids: list[int | None] = [None]
        self._learn_session_active: bool = False
        self._learn_session_is_ai_batch: bool = False
        self._learn_ai_queue: list[dict[str, Any]] = []
        self._learn_current_ai_drill: dict[str, Any] | None = None
        self._learn_current_selection: jp_learning_engine.SelectedDrillItem | None = None
        self._learn_current_audio_clip: str = ''
        self._learn_current_tts_text: str = ''
        self._learn_recent_keys: list[tuple[str, int]] = []
        self._learn_retry_pool: list[tuple[str, int]] = []
        self._learn_item_started_at: float = 0.0
        self._learn_hints_used: int = 0
        self._learn_jumbled_used: bool = False
        self._learn_wrong_guesses: int = 0
        self._learn_close_guesses: int = 0
        self._learn_round_finished: bool = False
        self._learn_session_count: int = 0
        self._learn_session_wins: int = 0
        self._learn_current_feynman_id: int | None = None
        self._learn_recommended_mode: str = 'adaptive'
        self._learn_is_current_retry: bool = False
        self._learn_retry_wait_steps: int = 0
        self._learn_current_video_source: str | Path | None = None
        self._learn_busy_mining: bool = False
        self._learn_updating_fav: bool = False

    def _learn_store(self: AnimeAppProtocol) -> jp_learning.JpLearningStore:
        return jp_learning.default_store()

    def _learn_engine(self: AnimeAppProtocol) -> jp_learning_engine.JpLearningEngine:
        store = self._learn_store()
        if self._learn_engine_instance is None or self._learn_engine_instance.store is not store:
            self._learn_engine_instance = jp_learning_engine.JpLearningEngine(store=store)
        return self._learn_engine_instance

    def build_learn_page(self: AnimeAppProtocol) -> Gtk.Box:
        self._init_learn_state()
        builder = load_ui('learn_page')
        bind_widgets(
            self,
            builder,
            'learn_page', 'learn_switcher', 'learn_refresh_button', 'learn_stack',
            'learn_kpi_elo', 'learn_kpi_streak', 'learn_kpi_goal',
            'learn_kpi_mastered', 'learn_kpi_due', 'learn_kpi_recall',
            'learn_rec_title', 'learn_rec_reason', 'learn_rec_start_button',
            'learn_target_sentences_btn', 'learn_target_words_btn', 'learn_target_mixed_btn',
            'learn_anime_dropdown', 'learn_jlpt_dropdown',
            'learn_mode_adaptive_btn', 'learn_mode_ai_btn', 'learn_mode_focus_btn',
            'learn_mode_review_btn', 'learn_mode_new_btn', 'learn_mode_hard_btn',
            'learn_memory_mode_check', 'learn_infinite_mode_check',
            'learn_start_ai_batch_button', 'learn_start_session_button',
            'learn_ai_inbox_card', 'learn_ai_inbox_title', 'learn_ai_inbox_detail',
            'learn_session_mode_pill', 'learn_session_retry_pill', 'learn_session_memory_pill',
            'learn_session_progress_label', 'learn_end_session_button',
            'learn_session_empty_card', 'learn_goto_dashboard_button',
            'learn_prompt_card', 'learn_prompt_meta_label', 'learn_favorite_button',
            'learn_audio_row', 'learn_play_audio_button', 'learn_play_slow_button',
            'learn_play_scene_button', 'learn_audio_status_label',
            'learn_scene_picture', 'learn_prompt_main_label',
            'learn_prompt_hint_label', 'learn_chips_box',
            'learn_answer_entry', 'learn_submit_button', 'learn_hint_button',
            'learn_jumble_button', 'learn_give_up_button',
            'learn_feedback_revealer', 'learn_feedback_card',
            'learn_feedback_title', 'learn_feedback_detail',
            'learn_feynman_toggle_button', 'learn_next_button',
            'learn_feynman_box', 'learn_feynman_prompt_label', 'learn_feynman_textview',
            'learn_feynman_submit_button', 'learn_feynman_offline_button',
            'learn_feynman_result_label',
            'learn_backfill_button', 'learn_import_file_button', 'learn_import_folder_button',
            'learn_mining_spinner', 'learn_hist_search_entry', 'learn_hist_unmined_check',
            'learn_mining_status_label', 'learn_history_list',
            'learn_dex_at_risk_label', 'learn_dex_confusions_label',
            'learn_dex_sentences_btn', 'learn_dex_words_btn',
            'learn_dex_search_entry', 'learn_dex_jlpt_dropdown',
            'learn_export_tsv_button', 'learn_dex_count_label', 'learn_dex_list',
        )

        jlpt_model = Gtk.StringList.new([tr(lbl) for lbl in _JLPT_LABELS])
        self.learn_jlpt_dropdown.set_model(jlpt_model)
        self.learn_jlpt_dropdown.set_selected(0)
        self.learn_dex_jlpt_dropdown.set_model(
            Gtk.StringList.new([tr(lbl) for lbl in _JLPT_LABELS])
        )
        self.learn_dex_jlpt_dropdown.set_selected(0)
        self.learn_anime_dropdown.set_model(Gtk.StringList.new([tr('Todos os animes assistidos')]))
        self.learn_anime_dropdown.set_selected(0)

        self.learn_refresh_button.connect('clicked', lambda *_: self.refresh_learn_view())
        self.learn_rec_start_button.connect('clicked', self._on_start_recommended_clicked)
        self.learn_start_session_button.connect('clicked', lambda *_: self._start_learn_session())
        self.learn_start_ai_batch_button.connect(
            'clicked', lambda *_: self._start_ai_batch_session()
        )
        self.learn_end_session_button.connect('clicked', lambda *_: self._end_learn_session())
        self.learn_goto_dashboard_button.connect(
            'clicked', lambda *_: self.learn_stack.set_visible_child_name('dashboard')
        )

        self.learn_play_audio_button.connect('clicked', lambda *_: self._play_current_clip(1.0))
        self.learn_play_slow_button.connect('clicked', lambda *_: self._play_current_clip(0.75))
        self.learn_play_scene_button.connect('clicked', lambda *_: self._play_current_scene_video())
        self.learn_favorite_button.connect('toggled', self._on_learn_favorite_toggled)
        self.learn_answer_entry.connect('activate', lambda *_: self._submit_current_answer())
        self.learn_submit_button.connect('clicked', lambda *_: self._submit_current_answer())
        self.learn_hint_button.connect('clicked', lambda *_: self._advance_scaffolding_hint())
        self.learn_jumble_button.connect('clicked', lambda *_: self._activate_jumble_hint())
        self.learn_give_up_button.connect('clicked', lambda *_: self._give_up_current_item())
        self.learn_next_button.connect('clicked', lambda *_: self._advance_next_learn_item())

        self.learn_feynman_toggle_button.connect('clicked', lambda *_: self._open_feynman_panel())
        self.learn_feynman_submit_button.connect(
            'clicked', lambda *_: self._submit_feynman_explanation(offline_only=False)
        )
        self.learn_feynman_offline_button.connect(
            'clicked', lambda *_: self._submit_feynman_explanation(offline_only=True)
        )

        self.learn_backfill_button.connect('clicked', lambda *_: self._sync_learn_history())
        self.learn_import_file_button.connect('clicked', lambda *_: self._choose_import_sub_file())
        self.learn_import_folder_button.connect(
            'clicked', lambda *_: self._choose_import_sub_folder()
        )
        self.learn_hist_search_entry.connect('search-changed', lambda *_: self._render_learn_history())
        self.learn_hist_unmined_check.connect('toggled', lambda *_: self._render_learn_history())

        self.learn_dex_sentences_btn.connect('toggled', lambda *_: self._render_learn_dex())
        self.learn_dex_words_btn.connect('toggled', lambda *_: self._render_learn_dex())
        self.learn_dex_search_entry.connect('search-changed', lambda *_: self._render_learn_dex())
        self.learn_dex_jlpt_dropdown.connect('notify::selected', lambda *_: self._render_learn_dex())
        self.learn_export_tsv_button.connect('clicked', lambda *_: self._choose_export_tsv())

        return self.learn_page

    def show_learn(self: AnimeAppProtocol) -> None:
        if not settings.learning_enabled():
            self.show_notice(
                tr('Ative o módulo Aprender Japonês nas Configurações para usar esta aba.')
            )
            return
        self.current_anime = None
        self.stack.set_visible_child_name('learn')
        self.refresh_learn_view()

    def set_learning_enabled(self: AnimeAppProtocol, enabled: bool) -> None:
        active = bool(enabled)
        settings.set_learning_enabled(active)
        nav_btn = getattr(self, 'nav_learn_button', None)
        if nav_btn is not None:
            nav_btn.set_visible(active)
        if active:
            try:
                self._learn_store().backfill_from_history()
            except Exception:
                pass
            if self.stack.get_visible_child_name() == 'learn':
                self.refresh_learn_view()
        elif self.stack.get_visible_child_name() == 'learn':
            self.show_catalog()

    def refresh_learn_view(self: AnimeAppProtocol) -> None:
        if not hasattr(self, 'learn_page') or not settings.learning_enabled():
            return
        store = self._learn_store()
        if not store.list_archived_episodes(limit=1):
            store.backfill_from_history()
        self._render_learn_dashboard()
        self._render_learn_history()
        self._render_learn_dex()

    # ------------------------------------------------------------------
    # Dashboard & Mode Selection
    # ------------------------------------------------------------------

    def _selected_target_type(self: AnimeAppProtocol) -> str:
        if self.learn_target_words_btn.get_active():
            return 'word'
        if self.learn_target_mixed_btn.get_active():
            return 'mixed'
        return 'sentence'

    def _selected_learning_mode(self: AnimeAppProtocol) -> str:
        mode_map = (
            (self.learn_mode_adaptive_btn, 'adaptive'),
            (self.learn_mode_ai_btn, 'ai'),
            (self.learn_mode_focus_btn, 'focus'),
            (self.learn_mode_review_btn, 'review'),
            (self.learn_mode_new_btn, 'new'),
            (self.learn_mode_hard_btn, 'hard'),
        )
        for btn, mode in mode_map:
            if btn.get_active():
                return mode
        return 'adaptive'

    def _set_learning_mode_button(self: AnimeAppProtocol, mode: str) -> None:
        mapping = {
            'adaptive': self.learn_mode_adaptive_btn,
            'ai': self.learn_mode_ai_btn,
            'focus': self.learn_mode_focus_btn,
            'review': self.learn_mode_review_btn,
            'new': self.learn_mode_new_btn,
            'hard': self.learn_mode_hard_btn,
        }
        btn = mapping.get(mode, self.learn_mode_adaptive_btn)
        btn.set_active(True)

    def _selected_anime_filter(self: AnimeAppProtocol) -> int | None:
        idx = int(self.learn_anime_dropdown.get_selected())
        if 0 <= idx < len(self._learn_anime_filter_ids):
            return self._learn_anime_filter_ids[idx]
        return None

    def _selected_jlpt_filter(self: AnimeAppProtocol) -> int | None:
        idx = int(self.learn_jlpt_dropdown.get_selected())
        if 0 <= idx < len(_JLPT_OPTIONS):
            return _JLPT_OPTIONS[idx]
        return None

    def _render_learn_dashboard(self: AnimeAppProtocol) -> None:
        engine = self._learn_engine()
        summary = engine.get_user_summary(daily_goal=settings.learning_daily_goal())

        self.learn_kpi_elo.set_label(f'{summary.elo_rating:.0f}')
        self.learn_kpi_streak.set_label(f'{summary.streak_days}d')
        self.learn_kpi_goal.set_label(f'{summary.today_reviews}/{summary.daily_goal}')
        mastered_all = summary.sentences_mastered + summary.words_mastered
        total_all = summary.sentences_total + summary.words_total
        self.learn_kpi_mastered.set_label(f'{mastered_all} / {total_all}')
        self.learn_kpi_due.set_label(str(summary.due_count))
        if summary.predicted_avg_recall is not None:
            self.learn_kpi_recall.set_label(f'{summary.predicted_avg_recall * 100:.0f}%')
        else:
            self.learn_kpi_recall.set_label('--')

        self._learn_recommended_mode = summary.recommended_mode
        mode_label = jp_learning_engine.LEARNING_MODE_LABELS.get(
            summary.recommended_mode, summary.recommended_mode
        )
        self.learn_rec_title.set_label(tr(f'Recomendado pela IA: {mode_label}'))
        self.learn_rec_reason.set_label(tr(summary.recommended_reason))

        # Populate anime filter preserving current selection
        prev_aid = self._selected_anime_filter()
        labels = [tr('Todos os animes assistidos')]
        ids: list[int | None] = [None]
        seen_ids: set[int] = set()
        for ap in summary.anime_progress:
            if ap.anilist_id is None or ap.anilist_id in seen_ids:
                continue
            seen_ids.add(int(ap.anilist_id))
            ids.append(int(ap.anilist_id))
            labels.append(f'{ap.anime_title} ({ap.sentences_count})')
        self._learn_anime_filter_ids = ids
        self.learn_anime_dropdown.set_model(Gtk.StringList.new(labels))
        if prev_aid in ids:
            self.learn_anime_dropdown.set_selected(ids.index(prev_aid))
        else:
            self.learn_anime_dropdown.set_selected(0)

        store = self._learn_store()
        pending_drills = store.list_ai_drills(status='pending', limit=100)
        pending_feynman = store.list_feynman_tasks(status='awaiting_ai', limit=50)
        evaluated_feynman = store.list_feynman_tasks(status='evaluated', limit=10)

        self.learn_start_ai_batch_button.set_visible(bool(pending_drills))
        if pending_drills:
            self.learn_start_ai_batch_button.set_label(
                tr(f'Treinar Sessão IA ({len(pending_drills)})')
            )

        inbox_lines: list[str] = []
        if pending_drills:
            batch_name = str(pending_drills[0].get('batch_title') or 'Treino IA')
            inbox_lines.append(
                tr(f'{len(pending_drills)} exercício(s) pendente(s) no lote “{batch_name}”.')
            )
        if pending_feynman:
            inbox_lines.append(
                tr(
                    f'{len(pending_feynman)} explicação(ões) Feynman aguardando '
                    'avaliação da IA via MCP.'
                )
            )
        elif evaluated_feynman:
            latest = evaluated_feynman[0]
            inbox_lines.append(
                tr(
                    f'Última avaliação Feynman ({latest.get("evaluated_by", "ia")}): '
                    f'{latest.get("score", 0)}/50 — {latest.get("ai_feedback", "")}'
                )
            )

        self.learn_ai_inbox_card.set_visible(bool(inbox_lines))
        self.learn_ai_inbox_detail.set_label('\n'.join(inbox_lines))

    def _on_start_recommended_clicked(self: AnimeAppProtocol, _btn: Gtk.Button) -> None:
        self._set_learning_mode_button(self._learn_recommended_mode)
        self._start_learn_session()

    # ------------------------------------------------------------------
    # Active Training Runner (Sentence, Word, AI Batch, Memory/Infinite, Feynman)
    # ------------------------------------------------------------------

    def _start_learn_session(self: AnimeAppProtocol) -> None:
        self._learn_session_active = True
        self._learn_session_is_ai_batch = False
        self._learn_ai_queue = []
        self._learn_current_ai_drill = None
        self._learn_recent_keys.clear()
        self._learn_retry_pool.clear()
        self._learn_session_count = 0
        self._learn_session_wins = 0
        self.learn_stack.set_visible_child_name('session')
        self._advance_next_learn_item()

    def _start_ai_batch_session(self: AnimeAppProtocol) -> None:
        drills = self._learn_store().list_ai_drills(status='pending', limit=50)
        if not drills:
            self.show_notice(tr('Nenhum exercício da IA pendente no momento.'))
            return
        self._learn_session_active = True
        self._learn_session_is_ai_batch = True
        self._learn_ai_queue = list(reversed(drills))
        self._learn_current_selection = None
        self._learn_session_count = 0
        self._learn_session_wins = 0
        self.learn_stack.set_visible_child_name('session')
        self._advance_next_learn_item()

    def _start_specific_item_drill(
        self: AnimeAppProtocol,
        item_type: str,
        item_id: int,
    ) -> None:
        sel = self._learn_engine().select_specific_item(
            item_type,
            item_id,
            memory_mode=bool(self.learn_memory_mode_check.get_active()),
        )
        if sel is None:
            return
        self._learn_session_active = True
        self._learn_session_is_ai_batch = False
        self._learn_ai_queue = []
        self._learn_current_ai_drill = None
        self._learn_recent_keys = [(item_type, item_id)]
        self._learn_retry_pool = []
        self._learn_is_current_retry = False
        self._learn_retry_wait_steps = 0
        self._learn_session_count = 0
        self._learn_session_wins = 0
        self.learn_stack.set_visible_child_name('session')
        self._present_engine_selection(sel)

    def _end_learn_session(self: AnimeAppProtocol) -> None:
        jp_audio_player.default_player().stop()
        self._learn_session_active = False
        self._learn_current_selection = None
        self._learn_current_ai_drill = None
        self.learn_prompt_card.set_visible(False)
        self.learn_feedback_revealer.set_reveal_child(False)
        self.learn_session_empty_card.set_visible(True)
        self.learn_session_progress_label.set_label(tr('Nenhum item ativo'))
        self.refresh_learn_view()

    def _reset_round_ui(self: AnimeAppProtocol) -> None:
        self._learn_item_started_at = time.monotonic()
        self._learn_hints_used = 0
        self._learn_jumbled_used = False
        self._learn_wrong_guesses = 0
        self._learn_close_guesses = 0
        self._learn_round_finished = False
        self._learn_current_feynman_id = None

        self.learn_feedback_revealer.set_reveal_child(False)
        self.learn_feynman_box.set_visible(False)
        self.learn_feynman_result_label.set_visible(False)
        self.learn_feynman_textview.get_buffer().set_text('')
        for cls in ('learn-feedback-win', 'learn-feedback-close', 'learn-feedback-loss'):
            self.learn_feedback_card.remove_css_class(cls)

        self.learn_prompt_hint_label.set_visible(False)
        self.learn_prompt_hint_label.set_label('')
        _clear_flowbox(self.learn_chips_box)
        self.learn_chips_box.set_visible(False)
        self.learn_answer_entry.set_text('')
        self.learn_answer_entry.set_sensitive(True)
        self.learn_submit_button.set_sensitive(True)
        self.learn_hint_button.set_sensitive(True)
        self.learn_jumble_button.set_sensitive(True)
        self.learn_give_up_button.set_sensitive(True)
        self.learn_answer_entry.grab_focus()

    def _advance_next_learn_item(self: AnimeAppProtocol) -> None:
        if not self._learn_session_active:
            return
        jp_audio_player.default_player().stop()

        if self._learn_session_is_ai_batch:
            if not self._learn_ai_queue:
                self.show_notice(
                    tr(f'Sessão IA concluída! {self._learn_session_wins}/{self._learn_session_count} acertos.')
                )
                self._end_learn_session()
                return
            drill = self._learn_ai_queue.pop(0)
            self._present_ai_drill(drill)
            return

        # Standard adaptive session (20 items unless Infinite Mode)
        is_infinite = bool(self.learn_infinite_mode_check.get_active())
        if not is_infinite and self._learn_session_count >= 20:
            self.show_notice(
                tr(f'Sessão concluída! {self._learn_session_wins}/{self._learn_session_count} acertos.')
            )
            self._end_learn_session()
            return

        mode = self._selected_learning_mode()
        mem_mode = bool(self.learn_memory_mode_check.get_active())
        sel: jp_learning_engine.SelectedDrillItem | None = None
        is_retry = False
        if self._learn_retry_pool and self._learn_retry_wait_steps >= 1:
            r_type, r_id = self._learn_retry_pool.pop(0)
            sel = self._learn_engine().select_specific_item(
                r_type, r_id, memory_mode=mem_mode
            )
            is_retry = sel is not None
            self._learn_retry_wait_steps = 0

        if sel is None:
            sel = self._learn_engine().select_next_item(
                mode=mode,
                target_type=self._selected_target_type(),
                anilist_id=self._selected_anime_filter(),
                jlpt_level=self._selected_jlpt_filter(),
                exclude_keys=set(self._learn_recent_keys[-8:]),
                memory_mode=mem_mode,
            )
            self._learn_retry_wait_steps += 1

        if sel is None:
            self.learn_prompt_card.set_visible(False)
            self.learn_session_empty_card.set_visible(True)
            self.learn_feedback_revealer.set_reveal_child(False)
            self.show_notice(
                tr('Nenhum item disponível para este filtro. Minere episódios na aba Animes.')
            )
            return

        self._learn_is_current_retry = is_retry
        self._learn_recent_keys.append((sel.item_type, sel.item_id))
        if len(self._learn_recent_keys) > 20:
            self._learn_recent_keys = self._learn_recent_keys[-12:]
        self._present_engine_selection(sel)

    def _present_engine_selection(
        self: AnimeAppProtocol,
        sel: jp_learning_engine.SelectedDrillItem,
    ) -> None:
        self._learn_current_ai_drill = None
        self._learn_current_selection = sel
        self._reset_round_ui()

        self.learn_session_empty_card.set_visible(False)
        self.learn_prompt_card.set_visible(True)
        mode = self._selected_learning_mode()
        mode_lbl = jp_learning_engine.LEARNING_MODE_LABELS.get(mode, mode)
        self.learn_session_mode_pill.set_label(tr(mode_lbl))
        self.learn_session_retry_pill.set_visible(self._learn_is_current_retry)
        mem_mode = bool(self.learn_memory_mode_check.get_active())
        self.learn_session_memory_pill.set_visible(mem_mode)
        goal_txt = '∞' if self.learn_infinite_mode_check.get_active() else '20'
        self.learn_session_progress_label.set_label(
            tr(f'Item {self._learn_session_count + 1} / {goal_txt} · {self._learn_session_wins} acertos')
        )

        data = sel.data
        if sel.item_type == 'sentence':
            jlpt = f' · N{data["jlpt_level"]}' if data.get('jlpt_level') else ''
            ep = f' Ep.{data["episode_number"]}' if data.get('episode_number') else ''
            anime_name = data.get('anime_title') or 'Anime'
            self.learn_prompt_meta_label.set_label(f'{anime_name}{ep}{jlpt}')
            self.learn_favorite_button.set_visible(True)
            self._learn_updating_fav = True
            try:
                self.learn_favorite_button.set_active(bool(data.get('is_favorite')))
            finally:
                self._learn_updating_fav = False

            clip_path = str(data.get('audio_clip_path') or '').strip()
            has_clip = bool(clip_path and Path(clip_path).is_file())
            self._learn_current_audio_clip = clip_path if has_clip else ''
            self._learn_current_tts_text = str(data.get('ja_text') or '').strip()
            has_tts = jp_audio_player.has_tts_engine() and bool(self._learn_current_tts_text)
            video_src = self._resolve_sentence_video_source(data)
            self._learn_current_video_source = video_src
            has_video = video_src is not None

            self.learn_play_audio_button.set_visible(has_clip or has_tts)
            self.learn_play_slow_button.set_visible(has_clip or has_tts)
            self.learn_play_scene_button.set_visible(has_video)
            self.learn_audio_row.set_visible(has_clip or has_tts or has_video)
            if has_clip:
                self.learn_audio_status_label.set_label(tr('Clipe do anime pronto para escuta'))
            elif has_tts:
                self.learn_audio_status_label.set_label(tr('Sem clipe do anime — áudio TTS de apoio'))
            else:
                self.learn_audio_status_label.set_label('')

            thumb_path = str(data.get('thumb_path') or '').strip()
            has_thumb = bool(thumb_path and Path(thumb_path).is_file())
            if has_thumb:
                self.learn_scene_picture.set_filename(thumb_path)
                self.learn_scene_picture.set_visible(not mem_mode)
            else:
                self.learn_scene_picture.set_filename(None)
                self.learn_scene_picture.set_visible(False)
                if has_video:
                    self._maybe_backfill_scene_thumb(sel.item_id, data, video_src, show_now=not mem_mode)

            if mem_mode:
                self.learn_prompt_main_label.set_markup(
                    f'<span alpha="65%">{GLib.markup_escape_text(tr("[Modo Memória] Ouça o áudio e digite o significado ou a fala em japonês."))}</span>'
                )
                if has_clip:
                    self._play_current_clip(1.0)
            else:
                self.learn_prompt_main_label.set_markup(
                    GLib.markup_escape_text(str(data.get('ja_text') or ''))
                )
        else:
            self._learn_current_video_source = None
            self.learn_scene_picture.set_filename(None)
            self.learn_scene_picture.set_visible(False)
            self.learn_play_scene_button.set_visible(False)
            jlpt = f' · N{data["jlpt_level"]}' if data.get('jlpt_level') else ''
            pos = f' · {data["pos"]}' if data.get('pos') else ''
            self.learn_prompt_meta_label.set_label(f'{tr("Palavra")}{pos}{jlpt}')
            self.learn_favorite_button.set_visible(False)
            self.learn_audio_row.set_visible(False)
            if mem_mode:
                kana = str(data.get('reading') or data.get('reading_kana') or '')
                self.learn_prompt_main_label.set_markup(
                    GLib.markup_escape_text(f'[Memória] {kana or data.get("romaji") or data.get("lemma")}')
                )
            else:
                self.learn_prompt_main_label.set_markup(
                    GLib.markup_escape_text(str(data.get('lemma') or ''))
                )

        if sel.initial_scaffolding_step > 0 and not mem_mode:
            self._apply_scaffolding_step(1)

    def _present_ai_drill(self: AnimeAppProtocol, drill: dict[str, Any]) -> None:
        self._learn_current_selection = None
        self._learn_current_ai_drill = drill
        self._learn_current_video_source = None
        self._learn_current_audio_clip = ''
        self._learn_current_tts_text = ''
        self._reset_round_ui()

        self.learn_session_empty_card.set_visible(False)
        self.learn_prompt_card.set_visible(True)
        self.learn_session_mode_pill.set_label(str(drill.get('batch_title') or 'IA (MCP)'))
        self.learn_session_retry_pill.set_visible(False)
        self.learn_session_memory_pill.set_visible(False)
        total_left = self._learn_session_count + 1 + len(self._learn_ai_queue)
        self.learn_session_progress_label.set_label(
            tr(f'Exercício {self._learn_session_count + 1} / {total_left}')
        )
        self.learn_favorite_button.set_visible(False)
        self.learn_audio_row.set_visible(False)
        self.learn_scene_picture.set_filename(None)
        self.learn_scene_picture.set_visible(False)

        linked: dict[str, Any] | None = None
        target_type = str(drill.get('target_item_type') or '')
        target_id = drill.get('target_item_id')
        if target_type == 'sentence' and target_id is not None:
            linked = self._learn_store().get_sentence(int(target_id))
        elif target_type == 'word' and target_id is not None:
            word_obj = self._learn_store().get_word(int(target_id))
            examples = list((word_obj or {}).get('examples') or ())
            linked = next(
                (ex for ex in examples if ex.get('audio_clip_path') and Path(str(ex['audio_clip_path'])).is_file()),
                examples[0] if examples else None,
            )

        p_ja = str(drill.get('prompt_ja') or '').strip()
        p_pt = str(drill.get('prompt_pt') or '').strip()
        self._learn_current_tts_text = p_ja or str((linked or {}).get('ja_text') or '').strip()
        has_clip = False
        has_video = False
        if linked:
            t_path = str(linked.get('thumb_path') or '').strip()
            if t_path and Path(t_path).is_file():
                self.learn_scene_picture.set_filename(t_path)
                self.learn_scene_picture.set_visible(True)
            v_src = self._resolve_sentence_video_source(linked)
            c_path = str(linked.get('audio_clip_path') or '').strip()
            has_clip = bool(c_path and Path(c_path).is_file())
            if has_clip:
                self._learn_current_audio_clip = c_path
            if v_src is not None:
                self._learn_current_video_source = v_src
                has_video = True

        has_tts = jp_audio_player.has_tts_engine() and bool(self._learn_current_tts_text)
        is_listen_drill = str(drill.get('drill_kind') or '') == 'listen_and_type'
        if has_clip or has_video or has_tts or is_listen_drill:
            self.learn_play_audio_button.set_visible(has_clip or has_tts)
            self.learn_play_slow_button.set_visible(has_clip or has_tts)
            self.learn_play_scene_button.set_visible(has_video)
            self.learn_audio_row.set_visible(True)
            if has_clip:
                self.learn_audio_status_label.set_label(tr('Clipe do anime pronto para escuta'))
            elif has_tts:
                self.learn_audio_status_label.set_label(tr('Sem clipe do anime — áudio TTS de apoio'))
            else:
                self.learn_audio_status_label.set_label(tr('Sem áudio extraído para este episódio (use leitura/dica)'))

        self.learn_prompt_meta_label.set_label(
            tr(f'Sessão personalizada da IA · {drill.get("drill_kind", "translate")}')
        )
        main_txt = f'{p_ja}\n{p_pt}' if p_ja else p_pt
        self.learn_prompt_main_label.set_markup(GLib.markup_escape_text(main_txt))

        choices = [str(c) for c in (drill.get('choices') or ()) if str(c).strip()]
        if choices:
            _clear_flowbox(self.learn_chips_box)
            for choice in choices:
                btn = Gtk.Button(label=choice)
                btn.connect('clicked', lambda _b, c=choice: self._submit_ai_choice(c))
                self.learn_chips_box.insert(btn, -1)
            self.learn_chips_box.set_visible(True)

    def _submit_ai_choice(self: AnimeAppProtocol, choice: str) -> None:
        if self._learn_round_finished:
            return
        self.learn_answer_entry.set_text(choice)
        self._submit_current_answer()

    def _play_current_clip(self: AnimeAppProtocol, speed: float) -> None:
        clip_path = str(getattr(self, '_learn_current_audio_clip', '') or '').strip()
        if clip_path and Path(clip_path).is_file():
            self.learn_audio_status_label.set_label(tr(f'Tocando ({speed:.2f}x)…'))
            jp_audio_player.default_player().play_clip(
                clip_path,
                speed=speed,
                on_done=lambda: GLib.idle_add(
                    self.learn_audio_status_label.set_label,
                    tr('Clipe do anime pronto para escuta'),
                ),
            )
            return
        tts_text = str(getattr(self, '_learn_current_tts_text', '') or '').strip()
        if tts_text and jp_audio_player.default_player().speak_japanese(
            tts_text,
            speed=speed,
            on_done=lambda: GLib.idle_add(
                self.learn_audio_status_label.set_label,
                tr('Sem clipe do anime — áudio TTS de apoio'),
            ),
        ):
            self.learn_audio_status_label.set_label(tr(f'Falando TTS ({speed:.2f}x)…'))
            return
        self.learn_audio_status_label.set_label(tr('Clipe não extraído no cache.'))

    def _resolve_sentence_video_source(
        self: AnimeAppProtocol,
        data: dict[str, Any],
    ) -> str | Path | None:
        archive_key = str(data.get('archive_key') or '').strip()
        if not archive_key:
            return None
        ep_rec = self._learn_store().get_archived_episode(archive_key)
        if not ep_rec:
            return None
        local = downloader.find_existing_download(
            magnet=ep_rec.get('magnet') or None,
            file_index=ep_rec.get('file_index'),
            file_name=ep_rec.get('episode_file') or None,
            stream_url=ep_rec.get('stream_url') or None,
        )
        if local is not None and local.is_file():
            return local
        ep_file = str(ep_rec.get('episode_file') or '').strip()
        if ep_file and Path(ep_file).is_file():
            return Path(ep_file)
        s_url = str(ep_rec.get('stream_url') or '').strip()
        if s_url.lower().startswith(('http://', 'https://')):
            return s_url
        return None

    def _maybe_backfill_scene_thumb(
        self: AnimeAppProtocol,
        sentence_id: int,
        data: dict[str, Any],
        video_source: str | Path,
        *,
        show_now: bool,
    ) -> None:
        src_str = str(video_source)
        if not Path(src_str).is_file():
            return
        start_s = float(data.get('start_sec') or 0.0)
        end_s = max(start_s + 0.5, float(data.get('end_sec') or start_s + 2.0))
        mid_ts = (start_s + end_s) * 0.5
        archive_key = str(data.get('archive_key') or '')
        clip_hash = hashlib.sha1(
            f"{archive_key}|{start_s:.2f}|{data.get('ja_text', '')}".encode('utf-8')
        ).hexdigest()[:12]
        dest = (
            settings.learning_media_dir()
            / str(data.get('anilist_id') or 'misc')
            / f"ep_{data.get('episode_number') or 'x'}"
            / f'thumb_{clip_hash}.jpg'
        )

        def worker() -> None:
            thumb = media_probe.extract_frame_thumbnail(video_source, mid_ts, dest)
            if thumb is None or not thumb.is_file():
                return
            self._learn_store().set_sentence_thumb(sentence_id, str(thumb))
            data['thumb_path'] = str(thumb)

            def apply_ui() -> bool:
                cur = self._learn_current_selection
                if cur is not None and cur.item_type == 'sentence' and cur.item_id == sentence_id:
                    self.learn_scene_picture.set_filename(str(thumb))
                    if show_now or self._learn_round_finished or self._learn_hints_used >= 1:
                        self.learn_scene_picture.set_visible(True)
                return False

            GLib.idle_add(apply_ui)

        threading.Thread(target=worker, daemon=True).start()

    def _play_current_scene_video(self: AnimeAppProtocol) -> None:
        v_src = self._learn_current_video_source
        start_s = 0.0
        end_s = 4.0
        sel = self._learn_current_selection
        if sel is not None and sel.item_type == 'sentence':
            start_s = float(sel.data.get('start_sec') or 0.0)
            end_s = float(sel.data.get('end_sec') or (start_s + 3.0))
        elif self._learn_current_ai_drill is not None and self._learn_current_ai_drill.get('target_item_id'):
            linked = self._learn_store().get_sentence(int(self._learn_current_ai_drill['target_item_id']))
            if linked:
                start_s = float(linked.get('start_sec') or 0.0)
                end_s = float(linked.get('end_sec') or (start_s + 3.0))
        if v_src is None:
            self.show_notice(tr('Não foi possível abrir o vídeo desta cena.'))
            return
        self.learn_audio_status_label.set_label(tr('Reproduzindo cena no mpv…'))
        ok = jp_audio_player.default_player().play_video_scene(
            v_src,
            start_sec=start_s,
            end_sec=end_s,
            on_done=lambda: GLib.idle_add(
                self.learn_audio_status_label.set_label,
                '',
            ),
        )
        if not ok:
            self.learn_audio_status_label.set_label(tr('Não foi possível abrir o vídeo desta cena.'))

    def _on_learn_favorite_toggled(self: AnimeAppProtocol, btn: Gtk.ToggleButton) -> None:
        if self._learn_updating_fav:
            return
        sel = self._learn_current_selection
        if sel is None or sel.item_type != 'sentence':
            return
        self._learn_store().set_sentence_favorite(sel.item_id, bool(btn.get_active()))

    def _advance_scaffolding_hint(self: AnimeAppProtocol) -> None:
        if self._learn_round_finished:
            return
        self._learn_hints_used += 1
        if self._learn_current_ai_drill is not None:
            hints = self._learn_current_ai_drill.get('hints') or []
            if hints:
                idx = min(len(hints) - 1, self._learn_hints_used - 1)
                self.learn_prompt_hint_label.set_label(tr(f'Dica: {hints[idx]}'))
                self.learn_prompt_hint_label.set_visible(True)
            return
        self._apply_scaffolding_step(self._learn_hints_used)

    def _apply_scaffolding_step(self: AnimeAppProtocol, step: int) -> None:
        sel = self._learn_current_selection
        if sel is None:
            return
        data = sel.data
        if sel.item_type == 'sentence':
            furi = str(data.get('ja_furigana') or data.get('ja_text') or '')
            if step == 1:
                self.learn_prompt_main_label.set_markup(jp_text.furigana_to_pango(furi))
                t_path = str(data.get('thumb_path') or '').strip()
                if t_path and Path(t_path).is_file():
                    self.learn_scene_picture.set_filename(t_path)
                    self.learn_scene_picture.set_visible(True)
                prev_c = str(data.get('context_prev') or '').strip()
                if prev_c:
                    self.learn_prompt_hint_label.set_label(tr(f'Fala anterior: {prev_c}'))
                    self.learn_prompt_hint_label.set_visible(True)
            elif step == 2:
                self.learn_prompt_main_label.set_markup(jp_text.furigana_to_pango(furi))
                words = data.get('words') or ()
                _clear_flowbox(self.learn_chips_box)
                for w in list(words)[:8]:
                    lemma = str(w.get('lemma') or w.get('surface_form') or '')
                    kana = str(w.get('reading') or w.get('reading_surface') or '')
                    m_pt = str(w.get('meaning_pt') or w.get('meaning_en') or '')
                    chip = Gtk.Label(
                        label=f'{lemma} ({kana}): {m_pt}' if m_pt else f'{lemma} ({kana})'
                    )
                    chip.add_css_class('count-pill')
                    self.learn_chips_box.insert(chip, -1)
                if words:
                    self.learn_chips_box.set_visible(True)
            else:
                romaji = str(data.get('romaji') or '').strip()
                trans = str(data.get('translation_pt') or data.get('translation_en') or '').strip()
                prefix = trans[:max(4, len(trans) // 3)] + '…' if trans else ''
                self.learn_prompt_hint_label.set_label(
                    f'Romaji: {romaji}' + (f' · Início: {prefix}' if prefix else '')
                )
                self.learn_prompt_hint_label.set_visible(True)
        else:
            kana = str(data.get('reading') or data.get('reading_kana') or '')
            romaji = str(data.get('romaji') or '')
            meaning = str(data.get('meaning_pt') or data.get('meaning_en') or '')
            if step == 1:
                self.learn_prompt_hint_label.set_label(f'Leitura: {kana} ({romaji})')
                self.learn_prompt_hint_label.set_visible(True)
            else:
                first_w = meaning.split(';')[0][:max(3, len(meaning) // 3)]
                self.learn_prompt_hint_label.set_label(
                    f'Leitura: {kana} ({romaji}) · Pista: {first_w}…'
                )
                self.learn_prompt_hint_label.set_visible(True)

    def _activate_jumble_hint(self: AnimeAppProtocol) -> None:
        if self._learn_round_finished:
            return
        self._learn_jumbled_used = True
        segments: list[str] = []
        if self._learn_current_ai_drill is not None:
            exp = self._learn_current_ai_drill.get('expected_answers') or []
            raw_target = str(
                exp[0] if exp else self._learn_current_ai_drill.get('prompt_ja') or ''
            ).strip()
            segments = raw_target.split() if ' ' in raw_target else list(raw_target)
        elif self._learn_current_selection is not None:
            sel = self._learn_current_selection
            data = sel.data
            if sel.item_type == 'sentence' and data.get('words'):
                segments = [
                    str(w.get('surface_form') or w.get('lemma') or '').strip()
                    for w in data['words']
                    if str(w.get('surface_form') or w.get('lemma') or '').strip()
                ]
            if not segments:
                raw_target = str(
                    data.get('ja_text')
                    or data.get('reading')
                    or data.get('lemma')
                    or ''
                ).strip()
                segments = [ch for ch in raw_target if not ch.isspace()]
        segs = jp_text.jumble_jp_segments(segments)
        if not segs:
            return
        _clear_flowbox(self.learn_chips_box)
        for seg in segs:
            lbl = Gtk.Label(label=seg)
            lbl.add_css_class('count-pill')
            self.learn_chips_box.insert(lbl, -1)
        self.learn_chips_box.set_visible(True)

    def _accepted_answers_for_current(
        self: AnimeAppProtocol,
    ) -> dict[str, jp_text.AnswerMatch]:
        if self._learn_current_ai_drill is not None:
            extras = [
                str(ans).strip()
                for ans in (self._learn_current_ai_drill.get('expected_answers') or ())
                if str(ans).strip()
            ]
            return jp_text.build_accepted_answers_map(
                extra_answers=extras,
                is_sentence=False,
            )
        sel = self._learn_current_selection
        if sel is None:
            return {}
        data = sel.data
        if sel.item_type == 'sentence':
            return jp_text.build_accepted_answers_map(
                ja_text=str(data.get('ja_text') or ''),
                reading_kana=str(data.get('reading_kana') or ''),
                romaji=str(data.get('romaji') or ''),
                translation_pt=str(data.get('translation_pt') or ''),
                translation_en=str(data.get('translation_en') or ''),
                is_sentence=True,
            )
        return jp_text.build_accepted_answers_map(
            ja_text=str(data.get('lemma') or ''),
            reading_kana=str(data.get('reading') or data.get('reading_kana') or ''),
            romaji=str(data.get('romaji') or ''),
            translation_pt=str(data.get('meaning_pt') or ''),
            translation_en=str(data.get('meaning_en') or ''),
            is_sentence=False,
        )

    def _submit_current_answer(self: AnimeAppProtocol) -> None:
        if self._learn_round_finished:
            self._advance_next_learn_item()
            return
        guess = self.learn_answer_entry.get_text().strip()
        if not guess:
            return

        ans_map = self._accepted_answers_for_current()
        status, _match = jp_text.match_jp_guess(guess, ans_map)
        if status == jp_text.GuessResult.CLOSE:
            self._learn_close_guesses += 1
            self.learn_feedback_revealer.set_reveal_child(True)
            self.learn_feedback_card.remove_css_class('learn-feedback-win')
            self.learn_feedback_card.remove_css_class('learn-feedback-loss')
            self.learn_feedback_card.add_css_class('learn-feedback-close')
            self.learn_feedback_title.set_label(tr('Quase lá! Confira acento ou digitação.'))
            self.learn_feedback_detail.set_label(
                tr('Sua resposta está muito próxima — ajuste e pressione Enter novamente.')
            )
            self.learn_feynman_toggle_button.set_visible(False)
            self.learn_next_button.set_visible(False)
            return

        if status == jp_text.GuessResult.EXACT:
            self._finalize_round(outcome='win', close_or_note='')
            return

        self._learn_wrong_guesses += 1
        if self._learn_wrong_guesses < 2:
            self.learn_feedback_revealer.set_reveal_child(True)
            self.learn_feedback_card.remove_css_class('learn-feedback-win')
            self.learn_feedback_card.add_css_class('learn-feedback-loss')
            self.learn_feedback_title.set_label(tr('Ainda não — tente novamente (1/2)!'))
            self.learn_feedback_detail.set_label(
                tr('Use "Dica" ou "Jumble" se quiser apoio progressivo antes de revelar.')
            )
            self.learn_feynman_toggle_button.set_visible(False)
            self.learn_next_button.set_visible(False)
            return

        self._finalize_round(outcome='timeout', close_or_note='')

    def _give_up_current_item(self: AnimeAppProtocol) -> None:
        if self._learn_round_finished:
            return
        self._finalize_round(outcome='give_up', close_or_note='')

    def _finalize_round(
        self: AnimeAppProtocol,
        *,
        outcome: str,
        close_or_note: str,
    ) -> None:
        self._learn_round_finished = True
        self._learn_session_count += 1
        if outcome == 'win':
            self._learn_session_wins += 1

        self.learn_answer_entry.set_sensitive(False)
        self.learn_submit_button.set_sensitive(False)
        self.learn_hint_button.set_sensitive(False)
        self.learn_jumble_button.set_sensitive(False)
        self.learn_give_up_button.set_sensitive(False)
        self.learn_feynman_toggle_button.set_visible(True)
        self.learn_next_button.set_visible(True)
        self.learn_feedback_revealer.set_reveal_child(True)

        for cls in ('learn-feedback-win', 'learn-feedback-close', 'learn-feedback-loss'):
            self.learn_feedback_card.remove_css_class(cls)
        self.learn_feedback_card.add_css_class(
            'learn-feedback-win' if outcome == 'win' else 'learn-feedback-loss'
        )

        elapsed = max(0.2, time.monotonic() - self._learn_item_started_at)

        if self._learn_current_ai_drill is not None:
            drill = self._learn_current_ai_drill
            self._learn_store().complete_ai_drill(int(drill['drill_id']), outcome)
            # Also update progress if linked to a sentence/word
            if drill.get('target_item_id') is not None:
                t_type = str(drill.get('target_item_type') or 'sentence')
                self._learn_engine().record_outcome(
                    item_type=t_type,
                    item_id=int(drill['target_item_id']),
                    outcome=outcome,
                    elapsed_seconds=elapsed,
                    extra_hints_used=self._learn_hints_used,
                    jumbled_used=self._learn_jumbled_used,
                    wrong_guesses=self._learn_wrong_guesses,
                    close_guesses=self._learn_close_guesses,
                    learning_mode='ai',
                    drill_kind=str(drill.get('drill_kind') or 'translate'),
                )
            exp = ', '.join(str(x) for x in (drill.get('expected_answers') or ()))
            note = str(drill.get('grammar_note') or '').strip()
            self.learn_feedback_title.set_label(
                tr('Excelente!') if outcome == 'win' else tr('Resposta esperada:')
            )
            detail = f'<b>{GLib.markup_escape_text(exp)}</b>'
            if note:
                detail += f'\n{GLib.markup_escape_text(note)}'
            self.learn_feedback_detail.set_markup(detail)
            self.learn_next_button.grab_focus()
            return

        sel = self._learn_current_selection
        if sel is None:
            return
        mode = self._selected_learning_mode()
        is_retry = self._learn_is_current_retry
        if outcome != 'win' and (sel.item_type, sel.item_id) not in self._learn_retry_pool:
            if sel.retry_chance >= 0.35:
                self._learn_retry_pool.append((sel.item_type, sel.item_id))

        upd = self._learn_engine().record_outcome(
            item_type=sel.item_type,
            item_id=sel.item_id,
            group_id=str(
                sel.data.get('jlpt_level') or sel.data.get('anilist_id') or ''
            ),
            difficulty_prior=float(sel.data.get('difficulty_prior') or 0.35),
            outcome=outcome,
            elapsed_seconds=elapsed,
            extra_hints_used=self._learn_hints_used,
            jumbled_used=self._learn_jumbled_used,
            wrong_guesses=self._learn_wrong_guesses,
            close_guesses=self._learn_close_guesses,
            scaffolding_step_reached=self._learn_hints_used,
            learning_mode=mode,
            is_immediate_retry=is_retry,
        )

        feedback_line = jp_learning_engine.format_learning_feedback(
            upd, won=(outcome == 'win')
        )
        data = sel.data
        if sel.item_type == 'sentence':
            furi = str(data.get('ja_furigana') or data.get('ja_text') or '')
            self.learn_prompt_main_label.set_markup(jp_text.furigana_to_pango(furi))
            t_path = str(data.get('thumb_path') or '').strip()
            if t_path and Path(t_path).is_file():
                self.learn_scene_picture.set_filename(t_path)
                self.learn_scene_picture.set_visible(True)
            trans = str(data.get('translation_pt') or data.get('translation_en') or '').strip()
            if not trans:
                words = self._learn_store.get_sentence_words(int(sel.item_id))
                glosses = [
                    f"{w.get('lemma')}: {w.get('meaning_pt') or w.get('meaning_en')}"
                    for w in words[:4]
                    if w.get('meaning_pt') or w.get('meaning_en')
                ]
                trans = ' · '.join(glosses) if glosses else '—'
            reading = str(data.get('reading_kana') or '')
            romaji = str(data.get('romaji') or '')
            answer_summary = f'{trans}\n{reading} ({romaji})'
        else:
            reading = str(data.get('reading') or data.get('reading_kana') or '')
            romaji = str(data.get('romaji') or '')
            meaning = str(data.get('meaning_pt') or data.get('meaning_en') or '—')
            answer_summary = f'{data.get("lemma", "")} ({reading} / {romaji}) = {meaning}'

        self.learn_feedback_title.set_label(
            tr('Correto!') if outcome == 'win' else tr('Vamos revisar em breve')
        )
        detail = GLib.markup_escape_text(f'{answer_summary}\n\n{feedback_line}')
        if (sel.item_type, sel.item_id) in self._learn_retry_pool:
            detail += (
                f'\n<i>{GLib.markup_escape_text(tr("Agendado para retentativa imediata nesta sessão!"))}</i>'
            )
        self.learn_feedback_detail.set_markup(detail)
        self.learn_next_button.grab_focus()

    def _open_feynman_panel(self: AnimeAppProtocol) -> None:
        sel = self._learn_current_selection
        if sel is None:
            return
        if self._learn_current_feynman_id is None:
            prompt = jp_feynman.create_feynman_prompt(
                target_item_type=sel.item_type,
                item=sel.data,
                store=self._learn_store(),
            )
            self._learn_current_feynman_id = prompt.task_id
            self.learn_feynman_prompt_label.set_label(prompt.prompt_text)
        self.learn_feynman_box.set_visible(not self.learn_feynman_box.get_visible())

    def _submit_feynman_explanation(
        self: AnimeAppProtocol,
        *,
        offline_only: bool,
    ) -> None:
        if self._learn_current_feynman_id is None:
            return
        buf = self.learn_feynman_textview.get_buffer()
        start_iter, end_iter = buf.get_bounds()
        user_txt = buf.get_text(start_iter, end_iter, False).strip()
        if not user_txt:
            self.learn_feynman_result_label.set_label(
                tr('Escreva sua explicação antes de enviar.')
            )
            self.learn_feynman_result_label.set_visible(True)
            return

        task_id = self._learn_current_feynman_id
        self.learn_feynman_submit_button.set_sensitive(False)
        self.learn_feynman_offline_button.set_sensitive(False)

        def worker() -> None:
            try:
                if offline_only:
                    store = self._learn_store()
                    store.submit_feynman_user_answer(task_id, user_txt)
                    ev = jp_feynman.evaluate_offline_now(task_id, store=store)
                else:
                    ev = jp_feynman.submit_answer(
                        task_id,
                        user_txt,
                        store=self._learn_store(),
                        prefer_gemini=True,
                        queue_for_mcp_if_no_api=True,
                    )
                msg = (
                    f'[{ev.evaluated_by.upper()}] Nota {ev.score}/50 — {ev.feedback}'
                    if ev.status == 'evaluated'
                    else ev.feedback
                )
            except Exception as exc:
                msg = str(exc)

            def apply_ui() -> bool:
                self.learn_feynman_submit_button.set_sensitive(True)
                self.learn_feynman_offline_button.set_sensitive(True)
                self.learn_feynman_result_label.set_label(msg)
                self.learn_feynman_result_label.set_visible(True)
                return False

            GLib.idle_add(apply_ui)

        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------------------------
    # History & Batch Mining Tab
    # ------------------------------------------------------------------

    def _sync_learn_history(self: AnimeAppProtocol) -> None:
        count = self._learn_store().backfill_from_history()
        self.learn_mining_status_label.set_label(
            tr(f'Histórico sincronizado ({count} registro(s) verificados).')
        )
        self._render_learn_history()

    def _render_learn_history(self: AnimeAppProtocol) -> None:
        _clear_listbox(self.learn_history_list)
        q = self.learn_hist_search_entry.get_text().strip().lower()
        unmined_only = bool(self.learn_hist_unmined_check.get_active())
        episodes = self._learn_store().list_archived_episodes(
            limit=200,
            unmined_only=unmined_only,
        )
        asr_caps = jp_transcriber.transcriber_capabilities()

        shown = 0
        for ep in episodes:
            title = str(ep.get('anime_title') or 'Anime')
            ep_num = ep.get('episode_number')
            ep_file = str(ep.get('episode_file') or '')
            if q and q not in title.lower() and q not in ep_file.lower():
                continue

            builder = load_ui('learn_row')
            row = builder.get_object('learn_row')
            title_lbl = builder.get_object('learn_row_title')
            sub_lbl = builder.get_object('learn_row_subtitle')
            pill_lbl = builder.get_object('learn_row_pill')
            mine_btn = builder.get_object('learn_row_action_btn')
            asr_btn = builder.get_object('learn_row_alt_btn')

            ep_tag = f' · Ep.{ep_num}' if ep_num else ''
            title_lbl.set_markup(
                f'<b>{GLib.markup_escape_text(title)}{GLib.markup_escape_text(ep_tag)}</b>'
            )
            status = str(ep.get('subtitle_status') or 'none')
            sent_cnt = int(ep.get('sentences_count') or ep.get('mined_count') or 0)
            sub_lbl.set_label(ep_file or status)

            pill_lbl.set_label(tr(f'{sent_cnt} frases · {status}'))
            pill_lbl.set_visible(True)

            mine_btn.set_label(tr('Minerar Frases'))
            mine_btn.set_visible(True)
            mine_btn.connect(
                'clicked', lambda _b, rec=ep: self._mine_episode_async(rec, use_asr=False)
            )

            if asr_caps.get('available'):
                asr_btn.set_label(tr('Whisper ASR'))
                asr_btn.set_visible(True)
                asr_btn.connect(
                    'clicked', lambda _b, rec=ep: self._mine_episode_async(rec, use_asr=True)
                )

            self.learn_history_list.append(row)
            shown += 1

        if shown == 0:
            self.learn_mining_status_label.set_label(
                tr('Nenhum episódio encontrado no arquivo histórico. Clique em Sincronizar Histórico.')
            )

    def _mine_episode_async(
        self: AnimeAppProtocol,
        ep_record: dict[str, Any],
        *,
        use_asr: bool = False,
        imported_cues: list[dict[str, Any]] | None = None,
    ) -> None:
        if self._learn_busy_mining:
            self.show_notice(tr('Já há uma mineração em andamento.'))
            return
        self._learn_busy_mining = True
        self.learn_mining_spinner.set_visible(True)
        self.learn_mining_spinner.set_spinning(True)

        def on_stage(msg: str) -> None:
            GLib.idle_add(self.learn_mining_status_label.set_label, tr(msg))

        def worker() -> None:
            try:
                res = jp_miner.mine_episode(
                    ep_record,
                    store=self._learn_store(),
                    imported_cues=imported_cues,
                    allow_online=not use_asr,
                    allow_transcribe=use_asr,
                    extract_clips=True,
                    on_stage=on_stage,
                )
                done_msg = tr(
                    f'Mineração concluída ({res.source_kind}): {res.sentences_saved} frases, '
                    f'{res.clips_extracted} clipes.'
                )
            except Exception as exc:
                done_msg = tr(f'Falha na mineração: {exc}')

            def finish() -> bool:
                self._learn_busy_mining = False
                self.learn_mining_spinner.set_spinning(False)
                self.learn_mining_spinner.set_visible(False)
                self.learn_mining_status_label.set_label(done_msg)
                self.refresh_learn_view()
                return False

            GLib.idle_add(finish)

        threading.Thread(target=worker, daemon=True).start()

    def _choose_import_sub_file(self: AnimeAppProtocol) -> None:
        dialog = Gtk.FileDialog(title=tr('Importar legendas japonesas (.srt, .ass, .vtt, .zip)'))
        filt = Gtk.FileFilter()
        filt.set_name(tr('Legendas (.srt, .ass, .ssa, .vtt, .zip)'))
        for pat in ('*.srt', '*.ass', '*.ssa', '*.vtt', '*.zip'):
            filt.add_pattern(pat)
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(filt)
        dialog.set_filters(filters)
        dialog.open(self.window, None, self._on_import_sub_chosen, False)

    def _choose_import_sub_folder(self: AnimeAppProtocol) -> None:
        dialog = Gtk.FileDialog(title=tr('Escolher pasta com legendas japonesas'))
        dialog.select_folder(self.window, None, self._on_import_sub_chosen, True)

    def _on_import_sub_chosen(
        self: AnimeAppProtocol,
        dialog: Gtk.FileDialog,
        result: Gio.AsyncResult,
        is_folder: bool,
    ) -> None:
        try:
            gfile = (
                dialog.select_folder_finish(result)
                if is_folder
                else dialog.open_finish(result)
            )
        except Exception:
            return
        if gfile is None or not gfile.get_path():
            return
        target = Path(gfile.get_path())
        self.learn_mining_spinner.set_visible(True)
        self.learn_mining_spinner.set_spinning(True)

        def worker() -> None:
            try:
                by_ep = jp_subtitles.import_local_subtitles(target)
                store = self._learn_store()
                archived = store.list_archived_episodes(limit=200)
                total_saved = 0
                for ep_num, cues in by_ep.items():
                    matched = None
                    if ep_num is not None:
                        for row in archived:
                            if row.get('episode_number') == ep_num:
                                matched = row
                                break
                    if matched is None:
                        matched = {
                            'archive_key': f'import:{target.stem}:ep:{ep_num or 0}',
                            'anilist_id': None,
                            'anime_title': target.stem,
                            'episode_number': ep_num,
                        }
                    res = jp_miner.mine_cues_into_store(
                        store=store,
                        ep_record=matched,
                        cues=cues,
                        source_kind='imported_batch',
                        extract_clips=False,
                    )
                    total_saved += res.sentences_saved
                msg = tr(
                    f'Importado de {target.name}: {len(by_ep)} arquivo(s), '
                    f'{total_saved} frase(s) adicionada(s).'
                )
            except Exception as exc:
                msg = tr(f'Falha ao importar legendas: {exc}')

            def finish() -> bool:
                self.learn_mining_spinner.set_spinning(False)
                self.learn_mining_spinner.set_visible(False)
                self.learn_mining_status_label.set_label(msg)
                self.refresh_learn_view()
                return False

            GLib.idle_add(finish)

        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------------------------
    # JaponesDex & Anki .tsv Export Tab
    # ------------------------------------------------------------------

    def _render_learn_dex(self: AnimeAppProtocol) -> None:
        engine = self._learn_engine()
        summary = engine.get_user_summary(daily_goal=settings.learning_daily_goal())

        if summary.at_risk_items:
            risk_lines = [
                f'• {r.label} ({r.recall_prob * 100:.0f}% retenção · {r.half_life_days:.1f}d)'
                for r in summary.at_risk_items[:4]
            ]
            self.learn_dex_at_risk_label.set_label('\n'.join(risk_lines))
        else:
            self.learn_dex_at_risk_label.set_label(tr('Nenhum item em risco ainda.'))

        if summary.confusion_pairs:
            conf_lines = [
                f'• {c.target_label} ↔ {c.confused_label} ({c.count}x)'
                for c in summary.confusion_pairs[:4]
            ]
            self.learn_dex_confusions_label.set_label('\n'.join(conf_lines))
        else:
            self.learn_dex_confusions_label.set_label(
                tr('Nenhuma confusão recorrente registrada.')
            )

        _clear_listbox(self.learn_dex_list)
        q = self.learn_dex_search_entry.get_text().strip()
        j_idx = int(self.learn_dex_jlpt_dropdown.get_selected())
        jlpt = _JLPT_OPTIONS[j_idx] if 0 <= j_idx < len(_JLPT_OPTIONS) else None

        store = self._learn_store()
        prog_map = store.get_progress_map()
        show_words = bool(self.learn_dex_words_btn.get_active())

        if show_words:
            items = store.list_words(jlpt_level=jlpt, search=q or None, limit=150)
            self.learn_dex_count_label.set_label(tr(f'Exibindo {len(items)} palavra(s)'))
            for w in items:
                wid = int(w['word_id'])
                p = prog_map.get(('word', wid))
                builder = load_ui('learn_row')
                row = builder.get_object('learn_row')
                title_lbl = builder.get_object('learn_row_title')
                sub_lbl = builder.get_object('learn_row_subtitle')
                pill_lbl = builder.get_object('learn_row_pill')
                drill_btn = builder.get_object('learn_row_action_btn')

                kana = str(w.get('reading') or w.get('reading_kana') or '')
                meaning = str(w.get('meaning_pt') or w.get('meaning_en') or '')
                title_lbl.set_markup(
                    f'<b>{GLib.markup_escape_text(str(w["lemma"]))}</b> '
                    f'<span alpha="70%">({GLib.markup_escape_text(kana)})</span>'
                )
                jlpt_txt = f'N{w["jlpt_level"]} · ' if w.get('jlpt_level') else ''
                sub_lbl.set_label(f'{jlpt_txt}{meaning or w.get("pos", "")}')
                mastery_pct = int(round((p.mastery_score if p else 0.0) * 100))
                pill_lbl.set_label(f'{mastery_pct}%')
                pill_lbl.set_visible(True)
                drill_btn.set_label(tr('Treinar'))
                drill_btn.set_visible(True)
                drill_btn.connect(
                    'clicked',
                    lambda _b, _id=wid: self._start_specific_item_drill('word', _id),
                )
                self.learn_dex_list.append(row)
        else:
            items = store.list_sentences(jlpt_level=jlpt, search=q or None, limit=150)
            self.learn_dex_count_label.set_label(tr(f'Exibindo {len(items)} frase(s)'))
            for s in items:
                sid = int(s['sentence_id'])
                p = prog_map.get(('sentence', sid))
                builder = load_ui('learn_row')
                row = builder.get_object('learn_row')
                row_thumb = builder.get_object('learn_row_thumb')
                title_lbl = builder.get_object('learn_row_title')
                sub_lbl = builder.get_object('learn_row_subtitle')
                pill_lbl = builder.get_object('learn_row_pill')
                audio_btn = builder.get_object('learn_row_audio_btn')
                drill_btn = builder.get_object('learn_row_action_btn')

                thumb = str(s.get('thumb_path') or '').strip()
                if row_thumb is not None and thumb and Path(thumb).is_file():
                    row_thumb.set_filename(thumb)
                    row_thumb.set_visible(True)

                furi = str(s.get('ja_furigana') or s.get('ja_text') or '')
                title_lbl.set_markup(jp_text.furigana_to_pango(furi))
                trans = str(s.get('translation_pt') or s.get('translation_en') or '')
                anime_info = str(s.get('anime_title') or 'Anime')
                ep_tag = f' Ep.{s["episode_number"]}' if s.get('episode_number') else ''
                sub_lbl.set_label(f'{trans} · {anime_info}{ep_tag}' if trans else f'{anime_info}{ep_tag}')
                mastery_pct = int(round((p.mastery_score if p else 0.0) * 100))
                pill_lbl.set_label(f'{mastery_pct}%')
                pill_lbl.set_visible(True)

                clip = str(s.get('audio_clip_path') or '').strip()
                if clip and Path(clip).is_file():
                    audio_btn.set_visible(True)
                    audio_btn.connect(
                        'clicked',
                        lambda _b, c=clip: jp_audio_player.default_player().play_clip(c),
                    )

                drill_btn.set_label(tr('Treinar'))
                drill_btn.set_visible(True)
                drill_btn.connect(
                    'clicked',
                    lambda _b, _id=sid: self._start_specific_item_drill('sentence', _id),
                )
                self.learn_dex_list.append(row)

    def _choose_export_tsv(self: AnimeAppProtocol) -> None:
        dialog = Gtk.FileDialog(title=tr('Exportar baralho para Anki (.tsv)'))
        dialog.set_initial_name('anime_nyaa_japones.tsv')
        dialog.save(self.window, None, self._on_export_tsv_chosen)

    def _on_export_tsv_chosen(
        self: AnimeAppProtocol,
        dialog: Gtk.FileDialog,
        result: Gio.AsyncResult,
    ) -> None:
        try:
            gfile = dialog.save_finish(result)
        except Exception:
            return
        if gfile is None or not gfile.get_path():
            return
        out_path = Path(gfile.get_path())
        sentences = self._learn_store().list_sentences(limit=5000)
        lines: list[str] = []
        for s in sentences:
            fields = [
                str(s.get('ja_text') or ''),
                str(s.get('ja_furigana') or ''),
                str(s.get('reading_kana') or ''),
                str(s.get('romaji') or ''),
                str(s.get('translation_pt') or s.get('translation_en') or ''),
                f'{s.get("anime_title") or ""} Ep.{s.get("episode_number") or ""}',
                f'JLPT-N{s["jlpt_level"]}' if s.get('jlpt_level') else '',
            ]
            lines.append('\t'.join(f.replace('\t', ' ').replace('\n', ' ') for f in fields))
        out_path.write_text('\n'.join(lines) + ('\n' if lines else ''), encoding='utf-8')
        self.show_notice(tr(f'Exportadas {len(lines)} frase(s) para {out_path.name}.'))

    # ------------------------------------------------------------------
    # Settings Dialog Integration
    # ------------------------------------------------------------------

    def bind_learn_settings(self: AnimeAppProtocol, builder: Any) -> None:
        enabled_sw = builder.get_object('learn_enabled_switch')
        auto_fetch_sw = builder.get_object('learn_auto_fetch_switch')
        auto_capture_sw = builder.get_object('learn_auto_capture_switch')
        daily_spin = builder.get_object('learn_daily_goal_spin')
        cache_spin = builder.get_object('learn_audio_cache_spin')
        clear_cache_btn = builder.get_object('learn_clear_cache_button')
        dict_asr_row = builder.get_object('learn_dict_asr_row')
        jmdict_btn = builder.get_object('learn_download_jmdict_button')
        gem_key_entry = builder.get_object('learn_gemini_key_entry')
        gem_model_entry = builder.get_object('learn_gemini_model_entry')

        if enabled_sw is not None:
            enabled_sw.set_active(settings.learning_enabled())

            def on_learning_toggled(sw: Gtk.Switch, *_args: Any) -> None:
                active = bool(sw.get_active())
                self.set_learning_enabled(active)
                settings_win = getattr(self, 'settings_window', None)
                if settings_win is not None and hasattr(settings_win, 'add_toast'):
                    from gi.repository import Adw

                    msg = (
                        tr('Módulo Aprender Japonês ativado! Acesse na barra lateral (Alt+5).')
                        if active
                        else tr('Módulo Aprender Japonês desativado.')
                    )
                    settings_win.add_toast(Adw.Toast.new(msg))

            enabled_sw.connect('notify::active', on_learning_toggled)
        if auto_fetch_sw is not None:
            auto_fetch_sw.set_active(settings.learning_auto_fetch_jp_subs())
            auto_fetch_sw.connect(
                'notify::active',
                lambda sw, *_: settings.set_learning_auto_fetch_jp_subs(bool(sw.get_active())),
            )
        if auto_capture_sw is not None:
            auto_capture_sw.set_active(settings.learning_auto_capture_mpv())
            auto_capture_sw.connect(
                'notify::active',
                lambda sw, *_: settings.set_learning_auto_capture_mpv(bool(sw.get_active())),
            )
        if daily_spin is not None:
            daily_spin.set_value(settings.learning_daily_goal())
            daily_spin.connect(
                'value-changed',
                lambda sp, *_: settings.set_learning_daily_goal(int(sp.get_value())),
            )
        if cache_spin is not None:
            cache_spin.set_value(settings.learning_audio_cache_limit_mb())
            cache_spin.connect(
                'value-changed',
                lambda sp, *_: settings.set_learning_audio_cache_limit_mb(int(sp.get_value())),
            )
        if clear_cache_btn is not None:
            def on_clear_cache(*_args: Any) -> None:
                media_dir = settings.learning_media_dir()
                if media_dir.exists():
                    shutil.rmtree(media_dir, ignore_errors=True)
                self.show_notice(tr('Cache de clipes de áudio limpo.'))

            clear_cache_btn.connect('clicked', on_clear_cache)

        if dict_asr_row is not None:
            has_jmdict = jp_dictionary.default_dictionary().has_optional_pack()
            asr = jp_transcriber.transcriber_capabilities()
            jmdict_txt = tr('JMdict instalado') if has_jmdict else tr('JMdict offline básico')
            asr_txt = (
                tr(f'Whisper disponível ({asr["backend"]})')
                if asr.get('available')
                else tr('Whisper local não detectado')
            )
            dict_asr_row.set_subtitle(f'{jmdict_txt} · {asr_txt}')

        if jmdict_btn is not None:
            def on_dl_jmdict(*_args: Any) -> None:
                jmdict_btn.set_sensitive(False)
                jmdict_btn.set_label(tr('Baixando…'))

                def on_stage(_pct: float, stage_msg: str) -> None:
                    if dict_asr_row is not None:
                        GLib.idle_add(dict_asr_row.set_subtitle, stage_msg)

                def worker() -> None:
                    try:
                        out_path = jp_dictionary.download_optional_jmdict_pack(
                            on_progress=on_stage
                        )
                        msg = tr(f'Pacote JMdict instalado em {out_path.name}.')
                    except Exception as exc:
                        msg = tr(f'Falha ao baixar JMdict: {exc}')

                    def done() -> bool:
                        jmdict_btn.set_sensitive(True)
                        jmdict_btn.set_label(tr('Baixar JMdict'))
                        if dict_asr_row is not None:
                            has_jmdict_now = jp_dictionary.default_dictionary().has_optional_pack()
                            asr_now = jp_transcriber.transcriber_capabilities()
                            jt = tr('JMdict instalado') if has_jmdict_now else tr('JMdict offline básico')
                            at = (
                                tr(f'Whisper disponível ({asr_now["backend"]})')
                                if asr_now.get('available')
                                else tr('Whisper local não detectado')
                            )
                            dict_asr_row.set_subtitle(f'{jt} · {at}')
                        self.show_notice(msg)
                        return False

                    GLib.idle_add(done)

                threading.Thread(target=worker, daemon=True).start()

            jmdict_btn.connect('clicked', on_dl_jmdict)

        creds = settings.learning_gemini_credentials()
        if gem_key_entry is not None:
            gem_key_entry.set_text(str(creds.get('api_key') or ''))
            gem_key_entry.connect(
                'changed',
                lambda e, *_: settings.set_learning_gemini_credentials(api_key=e.get_text()),
            )
        if gem_model_entry is not None:
            gem_model_entry.set_text(str(creds.get('model') or 'gemini-2.5-flash'))
            gem_model_entry.connect(
                'changed',
                lambda e, *_: settings.set_learning_gemini_credentials(model=e.get_text()),
            )
