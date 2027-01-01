"""Durable JSON storage for Mongrel Hub Central.

All durable state lives as JSON files in one data directory:
  MONGREL_CENTRAL_DATA  (preferred)  ->  MONGREL_DATA (legacy)  ->  ./data
On Fly.io the volume is mounted at /data and MONGREL_CENTRAL_DATA=/data.

- Writes are atomic (temp file in the same directory, fsync, os.replace).
- Corrupt or unreadable files are moved aside as <name>.corrupt-<timestamp>
  and the default value is used, so the service still starts.
- High-frequency updates (telemetry) are debounced: the newest snapshot is
  written at most once per MONGREL_CENTRAL_FLUSH_INTERVAL seconds, and any
  pending snapshot is flushed on shutdown.
"""
from __future__ import annotations

import atexit
import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger("mongrel.central.storage")

CATEGORIES = {
    "inventory": "org_inventory.json",
    "telemetry": "shared_telemetry.json",
    "wanted": "wanted_items.json",
    "ops": "ops.json",
    "snares": "snare_lanes.json",
    "groups": "groups.json",
    "beacons": "beacons.json",
}


def data_dir() -> Path:
    raw = os.getenv("MONGREL_CENTRAL_DATA") or os.getenv("MONGREL_DATA") or "data"
    path = Path(raw)
    path.mkdir(parents=True, exist_ok=True)
    return path


def flush_interval() -> float:
    try:
        return max(0.0, float(os.getenv("MONGREL_CENTRAL_FLUSH_INTERVAL", "5")))
    except ValueError:
        return 5.0


def atomic_write_json(path: Path, data: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_json(path: Path, default: Any) -> Any:
    path = Path(path)
    if not path.exists():
        return default
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (ValueError, OSError, UnicodeDecodeError) as exc:
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
        aside = path.with_name(f"{path.name}.corrupt-{stamp}")
        try:
            os.replace(path, aside)
        except OSError:
            aside = None
        logger.warning("Could not read %s (%s); moved aside to %s and using defaults", path, exc, aside)
        return default


class DebouncedWriter:
    """Coalesces frequent writes: keeps only the latest snapshot per path."""

    def __init__(self, interval: float | None = None):
        self.interval = flush_interval() if interval is None else interval
        self._lock = threading.Lock()
        self._pending: dict[Path, Any] = {}
        self._timer: threading.Timer | None = None
        self._last_write = 0.0
        self.writes = 0

    def schedule(self, path: Path, data: Any) -> None:
        snapshot = json.loads(json.dumps(data))  # detach from live objects
        with self._lock:
            self._pending[Path(path)] = snapshot
            if self._timer is not None:
                return
            delay = max(0.0, self.interval - (time.monotonic() - self._last_write))
            if delay == 0.0:
                due_now = True
            else:
                due_now = False
                self._timer = threading.Timer(delay, self.flush)
                self._timer.daemon = True
                self._timer.start()
        if due_now:
            self.flush()

    def flush(self) -> None:
        with self._lock:
            pending, self._pending = self._pending, {}
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
        for path, data in pending.items():
            try:
                atomic_write_json(path, data)
                self.writes += 1
            except OSError as exc:
                logger.error("Could not write %s: %s", path, exc)
        if pending:
            self._last_write = time.monotonic()

    def pending_paths(self) -> list[Path]:
        with self._lock:
            return list(self._pending)


telemetry_writer = DebouncedWriter()
atexit.register(telemetry_writer.flush)

