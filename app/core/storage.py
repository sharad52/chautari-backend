"""Files in an S3 bucket: MinIO in development, any S3-compatible service elsewhere.

Anyone can read a file under `media/` whose address they know; nobody can list the
bucket. Addresses hold a random key and a file never changes, so browsers and a CDN may
keep it for good.
"""

import asyncio
import json
from contextlib import AbstractAsyncContextManager
from typing import Any

from aiobotocore.config import AioConfig
from aiobotocore.session import get_session
from botocore.exceptions import ClientError

from app.core.config import Settings

PUBLIC_PREFIX = "media/"
CACHE_FOREVER = "public, max-age=31536000, immutable"


class Storage:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._bucket = settings.s3_bucket
        self._public_url = settings.s3_public_url.rstrip("/")
        self._lock = asyncio.Lock()
        self._context: AbstractAsyncContextManager[Any] | None = None
        self._client: Any = None

    async def _s3(self) -> Any:
        """The client, made at first use: making one reads files and takes a moment."""
        async with self._lock:
            if self._client is None:
                settings = self._settings
                self._context = get_session().create_client(
                    "s3",
                    region_name=settings.s3_region,
                    endpoint_url=settings.s3_endpoint_url,
                    aws_access_key_id=settings.s3_access_key_id.get_secret_value(),
                    aws_secret_access_key=settings.s3_secret_access_key.get_secret_value(),
                    config=AioConfig(
                        connect_timeout=3,
                        read_timeout=8,
                        retries={"max_attempts": 2},
                        # MinIO answers on http://host/bucket, not http://bucket.host.
                        s3={"addressing_style": "path" if settings.s3_endpoint_url else "auto"},
                    ),
                )
                self._client = await self._context.__aenter__()
            return self._client

    async def close(self) -> None:
        if self._context is not None:
            await self._context.__aexit__(None, None, None)
        self._context = self._client = None

    def url(self, key: str) -> str:
        return f"{self._public_url}/{key}"

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        client = await self._s3()
        await client.put_object(
            Bucket=self._bucket,
            Key=key,
            Body=data,
            ContentType=content_type,
            CacheControl=CACHE_FOREVER,
        )

    async def delete(self, key: str) -> None:
        """Deleting a file that is not there is not an error."""
        client = await self._s3()
        await client.delete_object(Bucket=self._bucket, Key=key)

    async def ensure_bucket(self) -> None:
        """Create the bucket if needed and let anyone read files under `media/`."""
        client = await self._s3()
        try:
            await client.head_bucket(Bucket=self._bucket)
        except ClientError as error:
            if error.response["ResponseMetadata"]["HTTPStatusCode"] != 404:
                raise
            region = self._settings.s3_region
            # us-east-1 is the default and may not be named.
            place = (
                {}
                if region == "us-east-1"
                else {"CreateBucketConfiguration": {"LocationConstraint": region}}
            )
            await client.create_bucket(Bucket=self._bucket, **place)
        statement = {
            "Effect": "Allow",
            "Principal": {"AWS": ["*"]},
            "Action": ["s3:GetObject"],
            "Resource": [f"arn:aws:s3:::{self._bucket}/{PUBLIC_PREFIX}*"],
        }
        policy = {"Version": "2012-10-17", "Statement": [statement]}
        await client.put_bucket_policy(Bucket=self._bucket, Policy=json.dumps(policy))
