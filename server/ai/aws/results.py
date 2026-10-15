"""Put a classification result in the results queue, for Django to fetch.

See specs/aws-pipeline/design.md section 4 and spec section 6. Django runs in
a private network that AWS cannot reach, so the Lambda never calls it; Django
receives from the queue instead. A failed send raises whatever the SQS client
raised, and the handler hands the message back to the input queue (FR-A5).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, Protocol

from aws.events import S3Record
from screen_classifier import ClassificationResult


class SQSClient(Protocol):
    """The one boto3 SQS client method used here."""

    def send_message(self, *, QueueUrl: str, MessageBody: str) -> Mapping[str, Any]: ...


def done_body(record: S3Record, result: ClassificationResult) -> dict[str, Any]:
    return {
        "bucket": record.bucket,
        "key": record.key,
        "status": "done",
        "scores": result["scores"],
        "top": result["top"],
    }


def failed_body(record: S3Record, error: str) -> dict[str, Any]:
    return {"bucket": record.bucket, "key": record.key, "status": "failed", "error": error}


class ResultSender:
    """Sends each result body to one queue as a JSON message."""

    def __init__(self, client: SQSClient, queue_url: str) -> None:
        self._client = client
        self._queue_url = queue_url

    def __call__(self, body: Mapping[str, Any]) -> None:
        self._client.send_message(QueueUrl=self._queue_url, MessageBody=json.dumps(body))
