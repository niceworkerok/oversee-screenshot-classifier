"""Agent endpoints for consent."""

from __future__ import annotations

from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response

from apps.common.errors import ErrorCode, OverseeAPIError
from apps.devices.api import AgentAPIView
from apps.devices.serializers import ConsentResponseSerializer, ConsentSerializer
from apps.devices.services import StaleDisclosureError, consent_is_current, record_consent


class ConsentView(AgentAPIView):
    """Record that the person at a workstation accepted the monitoring notice.

    Reachable by a device still awaiting consent — it has to be, since this is
    how a device stops awaiting it. The policy endpoint is the other one, which
    is where the agent gets the wording to show.
    """

    serializer_class = ConsentSerializer

    @extend_schema(
        request=ConsentSerializer,
        responses={200: ConsentResponseSerializer},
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
