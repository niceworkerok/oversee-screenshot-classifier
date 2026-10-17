"""Lambda entry point: an SQS event in, results to the results queue out.

Each original is deleted from S3 once its result is sent (spec FR-A13). See
specs/aws-pipeline/design.md section 3.2. process() does the work and
takes its S3 client, classifier, and result sender as arguments, so the tests
run it with fakes. handler() is what Lambda calls; it builds the
real ones from the environment on first use.
"""

from __future__ import annotations

import hashlib
import logging
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

import screen_classifier
from aws.events import S3Record, is_original_image, s3_records
from aws.results import ResultSender, done_body, failed_body
from screen_classifier import (
    CONFIG_ENV_VAR,
    DEFAULT_CONFIG,
    ClassificationResult,
    ClassifierConfig,
    InvalidImageError,
    load_config,
)

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

# Spec section 5: larger objects are refused before download, as a bad image.
MAX_OBJECT_BYTES = 50 * 2**20


class TooLargeError(Exception):
    """The object is over the size limit. Retrying cannot help (FR-A4)."""


class MissingObjectError(Exception):
    """The object no longer exists in S3. Nothing is sent and nothing retried (FR-A4)."""


# Errors that retrying cannot fix: reported as a "failed" result (FR-A4).
# A missing object is handled on its own, because it sends nothing.
# Everything else hands the message back to the queue (FR-A5).
BAD_INPUT_ERRORS = (InvalidImageError, TooLargeError)


class _Body(Protocol):
    def read(self, amt: int | None = None) -> bytes: ...
    def close(self) -> None: ...


class S3Client(Protocol):
    """The two boto3 S3 client methods the handler uses."""

    def get_object(self, *, Bucket: str, Key: str) -> Mapping[str, Any]: ...
    def delete_object(self, *, Bucket: str, Key: str) -> Mapping[str, Any]: ...


def _s3_error_code(error: Exception) -> str | None:
    # botocore's ClientError carries the S3 code in .response["Error"]["Code"].
    response = getattr(error, "response", None)
    if not isinstance(response, dict):
        return None
    code = response.get("Error", {}).get("Code")
    return code if isinstance(code, str) else None


def read_object(client: S3Client, record: S3Record, max_bytes: int = MAX_OBJECT_BYTES) -> bytes:
    """The object's bytes, read into memory only (NFR-A4).

    The size in the event is checked first, so an oversized object is never
    downloaded. The read is capped as well, in case the event's size is wrong.
    A missing object raises MissingObjectError. Other S3 errors are passed on
    unchanged so the queue retries them (FR-A5).
    """
    if record.size > max_bytes:
        raise TooLargeError(f"object is {record.size} bytes, over the {max_bytes} byte limit")
    try:
        response = client.get_object(Bucket=record.bucket, Key=record.key)
    except Exception as e:
        if _s3_error_code(e) == "NoSuchKey":
            raise MissingObjectError("object no longer exists in S3") from None
        raise
    body: _Body = response["Body"]
    try:
        data = body.read(max_bytes + 1)
    finally:
        body.close()
    if len(data) > max_bytes:
        raise TooLargeError(f"object is over the {max_bytes} byte limit")
    return data


@dataclass(frozen=True)
class Settings:
    """The Lambda's environment variables (FR-A10)."""

    results_queue_url: str
    originals_prefix: str

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> Settings:
        names = ("RESULTS_QUEUE_URL", "ORIGINALS_PREFIX")
        missing = [name for name in names if not environ.get(name)]
        if missing:
            raise RuntimeError(f"missing environment variables: {', '.join(missing)}")
        return cls(
            results_queue_url=environ["RESULTS_QUEUE_URL"],
            originals_prefix=environ["ORIGINALS_PREFIX"],
        )


@dataclass(frozen=True)
class Deps:
    """Everything process() talks to, so tests can swap in fakes."""

    settings: Settings
    s3: S3Client
    classify: Callable[[bytes], ClassificationResult]
    send: Callable[[Mapping[str, Any]], None]
    # "<model id>@<revision>", put on every result (spec §6).
    model: str


