"""Popular tab UI displaying side-by-side MyAnimeList rankings via Jikan."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any

import gi

gi.require_version('Gdk', '4.0')
gi.require_version('Gtk', '4.0')
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

from ..services.mal import myanimelist  # noqa: E402
from ..services.metadata import popular  # noqa: E402
from ..storage import settings  # noqa: E402
from .common import IMAGE_POOL  # noqa: E402
from .i18n import tr  # noqa: E402
from .loader import bind_widgets, load_ui  # noqa: E402

if TYPE_CHECKING:
    from .contracts import AnimeAppProtocol

# Keep icon names referenced by popular_page.blp visible to icon bundling scripts.
_POPULAR_SYMBOLIC_ICONS = (
    'view-refresh-symbolic',
    'starred-symbolic',
    'emblem-favorite-symbolic',
    'network-error-symbolic',
    'image-x-generic-symbolic',
)

_MAL_STATUS_META = {
    'watching': ('Assistindo', 'mal-status-watching'),
    'completed': ('Concluído', 'mal-status-completed'),
    'on_hold': ('Em espera', 'mal-status-on-hold'),
    'dropped': ('Abandonado', 'mal-status-dropped'),
    'plan_to_watch': ('Planejo assistir', 'mal-status-plan'),
}


def _apply_mal_status_badge(label: Gtk.Label, status_info: dict[str, Any] | None) -> None:
    """Update a row's MAL status pill label from a user list status dict."""
    for _, css_class in _MAL_STATUS_META.values():
        label.remove_css_class(css_class)

    raw_status = str((status_info or {}).get('status') or '').strip().lower()
    meta = _MAL_STATUS_META.get(raw_status)
    if not meta:
        label.set_visible(False)
        return

    text_pt, css_class = meta
    label.set_text(tr(text_pt))
    label.add_css_class(css_class)

    tooltip_parts = [tr(text_pt)]
    user_score = (status_info or {}).get('score')
    if isinstance(user_score, int) and user_score > 0:
        tooltip_parts.append(f'{user_score}/10')
    watched = (status_info or {}).get('num_episodes_watched')
    if (
        isinstance(watched, int)
        and watched > 0
        and raw_status in ('watching', 'on_hold', 'dropped')
    ):
        tooltip_parts.append(f'{watched} eps.')
    label.set_tooltip_text(' · '.join(tooltip_parts))
    label.set_visible(True)


_FORMAT_LABELS = {
    'TV': 'TV',
    'TV_SHORT': 'TV Short',
    'MOVIE': 'Movie',
    'SPECIAL': 'Special',
    'OVA': 'OVA',
    'ONA': 'ONA',
    'MUSIC': 'Music',
}


def _format_members(count: int | None) -> str:
    """Format a member count compactly for ranking badges."""
    if not count or count <= 0:
        return ''
    if count >= 1_000_000:
        value = count / 1_000_000
        return f'{value:.1f}M'.replace('.0M', 'M')
    if count >= 1_000:
        value = count / 1_000
        return f'{value:.0f}K'
    return str(count)


def _format_media_type(raw_format: Any) -> str:
    """Format a normalized media format string for display."""
    key = str(raw_format or '').strip().upper()
    if not key:
        return ''
    return _FORMAT_LABELS.get(key, key.replace('_', ' ').title())


def _format_metadata(media: dict[str, Any]) -> str:
    """Build a concise metadata line (format, year, episode count)."""
    parts: list[str] = []
    media_type = _format_media_type(media.get('format') or media.get('media_type'))
    if media_type:
        parts.append(media_type)
    year = media.get('seasonYear') or media.get('year')
    if year:
        parts.append(str(year))
    episodes = media.get('episodes')
    if isinstance(episodes, int) and episodes > 0:
        parts.append(tr('1 ep.') if episodes == 1 else tr(f'{episodes} eps.'))
    return ' · '.join(parts)


