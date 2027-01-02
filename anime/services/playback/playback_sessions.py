"""Pure-Python registry and IPC control helper for concurrent mpv playback sessions."""
from __future__ import annotations

import os
import signal
import threading
import time
from collections.abc import Callable
from typing import Any

from . import app_control

KillPgFn = Callable[[int, int], None]


class PlaybackSessionManager:
    """Thread-safe tracker for active mpv sessions and their IPC control commands."""

    def __init__(self, *, killpg_fn: KillPgFn | None = None) -> None:
        self._lock = threading.RLock()
        self._sessions: dict[int, dict[str, Any]] = {}
        self._current_id: int | None = None
        self.cancelled: set[int] = set()
        self._killpg_fn = killpg_fn or (os.killpg if hasattr(os, 'killpg') else None)

    @property
    def sessions(self) -> dict[int, dict[str, Any]]:
        return self._sessions

    @property
    def current_id(self) -> int | None:
        return self._current_id

    @current_id.setter
    def current_id(self, value: int | None) -> None:
        with self._lock:
            self._current_id = value

    def lock(self) -> threading.RLock:
        return self._lock

    def active_record_locked(self) -> dict[str, Any] | None:
        cur_id = self._current_id
        cur = self._sessions.get(cur_id) if cur_id is not None else None
        if cur is None and self._sessions:
            cur_id = max(self._sessions)
            cur = self._sessions[cur_id]
            self._current_id = cur_id
        return cur

    def register(self, session_id: int, entry: dict[str, Any]) -> dict[str, Any] | None:
        with self._lock:
            rec = dict(entry)
            rec['session_id'] = int(session_id)
            self._sessions[int(session_id)] = rec
            self._current_id = int(session_id)
            return self.active_record_locked()

    def update(self, session_id: int | None, **fields: Any) -> tuple[bool, dict[str, Any] | None]:
        """Update non-None fields on a session; return (was_current, active_record)."""
        if session_id is None:
            return False, None
        with self._lock:
            rec = self._sessions.get(int(session_id))
            if rec is None:
                return False, None
            for key, val in fields.items():
                if val is not None:
                    rec[key] = val
            if int(session_id) == self._current_id:
                return True, self.active_record_locked()
            return False, None

    def unregister(self, session_id: int | None) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Remove a session and return (removed_record, new_active_record)."""
        if session_id is None:
            return None, None
        with self._lock:
            removed = self._sessions.pop(int(session_id), None)
            if int(session_id) == self._current_id:
                self._current_id = max(self._sessions) if self._sessions else None
            return removed, self.active_record_locked()

    def snapshot_all(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(self._sessions[sid]) for sid in sorted(self._sessions)]

    def snapshot_one(self, session_id: Any = None) -> dict[str, Any] | None:
        with self._lock:
            if session_id is not None and str(session_id).lower() != 'all':
                try:
                    target_id = int(session_id)
                except (TypeError, ValueError) as exc:
                    raise ValueError(f'session_id inválido: {session_id}') from exc
                rec = self._sessions.get(target_id)
                return dict(rec) if rec is not None else None
            cur_id = self._current_id
            if cur_id is not None and cur_id in self._sessions:
                return dict(self._sessions[cur_id])
            if self._sessions:
                return dict(self._sessions[max(self._sessions)])
            return None

    def has_sessions(self) -> bool:
        with self._lock:
            return bool(self._sessions)

    def terminate_process_group(self, proc: Any) -> None:
        if not proc:
            return
        # Signal the entire process group so helper processes (e.g. stream proxy) exit with mpv.
        if self._killpg_fn is not None and hasattr(os, 'getpgid'):
            try:
                self._killpg_fn(os.getpgid(proc.pid), signal.SIGTERM)
                return
            except OSError:
                pass
        try:
            proc.terminate()
        except OSError:
            pass

    @staticmethod
    def build_player_state(sess: dict[str, Any], current_id: int | None) -> dict[str, Any]:
        sid = int(sess['session_id'])
        ipc_sock = str(sess.get('ipc_socket') or '').strip() or None
        proc = sess.get('process')
        proc_alive = proc is None or proc.poll() is None
        started_at = float(sess.get('started_at') or time.time())
        elapsed_seconds = round(max(0.0, time.time() - started_at), 1)
        phase = str(sess.get('phase') or 'loading')
        status_text = str(sess.get('status_text') or '')

        live_mpv: dict[str, Any] | None = None
        ipc_ready = bool(ipc_sock and os.path.exists(ipc_sock))
        if ipc_sock and (ipc_ready or not proc):
            try:
                live_mpv = app_control.query_mpv_status(ipc_sock)
                ipc_ready = True
                if phase == 'loading':
                    phase = 'playing'
            except Exception:
                live_mpv = None
                ipc_ready = False

        base: dict[str, Any] = {
            'session_id': sid,
            'is_current': sid == current_id,
            'pid': sess.get('pid') or (getattr(proc, 'pid', None) if proc is not None else None),
            'process_alive': proc_alive,
            'title': sess.get('title'),
            'episode_number': sess.get('episode_number'),
            'anime_id': sess.get('anime_id'),
            'file_name': sess.get('file_name'),
            'stream_url': sess.get('stream_url'),
            'proxy_stream_url': sess.get('proxy_stream_url'),
            'magnet': sess.get('magnet'),
            'file_index': sess.get('file_index'),
            'is_local': bool(sess.get('is_local')),
            'direct_stream': bool(sess.get('direct_stream')),
            'phase': phase,
            'status_text': status_text,
            'elapsed_seconds': elapsed_seconds,
            'ipc_ready': ipc_ready,
            'ipc_socket': ipc_sock,
        }
        if live_mpv is not None:
            base.update(live_mpv)
        else:
            base['position'] = sess.get('position')
            base['duration'] = sess.get('duration')
            base['percent'] = sess.get('percent')
            if proc_alive and not ipc_ready:
                base['loading_note'] = (
                    'mpv ainda está iniciando ou conectando ao stream — '
                    'torrents e links remotos podem levar de 10s a 60s para abrir o IPC.'
                )
        return base

    def execute_ipc_control(
        self,
        ctrl: str,
        value: Any,
        *,
        session_id: Any = None,
        wait_seconds: Any = None,
        legacy_sock: str | None = None,
        legacy_proc: Any = None,
    ) -> dict[str, Any]:
        sess = self.snapshot_one(session_id)
        if sess is None:
            if not legacy_sock:
                raise RuntimeError('Nenhum reprodutor mpv ativo no momento.')
            sess = {
                'session_id': self._current_id or 1,
                'ipc_socket': legacy_sock,
                'process': legacy_proc,
                'phase': 'playing',
                'status_text': '',
                'started_at': time.time(),
            }
        sid = int(sess['session_id'])
        ipc_sock = str(sess.get('ipc_socket') or '').strip() or None
        proc = sess.get('process')
        if not ipc_sock:
            raise RuntimeError(f'Sessão #{sid} não possui socket IPC configurado.')

        if wait_seconds is None:
            eff_wait = 2.0 if str(sess.get('phase') or '') == 'loading' else 0.0
        else:
            eff_wait = max(0.0, min(30.0, float(wait_seconds)))

        # Wait briefly off the main thread for mpv's IPC socket during slow startup.
        if (
            not os.path.exists(ipc_sock)
            and eff_wait > 0.0
            and threading.current_thread() is not threading.main_thread()
        ):
            deadline = time.monotonic() + eff_wait
            while not os.path.exists(ipc_sock) and time.monotonic() < deadline:
                if proc is not None and proc.poll() is not None:
                    break
                time.sleep(0.2)

        if not os.path.exists(ipc_sock):
            latest = self.snapshot_one(sid) or sess
            started_at = float(latest.get('started_at') or time.time())
            elapsed = max(0.0, time.time() - started_at)
            status_txt = str(latest.get('status_text') or 'Conectando ao stream…')
            if proc is None or proc.poll() is None:
                raise RuntimeError(
                    f'Player (sessão #{sid}) ainda está carregando há {elapsed:.0f}s: "{status_txt}". '
                    'Streams de torrent/Internet Archive podem levar 10–60s para abrir o mpv; aguarde ou consulte get_app_state.'
                )
            raise RuntimeError(f'O reprodutor da sessão #{sid} foi encerrado antes de abrir o IPC.')

        if ctrl == 'get_status':
            return {'session_id': sid, **app_control.query_mpv_status(ipc_sock)}
        if ctrl == 'pause':
            app_control.send_mpv_ipc_command(ipc_sock, ['set_property', 'pause', True])
        elif ctrl == 'resume':
            app_control.send_mpv_ipc_command(ipc_sock, ['set_property', 'pause', False])
        elif ctrl == 'toggle_pause':
            app_control.send_mpv_ipc_command(ipc_sock, ['cycle', 'pause'])
        elif ctrl == 'seek':
            app_control.send_mpv_ipc_command(ipc_sock, ['seek', float(value or 0), 'relative'])
        elif ctrl == 'seek_absolute':
            app_control.send_mpv_ipc_command(ipc_sock, ['seek', float(value or 0), 'absolute'])
        elif ctrl == 'set_subtitle_sid':
            arg = int(value) if value not in (None, 'no', 'auto') else (value or 'auto')
            app_control.send_mpv_ipc_command(ipc_sock, ['set_property', 'sid', arg])
        elif ctrl == 'set_secondary_sid':
            arg = int(value) if value not in (None, 'no', 'auto') else (value or 'no')
            app_control.send_mpv_ipc_command(ipc_sock, ['set_property', 'secondary-sid', arg])
        else:
            raise ValueError(f'Ação desconhecida para player_control: {ctrl}')
        return {'session_id': sid, **app_control.query_mpv_status(ipc_sock)}

    def assemble_live_state(
        self,
        ui_snap: dict[str, Any],
        *,
        legacy_sock: str | None = None,
        legacy_info: dict[str, Any] | None = None,
        legacy_proc: Any = None,
    ) -> dict[str, Any]:
        sessions = self.snapshot_all()
        cur_id = self._current_id
        players = [self.build_player_state(sess, cur_id) for sess in sessions]
        # Fall back to legacy single-player attributes if no session entry was registered.
        if not players and (legacy_sock or isinstance(legacy_info, dict)):
            pseudo = dict(legacy_info or {})
            pseudo.setdefault('session_id', cur_id or 1)
            pseudo.setdefault('ipc_socket', legacy_sock)
            pseudo.setdefault('process', legacy_proc)
            players.append(self.build_player_state(pseudo, cur_id or 1))
        current_player = next(
            (p for p in players if p.get('is_current')),
            players[-1] if players else None,
        )
        return {
            **ui_snap,
            'player_count': len(players),
            'players': players,
            'playback': current_player,
        }
