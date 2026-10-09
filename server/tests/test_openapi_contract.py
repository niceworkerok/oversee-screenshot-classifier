"""The published contract.

`server/openapi/schema.json` is committed, and the C# client is generated from
it rather than hand-written. That only means anything if the committed file
still describes the running server, so the first test here is a drift check: it
regenerates the schema and compares. It runs in the normal suite rather than
only in CI, because the person who needs to know the contract moved is the one
who just moved it.

The rest check properties a generated client depends on and that no single
endpoint's own tests would catch — every agent operation requiring the device
token, every operation having a name somebody chose, and no request body
carrying a construct that cannot be expressed in a typed client.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.urls import reverse
from drf_spectacular.generators import SchemaGenerator

SCHEMA_PATH = Path(settings.BASE_DIR) / "openapi" / "schema.json"

REGENERATE = (
    "Regenerate it with:\n"
    "    cd server && uv run python manage.py spectacular "
    "--fail-on-warn --format openapi-json --file openapi/schema.json"
)

# Every operation the agent performs, named deliberately: these become the
# method names on the generated C# client, so renaming one is a breaking
# change to the client and should be a visible edit here.
EXPECTED_OPERATIONS = {
    "enrollDevice": ("/api/v1/agent/enroll", "post"),
    "getPolicy": ("/api/v1/agent/policy", "get"),
    "recordConsent": ("/api/v1/agent/consent", "post"),
    "uploadCapture": ("/api/v1/agent/captures", "post"),
    "sendLiveFrame": ("/api/v1/agent/live-frame", "put"),
    "reportIntervals": ("/api/v1/agent/events", "post"),
    "sendHeartbeat": ("/api/v1/agent/heartbeat", "post"),
    "refreshToken": ("/api/v1/agent/token/refresh", "post"),
}

# Enrolment is how a device gets its first credential, and refresh is what it
# calls because its access token has expired. Requiring a token for either
# would be circular. Everything else carries the device access token.
UNAUTHENTICATED_OPERATIONS = {"enrollDevice", "refreshToken"}


def generated_schema() -> dict[str, Any]:
    """The schema as the running code describes itself."""
    return SchemaGenerator().get_schema(request=None, public=True)


def committed_schema() -> dict[str, Any]:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def operations(schema: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        operation["operationId"]: operation
        for methods in schema["paths"].values()
        for operation in methods.values()
    }


def describe_differences(committed: dict[str, Any], live: dict[str, Any]) -> list[str]:
    """Say what moved, not just that something did.

    A bare "these differ" sends the reader to a diff of a forty-thousand
    character file. Naming the operations and components that changed is
    usually enough to recognise the edit that caused it.
    """
    lines = []

    live_ops, committed_ops = set(operations(live)), set(operations(committed))
    if added := sorted(live_ops - committed_ops):
        lines.append(f"operations only on the server: {added}")
    if removed := sorted(committed_ops - live_ops):
        lines.append(f"operations only in the file: {removed}")

    for name in sorted(live_ops & committed_ops):
        if operations(live)[name] != operations(committed)[name]:
            lines.append(f"operation changed: {name}")

    live_components = live["components"]["schemas"]
    committed_components = committed["components"]["schemas"]
    if added := sorted(set(live_components) - set(committed_components)):
        lines.append(f"schemas only on the server: {added}")
    if removed := sorted(set(committed_components) - set(live_components)):
        lines.append(f"schemas only in the file: {removed}")

    for name in sorted(set(live_components) & set(committed_components)):
        if live_components[name] == committed_components[name]:
            continue
        live_fields = set(live_components[name].get("properties", {}))
        committed_fields = set(committed_components[name].get("properties", {}))
        detail = ""
        if gained := sorted(live_fields - committed_fields):
            detail += f" gained {gained}"
        if lost := sorted(committed_fields - live_fields):
            detail += f" lost {lost}"
        lines.append(f"schema changed: {name}{detail or ' (a field definition moved)'}")

    return lines or ["the difference is outside paths and components"]


@pytest.fixture
def schema() -> dict[str, Any]:
    return committed_schema()


class TestTheCommittedSchemaIsCurrent:
    def test_the_file_exists(self) -> None:
        assert SCHEMA_PATH.is_file(), f"{SCHEMA_PATH} is missing. {REGENERATE}"

    def test_it_matches_the_running_server(self) -> None:
        """The drift check.

        A serializer change that is not reflected in the committed schema would
        otherwise ship a C# client that disagrees with the server, and the
        disagreement would surface as a deserialisation failure on somebody's
        workstation rather than here.
        """
        live = generated_schema()
        committed = committed_schema()

        if live == committed:
            return

        pytest.fail(
            "The committed OpenAPI schema no longer matches the server.\n"
            + "\n".join(describe_differences(committed, live))
            + f"\n{REGENERATE}"
        )


class TestEveryOperationIsNamed:
    def test_the_expected_operations_are_present(self, schema: dict[str, Any]) -> None:
        assert set(operations(schema)) == set(EXPECTED_OPERATIONS)

    @pytest.mark.parametrize(("name", "location"), sorted(EXPECTED_OPERATIONS.items()))
    def test_an_operation_is_where_it_says_it_is(
        self, schema: dict[str, Any], name: str, location: tuple[str, str]
    ) -> None:
        path, method = location

        assert method in schema["paths"][path]
        assert schema["paths"][path][method]["operationId"] == name

    def test_no_operation_keeps_a_generated_name(self, schema: dict[str, Any]) -> None:
        """drf-spectacular's defaults produce names like
        `agent_live_frame_update`, which generate unreadable C# methods. Each
        one is named on the view instead."""
        for name in operations(schema):
            assert "_" not in name, f"{name} looks auto-generated rather than chosen"


class TestAuthenticationIsInTheContract:
    """A client has to know which calls need a token before it makes them."""

    def test_the_device_token_is_the_only_scheme(self, schema: dict[str, Any]) -> None:
        assert set(schema["components"]["securitySchemes"]) == {"DeviceAccessToken"}

    def test_it_is_a_bearer_token(self, schema: dict[str, Any]) -> None:
        scheme = schema["components"]["securitySchemes"]["DeviceAccessToken"]

        assert scheme["type"] == "http"
        assert scheme["scheme"] == "bearer"

    @pytest.mark.parametrize("name", sorted(set(EXPECTED_OPERATIONS) - UNAUTHENTICATED_OPERATIONS))
    def test_an_operation_requires_the_device_token(
        self, schema: dict[str, Any], name: str
    ) -> None:
        security = operations(schema)[name].get("security") or []

        assert any("DeviceAccessToken" in option for option in security), (
            f"{name} does not require a token in the published contract"
        )

    def test_enrolment_is_the_only_unauthenticated_operation(self, schema: dict[str, Any]) -> None:
        """It is how a device gets a token, so requiring one would be
        circular."""
        open_operations = {
            name for name, operation in operations(schema).items() if not operation.get("security")
        }

        assert open_operations == UNAUTHENTICATED_OPERATIONS

    def test_the_document_declares_no_global_requirement(self, schema: dict[str, Any]) -> None:
        """The generator marks an unauthenticated operation by leaving its
        security key out, and an absent key means "inherit the document
        default". With no document default there is nothing to inherit, so
        enrolment stays open on purpose rather than by accident — and adding a
        global requirement later would silently make it demand a token the
        device cannot have yet."""
        assert "security" not in schema


class TestTheContractCanBeGenerated:
    """Constructs a typed client cannot express, caught here rather than by a
    compiler on somebody else's machine."""

    def test_no_request_body_uses_a_blank_enum(self, schema: dict[str, Any]) -> None:
        """A choice field that also allows an empty string publishes as a
        two-branch oneOf, and a generator flattens it into a default naming an
        enum member that does not exist. Absence is how a client says "none of
        these"."""
        schemas = schema["components"]["schemas"]
        blank_enums = [
            name for name, definition in schemas.items() if definition.get("enum") == [""]
        ]

        assert not blank_enums, f"{blank_enums} cannot be expressed in a typed client"

    def test_every_operation_declares_a_response_body(self, schema: dict[str, Any]) -> None:
        for name, operation in operations(schema).items():
            successes = [code for code in operation["responses"] if code.startswith(("2", "3"))]
            assert successes, f"{name} declares no success response"

    def test_every_request_schema_is_a_named_component(self, schema: dict[str, Any]) -> None:
        """An inline anonymous body generates an anonymous C# class, which is
        unusable from calling code."""
        for name, operation in operations(schema).items():
            for content in operation.get("requestBody", {}).get("content", {}).values():
                assert "$ref" in content["schema"], f"{name} has an inline request body"

    def test_the_multipart_operations_are_the_ones_that_carry_images(
        self, schema: dict[str, Any]
    ) -> None:
        """Everything else is JSON only. DRF would otherwise accept form bodies
        everywhere, and the contract would claim three ways to enrol a
        workstation when there is one."""
        multipart = {
            name
            for name, operation in operations(schema).items()
            if "multipart/form-data" in operation.get("requestBody", {}).get("content", {})
        }

        assert multipart == {"uploadCapture", "sendLiveFrame"}


