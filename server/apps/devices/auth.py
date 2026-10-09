"""How an agent proves which device it is.

Two credentials, deliberately different in kind.

The access token is a short-lived signed JWT naming one device. It is sent on
every request, so it has to be cheap to check — no database lookup to validate
the signature — and short-lived, because a stolen one cannot be withdrawn
before it expires.

The refresh credential is an opaque random string, not a JWT. It is stored only
as a digest, so it can be revoked the moment a device is withdrawn, and reusing
one is detectable. A self-validating refresh token would be neither
(specs/spec.md FR-A1, FR-A2).

Nothing here decides what a device may do. Authentication answers who is
calling; the permission class answers whether they may act.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import structlog
from django.conf import settings
from django.utils import timezone
from rest_framework.authentication import BaseAuthentication, get_authorization_header
from rest_framework.request import Request
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import Token

from apps.common.errors import ErrorCode, OverseeAPIError
from apps.devices.models import Device, DeviceCredential

logger = structlog.get_logger("oversee.devices.auth")

AUTH_HEADER_PREFIX = b"bearer"
DEVICE_ID_CLAIM = "device_id"

# 48 random bytes, base64url encoded. Opaque: only the agent and this module
# ever read it, so there is nothing to gain from making it legible.
REFRESH_TOKEN_BYTES = 48


class DeviceAccessToken(Token):
    """A short-lived JWT naming one device.

    token_type is checked on decode, so a credential minted for another purpose
    cannot be presented here.
    """

    token_type = "device_access"  # noqa: S105 - a token kind, not a secret
    lifetime = timedelta(seconds=settings.OVERSEE_DEVICE_ACCESS_TTL)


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
class DeviceTokens:
    """A freshly issued pair. The refresh plaintext is returned once only."""

    access_token: str
    access_expires_at: datetime
    refresh_token: str
    refresh_expires_at: datetime
    credential: DeviceCredential


def issue_device_tokens(device: Device) -> DeviceTokens:
    """Mint an access token and a new refresh credential for a device."""
    access = DeviceAccessToken()
    access[DEVICE_ID_CLAIM] = str(device.pk)

    refresh_plaintext = secrets.token_urlsafe(REFRESH_TOKEN_BYTES)
    refresh_expires_at = timezone.now() + timedelta(seconds=settings.OVERSEE_DEVICE_REFRESH_TTL)
    credential = DeviceCredential.objects.create(
        device=device,
        refresh_token_hash=hash_credential(refresh_plaintext),
        expires_at=refresh_expires_at,
    )

    logger.info(
        "device_tokens_issued",
        device_id=str(device.pk),
        credential_id=credential.pk,
    )
    return DeviceTokens(
        access_token=str(access),
        access_expires_at=timezone.now() + DeviceAccessToken.lifetime,
        refresh_token=refresh_plaintext,
        refresh_expires_at=refresh_expires_at,
        credential=credential,
    )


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


class DeviceJWTAuthentication(BaseAuthentication):
    """Authenticate an agent from its bearer access token.

    A device whose status forbids capture still authenticates successfully. It
    has to: a device awaiting consent must be able to fetch policy and post its
    acknowledgement, and a revoked one must be told it is revoked rather than
    merely refused. Deciding what the device may do is the permission class's
    job.
    """

    def authenticate(self, request: Request) -> tuple[DeviceActor, DeviceAccessToken] | None:
        raw_token = self._raw_token(request)
        if raw_token is None:
            # No device credential offered. Returning None lets other
            # authenticators — a supervisor's session, say — have a turn.
            return None

        token = self._decode(raw_token)
        device = self._load_device(token)

        request.device = device  # type: ignore[attr-defined]
        return DeviceActor(device), token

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

    def _decode(self, raw_token: str) -> DeviceAccessToken:
        try:
            # SimpleJWT accepts the encoded string here; its stubs only
            # declare the Token | None form.
            return DeviceAccessToken(raw_token)  # type: ignore[arg-type]
        except TokenError as exc:
            # Expired is reported separately because the agent's reaction
            # differs: refresh and retry, rather than stop and re-enrol
            # (specs/design.md §4.5).
            if "expired" in str(exc).lower():
                raise OverseeAPIError(
                    ErrorCode.TOKEN_EXPIRED, detail="The access token has expired."
                ) from exc
            logger.warning("device_token_rejected", reason=str(exc))
            raise OverseeAPIError(
                ErrorCode.AUTHENTICATION_FAILED, detail="The access token is not valid."
            ) from exc

    def _load_device(self, token: DeviceAccessToken) -> Device:
        device_id: Any = token.payload.get(DEVICE_ID_CLAIM)
        if not device_id:
            logger.warning("device_token_missing_claim")
            raise OverseeAPIError(
                ErrorCode.AUTHENTICATION_FAILED, detail="The access token is not valid."
            )

        device = (
            Device.objects.select_related("organization", "policy").filter(pk=device_id).first()
        )
        if device is None:
            # A correctly signed token for a device that no longer exists. The
            # signing key is intact, so this is a deleted device rather than a
            # forgery, but it is still not something we can act on.
            logger.warning("device_token_unknown_device", device_id=str(device_id))
            raise OverseeAPIError(
                ErrorCode.AUTHENTICATION_FAILED, detail="This device is no longer enrolled."
            )
        return device
