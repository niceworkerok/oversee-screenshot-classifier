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

import hashlib
import json
import zipfile
from pathlib import Path

from django.conf import settings
from django.http import FileResponse, Http404, HttpRequest, HttpResponse
from django.shortcuts import render

from apps.devices.models import AgentRelease, AgentReleaseKind


def download_page(request: HttpRequest) -> HttpResponse:
    """What is on offer, and what it will do once it runs."""
    return render(request, "devices/download.html", {"agent": _current(AgentReleaseKind.AGENT)})


def download_file(request: HttpRequest, kind: str) -> FileResponse:
    """Send the current build of one program, with its configuration.

    A zip rather than the bare executable, because the agent will not start
    without a file beside it naming the server. The build machine has one of
    those and it says 127.0.0.1, so shipping whatever was lying next to the
    compiler would hand every workstation an address that means themselves.
    This writes a fresh one from the address the download was actually
    fetched from, which is the only address known to work for this person.

    Nothing is logged against a person here, because there is no person: the
    download is anonymous. The release row records which build is current, and
    a device's own agent_version says which one ended up running.
    """
    release = _current(kind)
    if release is None:
        raise Http404("Nothing published for download yet.")

    stored = _path_of(release)
    if not stored.is_file():
        # The row says published and the bytes are gone. Saying so beats
        # serving an empty file that fails confusingly on the workstation.
        raise Http404("That build is recorded but its file is missing from this server.")

    bundle = _bundle_for(release, stored, _server_url(request))
    return FileResponse(
        bundle.open("rb"),
        as_attachment=True,
        filename=f"{Path(release.filename).stem}-{release.version}.zip",
        content_type="application/zip",
    )


def _server_url(request: HttpRequest) -> str:
    """The address this download was fetched from.

    Safe to trust only because ALLOWED_HOSTS has already refused anything
    else: Django rejects an unknown Host header before a view sees it, so a
    forged one cannot point a workstation somewhere of the caller's choosing.
    """
    return f"{request.scheme}://{request.get_host()}"


def _bundle_for(release: AgentRelease, exe: Path, server_url: str) -> Path:
    """The zip for this build and this address, made once and kept.

    Cached rather than rebuilt per request: the agent is a self-contained
    build of about 170 MB, and copying that through Python every time
    somebody clicks is work with nothing to show for it. The name carries
    both the build's digest and the address, so a new build or a different
    hostname produces a different file rather than a stale one.
    """
    key = hashlib.sha256(f"{release.sha256}|{server_url}".encode()).hexdigest()[:16]
    bundle = Path(settings.AGENT_DIST_ROOT) / f"{release.kind}-{release.sha256}-{key}.zip"
    if bundle.is_file():
        return bundle

    partial = bundle.with_suffix(".partial")
    # ZIP_STORED, not deflate: a single-file .NET build is already compressed,
    # so the second pass costs seconds of CPU to save almost nothing.
    with zipfile.ZipFile(partial, "w", zipfile.ZIP_STORED) as archive:
        archive.write(exe, arcname=release.filename)
        archive.writestr(
            "oversee.config.json",
            json.dumps({"serverBaseUrl": server_url}, indent=2) + "\n",
        )
    partial.replace(bundle)
    return bundle


def _current(kind: str) -> AgentRelease | None:
    return AgentRelease.objects.filter(kind=kind, is_current=True).first()


def _path_of(release: AgentRelease) -> Path:
    """Where the publish command put it: named by digest, not by filename.

    Two builds called the same thing cannot collide, and the bytes behind a
    link cannot change after somebody has been given it.
    """
    suffix = Path(release.filename).suffix
    return Path(settings.AGENT_DIST_ROOT) / f"{release.kind}-{release.sha256}{suffix}"
