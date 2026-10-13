"""Agent endpoints: enrolment, policy, identity and heartbeat."""

from __future__ import annotations

from rest_framework import status
from rest_framework.parsers import JSONParser
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView

from apps.audit.models import AuditEvent
from apps.captures.services import record_capture_gaps
from apps.common.errors import ErrorCode, OverseeAPIError
from apps.devices.api import AgentAPIView
from apps.devices.auth import issue_device_token
from apps.devices.serializers import (
    EnrollSerializer,
    HeartbeatSerializer,
    IdentitySerializer,
    PolicyDocumentSerializer,
    policy_document,
)
from apps.devices.services import (
    EnrollmentUnavailableError,
    enrol_device,
    policy_etag,
    record_heartbeat,
    sync_device_policy,
)

# One failure, and it is the server's rather than the machine's: enrolment is
# open, so the only way it fails is that there is no single organization to
# join.
ENROLLMENT_ERROR_CODES = {EnrollmentUnavailableError: ErrorCode.ENROLLMENT_UNAVAILABLE}


class EnrollmentThrottle(AnonRateThrottle):
    """Limit enrolment attempts per address.

    The only thing in front of this endpoint. There is no credential to guess
    any more, so this is not slowing an attack down — it is stopping one
    misbehaving machine, or one script, from filling the device table.

    Counted in the default local-memory cache, which is per process. With
    several workers the effective allowance multiplies, which is acceptable at
    this scale and is the sort of thing a shared cache fixes later.
    """

    scope = "enrollment"


class EnrollView(APIView):
    """Join a workstation to this server and issue its credentials.

    The only agent endpoint without a device token, because the device does not
    exist until this succeeds — and since 2026-10-11 without any credential of
    its own either (`specs/plan.md` §2.6).
    """

    authentication_classes = ()
    permission_classes = ()
    throttle_classes = (EnrollmentThrottle,)
    # JSON only. DRF would otherwise also accept form and multipart bodies,
    # which widens the surface for no reason and makes the published contract
    # claim three ways to enrol a workstation when there is one.
    parser_classes = (JSONParser,)
    serializer_class = EnrollSerializer

    def post(self, request: Request) -> Response:
        serializer = EnrollSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            device = enrol_device(
                hostname=data["hostname"],
                machine_fingerprint=data["machine_fingerprint"],
                os_version=data.get("os_version", ""),
                agent_version=data.get("agent_version", ""),
                os_username=data.get("os_username", ""),
                os_user_sid=data.get("os_user_sid", ""),
                registered_username=data.get("registered_username", ""),
                display_topology=data.get("display_topology") or [],
                device_timezone=data.get("device_timezone", "UTC"),
            )
        except tuple(ENROLLMENT_ERROR_CODES) as exc:
            raise OverseeAPIError(ENROLLMENT_ERROR_CODES[type(exc)], detail=str(exc)) from exc

        issued = issue_device_token(device)
        return Response(
            {
                "device_id": device.pk,
                "device_status": device.status,
                # The only time this value is ever sent. It is stored as a
                # digest, so a device that loses it has to enrol again.
                "device_token": issued.plaintext,
                "policy": policy_document(device.policy, device),
            },
            status=status.HTTP_200_OK,
        )


class PolicyView(AgentAPIView):
    """Serve the rules a device must run under.

    Polling this is how a rule change reaches a fleet: the device is moved onto
    its organization's active version each time it asks.
    """

    serializer_class = PolicyDocumentSerializer

    def get(self, request: Request) -> Response:
        device = request.device  # type: ignore[attr-defined]
        policy = sync_device_policy(device)
        etag = policy_etag(policy, device)

        # The poll is recorded either way, because an agent that is up to date
        # is still an agent that checked in.
        if request.headers.get("If-None-Match") == etag:
            unchanged = Response(status=status.HTTP_304_NOT_MODIFIED)
            unchanged["ETag"] = etag
            return unchanged

        device.refresh_from_db()
        response = Response(
            {
                "policy": policy_document(policy, device),
                "device_status": device.status,
            },
            status=status.HTTP_200_OK,
        )
        response["ETag"] = etag
        return response


class IdentityView(AgentAPIView):
    """Set who the person at this workstation is, once.

    Write-once as of 2026-10-11. The agent names itself when it first joins
    and can never rename itself afterwards; only an administrator can, in the
    admin site. A name a monitored person could change at will is not an
    identity — it is a field they can empty the moment a day looks bad.

    A repeat with the same name is accepted so a retried request converges. A
    repeat with a different one is refused and audited, because an agent
    trying to rename a machine is worth seeing.
    """

    parser_classes = (JSONParser,)
    serializer_class = IdentitySerializer

    def post(self, request: Request) -> Response:
        device = request.device  # type: ignore[attr-defined]

        serializer = IdentitySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        asked = serializer.validated_data["registered_username"]

        if device.registered_username and device.registered_username != asked:
            AuditEvent.objects.record(
                "device.identity_change_refused",
                target=device,
                detail={"holds": device.registered_username, "asked": asked},
            )
            raise OverseeAPIError(
                ErrorCode.PERMISSION_DENIED,
                detail=(
                    "This computer is already registered to "
                    f"{device.registered_username}. Only a supervisor can change that."
                ),
            )

        was = device.registered_username
        device.registered_username = serializer.validated_data["registered_username"]
        device.save(update_fields=["registered_username"])

        AuditEvent.objects.record(
            "device.identity_changed",
            target=device,
            detail={"from": was, "to": device.registered_username},
        )

        return Response(
            {"registered_username": device.registered_username}, status=status.HTTP_200_OK
        )


class StateView(AgentAPIView):
    """What the keeper should do right now: run the agent, or hold it stopped.

    The keeper — the SYSTEM service that keeps the agent alive — polls this a
    few times a minute. It is its own endpoint rather than part of the
    heartbeat because it answers one small question on a faster cadence and
    writes nothing. A revoked device never reaches here; the permission refuses
    it, so "run" from this endpoint can never contradict a revocation.
    """

    def get(self, request: Request) -> Response:
        device = request.device  # type: ignore[attr-defined]
        return Response({"run_state": device.run_state}, status=status.HTTP_200_OK)


class HeartbeatView(AgentAPIView):
    """Record that an agent is alive, and tell it what to do next.

    A withdrawn device cannot reach this at all: the permission refuses it with
    device_revoked, which is already the instruction to stop and purge. That is
    why no command here says the same thing.
    """

    parser_classes = (JSONParser,)
    serializer_class = HeartbeatSerializer

    def post(self, request: Request) -> Response:
        device = request.device  # type: ignore[attr-defined]

        serializer = HeartbeatSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        heartbeat, commands = record_heartbeat(
            device,
            reported_at=data["reported_at"],
            agent_version=data.get("agent_version", ""),
            policy_version_applied=data.get("policy_version_applied"),
            spool_depth=data.get("spool_depth", 0),
            spool_bytes=data.get("spool_bytes", 0),
        )

        # Recorded on the heartbeat rather than on an endpoint of its own. A
        # workstation that has been dropping captures is usually also behind on
        # uploads, so the one request it is certain to make is this one.
        recorded = record_capture_gaps(device, list(data.get("dropped_captures", [])))

        return Response(
            {
                "received_at": heartbeat.received_at,
                "clock_offset_ms": heartbeat.clock_offset_ms,
                "commands": commands,
                "policy_version": device.policy.version,
                "next_heartbeat_seconds": device.policy.heartbeat_interval_seconds,
                "dropped_captures_recorded": recorded,
            },
            status=status.HTTP_200_OK,
        )
