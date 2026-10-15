import json
from typing import Any

import pytest

from aws.events import S3Record
from aws.results import ResultSender, done_body, failed_body
from tests.aws.fakes import FakeClientError, FakeSQS

QUEUE_URL = "https://sqs.us-east-1.amazonaws.com/123456789012/oversee-classifier-results"
RECORD = S3Record(bucket="oversee-screenshots", key="assets/ab/cd/abcd.png", size=10, etag="e")
RESULT: Any = {
    "scores": {"code": 0.2, "doc": 0.6, "chat": 0.05, "email": 0.0, "web": 0.13, "other": 0.02},
    "top": "doc",
}


def test_done_body_is_the_spec_message() -> None:
    assert done_body(RECORD, RESULT) == {
        "bucket": "oversee-screenshots",
        "key": "assets/ab/cd/abcd.png",
        "status": "done",
        "scores": RESULT["scores"],
        "top": "doc",
    }


def test_failed_body_carries_the_error() -> None:
    assert failed_body(RECORD, "cannot read the image") == {
        "bucket": "oversee-screenshots",
        "key": "assets/ab/cd/abcd.png",
        "status": "failed",
        "error": "cannot read the image",
    }


def test_result_is_sent_to_the_queue_as_json() -> None:
    sqs = FakeSQS()
    ResultSender(sqs, QUEUE_URL)(done_body(RECORD, RESULT))
    [(url, message)] = sqs.sent
    assert url == QUEUE_URL
    assert json.loads(message) == done_body(RECORD, RESULT)


def test_failed_result_is_sent_too() -> None:
    sqs = FakeSQS()
    ResultSender(sqs, QUEUE_URL)(failed_body(RECORD, "object no longer exists in S3"))
    [(_, message)] = sqs.sent
    assert json.loads(message)["status"] == "failed"


def test_failed_send_raises_so_the_message_is_retried() -> None:
    sqs = FakeSQS(error=FakeClientError("AccessDenied"))
    with pytest.raises(FakeClientError):
        ResultSender(sqs, QUEUE_URL)(done_body(RECORD, RESULT))
