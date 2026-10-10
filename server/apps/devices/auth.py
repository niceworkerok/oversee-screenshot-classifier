"""How an agent proves which device it is.

One credential: an opaque random string, issued at enrolment, sent on every
request, and stored here only as a digest.

This replaced a short-lived signed JWT plus a rotating refresh credential. That
design detects theft — presenting an already-exchanged credential is a signal
nothing else gives you — but the agent side of it was the most delicate code in
the product: six workers sharing one access token all fail in the same second
when it expires, and all six must be held behind one gate while a single
exchange happens, because a second exchange of a one-use credential is
indistinguishable from the theft it is meant to catch. An agent that got that
wrong revoked its own workstation.

For ten company-owned machines with one administrator, the trade was not worth
it, and the thing it bought is cheaper here anyway. The token carries no claims
and is checked against the database on every request, so **revocation is
immediate** rather than bounded by an access token's lifetime — which the old
design could not offer at any price. What is given up is detection: a copied
token works until the device is withdrawn, and nothing announces that it was
copied. The decision and its reasoning are recorded in specs/plan.md C2.

Still true, and still what makes that acceptable: the plaintext is never
stored, the agent keeps it encrypted to its own machine, withdrawing a device
locks it out on the next request, and the logging configuration redacts
anything credential-shaped before it can reach a log file.

Nothing here decides what a device may do. Authentication answers who is
calling; the permission class answers whether they may act.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass

import structlog
from django.utils import timezone
from rest_framework.authentication import BaseAuthentication, get_authorization_header
from rest_framework.request import Request

from apps.common.errors import ErrorCode, OverseeAPIError
from apps.devices.models import Device, DeviceCredential

logger = structlog.get_logger("oversee.devices.auth")

AUTH_HEADER_PREFIX = b"bearer"

# 48 random bytes, base64url encoded. Opaque: only the agent and this module
# ever read it, so there is nothing to gain from making it legible.
DEVICE_TOKEN_BYTES = 48


def hash_credential(plaintext: str) -> str:
    """Digest of a machine-generated credential.

    Separate from the enrolment-code hash on purpose. That one normalises case
    and strips separators because a person types it; doing the same here would
    mangle a base64url string and silently change what is being hashed.

    Unsalted SHA-256 is right for the same reason as there: the input is 384
    bits of randomness, so there is no dictionary for a salt to defend against.
    """
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class IssuedDeviceToken:
    """A newly issued token. The plaintext is returned once and never stored."""

    plaintext: str
    credential: DeviceCredential


def issue_device_token(device: Device) -> IssuedDeviceToken:
    """Mint the credential a device will authenticate with.

    Any credential the device already had is revoked, so there is exactly one
    live credential per device at any moment. Two would mean a copy taken
    during a re-enrolment kept working, which is the one failure this scheme
    cannot otherwise notice.
    """
    DeviceCredential.objects.filter(device=device, revoked_at__isnull=True).update(
        revoked_at=timezone.now()
    )

    plaintext = secrets.token_urlsafe(DEVICE_TOKEN_BYTES)
    credential = DeviceCredential.objects.create(
        device=device, token_hash=hash_credential(plaintext)
    )

    logger.info("device_token_issued", device_id=str(device.pk), credential_id=credential.pk)
    return IssuedDeviceToken(plaintext=plaintext, credential=credential)


class DeviceActor:
    """Stands in for request.user when the caller is a machine.

    DRF expects an authenticated request to carry something user-like, and a
    device is not a person. This exposes just enough for that machinery without
    pretending to be an account: pk is None, so anything that looks up an
    Oversee profile for it finds nothing rather than erroring.
    """

    is_authenticated = True
    is_anonymous = False
    pk = None

    def __init__(self, device: Device) -> None:
        self.device = device

    def __str__(self) -> str:
        return f"device:{self.device.hostname}"


class DeviceTokenAuthentication(BaseAuthentication):
    """Authenticate an agent from its bearer token.

    A device whose status forbids capture still authenticates successfully. It
    has to: a device awaiting consent must be able to fetch policy and post its
    acknowledgement, and a revoked one must be told it is revoked rather than
    merely refused. Deciding what the device may do is the permission class's
    job.
    """

    def authenticate(self, request: Request) -> tuple[DeviceActor, DeviceCredential] | None:
        raw_token = self._raw_token(request)
        if raw_token is None:
            # No device credential offered. Returning None lets other
            # authenticators — a supervisor's session, say — have a turn.
            return None

        credential = (
            DeviceCredential.objects.select_related(
                "device", "device__organization", "device__policy"
            )
            .filter(token_hash=hash_credential(raw_token))
            .first()
        )

        if credential is None:
            logger.warning("device_token_rejected")
            raise OverseeAPIError(
                ErrorCode.AUTHENTICATION_FAILED, detail="This token is not valid."
            )

        if credential.is_revoked:
            # Named rather than reported as a bad token, because the two call
            # for opposite responses from the agent: a withdrawn device stops
            # and purges its spool, while a bad token is worth retrying. A
            # revoked device presenting its old credential is the normal way
            # an agent finds out it has been withdrawn.
            logger.info("device_token_revoked", device_id=str(credential.device_id))
            raise OverseeAPIError(
                ErrorCode.DEVICE_REVOKED,
                detail="This device has been withdrawn from monitoring.",
            )

        request.device = credential.device  # type: ignore[attr-defined]
        return DeviceActor(credential.device), credential

    def authenticate_header(self, request: Request) -> str:  # noqa: ARG002
        return 'Bearer realm="oversee-agent"'

    def _raw_token(self, request: Request) -> str | None:
        header = get_authorization_header(request).split()
        if not header or header[0].lower() != AUTH_HEADER_PREFIX:
            return None
        if len(header) != 2:
            raise OverseeAPIError(
                ErrorCode.AUTHENTICATION_FAILED,
                detail="Authorization header must be 'Bearer <token>'.",
            )
        return header[1].decode("utf-8", errors="replace")
