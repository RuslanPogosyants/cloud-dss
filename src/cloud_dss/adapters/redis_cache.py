"""Redis JSON cache adapter with SCAN-based prefix invalidation and shared hit/miss counters."""

from __future__ import annotations

import json
from typing import Final

import redis.asyncio as aioredis

from cloud_dss.domain.value_objects import CacheStats

CACHE_HITS_KEY: Final[str] = "dss:stats:cache:hits"
CACHE_MISSES_KEY: Final[str] = "dss:stats:cache:misses"
CACHE_KEY_PREFIXES: Final[tuple[str, ...]] = ("payoff:", "catalog:", "run_analytics:")


class RedisCache:
    """Async Redis cache implementing AbstractCache using SCAN (never KEYS)."""

    def __init__(self, client: aioredis.Redis) -> None:
        self._client = client

    async def get_json(self, key: str) -> dict[str, object] | None:
        """Fetch JSON object by key and update hit/miss telemetry."""
        raw = await self._client.get(key)
        if raw is None:
            await self._client.incr(CACHE_MISSES_KEY)
            return None
        try:
            parsed: object = json.loads(raw)
        except json.JSONDecodeError:
            await self._client.incr(CACHE_MISSES_KEY)
            return None
        if not isinstance(parsed, dict):
            await self._client.incr(CACHE_MISSES_KEY)
            return None
        await self._client.incr(CACHE_HITS_KEY)
        return {str(k): v for k, v in parsed.items()}

    async def set_json(self, key: str, value: dict[str, object], ttl_seconds: int) -> None:
        """Store JSON object with explicit expiration TTL."""
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        await self._client.set(key, encoded, ex=ttl_seconds)

    async def delete_by_prefix(self, prefix: str) -> int:
        """Delete matching keys using incremental SCAN (strictly never KEYS)."""
        deleted = 0
        batch: list[str] = []
        async for key in self._client.scan_iter(match=f"{prefix}*", count=100):
            batch.append(str(key))
            if len(batch) >= 100:
                deleted += int(await self._client.delete(*batch))
                batch.clear()
        if batch:
            deleted += int(await self._client.delete(*batch))
        return deleted

    async def get_stats(self) -> CacheStats:
        """Return cache hits, misses, hit ratio, and active cached key count."""
        hits_raw = await self._client.get(CACHE_HITS_KEY)
        misses_raw = await self._client.get(CACHE_MISSES_KEY)
        hits = int(hits_raw) if hits_raw is not None else 0
        misses = int(misses_raw) if misses_raw is not None else 0
        total = hits + misses
        hit_ratio = (hits / total) if total > 0 else 0.0

        key_count = 0
        for prefix in CACHE_KEY_PREFIXES:
            async for _ in self._client.scan_iter(match=f"{prefix}*", count=100):
                key_count += 1
        return CacheStats(hits=hits, misses=misses, hit_ratio=hit_ratio, key_count=key_count)
