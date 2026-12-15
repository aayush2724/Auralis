from __future__ import annotations

import hashlib
import logging
import os
import secrets
from urllib.parse import urlsplit

import redis.asyncio as aioredis

logger = logging.getLogger("auralis.memory.cache")
_client: aioredis.Redis | None = None

def _get_client() -> aioredis.Redis:
    global _client
    if _client is None:
        redis_url = os.getenv("REDIS_URL", "").strip()
        parsed = urlsplit(redis_url)
        if parsed.scheme not in {"redis", "rediss"} or not parsed.password:
            raise RuntimeError("REDIS_URL must explicitly configure an authenticated Redis connection")
        _client = aioredis.from_url(
            redis_url, encoding="utf-8", decode_responses=True,
            socket_connect_timeout=2, socket_timeout=2,
        )
    return _client

_RATE_LIMIT_SCRIPT = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then redis.call('EXPIRE', KEYS[1], tonumber(ARGV[1])) end
return count
"""

async def allow_rate_limit(subject: str, limit: int, window_seconds: int = 60) -> bool:
    if not subject or not 1 <= limit <= 1000 or not 1 <= window_seconds <= 3600:
        raise ValueError("Invalid rate limit parameters")
    digest = hashlib.sha256(subject.encode("utf-8")).hexdigest()
    count = await _get_client().eval(
        _RATE_LIMIT_SCRIPT, 1, "auralis:rate:" + digest, window_seconds
    )
    return int(count) <= limit

async def issue_ws_ticket(token: str, ttl: int = 30) -> str:
    ticket = secrets.token_urlsafe(32)
    key = "auralis:ws-ticket:" + hashlib.sha256(ticket.encode()).hexdigest()
    stored = await _get_client().set(key, token, ex=ttl, nx=True)
    if not stored:
        raise RuntimeError("Could not reserve a one-time WebSocket ticket")
    return ticket

async def consume_ws_ticket(ticket: str) -> str | None:
    key = "auralis:ws-ticket:" + hashlib.sha256(ticket.encode()).hexdigest()
    return await _get_client().getdel(key)

async def get_cached(key: str) -> str | None:
    try:
        return await _get_client().get(key)
    except Exception:
        logger.warning("Redis cache read failed")
        return None

async def set_cached(key: str, value: str, ttl: int = 300) -> None:
    try:
        if ttl <= 0:
            raise ValueError("Cache TTL must be positive")
        await _get_client().set(key, value, ex=ttl)
    except Exception:
        logger.warning("Redis cache write failed")

async def delete_cached(key: str) -> None:
    try:
        await _get_client().delete(key)
    except Exception:
        logger.warning("Redis cache deletion failed")

async def flush_prefix(prefix: str) -> int:
    if os.getenv("ALLOW_CACHE_PURGE", "").lower() != "true":
        raise RuntimeError("Cache purge is disabled")
    if not prefix.startswith("auralis:"):
        raise ValueError("Cache purge prefix must be namespaced")
    deleted = 0
    client = _get_client()
    async for key in client.scan_iter(f"{prefix}*"):
        deleted += await client.delete(key)
    return deleted
