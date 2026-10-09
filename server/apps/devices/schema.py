"""How the agent API describes itself in the OpenAPI schema.

The schema is not documentation here, it is the source the C# client is
generated from (specs/constitution.md P6). An authenticator the schema cannot
describe produces a client that does not know how to authenticate, so this is
registered rather than left as a warning.
"""

from __future__ import annotations

from typing import Any

from drf_spectacular.extensions import OpenApiAuthenticationExtension


class DeviceAccessTokenScheme(OpenApiAuthenticationExtension):
    target_class = "apps.devices.auth.DeviceJWTAuthentication"
    name = "DeviceAccessToken"

    def get_security_definition(self, auto_schema: Any) -> dict[str, Any]:  # noqa: ARG002
        return {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "JWT",
            "description": (
                "Short-lived access token naming one device, issued at enrolment and "
                "renewed with the device's refresh credential. Fifteen minutes by "
                "default, because a stolen access token cannot be withdrawn before it "
                "expires."
            ),
        }
