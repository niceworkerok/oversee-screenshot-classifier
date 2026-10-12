"""Send a classification result to Django, with the token and a timeout.

See specs/aws-pipeline/design.md section 4 and spec section 6. Only a 2xx
answer counts as delivered. Anything else raises CallbackError, and the
handler hands the message back to the queue to retry (FR-A5).
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import Any, Protocol
from urllib.parse import urlsplit

from aws.events import S3Record
from screen_classifier import ClassificationResult

TIMEOUT_SECONDS = 10.0

# Plain HTTP is allowed only to this machine, where it cannot be overheard.
# It lets the tests use a local server; everywhere else is HTTPS (NFR-A6).
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


class CallbackError(Exception):
    """Django did not accept the callback. The message should be retried."""


class SecretsClient(Protocol):
    """The one boto3 Secrets Manager client method used here."""

    def get_secret_value(self, *, SecretId: str) -> Mapping[str, Any]: ...


class SecretToken:
    """The callback token, read from Secrets Manager once per Lambda copy."""

    def __init__(self, client: SecretsClient, secret_id: str) -> None:
        self._client = client
        self._secret_id = secret_id
        self._token: str | None = None

    def get(self) -> str:
        if self._token is None:
            token: str = self._client.get_secret_value(SecretId=self._secret_id)["SecretString"]
            self._token = token
        return self._token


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


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # urllib would follow a redirect carrying the Authorization header, which
    # could hand the token to another host. A redirect is treated as an error.
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def send_callback(
    url: str, token: str, body: Mapping[str, Any], timeout: float = TIMEOUT_SECONDS
) -> None:
    """POST body to Django as JSON. Raises CallbackError unless Django answers 2xx.

    Error messages carry the status code or the kind of network error, never
    the token or the object key (NFR-A5).
    """
    parts = urlsplit(url)
    if parts.scheme != "https" and not (
        parts.scheme == "http" and parts.hostname in _LOOPBACK_HOSTS
    ):
        raise ValueError("the callback URL must use https")

    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with _opener.open(request, timeout=timeout) as response:
            status = response.status
    except urllib.error.HTTPError as e:
        raise CallbackError(f"Django answered {e.code}") from None
    except (urllib.error.URLError, OSError) as e:
        reason = e.reason if isinstance(e, urllib.error.URLError) else e
        raise CallbackError(f"could not reach Django: {type(reason).__name__}") from None
    if not 200 <= status < 300:
        raise CallbackError(f"Django answered {status}")
