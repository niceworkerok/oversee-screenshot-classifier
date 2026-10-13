"""Check the built Lambda image before it is pushed (task A-10).

aws/buildspec.yml runs this inside the new image the way Lambda runs it: no
network, a read-only filesystem with only /tmp writable, and
AWS_LAMBDA_FUNCTION_NAME set, so importing the handler loads the model as
Lambda's init phase does. See specs/aws-pipeline/design.md section 7.

The file is mounted into the container for the check and is not part of the
image. Any failure exits non-zero, which fails the build and stops the push.
"""

from __future__ import annotations

import io
import json
import math
import os
from collections.abc import Mapping
from typing import Any

from PIL import Image

import screen_classifier

# Read before importing the handler, which loads the model when it is set.
_IN_LAMBDA_MODE = "AWS_LAMBDA_FUNCTION_NAME" in os.environ

import aws.handler as h  # noqa: E402  (loads the model here, as in Lambda's init phase)
from aws.callback import SecretToken  # noqa: E402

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

    def get_object(self, *, Bucket: str, Key: str) -> Mapping[str, Any]:
        require((Bucket, Key) == (BUCKET, KEY), "process() asked S3 for the wrong object")
        return {"Body": io.BytesIO(self._data)}


class _FakeSecrets:
    def get_secret_value(self, *, SecretId: str) -> Mapping[str, Any]:
        return {"SecretString": "container-check-token"}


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
    deps = h.Deps(
        settings=h.Settings("https://django.invalid/internal/classifications", "arn", "assets/"),
        s3=_FakeS3(data),
        token=SecretToken(_FakeSecrets(), "arn"),
        classify=screen_classifier.classify,
        send=lambda url, token, body: sent.append(body),
    )
    result = h.process(sqs_event(data), deps)
    require(result == {"batchItemFailures": []}, f"process() asked for a retry: {result}")
    require(len(sent) == 1, f"expected one callback, got {len(sent)}")
    body = sent[0]
    require(body["status"] == "done", f"callback status is {body['status']!r}, not 'done'")

    # NFR-A7: the same scores as calling the package directly on the same bytes.
    direct = screen_classifier.classify(data)
    require(body["top"] == direct["top"], "top category differs from a direct classify()")
    require(body["scores"].keys() == direct["scores"].keys(), "categories differ")
    for category, score in direct["scores"].items():
        require(
            math.isclose(body["scores"][category], score, abs_tol=1e-6),
            f"score for {category} differs from a direct classify()",
        )


def check_entry_point() -> None:
    # The real handler() builds boto3 clients from the environment. With an
    # empty batch it never calls AWS, so it needs no network or credentials.
    os.environ.setdefault("CALLBACK_URL", "https://django.invalid/internal/classifications")
    os.environ.setdefault(
        "CALLBACK_SECRET_ARN", "arn:aws:secretsmanager:us-east-1:000000000000:secret:check"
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
