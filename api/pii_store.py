"""Server-side PII mappings. Callers only receive an opaque id."""

from __future__ import annotations

import secrets
import threading
import time

# Expired ids are dropped first. A caller over the per-key cap loses that
# caller's oldest live map. Other callers stay put. A map that still does
# not fit is refused, so one flood cannot take another caller's id.
DEFAULT_MAX_ENTRIES = 1_024
DEFAULT_MAX_BYTES = 256 * 1024
DEFAULT_MAX_ENTRY_BYTES = 64 * 1024
DEFAULT_MAX_PER_KEY = 64


def mapping_nbytes(mapping: dict[str, str]) -> int:
    """UTF-8 size of every stored key and value."""
    return sum(
        len(key.encode("utf-8")) + len(value.encode("utf-8")) for key, value in mapping.items()
    )


class MappingStore:
    """Keep placeholder maps in memory until ``ttl_seconds`` elapses.

    The store is process-local. Ids are not shared across workers or replicas,
    and they disappear when the process restarts.

    Defaults are ``1024`` maps (``DEFAULT_MAX_ENTRIES``), ``262144`` UTF-8
    bytes in total (``DEFAULT_MAX_BYTES``), ``65536`` bytes for one map
    (``DEFAULT_MAX_ENTRY_BYTES``), and ``64`` maps for one caller
    (``DEFAULT_MAX_PER_KEY``).
    """

    def __init__(
        self,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        max_bytes: int = DEFAULT_MAX_BYTES,
        max_entry_bytes: int = DEFAULT_MAX_ENTRY_BYTES,
        max_per_key: int = DEFAULT_MAX_PER_KEY,
    ) -> None:
        """Set the entry-count, byte, and per-caller caps."""
        self.max_entries = max_entries
        self.max_bytes = max_bytes
        self.max_entry_bytes = max_entry_bytes
        self.max_per_key = max_per_key
        self._items: dict[str, tuple[float, dict[str, str], int, str, int]] = {}
        self._bytes = 0
        self._seq = 0
        self._lock = threading.Lock()

    def put(self, mapping: dict[str, str], ttl_seconds: float, caller: str = "local") -> str | None:
        """Store a non-empty map that fits. Otherwise return None."""
        if not mapping:
            return None
        stored = dict(mapping)
        size = mapping_nbytes(stored)
        if size > self.max_entry_bytes or size > self.max_bytes:
            return None
        token = secrets.token_urlsafe(32)
        now = time.monotonic()
        with self._lock:
            self._drop_expired(now, ttl_seconds)
            planned = self._plan_evictions(caller, size)
            if planned is None:
                return None
            for key in planned:
                self._drop(key)
            self._seq += 1
            self._items[token] = (now, stored, size, caller, self._seq)
            self._bytes += size
        return token

    def pop(self, token: str, ttl_seconds: float) -> dict[str, str] | None:
        """Return the map and delete it. A second pop is a miss."""
        now = time.monotonic()
        with self._lock:
            self._drop_expired(now, ttl_seconds)
            item = self._items.pop(token, None)
            if item is None:
                return None
            self._bytes -= item[2]
            return dict(item[1])

    def __len__(self) -> int:
        """Return the number of stored maps."""
        with self._lock:
            return len(self._items)

    @property
    def nbytes(self) -> int:
        """Return the UTF-8 bytes currently stored."""
        with self._lock:
            return self._bytes

    def clear(self) -> None:
        """Drop every stored map."""
        with self._lock:
            self._items.clear()
            self._bytes = 0

    def _drop_expired(self, now: float, ttl_seconds: float) -> None:
        expired = [
            key for key, (created, _, _, _, _) in self._items.items() if now - created > ttl_seconds
        ]
        for key in expired:
            self._drop(key)

    def _caller_count(self, caller: str) -> int:
        return sum(1 for item in self._items.values() if item[3] == caller)

    def _plan_evictions(self, caller: str, size: int) -> list[str] | None:
        """Return this caller's keys to drop, or None if the map still cannot fit."""
        caller_count = self._caller_count(caller)
        entry_count = len(self._items)
        byte_total = self._bytes
        if (
            caller_count < self.max_per_key
            and entry_count < self.max_entries
            and byte_total + size <= self.max_bytes
        ):
            return []
        candidates = sorted(
            (
                (created, seq, key, item_size)
                for key, (created, _, item_size, owner, seq) in self._items.items()
                if owner == caller
            )
        )
        planned: list[str] = []
        for _, _, key, item_size in candidates:
            planned.append(key)
            caller_count -= 1
            entry_count -= 1
            byte_total -= item_size
            if (
                caller_count < self.max_per_key
                and entry_count < self.max_entries
                and byte_total + size <= self.max_bytes
            ):
                return planned
        return None

    def _drop(self, key: str) -> None:
        _, _, size, _, _ = self._items.pop(key)
        self._bytes -= size
