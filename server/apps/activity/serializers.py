"""Request shapes for the activity batch endpoint.

No device identifier appears here. The device comes from the access token, so
there is no field an agent could set to write another device's day
(`specs/spec.md` FR-S2).
"""

from __future__ import annotations

from typing import Any

from rest_framework import serializers

from apps.activity.models import MAX_INTERVALS_PER_BATCH, IntervalKind
from apps.common.validators import validate_timezone


class ActivityIntervalSerializer(serializers.Serializer):
    """One closed stretch of observed activity."""

    client_interval_id = serializers.UUIDField(
        help_text=(
            "The agent's identifier for this interval. Sending it again is how a "
            "replayed batch is recognised rather than stored twice."
        )
    )
    kind = serializers.ChoiceField(choices=IntervalKind.choices)
    started_at = serializers.DateTimeField(help_text="When the interval began, in UTC.")
    ended_at = serializers.DateTimeField(help_text="When it ended, in UTC.")
    device_timezone = serializers.CharField(
        max_length=64, required=False, default="UTC", validators=[validate_timezone]
    )
    foreground_process = serializers.CharField(
        max_length=200, required=False, allow_blank=True, default=""
    )
    foreground_title = serializers.CharField(
        max_length=500, required=False, allow_blank=True, default=""
    )

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """A foreground interval has to name the application it is about.

        Without that the row says only "someone was working", which attributes
        to nothing and would surface as Uncategorised for a reason that is the
        agent's fault rather than the administrator's missing rule
        (specs/spec.md FR-T3).
        """
        if attrs["kind"] == IntervalKind.FOREGROUND and not attrs.get("foreground_process"):
            raise serializers.ValidationError(
                {"foreground_process": "Required for a foreground interval."}
            )
        return attrs


class ActivityBatchSerializer(serializers.Serializer):
    """A batch of intervals, as the agent's telemetry worker sends them."""

    intervals = serializers.ListField(
        child=ActivityIntervalSerializer(),
        min_length=1,
        max_length=MAX_INTERVALS_PER_BATCH,
        help_text=(
            f"Up to {MAX_INTERVALS_PER_BATCH} intervals, so one request cannot carry "
            "a month of backlog."
        ),
    )


class IntervalResultSerializer(serializers.Serializer):
    """What happened to one interval.

    Reported per interval rather than for the batch as a whole, so one bad
    interval in a backlog of five hundred does not block the rest.
    """

    client_interval_id = serializers.UUIDField()
    outcome = serializers.ChoiceField(choices=["stored", "duplicate", "rejected"])
    code = serializers.CharField(
        allow_blank=True, help_text="Why it was refused. Blank unless the outcome is rejected."
    )
    detail = serializers.CharField(allow_blank=True)


class ActivityBatchResponseSerializer(serializers.Serializer):
    """What the agent learns after sending a batch.

    The counts are a summary; `results` is the part that decides what the agent
    may delete from its own queue.
    """

    stored = serializers.IntegerField()
    duplicates = serializers.IntegerField()
    rejected = serializers.IntegerField()
    results = IntervalResultSerializer(many=True)
