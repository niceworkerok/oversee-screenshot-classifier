"""What an authenticated device is allowed to do.

Authentication established which device is calling. These decide whether it may
act, and there is one condition left: a withdrawn device is told it is
withdrawn rather than merely refused.

Each refusal raises with its own error code rather than returning False. A
generic 403 would be useless to the agent, which has to tell "stop capturing
permanently" from a transient failure without parsing English
(specs/design.md §4.5).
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

    The only condition left. Capture also used to require a recorded
    acknowledgement of the monitoring notice, checked here so that "nothing is
    stored about a person who has not been told" was true on the server rather
    than a promise the agent made about itself. The notice was removed from
    the product on 2026-10-11 at the owner's instruction; `specs/plan.md` §2.7
    and the constitution's amendment log record it and what it costs.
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
