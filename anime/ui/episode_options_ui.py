"""Concurrent episode downloader manager and Episode Options dialog entry point."""
from __future__ import annotations

from collections.abc import Mapping
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

import gi

gi.require_version('Adw', '1')
gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Gtk

from ..services.sources import BatchItem, downloader, item_get, torrent
from .episode_options_dialog import (
    EpisodeOptionsDialog,
    _format_chapter_subtitle,
    _format_subtitle_track_subtitle,
    _format_subtitle_track_title,
)
from .i18n import tr

if TYPE_CHECKING:
    from .contracts import AnimeAppProtocol


class EpisodeOptionsUI:
    if TYPE_CHECKING:
        download_revealer: Gtk.Revealer
        download_title_label: Gtk.Label
        download_status_label: Gtk.Label
        download_cancel_button: Gtk.Button

    # Concurrent download manager
    def _download_manager_lock(self: AnimeAppProtocol) -> threading.RLock:
        lock = getattr(self, '_downloads_lock', None)
        if lock is None:
            lock = threading.RLock()
            self._downloads_lock = lock
        return lock

    @staticmethod
    def _resolve_anime_title(
        anime_obj: Any,
        item_obj: BatchItem | Mapping[str, Any] | None,
    ) -> str:
        candidates = [
            (anime_obj or {}).get('display_title') if isinstance(anime_obj, dict) else None,
            (anime_obj or {}).get('title') if isinstance(anime_obj, dict) else None,
            item_get(item_obj, 'display_title'),
            item_get(item_obj, 'anime_title'),
            item_get(item_obj, 'title'),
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
        item: BatchItem | Mapping[str, Any],
        *,
        file_index: int | None = None,
        file_name: str | None = None,
        stream_url: str | None = None,
    ) -> str:
        direct_url = stream_url or item_get(item, 'stream_url')
        magnet = item_get(item, 'magnet')
        return downloader.episode_download_hash(
            magnet=magnet,
            file_index=file_index,
            file_name=file_name,
            stream_url=direct_url,
        )

    def find_downloaded_episode(
        self: AnimeAppProtocol,
        item: BatchItem | Mapping[str, Any],
        *,
        file_index: int | None = None,
        file_name: str | None = None,
        stream_url: str | None = None,
    ) -> Path | None:
        direct_url = stream_url or item_get(item, 'stream_url')
        magnet = item_get(item, 'magnet')
        return downloader.find_existing_download(
            magnet=magnet,
            file_index=file_index,
            file_name=file_name,
            stream_url=direct_url,
        )

    def find_custom_subtitle_file(
        self: AnimeAppProtocol,
        item: BatchItem | Mapping[str, Any],
        *,
        file_index: int | None = None,
        file_name: str | None = None,
        stream_url: str | None = None,
    ) -> Path | None:
        direct_url = stream_url or item_get(item, 'stream_url')
        magnet = item_get(item, 'magnet')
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
        item: BatchItem | Mapping[str, Any],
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
                    file_index=item_get(file, 'index'),
                    file_name=item_get(file, 'name'),
                    stream_url=item_get(file, 'url'),
                )
        for item, btn in getattr(self, 'release_download_buttons', []):
            self._sync_download_button_widget(
                btn,
                item,
                file_index=item_get(item, 'file_index'),
                file_name=item_get(item, 'file_name') or item_get(item, 'title'),
                stream_url=item_get(item, 'stream_url'),
            )
        modal_refresh = getattr(self, '_active_episode_options_refresh', None)
        if callable(modal_refresh):
            modal_refresh()
        return False

    def trigger_row_download(
        self: AnimeAppProtocol,
        item: BatchItem | Mapping[str, Any],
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
        item: BatchItem | Mapping[str, Any],
        *,
        use_current_anime: bool = True,
        file_index: int | None = None,
        file_name: str | None = None,
        episode_number: int | None = None,
        stream_url: str | None = None,
        track_progress: bool = True,
    ) -> str | None:
        direct_url = stream_url or item_get(item, 'stream_url')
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
        anime_id = (anime or {}).get('id') or item_get(item, 'anilist_id')
        anime_title = self._resolve_anime_title(anime, item)
        item_title = item_get(item, 'title')
        display_name = file_name or item_title or 'episode.mkv'
        if track_progress and episode_number is None and file_name:
            episode_number = torrent.episode_number(file_name)

        dest_path = downloader.build_download_path(
            anime_title,
            display_name,
            dl_hash,
            fallback_title=item_title or 'Anime',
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
                        str(item_get(item, 'magnet') or ''),
                        file_index,
                        dest_path,
                        child_env=self._child_environment() if hasattr(self, '_child_environment') else None,
                        on_progress=on_progress,
                        cancel_event=cancel_event,
                        process_callback=lambda proc: task.__setitem__('process', proc),
                    )
                downloader.register_download(
                    final_path,
                    magnet=item_get(item, 'magnet'),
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

    # Subtitle & chapter formatters (kept for compatibility)
    _format_subtitle_track_title = staticmethod(_format_subtitle_track_title)
    _format_subtitle_track_subtitle = staticmethod(_format_subtitle_track_subtitle)
    _format_chapter_subtitle = staticmethod(_format_chapter_subtitle)

    # Episode options modal entry point
    def open_episode_options(
        self: AnimeAppProtocol,
        item: BatchItem | Mapping[str, Any],
        *,
        use_current_anime: bool = True,
        file_index: int | None = None,
        file_name: str | None = None,
        episode_number: int | None = None,
        stream_url: str | None = None,
        track_progress: bool = True,
    ) -> None:
        dialog = EpisodeOptionsDialog(
            self,
            item,
            use_current_anime=use_current_anime,
            file_index=file_index,
            file_name=file_name,
            episode_number=episode_number,
            stream_url=stream_url,
            track_progress=track_progress,
        )
        dialog.present()
