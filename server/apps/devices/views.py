"""Agent endpoints: enrolment, policy, consent and heartbeat."""

from __future__ import annotations

from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.parsers import JSONParser
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView

from apps.captures.services import record_capture_gaps
from apps.common.errors import ErrorCode, OverseeAPIError
from apps.devices.api import AgentAPIView
from apps.devices.auth import issue_device_tokens
from apps.devices.serializers import (
    ConsentResponseSerializer,
    ConsentSerializer,
    EnrollResponseSerializer,
    EnrollSerializer,
    HeartbeatResponseSerializer,
    HeartbeatSerializer,
    PolicyDocumentSerializer,
    PolicyResponseSerializer,
    RefreshResponseSerializer,
    RefreshSerializer,
    policy_document,
)
from apps.devices.services import (
    DeviceAlreadyEnrolledError,
    RefreshTokenExpiredError,
    RefreshTokenReusedError,
    RefreshTokenRevokedError,
    RefreshTokenUnknownError,
    StaleDisclosureError,
    TokenAlreadyUsedError,
    TokenExpiredError,
    TokenNotFoundError,
    consent_is_current,
    consume_token,
    policy_etag,
    record_consent,
    record_heartbeat,
    rotate_device_credential,
    sync_device_policy,
)

# Each enrolment failure maps to its own code, so an administrator helping
# somebody enrol can tell a typo from a lapsed code from one already used
# (specs/spec.md FR-A1).
ENROLLMENT_ERROR_CODES = {
    TokenNotFoundError: ErrorCode.ENROLLMENT_CODE_UNKNOWN,
    TokenExpiredError: ErrorCode.ENROLLMENT_CODE_EXPIRED,
    TokenAlreadyUsedError: ErrorCode.ENROLLMENT_CODE_USED,
    DeviceAlreadyEnrolledError: ErrorCode.DEVICE_ALREADY_ENROLLED,
}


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

    @extend_schema(
        request=EnrollSerializer,
        responses={200: EnrollResponseSerializer},
        operation_id="enrollDevice",
        summary="Enrol a workstation",
        description=(
            "Redeems a single-use enrolment code and returns the device's credentials "
            "and the policy it must run under. The device starts awaiting consent: "
            "capture endpoints refuse it until the monitoring notice has been shown "
            "and acknowledged."
        ),
        auth=[],
    )
    def post(self, request: Request) -> Response:
        serializer = EnrollSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            device = consume_token(
                data["enrollment_code"],
                hostname=data["hostname"],
                machine_fingerprint=data["machine_fingerprint"],
                os_version=data.get("os_version", ""),
                agent_version=data.get("agent_version", ""),
                os_username=data.get("os_username", ""),
                os_user_sid=data.get("os_user_sid", ""),
                display_topology=data.get("display_topology") or [],
                device_timezone=data.get("device_timezone", "UTC"),
            )
        except tuple(ENROLLMENT_ERROR_CODES) as exc:
            raise OverseeAPIError(ENROLLMENT_ERROR_CODES[type(exc)], detail=str(exc)) from exc

        tokens = issue_device_tokens(device)
        return Response(
            {
                "device_id": device.pk,
                "device_status": device.status,
                "access_token": tokens.access_token,
                "access_expires_at": tokens.access_expires_at,
                "refresh_token": tokens.refresh_token,
                "refresh_expires_at": tokens.refresh_expires_at,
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

    @extend_schema(
        responses={
            200: PolicyResponseSerializer,
            304: OpenApiResponse(description="Unchanged since the supplied ETag."),
        },
        operation_id="getPolicy",
        summary="Fetch the current capture policy",
        description=(
            "Returns every value the agent needs, including the disclosure text and "
            "its digest. Send the previous ETag in If-None-Match to get 304 when "
            "nothing has changed. consent_required is true when the person must be "
            "shown the notice again before capture may resume."
        ),
    )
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

    @extend_schema(
        request=ConsentSerializer,
        responses={200: ConsentResponseSerializer},
        operation_id="recordConsent",
        summary="Record acknowledgement of the monitoring notice",
        description=(
            "Called once the monitored person has read and accepted the disclosure. "
            "The digest must match the disclosure in the policy the device is "
            "running, so an agent showing stale wording is refused rather than "
            "recorded. Until this succeeds, every capture endpoint returns "
            "consent_required."
        ),
    )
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

    @extend_schema(
        request=HeartbeatSerializer,
        responses={200: HeartbeatResponseSerializer},
        operation_id="sendHeartbeat",
        summary="Report liveness and collect pending instructions",
        description=(
            "Records one beat and returns whatever the agent needs to act on: fetch a "
            "new policy, show the disclosure again, or resynchronise a drifting clock. "
            "The clock offset is measured by the server from the time the agent "
            "reports, because a wrong clock cannot be trusted to say how wrong it is. "
            "An empty command list means carry on."
        ),
    )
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
            paused_until_reported=data.get("paused_until"),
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


class TokenRefreshView(APIView):
    """Exchange a refresh credential for a new access token.

    Unauthenticated by the access token, deliberately: this is what an agent
    calls *because* its access token has expired, so requiring one would be
    circular. The refresh credential in the body is the authentication.

    Throttled like enrolment. The body is a bearer secret, so an unthrottled
    endpoint would be somewhere to guess at them — 384 bits of randomness makes
    that hopeless, but a rate limit costs nothing and removes the argument.
    """

    authentication_classes = ()
    permission_classes = ()
    throttle_classes = (EnrollmentThrottle,)
    parser_classes = (JSONParser,)
    serializer_class = RefreshSerializer

    @extend_schema(
        request=RefreshSerializer,
        responses={200: RefreshResponseSerializer},
        operation_id="refreshToken",
        auth=[],
        summary="Exchange a refresh credential",
        description=(
            "Returns a new access token and a new refresh credential, and invalidates "
            "the one presented. Rotation happens on every use, so a credential read "
            "from disk is useful only until the agent next refreshes. Presenting a "
            "credential twice returns refresh_reused and revokes the device, because a "
            "second presentation cannot be told from a stolen copy."
        ),
    )
    def post(self, request: Request) -> Response:
        serializer = RefreshSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            tokens = rotate_device_credential(
                serializer.validated_data["refresh_token"],
                source_ip=self._source_ip(request),
            )
        except RefreshTokenReusedError as exc:
            raise OverseeAPIError(ErrorCode.REFRESH_REUSED, detail=str(exc)) from exc
        except RefreshTokenRevokedError as exc:
            raise OverseeAPIError(ErrorCode.DEVICE_REVOKED, detail=str(exc)) from exc
        except (RefreshTokenUnknownError, RefreshTokenExpiredError) as exc:
            # One code for both, on purpose. Telling an unauthenticated caller
            # whether a credential exists but has expired, or never existed at
            # all, is an oracle for no benefit: the agent's response to either
            # is to enrol again.
            raise OverseeAPIError(ErrorCode.AUTHENTICATION_FAILED, detail=str(exc)) from exc

        return Response(
            {
                "access_token": tokens.access_token,
                "access_expires_at": tokens.access_expires_at,
                "refresh_token": tokens.refresh_token,
                "refresh_expires_at": tokens.refresh_expires_at,
            },
            status=status.HTTP_200_OK,
        )

    @staticmethod
    def _source_ip(request: Request) -> str | None:
        from apps.audit.middleware import client_ip

        return client_ip(request)
