import json
import socket
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from aws.callback import CallbackError, SecretToken, done_body, failed_body, send_callback
from aws.events import S3Record

TOKEN = "s3cr3t-token-value"
RECORD = S3Record(bucket="oversee-screenshots", key="assets/ab/cd/abcd.png", size=10, etag="e")
RESULT: Any = {
    "scores": {"code": 0.2, "doc": 0.6, "chat": 0.05, "email": 0.0, "web": 0.13, "other": 0.02},
    "top": "doc",
}


@dataclass
class Django:
    """A local HTTP server that answers every POST with a set status."""

    url: str
    status: int = 200
    delay: float = 0.0
    headers: dict[str, str] = field(default_factory=dict)
    requests: list[dict[str, Any]] = field(default_factory=list)


@pytest.fixture
def django() -> Iterator[Django]:
    state = Django(url="")

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers["Content-Length"])
            state.requests.append(
                {"path": self.path, "headers": dict(self.headers), "body": self.rfile.read(length)}
            )
            time.sleep(state.delay)
            self.send_response(state.status)
            for name, value in state.headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    state.url = f"http://127.0.0.1:{server.server_address[1]}/internal/classifications"
    # A short poll interval makes shutdown() quick; the default adds 0.5 s per test.
    thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
    thread.start()
    yield state
    server.shutdown()
    server.server_close()


def test_done_callback_sends_the_spec_body_with_the_token(django: Django) -> None:
    send_callback(django.url, TOKEN, done_body(RECORD, RESULT))
    [request] = django.requests
    assert request["path"] == "/internal/classifications"
    assert request["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert request["headers"]["Content-Type"] == "application/json"
    assert json.loads(request["body"]) == {
        "bucket": "oversee-screenshots",
        "key": "assets/ab/cd/abcd.png",
        "status": "done",
        "scores": RESULT["scores"],
        "top": "doc",
    }


def test_failed_callback_sends_the_error(django: Django) -> None:
    send_callback(django.url, TOKEN, failed_body(RECORD, "cannot read the image"))
    assert json.loads(django.requests[0]["body"]) == {
        "bucket": "oversee-screenshots",
        "key": "assets/ab/cd/abcd.png",
        "status": "failed",
        "error": "cannot read the image",
    }


@pytest.mark.parametrize("status", [200, 201, 204])
def test_any_2xx_is_delivered(django: Django, status: int) -> None:
    django.status = status
    send_callback(django.url, TOKEN, done_body(RECORD, RESULT))


@pytest.mark.parametrize("status", [400, 401, 404, 429, 500, 503])
def test_other_answers_raise(django: Django, status: int) -> None:
    django.status = status
    with pytest.raises(CallbackError, match=str(status)) as info:
        send_callback(django.url, TOKEN, done_body(RECORD, RESULT))
    assert TOKEN not in str(info.value)
    assert RECORD.key not in str(info.value)


def test_redirect_is_not_followed(django: Django) -> None:
    # Following it would send the token to wherever Location points.
    django.status = 302
    django.headers = {"Location": django.url + "/elsewhere"}
    with pytest.raises(CallbackError, match="302"):
        send_callback(django.url, TOKEN, done_body(RECORD, RESULT))
    assert len(django.requests) == 1


def test_timeout_raises(django: Django) -> None:
    django.delay = 1.0
    with pytest.raises(CallbackError, match="could not reach Django"):
        send_callback(django.url, TOKEN, done_body(RECORD, RESULT), timeout=0.2)


def test_unreachable_server_raises() -> None:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    # Nothing listens on the port now, so the connection is refused.
    with pytest.raises(CallbackError, match="could not reach Django"):
        send_callback(f"http://127.0.0.1:{port}/x", TOKEN, done_body(RECORD, RESULT))


@pytest.mark.parametrize(
    "url", ["http://django.example.com/internal/classifications", "ftp://127.0.0.1/x", "nope"]
)
def test_url_must_be_https(url: str) -> None:
    with pytest.raises(ValueError, match="https"):
        send_callback(url, TOKEN, done_body(RECORD, RESULT))


class FakeSecrets:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def get_secret_value(self, *, SecretId: str) -> dict[str, Any]:
        self.calls.append(SecretId)
        return {"SecretString": TOKEN}


def test_token_is_read_from_secrets_manager_once() -> None:
    secrets = FakeSecrets()
    token = SecretToken(secrets, "arn:aws:secretsmanager:eu-west-1:1:secret:cb")
    assert token.get() == TOKEN
    assert token.get() == TOKEN
    assert secrets.calls == ["arn:aws:secretsmanager:eu-west-1:1:secret:cb"]
