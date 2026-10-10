"""Request shapes for capture upload.

No device identifier appears here. The device comes from the access token, so
there is no field an agent could set to write another device's data
(specs/spec.md FR-S2). The capture identifier *is* client-chosen, which is what
makes a retry safe, and the service checks that an existing identifier belongs
to the caller.
"""

from __future__ import annotations

from typing import Any

from rest_framework import serializers

from apps.captures.models import CaptureReason, SuppressionReason
from apps.common.validators import validate_timezone


class CaptureUploadSerializer(serializers.Serializer):
    """One display's screenshot, or one deliberately suppressed moment."""

    group_id = serializers.UUIDField(
        help_text=(
            "Identifier the agent assigned to this capture instant. Shared by every "
            "display in the same moment, and the same value on a retry."
        )
    )
    captured_at = serializers.DateTimeField(help_text="When the agent took it, in UTC.")
    reason = serializers.ChoiceField(choices=CaptureReason.choices)
    device_timezone = serializers.CharField(
        max_length=64, required=False, default="UTC", validators=[validate_timezone]
    )

    display_index = serializers.IntegerField(min_value=0, max_value=16, default=0)
    display_count = serializers.IntegerField(min_value=1, max_value=16, default=1)
    is_foreground_display = serializers.BooleanField(required=False, default=True)

    foreground_process = serializers.CharField(
        max_length=200, required=False, allow_blank=True, default=""
    )
    foreground_title = serializers.CharField(
        max_length=500, required=False, allow_blank=True, default=""
    )

    # Present for a real capture, absent for a suppressed one.
    image = serializers.FileField(required=False, allow_null=True)
    # Nullable as well as optional, and the difference is not cosmetic. A field
    # published as a non-nullable string makes the generated agent client reject
    # it client-side when it is absent, which is exactly the suppressed case:
    # no image, so no digest. The first end-to-end run spooled suppressed
    # captures that the agent then refused to send, having thrown before it
    # reached the network. Declaring it nullable says what was always true.
    sha256 = serializers.RegexField(
        r"^[0-9a-f]{64}$",
        required=False,
        allow_null=True,
        allow_blank=False,
        help_text="Digest of the image bytes, so a truncated upload is refused.",
    )

    # Absent means "not suppressed". Deliberately not a blank member of the
    # enum: an empty string standing for "none of these" is a Django form
    # artefact, and it published as a two-branch oneOf that no generated client
    # can express — the C# generator produced a default naming an enum value
    # that does not exist, and the build caught it.
    suppressed = serializers.ChoiceField(
        choices=SuppressionReason.choices,
        required=False,
        allow_null=True,
        default=None,
        help_text=(
            "Set instead of an image when the moment was deliberately not captured. "
            "Omit the field entirely when a picture was taken."
        ),
    )

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """An upload is either an image or an explained absence, never both.

        Allowing both would let an agent send a picture while labelling the
        moment as suppressed, which is exactly the claim a reviewer has to be
        able to trust.
        """
        has_image = attrs.get("image") is not None
        suppressed = attrs.get("suppressed") or ""

        if has_image and suppressed:
            raise serializers.ValidationError(
                "Send either an image or a suppression reason, not both."
            )
        if not has_image and not suppressed:
            raise serializers.ValidationError(
                "Send an image, or a suppression reason explaining why there is none."
            )
        if has_image and not attrs.get("sha256"):
            raise serializers.ValidationError({"sha256": "Required when an image is sent."})
        return attrs


class CaptureUploadResponseSerializer(serializers.Serializer):
    """What the agent learns after an upload.

    `created` is false when this capture was already stored, which tells a
    retrying agent it may delete its local copy.
    """

    group_id = serializers.UUIDField()
    screenshot_id = serializers.UUIDField(allow_null=True)
    display_index = serializers.IntegerField()
    created = serializers.BooleanField()
    suppressed = serializers.CharField(allow_blank=True)


class LiveFrameUploadSerializer(serializers.Serializer):
    """The newest preview frame from a device.

    Smaller than a capture upload because there is less to say about it. There
    is no capture identifier, because a frame is not a retryable unit of work:
    a frame that fails to upload is dropped rather than resent, since by the
    time it arrived it would no longer be live. There is no display index
    either, because the live wall shows one tile per device.
    """

    captured_at = serializers.DateTimeField(help_text="When the agent took the frame, in UTC.")
    image = serializers.FileField(help_text="A small WebP preview of the primary display.")
    sha256 = serializers.RegexField(
        r"^[0-9a-f]{64}$",
        help_text="Digest of the frame bytes, so a truncated upload is refused.",
    )


class LiveFrameResponseSerializer(serializers.Serializer):
    """What the agent learns after sending a frame."""

    received_at = serializers.DateTimeField()
    width = serializers.IntegerField()
    height = serializers.IntegerField()
    byte_size = serializers.IntegerField()
