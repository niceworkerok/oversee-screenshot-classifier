"""Test doubles for the AWS handler. They stand in for boto3, which the tests
never import."""

from __future__ import annotations

import io
from typing import Any


class NoSuchKey(Exception):
    """Stands in for botocore's NoSuchKey error."""


class FakeBody(io.BytesIO):
    """A StreamingBody stand-in that remembers the largest read it was asked for."""

    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self.requested: list[int | None] = []

    def read(self, amt: int | None = None) -> bytes:
        self.requested.append(amt)
        return super().read(amt)


class FakeS3:
    """An S3 client holding objects in a dict keyed by (bucket, key)."""

    def __init__(self, objects: dict[tuple[str, str], bytes] | None = None) -> None:
        self.objects = dict(objects or {})
        self.calls: list[tuple[str, str]] = []
        self.bodies: list[FakeBody] = []

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self.calls.append((Bucket, Key))
        try:
            data = self.objects[(Bucket, Key)]
        except KeyError:
            raise NoSuchKey(Key) from None
        body = FakeBody(data)
        self.bodies.append(body)
        return {"Body": body}
