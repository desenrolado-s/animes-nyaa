"""Lightweight non-blocking audio clip player for Japanese sentence & word listening."""
from __future__ import annotations

import shutil
import subprocess
import threading
from pathlib import Path
from typing import Callable


class JpAudioPlayer:
    """Play short cached audio clips via headless mpv or ffplay with speed control."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._play_token = 0

    def stop(self) -> None:
        with self._lock:
            self._play_token += 1
            proc = self._proc
            self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    def play_clip(
        self,
        clip_path: str | Path,
        *,
        speed: float = 1.0,
        on_done: Callable[[], None] | None = None,
    ) -> bool:
        path = Path(clip_path)
        if not path.is_file():
            return False

        mpv = shutil.which('mpv')
        ffplay = shutil.which('ffplay')
        spd = max(0.5, min(1.5, float(speed)))
        if mpv:
            cmd = [
                mpv, '--no-video', '--really-quiet', '--no-terminal',
                f'--speed={spd:.2f}', str(path),
            ]
        elif ffplay:
            cmd = [ffplay, '-nodisp', '-autoexit', '-loglevel', 'quiet', str(path)]
        else:
            return False

        self.stop()
        with self._lock:
            token = self._play_token
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self._proc = proc

        def _wait_worker() -> None:
            try:
                proc.wait()
            finally:
                with self._lock:
                    if self._proc is proc:
                        self._proc = None
                    active = token == self._play_token
                if active and on_done is not None:
                    on_done()

        threading.Thread(target=_wait_worker, daemon=True).start()
        return True

    def play_video_scene(
        self,
        video_source: str | Path,
        *,
        start_sec: float,
        end_sec: float,
        speed: float = 1.0,
        on_done: Callable[[], None] | None = None,
    ) -> bool:
        """Play just the matching dialogue window from a local video file or HTTP stream in mpv."""
        target = str(video_source or '').strip()
        if not target:
            return False
        if not target.lower().startswith(('http://', 'https://')) and not Path(target).is_file():
            return False

        mpv = shutil.which('mpv')
        if not mpv:
            return False

        s_pos = max(0.0, float(start_sec) - 0.5)
        e_pos = max(s_pos + 1.5, float(end_sec) + 0.8)
        spd = max(0.5, min(1.5, float(speed)))
        cmd = [
            mpv,
            '--really-quiet',
            '--no-terminal',
            '--keep-open=no',
            '--force-window=yes',
            f'--start={s_pos:.2f}',
            f'--end={e_pos:.2f}',
            f'--speed={spd:.2f}',
            target,
        ]
        self.stop()
        with self._lock:
            token = self._play_token
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self._proc = proc

        def _wait_worker() -> None:
            try:
                proc.wait()
            finally:
                with self._lock:
                    if self._proc is proc:
                        self._proc = None
                    active = token == self._play_token
                if active and on_done is not None:
                    on_done()

        threading.Thread(target=_wait_worker, daemon=True).start()
        return True

    def speak_japanese(
        self,
        text: str,
        *,
        speed: float = 1.0,
        on_done: Callable[[], None] | None = None,
    ) -> bool:
        """Speak short Japanese text via host TTS (espeak-ng/espeak/spd-say) as fallback."""
        cleaned = str(text or '').strip()
        if not cleaned:
            return False
        spd = max(0.5, min(1.5, float(speed)))
        espeak_ng = shutil.which('espeak-ng')
        espeak = shutil.which('espeak')
        spd_say = shutil.which('spd-say')
        if espeak_ng or espeak:
            bin_path = espeak_ng or espeak
            wpm = str(int(145 * spd))
            cmd = [str(bin_path), '-v', 'ja', '-s', wpm, cleaned]
        elif spd_say:
            rate = str(int((spd - 1.0) * 60))
            cmd = [spd_say, '-w', '-l', 'ja', '-r', rate, cleaned]
        else:
            return False

        self.stop()
        with self._lock:
            token = self._play_token
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self._proc = proc

        def _wait_worker() -> None:
            try:
                proc.wait()
            finally:
                with self._lock:
                    if self._proc is proc:
                        self._proc = None
                    active = token == self._play_token
                if active and on_done is not None:
                    on_done()

        threading.Thread(target=_wait_worker, daemon=True).start()
        return True


def has_tts_engine() -> bool:
    """Return True if a host TTS binary is available for fallback speech synthesis."""
    return bool(shutil.which('espeak-ng') or shutil.which('espeak') or shutil.which('spd-say'))


_DEFAULT_PLAYER = JpAudioPlayer()


def default_player() -> JpAudioPlayer:
    return _DEFAULT_PLAYER
