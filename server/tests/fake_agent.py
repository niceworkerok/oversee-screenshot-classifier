"""A stand-in for the Windows agent, driving the real HTTP surface.

This exists because the C# agent does not. Until it does, the only way to know
that enrolment, consent, uploads, intervals and heartbeats fit together as a
*sequence* is to have something walk the sequence, and unit tests that call one
endpoint each cannot show that. The order matters: a device enrols into
`pending_consent` and every capture is refused until it has acknowledged the
notice, so a harness that skipped consent would pass while the real agent
failed.

It talks to the endpoints rather than to the services underneath. That is the
whole point. A harness calling `store_capture` directly would prove the
database works and say nothing about the contract the C# client has to
implement — the multipart field names, the digest header, the status codes it
branches on.

Two deliberate limits. It holds no privileged knowledge: it is given an
enrolment code, exactly as a real agent is, and everything else it learns from
responses. And it keeps its own clock, so a test can skew it and watch the
server notice, rather than the harness and the server sharing one notion of
now.
"""

from __future__ import annotations

import hashlib
import io
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from rest_framework.test import APIClient


class Transport(Protocol):
    """How the harness reaches the server.

    A seam (specs/constitution.md P9). The in-process implementation below is
    what the test suite uses; the acceptance script in V26 needs the same
    sequence over a real socket, and implements this against `requests`.
    """

    def post(self, path: str, body: Any, *, fmt: str = "json") -> Any: ...

    def get(self, path: str, headers: dict[str, str] | None = None) -> Any: ...

    def put(self, path: str, body: Any, *, fmt: str = "json") -> Any: ...

    def set_token(self, token: str) -> None: ...


class DjangoTestTransport:
    """Reaches the views through Django's test client, in process.

    No socket and no server process, so the suite stays fast and a failure
    points at a line of application code rather than at a log file.
    """

    def __init__(self) -> None:
        self.client = APIClient()

    def set_token(self, token: str) -> None:
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def post(self, path: str, body: Any, *, fmt: str = "json") -> Any:
        return self.client.post(path, body, format=fmt)

    def put(self, path: str, body: Any, *, fmt: str = "json") -> Any:
        return self.client.put(path, body, format=fmt)

    def get(self, path: str, headers: dict[str, str] | None = None) -> Any:
        # data and follow passed positionally, so the header kwargs cannot be
        # mistaken for them.
        return self.client.get(path, None, False, **(headers or {}))


def make_image(width: int = 1280, height: int = 720, colour: str = "navy") -> bytes:
    """A PNG the server will accept.

    Real bytes rather than a stub, because the server verifies the digest,
    decodes the image and derives its own thumbnail. A placeholder would pass
    the harness and fail the agent.
    """
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), colour).save(buffer, format="PNG")
    return buffer.getvalue()


def make_frame(width: int = 960, height: int = 540, colour: str = "navy") -> bytes:
    """A preview-sized WebP, which is what the live stream expects."""
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), colour).save(buffer, format="WEBP", quality=45)
    return buffer.getvalue()


class AgentRefusedError(AssertionError):
    """The server refused a step the harness expected to succeed.

    An AssertionError so a failure reads as a failed expectation rather than as
    a crash inside the harness.
    """


