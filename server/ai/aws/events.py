"""Turn an SQS message into (bucket, key) records.

See specs/aws-pipeline/design.md section 3.2 and spec section 5. Nothing here
reads from S3; it only unpacks the event that names the object.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote_plus

IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".bmp")


@dataclass(frozen=True)
class S3Record:
    """One "object created" notice from S3."""

    bucket: str
    key: str
    size: int
    etag: str


def s3_records(message: dict[str, Any]) -> list[S3Record]:
    """The S3 "object created" records inside one SQS message.

    A message that is not an S3 event, such as the s3:TestEvent S3 sends when
    the notification is first set up, gives no records rather than an error,
    because retrying it could never help.
    """
    try:
        body = json.loads(message["body"])
    except (KeyError, TypeError, ValueError):
        return []
    if not isinstance(body, dict) or not isinstance(body.get("Records"), list):
        return []

    records = []
    for entry in body["Records"]:
        if entry.get("eventSource") != "aws:s3":
            continue
        if not str(entry.get("eventName", "")).startswith("ObjectCreated:"):
            continue
        s3 = entry["s3"]
        records.append(
            S3Record(
                bucket=s3["bucket"]["name"],
                # S3 URL-encodes keys in events, and a space arrives as "+".
                key=unquote_plus(s3["object"]["key"]),
                size=int(s3["object"].get("size", 0)),
                etag=s3["object"].get("eTag", ""),
            )
        )
    return records


def is_original_image(key: str, prefix: str) -> bool:
    """True for a key under the originals prefix with an image suffix (FR-A7)."""
    return key.startswith(prefix) and key.endswith(IMAGE_SUFFIXES)
