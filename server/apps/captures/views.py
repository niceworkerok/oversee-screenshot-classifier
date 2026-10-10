"""The capture upload endpoint."""

from __future__ import annotations

from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.request import Request
from rest_framework.response import Response

from apps.captures.serializers import (
    CaptureUploadResponseSerializer,
    CaptureUploadSerializer,
    LiveFrameResponseSerializer,
    LiveFrameUploadSerializer,
)
from apps.captures.services import (
    MAX_LIVE_FRAME_BYTES,
    DigestMismatchError,
    GroupBelongsToAnotherDeviceError,
    ImageTooLargeError,
    TimestampFromTheFutureError,
    UnsupportedImageError,
    record_suppressed_capture,
    store_capture,
    store_live_frame,
)
from apps.common.errors import ErrorCode, OverseeAPIError
from apps.devices.api import CapturingAgentAPIView

# Each refusal maps to the code the agent branches on. A digest mismatch means
# send it again; too large means re-encode smaller; a hijacked identifier means
# stop, because the agent is either broken or being misused
# (specs/design.md §4.5).
CAPTURE_ERROR_CODES = {
    DigestMismatchError: ErrorCode.DIGEST_MISMATCH,
    ImageTooLargeError: ErrorCode.IMAGE_TOO_LARGE,
    UnsupportedImageError: ErrorCode.VALIDATION_ERROR,
    TimestampFromTheFutureError: ErrorCode.VALIDATION_ERROR,
    GroupBelongsToAnotherDeviceError: ErrorCode.CROSS_DEVICE_WRITE,
}


