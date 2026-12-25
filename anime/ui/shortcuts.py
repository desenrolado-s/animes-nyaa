"""Keyboard shortcuts, focus navigation, and the searchable shortcuts dialog."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable

import gi

gi.require_version('Adw', '1')
gi.require_version('Gdk', '4.0')
gi.require_version('Gio', '2.0')
gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gdk, Gio, Gtk

from ..storage import settings
from .i18n import tr

if TYPE_CHECKING:
    from .contracts import AnimeAppProtocol


_SHORTCUT_GROUPS: tuple[tuple[str, tuple[tuple[str, tuple[str, ...]], ...]], ...] = (
    (
        'Navegação global',
        (
            ('Focar busca global (AniList)', ('Ctrl', 'K')),
            ('Focar busca ou filtro da tela atual', ('Ctrl', 'F')),
            ('Busca rápida (fora de campos de texto)', ('/',)),
            ('Ir para Catálogo', ('Alt', '1')),
            ('Ir para Populares', ('Alt', '2')),
            ('Ir para Minha lista', ('Alt', '3')),
            ('Ir para Histórico', ('Alt', '4')),
            ('Ir para Aprender Japonês (quando ativo)', ('Alt', '5')),
            ('Alternar barra lateral', ('F9',)),
            ('Alternar barra lateral (alternativo)', ('Ctrl', 'B')),
            ('Voltar nível anterior', ('Esc',)),
            ('Voltar nível anterior (alternativo)', ('Alt', '←')),
            ('Atualizar tela atual', ('F5',)),
            ('Carregar mais no Catálogo', ('M',)),
            ('Carregar mais no Catálogo (alternativo)', ('Ctrl', 'Shift', 'M')),
            ('Abrir Configurações', ('Ctrl', ',')),
            ('Abrir guia de atalhos', ('F1',)),
            ('Sair do aplicativo', ('Ctrl', 'Q')),
        ),
    ),
    (
        'Página do anime e resultados',
        (
            ('Alternar entre abas ou seções laterais', ('Alt', '↑ / ↓')),
            ('Aba Episódios', ('Ctrl', '1')),
            ('Aba Batches', ('Ctrl', '2')),
            ('Adicionar ou remover da Minha lista', ('Ctrl', 'D')),
            ('Vincular ou editar no MyAnimeList', ('Ctrl', 'M')),
            ('Alternar padrão extra de busca', ('Ctrl', 'E')),
            ('Abrir busca no Nyaa no navegador', ('Ctrl', 'O')),
        ),
    ),
    (
        'Ações no item focado (fora de campos de texto)',
        (
            ('Navegar para baixo / cima na lista', ('J / K',)),
            ('Abrir ou reproduzir item focado', ('Enter',)),
            ('Alternar episódio como assistido', ('W',)),
            ('Abrir menu de contexto do episódio', ('Shift', 'F10')),
            ('Abrir Opções do episódio', ('O',)),
            ('Baixar episódio ou release', ('D',)),
            ('Favoritar ou desfavoritar batch', ('F',)),
            ('Remover da Minha lista ou do Histórico', ('Delete',)),
        ),
    ),
    (
        'Janelas modais e Opções do episódio',
        (
            ('Fechar janela modal', ('Esc',)),
            ('Fechar janela modal (alternativo)', ('Ctrl', 'W')),
            ('Alternar abas em Opções do episódio', ('Alt', '↑ / ↓')),
            ('Ir para aba 1, 2 ou 3 em Opções do episódio', ('Ctrl', '1–3')),
            ('Assistir episódio / salvar no MyAnimeList', ('Ctrl', 'Enter')),
            ('Salvar legenda .srt ou alterações do MyAnimeList', ('Ctrl', 'S')),
            ('Baixar episódio offline em Opções do episódio', ('Ctrl', 'Shift', 'D')),
        ),
    ),
)

_IGNORED_MODIFIERS = (
    Gdk.ModifierType.CONTROL_MASK
    | Gdk.ModifierType.ALT_MASK
    | Gdk.ModifierType.SUPER_MASK
)


def _is_text_input_widget(widget: Gtk.Widget | None) -> bool:
    """Return True when keyboard focus is currently inside an editable text widget."""
    if widget is None:
        return False
    if isinstance(widget, (Gtk.Text, Gtk.TextView, Gtk.Editable)):
        return True
    return (
        widget.get_ancestor(Gtk.Editable) is not None
        or widget.get_ancestor(Gtk.TextView) is not None
    )


def _keycap_box(keys: tuple[str, ...]) -> Gtk.Box:
    """Build keycap badge pills matching desktop shortcut presentation."""
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4, valign=Gtk.Align.CENTER)
    box.add_css_class('shortcut-keycap-group')
    for idx, key in enumerate(keys):
        if idx > 0:
            plus = Gtk.Label(label='+')
            plus.add_css_class('dim-label')
            box.append(plus)
        pill = Gtk.Label(label=key)
        pill.add_css_class('shortcut-keycap')
        box.append(pill)
    return box


def cycle_view_stack_tab(stack: Adw.ViewStack, delta: int) -> bool:
    """Cycle the visible child of an Adw.ViewStack forward (+1) or backward (-1)."""
    pages = stack.get_pages()
    names: list[str] = []
    for index in range(pages.get_n_items()):
        page = pages.get_item(index)
        name = page.get_name() if page is not None else None
        if name:
            names.append(name)
    if len(names) < 2:
        return False
    current = stack.get_visible_child_name()
    try:
        pos = names.index(current)
    except ValueError:
        pos = 0
    stack.set_visible_child_name(names[(pos + delta) % len(names)])
    return True


class ShortcutsUI:
    if TYPE_CHECKING:
        shortcuts_window: Adw.PreferencesWindow | None

    def setup_shortcuts(self: AnimeAppProtocol) -> None:
        """Register application/window GActions, accelerators, and key controllers."""
        app_actions: tuple[tuple[str, Callable[..., Any], tuple[str, ...]], ...] = (
            ('quit', lambda *_a: self.quit(), ('<Control>q',)),
            ('settings', lambda *_a: self.show_settings(), ('<Control>comma',)),
            (
                'shortcuts',
                lambda *_a: self.show_shortcuts_window(),
                ('F1', '<Control>question', '<Control><Shift>slash'),
            ),
        )
        for name, callback, accels in app_actions:
            action = Gio.SimpleAction.new(name, None)
            action.connect('activate', callback)
            self.add_action(action)
            self.set_accels_for_action(f'app.{name}', list(accels))

        win_actions: tuple[tuple[str, Callable[..., Any], tuple[str, ...]], ...] = (
            ('focus-global-search', lambda *_a: self.focus_global_search(), ('<Control>k', '<Control>l')),
            ('focus-page-search', lambda *_a: self.focus_page_search(), ('<Control>f',)),
            ('nav-catalog', lambda *_a: self.show_catalog(), ('<Alt>1',)),
            ('nav-popular', lambda *_a: self.show_popular(), ('<Alt>2',)),
            ('nav-my-list', lambda *_a: self.show_my_list(), ('<Alt>3',)),
            ('nav-history', lambda *_a: self.show_history(), ('<Alt>4',)),
            ('nav-learn', lambda *_a: self.show_learn(), ('<Alt>5',)),
            ('toggle-sidebar', lambda *_a: self.toggle_sidebar_via_shortcut(), ('F9', '<Control>b')),
            ('go-back', lambda *_a: self.navigate_back(), ('<Alt>Left',)),
            ('refresh', lambda *_a: self.refresh_current_view(), ('F5', '<Control>r')),
            ('load-more', lambda *_a: self._shortcut_load_more(), ('<Control><Shift>m',)),
            ('tab-episodes', lambda *_a: self._select_anime_tab('episodes'), ('<Control>1',)),
            ('tab-batches', lambda *_a: self._select_anime_tab('batches'), ('<Control>2',)),
            ('prev-tab', lambda *_a: self.cycle_active_tab(-1), ('<Alt>Up', '<Alt>KP_Up')),
            ('next-tab', lambda *_a: self.cycle_active_tab(1), ('<Alt>Down', '<Alt>KP_Down')),
            ('toggle-my-list', lambda *_a: self._shortcut_toggle_my_list(), ('<Control>d',)),
            ('mal-action', lambda *_a: self._shortcut_mal_action(), ('<Control>m',)),
            ('toggle-extra-pattern', lambda *_a: self._shortcut_toggle_extra_pattern(), ('<Control>e',)),
            ('open-nyaa', lambda *_a: self._shortcut_open_nyaa(), ('<Control>o',)),
        )
        for name, callback, accels in win_actions:
            action = Gio.SimpleAction.new(name, None)
            action.connect('activate', callback)
            self.window.add_action(action)
            self.set_accels_for_action(f'win.{name}', list(accels))

        self.install_main_window_key_controller()

    def install_main_window_key_controller(self: AnimeAppProtocol) -> None:
        controller = Gtk.EventControllerKey()
        controller.set_propagation_phase(Gtk.PropagationPhase.BUBBLE)
        controller.connect('key-pressed', self._on_main_window_key_pressed)
        self.window.add_controller(controller)

    def install_modal_shortcuts(
        self: AnimeAppProtocol,
        modal_window: Gtk.Window,
        *,
        on_close: Callable[[], None] | None = None,
        on_primary: Callable[[], None] | None = None,
        on_save: Callable[[], None] | None = None,
        extra_handler: Callable[[int, Gdk.ModifierType], bool] | None = None,
    ) -> None:
        """Attach Escape/Ctrl+W close and optional save/primary shortcuts to a modal window."""
        controller = Gtk.EventControllerKey()
        controller.set_propagation_phase(Gtk.PropagationPhase.BUBBLE)

        def on_key(_ctrl: Gtk.EventControllerKey, keyval: int, _keycode: int, state: Gdk.ModifierType) -> bool:
            mods = state & Gtk.accelerator_get_default_mod_mask()
            lower = Gdk.keyval_to_lower(keyval)
            ctrl = bool(mods & Gdk.ModifierType.CONTROL_MASK)
            alt = bool(mods & Gdk.ModifierType.ALT_MASK)

            if keyval == Gdk.KEY_Escape and not mods:
                if on_close is not None:
                    on_close()
                else:
                    modal_window.close()
                return True
            if ctrl and not alt and lower == Gdk.KEY_w:
                if on_close is not None:
                    on_close()
                else:
                    modal_window.close()
                return True
            if on_primary is not None and ctrl and not alt and keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
                on_primary()
                return True
            if on_save is not None and ctrl and not alt and lower == Gdk.KEY_s:
                on_save()
                return True
            if extra_handler is not None:
                return bool(extra_handler(keyval, mods))
            return False

        controller.connect('key-pressed', on_key)
        modal_window.add_controller(controller)
        modal_window._modal_shortcut_controller = controller  # type: ignore[attr-defined]

    def _on_main_window_key_pressed(
        self: AnimeAppProtocol,
        _controller: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        state: Gdk.ModifierType,
    ) -> bool:
        mods = state & Gtk.accelerator_get_default_mod_mask()
        return self.handle_main_window_key(keyval, mods)

    def handle_main_window_key(
        self: AnimeAppProtocol,
        keyval: int,
        mods: Gdk.ModifierType | None = None,
    ) -> bool:
        """Process focus-aware keyboard shortcuts for the main window."""
        if mods is None:
            mods = Gdk.ModifierType(0)
        focus = self.window.get_focus()
        in_text = _is_text_input_widget(focus)

        if in_text:
            if keyval == Gdk.KEY_Escape and not mods:
                search_entry = focus if isinstance(focus, Gtk.SearchEntry) else focus.get_ancestor(Gtk.SearchEntry)
                if search_entry is not None and search_entry.get_text():
                    search_entry.set_text('')
                self._focus_primary_content()
                return True
            return False

        if keyval in (Gdk.KEY_Escape, Gdk.KEY_BackSpace) and not mods:
            return self.navigate_back()

        if keyval == Gdk.KEY_F10 and (mods & Gdk.ModifierType.SHIFT_MASK) and not (mods & _IGNORED_MODIFIERS):
            return self._open_focused_episode_context_menu(focus)

        if keyval == Gdk.KEY_Menu and not (mods & _IGNORED_MODIFIERS):
            return self._open_focused_episode_context_menu(focus)

        if mods & _IGNORED_MODIFIERS:
            return False

        if keyval in (Gdk.KEY_slash, Gdk.KEY_KP_Divide):
            self.focus_page_search()
            return True

        if keyval == Gdk.KEY_question:
            self.show_shortcuts_window()
            return True

        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            return self._activate_focused_row(focus)

        if keyval == Gdk.KEY_Delete:
            return self._delete_focused_row(focus)

        lower = Gdk.keyval_to_lower(keyval)
        if lower == Gdk.KEY_j:
            return self._move_active_item_focus(1)
        if lower == Gdk.KEY_k:
            return self._move_active_item_focus(-1)
        if lower == Gdk.KEY_w:
            return self._toggle_focused_episode_watched(focus)
        if lower == Gdk.KEY_o:
            return self._open_focused_row_options(focus)
        if lower == Gdk.KEY_d:
            return self._download_focused_row(focus)
        if lower == Gdk.KEY_f:
            return self._favorite_focused_batch(focus)
        if lower == Gdk.KEY_m and self.stack.get_visible_child_name() == 'catalog':
            self.load_more()
            return True
        return False

    def toggle_sidebar_via_shortcut(self: AnimeAppProtocol) -> None:
        self.sidebar_toggle.set_active(not self.sidebar_toggle.get_active())

    def focus_global_search(self: AnimeAppProtocol) -> None:
        self.query.grab_focus()
        self.query.select_region(0, -1)

    def focus_page_search(self: AnimeAppProtocol) -> None:
        page = self.stack.get_visible_child_name()
        target: Gtk.Widget = self.query
        if page == 'my-list' and hasattr(self, 'my_list_search') and self.my_list_search.get_visible():
            target = self.my_list_search
        elif page == 'learn' and hasattr(self, 'learn_stack'):
            sub = self.learn_stack.get_visible_child_name()
            if sub == 'history' and hasattr(self, 'learn_hist_search_entry'):
                target = self.learn_hist_search_entry
            elif sub == 'dex' and hasattr(self, 'learn_dex_search_entry'):
                target = self.learn_dex_search_entry
        elif page == 'anime':
            tab = self.anime_tabs.get_visible_child_name()
            if tab == 'episodes':
                subpage = self.episode_tab_stack.get_visible_child_name()
                target = self.release_query if subpage == 'results' else self.episode_search
            elif tab == 'batches':
                batch_sub = self.batch_view.get_visible_child_name()
                if batch_sub == 'episodes':
                    target = self.batch_episode_search
                elif batch_sub == 'catalog':
                    target = self.batch_search_query
        target.grab_focus()
        if isinstance(target, Gtk.Editable):
            target.select_region(0, -1)

    def _select_anime_tab(self: AnimeAppProtocol, tab_name: str) -> None:
        if self.stack.get_visible_child_name() != 'anime':
            return
        if tab_name == 'episodes':
            self.anime_tabs.set_visible_child_name('episodes')
        elif tab_name == 'batches':
            self.anime_tabs.set_visible_child_name('batches')

    def cycle_active_tab(self: AnimeAppProtocol, delta: int) -> None:
        """Cycle anime ViewStack tabs, or sidebar top-level sections outside the anime page."""
        page = self.stack.get_visible_child_name()
        if page == 'anime':
            cycle_view_stack_tab(self.anime_tabs, delta)
            return
        sections_list = [
            ('catalog', self.show_catalog),
            ('popular', self.show_popular),
            ('my-list', self.show_my_list),
            ('history', self.show_history),
        ]
        if settings.learning_enabled():
            sections_list.append(('learn', self.show_learn))
        sections = tuple(sections_list)
        names = [name for name, _fn in sections]
        try:
            pos = names.index(page)
        except ValueError:
            pos = 0
        _next_name, show_fn = sections[(pos + delta) % len(sections)]
        show_fn()

    def navigate_back(self: AnimeAppProtocol) -> bool:
        """Navigate one level back within the anime page or return to origin section."""
        if self.stack.get_visible_child_name() != 'anime':
            return False
        tab = self.anime_tabs.get_visible_child_name()
        if tab == 'episodes' and self.episode_tab_stack.get_visible_child_name() == 'results':
            self.show_anime()
            self._focus_primary_content()
            return True
        if tab == 'batches':
            batch_sub = self.batch_view.get_visible_child_name()
            if batch_sub == 'loading':
                self.cancel_batch_episode_load()
                return True
            if batch_sub == 'episodes':
                self.batch_view.set_visible_child_name('catalog')
                self._focus_primary_content()
                return True
        self.navigate_back_from_anime()
        return True

    def refresh_current_view(self: AnimeAppProtocol) -> None:
        page = self.stack.get_visible_child_name()
        if page == 'catalog':
            self.load_catalog(reset=True)
        elif page == 'popular':
            self.refresh_popular(force=True)
        elif page == 'my-list':
            self.refresh_my_list()
        elif page == 'history':
            self.refresh_history_page()
        elif page == 'learn':
            self.refresh_learn_view()
        elif page == 'anime':
            tab = self.anime_tabs.get_visible_child_name()
            if tab == 'episodes' and self.episode_tab_stack.get_visible_child_name() == 'results':
                self.search_edited_releases()
            elif tab == 'batches':
                batch_sub = self.batch_view.get_visible_child_name()
                if batch_sub == 'episodes' and getattr(self, 'selected_batch', None):
                    self.load_batch_episodes(self.selected_batch)
                elif batch_sub == 'catalog':
                    self.search_batches(edited=bool(self.batch_search_query.get_text().strip()))

    def _shortcut_load_more(self: AnimeAppProtocol) -> None:
        if self.stack.get_visible_child_name() == 'catalog':
            self.load_more()

    def _shortcut_toggle_my_list(self: AnimeAppProtocol) -> None:
        if self.stack.get_visible_child_name() == 'anime' and self.current_anime:
            self.toggle_current_anime_in_list()

    def _shortcut_mal_action(self: AnimeAppProtocol) -> None:
        if self.stack.get_visible_child_name() != 'anime' or not self.current_anime:
            return
        if self.mal_edit_button.get_sensitive():
            self.open_mal_editor()
        else:
            self.toggle_mal_tracking()

    def _shortcut_toggle_extra_pattern(self: AnimeAppProtocol) -> None:
        if self.stack.get_visible_child_name() != 'anime':
            return
        tab = self.anime_tabs.get_visible_child_name()
        if tab == 'episodes' and self.episode_tab_stack.get_visible_child_name() == 'results':
            self.toggle_extra_pattern()
        elif tab == 'batches' and self.batch_view.get_visible_child_name() == 'catalog':
            self.toggle_batch_pattern()
            if self.batch_search_extra.get_visible():
                self.batch_search_extra.grab_focus()

    def _shortcut_open_nyaa(self: AnimeAppProtocol) -> None:
        if (
            self.stack.get_visible_child_name() == 'anime'
            and self.anime_tabs.get_visible_child_name() == 'episodes'
            and self.episode_tab_stack.get_visible_child_name() == 'results'
        ):
            self.open_page()

    def _active_container(self: AnimeAppProtocol) -> Gtk.ListBox | Gtk.FlowBox | None:
        page = self.stack.get_visible_child_name()
        if page == 'catalog':
            return self.catalog_grid
        if page == 'my-list':
            return self.active_my_list_container() if hasattr(self, 'active_my_list_container') else self.my_list_rows
        if page == 'history':
            return self.history_list
        if page == 'anime':
            tab = self.anime_tabs.get_visible_child_name()
            if tab == 'episodes':
                if self.episode_tab_stack.get_visible_child_name() == 'results':
                    return self.release_list
                return self.episode_list
            if tab == 'batches':
                batch_sub = self.batch_view.get_visible_child_name()
                if batch_sub == 'episodes':
                    return self.batch_episode_list
                if batch_sub == 'catalog':
                    return self.batch_list
        return None

    @staticmethod
    def _focus_flowbox_child(child: Gtk.Widget | None) -> bool:
        if child is None:
            return False
        inner = child.get_child() if isinstance(child, Gtk.FlowBoxChild) else child
        target = getattr(inner, '_focus_target', None) or inner or child
        return bool(target.grab_focus())

    def _focus_primary_content(self: AnimeAppProtocol) -> None:
        container = self._active_container()
        focused = False
        if container is not None:
            first = container.get_first_child()
            if isinstance(container, Gtk.FlowBox) and first is not None:
                focused = self._focus_flowbox_child(first)
            elif isinstance(container, Gtk.ListBox):
                first_row = container.get_row_at_index(0)
                if first_row is not None:
                    focused = bool(first_row.grab_focus())
            if not focused:
                focused = bool(container.grab_focus())
        if not focused or _is_text_input_widget(self.window.get_focus()):
            self.window.set_focus(None)

    @staticmethod
    def _focused_row_in(widget: Gtk.Widget | None, container: Gtk.ListBox) -> Gtk.ListBoxRow | None:
        if widget is None:
            return None
        row = widget if isinstance(widget, Gtk.ListBoxRow) else widget.get_ancestor(Gtk.ListBoxRow)
        if row is not None and row.get_parent() is container:
            return row
        return None

    def _move_active_item_focus(self: AnimeAppProtocol, delta: int) -> bool:
        container = self._active_container()
        if container is None:
            return False
        focus = self.window.get_focus()
        if isinstance(container, Gtk.FlowBox):
            current = focus if isinstance(focus, Gtk.FlowBoxChild) else (focus.get_ancestor(Gtk.FlowBoxChild) if focus else None)
            if current is None or current.get_parent() is not container:
                target = container.get_child_at_index(0)
            else:
                target = container.get_child_at_index(max(0, current.get_index() + delta))
            return self._focus_flowbox_child(target)

        current_row = self._focused_row_in(focus, container)
        if current_row is None:
            target_row = container.get_row_at_index(0)
        else:
            target_row = container.get_row_at_index(max(0, current_row.get_index() + delta))
        if target_row is None:
            return False
        target_row.grab_focus()
        return True

    def _activate_focused_row(self: AnimeAppProtocol, focus: Gtk.Widget | None) -> bool:
        # Let dedicated buttons activate natively when directly focused.
        if isinstance(focus, Gtk.Button):
            return False
        container = self._active_container()
        if not isinstance(container, Gtk.ListBox):
            return False
        row = self._focused_row_in(focus, container)
        if row is None:
            return False
        if row.get_activatable():
            return False
        idx = row.get_index()
        if container is self.release_list and 0 <= idx < len(self.results):
            self.play_item(self.results[idx])
            return True
        if container is self.batch_list and 0 <= idx < len(self.batch_results):
            self.load_batch_episodes(self.batch_results[idx])
            return True
        if container is self.my_list_rows:
            media = getattr(row, '_library_media', None)
            if media is not None:
                self.open_anime(media, origin='my-list')
                return True
        if container is self.history_list:
            item = getattr(row, '_history_item', None)
            if item is not None:
                self.play_history_item(item)
                return True
        return False

    def _toggle_focused_episode_watched(self: AnimeAppProtocol, focus: Gtk.Widget | None) -> bool:
        container = self._active_container()
        if container not in (self.episode_list, self.batch_episode_list):
            return False
        row = self._focused_row_in(focus, container)
        if row is None:
            return False
        ctx = getattr(row, '_episode_ctx', None)
        if ctx is None:
            return False
        number, _above_fn, _file = ctx
        self._toggle_episode_watched(number)
        return True

    def _open_focused_episode_context_menu(self: AnimeAppProtocol, focus: Gtk.Widget | None) -> bool:
        container = self._active_container()
        if container not in (self.episode_list, self.batch_episode_list):
            return False
        row = self._focused_row_in(focus, container)
        if row is None:
            return False
        return self._show_episode_context_menu_at_row(row)

    def _open_focused_row_options(self: AnimeAppProtocol, focus: Gtk.Widget | None) -> bool:
        container = self._active_container()
        if container is self.release_list:
            row = self._focused_row_in(focus, self.release_list)
            if row is not None and 0 <= row.get_index() < len(self.results):
                self.open_episode_options(self.results[row.get_index()])
                return True
        elif container is self.batch_episode_list:
            row = self._focused_row_in(focus, self.batch_episode_list)
            file = getattr(row, '_batch_file', None) if row is not None else None
            if file is not None:
                self.open_batch_episode_options(file)
                return True
        return False

    def _download_focused_row(self: AnimeAppProtocol, focus: Gtk.Widget | None) -> bool:
        container = self._active_container()
        if container is self.release_list:
            row = self._focused_row_in(focus, self.release_list)
            if row is not None and 0 <= row.get_index() < len(self.results):
                self.trigger_row_download(self.results[row.get_index()])
                return True
        elif container is self.batch_episode_list:
            row = self._focused_row_in(focus, self.batch_episode_list)
            file = getattr(row, '_batch_file', None) if row is not None else None
            if file is not None:
                self.trigger_batch_episode_download(file)
                return True
        return False

    def _favorite_focused_batch(self: AnimeAppProtocol, focus: Gtk.Widget | None) -> bool:
        if self._active_container() is not self.batch_list:
            return False
        row = self._focused_row_in(focus, self.batch_list)
        if row is not None and 0 <= row.get_index() < len(self.batch_results):
            self.toggle_batch_favorite(self.batch_results[row.get_index()])
            return True
        return False

    def _delete_focused_row(self: AnimeAppProtocol, focus: Gtk.Widget | None) -> bool:
        container = self._active_container()
        if hasattr(self, 'my_list_grid') and container is self.my_list_grid and focus is not None:
            child = focus if isinstance(focus, Gtk.FlowBoxChild) else focus.get_ancestor(Gtk.FlowBoxChild)
            if child is not None and child.get_parent() is self.my_list_grid:
                inner = child.get_child()
                media = getattr(inner, '_library_media', None) if inner is not None else None
                if media is not None:
                    next_idx = max(0, child.get_index())
                    self.remove_from_my_list(media)
                    target = self.my_list_grid.get_child_at_index(next_idx) or self.my_list_grid.get_child_at_index(next_idx - 1)
                    self._focus_flowbox_child(target)
                    return True
        elif container is self.my_list_rows:
            row = self._focused_row_in(focus, self.my_list_rows)
            media = getattr(row, '_library_media', None) if row is not None else None
            if media is not None:
                next_idx = max(0, row.get_index())
                self.remove_from_my_list(media)
                target = self.my_list_rows.get_row_at_index(next_idx) or self.my_list_rows.get_row_at_index(next_idx - 1)
                if target is not None:
                    target.grab_focus()
                return True
        elif container is self.history_list:
            row = self._focused_row_in(focus, self.history_list)
            item = getattr(row, '_history_item', None) if row is not None else None
            if item is not None:
                next_idx = max(0, row.get_index())
                self.remove_history_item(item)
                target = self.history_list.get_row_at_index(next_idx) or self.history_list.get_row_at_index(next_idx - 1)
                if target is not None:
                    target.grab_focus()
                return True
        return False

    def show_shortcuts_window(self: AnimeAppProtocol) -> None:
        """Open a searchable Keyboard Shortcuts reference window."""
        existing = getattr(self, 'shortcuts_window', None)
        if existing is not None and existing.get_visible():
            existing.present()
            return

        win = Adw.PreferencesWindow(
            title=tr('Atalhos de teclado'),
            modal=True,
            default_width=640,
            default_height=680,
            search_enabled=True,
        )
        win.set_transient_for(self.window)

        page = Adw.PreferencesPage(
            title=tr('Atalhos'),
            icon_name='input-keyboard-symbolic',
        )
        for group_title, entries in _SHORTCUT_GROUPS:
            group = Adw.PreferencesGroup(title=tr(group_title))
            for description, keys in entries:
                translated_keys = tuple(tr(k) if k in ('Enter', 'Esc', 'Delete') else k for k in keys)
                row = Adw.ActionRow(title=tr(description), use_markup=False)
                row.add_suffix(_keycap_box(translated_keys))
                group.add(row)
            page.add(group)

        win.add(page)
        self.install_modal_shortcuts(win)

        def on_close(*_args) -> bool:
            if getattr(self, 'shortcuts_window', None) is win:
                self.shortcuts_window = None
            return False

        win.connect('close-request', on_close)
        self.shortcuts_window = win
        win.present()
