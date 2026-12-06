"""Blob storage: S3 in production (SeaweedFS locally), in-memory for tests."""

from __future__ import annotations

import asyncio
import time
from abc import ABC, abstractmethod

from app.config import Settings


class BlobStore(ABC):
    @abstractmethod
    async def put(self, key: str, data: bytes, content_type: str) -> None: ...

    @abstractmethod
    async def get(self, key: str) -> bytes: ...

    @abstractmethod
    async def delete(self, key: str) -> None: ...

    async def healthy(self) -> bool:
        return True


class MemoryBlobStore(BlobStore):
    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        self.objects[key] = (data, content_type)

    async def get(self, key: str) -> bytes:
        return self.objects[key][0]

    async def delete(self, key: str) -> None:
        self.objects.pop(key, None)


class S3BlobStore(BlobStore):
    """boto3 is synchronous; calls run in a worker thread."""

    def __init__(self, bucket: str, region: str, endpoint_url: str = "") -> None:
        import boto3
        from botocore.config import Config

        self.bucket = bucket
        self.client = boto3.client(
            "s3",
            region_name=region,
            endpoint_url=endpoint_url or None,
            config=Config(
                retries={"max_attempts": 3, "mode": "standard"},
                s3={"addressing_style": "path"} if endpoint_url else {},
            ),
        )
        self._health: tuple[float, bool] = (0.0, False)

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        # Encryption at rest comes from the bucket's default encryption (AWS applies SSE-S3 to all
        # new objects); not sent per request so S3-compatible local stores work too.
        await asyncio.to_thread(
            self.client.put_object, Bucket=self.bucket, Key=key, Body=data, ContentType=content_type
        )

    async def get(self, key: str) -> bytes:
        obj = await asyncio.to_thread(self.client.get_object, Bucket=self.bucket, Key=key)
        return await asyncio.to_thread(obj["Body"].read)

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self.client.delete_object, Bucket=self.bucket, Key=key)

    async def healthy(self) -> bool:
        checked_at, ok = self._health
        if time.time() - checked_at < 30:
            return ok
        try:
            await asyncio.to_thread(self.client.head_bucket, Bucket=self.bucket)
            ok = True
        except Exception:
            ok = False
        self._health = (time.time(), ok)
        return ok


def build_blob_store(settings: Settings) -> BlobStore | None:
    """None when no bucket is configured: uploads are then disabled (chat still works)."""
    if not settings.s3_bucket:
        return None
    return S3BlobStore(settings.s3_bucket, settings.s3_region, settings.s3_endpoint_url)
