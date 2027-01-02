"""Netflix-style inline episode hover preview overlay (native GTK 4, no mpv).

Holds a short dwell timer when the pointer rests on an episode row, then fades
in a floating preview card inside ``main_overlay``. Resolves the first 15
seconds of video in priority order:
1. Cached MP4 preview clip (``~/.cache/anime-nyaa/previews/``).
2. Local downloaded video (``downloads.json``).
3. Matching Archive.org HTTP stream from watch history.
4. Best single-episode Nyaa release streamed briefly via the app's existing
   torrent HTTP bridge (``torrent.acquire_torrent_stream_url``) and trimmed
   to 15 seconds muted with ``ffmpeg``.

The preview stays open while the pointer rests inside the card and closes
smoothly when the pointer moves outside it, on click, Escape, or after 15s.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

import gi

gi.require_version('Gdk', '4.0')
gi.require_version('Gtk', '4.0')
from gi.repository import Gio, GLib, Gtk, Pango  # noqa: E402

from ..services.sources import BatchItem, downloader, nyaa, torrent  # noqa: E402
from ..services.subtitles import media_probe  # noqa: E402
from ..storage import history  # noqa: E402
from .i18n import tr  # noqa: E402

if TYPE_CHECKING:
    from .contracts import AnimeAppProtocol

HOVER_DWELL_MS = 1100
DISMISS_GRACE_MS = 220
DISMISS_MOVE_PX = 10.0
MAX_PREVIEW_SECONDS = 60.0
INITIAL_BUFFER_SECONDS = 15.0
PREVIEW_WIDTH = 560
PREVIEW_HEIGHT = 315
_PREVIEW_OWNER = 'hover-preview'


def _preview_cache_dir() -> Path:
    return Path.home() / '.cache' / 'anime-nyaa' / 'previews'


def _episode_cache_path(anime: dict[str, Any] | None, episode_number: int) -> Path:
    anime_id = (anime or {}).get('id')
    if anime_id is not None:
        return _preview_cache_dir() / f'anime_{anime_id}_ep{episode_number:03d}_v2.mp4'
    title = str((anime or {}).get('display_title') or 'anime')
    digest = hashlib.sha1(f'{title}:{episode_number}'.encode('utf-8')).hexdigest()[:12]
    return _preview_cache_dir() / f'{digest}_v2.mp4'


def _find_local_episode_path(anime: dict[str, Any] | None, episode_number: int) -> Path | None:
    """Return a local downloaded video path matching *anime* and *episode_number*, if any."""
    if not anime or not episode_number:
        return None
    anime_id = anime.get('id')
    index = downloader.load_index()
    for entry in index.values():
        if not isinstance(entry, dict):
            continue
        entry_anime_id = entry.get('anime_id')
        if entry_anime_id is None:
            entry_anime_id = entry.get('anilist_id')
        if anime_id is not None and entry_anime_id != anime_id:
            continue
        if entry.get('episode_number') != episode_number:
            continue
        raw_path = entry.get('path')
        if raw_path:
            candidate = Path(str(raw_path))
            if candidate.is_file():
                return candidate
    return None


def _find_history_stream_url(anime: dict[str, Any] | None, episode_number: int) -> str | None:
    """Return a direct HTTP stream URL from history for the same anime and episode."""
    if not anime or not episode_number:
        return None
    anime_id = anime.get('id')
    for entry in history.load():
        if not isinstance(entry, dict):
            continue
        if anime_id is not None and entry.get('anilist_id') != anime_id:
            continue
        if entry.get('episode_number') != episode_number:
            continue
        stream_url = str(entry.get('stream_url') or '').strip()
        if stream_url.startswith(('http://', 'https://')) and '127.0.0.1' not in stream_url:
            return stream_url
    return None


def _pick_best_nyaa_release(
    anime: dict[str, Any] | None,
    episode_number: int,
    *,
    category: str = '1_2',
) -> dict[str, Any] | None:
    """Search Nyaa and return the highest-seeded trusted single-episode release."""
    if not anime or not episode_number:
        return None
    raw_titles = anime.get('title')
    titles: dict[str, Any] = raw_titles if isinstance(raw_titles, dict) else {}
    query_title = str(
        titles.get('romaji')
        or anime.get('display_title')
        or titles.get('english')
        or ''
    ).strip()
    if not query_title:
        return None

    queries = (
        f'{query_title} {episode_number:02d}',
        f'{query_title} - {episode_number:02d}',
    )
    items: list[BatchItem] = []
    for query in queries:
        try:
            results = nyaa.search(query, category=category, limit=20)
        except Exception:
            results = []
        if results:
            items = results
            break

    if not items and category != '1_0':
        try:
            items = nyaa.search(f'{query_title} {episode_number:02d}', category='1_0', limit=20)
        except Exception:
            items = []

    candidates: list[BatchItem] = []
    for item in items:
        magnet = item.magnet.strip()
        if not magnet.startswith('magnet:'):
            continue
        is_batch = nyaa.is_batch_title(item.title) if hasattr(nyaa, 'is_batch_title') else False
        if is_batch:
            continue
        candidates.append(item)

    if not candidates:
        return None

    def score_item(item: BatchItem) -> tuple[int, int]:
        trusted = 1 if nyaa.is_trusted_group(item.title) else 0
        try:
            seeders = int(item.seeders or 0)
        except (TypeError, ValueError):
            seeders = 0
        return (trusted, seeders)

    candidates.sort(key=score_item, reverse=True)
    return candidates[0].to_dict()


def _episode_initial_cache_path(anime: dict[str, Any] | None, episode_number: int) -> Path:
    full = _episode_cache_path(anime, episode_number)
    return full.with_name(f'{full.stem}_15s.mp4')


def _host_subprocess_env() -> dict[str, str]:
    """Return an environment free of PyInstaller library overrides for host tools."""
    env = os.environ.copy()
    bundle = getattr(sys, '_MEIPASS', None)
    if bundle:
        if 'LD_LIBRARY_PATH_ORIG' in env:
            env['LD_LIBRARY_PATH'] = env['LD_LIBRARY_PATH_ORIG']
        elif 'LD_LIBRARY_PATH' in env:
            parts = [
                part for part in env['LD_LIBRARY_PATH'].split(os.pathsep)
                if part and not part.startswith(str(bundle))
            ]
            if parts:
                env['LD_LIBRARY_PATH'] = os.pathsep.join(parts)
            else:
                env.pop('LD_LIBRARY_PATH', None)
    return env


def _extract_preview_clip(
    source: str | Path,
    destination: Path,
    *,
    duration: float = MAX_PREVIEW_SECONDS,
    timeout: int = 45,
) -> Path | None:
    """Create a short MP4 preview clip, preferring full system ffmpeg."""
    if destination.is_file() and destination.stat().st_size > 1024:
        return destination
    ffmpeg = media_probe.find_ffmpeg()
    if not ffmpeg:
        return Path(source) if isinstance(source, Path) else None
    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp = destination.with_suffix('.tmp.mp4')
    commands = (
        [
            ffmpeg,
            '-y',
            '-loglevel', 'error',
            '-i', str(source),
            '-t', str(int(duration)),
            '-vf', 'scale=640:-2',
            '-c:v', 'libx264',
            '-preset', 'ultrafast',
            '-crf', '28',
            '-c:a', 'aac',
            '-b:a', '96k',
            '-ac', '2',
            '-movflags', '+faststart',
            str(tmp),
        ],
        # Fallback for minimal bundled ffmpeg builds compiled without libx264/preset.
        [
            ffmpeg,
            '-y',
            '-loglevel', 'error',
            '-i', str(source),
            '-t', str(int(duration)),
            '-c', 'copy',
            '-movflags', '+faststart',
            str(tmp),
        ],
    )
    host_env = _host_subprocess_env()
    from ..services.playback.mpv_ipc import popen_no_window_kwargs

    no_window = popen_no_window_kwargs()
    for cmd in commands:
        try:
            result = subprocess.run(cmd, timeout=timeout, env=host_env, check=False, **no_window)
            if result.returncode == 0 and tmp.is_file() and tmp.stat().st_size > 1024:
                tmp.replace(destination)
                return destination
            tmp.unlink(missing_ok=True)
        except (OSError, subprocess.TimeoutExpired):
            tmp.unlink(missing_ok=True)
    return Path(source) if isinstance(source, Path) else None


class EpisodePreviewController:
    """Manages hover-triggered inline episode preview cards inside ``main_overlay``."""

    def __init__(self, app: AnimeAppProtocol) -> None:
        self.app = app
        self._overlay: Gtk.Overlay | None = None
        self._revealer: Gtk.Revealer | None = None
        self._card: Gtk.Box | None = None
        self._picture: Gtk.Picture | None = None
        self._video: Gtk.Video | None = None
        self._media_file: Gtk.MediaFile | None = None
        self._title_label: Gtk.Label | None = None
        self._episode_badge: Gtk.Label | None = None
        self._hint_label: Gtk.Label | None = None
        self._status_label: Gtk.Label | None = None
        self._dwell_source: int = 0
        self._cap_source: int = 0
        self._grace_source: int = 0
        self._open_request_id: int = 0
        self._active: bool = False
        self._can_dismiss_on_move: bool = False
        self._pointer_inside_card: bool = False
        self._anchor_xy: tuple[float, float] | None = None
        self._pending_payload: dict[str, Any] | None = None
        self._cancel_event: threading.Event | None = None

    def attach_overlay(self, overlay: Gtk.Overlay) -> None:
        """Build the floating preview card and attach it to the main window overlay."""
        self._overlay = overlay

        revealer = Gtk.Revealer()
        revealer.set_transition_type(Gtk.RevealerTransitionType.CROSSFADE)
        revealer.set_transition_duration(240)
        revealer.set_halign(Gtk.Align.CENTER)
        revealer.set_valign(Gtk.Align.CENTER)
        revealer.set_can_target(False)
        revealer.set_reveal_child(False)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.set_size_request(PREVIEW_WIDTH, PREVIEW_HEIGHT)
        card.set_overflow(Gtk.Overflow.HIDDEN)
        card.set_can_target(True)
        card.add_css_class('episode-preview-card')

        stage = Gtk.Overlay()
        stage.set_hexpand(True)
        stage.set_vexpand(True)
        stage.set_size_request(PREVIEW_WIDTH, PREVIEW_HEIGHT)

        picture = Gtk.Picture()
        picture.set_content_fit(Gtk.ContentFit.COVER)
        picture.set_can_shrink(True)
        picture.set_hexpand(True)
        picture.set_vexpand(True)
        picture.add_css_class('episode-preview-still')
        stage.set_child(picture)

        video = Gtk.Video()
        video.set_autoplay(True)
        video.set_loop(False)
        video.set_hexpand(True)
        video.set_vexpand(True)
        video.set_visible(False)
        video.set_can_target(False)
        video.add_css_class('episode-preview-video')
        stage.add_overlay(video)

        scrim = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        scrim.set_valign(Gtk.Align.END)
        scrim.set_halign(Gtk.Align.FILL)
        scrim.add_css_class('episode-preview-scrim')

        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        top_row.set_valign(Gtk.Align.CENTER)

        episode_badge = Gtk.Label()
        episode_badge.add_css_class('episode-preview-badge')
        top_row.append(episode_badge)

        status_label = Gtk.Label()
        status_label.add_css_class('episode-preview-status')
        status_label.set_visible(False)
        top_row.append(status_label)

        scrim.append(top_row)

        title_label = Gtk.Label()
        title_label.set_xalign(0.0)
        title_label.set_ellipsize(Pango.EllipsizeMode.END)
        title_label.set_max_width_chars(48)
        title_label.add_css_class('episode-preview-title')
        scrim.append(title_label)

        hint_label = Gtk.Label(label=tr('Prévia · Mova para fora para fechar'))
        hint_label.set_xalign(0.0)
        hint_label.add_css_class('episode-preview-hint')
        scrim.append(hint_label)

        stage.add_overlay(scrim)
        card.append(stage)
        revealer.set_child(card)
        overlay.add_overlay(revealer)

        # Keep preview open while pointer rests inside the card; close on leave.
        card_motion = Gtk.EventControllerMotion()
        card_motion.connect('enter', self._on_card_enter)
        card_motion.connect('leave', self._on_card_leave)
        card.add_controller(card_motion)

        window = getattr(self.app, 'window', None)
        if window is not None:
            motion = Gtk.EventControllerMotion()
            motion.connect('motion', self._on_window_motion)
            window.add_controller(motion)

            key = Gtk.EventControllerKey()
            key.connect('key-pressed', self._on_window_key)
            window.add_controller(key)

            click = Gtk.GestureClick()
            click.connect('pressed', lambda *_: self.dismiss())
            window.add_controller(click)

        self._pointer_inside_card = False
        self._active_row: Gtk.Widget | None = None
        self._pointer_inside_row = False
        self._pending_dismiss_source: int = 0
        self._revealer = revealer
        self._card = card
        self._picture = picture
        self._video = video
        self._title_label = title_label
        self._episode_badge = episode_badge
        self._hint_label = hint_label
        self._status_label = status_label

    def attach_row(
        self,
        row: Gtk.Widget,
        *,
        number: int,
        title: str,
        cover_picture: Gtk.Picture | None,
        anime: dict[str, Any] | None,
    ) -> None:
        """Attach hover dwell listeners to an episode row."""
        motion = Gtk.EventControllerMotion()

        def on_enter(_ctrl: Gtk.EventControllerMotion, x: float, y: float) -> None:
            if self._active and row is self._active_row:
                self._pointer_inside_row = True
                self._cancel_pending_dismiss()
                return
            self._schedule_preview(
                row=row,
                number=number,
                title=title,
                cover_picture=cover_picture,
                anime=anime,
                pointer_xy=(x, y),
            )

        def on_leave(_ctrl: Gtk.EventControllerMotion) -> None:
            self._cancel_dwell()
            if self._active and row is self._active_row:
                self._pointer_inside_row = False
                self._schedule_dismiss_check()

        motion.connect('enter', on_enter)
        motion.connect('leave', on_leave)
        row.add_controller(motion)

    def _cancel_dwell(self) -> None:
        if self._dwell_source:
            GLib.source_remove(self._dwell_source)
            self._dwell_source = 0
        self._pending_payload = None

    def _cancel_pending_dismiss(self) -> None:
        if self._pending_dismiss_source:
            GLib.source_remove(self._pending_dismiss_source)
            self._pending_dismiss_source = 0

    def _schedule_dismiss_check(self) -> None:
        self._cancel_pending_dismiss()

        def check() -> bool:
            self._pending_dismiss_source = 0
            if self._active and not self._pointer_inside_card and not self._pointer_inside_row:
                self.dismiss()
            return False

        self._pending_dismiss_source = GLib.timeout_add(160, check)

    def _cancel_timers(self) -> None:
        self._cancel_dwell()
        self._cancel_pending_dismiss()
        if self._cap_source:
            GLib.source_remove(self._cap_source)
            self._cap_source = 0
        if self._grace_source:
            GLib.source_remove(self._grace_source)
            self._grace_source = 0

    def _schedule_preview(
        self,
        *,
        row: Gtk.Widget,
        number: int,
        title: str,
        cover_picture: Gtk.Picture | None,
        anime: dict[str, Any] | None,
        pointer_xy: tuple[float, float],
    ) -> None:
        self._cancel_dwell()
        self._pending_payload = {
            'row': row,
            'number': number,
            'title': title,
            'cover_picture': cover_picture,
            'anime': anime,
            'pointer_xy': pointer_xy,
        }
        self._dwell_source = GLib.timeout_add(HOVER_DWELL_MS, self._show_pending_preview)

    def _show_pending_preview(self) -> bool:
        self._dwell_source = 0
        payload = self._pending_payload
        self._pending_payload = None
        revealer = self._revealer
        if not payload or revealer is None:
            return False

        stack = getattr(self.app, 'stack', None)
        if stack is not None and stack.get_visible_child_name() != 'anime':
            return False

        prev_cancel = self._cancel_event
        if prev_cancel is not None:
            prev_cancel.set()
        cancel_event = threading.Event()
        self._cancel_event = cancel_event

        self._open_request_id += 1
        request_id = self._open_request_id
        number = payload['number']
        title = payload['title']
        cover_picture = payload['cover_picture']
        anime = payload['anime']

        episode_badge = self._episode_badge
        if episode_badge is not None:
            episode_badge.set_text(f'EP {number:02d}')
        title_label = self._title_label
        if title_label is not None:
            title_label.set_text(title)
        hint_label = self._hint_label
        if hint_label is not None:
            hint_label.set_text(tr('Prévia · Mova para fora para fechar'))
        picture = self._picture
        if picture is not None:
            paintable = cover_picture.get_paintable() if cover_picture is not None else None
            picture.set_paintable(paintable)
            picture.set_visible(paintable is not None)
        video = self._video
        if video is not None:
            video.set_visible(False)
            video.set_media_stream(None)
        status_label = self._status_label
        if status_label is not None:
            status_label.set_text(tr('Buscando prévia…'))
            status_label.set_visible(True)

        self._active = True
        self._can_dismiss_on_move = False
        self._active_row = payload.get('row')
        self._pointer_inside_row = True
        self._pointer_inside_card = False
        self._anchor_xy = None
        revealer.set_can_target(True)
        revealer.set_reveal_child(True)

        card = self._card
        if card is not None:
            card.add_css_class('is-visible')

        self._grace_source = GLib.timeout_add(DISMISS_GRACE_MS, self._enable_move_dismiss)
        self._resolve_and_play_async(request_id, anime, number, cancel_event)
        return False

    def _enable_move_dismiss(self) -> bool:
        self._grace_source = 0
        self._can_dismiss_on_move = True
        return False

    def _auto_dismiss_after_cap(self) -> bool:
        self._cap_source = 0
        self.dismiss()
        return False

    def _set_status(self, request_id: int, text: str) -> bool:
        if request_id != self._open_request_id or not self._active:
            return False
        status_label = self._status_label
        if status_label is not None:
            status_label.set_text(text)
            status_label.set_visible(bool(text))
        return False

    def _resolve_and_play_async(
        self,
        request_id: int,
        anime: dict[str, Any] | None,
        episode_number: int,
        cancel_event: threading.Event,
    ) -> None:
        full_clip = _episode_cache_path(anime, episode_number)
        fast_clip = _episode_initial_cache_path(anime, episode_number)
        category_helper = getattr(self.app, '_selected_category_code', None)
        category = category_helper() if callable(category_helper) else '1_2'

        def extract_progressive(source: str | Path) -> bool:
            """Play first 15s as soon as buffered, then upgrade seamlessly to 60s."""
            if cancel_event.is_set():
                return False
            GLib.idle_add(self._set_status, request_id, tr('Preparando prévia…'))
            started = False
            if not (full_clip.is_file() and full_clip.stat().st_size > 1024):
                ready_15 = _extract_preview_clip(
                    source,
                    fast_clip,
                    duration=INITIAL_BUFFER_SECONDS,
                    timeout=35,
                )
                if ready_15 is not None and not cancel_event.is_set():
                    GLib.idle_add(self._start_inline_video, request_id, ready_15, False)
                    started = True

            if cancel_event.is_set():
                return started

            ready_60 = _extract_preview_clip(
                source,
                full_clip,
                duration=MAX_PREVIEW_SECONDS,
                timeout=90,
            )
            if ready_60 is not None and not cancel_event.is_set():
                if started:
                    GLib.idle_add(self._upgrade_to_full_video, request_id, ready_60)
                else:
                    GLib.idle_add(self._start_inline_video, request_id, ready_60, True)
                    started = True
            return started

        def worker() -> None:
            # 1. Instant cached full 60s preview clip.
            if full_clip.is_file() and full_clip.stat().st_size > 1024:
                GLib.idle_add(self._start_inline_video, request_id, full_clip, True)
                return

            if cancel_event.is_set():
                return

            # 2. Local downloaded episode file.
            local_path = _find_local_episode_path(anime, episode_number)
            if local_path is not None:
                extract_progressive(local_path)
                return

            # 3. Direct Archive.org HTTP stream URL from history.
            http_url = _find_history_stream_url(anime, episode_number)
            if http_url:
                if extract_progressive(http_url):
                    return

            if cancel_event.is_set():
                return

            # 4. Best single-episode Nyaa release via the app's HTTP torrent bridge.
            GLib.idle_add(self._set_status, request_id, tr('Buscando prévia…'))
            release = _pick_best_nyaa_release(anime, episode_number, category=category)
            if not release or cancel_event.is_set():
                GLib.idle_add(self._set_status, request_id, '')
                return

            magnet = str(release.get('magnet') or '').strip()
            if not magnet:
                GLib.idle_add(self._set_status, request_id, '')
                return

            started = False
            try:
                GLib.idle_add(self._set_status, request_id, tr('Conectando aos peers…'))
                stream_url = torrent.acquire_torrent_stream_url(
                    magnet,
                    owner=_PREVIEW_OWNER,
                    timeout=35,
                    cancel_event=cancel_event,
                )
                if not stream_url or cancel_event.is_set():
                    GLib.idle_add(self._set_status, request_id, '')
                    return
                started = extract_progressive(stream_url)
            except Exception:
                started = False
            finally:
                try:
                    torrent.release_torrent_stream(magnet, owner=_PREVIEW_OWNER)
                except Exception:
                    pass

            if not started:
                GLib.idle_add(self._set_status, request_id, '')

        threading.Thread(target=worker, daemon=True).start()

    def _start_inline_video(
        self,
        request_id: int,
        clip_path: Path | None,
        is_full: bool = True,
    ) -> bool:
        if request_id != self._open_request_id or not self._active or clip_path is None:
            return False
        video = self._video
        if video is None:
            return False
        status_label = self._status_label
        try:
            gfile = Gio.File.new_for_path(str(clip_path))
            media = Gtk.MediaFile.new_for_file(gfile)
            media.set_muted(False)
            media.set_volume(0.8)
            media.set_loop(False)
            self._media_file = media
            video.set_media_stream(media)
            video.set_visible(True)
            media.play()
            if status_label is not None:
                label = tr('Prévia · 1 min') if is_full else tr('Prévia · carregando 1 min…')
                status_label.set_text(label)
                status_label.set_visible(True)
            if self._cap_source:
                GLib.source_remove(self._cap_source)
            self._cap_source = GLib.timeout_add(
                int(MAX_PREVIEW_SECONDS * 1000) + 500,
                self._auto_dismiss_after_cap,
            )
        except Exception:
            if status_label is not None:
                status_label.set_visible(False)
        return False

    def _upgrade_to_full_video(self, request_id: int, clip_path: Path) -> bool:
        """Seamlessly swap the running 15s clip for the full 60s clip at the same timestamp."""
        video = self._video
        if request_id != self._open_request_id or not self._active or video is None:
            return False
        current_ts = 0
        media_file = self._media_file
        if media_file is not None:
            try:
                current_ts = max(0, int(media_file.get_timestamp()))
                media_file.pause()
            except Exception:
                current_ts = 0
        try:
            gfile = Gio.File.new_for_path(str(clip_path))
            media = Gtk.MediaFile.new_for_file(gfile)
            media.set_muted(False)
            media.set_volume(0.8)
            media.set_loop(False)
            self._media_file = media
            video.set_media_stream(media)
            video.set_visible(True)
            if current_ts > 0:
                try:
                    media.seek(current_ts)
                except Exception:
                    pass
            media.play()
            status_label = self._status_label
            if status_label is not None:
                status_label.set_text(tr('Prévia · 1 min'))
                status_label.set_visible(True)
        except Exception:
            pass
        return False

    def _on_card_enter(self, *_args) -> None:
        self._pointer_inside_card = True
        self._cancel_pending_dismiss()

    def _on_card_leave(self, *_args) -> None:
        self._pointer_inside_card = False
        if self._active and self._can_dismiss_on_move:
            self._schedule_dismiss_check()

    def _on_window_motion(
        self, _ctrl: Gtk.EventControllerMotion, x: float, y: float
    ) -> None:
        return

    def _on_window_key(self, *_args) -> bool:
        if self._active:
            self.dismiss()
        return False

    def dismiss(self) -> None:
        """Cancel any active fetch, stop inline playback, and fade out immediately."""
        self._cancel_timers()
        cancel_event = self._cancel_event
        if cancel_event is not None:
            cancel_event.set()
            self._cancel_event = None
        if not self._active:
            return
        self._active = False
        self._can_dismiss_on_move = False
        self._pointer_inside_card = False
        self._pointer_inside_row = False
        self._active_row = None
        self._anchor_xy = None
        self._open_request_id += 1

        media_file = self._media_file
        if media_file is not None:
            try:
                media_file.pause()
                media_file.clear()
            except Exception:
                pass
            self._media_file = None

        video = self._video
        if video is not None:
            video.set_media_stream(None)
            video.set_visible(False)

        card = self._card
        if card is not None:
            card.remove_css_class('is-visible')

        revealer = self._revealer
        if revealer is not None:
            revealer.set_can_target(False)
            revealer.set_reveal_child(False)
