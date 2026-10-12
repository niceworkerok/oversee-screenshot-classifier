"""Test doubles for the AWS handler. They stand in for boto3, which the tests
never import."""

from __future__ import annotations

import io
from collections.abc import Mapping
from typing import Any


class FakeClientError(Exception):
    """Stands in for botocore's ClientError, which carries the S3 error code
    in .response["Error"]["Code"]."""

    def __init__(self, code: str) -> None:
        super().__init__(f"An error occurred ({code}) when calling the GetObject operation")
        self.response = {"Error": {"Code": code}}


class FakeBody(io.BytesIO):
    """A StreamingBody stand-in that remembers the largest read it was asked for."""

    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self.requested: list[int | None] = []

    def read(self, amt: int | None = None) -> bytes:
        self.requested.append(amt)
        return super().read(amt)


class FakeS3:
    """An S3 client holding objects in a dict keyed by (bucket, key).

    A missing object raises NoSuchKey, as S3 does when the caller may list the
    bucket. errors makes a key raise a chosen error instead.
    """

    def __init__(
        self,
        objects: dict[tuple[str, str], bytes] | None = None,
        errors: Mapping[tuple[str, str], Exception] | None = None,
    ) -> None:
        self.objects = dict(objects or {})
        self.errors = dict(errors or {})
        self.calls: list[tuple[str, str]] = []
        self.bodies: list[FakeBody] = []

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self.calls.append((Bucket, Key))
        if (Bucket, Key) in self.errors:
            raise self.errors[(Bucket, Key)]
        if (Bucket, Key) not in self.objects:
            raise FakeClientError("NoSuchKey")
        body = FakeBody(self.objects[(Bucket, Key)])
        self.bodies.append(body)
        return {"Body": body}
