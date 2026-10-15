"""The page a developer visits to get the agent.

Open, with no sign-in. The people this page is for do not have accounts and
are not going to be given any, so a login would simply mean the file has to be
handed around by other means — which is worse, because then nobody can tell
which build somebody is running. Enrolment is already open
(`apps/devices/views.py`), so this adds no door that was not already there.

Kept apart from views.py, which is the agent's JSON API. These are HTML pages
for a person with a browser, and mixing the two would eventually have somebody
adding a session check to an endpoint an agent calls.

The page says plainly what the program does before offering it. The monitoring
in this product is transparent by design and this is the first thing a
monitored person sees of it, so it is the wrong place to be coy.
"""

from __future__ import annotations

from pathlib import Path

from django.conf import settings
from django.http import FileResponse, Http404, HttpRequest, HttpResponse
from django.shortcuts import render

from apps.devices.models import AgentRelease


def download_page(request: HttpRequest) -> HttpResponse:
    """What is on offer, and what it will do once it runs."""
    return render(request, "devices/download.html", {"agent": _current()})


def download_file(request: HttpRequest) -> FileResponse:  # noqa: ARG001 - Django view signature
    """Send the current build: one executable, nothing beside it.

    Just the exe now. The server address is compiled into the build at publish
    time (`OverseeServerUrl`), so there is no config file to travel with it and
    nothing a developer can edit to point their screen at a different server.
    A machine that can reach this page downloads one file and runs it.

    Nothing is logged against a person here, because there is no person: the
    download is anonymous. The release row records which build is current, and
    a device's own agent_version says which one ended up running.
    """
    release = _current()
    if release is None:
        raise Http404("Nothing published for download yet.")

    stored = _path_of(release)
    if not stored.is_file():
        # The row says published and the bytes are gone. Saying so beats
        # serving an empty file that fails confusingly on the workstation.
        raise Http404("That build is recorded but its file is missing from this server.")

    suffix = Path(release.filename).suffix
    return FileResponse(
        stored.open("rb"),
        as_attachment=True,
        filename=f"{Path(release.filename).stem}-{release.version}{suffix}",
        content_type="application/vnd.microsoft.portable-executable",
    )


def _current() -> AgentRelease | None:
    return AgentRelease.objects.filter(is_current=True).first()


def _path_of(release: AgentRelease) -> Path:
    """Where the publish command put it: named by digest, not by filename.

    Two builds called the same thing cannot collide, and the bytes behind a
    link cannot change after somebody has been given it.
    """
    suffix = Path(release.filename).suffix
    return Path(settings.AGENT_DIST_ROOT) / f"{release.sha256}{suffix}"