@pytest.mark.django_db
class TestTheServedSchemaIsNotPublic:
    """The committed file is what the client is generated from, so the route
    can be locked down without costing the build anything. An unauthenticated
    endpoint enumerating every field of a monitoring API is free
    reconnaissance.
    """

    def test_an_anonymous_visitor_is_refused(self, client: Any) -> None:
        response = client.get(reverse("schema"))

        assert response.status_code in (401, 403)

    def test_the_docs_page_is_refused_too(self, client: Any) -> None:
        response = client.get(reverse("api-docs"))

        assert response.status_code in (401, 403)

    def test_a_non_staff_user_is_refused(self, client: Any) -> None:
        # force_login because django-axes needs a request to authenticate, and
        # this test is about authorisation rather than the login flow.
        client.force_login(User.objects.create_user(username="dana"))

        response = client.get(reverse("schema"))

        assert response.status_code in (401, 403)

    def test_an_administrator_may_read_it(self, client: Any) -> None:
        client.force_login(
            User.objects.create_superuser(username="admin", email="admin@example.com")
        )

        response = client.get(reverse("schema"))

        assert response.status_code == 200

    def test_what_it_serves_is_what_is_committed(self, client: Any) -> None:
        """So an operator reading the live schema and a developer reading the
        file are looking at the same contract."""
        client.force_login(
            User.objects.create_superuser(username="admin", email="admin@example.com")
        )

        served = client.get(reverse("schema"), HTTP_ACCEPT="application/json")

        assert served.status_code == 200
        assert operations(served.json()).keys() == operations(committed_schema()).keys()
