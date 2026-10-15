"""A copy of each original screenshot in S3, for the classification pipeline.

The local blob store stays the source of truth: the review pages read from it,
and nothing here changes how a screenshot is stored or served. This only puts
a second copy of the original where the AWS classifier listens
(`server/ai/specs/aws-pipeline/`), and removes that copy when the screenshot is
deleted, so a picture a supervisor deleted does not live on in the bucket.

Off unless OVERSEE_S3_BUCKET is set. A server run without AWS behaves exactly
as before.

Only originals are copied, never thumbnails. Everything under the prefix with
an image suffix is classified, so a thumbnail there would be classified as a
second, smaller screenshot.

Keys and image paths are never logged (spec NFR-8). The digest is, because it
is how an upload is traced and it says nothing about what the image shows.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

import structlog
from django.conf import settings

from apps.common.blobstore import validate_digest

logger = structlog.get_logger("oversee.s3copy")


def is_enabled() -> bool:
    return bool(settings.OVERSEE_S3_BUCKET)


def key_for(digest: str) -> str:
    """Where the original lives in the bucket, fanned out like the local store."""
    validate_digest(digest)
    return f"{settings.OVERSEE_S3_PREFIX}{digest[:2]}/{digest[2:4]}/{digest}.webp"


@lru_cache(maxsize=1)
def _client() -> Any:
    """One client per process. boto3 clients are thread-safe and slow to build.

    Imported here so a server with no bucket configured never needs boto3 to
    start. Credentials come from boto3's usual places: AWS_ACCESS_KEY_ID and
    AWS_SECRET_ACCESS_KEY in the environment, or ~/.aws/credentials.
    """
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        region_name=settings.OVERSEE_S3_REGION,
        # Short timeouts: this runs inside an agent's upload request, and an
        # agent that waits a minute for a stuck S3 call is worse off than one
        # that is refused quickly and retries.
        config=Config(connect_timeout=5, read_timeout=15, retries={"max_attempts": 3}),
    )


def copy_original(data: bytes, digest: str) -> None:
    """Put the original in the bucket. Does nothing when no bucket is set.

    Raises on failure. The caller lets that fail the upload, so the agent keeps
    the screenshot and retries, rather than the bucket silently missing it.
    """
    if not is_enabled():
        return
    _client().put_object(
        Bucket=settings.OVERSEE_S3_BUCKET,
        Key=key_for(digest),
        Body=data,
        ContentType="image/webp",
    )
    logger.info("s3_copy_stored", sha256=digest)


def delete_original(digest: str) -> None:
    """Remove the bucket's copy. Does nothing when no bucket is set.

    Never raises. The local files are already gone by the time this runs, so
    failing here would report a delete as failed when it has happened; the
    warning is the record that a copy may have been left behind.
    """
    if not is_enabled():
        return
    try:
        _client().delete_object(Bucket=settings.OVERSEE_S3_BUCKET, Key=key_for(digest))
    except Exception as exc:
        logger.warning("s3_copy_delete_failed", sha256=digest, error_type=type(exc).__name__)
        return
    logger.info("s3_copy_deleted", sha256=digest)
