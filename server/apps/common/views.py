"""Health probe endpoints.

Plain Django views, not DRF, so they stay outside the API's authentication
defaults and outside the OpenAPI schema. Both are unauthenticated and expose
no data about the deployment beyond whether it is serving.
"""

from __future__ import annotations

from django.http import HttpRequest, JsonResponse

from apps.common.health import run_readiness_checks


def healthz(request: HttpRequest) -> JsonResponse:  # noqa: ARG001 - Django view signature
    """Liveness: this process is running and can answer a request.

    Touches nothing external on purpose. A liveness probe that checks the
    database restarts the application when the database hiccups, which fixes
    nothing and loses the in-flight uploads.
    """
    return JsonResponse({"status": "ok"})


def readyz(request: HttpRequest) -> JsonResponse:  # noqa: ARG001
    """Readiness: this process can accept a capture upload right now.

    Returns 503 when any check fails, so the reverse proxy stops sending
    traffic while agents keep spooling locally and retrying.
    """
    results = run_readiness_checks()
    ready = all(result.ok for result in results)
    payload = {
        "status": "ready" if ready else "not_ready",
        "checks": [
            {"name": r.name, "ok": r.ok, **({"detail": r.detail} if r.detail else {})}
            for r in results
        ],
    }
    return JsonResponse(payload, status=200 if ready else 503)
