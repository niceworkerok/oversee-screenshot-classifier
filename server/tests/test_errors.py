"""The API error contract.

Every ErrorCode is exercised, because the Windows agent branches on these
values: a code that silently changes status, or stops being emitted, breaks a
client we cannot update as easily as the server.
"""

from __future__ import annotations

import json

import pytest
from rest_framework import exceptions as drf_exceptions
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory
from rest_framework.views import APIView

from apps.common.errors import (
    ERROR_SPECS,
    PROBLEM_CONTENT_TYPE,
    PROBLEM_TYPE_PREFIX,
    ErrorCode,
    OverseeAPIError,
    problem_exception_handler,
)

factory = APIRequestFactory()


class _RaisingView(APIView):
    """Raises whatever it was constructed with, so the real DRF dispatch path
    (and therefore the configured exception handler) runs."""

    authentication_classes = ()
    permission_classes = ()
    exception: Exception = RuntimeError("not set")

    def get(self, request: object) -> Response:
        raise self.exception


def call_view(exception: Exception) -> Response:
    view = _RaisingView.as_view(exception=exception)
    response = view(factory.get("/test/path"))
    response.render()
    return response


def body_of(response: Response) -> dict:
    return json.loads(response.content)


class TestEveryErrorCode:
    @pytest.mark.parametrize("code", list(ErrorCode))
    def test_code_round_trips_through_the_handler(self, code: ErrorCode) -> None:
        response = call_view(OverseeAPIError(code))
        body = body_of(response)

        assert response.status_code == ERROR_SPECS[code].status
        assert body["code"] == code.value
        assert body["status"] == ERROR_SPECS[code].status
        assert body["type"] == f"{PROBLEM_TYPE_PREFIX}{code.value}"
        assert body["title"]
        assert body["detail"]

    @pytest.mark.parametrize("code", list(ErrorCode))
    def test_every_code_is_served_as_problem_json(self, code: ErrorCode) -> None:
        response = call_view(OverseeAPIError(code))
        assert response["Content-Type"] == PROBLEM_CONTENT_TYPE

    def test_every_code_has_a_spec(self) -> None:
        """A new code without a spec would raise KeyError at the worst moment."""
        assert set(ERROR_SPECS) == set(ErrorCode)


class TestDesignDocumentStatuses:
    """Statuses from the table in specs/design.md §4.5, asserted literally.

    Written out rather than read from ERROR_SPECS so that editing the code
    cannot quietly edit the expectation too.
    """

    @pytest.mark.parametrize(
        ("code", "expected_status"),
        [
            (ErrorCode.VALIDATION_ERROR, 400),
            (ErrorCode.TOKEN_EXPIRED, 401),
            (ErrorCode.REFRESH_REUSED, 401),
            (ErrorCode.DEVICE_REVOKED, 403),
            (ErrorCode.CROSS_DEVICE_WRITE, 403),
            (ErrorCode.DIGEST_MISMATCH, 409),
            (ErrorCode.IMAGE_TOO_LARGE, 413),
            (ErrorCode.CONSENT_REQUIRED, 451),
            (ErrorCode.RATE_LIMITED, 429),
            (ErrorCode.SERVER_STORAGE_FULL, 507),
        ],
    )
    def test_status_matches_the_design_document(
        self, code: ErrorCode, expected_status: int
    ) -> None:
        assert ERROR_SPECS[code].status == expected_status


