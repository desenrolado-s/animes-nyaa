"""Playback-aware Discord Rich Presence controller backed by mpv JSON IPC."""
from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Callable
from typing import Any

from ...storage import settings
from .. import discord_rpc

_MPV_OBSERVE_CMDS = (
    '{"command":["observe_property",1,"pause"]}\n'
    '{"command":["observe_property",2,"paused-for-cache"]}\n'
    '{"command":["observe_property",3,"time-pos"]}\n'
    '{"command":["observe_property",4,"duration"]}\n'
    '{"command":["observe_property",5,"eof-reached"]}\n'
    '{"command":["get_property","pause"],"request_id":1}\n'
    '{"command":["get_property","paused-for-cache"],"request_id":2}\n'
    '{"command":["get_property","time-pos"],"request_id":3}\n'
    '{"command":["get_property","duration"],"request_id":4}\n'
).encode('utf-8')


def parse_mpv_presence_msg(msg: dict[str, Any]) -> dict[str, Any]:
    """Extract presence-relevant fields from a single mpv JSON IPC message."""
    updates: dict[str, Any] = {}
    event = msg.get('event')
    if event in ('file-loaded', 'playback-restart'):
        updates['phase'] = 'playing'
        if event == 'playback-restart':
            updates['force_sync'] = True
        return updates
    if event == 'seek':
        updates['force_sync'] = True
        return updates

    data = msg.get('data')
    if event == 'property-change':
        name = msg.get('name')
        if name == 'pause' and isinstance(data, bool):
            updates['paused'] = data
        elif name == 'paused-for-cache' and isinstance(data, bool):
            updates['buffering'] = data
        elif name == 'time-pos' and isinstance(data, (int, float)) and not isinstance(data, bool):
            updates['position'] = max(0.0, float(data))
            updates['phase'] = 'playing'
        elif name == 'duration' and isinstance(data, (int, float)) and not isinstance(data, bool):
            updates['duration'] = max(0.0, float(data))
        elif name == 'eof-reached' and data is True:
            updates['eof'] = True
        return updates

    if msg.get('error') == 'success':
        req_id = msg.get('request_id')
        if req_id == 1 and isinstance(data, bool):
            updates['paused'] = data
        elif req_id == 2 and isinstance(data, bool):
            updates['buffering'] = data
        elif req_id == 3 and isinstance(data, (int, float)) and not isinstance(data, bool):
            updates['position'] = max(0.0, float(data))
            updates['phase'] = 'playing'
        elif req_id == 4 and isinstance(data, (int, float)) and not isinstance(data, bool):
            updates['duration'] = max(0.0, float(data))
    return updates


