"""Request shapes for the agent API.

None of these accept a device identifier. The device comes from the access
token and nothing else, so there is no field an agent could set to write
another device's data (specs/spec.md FR-S2).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.utils import timezone
from rest_framework import serializers

from apps.captures.models import CaptureGap
from apps.common.validators import validate_timezone

# An acknowledgement timestamped further ahead than this is not a clock being
# slightly wrong, it is a value that cannot be trusted.
MAX_ACKNOWLEDGEMENT_SKEW = timedelta(hours=24)


class DisplaySerializer(serializers.Serializer):
    """One display as the agent found it."""

    index = serializers.IntegerField(min_value=0, max_value=16)
    width = serializers.IntegerField(min_value=1, max_value=16384)
    height = serializers.IntegerField(min_value=1, max_value=16384)
    scale_factor = serializers.FloatField(min_value=0.5, max_value=8.0, required=False)
    is_primary = serializers.BooleanField(required=False, default=False)


class EnrollSerializer(serializers.Serializer):
    """What a workstation sends to join.

    This is the one agent endpoint with no device token, because the device
    does not exist yet. The enrolment key is the entire credential, which is
    why the endpoint is rate-limited.
    """

    enrollment_key = serializers.CharField(
        max_length=128,
        trim_whitespace=False,
        help_text="The organisation key from the agent's configuration file.",
    )
    hostname = serializers.CharField(max_length=200)
    machine_fingerprint = serializers.CharField(max_length=128)

    os_version = serializers.CharField(max_length=100, required=False, allow_blank=True)
    agent_version = serializers.CharField(max_length=40, required=False, allow_blank=True)
    os_username = serializers.CharField(max_length=200, required=False, allow_blank=True)
    os_user_sid = serializers.CharField(max_length=100, required=False, allow_blank=True)
    device_timezone = serializers.CharField(
        max_length=64,
        required=False,
        default="UTC",
        validators=[validate_timezone],
    )
    display_topology = DisplaySerializer(many=True, required=False, default=list)


class PolicyDocumentSerializer(serializers.Serializer):
    """The rules an agent runs under.

    Every value the agent needs is here, because an agent must hold no defaults
    of its own: one that invented a capture interval when a field was missing
    would be monitoring on terms nobody approved (specs/spec.md FR-L1).
    """

    policy_version = serializers.IntegerField(source="version")
    disclosure_text = serializers.CharField()
    disclosure_sha256 = serializers.CharField()

    capture_interval_seconds = serializers.IntegerField()
    interval_jitter_pct = serializers.IntegerField()
    min_capture_gap_seconds = serializers.IntegerField()
    idle_threshold_seconds = serializers.IntegerField()

    image_long_edge_px = serializers.IntegerField()
    webp_quality = serializers.IntegerField()
    max_image_bytes = serializers.IntegerField()

    max_spool_mb = serializers.IntegerField()
    heartbeat_interval_seconds = serializers.IntegerField()
    policy_poll_interval_seconds = serializers.IntegerField()

    pause_max_minutes = serializers.IntegerField()
    pause_daily_budget_minutes = serializers.IntegerField()
    blocked_processes = serializers.ListField(child=serializers.CharField())
    blocked_title_patterns = serializers.ListField(child=serializers.CharField())

    retention_days = serializers.IntegerField()


class ConsentSerializer(serializers.Serializer):
    """What an agent sends when the person accepts the monitoring notice."""

    disclosure_sha256 = serializers.RegexField(
        r"^[0-9a-f]{64}$",
        help_text="Digest of the exact disclosure text that was shown.",
    )
    acknowledged_at = serializers.DateTimeField(
        help_text="When the person accepted, from the workstation's clock."
    )
    os_username = serializers.CharField(max_length=200, required=False, allow_blank=True)
    agent_version = serializers.CharField(max_length=40, required=False, allow_blank=True)

    def validate_acknowledged_at(self, value: Any) -> Any:
        """Refuse a timestamp from the future.

        A workstation clock can drift, and a small difference is recorded
        rather than rejected. A day ahead is not drift, and accepting it would
        put the acknowledgement after captures it is supposed to precede.
        """
        if value > timezone.now() + MAX_ACKNOWLEDGEMENT_SKEW:
            raise serializers.ValidationError(
                "That acknowledgement is dated too far in the future. Check the workstation clock."
            )
        return value


def policy_document(policy: Any) -> dict[str, Any]:
    """The policy as an agent receives it.

    Built explicitly rather than by serializing the model, so adding a field to
    CapturePolicy cannot silently widen what agents are told, and the two
    computed values the agent needs (version and digest) sit alongside the
    stored ones.
    """
    return {
        "policy_version": policy.version,
        "disclosure_text": policy.disclosure_text,
        "disclosure_sha256": policy.disclosure_sha256,
        "capture_interval_seconds": policy.capture_interval_seconds,
        "interval_jitter_pct": policy.interval_jitter_pct,
        "min_capture_gap_seconds": policy.min_capture_gap_seconds,
        "idle_threshold_seconds": policy.idle_threshold_seconds,
        "image_long_edge_px": policy.image_long_edge_px,
        "webp_quality": policy.webp_quality,
        "max_image_bytes": policy.max_image_bytes,
        "max_spool_mb": policy.max_spool_mb,
        "heartbeat_interval_seconds": policy.heartbeat_interval_seconds,
        "policy_poll_interval_seconds": policy.policy_poll_interval_seconds,
        "pause_max_minutes": policy.pause_max_minutes,
        "pause_daily_budget_minutes": policy.pause_daily_budget_minutes,
        "blocked_processes": list(policy.blocked_processes or []),
        "blocked_title_patterns": list(policy.blocked_title_patterns or []),
        "retention_days": policy.retention_days,
    }


class CaptureGapSerializer(serializers.Serializer):
    """One stretch of time the agent destroyed before it could be sent.

    Reported with its window rather than as a count. A count alone would tell a
    reviewer that something went without telling them when, and "some captures
    were lost today" explains nothing about a quiet hour — which is the whole
    reason this is reported at all (specs/constitution.md P3).
    """

    reason = serializers.ChoiceField(
        choices=CaptureGap.Reason.choices,
        required=False,
        default=CaptureGap.Reason.QUOTA_EXCEEDED,
    )
    dropped_at = serializers.DateTimeField(help_text="When the agent destroyed them.")
    earliest_captured_at = serializers.DateTimeField(help_text="Start of the missing stretch.")
    latest_captured_at = serializers.DateTimeField(help_text="End of it.")
    capture_count = serializers.IntegerField(min_value=1)
    bytes_freed = serializers.IntegerField(min_value=0)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if attrs["latest_captured_at"] < attrs["earliest_captured_at"]:
            raise serializers.ValidationError(
                "A gap cannot end before it starts. Check the workstation clock."
            )
        return attrs


class HeartbeatSerializer(serializers.Serializer):
    """What an agent reports when it checks in.

    Limited to what the server cannot otherwise know. There is no field for the
    last capture time, because the server already knows when it last received
    one and a second answer to that question would only ever disagree with the
    first.
    """

    reported_at = serializers.DateTimeField(
        help_text="The time the workstation believes it is. Used to measure clock drift."
    )
    agent_version = serializers.CharField(
        max_length=40, required=False, allow_blank=True, default=""
    )
    policy_version_applied = serializers.IntegerField(
        min_value=1,
        required=False,
        allow_null=True,
        default=None,
        help_text="Policy version the agent is currently running.",
    )
    spool_depth = serializers.IntegerField(
        min_value=0,
        required=False,
        default=0,
        help_text="Captures waiting on the workstation. A rising number means uploads are failing.",
    )
    spool_bytes = serializers.IntegerField(min_value=0, required=False, default=0)
    paused_until = serializers.DateTimeField(
        required=False,
        allow_null=True,
        default=None,
        help_text="Pause the agent claims to be observing. Recorded as a claim, not a grant.",
    )
    dropped_captures = CaptureGapSerializer(
        many=True,
        required=False,
        default=list,
        help_text=(
            "Stretches of time whose captures the agent destroyed to stay inside its "
            "size cap. Reported here so the timeline can show an explained gap rather "
            "than silence. Safe to resend: the server converges on one record per window."
        ),
    )