class PopularMixin:
    """Side-by-side MAL Top 100+ highest-rated and most-popular rankings page."""

    if TYPE_CHECKING:
        popular_subtitle_badge: Gtk.Label
        popular_spinner: Gtk.Spinner
        popular_status_label: Gtk.Label
        popular_refresh_button: Gtk.Button
        popular_columns_box: Gtk.Box
        popular_rated_count: Gtk.Label
        popular_rated_progress: Gtk.ProgressBar
        popular_rated_stack: Gtk.Stack
        popular_rated_scrolled: Gtk.ScrolledWindow
        popular_rated_list: Gtk.ListBox
        popular_rated_error_status: Any
        popular_rated_retry_button: Gtk.Button
        popular_popular_count: Gtk.Label
        popular_popular_progress: Gtk.ProgressBar
        popular_popular_stack: Gtk.Stack
        popular_popular_scrolled: Gtk.ScrolledWindow
        popular_popular_list: Gtk.ListBox
        popular_popular_error_status: Any
        popular_popular_retry_button: Gtk.Button

    def build_popular_page(self: AnimeAppProtocol) -> Gtk.Widget:
        """Instantiate and bind the Populares page Blueprint template."""
        builder = load_ui('popular_page')
        bind_widgets(
            self,
            builder,
            'popular_subtitle_badge',
            'popular_spinner',
            'popular_status_label',
            'popular_refresh_button',
            'popular_columns_box',
            'popular_rated_count',
            'popular_rated_progress',
            'popular_rated_stack',
            'popular_rated_scrolled',
            'popular_rated_list',
            'popular_rated_error_status',
            'popular_rated_retry_button',
            'popular_popular_count',
            'popular_popular_progress',
            'popular_popular_stack',
            'popular_popular_scrolled',
            'popular_popular_list',
            'popular_popular_error_status',
            'popular_popular_retry_button',
        )

        self._popular_request_id = 0
        self._popular_loaded_once = False
        self._popular_loading_columns: set[str] = set()
        self._popular_rendered_counts: dict[str, int] = {
            popular.RANKING_TOP: 0,
            popular.RANKING_POPULAR: 0,
        }
        self._popular_items: dict[str, list[dict[str, Any]]] = {
            popular.RANKING_TOP: [],
            popular.RANKING_POPULAR: [],
        }

        self.popular_refresh_button.connect('clicked', lambda *_: self.refresh_popular(force=True))
        self.popular_rated_retry_button.connect(
            'clicked',
            lambda *_: self._load_popular_column(popular.RANKING_TOP, force=True),
        )
        self.popular_popular_retry_button.connect(
            'clicked',
            lambda *_: self._load_popular_column(popular.RANKING_POPULAR, force=True),
        )
        self.popular_rated_list.connect('row-activated', self._on_popular_row_activated)
        self.popular_popular_list.connect('row-activated', self._on_popular_row_activated)

        self._install_smooth_scroll(self.popular_rated_scrolled)
        self._install_smooth_scroll(self.popular_popular_scrolled)
        rated_vadj = self.popular_rated_scrolled.get_vadjustment()
        if rated_vadj is not None:
            rated_vadj.connect(
                'value-changed',
                lambda adj: self._on_popular_scroll_changed(popular.RANKING_TOP, adj),
            )
        pop_vadj = self.popular_popular_scrolled.get_vadjustment()
        if pop_vadj is not None:
            pop_vadj.connect(
                'value-changed',
                lambda adj: self._on_popular_scroll_changed(popular.RANKING_POPULAR, adj),
            )
        self.set_pointer_cursor(
            self.popular_refresh_button,
            self.popular_rated_retry_button,
            self.popular_popular_retry_button,
        )

        return builder.get_object('popular_page')

    def show_popular(self: AnimeAppProtocol) -> None:
        """Switch to the Populares page and load rankings lazily on first visit."""
        self.stack.set_visible_child_name('popular')
        if not getattr(self, '_popular_loaded_once', False) and not getattr(
            self, '_popular_loading_columns', set()
        ):
            self.refresh_popular(force=False)

    def refresh_popular(self: AnimeAppProtocol, force: bool = True) -> None:
        """Fetch both MAL rankings and connected account list statuses in parallel."""
        self._popular_request_id = getattr(self, '_popular_request_id', 0) + 1
        self._popular_loaded_once = True
        self._load_popular_mal_statuses()
        self._load_popular_column(popular.RANKING_TOP, force=force)
        self._load_popular_column(popular.RANKING_POPULAR, force=force)

    def _load_popular_mal_statuses(self: AnimeAppProtocol) -> None:
        """Fetch the connected MyAnimeList user's anime statuses silently in background."""
        creds = settings.mal_credentials()
        if not creds.get('refresh_token'):
            self._popular_mal_statuses = {}
            self._apply_all_popular_mal_statuses()
            return

        request_id = getattr(self, '_popular_request_id', 0)

        def worker() -> None:
            try:
                statuses = myanimelist.get_user_anime_statuses()
            except Exception:
                return
            GLib.idle_add(self._on_popular_mal_statuses_loaded, request_id, statuses)

        threading.Thread(target=worker, daemon=True).start()

    def _on_popular_mal_statuses_loaded(
        self: AnimeAppProtocol, request_id: int, statuses: dict[int, dict[str, Any]]
    ) -> bool:
        if request_id != getattr(self, '_popular_request_id', 0):
            return False
        self._popular_mal_statuses = statuses or {}
        self._apply_all_popular_mal_statuses()
        return False

    def _apply_all_popular_mal_statuses(self: AnimeAppProtocol) -> None:
        statuses = getattr(self, '_popular_mal_statuses', {})
        registry = getattr(self, '_popular_status_labels', {})
        for mal_id, labels in list(registry.items()):
            alive: list[Gtk.Label] = []
            info = statuses.get(mal_id)
            for label in labels:
                if label.get_parent() is not None:
                    _apply_mal_status_badge(label, info)
                    alive.append(label)
            if alive:
                registry[mal_id] = alive
            else:
                registry.pop(mal_id, None)

    def _popular_column_widgets(
        self: AnimeAppProtocol, ranking: str
    ) -> tuple[Gtk.ListBox, Gtk.Stack, Gtk.Label, Gtk.ProgressBar]:
        if ranking == popular.RANKING_TOP:
            return (
                self.popular_rated_list,
                self.popular_rated_stack,
                self.popular_rated_count,
                self.popular_rated_progress,
            )
        return (
            self.popular_popular_list,
            self.popular_popular_stack,
            self.popular_popular_count,
            self.popular_popular_progress,
        )

    def _sync_popular_header_status(self: AnimeAppProtocol) -> None:
        loading = getattr(self, '_popular_loading_columns', set())
        is_busy = bool(loading)
        self.popular_spinner.set_visible(is_busy)
        if is_busy:
            self.popular_spinner.start()
            self.popular_status_label.set_text(tr('Atualizando rankings…'))
            self.popular_status_label.set_visible(True)
        else:
            self.popular_spinner.stop()
            top_count = len(getattr(self, '_popular_items', {}).get(popular.RANKING_TOP, []))
            pop_count = len(getattr(self, '_popular_items', {}).get(popular.RANKING_POPULAR, []))
            if top_count or pop_count:
                self.popular_status_label.set_text(
                    tr(f'{top_count} notas · {pop_count} populares')
                )
                self.popular_status_label.set_visible(True)
            else:
                self.popular_status_label.set_visible(False)

    def _load_popular_column(
        self: AnimeAppProtocol, ranking: str, *, force: bool = False
    ) -> None:
        request_id = getattr(self, '_popular_request_id', 0)
        listbox, stack, count_label, progress = self._popular_column_widgets(ranking)

        loading_set = getattr(self, '_popular_loading_columns', set())
        loading_set.add(ranking)
        self._popular_loading_columns = loading_set

        self.clear_list(listbox)
        self._popular_rendered_counts[ranking] = 0
        self._popular_items[ranking] = []
        count_label.set_visible(False)
        progress.set_fraction(0.0)
        progress.set_visible(True)
        stack.set_visible_child_name('loading')
        self._sync_popular_header_status()

        def on_page(items: list[dict[str, Any]], page_num: int, has_more: bool) -> None:
            snapshot = list(items)
            GLib.idle_add(
                self._apply_popular_page,
                ranking,
                request_id,
                snapshot,
                page_num,
                has_more,
            )

        def worker() -> None:
            try:
                if ranking == popular.RANKING_TOP:
                    items = popular.fetch_top_rated(force_refresh=force, on_page=on_page)
                else:
                    items = popular.fetch_most_popular(force_refresh=force, on_page=on_page)
                error = None
            except Exception as exc:
                items = []
                error = exc
            GLib.idle_add(
                self._finish_popular_column,
                ranking,
                request_id,
                items,
                error,
            )

        threading.Thread(target=worker, daemon=True).start()

    def _on_popular_scroll_changed(
        self: AnimeAppProtocol, ranking: str, adj: Gtk.Adjustment
    ) -> None:
        items = self._popular_items.get(ranking, [])
        rendered = self._popular_rendered_counts.get(ranking, 0)
        if rendered >= len(items):
            return
        if adj.get_value() + adj.get_page_size() >= adj.get_upper() - 240.0:
            self._append_popular_batch(ranking)

    def _append_popular_batch(self: AnimeAppProtocol, ranking: str, batch_size: int = 20) -> None:
        listbox, _stack, _count_label, _progress = self._popular_column_widgets(ranking)
        items = self._popular_items.get(ranking, [])
        start = self._popular_rendered_counts.get(ranking, 0)
        end = min(start + batch_size, len(items))
        if start >= end:
            return
        for idx in range(start, end):
            row = self._build_popular_row(items[idx], idx + 1, ranking)
            listbox.append(row)
        self._popular_rendered_counts[ranking] = end

    def _apply_popular_page(
        self: AnimeAppProtocol,
        ranking: str,
        request_id: int,
        items: list[dict[str, Any]],
        page_num: int,
        has_more: bool,
    ) -> bool:
        if request_id != getattr(self, '_popular_request_id', -1):
            return False

        _listbox, stack, count_label, progress = self._popular_column_widgets(ranking)
        self._popular_items[ranking] = items
        if self._popular_rendered_counts.get(ranking, 0) < 20:
            self._append_popular_batch(ranking, batch_size=20)

        if items:
            stack.set_visible_child_name('list')
            count_label.set_text(str(len(items)))
            count_label.set_visible(True)

        fraction = min(1.0, len(items) / max(1, popular.DEFAULT_MIN_ITEMS))
        progress.set_fraction(fraction if has_more else 1.0)
        progress.set_visible(has_more)
        self._sync_popular_header_status()
        return False

    def _finish_popular_column(
        self: AnimeAppProtocol,
        ranking: str,
        request_id: int,
        items: list[dict[str, Any]],
        error: Exception | None,
    ) -> bool:
        if request_id != getattr(self, '_popular_request_id', -1):
            return False

        loading_set = getattr(self, '_popular_loading_columns', set())
        loading_set.discard(ranking)

        listbox, stack, count_label, progress = self._popular_column_widgets(ranking)
        progress.set_visible(False)

        if error is not None and not items:
            error_status = (
                self.popular_rated_error_status
                if ranking == popular.RANKING_TOP
                else self.popular_popular_error_status
            )
            error_status.set_description(tr(f'Falha ao consultar MyAnimeList: {error}'))
            stack.set_visible_child_name('error')
            count_label.set_visible(False)
            self._sync_popular_header_status()
            return False

        if items and not self._popular_rendered_counts.get(ranking, 0):
            self._apply_popular_page(ranking, request_id, items, 1, False)

        if not items:
            stack.set_visible_child_name('error')
            count_label.set_visible(False)
        else:
            stack.set_visible_child_name('list')
            count_label.set_text(str(len(items)))
            count_label.set_visible(True)

        self._sync_popular_header_status()
        return False

    def _on_popular_row_activated(
        self: AnimeAppProtocol, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow
    ) -> None:
        media = getattr(row, '_popular_media', None)
        if media is not None:
            self.open_anime(media, origin='popular')

    def _build_popular_row(
        self: AnimeAppProtocol,
        media: dict[str, Any],
        position: int,
        ranking: str,
    ) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.set_activatable(True)
        row.add_css_class('popular-row')
        row._popular_media = media  # type: ignore[attr-defined]

        container = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        container.add_css_class('popular-row-box')
        row.set_child(container)

        # Rank badge (#1, #2, ...)
        rank_num = media.get('rank') if ranking == popular.RANKING_TOP else media.get('popularity')
        display_rank = rank_num if isinstance(rank_num, int) and rank_num > 0 else position
        rank_label = Gtk.Label(label=f'#{display_rank}')
        rank_label.set_valign(Gtk.Align.CENTER)
        rank_label.set_xalign(0.5)
        rank_label.add_css_class('numeric')
        rank_label.add_css_class('popular-rank-badge')
        if display_rank == 1:
            rank_label.add_css_class('rank-gold')
        elif display_rank == 2:
            rank_label.add_css_class('rank-silver')
        elif display_rank == 3:
            rank_label.add_css_class('rank-bronze')
        container.append(rank_label)

        # Poster thumbnail with placeholder image.
        poster_overlay = Gtk.Overlay()
        poster_overlay.set_size_request(48, 68)
        poster_overlay.set_valign(Gtk.Align.CENTER)
        poster_overlay.set_overflow(Gtk.Overflow.HIDDEN)
        poster_overlay.add_css_class('popular-poster-frame')

        placeholder_icon = Gtk.Image.new_from_icon_name('image-x-generic-symbolic')
        placeholder_icon.add_css_class('dimmed')
        poster_overlay.set_child(placeholder_icon)

        cover_picture = Gtk.Picture()
        cover_picture.set_size_request(48, 68)
        cover_picture.set_content_fit(Gtk.ContentFit.COVER)
        cover_picture.set_can_shrink(True)
        cover_picture.set_visible(False)
        poster_overlay.add_overlay(cover_picture)
        container.append(poster_overlay)

        # Text column: title + metadata line.
        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        text_box.set_hexpand(True)
        text_box.set_valign(Gtk.Align.CENTER)

        title = str(
            media.get('display_title')
            or (media.get('title') or {}).get('english')
            or (media.get('title') or {}).get('romaji')
            or tr('Anime sem título')
        )
        title_label = Gtk.Label(label=title)
        title_label.set_xalign(0.0)
        title_label.set_wrap(True)
        title_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        title_label.set_lines(2)
        title_label.set_ellipsize(Pango.EllipsizeMode.END)
        title_label.add_css_class('popular-row-title')
        text_box.append(title_label)

        meta_text = _format_metadata(media)
        if meta_text:
            meta_label = Gtk.Label(label=meta_text)
            meta_label.set_xalign(0.0)
            meta_label.set_single_line_mode(True)
            meta_label.set_ellipsize(Pango.EllipsizeMode.END)
            meta_label.add_css_class('caption')
            meta_label.add_css_class('dimmed')
            text_box.append(meta_label)

        # Connected MyAnimeList user status pill (hidden if not connected or not in list).
        status_label = Gtk.Label()
        status_label.set_xalign(0.0)
        status_label.set_halign(Gtk.Align.START)
        status_label.add_css_class('popular-mal-status')
        status_label.set_visible(False)
        mal_id_key = media.get('mal_id') or media.get('idMal')
        if isinstance(mal_id_key, int) and mal_id_key > 0:
            registry = getattr(self, '_popular_status_labels', None)
            if registry is None:
                registry = {}
                self._popular_status_labels = registry
            registry.setdefault(mal_id_key, []).append(status_label)
            _apply_mal_status_badge(
                status_label,
                getattr(self, '_popular_mal_statuses', {}).get(mal_id_key),
            )
        text_box.append(status_label)

        container.append(text_box)

        # Metric badges on the right side.
        badges_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        badges_box.set_valign(Gtk.Align.CENTER)
        badges_box.set_halign(Gtk.Align.END)

        raw_score = media.get('score')
        score_text = (
            f'★ {raw_score:.2f}'
            if isinstance(raw_score, (int, float)) and raw_score > 0
            else ''
        )
        members_compact = _format_members(media.get('members'))

        if ranking == popular.RANKING_POPULAR:
            if members_compact:
                members_pill = Gtk.Label(label=tr(f'{members_compact} membros'))
                members_pill.set_halign(Gtk.Align.END)
                members_pill.add_css_class('caption')
                members_pill.add_css_class('numeric')
                members_pill.add_css_class('popular-members-pill')
                badges_box.append(members_pill)
            if score_text:
                score_pill = Gtk.Label(label=score_text)
                score_pill.set_halign(Gtk.Align.END)
                score_pill.add_css_class('caption')
                score_pill.add_css_class('numeric')
                score_pill.add_css_class('popular-score-pill')
                badges_box.append(score_pill)
        else:
            if score_text:
                score_pill = Gtk.Label(label=score_text)
                score_pill.set_halign(Gtk.Align.END)
                score_pill.add_css_class('caption')
                score_pill.add_css_class('numeric')
                score_pill.add_css_class('popular-score-pill')
                badges_box.append(score_pill)
            if members_compact:
                members_label = Gtk.Label(label=tr(f'{members_compact} membros'))
                members_label.set_halign(Gtk.Align.END)
                members_label.add_css_class('caption')
                members_label.add_css_class('numeric')
                members_label.add_css_class('dimmed')
                badges_box.append(members_label)

        container.append(badges_box)
        row.set_tooltip_text(title)
        self.set_pointer_cursor(row)

        # Load poster thumbnail asynchronously using a MAL-namespaced cache key.
        cover_url = media.get('image_url') or (media.get('coverImage') or {}).get('medium') or (
            media.get('coverImage') or {}
        ).get('large')
        mal_id = media.get('mal_id') or media.get('idMal') or media.get('id')
        if cover_url and mal_id is not None:
            future = IMAGE_POOL.submit(self.cached_cover, f'mal-{mal_id}', cover_url)
            future.add_done_callback(
                lambda result, img=cover_picture: GLib.idle_add(
                    self._set_popular_cover, img, result
                )
            )

        return row

    @staticmethod
    def _set_popular_cover(picture: Gtk.Picture, future) -> bool:
        """Apply a downloaded poster texture if the row is still attached."""
        if not picture.get_parent():
            return False
        try:
            texture = Gdk.Texture.new_from_filename(str(future.result()))
            picture.set_paintable(texture)
            picture.set_visible(True)
        except Exception:
            pass
        return False
