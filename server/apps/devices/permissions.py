"""What an authenticated device is allowed to do.

Authentication established which device is calling. These decide whether it may
act, and they are deliberately separate: a device awaiting consent must still be
able to fetch its policy and post its acknowledgement, and a revoked one must be
told it is revoked rather than merely refused.

Each refusal raises with its own error code rather than returning False. A
generic 403 would be useless to the agent, which has to tell "stop capturing
permanently" from "wait for the user to acknowledge the notice" without parsing
English (specs/design.md §4.5).
"""

from __future__ import annotations

from typing import Any

import structlog
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.views import APIView

from apps.audit.models import AuditEvent
from apps.common.errors import ErrorCode, OverseeAPIError
from apps.devices.models import Device, DeviceStatus
from apps.devices.services import consent_is_current

logger = structlog.get_logger("oversee.devices.permissions")

# Statuses from which no agent request may proceed. Both mean the same thing to
# the agent — stop and purge — so they share one code.
WITHDRAWN_STATUSES = frozenset({DeviceStatus.REVOKED, DeviceStatus.DECOMMISSIONED})


def _device_of(request: Request) -> Device:
    device = getattr(request, "device", None)
    if device is None:
        # The view asked for a device permission without the device
        # authenticator attached, or no credential was offered. Either way
        # there is nobody to authorise.
        raise OverseeAPIError(
            ErrorCode.AUTHENTICATION_REQUIRED,
            detail="This endpoint requires a device access token.",
        )
    return device


class IsEnrolledDevice(BasePermission):
    """The caller is a device that has not been withdrawn.

    Allows `pending_consent` as well as `active`, because a device that has not
    yet shown its disclosure still needs to read policy and record the
    acknowledgement.
    """

    def has_permission(self, request: Request, view: APIView) -> bool:  # noqa: ARG002
        device = _device_of(request)

        if device.status in WITHDRAWN_STATUSES:
            logger.info(
                "device_request_refused",
                device_id=str(device.pk),
                status=str(device.status),
            )
            raise OverseeAPIError(
                ErrorCode.DEVICE_REVOKED,
                detail="This device has been withdrawn. Stop capturing and remove local data.",
            )

        return True


class DeviceMayCapture(IsEnrolledDevice):
    """The caller is a device that may send captures.

    The extra condition is consent, and it is checked against the wording the
    device is currently running under rather than against a status flag alone.
    A device that consented to version 3 and has since been moved to version 4
    is active but has not been shown the current notice, so it is refused until
    it has.

    Refusing here is what makes "no capture before the monitored person has been
    told" true on the server, rather than a promise the agent makes about itself
    (specs/constitution.md P1).
    """

    def has_permission(self, request: Request, view: APIView) -> bool:
        super().has_permission(request, view)
        device = _device_of(request)

        if not device.may_capture or not consent_is_current(device):
            logger.info(
                "device_capture_refused_pending_consent",
                device_id=str(device.pk),
                status=str(device.status),
            )
            raise OverseeAPIError(
                ErrorCode.CONSENT_REQUIRED,
                detail=(
                    "This device has not recorded acknowledgement of the monitoring "
                    "notice. Show the disclosure and record consent first."
                ),
            )

        return True


def reject_cross_device_write(request: Request, claimed_device_id: Any) -> None:
    """Refuse a payload that names a device other than the caller.

    Rejected rather than ignored. A client sending another device's identifier
    is either broken or probing, and both are worth knowing about; silently
    substituting the right value would hide either (specs/spec.md FR-S2).
    """
    device = _device_of(request)
    if claimed_device_id in (None, ""):
        return
    if str(claimed_device_id) == str(device.pk):
        return

    AuditEvent.objects.record(
        "security.cross_device_write",
        target=device,
        detail={
            "authenticated_device": str(device.pk),
            "claimed_device": str(claimed_device_id),
            "path": request.path,
        },
    )
    logger.warning(
        "cross_device_write_rejected",
        authenticated_device_id=str(device.pk),
        claimed_device_id=str(claimed_device_id),
    )
    raise OverseeAPIError(
        ErrorCode.CROSS_DEVICE_WRITE,
        detail="A device may only write its own data.",
    )
