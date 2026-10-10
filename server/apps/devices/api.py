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
from apps.devices.permissions import DeviceMayCapture, IsEnrolledDevice


class AgentAPIView(APIView):
    """An endpoint an enrolled device may call, consented or not.

    For policy, consent and heartbeat: a device that has not yet shown its
    disclosure still has to read its rules and record the acknowledgement.
    """

    authentication_classes = (DeviceTokenAuthentication,)
    permission_classes = (IsEnrolledDevice,)


class CapturingAgentAPIView(AgentAPIView):
    """An endpoint that accepts monitoring data.

    Adds the consent requirement, so nothing can be stored about a person who
    has not been told they are being monitored.
    """

    permission_classes = (DeviceMayCapture,)
