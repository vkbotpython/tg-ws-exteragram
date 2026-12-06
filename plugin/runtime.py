"""Background asyncio loop that hosts the WS bridge inside the plugin.

The client's main thread must never be blocked, so the engine from
`wsproxy.tg_ws_proxy` runs on a dedicated thread with its own event loop.
Elyx can reload a plugin in-process; a registry keyed by owner id makes a
restart reuse the same runtime instead of leaving a dead thread / busy port.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Dict, Optional

from wsproxy import tg_ws_proxy
from wsproxy.stats import stats

log = logging.getLogger('tg-ws-bridge.runtime')


class ProxyRuntime:
    def __init__(self, owner_id: str = 'tg_ws_bridge'):
        self.owner_id = owner_id
        self._lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._task: Optional[asyncio.Task] = None
        self._stop_event: Optional[asyncio.Event] = None
        self._startup = threading.Event()
        self._ready = False
        self._stopping = False
        self._started_at: Optional[float] = None
        self._stopped_at: Optional[float] = None
        self._last_error: Optional[str] = None
        self._last_error_key: Optional[str] = None

    # -- state -------------------------------------------------------------

    def is_running(self) -> bool:
        with self._lock:
            return self._ready and not self._stopping

    def uptime(self) -> float:
        with self._lock:
            if self._started_at is None:
                return 0.0
            end = self._stopped_at if self._stopped_at else time.monotonic()
            return max(0.0, end - self._started_at)

    def last_error(self) -> Optional[str]:
        with self._lock:
            return self._last_error

    def status(self) -> dict:
        """Snapshot for the debug UI (all values are plain Python types)."""
        return {
            'running': self.is_running(),
            'uptime': round(self.uptime(), 1),
            'connections_total': stats.connections_total,
            'connections_active': stats.connections_active,
            'connections_ws': stats.connections_ws,
            'connections_h2': stats.connections_h2,
            'h2_tcp_connections': stats.h2_tcp_connections,
            'h2_requests': stats.h2_requests,
            'h2_errors': stats.h2_errors,
            'connections_tcp_fallback': stats.connections_tcp_fallback,
            'connections_cfproxy': stats.connections_cfproxy,
            'connections_fronting': stats.connections_fronting,
            'connections_bad': stats.connections_bad,
            'connections_masked': stats.connections_masked,
            'ws_errors': stats.ws_errors,
            'bytes_up': stats.bytes_up,
            'bytes_down': stats.bytes_down,
            'pool_hits': stats.pool_hits,
            'pool_misses': stats.pool_misses,
            'cf_pool_hits': stats.cf_pool_hits,
            'cf_pool_misses': stats.cf_pool_misses,
            'last_error': self.last_error() or '-',
            'last_error_key': self._last_error_key,
            'summary': stats.summary(),
        }

    # -- lifecycle ---------------------------------------------------------

    def start(self, timeout: float = 15.0) -> bool:
        """Wait for the listener to bind, or report its startup error."""
        with self._lock:
            if self._stopping:
                return False
            if self._thread is None or not self._thread.is_alive():
                self._startup = threading.Event()
                self._last_error = None
                self._last_error_key = None
                self._started_at = self._stopped_at = None
                self._thread = threading.Thread(
                    target=self._thread_main, daemon=True, name='tg-ws-bridge-engine')
                self._thread.start()
            startup = self._startup
        if not startup.wait(timeout):
            with self._lock:
                if startup is not self._startup:
                    return False
                if self._ready and not self._stopping:
                    return True
                self._last_error = 'Timed out waiting for the bridge listener'
                self._last_error_key = 'listener_timeout'
                self._request_stop()
            return False
        with self._lock:
            return startup is self._startup and self.is_running()

    def _thread_main(self) -> None:
        def listening():
            with self._lock:
                if not self._stopping:
                    self._ready = True
                    self._started_at = time.monotonic()
                self._startup.set()

        async def _runner():
            with self._lock:
                if self._stopping:
                    return
                self._loop = asyncio.get_running_loop()
                self._stop_event = asyncio.Event()
                self._task = await tg_ws_proxy.start(self._stop_event, on_listening=listening)
            try:
                await self._task
            finally:
                with self._lock:
                    self._ready = False

        try:
            asyncio.run(_runner())
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            with self._lock:
                self._last_error = repr(exc)
                self._last_error_key = None
            log.exception('proxy engine stopped with an error: %s', exc)
        finally:
            tg_ws_proxy.reset_engine_state()
            with self._lock:
                self._stopped_at = time.monotonic()
                self._loop = None
                self._stop_event = None
                self._task = None
                self._ready = self._stopping = False
                self._thread = None
                self._startup.set()

    def _request_stop(self) -> None:
        self._stopping = True
        self._startup.set()
        if self._loop is None or self._loop.is_closed():
            return
        task, event, ready = self._task, self._stop_event, self._ready

        def request():
            event.set()
            if not ready and task is not None:
                task.cancel()

        try:
            self._loop.call_soon_threadsafe(request)
        except RuntimeError:
            pass

    def stop(self, timeout: float = 8.0) -> bool:
        """Request graceful shutdown and join the thread."""
        with self._lock:
            thread = self._thread
            if thread is None:
                return True
            if not self._stopping:
                self._request_stop()
        thread.join(timeout=timeout)
        return not thread.is_alive()

    def restart(self) -> bool:
        return self.stop() and self.start()


# ---------------------------------------------------------------------------
# Registry - prevents duplicate runtimes after an Elyx hot reload.
# ---------------------------------------------------------------------------

_runtimes: Dict[str, ProxyRuntime] = {}
_registry_lock = threading.RLock()


def get_runtime(owner_id: str = 'tg_ws_bridge') -> ProxyRuntime:
    with _registry_lock:
        runtime = _runtimes.get(owner_id)
        if runtime is None:
            runtime = ProxyRuntime(owner_id)
            _runtimes[owner_id] = runtime
        return runtime


def release_runtime(owner_id: str = 'tg_ws_bridge') -> None:
    with _registry_lock:
        runtime = _runtimes.get(owner_id)
        if runtime is not None and runtime.stop():
            _runtimes.pop(owner_id)


def stop_all() -> None:
    with _registry_lock:
        runtimes = list(_runtimes.values())
    for runtime in runtimes:
        runtime.stop()
