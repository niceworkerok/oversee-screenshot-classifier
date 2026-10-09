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

# An acknowledgement timestamped further ahead than this is not a clock being
# slightly wrong, it is a value that cannot be trusted.
MAX_ACKNOWLEDGEMENT_SKEW = timedelta(hours=24)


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


class ConsentResponseSerializer(serializers.Serializer):
    """What the agent learns after recording consent.

    Declared rather than left to be inferred, because the generated C# client
    is built from this shape (specs/constitution.md P6).
    """

    device_status = serializers.CharField(help_text="The device's status after recording.")
    policy_version = serializers.IntegerField(help_text="Policy version acknowledged.")
    acknowledged_at = serializers.DateTimeField()
    may_capture = serializers.BooleanField(help_text="Whether the agent may now send captures.")