class DiscordPresenceController:
    """Coordinates mpv IPC observation and non-blocking Discord Rich Presence updates."""

    def __init__(
        self,
        client: discord_rpc.DiscordRpcClient | None = None,
        *,
        is_enabled: Callable[[], bool] | None = None,
        show_when_paused: Callable[[], bool] | None = None,
        use_episode_cover: Callable[[], bool] | None = None,
        show_anilist_button: Callable[[], bool] | None = None,
        debounce_seconds: float = 0.5,
        drift_threshold_seconds: float = 1.5,
        drift_resync_cooldown_seconds: float = 5.0,
        reconnect_backoff_seconds: float = 15.0,
    ) -> None:
        self._client = client or discord_rpc.DiscordRpcClient()
        self._is_enabled = is_enabled or settings.discord_rpc_enabled
        self._show_when_paused = show_when_paused or settings.discord_rpc_show_paused
        self._use_episode_cover = use_episode_cover or settings.discord_rpc_use_episode_cover
        self._show_anilist_button = show_anilist_button or settings.discord_rpc_show_anilist_button
        self._debounce_seconds = max(0.0, float(debounce_seconds))
        self._drift_threshold = max(0.5, float(drift_threshold_seconds))
        self._drift_resync_cooldown = max(0.0, float(drift_resync_cooldown_seconds))
        self._reconnect_backoff = max(1.0, float(reconnect_backoff_seconds))

        self._cond = threading.Condition()
        self._sessions: dict[int, dict[str, Any]] = {}
        self._current_session_id: int | None = None
        self._observer_session_id: int | None = None
        self._observer_stop: threading.Event | None = None
        self._shutdown = False
        self._dirty = False
        self._force_push = False
        self._last_sent_key: tuple[Any, ...] | None = None
        self._last_sent_pos: float | None = None
        self._last_sent_mono: float = 0.0
        self._last_failed_mono: float = 0.0
        self._has_active_presence = False

        self._worker = threading.Thread(
            target=self._worker_loop,
            name='discord-rpc-worker',
            daemon=True,
        )
        self._worker.start()

    def on_session_started(self, session_id: int, entry: dict[str, Any]) -> None:
        """Register a newly started mpv playback session and switch active presence to it."""
        sid = int(session_id)
        with self._cond:
            if self._shutdown:
                return
            rec = {
                'session_id': sid,
                'anime_title': entry.get('anime_title'),
                'fallback_title': entry.get('title') or entry.get('file_name'),
                'episode_number': entry.get('episode_number'),
                'total_episodes': entry.get('total_episodes'),
                'episode_title': entry.get('episode_title'),
                'cover_url': entry.get('cover_url'),
                'episode_cover_url': entry.get('episode_cover_url'),
                'site_url': entry.get('site_url'),
                'ipc_socket': entry.get('ipc_socket'),
                'phase': str(entry.get('phase') or 'loading'),
                'position': float(entry.get('position') or 0.0),
                'position_at': time.monotonic(),
                'duration': float(entry.get('duration') or 0.0),
                'paused': bool(entry.get('paused', False)),
                'buffering': bool(entry.get('buffering', False)),
                'ipc_connected': False,
            }
            self._sessions[sid] = rec
            self._current_session_id = sid
            self._dirty = True
            self._force_push = True
            self._sync_observer_locked()
            self._cond.notify_all()

    def on_session_updated(self, session_id: int | None, **fields: Any) -> None:
        """Apply state updates (phase, position, duration, pause, buffering) to a session."""
        if session_id is None:
            return
        sid = int(session_id)
        with self._cond:
            if self._shutdown:
                return
            rec = self._sessions.get(sid)
            if rec is None:
                return
            force = bool(fields.pop('force_sync', False))
            from_ipc = bool(fields.pop('_from_ipc', False))
            if fields.pop('eof', False):
                rec['phase'] = 'finished'
            if not from_ipc and rec.get('ipc_connected'):
                fields.pop('position', None)
            if 'position' in fields and fields['position'] is not None:
                rec['position_at'] = time.monotonic()
            for key, val in fields.items():
                if val is not None:
                    rec[key] = val
            if sid == self._current_session_id:
                self._dirty = True
                if force:
                    self._force_push = True
                self._cond.notify_all()

    def on_session_ended(self, session_id: int | None) -> None:
        """Remove an ended playback session; switch to another active session or clear presence."""
        if session_id is None:
            return
        sid = int(session_id)
        with self._cond:
            if self._shutdown:
                return
            self._sessions.pop(sid, None)
            if sid == self._current_session_id:
                self._current_session_id = max(self._sessions) if self._sessions else None
                self._dirty = True
                self._force_push = True
                self._sync_observer_locked()
                self._cond.notify_all()

    def set_enabled(self, enabled: bool) -> None:
        """React immediately when the user toggles Discord Rich Presence in Settings."""
        with self._cond:
            if self._shutdown:
                return
            self._dirty = True
            self._force_push = True
            if not enabled:
                self._stop_observer_locked()
            else:
                self._sync_observer_locked()
            self._cond.notify_all()

    def set_show_when_paused(self, show: bool) -> None:
        """React immediately when the user toggles showing paused status vs clearing on pause."""
        _ = show
        with self._cond:
            if self._shutdown:
                return
            self._dirty = True
            self._force_push = True
            self._cond.notify_all()

    def set_use_episode_cover(self, use_episode_cover: bool) -> None:
        """React immediately when the user toggles episode thumbnail vs anime cover."""
        _ = use_episode_cover
        with self._cond:
            if self._shutdown:
                return
            self._dirty = True
            self._force_push = True
            self._cond.notify_all()

    def set_show_anilist_button(self, show: bool) -> None:
        """React immediately when the user toggles the AniList button in Settings."""
        _ = show
        with self._cond:
            if self._shutdown:
                return
            self._dirty = True
            self._force_push = True
            self._cond.notify_all()

    def shutdown(self) -> None:
        """Stop all background observers, clear Discord presence, and close the IPC socket."""
        with self._cond:
            self._shutdown = True
            self._stop_observer_locked()
            self._cond.notify_all()
        self._worker.join(timeout=2.0)
        self._client.close()

    def _stop_observer_locked(self) -> None:
        if self._observer_stop is not None:
            self._observer_stop.set()
            self._observer_stop = None
        self._observer_session_id = None

    def _sync_observer_locked(self) -> None:
        if self._shutdown or not self._is_enabled():
            self._stop_observer_locked()
            return
        cur_id = self._current_session_id
        if cur_id is None or cur_id not in self._sessions:
            self._stop_observer_locked()
            return
        if self._observer_session_id == cur_id and self._observer_stop is not None and not self._observer_stop.is_set():
            return
        self._stop_observer_locked()
        ipc_socket = str(self._sessions[cur_id].get('ipc_socket') or '').strip()
        if not ipc_socket:
            return
        stop_event = threading.Event()
        self._observer_session_id = cur_id
        self._observer_stop = stop_event
        threading.Thread(
            target=self._observe_mpv_socket,
            args=(cur_id, ipc_socket, stop_event),
            name=f'discord-mpv-ipc-{cur_id}',
            daemon=True,
        ).start()

    def _observe_mpv_socket(self, session_id: int, ipc_socket: str, stop_event: threading.Event) -> None:
        sock: socket.socket | None = None
        try:
            while not stop_event.is_set():
                candidate = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                try:
                    candidate.connect(ipc_socket)
                    sock = candidate
                    break
                except OSError:
                    try:
                        candidate.close()
                    except OSError:
                        pass
                    stop_event.wait(0.2)

            if sock is None or stop_event.is_set():
                return

            sock.settimeout(0.5)
            sock.sendall(_MPV_OBSERVE_CMDS)
            self.on_session_updated(session_id, ipc_connected=True, _from_ipc=True)
            buf = ''
            while not stop_event.is_set():
                try:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    buf += chunk.decode('utf-8', errors='replace')
                    while '\n' in buf:
                        raw_line, buf = buf.split('\n', 1)
                        line = raw_line.strip()
                        if not line:
                            continue
                        try:
                            msg = json.loads(line)
                        except ValueError:
                            continue
                        if not isinstance(msg, dict):
                            continue
                        updates = parse_mpv_presence_msg(msg)
                        if updates:
                            self.on_session_updated(session_id, _from_ipc=True, **updates)
                except socket.timeout:
                    continue
                except OSError:
                    break
        except OSError:
            pass
        finally:
            self.on_session_updated(session_id, ipc_connected=False, _from_ipc=True)
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

    @staticmethod
    def _state_key(rec: dict[str, Any]) -> tuple[Any, ...]:
        return (
            rec.get('session_id'),
            rec.get('phase'),
            bool(rec.get('paused')),
            bool(rec.get('buffering')),
            rec.get('anime_title'),
            rec.get('fallback_title'),
            rec.get('episode_number'),
            rec.get('total_episodes'),
            rec.get('episode_title'),
            rec.get('cover_url'),
            rec.get('episode_cover_url'),
            rec.get('site_url'),
            int(float(rec.get('duration') or 0.0)),
        )

    def _needs_push(self, rec: dict[str, Any], force: bool, now_mono: float) -> bool:
        if not self._has_active_presence:
            if self._last_failed_mono > 0.0 and (now_mono - self._last_failed_mono) < self._reconnect_backoff:
                return force and (now_mono - self._last_failed_mono) >= 1.0
            return True
        key = self._state_key(rec)
        if key != self._last_sent_key:
            return True
        if force:
            return True
        if not rec.get('paused') and not rec.get('buffering') and rec.get('phase') == 'playing':
            cur_pos = self._effective_position(rec, now_mono)
            if self._last_sent_pos is not None:
                elapsed_since_push = max(0.0, now_mono - self._last_sent_mono)
                expected_pos = self._last_sent_pos + elapsed_since_push
                drift = abs(cur_pos - expected_pos)
                if drift >= self._drift_threshold:
                    if drift >= 4.0 or elapsed_since_push >= self._drift_resync_cooldown:
                        return True
        return False

    @staticmethod
    def _effective_position(rec: dict[str, Any], now_mono: float) -> float:
        pos = float(rec.get('position') or 0.0)
        if not rec.get('paused') and not rec.get('buffering') and rec.get('phase') == 'playing':
            pos_at = float(rec.get('position_at') or now_mono)
            lag = max(0.0, min(2.0, now_mono - pos_at))
            pos += lag
        dur = float(rec.get('duration') or 0.0)
        if dur > 0.0:
            pos = min(pos, dur)
        return max(0.0, pos)

    def _worker_loop(self) -> None:
        while True:
            with self._cond:
                while not self._shutdown and not self._dirty:
                    wait_s: float | None = None
                    active_rec = (
                        self._sessions.get(self._current_session_id)
                        if self._current_session_id is not None
                        else None
                    )
                    hidden_by_state = bool(
                        active_rec is not None
                        and (
                            active_rec.get('phase') != 'playing'
                            or (active_rec.get('paused') and not self._show_when_paused())
                        )
                    )
                    if (
                        active_rec is not None
                        and not hidden_by_state
                        and not self._has_active_presence
                        and self._is_enabled()
                    ):
                        wait_s = self._reconnect_backoff
                    self._cond.wait(timeout=wait_s)
                    if (
                        wait_s is not None
                        and not self._shutdown
                        and self._current_session_id is not None
                        and not self._has_active_presence
                    ):
                        self._dirty = True
                        break

                if self._shutdown:
                    return

                if self._debounce_seconds > 0.0 and self._current_session_id is not None and not self._force_push:
                    self._cond.wait(timeout=self._debounce_seconds)
                    if self._shutdown:
                        return

                self._dirty = False
                force = self._force_push
                self._force_push = False
                enabled = self._is_enabled()
                show_paused = self._show_when_paused()
                use_episode_cover = self._use_episode_cover()
                show_anilist_button = self._show_anilist_button()
                cur_id = self._current_session_id
                rec = dict(self._sessions[cur_id]) if (cur_id is not None and cur_id in self._sessions) else None

            if (
                not enabled
                or rec is None
                or rec.get('phase') != 'playing'
                or (bool(rec.get('paused')) and not show_paused)
            ):
                if self._has_active_presence or self._client.connected:
                    self._client.clear_activity()
                self._has_active_presence = False
                self._last_sent_key = None
                self._last_sent_pos = None
                continue

            now_mono = time.monotonic()
            if not self._needs_push(rec, force, now_mono):
                continue

            effective_pos = self._effective_position(rec, now_mono)
            payload = discord_rpc.build_activity_payload(
                anime_title=rec.get('anime_title'),
                fallback_title=rec.get('fallback_title'),
                episode_number=rec.get('episode_number'),
                total_episodes=rec.get('total_episodes'),
                episode_title=rec.get('episode_title'),
                position=effective_pos,
                duration=rec.get('duration'),
                paused=bool(rec.get('paused')),
                buffering=bool(rec.get('buffering')),
                phase=str(rec.get('phase') or 'playing'),
                cover_url=rec.get('cover_url'),
                episode_cover_url=rec.get('episode_cover_url'),
                use_episode_cover=use_episode_cover,
                site_url=rec.get('site_url'),
                show_anilist_button=show_anilist_button,
            )
            ok = self._client.set_activity(payload)
            if ok:
                self._has_active_presence = True
                self._last_sent_key = self._state_key(rec)
                self._last_sent_pos = effective_pos
                self._last_sent_mono = time.monotonic()
                self._last_failed_mono = 0.0
            else:
                self._has_active_presence = False
                self._last_failed_mono = time.monotonic()
