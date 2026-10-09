"""Logging pipeline: request ids, the access line, and redaction.

Redaction has its own tests because it is a requirement rather than a
convenience: specs/spec.md NFR-8 forbids a secret, a token, or an image path
ever reaching a log, and a reviewer cannot be the mechanism that guarantees it.
"""

from __future__ import annotations

import json

import pytest
import structlog
from django.test import Client

from oversee.logging import REDACTED, REDACTED_PATH, SecretRedactor

JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJkZXZpY2UtMSJ9.c2lnbmF0dXJlLWhlcmU"


def redact(event: dict[str, object], **kwargs: object) -> dict[str, object]:
    return SecretRedactor(**kwargs)(None, "info", event)  # type: ignore[arg-type]


class TestSecretRedaction:
    @pytest.mark.parametrize(
        "key",
        [
            "token",
            "access_token",
            "refresh_token_hash",
            "password",
            "device_secret",
            "HTTP_AUTHORIZATION",
            "api_key",
            "session_key",
            "enrollment_code",
        ],
    )
    def test_sensitive_key_loses_its_value(self, key: str) -> None:
        assert redact({key: "super-secret-value"})[key] == REDACTED

    def test_jwt_is_stripped_from_any_string(self) -> None:
        result = redact({"message": f"rejected {JWT} on enrol"})
        assert JWT not in str(result)
        assert REDACTED in str(result["message"])

    def test_bearer_header_is_stripped(self) -> None:
        result = redact({"detail": "Authorization: Bearer abcdef1234567890xyz"})
        assert "abcdef1234567890xyz" not in str(result["detail"])

    def test_media_path_is_replaced(self) -> None:
        result = redact(
            {"path": "/var/lib/oversee/media/blobs/ab/cd/abcd.webp"},
            path_prefixes=["/var/lib/oversee/media"],
        )
        assert result["path"] == REDACTED_PATH

    def test_nested_values_are_scrubbed(self) -> None:
        result = redact({"device": {"id": "d1", "refresh_token": "leaky"}})
        assert result["device"] == {"id": "d1", "refresh_token": REDACTED}

    def test_sha256_digests_survive(self) -> None:
        """Digests identify blobs and uploads, and are logged deliberately."""
        digest = "a" * 64
        assert redact({"sha256": digest})["sha256"] == digest

    @pytest.mark.parametrize(
        "key", ["token_id", "access_token_id", "credential_pk", "policy_version"]
    )
    def test_identifiers_are_not_treated_as_secrets(self, key: str) -> None:
        """A primary key called token_id carries no secret, and redacting it
        removes the one field that makes a failed enrolment traceable."""
        assert redact({key: 42})[key] == 42

    def test_ordinary_values_are_untouched(self) -> None:
        event = {"route": "healthz", "status": 200, "latency_ms": 1.25}
        assert redact(dict(event)) == event


class TestRequestIdMiddleware:
    def test_response_carries_a_request_id(self, client: Client) -> None:
        response = client.get("/healthz")
        assert response.headers["X-Request-Id"]

    def test_valid_incoming_id_is_reused(self, client: Client) -> None:
        response = client.get("/healthz", headers={"X-Request-Id": "agent-capture-0001"})
        assert response.headers["X-Request-Id"] == "agent-capture-0001"

    @pytest.mark.parametrize(
        "bad_id",
        [
            "short",
            "has spaces in it",
            "newline\ninjected-log-line",
            "x" * 65,
            "semi;colon;separated",
        ],
    )
    def test_unsafe_incoming_id_is_replaced(self, client: Client, bad_id: str) -> None:
        response = client.get("/healthz", headers={"X-Request-Id": bad_id})
        assert response.headers["X-Request-Id"] != bad_id

    def test_access_line_records_route_status_and_latency(self, client: Client) -> None:
        with structlog.testing.capture_logs() as logs:
            client.get("/healthz")

        access_lines = [entry for entry in logs if entry["event"] == "http_request"]
        assert len(access_lines) == 1
        line = access_lines[0]
        assert line["route"] == "healthz"
        assert line["status"] == 200
        assert line["method"] == "GET"
        assert isinstance(line["latency_ms"], float)

    def test_access_line_carries_the_request_id(self, client: Client) -> None:
        with structlog.testing.capture_logs() as logs:
            client.get("/healthz", headers={"X-Request-Id": "trace-me-12345678"})

        line = next(entry for entry in logs if entry["event"] == "http_request")
        assert line["request_id"] == "trace-me-12345678"


def test_rendered_line_is_valid_json() -> None:
    """The configured pipeline must emit one parseable JSON object per line."""
    import logging as stdlib_logging

    from oversee.logging import shared_processors

    # add_logger_name reads logger.name, so this needs a real logger rather
    # than None.
    stdlib_logger = stdlib_logging.getLogger("oversee.test")

    event_dict: dict[str, object] = {"event": "example", "token": "leaky"}
    for processor in shared_processors():
        event_dict = processor(stdlib_logger, "info", event_dict)

    rendered = structlog.processors.JSONRenderer()(stdlib_logger, "info", event_dict)
    parsed = json.loads(rendered)
    assert parsed["event"] == "example"
    assert parsed["token"] == REDACTED
    assert parsed["level"] == "info"
    assert parsed["timestamp"].endswith("Z")
