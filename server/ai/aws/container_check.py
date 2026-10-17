"""Check the built Lambda image before it is pushed (task A-10).

aws/buildspec.yml runs this inside the new image the way Lambda runs it: no
network, a read-only filesystem with only /tmp writable, and
AWS_LAMBDA_FUNCTION_NAME set, so importing the handler loads the model as
Lambda's init phase does. It also checks the original is deleted once its
result is sent (spec FR-A13). See specs/aws-pipeline/design.md section 7.

The file is mounted into the container for the check and is not part of the
image. Any failure exits non-zero, which fails the build and stops the push.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
from collections.abc import Mapping
from typing import Any

from PIL import Image

import screen_classifier

# Read before importing the handler, which loads the model when it is set.
_IN_LAMBDA_MODE = "AWS_LAMBDA_FUNCTION_NAME" in os.environ

import aws.handler as h  # noqa: E402  (loads the model here, as in Lambda's init phase)

BUCKET = "oversee-screenshots"
KEY = "assets/ab/cd/shot.png"


class CheckFailed(Exception):
    pass


def require(condition: bool, message: str) -> None:
    # Not assert, which python -O would skip.
    if not condition:
        raise CheckFailed(message)


class _FakeS3:
    def __init__(self, data: bytes) -> None:
        self._data = data
        self.deleted: list[tuple[str, str]] = []

    def get_object(self, *, Bucket: str, Key: str) -> Mapping[str, Any]:
        require((Bucket, Key) == (BUCKET, KEY), "process() asked S3 for the wrong object")
        return {"Body": io.BytesIO(self._data)}

    def delete_object(self, *, Bucket: str, Key: str) -> Mapping[str, Any]:
        self.deleted.append((Bucket, Key))
        return {}


def drawn_screen() -> bytes:
    """A 1280x720 PNG of a plain screen. No real screenshot is ever used."""
    buffer = io.BytesIO()
    Image.new("RGB", (1280, 720), (0, 90, 160)).save(buffer, format="PNG")
    return buffer.getvalue()


def sqs_event(data: bytes) -> dict[str, Any]:
    record = {
        "eventSource": "aws:s3",
        "eventName": "ObjectCreated:Put",
        "s3": {
            "bucket": {"name": BUCKET},
            "object": {"key": KEY, "size": len(data), "eTag": "container-check"},
        },
    }
    return {"Records": [{"messageId": "m-1", "body": json.dumps({"Records": [record]})}]}


def check_model_loaded_at_import() -> None:
    require(_IN_LAMBDA_MODE, "AWS_LAMBDA_FUNCTION_NAME is not set, so this checks nothing")
    require(
        screen_classifier._default is not None,
        "importing aws.handler did not load the model",
    )


def check_process_classifies() -> None:
    data = drawn_screen()
    sent: list[Mapping[str, Any]] = []
    s3 = _FakeS3(data)
    deps = h.Deps(
        settings=h.Settings("https://sqs.invalid/results", "assets/"),
        s3=s3,
        classify=screen_classifier.classify,
        send=sent.append,
        model=h.model_version(h.classifier_config(os.environ)),
    )
    result = h.process(sqs_event(data), deps)
    require(result == {"batchItemFailures": []}, f"process() asked for a retry: {result}")
    require(len(sent) == 1, f"expected one result, got {len(sent)}")
    body = sent[0]
    require(body["status"] == "done", f"result status is {body['status']!r}, not 'done'")
    # Spec §6: which image (its fingerprint) and which model, on every result.
    require(body["sha256"] == hashlib.sha256(data).hexdigest(), "sha256 is not the image's")
    pinned = screen_classifier.DEFAULT_CONFIG
    require(
        body["model"] == f"{pinned.model_id}@{pinned.revision}",
        f"model is {body['model']!r}, not the pinned model",
    )
    stamp = body["classified_at"]
    require(
        isinstance(stamp, str)
        and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", stamp) is not None,
        f"classified_at is {stamp!r}, not a UTC time like 2026-10-17T14:03:12Z",
    )
    # FR-A13: the original is deleted once its result is sent.
    require(s3.deleted == [(BUCKET, KEY)], f"expected the original deleted, got {s3.deleted}")

    # NFR-A7: the same scores as calling the package directly on the same bytes.
    direct = screen_classifier.classify(data)
    require("top" not in body, "the result still carries 'top'; Django works it out (spec §6)")
    require(body["scores"].keys() == direct["scores"].keys(), "categories differ")
    for category, score in direct["scores"].items():
        require(
            math.isclose(body["scores"][category], score, abs_tol=1e-6),
            f"score for {category} differs from a direct classify()",
        )


def check_entry_point() -> None:
    # The real handler() builds boto3 clients from the environment. With an
    # empty batch it never calls AWS, so it needs no network or credentials.
    os.environ.setdefault(
        "RESULTS_QUEUE_URL", "https://sqs.us-east-1.amazonaws.com/000000000000/check-results"
    )
    os.environ.setdefault("ORIGINALS_PREFIX", "assets/")
    os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
    result = h.handler({"Records": []}, None)
    require(result == {"batchItemFailures": []}, f"handler() returned {result}")


def main() -> int:
    try:
        check_model_loaded_at_import()
        check_process_classifies()
        check_entry_point()
    except CheckFailed as e:
        print(f"container check failed: {e}")
        return 1
    print("container check passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