def model_version(config: ClassifierConfig) -> str:
    """The model and its pinned revision, as results name it (spec §6)."""
    if config.revision is None:
        return config.model_id
    return f"{config.model_id}@{config.revision}"


def classifier_config(environ: Mapping[str, str]) -> ClassifierConfig:
    """The config screen_classifier.classify() uses, read the same way it reads it."""
    path = environ.get(CONFIG_ENV_VAR)
    return load_config(path) if path else DEFAULT_CONFIG


def process(event: Mapping[str, Any], deps: Deps) -> dict[str, list[dict[str, str]]]:
    """Classify each image in an SQS batch and return the messages to retry.

    Logs carry the message id, ETag, status, timing, and error type only,
    never the key or an error's text (NFR-A5).
    """
    failures: list[dict[str, str]] = []
    for message in event.get("Records", []):
        message_id = str(message.get("messageId", ""))
        try:
            for record in s3_records(message):
                if is_original_image(record.key, deps.settings.originals_prefix):
                    _classify_one(record, message_id, deps)
        except Exception as e:
            logger.warning("message=%s status=retry error=%s", message_id, type(e).__name__)
            failures.append({"itemIdentifier": message_id})
    return {"batchItemFailures": failures}


def _classify_one(record: S3Record, message_id: str, deps: Deps) -> None:
    started = time.monotonic()
    # Stays None only if the object is refused as too large before download.
    sha256: str | None = None
    try:
        data = read_object(deps.s3, record)
        sha256 = hashlib.sha256(data).hexdigest()
        body = done_body(record, sha256, deps.model, deps.classify(data))
    except MissingObjectError:
        # Already classified and deleted by an earlier run of the same event,
        # or deleted by Django first. A "failed" here could overwrite a good
        # "done" in Django, so nothing is sent (FR-A4).
        logger.info(
            "message=%s etag=%s status=missing seconds=%.2f",
            message_id,
            record.etag,
            time.monotonic() - started,
        )
        return
    except BAD_INPUT_ERRORS as e:
        body = failed_body(record, sha256, deps.model, str(e))
    # Raises if the results queue does not take it, so the message is retried,
    # including a "failed" result that did not get through. The image is still
    # there for the retry, because it is only deleted below.
    deps.send(body)
    deleted = delete_original(deps.s3, record, message_id)
    logger.info(
        "message=%s etag=%s status=%s deleted=%s seconds=%.2f",
        message_id,
        record.etag,
        body["status"],
        deleted,
        time.monotonic() - started,
    )


def delete_original(client: S3Client, record: S3Record, message_id: str) -> bool:
    """Remove a classified original from S3 (FR-A13). Returns whether it worked.

    Never raises. The result is already in the results queue, so retrying the
    message would only classify the image again; a leftover is removed by the
    bucket's lifecycle rule instead. The warning carries the error type only,
    because a boto3 error's text includes the key (NFR-A5).
    """
    try:
        client.delete_object(Bucket=record.bucket, Key=record.key)
    except Exception as e:
        logger.warning(
            "message=%s etag=%s delete=failed error=%s",
            message_id,
            record.etag,
            type(e).__name__,
        )
        return False
    return True


_deps: Deps | None = None


def _deps_from_env() -> Deps:
    # boto3 ships in the Lambda base image. It is imported here so the tests,
    # which never call this, do not need it.
    import boto3  # type: ignore[import-not-found,import-untyped,unused-ignore]

    settings = Settings.from_env(os.environ)
    return Deps(
        settings=settings,
        s3=boto3.client("s3"),
        classify=screen_classifier.classify,
        send=ResultSender(boto3.client("sqs"), settings.results_queue_url),
        model=model_version(classifier_config(os.environ)),
    )


def handler(event: dict[str, Any], context: object) -> dict[str, list[dict[str, str]]]:
    """The Lambda entry point (design section 3.3)."""
    global _deps
    if _deps is None:
        _deps = _deps_from_env()
    return process(event, _deps)


# Load the model during Lambda's init phase rather than in the first request
# (design section 3.4). Only inside Lambda, so importing this module in tests
# does not load the real model.
if "AWS_LAMBDA_FUNCTION_NAME" in os.environ:
    screen_classifier.warmup()
