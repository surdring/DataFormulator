import time
import threading
from dataclasses import dataclass
from typing import Any, Dict, Hashable, Optional, Tuple


@dataclass
class CacheEntry:
    value: Any
    expires_at: float


_CACHE: Dict[Hashable, CacheEntry] = {}
_LOCK = threading.Lock()
_DEFAULT_TTL_SECONDS: float = 60.0


def make_cache_key(*parts: Hashable) -> Tuple[Hashable, ...]:
    """Build a hashable cache key from arbitrary hashable parts."""
    return parts


def get_cache_entry(key: Hashable) -> Optional[Any]:
    """Get a cached value if present and not expired, otherwise return None."""
    now = time.time()
    with _LOCK:
        entry = _CACHE.get(key)
        if entry is None:
            return None
        if entry.expires_at < now:
            _CACHE.pop(key, None)
            return None
        return entry.value


def set_cache_entry(key: Hashable, value: Any, ttl_seconds: Optional[float] = None) -> None:
    """Store a value in the cache with an optional TTL in seconds."""
    ttl = ttl_seconds if ttl_seconds is not None else _DEFAULT_TTL_SECONDS
    expires_at = time.time() + ttl
    with _LOCK:
        _CACHE[key] = CacheEntry(value=value, expires_at=expires_at)


def invalidate_cache_prefix(prefix: Tuple[Hashable, ...]) -> int:
    """Invalidate all entries whose key tuple starts with the given prefix.

    Returns the number of entries removed.
    """
    removed = 0
    with _LOCK:
        keys_to_delete = [
            k for k in list(_CACHE.keys())
            if isinstance(k, tuple) and k[: len(prefix)] == prefix
        ]
        for k in keys_to_delete:
            _CACHE.pop(k, None)
            removed += 1
    return removed


def clear_cache() -> None:
    """Clear all cached entries (mainly for testing)."""
    with _LOCK:
        _CACHE.clear()
