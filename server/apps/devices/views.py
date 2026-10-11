"""Agent endpoints: enrolment, policy, consent and heartbeat."""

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
    ConsentSerializer,
    EnrollSerializer,
    HeartbeatSerializer,
    IdentitySerializer,
    PolicyDocumentSerializer,
    policy_document,
)
from apps.devices.services import (
    EnrollmentUnavailableError,
    StaleDisclosureError,
    consent_is_current,
    enrol_device,
    policy_etag,
    record_consent,
    record_heartbeat,
    sync_device_policy,
)

# One failure, one code. A shared key is either right or wrong, and the four
# codes this replaced existed to tell a typo from a lapsed code from one
# already used — distinctions a key does not have.
ENROLLMENT_ERROR_CODES = {EnrollmentUnavailableError: ErrorCode.ENROLLMENT_UNAVAILABLE}


class EnrollmentThrottle(AnonRateThrottle):
    """Limit enrolment attempts per address.

    The enrolment code is the whole credential at this point, so this is the
    one endpoint where guessing is worth attempting. Roughly 100 bits of
    entropy makes that hopeless anyway, but a limit turns a flood into a
    handful of audit rows instead of a flood of them.

    Counted in the default local-memory cache, which is per process. With
    several workers the effective allowance multiplies, which is acceptable at
    this scale and is the sort of thing a shared cache fixes later.
    """

    scope = "enrollment"


class EnrollView(APIView):
    """Exchange an enrolment code for device credentials.

    The only agent endpoint without a device token, because the device does not
    exist until this succeeds.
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
                "policy": policy_document(device.policy),
            },
            status=status.HTTP_200_OK,
        )


class PolicyView(AgentAPIView):
    """Serve the rules a device must run under.

    Readable by a device still awaiting consent, because the disclosure it has
    to show comes from here. Polling this is also how a rule change reaches a
    fleet: the device is moved onto its organization's active version, and if
    that version changed the wording, the agent is told it must show the notice
    again before it may capture.
    """

    serializer_class = PolicyDocumentSerializer

    def get(self, request: Request) -> Response:
        device = request.device  # type: ignore[attr-defined]
        policy = sync_device_policy(device)
        etag = policy_etag(policy)

        # The poll is recorded either way, because an agent that is up to date
        # is still an agent that checked in.
        if request.headers.get("If-None-Match") == etag:
            unchanged = Response(status=status.HTTP_304_NOT_MODIFIED)
            unchanged["ETag"] = etag
            return unchanged

        device.refresh_from_db()
        response = Response(
            {
                "policy": policy_document(policy),
                "consent_required": not consent_is_current(device),
                "device_status": device.status,
            },
            status=status.HTTP_200_OK,
        )
        response["ETag"] = etag
        return response


class ConsentView(AgentAPIView):
    """Record that the person at a workstation accepted the monitoring notice.

    Reachable by a device still awaiting consent — it has to be, since this is
    how a device stops awaiting it. The policy endpoint is the other one, which
    is where the agent gets the wording to show.
    """

    parser_classes = (JSONParser,)
    serializer_class = ConsentSerializer

    def post(self, request: Request) -> Response:
        device = request.device  # type: ignore[attr-defined]

        serializer = ConsentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            record = record_consent(
                device,
                disclosure_sha256=data["disclosure_sha256"],
                acknowledged_at=data["acknowledged_at"],
                os_username=data.get("os_username", ""),
                agent_version=data.get("agent_version", ""),
                source_ip=self._source_ip(request),
            )
        except StaleDisclosureError as exc:
            # Reported as a validation failure rather than a consent refusal:
            # the agent's job is to fetch the policy again and re-show the
            # notice, not to stop and wait for a person.
            raise OverseeAPIError(ErrorCode.VALIDATION_ERROR, detail=str(exc)) from exc

        device.refresh_from_db()
        return Response(
            {
                "device_status": device.status,
                "policy_version": device.policy.version,
                "acknowledged_at": record.acknowledged_at,
                "may_capture": device.may_capture and consent_is_current(device),
            },
            status=status.HTTP_200_OK,
        )

    @staticmethod
    def _source_ip(request: Request) -> str | None:
        from apps.audit.middleware import client_ip

        return client_ip(request)


class IdentityView(AgentAPIView):
    """Change who the person at this workstation says they are.

    Separate from enrolment so the answer can be corrected. A machine passed
    between two people, or set up by somebody other than the person who ends
    up using it, would otherwise carry a wrong name beside its screenshots
    for as long as it exists — which is worse than no name, because a wrong
    one looks like an answer.

    Recorded as a change, since it alters what a supervisor reads about whose
    screen they are looking at.
    """

    parser_classes = (JSONParser,)
    serializer_class = IdentitySerializer

    def post(self, request: Request) -> Response:
        device = request.device  # type: ignore[attr-defined]

        serializer = IdentitySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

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


class HeartbeatView(AgentAPIView):
    """Record that an agent is alive, and tell it what to do next.

    Reachable by a device still awaiting consent, deliberately. A machine that
    has been enrolled but whose user has not yet acknowledged the notice is a
    state a supervisor needs to see, and refusing its heartbeat would make it
    look identical to a machine that was switched off.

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
