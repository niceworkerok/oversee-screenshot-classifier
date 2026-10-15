"""Health probe endpoints.

Plain Django views, not DRF, so they stay outside the API's authentication
defaults and outside the OpenAPI schema. Both are unauthenticated and expose
no data about the deployment beyond whether it is serving.
"""

from __future__ import annotations

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render

from apps.common.health import run_readiness_checks


def csrf_failure(request: HttpRequest, reason: str = "") -> HttpResponse:  # noqa: ARG001
    """A friendly page when a form's CSRF token no longer matches.

    Django's own CSRF page is a wall of yellow debug text that reads as the
    product being broken, when the real cause is almost always harmless: the
    form sat open too long, or the person signed in again in another tab and
    the token rotated. It happens, and it should look like an expired form, not
    a failure.

    The retry target is the page they came from, but only when that page is on
    this site — an off-site Referer is either missing or not somewhere to send
    them, so it falls back to the root, which routes each role to its own page.
    Opening it afresh mints a new token, so the next submit goes through.
    """
    referer = request.META.get("HTTP_REFERER", "")
    host = request.get_host()
    retry_url = referer if referer.startswith((f"http://{host}", f"https://{host}")) else "/"
    return render(request, "errors/csrf.html", {"retry_url": retry_url}, status=403)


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
