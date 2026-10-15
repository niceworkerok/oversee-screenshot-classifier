import io
import json
import logging
from collections.abc import Mapping
from typing import Any

import pytest
from PIL import Image

from aws.handler import Deps, Settings, process
from screen_classifier import DEFAULT_CONFIG, ScreenClassifier
from tests.aws.fakes import FakeClientError, FakeS3
from tests.fakes import FakeBackend

BUCKET = "oversee-screenshots"
KEY = "assets/ab/cd/secret-looking-key.png"
QUEUE_URL = "https://sqs.us-east-1.amazonaws.com/123456789012/oversee-classifier-results"
ROW = [0.2, 0.6, 0.05, 0.0, 0.13, 0.02]
SETTINGS = Settings(results_queue_url=QUEUE_URL, originals_prefix="assets/")


def png() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (32, 32), "white").save(buffer, format="PNG")
    return buffer.getvalue()


class FakeSender:
    """Records results. error makes every send raise it, like the queue being unreachable."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.sent: list[Mapping[str, Any]] = []

    def __call__(self, body: Mapping[str, Any]) -> None:
        self.sent.append(body)
        if self.error is not None:
            raise self.error


def make_deps(s3: FakeS3, sender: FakeSender) -> Deps:
    classifier = ScreenClassifier(DEFAULT_CONFIG, backend=FakeBackend(ROW))
    return Deps(
        settings=SETTINGS,
        s3=s3,
        classify=classifier.classify,
        send=sender,
    )


def s3_message(message_id: str, key: str, size: int = 100) -> dict[str, Any]:
    entry = {
        "eventSource": "aws:s3",
        "eventName": "ObjectCreated:Put",
        "s3": {
            "bucket": {"name": BUCKET},
            "object": {"key": key, "size": size, "eTag": "etag-" + message_id},
        },
    }
    return {"messageId": message_id, "body": json.dumps({"Records": [entry]})}


def event(*messages: dict[str, Any]) -> dict[str, Any]:
    return {"Records": list(messages)}


def test_empty_batch_has_no_failures() -> None:
    assert process(event(), make_deps(FakeS3(), FakeSender())) == {"batchItemFailures": []}


def test_image_is_classified_and_reported_as_done() -> None:
    sender = FakeSender()
    s3 = FakeS3({(BUCKET, KEY): png()})
    result = process(event(s3_message("m-1", KEY)), make_deps(s3, sender))
    assert result == {"batchItemFailures": []}
    [body] = sender.sent
    assert body["status"] == "done"
    assert (body["bucket"], body["key"]) == (BUCKET, KEY)
    assert body["top"] == "doc"
    assert body["scores"]["doc"] == pytest.approx(0.6)


def test_broken_image_is_reported_as_failed_and_not_retried() -> None:
    sender = FakeSender()
    s3 = FakeS3({(BUCKET, KEY): b"not an image"})
    assert process(event(s3_message("m-1", KEY)), make_deps(s3, sender)) == {
        "batchItemFailures": []
    }
    [body] = sender.sent
    assert body["status"] == "failed"
    assert body["error"]


def test_too_large_object_is_reported_as_failed_without_download() -> None:
    sender = FakeSender()
    s3 = FakeS3({(BUCKET, KEY): png()})
    result = process(event(s3_message("m-1", KEY, size=50 * 2**20 + 1)), make_deps(s3, sender))
    assert result == {"batchItemFailures": []}
    assert s3.calls == []
    assert sender.sent[0]["status"] == "failed"


def test_missing_object_is_reported_as_failed_and_not_retried() -> None:
    sender = FakeSender()
    result = process(event(s3_message("m-1", KEY)), make_deps(FakeS3(), sender))
    assert result == {"batchItemFailures": []}
    assert sender.sent[0]["status"] == "failed"


def test_other_s3_error_is_retried_without_a_result() -> None:
    sender = FakeSender()
    s3 = FakeS3(errors={(BUCKET, KEY): FakeClientError("AccessDenied")})
    result = process(event(s3_message("m-1", KEY)), make_deps(s3, sender))
    assert result == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}
    assert sender.sent == []


def test_failed_send_is_retried() -> None:
    sender = FakeSender(error=FakeClientError("ServiceUnavailable"))
    s3 = FakeS3({(BUCKET, KEY): png()})
    result = process(event(s3_message("m-1", KEY)), make_deps(s3, sender))
    assert result == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}


def test_failed_result_that_is_not_sent_is_retried() -> None:
    sender = FakeSender(error=FakeClientError("ServiceUnavailable"))
    result = process(event(s3_message("m-1", KEY)), make_deps(FakeS3(), sender))
    assert result == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}
    assert sender.sent[0]["status"] == "failed"


def test_other_objects_are_skipped() -> None:
    sender = FakeSender()
    s3 = FakeS3()
    messages = [s3_message("m-1", "thumbs/ab/cd/x.webp"), s3_message("m-2", "assets/notes.txt")]
    assert process(event(*messages), make_deps(s3, sender)) == {"batchItemFailures": []}
    assert s3.calls == []
    assert sender.sent == []


def test_only_the_failing_message_is_retried() -> None:
    other = "assets/ab/cd/other.png"
    s3 = FakeS3(
        objects={(BUCKET, KEY): png()},
        errors={(BUCKET, other): FakeClientError("SlowDown")},
    )
    sender = FakeSender()
    result = process(event(s3_message("m-1", KEY), s3_message("m-2", other)), make_deps(s3, sender))
    assert result == {"batchItemFailures": [{"itemIdentifier": "m-2"}]}
    assert len(sender.sent) == 1


def test_duplicate_event_gives_the_same_result() -> None:
    sender = FakeSender()
    deps = make_deps(FakeS3({(BUCKET, KEY): png()}), sender)
    process(event(s3_message("m-1", KEY)), deps)
    process(event(s3_message("m-1", KEY)), deps)
    assert len(sender.sent) == 2
    assert sender.sent[0] == sender.sent[1]


def test_logs_never_contain_the_key(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    # One run through each path: done, failed, retried by S3, retried by a failed send.
    s3 = FakeS3(
        objects={(BUCKET, KEY): png(), (BUCKET, KEY + ".bad.png"): b"broken"},
        errors={(BUCKET, KEY + ".denied.png"): FakeClientError(f"AccessDenied {KEY}")},
    )
    messages = [
        s3_message("m-1", KEY),
        s3_message("m-2", KEY + ".bad.png"),
        s3_message("m-3", KEY + ".denied.png"),
    ]
    process(event(*messages), make_deps(s3, FakeSender()))
    process(event(s3_message("m-4", KEY)), make_deps(s3, FakeSender(FakeClientError(KEY))))

    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "secret-looking-key" not in logged
    # What the logs may carry (NFR-A5) is there.
    for expected in ("message=m-1", "etag=etag-m-1", "status=done", "status=failed"):
        assert expected in logged
    assert "message=m-3 status=retry error=FakeClientError" in logged
    assert "message=m-4 status=retry error=FakeClientError" in logged


def test_settings_come_from_the_environment() -> None:
    environ = {"RESULTS_QUEUE_URL": QUEUE_URL, "ORIGINALS_PREFIX": "assets/"}
    assert Settings.from_env(environ) == SETTINGS


def test_missing_settings_are_named() -> None:
    with pytest.raises(RuntimeError, match="RESULTS_QUEUE_URL, ORIGINALS_PREFIX"):
        Settings.from_env({"ORIGINALS_PREFIX": ""})


def test_old_callback_settings_are_not_enough() -> None:
    environ = {"CALLBACK_URL": "https://x", "CALLBACK_SECRET_ARN": "arn", "ORIGINALS_PREFIX": "a/"}
    with pytest.raises(RuntimeError, match="RESULTS_QUEUE_URL"):
        Settings.from_env(environ)
