"""
backend/utils/rate_limiter.py
=============================
Pluggable Rate Limiter Abstraction Layer for PrepAI.
Supports InMemoryRateLimiterBackend (default token-bucket) and prepared for Redis.
Accurately documents that in-memory mode is per-instance, while Redis is globally distributed.
"""
import os
import time
import logging
import threading
from abc import ABC, abstractmethod
from collections import defaultdict
from typing import Any, Dict

logger = logging.getLogger(__name__)


class RateLimiterBackend(ABC):
    """Abstract base class for rate limiting engines."""

    @abstractmethod
    def is_allowed(self, key: str) -> bool:
        """Determines if a request for the given key (e.g. IP or user_id) is permitted."""
        pass

    @abstractmethod
    def remaining(self, key: str) -> int:
        """Returns the number of remaining permitted requests for the key."""
        pass

    @abstractmethod
    def get_stats(self) -> Dict[str, Any]:
        """Returns rate limiter operational statistics."""
        pass


class InMemoryRateLimiterBackend(RateLimiterBackend):
    """
    Token-Bucket rate limiter maintained per process/instance.
    Each IP receives `capacity` tokens, refilling at `refill_rate` tokens per second.
    Thread-safe via internal lock.
    """

    def __init__(self, capacity: int = 60, refill_rate: float = 15.0, max_keys: int = 10000):
        self._capacity = capacity
        self._refill_rate = refill_rate
        self._max_keys = max_keys
        self._buckets: Dict[str, Dict[str, Any]] = defaultdict(self._new_bucket)
        self._lock = threading.Lock()

    def _new_bucket(self) -> Dict[str, Any]:
        return {"tokens": float(self._capacity), "last_refill": time.monotonic()}

    def _refill(self, bucket: Dict[str, Any]) -> None:
        now = time.monotonic()
        delta = now - bucket["last_refill"]
        bucket["tokens"] = min(
            float(self._capacity),
            bucket["tokens"] + delta * self._refill_rate
        )
        bucket["last_refill"] = now

    def _prune_if_needed(self) -> None:
        if len(self._buckets) <= self._max_keys:
            return
        now = time.monotonic()
        stale = [
            k for k, b in self._buckets.items()
            if (now - b["last_refill"]) > 300 and b["tokens"] >= float(self._capacity) * 0.99
        ]
        for k in stale:
            del self._buckets[k]
        while len(self._buckets) > self._max_keys:
            oldest_key = next(iter(self._buckets))
            del self._buckets[oldest_key]

    def is_allowed(self, key: str) -> bool:
        with self._lock:
            self._prune_if_needed()
            bucket = self._buckets[key]
            self._refill(bucket)
            if bucket["tokens"] >= 1.0:
                bucket["tokens"] -= 1.0
                return True
            return False

    def remaining(self, key: str) -> int:
        with self._lock:
            bucket = self._buckets[key]
            self._refill(bucket)
            return max(0, int(bucket["tokens"]))

    def get_stats(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "backend": "memory",
                "active_keys": len(self._buckets),
                "capacity": self._capacity,
                "refill_rate": self._refill_rate,
                "is_distributed": False,
                "scope_note": "Rate limits are enforced per backend replica instance.",
            }


class RedisRateLimiterBackend(RateLimiterBackend):
    """
    Distributed Redis-backed rate limiter for shared cluster limits.
    Falls back to in-memory if Redis is unavailable.
    """

    def __init__(self, redis_url: str, capacity: int = 60, refill_rate: float = 15.0):
        self.redis_url = redis_url
        self.capacity = capacity
        self.refill_rate = refill_rate
        self._allow_fallback = os.getenv("REDIS_ALLOW_FALLBACK", "false").lower() == "true"
        self._memory_fallback = InMemoryRateLimiterBackend(capacity, refill_rate)
        self._client = None

        try:
            import redis
            self._client = redis.from_url(redis_url, decode_responses=True)
            self._client.ping()
            logger.info("Connected to distributed Redis rate limiter.")
        except Exception as e:
            if not self._allow_fallback:
                logger.error(f"Redis rate limiter connection failed: {e}. Set REDIS_ALLOW_FALLBACK=true to allow in-memory fallback.")
                raise RuntimeError(f"FATAL: Redis rate limiter unavailable and REDIS_ALLOW_FALLBACK is disabled: {e}")
            logger.warning(f"Redis rate limiter init failed: {e}. Falling back to in-memory.")
            self._client = None

    def is_allowed(self, key: str) -> bool:
        if not self._client:
            return self._memory_fallback.is_allowed(key)
        try:
            redis_key = f"ratelimit:{key}"
            current = self._client.incr(redis_key)
            if current == 1:
                self._client.expire(redis_key, 60)
            return current <= self.capacity
        except Exception as e:
            logger.warning(f"Redis rate limiter check error: {e}")
            return self._memory_fallback.is_allowed(key)

    def remaining(self, key: str) -> int:
        if not self._client:
            return self._memory_fallback.remaining(key)
        try:
            redis_key = f"ratelimit:{key}"
            val = self._client.get(redis_key)
            used = int(val) if val else 0
            return max(0, self.capacity - used)
        except Exception:
            return self._memory_fallback.remaining(key)

    def get_stats(self) -> Dict[str, Any]:
        return {
            "backend": "redis",
            "capacity": self.capacity,
            "refill_rate": self.refill_rate,
            "is_distributed": True,
            "scope_note": "Rate limits are globally shared across all backend replicas via Redis.",
        }


def create_rate_limiter_backend(
    capacity_env: str = "RATE_LIMIT_CAPACITY",
    refill_env: str = "RATE_LIMIT_REFILL_RATE",
    default_capacity: str = "60",
    default_refill: str = "15.0",
) -> RateLimiterBackend:
    """Factory to instantiate the configured rate limiter backend."""
    backend_type = os.getenv("RATE_LIMIT_BACKEND", "memory").lower().strip()
    redis_url = os.getenv("REDIS_URL")

    capacity = int(os.getenv(capacity_env, default_capacity))
    refill_rate = float(os.getenv(refill_env, default_refill))

    if backend_type == "redis" and redis_url:
        return RedisRateLimiterBackend(redis_url, capacity, refill_rate)
    return InMemoryRateLimiterBackend(capacity, refill_rate)


# Singleton rate limiter backend instances
default_rate_limiter = create_rate_limiter_backend()
default_auth_rate_limiter = create_rate_limiter_backend(
    capacity_env="AUTH_RATE_LIMIT_CAPACITY",
    refill_env="AUTH_RATE_LIMIT_REFILL_RATE",
    default_capacity="10",
    default_refill="0.2",
)
