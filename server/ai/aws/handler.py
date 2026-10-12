"""Lambda entry point: an SQS event in, callbacks to Django out.

See specs/aws-pipeline/design.md section 3.2. The handler steps arrive in
tasks A-05 to A-08; reading from S3 is task A-06.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from aws.events import S3Record

# Spec section 5: larger objects are refused before download, as a bad image.
MAX_OBJECT_BYTES = 50 * 2**20


class TooLargeError(Exception):
    """The object is over the size limit. Retrying cannot help (FR-A4)."""


class _Body(Protocol):
    def read(self, amt: int | None = None) -> bytes: ...
    def close(self) -> None: ...


class S3Client(Protocol):
    """The one boto3 S3 client method the handler uses."""

    def get_object(self, *, Bucket: str, Key: str) -> Mapping[str, Any]: ...


def read_object(client: S3Client, record: S3Record, max_bytes: int = MAX_OBJECT_BYTES) -> bytes:
    """The object's bytes, read into memory only (NFR-A4).

    The size in the event is checked first, so an oversized object is never
    downloaded. The read is capped as well, in case the event's size is wrong.
    Errors from S3 itself, such as a missing object, are passed on unchanged
    so the queue retries them (FR-A5).
    """
    if record.size > max_bytes:
        raise TooLargeError(f"object is {record.size} bytes, over the {max_bytes} byte limit")
    body: _Body = client.get_object(Bucket=record.bucket, Key=record.key)["Body"]
    try:
        data = body.read(max_bytes + 1)
    finally:
        body.close()
    if len(data) > max_bytes:
        raise TooLargeError(f"object is over the {max_bytes} byte limit")
    return data


def handler(event: dict[str, Any], context: object) -> dict[str, list[dict[str, str]]]:
    """Process one SQS batch and return the messages SQS should retry."""
    failures: list[dict[str, str]] = []
    return {"batchItemFailures": failures}
