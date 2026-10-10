"""The activity batch endpoint."""

from __future__ import annotations

from dataclasses import asdict

from rest_framework import status
from rest_framework.parsers import JSONParser
from rest_framework.request import Request
from rest_framework.response import Response

from apps.activity.serializers import (
    ActivityBatchSerializer,
)
from apps.activity.services import ingest_intervals
from apps.devices.api import CapturingAgentAPIView


class ActivityBatchView(CapturingAgentAPIView):
    """Accept a batch of observed activity intervals.

    Requires consent like any other monitoring data. What a person had open and
    for how long is information about them even without a picture of it
    (specs/constitution.md P1).

    Always 200, even when some intervals were refused. The batch itself was
    processed; the per-interval verdicts in the body are what the agent acts on.
    A 4xx would tell a retrying agent to send the whole backlog again, including
    the intervals that were stored successfully.
    """

    parser_classes = (JSONParser,)
    serializer_class = ActivityBatchSerializer

    def post(self, request: Request) -> Response:
        device = request.device  # type: ignore[attr-defined]

        serializer = ActivityBatchSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        batch = ingest_intervals(device, serializer.validated_data["intervals"])

        return Response(
            {
                "stored": batch.stored,
                "duplicates": batch.duplicates,
                "rejected": len(batch.rejected),
                "results": [asdict(result) for result in batch.results],
            },
            status=status.HTTP_200_OK,
        )
