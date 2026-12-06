"""Session + pending-action storage. In-memory (single replica) or Redis (HA, multi-replica)."""

from __future__ import annotations

import json
import time
import uuid
from abc import ABC, abstractmethod
from typing import Any


class KVStore(ABC):
    @abstractmethod
    async def get(self, key: str) -> Any | None: ...

    @abstractmethod
    async def set(self, key: str, value: Any, ttl: int) -> None: ...

    @abstractmethod
    async def delete(self, key: str) -> None: ...

    @abstractmethod
    async def keys(self, prefix: str) -> list[str]: ...

    @abstractmethod
    async def incr(self, key: str, ttl: int) -> int:
        """Atomically increment a counter; the TTL is set when the key is created."""

    async def ping(self) -> bool:
        return True


class MemoryKV(KVStore):
    def __init__(self, max_items: int = 10000) -> None:
        self._data: dict[str, tuple[float, str]] = {}
        self.max_items = max_items

    def _evict(self) -> None:
        now = time.time()
        for k in [k for k, (exp, _) in self._data.items() if exp < now]:
            del self._data[k]
        while len(self._data) > self.max_items:
            oldest = min(self._data, key=lambda k: self._data[k][0])
            del self._data[oldest]

    async def get(self, key: str) -> Any | None:
        item = self._data.get(key)
        if not item or item[0] < time.time():
            return None
        return json.loads(item[1])

    async def set(self, key: str, value: Any, ttl: int) -> None:
        self._data[key] = (time.time() + ttl, json.dumps(value, default=str))
        if len(self._data) > self.max_items:
            self._evict()

    async def delete(self, key: str) -> None:
        self._data.pop(key, None)

    async def keys(self, prefix: str) -> list[str]:
        now = time.time()
        return [k for k, (exp, _) in self._data.items() if k.startswith(prefix) and exp >= now]

    async def incr(self, key: str, ttl: int) -> int:
        item = self._data.get(key)
        now = time.time()
        if not item or item[0] < now:
            self._data[key] = (now + ttl, "1")
            return 1
        value = int(item[1]) + 1
        self._data[key] = (item[0], str(value))
        return value


class RedisKV(KVStore):
    def __init__(self, url: str) -> None:
        import redis.asyncio as redis

        self.client = redis.from_url(url, decode_responses=True)

    async def get(self, key: str) -> Any | None:
        raw = await self.client.get(key)
        return json.loads(raw) if raw else None

    async def set(self, key: str, value: Any, ttl: int) -> None:
        await self.client.set(key, json.dumps(value, default=str), ex=ttl)

    async def delete(self, key: str) -> None:
        await self.client.delete(key)

    async def keys(self, prefix: str) -> list[str]:
        return [k async for k in self.client.scan_iter(match=f"{prefix}*", count=500)]

    async def incr(self, key: str, ttl: int) -> int:
        async with self.client.pipeline(transaction=True) as pipe:
            pipe.incr(key)
            pipe.expire(key, ttl, nx=True)
            value, _ = await pipe.execute()
        return int(value)

    async def ping(self) -> bool:
        try:
            return bool(await self.client.ping())
        except Exception:
            return False


class SessionStore:
    """Cache of the model-native conversation history, keyed by conversation id.

    Postgres holds the durable transcript; on a cache miss the API rebuilds history from it.
    """

    def __init__(self, kv: KVStore, ttl: int) -> None:
        self.kv, self.ttl = kv, ttl

    async def load(self, session_id: str, provider: str, model: str) -> list[dict[str, Any]]:
        data = await self.kv.get(f"session:{session_id}")
        # Native history is provider-specific: switching model starts a fresh thread.
        if not data or data.get("provider") != provider or data.get("model") != model:
            return []
        return data.get("history", [])

    async def save(self, session_id: str, provider: str, model: str, history: list[dict[str, Any]]) -> None:
        await self.kv.set(
            f"session:{session_id}",
            {"provider": provider, "model": model, "history": history, "updated": time.time()},
            self.ttl,
        )

    async def delete(self, session_id: str) -> None:
        await self.kv.delete(f"session:{session_id}")


class ActionStore:
    """Actions the agent proposed that need a human decision."""

    def __init__(self, kv: KVStore, ttl: int = 86400) -> None:
        self.kv, self.ttl = kv, ttl

    async def create(self, session_id: str, **fields: Any) -> dict[str, Any]:
        action = {
            "id": uuid.uuid4().hex[:12],
            "session_id": session_id,
            "status": "pending",
            "created": time.time(),
            **fields,
        }
        await self.kv.set(f"action:{action['id']}", action, self.ttl)
        return action

    async def get(self, action_id: str) -> dict[str, Any] | None:
        return await self.kv.get(f"action:{action_id}")

    async def update(self, action: dict[str, Any]) -> None:
        await self.kv.set(f"action:{action['id']}", action, self.ttl)

    async def list(self, status: str | None = None) -> list[dict[str, Any]]:
        out = []
        for key in await self.kv.keys("action:"):
            a = await self.kv.get(key)
            if a and (status is None or a["status"] == status):
                out.append(a)
        return sorted(out, key=lambda a: a["created"], reverse=True)


def build_kv(redis_url: str) -> KVStore:
    return RedisKV(redis_url) if redis_url else MemoryKV()