class TestDrfExceptionMapping:
    @pytest.mark.parametrize(
        ("exception", "expected_code"),
        [
            (drf_exceptions.ParseError(), ErrorCode.PARSE_ERROR),
            (drf_exceptions.NotFound(), ErrorCode.NOT_FOUND),
            (drf_exceptions.NotAuthenticated(), ErrorCode.AUTHENTICATION_REQUIRED),
            (drf_exceptions.AuthenticationFailed(), ErrorCode.AUTHENTICATION_FAILED),
            (drf_exceptions.PermissionDenied(), ErrorCode.PERMISSION_DENIED),
            (drf_exceptions.MethodNotAllowed("POST"), ErrorCode.METHOD_NOT_ALLOWED),
            (drf_exceptions.UnsupportedMediaType("text/csv"), ErrorCode.UNSUPPORTED_MEDIA_TYPE),
            (drf_exceptions.Throttled(wait=30), ErrorCode.RATE_LIMITED),
        ],
    )
    def test_drf_exception_maps_to_our_code(
        self, exception: Exception, expected_code: ErrorCode
    ) -> None:
        body = body_of(call_view(exception))
        assert body["code"] == expected_code.value

    def test_django_http404_becomes_not_found(self) -> None:
        from django.http import Http404

        body = body_of(call_view(Http404()))
        assert body["code"] == ErrorCode.NOT_FOUND.value

    def test_django_permission_denied_becomes_permission_denied(self) -> None:
        from django.core.exceptions import PermissionDenied

        body = body_of(call_view(PermissionDenied()))
        assert body["code"] == ErrorCode.PERMISSION_DENIED.value


class TestValidationErrors:
    def test_field_errors_are_a_flat_list(self) -> None:
        class CaptureSerializer(serializers.Serializer):
            display_index = serializers.IntegerField(min_value=0)
            sha256 = serializers.CharField(min_length=64, max_length=64)

        serializer = CaptureSerializer(data={"display_index": -1, "sha256": "short"})
        serializer.is_valid()
        body = body_of(call_view(drf_exceptions.ValidationError(serializer.errors)))

        assert body["code"] == ErrorCode.VALIDATION_ERROR.value
        fields = {entry["field"] for entry in body["errors"]}
        assert fields == {"display_index", "sha256"}
        for entry in body["errors"]:
            assert entry["messages"]

    def test_non_field_error_is_still_a_list(self) -> None:
        body = body_of(call_view(drf_exceptions.ValidationError("something is wrong")))
        assert body["errors"] == [{"field": "non_field_errors", "messages": ["something is wrong"]}]

    def test_detail_stays_a_string_when_errors_are_structured(self) -> None:
        """`detail` must never become a stringified dict; that shape belongs in
        `errors`, so a client can rely on detail being human-readable text."""
        body = body_of(call_view(drf_exceptions.ValidationError({"a": ["bad"]})))
        assert isinstance(body["detail"], str)
        assert "{" not in body["detail"]


class TestRetryAfter:
    def test_throttled_sets_retry_after(self) -> None:
        response = call_view(drf_exceptions.Throttled(wait=30))
        assert response["Retry-After"] == "31"

    def test_explicit_retry_after_is_used(self) -> None:
        response = call_view(OverseeAPIError(ErrorCode.SERVER_STORAGE_FULL, retry_after=600))
        assert response["Retry-After"] == "600"

    def test_absent_when_not_applicable(self) -> None:
        response = call_view(OverseeAPIError(ErrorCode.DEVICE_REVOKED))
        assert "Retry-After" not in response


class TestUnexpectedExceptions:
    def test_non_api_exception_is_not_swallowed(self) -> None:
        """A genuine bug must reach Django's handler with its traceback.

        Returning a tidy 500 problem document here would hide the failure and
        leave nothing to debug from.
        """
        assert problem_exception_handler(RuntimeError("boom"), {}) is None


class TestProblemDocumentShape:
    def test_instance_is_the_request_path(self) -> None:
        body = body_of(call_view(OverseeAPIError(ErrorCode.DEVICE_REVOKED)))
        assert body["instance"] == "/test/path"

    def test_type_is_a_uri(self) -> None:
        body = body_of(call_view(OverseeAPIError(ErrorCode.DEVICE_REVOKED)))
        assert body["type"].startswith("urn:")

    def test_custom_detail_overrides_the_default_title(self) -> None:
        response = call_view(
            OverseeAPIError(ErrorCode.DIGEST_MISMATCH, detail="chunk 3 did not match")
        )
        body = body_of(response)
        assert body["detail"] == "chunk 3 did not match"
        assert body["title"] == ERROR_SPECS[ErrorCode.DIGEST_MISMATCH].title
