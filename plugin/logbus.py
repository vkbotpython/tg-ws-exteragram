"""In-plugin log bus: ring buffer + logging.Handler + rotating file.

All proxy logs use the standard `logging` API, so routing the bridge loggers here
makes every handshake, pool hit and traceback visible in the plugin's debug UI
without adb.
"""
from __future__ import annotations

import logging
import os
import sys
import threading
from collections import deque
from logging.handlers import RotatingFileHandler
from typing import Deque, List, Optional, Tuple

from wsproxy.utils import DomainCensorFilter

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_FORMAT = '%(asctime)s %(levelname)-5s %(name)s | %(message)s'
_DATEFMT = '%m-%d %H:%M:%S'


class LogBus:
    def __init__(self, capacity: int = 500, log_dir: Optional[str] = None,
                 max_mb: float = 1.0, backups: int = 2):
        self.capacity = max(50, int(capacity))
        self._records: Deque[Tuple[int, str]] = deque(maxlen=self.capacity)
        self._lock = threading.RLock()
        self._handler = _RingHandler(self)
        self._file_handler: Optional[RotatingFileHandler] = None
        self._log_dir = log_dir or os.path.join(PLUGIN_ROOT, 'logs')
        self._max_mb = max_mb
        self._backups = max(1, backups)
        self._installed = False
        self._targets = {}
        self.level = logging.DEBUG

    # -- logging.Handler plumbing ------------------------------------------

    def install(self, logger: Optional[logging.Logger] = None) -> None:
        """Collect bridge logs without changing other plugins' loggers."""
        if self._installed:
            return
        targets = (logger,) if logger is not None else (
            logging.getLogger('tg-mtproto-proxy'), logging.getLogger('tg-ws-bridge'))
        fmt = logging.Formatter(_FORMAT, datefmt=_DATEFMT)
        self._handler.setFormatter(fmt)
        self._handler.setLevel(self.level)
        self._handler.addFilter(DomainCensorFilter())
        self._targets = {target: target.level for target in targets}
        for target in self._targets:
            target.addHandler(self._handler)
            target.setLevel(self.level)

        self._install_file(fmt)
        self._installed = True

    def _install_file(self, fmt: logging.Formatter) -> None:
        try:
            os.makedirs(self._log_dir, exist_ok=True)
            path = os.path.join(self._log_dir, 'bridge.log')
            handler = RotatingFileHandler(
                path, maxBytes=int(self._max_mb * 1024 * 1024),
                backupCount=self._backups, encoding='utf-8', delay=True,
            )
            handler.setFormatter(fmt)
            handler.setLevel(logging.INFO)
            handler.addFilter(DomainCensorFilter())
            for target in self._targets:
                target.addHandler(handler)
            self._file_handler = handler
            self.log_path = path
        except Exception as exc:
            # A read-only plugin dir must never prevent the proxy from running.
            self.log_path = None
            sys.stderr.write('logbus: file logging unavailable: %r\n' % (exc,))

    def set_level(self, level) -> None:
        if isinstance(level, str):
            level = getattr(logging, level.upper(), logging.DEBUG)
        self.level = level
        self._handler.setLevel(level)
        for target in self._targets:
            target.setLevel(level)

    def set_capacity(self, size: int) -> None:
        with self._lock:
            self.capacity = max(50, int(size))
            self._records = deque(self._records, maxlen=self.capacity)

    # -- buffer API --------------------------------------------------------

    def _push(self, level: int, message: str) -> None:
        with self._lock:
            self._records.append((level, message))

    def emit(self, level: int, message: str) -> None:
        logging.getLogger('tg-ws-bridge').log(level, message)

    def records(self, limit: Optional[int] = None,
                min_level: Optional[int] = None) -> List[str]:
        with self._lock:
            items = [message for level, message in self._records
                     if min_level is None or level >= min_level]
        if limit is not None:
            items = items[-limit:] if limit > 0 else []
        return items

    def text(self, limit: Optional[int] = None,
             min_level: Optional[int] = None) -> str:
        return '\n'.join(self.records(limit, min_level))

    def clear(self) -> None:
        with self._lock:
            self._records.clear()

    def close(self) -> None:
        if not self._installed:
            return
        for target, level in self._targets.items():
            for handler in (self._handler, self._file_handler):
                if handler is not None:
                    target.removeHandler(handler)
            target.setLevel(level)
        self._targets.clear()
        if self._file_handler is not None:
            try:
                self._file_handler.close()
            except Exception:
                pass
        self._installed = False


class _RingHandler(logging.Handler):
    def __init__(self, bus: LogBus):
        super().__init__()
        self.bus = bus

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = self.format(record)
        except Exception:
            return
        self.bus._push(record.levelno, message)


# A process-wide bus makes it safe across Elyx reloads: the plugin can pick up
# the existing bus instead of stacking handlers on the root logger.
_bus: Optional[LogBus] = None
_bus_lock = threading.Lock()


def get_bus(capacity: int = 500, min_level=None) -> LogBus:
    global _bus
    with _bus_lock:
        if _bus is None:
            _bus = LogBus(capacity=capacity)
        if min_level is not None:
            _bus.set_level(min_level)
        return _bus


def reset_bus() -> None:
    """Close and forget the current bus (used after a full plugin unload)."""
    global _bus
    with _bus_lock:
        if _bus is not None:
            _bus.close()
            _bus = None
