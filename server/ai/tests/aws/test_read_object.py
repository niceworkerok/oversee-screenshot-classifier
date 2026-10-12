import pytest

from aws.events import S3Record
from aws.handler import MissingObjectError, TooLargeError, read_object
from tests.aws.fakes import FakeClientError, FakeS3

BUCKET = "oversee-screenshots"
KEY = "assets/ab/cd/abcd.png"
LIMIT = 100


def record(size: int) -> S3Record:
    return S3Record(bucket=BUCKET, key=KEY, size=size, etag="abc123")


def test_normal_object_is_read_into_memory() -> None:
    s3 = FakeS3({(BUCKET, KEY): b"x" * 60})
    assert read_object(s3, record(60), max_bytes=LIMIT) == b"x" * 60
    assert s3.calls == [(BUCKET, KEY)]
    assert s3.bodies[0].closed


def test_object_exactly_at_the_limit_is_read() -> None:
    s3 = FakeS3({(BUCKET, KEY): b"x" * LIMIT})
    assert len(read_object(s3, record(LIMIT), max_bytes=LIMIT)) == LIMIT


def test_object_over_the_limit_is_refused_before_download() -> None:
    s3 = FakeS3({(BUCKET, KEY): b"x" * (LIMIT + 1)})
    with pytest.raises(TooLargeError):
        read_object(s3, record(LIMIT + 1), max_bytes=LIMIT)
    assert s3.calls == []


def test_read_is_capped_when_the_event_size_is_wrong() -> None:
    # The event says 10 bytes, but the object is far larger. Only one byte
    # past the limit is read before giving up.
    s3 = FakeS3({(BUCKET, KEY): b"x" * (LIMIT * 10)})
    with pytest.raises(TooLargeError):
        read_object(s3, record(10), max_bytes=LIMIT)
    assert s3.bodies[0].requested == [LIMIT + 1]
    assert s3.bodies[0].closed


def test_too_large_message_does_not_name_the_key() -> None:
    # The message goes into the "failed" callback and possibly the logs (NFR-A5).
    with pytest.raises(TooLargeError) as info:
        read_object(FakeS3(), record(LIMIT + 1), max_bytes=LIMIT)
    assert KEY not in str(info.value)


def test_missing_object_raises_missing_object_error() -> None:
    with pytest.raises(MissingObjectError) as info:
        read_object(FakeS3(), record(10), max_bytes=LIMIT)
    assert KEY not in str(info.value)


def test_other_s3_errors_are_passed_on() -> None:
    denied = FakeClientError("AccessDenied")
    with pytest.raises(FakeClientError) as info:
        read_object(FakeS3(errors={(BUCKET, KEY): denied}), record(10), max_bytes=LIMIT)
    assert info.value is denied


def test_default_limit_is_50_mb() -> None:
    with pytest.raises(TooLargeError):
        read_object(FakeS3(), record(50 * 2**20 + 1))