@dataclass
class FakeAgent:
    """One pretend workstation.

    Create it, `enroll()`, `accept_disclosure()`, and then it can capture,
    report intervals and check in. `run_full_cycle()` does the lot, which is
    what the milestone acceptance test uses.
    """

    enrollment_code: str
    hostname: str = "WS-FAKE-01"
    agent_version: str = "0.1.0"
    device_timezone: str = "Europe/London"
    os_username: str = "ACME\\dana"
    transport: Transport = field(default_factory=DjangoTestTransport)

    # Learned from responses, never assumed.
    device_id: str | None = None
    device_status: str | None = None
    policy: dict[str, Any] | None = None
    policy_etag: str | None = None

    # The agent's own clock. Offset from the server's on purpose, so a test can
    # move it and watch the server measure the drift.
    clock_offset: timedelta = timedelta()

    def __post_init__(self) -> None:
        # A fingerprint derived once per instance. Unique within an
        # organization, so two harnesses in one test are two devices rather
        # than one device enrolling twice.
        self.machine_fingerprint = f"fp-fake-{uuid.uuid4().hex[:12]}"

    @property
    def enrolled_device_id(self) -> str:
        """The device id, insisting that enrolment has happened.

        A caller that reaches for this before enrolling has a bug, and saying
        so here is clearer than a None travelling into a query.
        """
        if self.device_id is None:
            raise AgentRefusedError("The agent has not enrolled yet.")
        return self.device_id

    # ---- the agent's own clock -------------------------------------------

    def now(self) -> datetime:
        return timezone.now() + self.clock_offset

    def stamp(self) -> str:
        return self.now().isoformat()

    # ---- the sequence ----------------------------------------------------

    def enroll(self, *, displays: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """Redeem the enrolment code and keep the access token."""
        response = self.transport.post(
            reverse("agent:enroll"),
            {
                "enrollment_code": self.enrollment_code,
                "hostname": self.hostname,
                "machine_fingerprint": self.machine_fingerprint,
                "os_version": "Windows 11 24H2",
                "agent_version": self.agent_version,
                "os_username": self.os_username,
                "device_timezone": self.device_timezone,
                "display_topology": displays
                or [{"index": 0, "width": 2560, "height": 1440, "is_primary": True}],
            },
        )
        self._expect(response, 200, "enrol")

        body = response.json()
        self.device_id = body["device_id"]
        self.device_status = body["device_status"]
        self.policy = body["policy"]
        self.transport.set_token(body["device_token"])
        return body

    def fetch_policy(self, *, revalidate: bool = False) -> Any:
        """Poll for rules, optionally offering the previous ETag.

        Revalidating is how a real agent avoids re-downloading an unchanged
        policy every minute, so the harness has to be able to do it or the 304
        path is never exercised by anything.
        """
        headers = {}
        if revalidate and self.policy_etag:
            headers["HTTP_IF_NONE_MATCH"] = self.policy_etag

        response = self.transport.get(reverse("agent:policy"), headers)
        if response.status_code == 304:
            return response

        self._expect(response, 200, "fetch policy")
        self.policy_etag = response.headers.get("ETag")
        # The poll wraps the document alongside consent_required and the
        # device status; the agent keeps the document itself.
        self.policy = response.json()["policy"]
        self.device_status = response.json()["device_status"]
        return response

    def accept_disclosure(self) -> dict[str, Any]:
        """Record that the person read the notice.

        Uses the digest from the policy the agent actually holds, which is why
        `fetch_policy` or `enroll` has to have happened first: acknowledging
        wording nobody is serving any more is refused.
        """
        if self.policy is None:
            raise AgentRefusedError("Fetch the policy before accepting the disclosure.")

        response = self.transport.post(
            reverse("agent:consent"),
            {
                "disclosure_sha256": self.policy["disclosure_sha256"],
                "acknowledged_at": self.stamp(),
                "os_username": self.os_username,
                "agent_version": self.agent_version,
            },
        )
        self._expect(response, 200, "accept disclosure")

        body = response.json()
        self.device_status = body["device_status"]
        return body

    def capture(
        self,
        *,
        group_id: str | None = None,
        displays: int = 1,
        reason: str = "interval",
        foreground_process: str = "Code.exe",
        foreground_title: str = "services.py - oversee",
        captured_at: str | None = None,
        colour: str = "navy",
    ) -> list[Any]:
        """Send one capture moment, one request per display.

        Returns a response per display. The group identifier is shared, which
        is what makes two monitors one moment rather than two.
        """
        group = group_id or str(uuid.uuid4())
        stamp = captured_at or self.stamp()
        responses = []

        for index in range(displays):
            image = make_image(colour=colour if index == 0 else "olive")
            response = self.transport.post(
                reverse("captures:upload"),
                {
                    "group_id": group,
                    "captured_at": stamp,
                    "reason": reason,
                    "display_index": index,
                    "display_count": displays,
                    "device_timezone": self.device_timezone,
                    "foreground_process": foreground_process,
                    "foreground_title": foreground_title,
                    "sha256": hashlib.sha256(image).hexdigest(),
                    "image": SimpleUploadedFile(
                        f"display{index}.png", image, content_type="image/png"
                    ),
                },
                fmt="multipart",
            )
            self._expect(response, (200, 201), f"upload display {index}")
            responses.append(response)

        return responses

    def suppress_capture(
        self,
        *,
        reason: str = "interval",
        suppressed: str = "blocklist",
        process: str = "keepass.exe",
    ) -> Any:
        """Report a moment deliberately not captured.

        Sent as an ordinary form body, with no file, because that is what a
        real client produces when there is no image to attach.
        """
        response = self.transport.post(
            reverse("captures:upload"),
            {
                "group_id": str(uuid.uuid4()),
                "captured_at": self.stamp(),
                "reason": reason,
                "suppressed": suppressed,
                "foreground_process": process,
            },
            fmt="multipart",
        )
        self._expect(response, 201, "suppressed capture")
        return response

    def send_live_frame(self, *, colour: str = "navy") -> Any:
        """Replace the preview frame the live wall shows."""
        frame = make_frame(colour=colour)
        response = self.transport.put(
            reverse("captures:live_frame"),
            {
                "captured_at": self.stamp(),
                "sha256": hashlib.sha256(frame).hexdigest(),
                "image": SimpleUploadedFile("frame.webp", frame, content_type="image/webp"),
            },
            fmt="multipart",
        )
        self._expect(response, 200, "live frame")
        return response

    def report_intervals(self, intervals: list[dict[str, Any]]) -> Any:
        """Send a batch of observed activity intervals."""
        response = self.transport.post(reverse("activity:events"), {"intervals": intervals})
        self._expect(response, 200, "report intervals")
        return response

    def report_working_day(
        self, *, start: datetime | None = None, blocks: list[tuple[str, int, str]] | None = None
    ) -> Any:
        """Report a plausible sequence of back-to-back intervals.

        Each block is (kind, minutes, process). They are laid end to end, so
        the durations sum to the elapsed time with nothing unattributed and
        nothing overlapping, which is the shape the server requires.
        """
        began = start or (timezone.now() - timedelta(hours=1))
        plan = blocks or [
            ("foreground", 20, "Code.exe"),
            ("foreground", 10, "firefox.exe"),
            ("idle", 5, ""),
            ("foreground", 15, "Code.exe"),
        ]

        intervals = []
        cursor = began
        for kind, minutes, process in plan:
            ends = cursor + timedelta(minutes=minutes)
            intervals.append(
                {
                    "client_interval_id": str(uuid.uuid4()),
                    "kind": kind,
                    "started_at": cursor.isoformat(),
                    "ended_at": ends.isoformat(),
                    "device_timezone": self.device_timezone,
                    "foreground_process": process,
                    "foreground_title": f"{process} window" if process else "",
                }
            )
            cursor = ends

        return self.report_intervals(intervals)

    def heartbeat(self, *, spool_depth: int = 0, spool_bytes: int = 0) -> dict[str, Any]:
        """Check in and collect whatever the server says to do."""
        response = self.transport.post(
            reverse("agent:heartbeat"),
            {
                "reported_at": self.stamp(),
                "agent_version": self.agent_version,
                "policy_version_applied": (self.policy["policy_version"] if self.policy else None),
                "spool_depth": spool_depth,
                "spool_bytes": spool_bytes,
            },
        )
        self._expect(response, 200, "heartbeat")
        return response.json()

    def run_full_cycle(self) -> dict[str, Any]:
        """Walk the whole sequence once, in the order a real agent must.

        Returns what it learned, so a test can assert against the server's own
        answers rather than against its guesses about them.
        """
        enrolment = self.enroll()
        self.fetch_policy()
        consent = self.accept_disclosure()
        captures = self.capture(displays=2)
        self.send_live_frame()
        intervals = self.report_working_day()
        commands = self.heartbeat()

        return {
            "device_id": self.device_id,
            "enrolment": enrolment,
            "consent": consent,
            "screenshot_ids": [r.json()["screenshot_id"] for r in captures],
            "intervals_stored": intervals.json()["stored"],
            "commands": commands["commands"],
        }

    # ---- failures --------------------------------------------------------

    @staticmethod
    def _expect(response: Any, expected: int | tuple[int, ...], step: str) -> None:
        """Fail loudly, with the server's own words.

        A harness that swallowed a refusal would turn a broken contract into a
        later, stranger failure somewhere else.
        """
        allowed = (expected,) if isinstance(expected, int) else expected
        if response.status_code in allowed:
            return

        body = getattr(response, "content", b"")[:400]
        raise AgentRefusedError(
            f"The server refused to {step}: {response.status_code}, expected "
            f"{' or '.join(str(code) for code in allowed)}. Body: {body!r}"
        )
