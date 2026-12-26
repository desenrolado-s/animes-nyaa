"""Deduplicated background job runner and probe cache for slow MCP operations."""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any


class BoundedJobRunner:
    """Runs slow work in background threads and caches probe results within TTL."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[tuple[Any, ...], dict[str, Any]] = {}
        self._probe_cache: dict[tuple[Any, ...], dict[str, Any]] = {}

    @staticmethod
    def effective_wait_seconds(raw: Any, *, default: float = 20.0) -> float:
        if raw is None:
            return default
        try:
            val = float(raw)
        except (TypeError, ValueError):
            return default
        return max(0.0, min(25.0, val))

    def get_cached_probe(
        self,
        source_key: tuple[Any, ...],
        *,
        max_age: float = 300.0,
    ) -> dict[str, Any] | None:
        with self._lock:
            entry = self._probe_cache.get(source_key)
            if not entry:
                return None
            if (time.monotonic() - float(entry.get('stored_at') or 0.0)) > max_age:
                self._probe_cache.pop(source_key, None)
                return None
            return dict(entry['data'])

    def store_cached_probe(self, source_key: tuple[Any, ...], probe_data: dict[str, Any]) -> None:
        with self._lock:
            self._probe_cache[source_key] = {'stored_at': time.monotonic(), 'data': dict(probe_data)}

    def run(
        self,
        job_key: tuple[Any, ...],
        worker: Callable[[Callable[[str], None]], Any],
        *,
        wait_seconds: float,
        pending_status: str,
        pending_probed_via: str,
        retry_note: str,
        cache_ttl: float = 0.0,
    ) -> tuple[bool, Any]:
        """Run work in a deduplicated background thread, returning early before MCP HTTP deadline."""
        # Deduplicate slow probes/extractions; return pending before HTTP timeout.
        with self._lock:
            job = self._jobs.get(job_key)
            if job is not None and job['done'].is_set():
                age = time.monotonic() - float(job.get('finished_at') or job['started_at'])
                if job.get('error') is not None or cache_ttl <= 0.0 or age > cache_ttl:
                    self._jobs.pop(job_key, None)
                    job = None
            if job is None:
                job = {
                    'done': threading.Event(),
                    'started_at': time.monotonic(),
                    'finished_at': None,
                    'stage': 'Conectando e analisando mídia…',
                    'result': None,
                    'error': None,
                }
                self._jobs[job_key] = job

                def _set_stage(msg: str) -> None:
                    job['stage'] = str(msg)

                def _runner() -> None:
                    try:
                        job['result'] = worker(_set_stage)
                    except Exception as exc:
                        job['error'] = exc
                    finally:
                        job['finished_at'] = time.monotonic()
                        job['done'].set()

                threading.Thread(target=_runner, daemon=True).start()

        if wait_seconds > 0.0:
            job['done'].wait(timeout=wait_seconds)

        if job['done'].is_set():
            if job.get('error') is not None:
                with self._lock:
                    if self._jobs.get(job_key) is job:
                        self._jobs.pop(job_key, None)
                raise job['error']
            res = job['result']
            if cache_ttl <= 0.0:
                with self._lock:
                    if self._jobs.get(job_key) is job:
                        self._jobs.pop(job_key, None)
            return True, res

        return False, {
            'ready': False,
            'status': pending_status,
            'probed_via': pending_probed_via,
            'elapsed_seconds': round(max(0.0, time.monotonic() - float(job['started_at'])), 1),
            'stage': str(job.get('stage') or 'Processando em background…'),
            'retry_after_seconds': 15,
            'note': retry_note,
        }
