"""Base views for the agent API.

Device authentication is attached here, per view, rather than in
DEFAULT_AUTHENTICATION_CLASSES. A global default would mean every view in the
project accepted a device access token, including the dashboard — so a mistake
in one place would widen what a stolen agent credential can reach. Opting in
keeps that surface to the endpoints that actually serve agents.
"""

from __future__ import annotations

from rest_framework.views import APIView

from apps.devices.auth import DeviceTokenAuthentication
from apps.devices.permissions import IsEnrolledDevice


class AgentAPIView(APIView):
    """An endpoint an enrolled device may call."""

    authentication_classes = (DeviceTokenAuthentication,)
    permission_classes = (IsEnrolledDevice,)


class CapturingAgentAPIView(AgentAPIView):
    """An endpoint that accepts monitoring data.

    Identical to its base since the monitoring notice was removed on
    2026-10-11 — it used to add the consent requirement, so nothing could be
    stored about a person who had not been told. Kept as a separate name
    because these are the endpoints that store something about a person, and
    this is where a condition would go if one is ever put back
    (`specs/plan.md` §2.7).
    """
