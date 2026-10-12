import json
from typing import Any

import pytest

from aws.events import S3Record, is_original_image, s3_records

PREFIX = "assets/"


def s3_entry(key: str, *, event_name: str = "ObjectCreated:Put") -> dict[str, Any]:
    return {
        "eventSource": "aws:s3",
        "eventName": event_name,
        "s3": {
            "bucket": {"name": "oversee-screenshots"},
            "object": {"key": key, "size": 1234, "eTag": "abc123"},
        },
    }


def sqs_message(body: Any) -> dict[str, Any]:
    return {"messageId": "m-1", "body": body if isinstance(body, str) else json.dumps(body)}


def test_one_record() -> None:
    message = sqs_message({"Records": [s3_entry("assets/ab/cd/abcd.png")]})
    assert s3_records(message) == [
        S3Record(
            bucket="oversee-screenshots", key="assets/ab/cd/abcd.png", size=1234, etag="abc123"
        )
    ]


def test_several_records_keep_their_order() -> None:
    keys = ["assets/a.png", "assets/b.webp", "assets/c.jpg"]
    message = sqs_message({"Records": [s3_entry(k) for k in keys]})
    assert [r.key for r in s3_records(message)] == keys


def test_url_encoded_key_is_decoded() -> None:
    # S3 sends "assets/my shot+1.png" as "assets/my+shot%2B1.png".
    message = sqs_message({"Records": [s3_entry("assets/my+shot%2B1.png")]})
    assert s3_records(message)[0].key == "assets/my shot+1.png"


def test_s3_test_event_gives_no_records() -> None:
    body = {
        "Service": "Amazon S3",
        "Event": "s3:TestEvent",
        "Time": "2026-10-12T00:00:00.000Z",
        "Bucket": "oversee-screenshots",
    }
    assert s3_records(sqs_message(body)) == []


@pytest.mark.parametrize(
    "body",
    ["not json", "[1, 2]", '{"Records": "nope"}', "{}"],
    ids=["not-json", "json-list", "records-not-a-list", "no-records"],
)
def test_message_that_is_not_an_s3_event_gives_no_records(body: str) -> None:
    assert s3_records(sqs_message(body)) == []


def test_message_without_a_body_gives_no_records() -> None:
    assert s3_records({"messageId": "m-1"}) == []


def test_records_from_another_source_or_event_are_skipped() -> None:
    other_source = s3_entry("assets/a.png") | {"eventSource": "aws:sns"}
    removed = s3_entry("assets/b.png", event_name="ObjectRemoved:Delete")
    kept = s3_entry("assets/c.png")
    message = sqs_message({"Records": [other_source, removed, kept]})
    assert [r.key for r in s3_records(message)] == ["assets/c.png"]


@pytest.mark.parametrize("suffix", [".png", ".jpg", ".jpeg", ".webp", ".bmp"])
def test_original_image_is_classified(suffix: str) -> None:
    assert is_original_image(f"assets/ab/cd/abcd{suffix}", PREFIX)


@pytest.mark.parametrize(
    "key",
    [
        "thumbs/ab/cd/abcd.webp",  # thumbnail
        "previews/ab/cd/abcd.webp",  # preview
        "assets/ab/cd/notes.txt",  # not an image
        "assets/ab/cd/abcd",  # no suffix
        "other/assets/abcd.png",  # prefix not at the start
    ],
)
def test_other_objects_are_skipped(key: str) -> None:
    assert not is_original_image(key, PREFIX)