class CaptureUploadView(CapturingAgentAPIView):
    """Accept one display's screenshot, or one explained absence.

    Requires consent, so nothing is stored about a person who has not been
    shown what is collected (specs/constitution.md P1).

    A single request per image rather than resumable chunks. At roughly 250 KB
    on an office network, retrying a whole upload is cheaper to build and to
    reason about than resuming a partial one, and the client-chosen identifier
    already makes retries safe.
    """

    # Multipart carries an image; a plain form body is what a suppressed capture
    # looks like, because it has no file at all. Driving the real endpoint showed
    # that requiring multipart refuses that request with an obscure 415, while
    # the Django test client always sends multipart and so never saw it.
    #
    # No JSON parser on purpose: one body shape for captures keeps the agent and
    # the server from disagreeing about how a file is encoded.
    parser_classes = (MultiPartParser, FormParser)
    serializer_class = CaptureUploadSerializer

    # Published as multipart only, although the parsers above accept both.
    #
    # The contract is what the agent's client is generated from, and a schema
    # offering two body shapes let the generator pick the one that cannot carry
    # a file: it produced a form-urlencoded request with the image converted to
    # a string, so the agent could not upload a screenshot at all. Found by the
    # first end-to-end run, where captures piled up on the workstation and
    # nothing reached the server.
    #
    # Multipart is the only encoding here that can carry an image, so it is the
    # only one advertised. The form parser stays because a suppressed capture
    # has no file and an older agent may still send it that way.
    @extend_schema(
        request={"multipart/form-data": CaptureUploadSerializer},
        responses={
            200: CaptureUploadResponseSerializer,
            201: CaptureUploadResponseSerializer,
        },
        operation_id="uploadCapture",
        summary="Upload a capture",
        description=(
            "Stores one display's screenshot. Multi-monitor captures send one request "
            "per display sharing a group_id. Sending the same group_id and "
            "display_index again returns 200 with the existing record rather than "
            "storing a duplicate, so an agent that never saw a response can retry "
            "safely. Send a suppression reason instead of an image when a capture was "
            "deliberately not taken."
        ),
    )
    def post(self, request: Request) -> Response:
        device = request.device  # type: ignore[attr-defined]

        serializer = CaptureUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        common = {
            "group_id": data["group_id"],
            "captured_at": data["captured_at"],
            "reason": data["reason"],
            "device_timezone": data.get("device_timezone", "UTC"),
            "foreground_process": data.get("foreground_process", ""),
            "display_count": data.get("display_count", 1),
        }

        try:
            if data.get("suppressed"):
                return self._record_suppressed(device, data, common)
            return self._store_image(device, data, common)
        except tuple(CAPTURE_ERROR_CODES) as exc:
            raise OverseeAPIError(CAPTURE_ERROR_CODES[type(exc)], detail=str(exc)) from exc

    def _store_image(self, device: object, data: dict, common: dict) -> Response:
        upload = data["image"]

        # Checked before reading, so an oversized file is refused without
        # pulling it into memory.
        limit = device.policy.max_image_bytes  # type: ignore[attr-defined]
        if upload.size > limit:
            raise ImageTooLargeError(
                f"The image is {upload.size} bytes; the policy allows {limit}."
            )

        screenshot, created = store_capture(
            device,  # type: ignore[arg-type]
            image_data=upload.read(),
            declared_sha256=data["sha256"],
            display_index=data["display_index"],
            foreground_title=data.get("foreground_title", ""),
            is_foreground_display=data.get("is_foreground_display", True),
            **common,
        )
        return Response(
            {
                "group_id": screenshot.group_id,
                "screenshot_id": screenshot.pk,
                "display_index": screenshot.display_index,
                "created": created,
                "suppressed": "",
            },
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    def _record_suppressed(self, device: object, data: dict, common: dict) -> Response:
        group, created = record_suppressed_capture(
            device,  # type: ignore[arg-type]
            suppressed=data["suppressed"],
            **common,
        )
        return Response(
            {
                "group_id": group.pk,
                "screenshot_id": None,
                "display_index": data["display_index"],
                "created": created,
                "suppressed": group.suppressed,
            },
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class LiveFrameView(CapturingAgentAPIView):
    """Accept the newest preview frame from a device.

    PUT rather than POST, because there is exactly one frame per device and
    sending another replaces it. Repeating the request is harmless by
    construction, which is the behaviour an agent on a flaky network needs
    without any client-chosen identifier to arrange it.

    Requires consent like any other monitoring data: a preview is still a
    picture of somebody's screen (specs/constitution.md P1).
    """

    parser_classes = (MultiPartParser, FormParser)
    serializer_class = LiveFrameUploadSerializer

    # Multipart only, for the reason given on the capture endpoint above: a
    # live frame is always an image, and advertising a body shape that cannot
    # carry one is how the generated client ended up unable to send it.
    @extend_schema(
        request={"multipart/form-data": LiveFrameUploadSerializer},
        responses={200: LiveFrameResponseSerializer},
        operation_id="sendLiveFrame",
        summary="Send a live preview frame",
        description=(
            "Replaces this device's single preview frame. Frames are never retained, "
            "never appear in capture history, and are not a substitute for a capture: "
            "a frame that fails to upload should be dropped rather than queued, "
            "because a stale preview is worth nothing."
        ),
    )
    def put(self, request: Request) -> Response:
        device = request.device  # type: ignore[attr-defined]

        serializer = LiveFrameUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        upload = data["image"]
        # Checked before reading, so an oversized frame is refused without
        # pulling it into memory.
        if upload.size > MAX_LIVE_FRAME_BYTES:
            raise OverseeAPIError(
                ErrorCode.IMAGE_TOO_LARGE,
                detail=(
                    f"The frame is {upload.size} bytes; a live frame may be at most "
                    f"{MAX_LIVE_FRAME_BYTES}."
                ),
            )

        try:
            frame = store_live_frame(
                device,
                image_data=upload.read(),
                declared_sha256=data["sha256"],
                captured_at=data["captured_at"],
            )
        except tuple(CAPTURE_ERROR_CODES) as exc:
            raise OverseeAPIError(CAPTURE_ERROR_CODES[type(exc)], detail=str(exc)) from exc

        return Response(
            {
                "received_at": frame.received_at,
                "width": frame.width,
                "height": frame.height,
                "byte_size": frame.byte_size,
            },
            status=status.HTTP_200_OK,
        )
