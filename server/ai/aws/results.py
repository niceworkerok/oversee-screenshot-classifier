"""Put a classification result in the results queue, for delivery to Django.

See specs/aws-pipeline/design.md section 4 and spec section 6. The Lambda never
calls Django itself: an EventBridge Pipe takes each result from the queue and
posts it to Django, so a slow or stopped Django never makes an image be
classified again. A failed send raises whatever the SQS client raised, and the
handler hands the message back to the input queue (FR-A5).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any, Protocol

from aws.events import S3Record
from screen_classifier import ClassificationResult


class SQSClient(Protocol):
    """The one boto3 SQS client method used here."""

    def send_message(self, *, QueueUrl: str, MessageBody: str) -> Mapping[str, Any]: ...


def done_body(
    record: S3Record, sha256: str, model: str, result: ClassificationResult
) -> dict[str, Any]:
    return {
        **_identity(record, sha256, model),
        "status": "done",
        # No "top": Django works it out from the scores (spec §6).
        "scores": result["scores"],
    }


def failed_body(record: S3Record, sha256: str | None, model: str, error: str) -> dict[str, Any]:
    """sha256 is None only for an object refused as too large, which was never read."""
    return {**_identity(record, sha256, model), "status": "failed", "error": error}


def _identity(record: S3Record, sha256: str | None, model: str) -> dict[str, Any]:
    # Which image, which model, and when, on every result (spec §6). sha256 is
    # the fingerprint Django already uses for the stored image.
    return {
        "bucket": record.bucket,
        "key": record.key,
        "sha256": sha256,
        "model": model,
        "classified_at": _utc_now(),
    }


def _utc_now() -> str:
    """Now in UTC, to the second, as "2026-10-17T14:03:12Z" (spec §6)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class ResultSender:
    """Sends each result body to one queue as a JSON message."""

    def __init__(self, client: SQSClient, queue_url: str) -> None:
        self._client = client
        self._queue_url = queue_url

    def __call__(self, body: Mapping[str, Any]) -> None:
        self._client.send_message(QueueUrl=self._queue_url, MessageBody=json.dumps(body))
