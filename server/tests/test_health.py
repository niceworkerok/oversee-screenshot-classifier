"""Health and readiness probes.

The failure cases matter more than the happy path: a readiness probe that
cannot say no is worse than no probe at all, because the proxy keeps sending
uploads to a server that cannot store them.
"""

from __future__ import annotations

import pytest
from django.test import Client

from apps.common.health import (
    check_disk_headroom,
    check_media_root_writable,
    run_readiness_checks,
)


class TestLiveness:
    def test_healthz_is_ok(self, client: Client) -> None:
        response = client.get("/healthz")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}

    def test_healthz_needs_no_authentication(self, client: Client) -> None:
        assert client.get("/healthz").status_code == 200

    @pytest.mark.django_db
    def test_healthz_does_not_touch_the_database(
        self, client: Client, django_assert_num_queries: object
    ) -> None:
        """A liveness probe that checks the database restarts the app whenever
        the database hiccups, which fixes nothing and drops in-flight uploads."""
        with django_assert_num_queries(0):  # type: ignore[operator]
            client.get("/healthz")


@pytest.mark.django_db
class TestReadiness:
    def test_readyz_is_ready_when_everything_works(self, client: Client) -> None:
        response = client.get("/readyz")
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ready"
        assert {check["name"] for check in body["checks"]} == {
            "database",
            "media_root",
            "disk",
        }

    def test_readyz_returns_503_when_media_root_is_unwritable(
        self, client: Client, settings: object, tmp_path: object
    ) -> None:
        """MEDIA_ROOT points at a child of a regular file, so mkdir cannot
        succeed. More reliable than permission bits, which an administrator
        account on Windows simply ignores."""
        blocker = tmp_path / "not-a-directory"  # type: ignore[operator]
        blocker.write_text("")
        settings.MEDIA_ROOT = str(blocker / "media")  # type: ignore[attr-defined]

        response = client.get("/readyz")
        assert response.status_code == 503
        body = response.json()
        assert body["status"] == "not_ready"
        failed = [check for check in body["checks"] if not check["ok"]]
        assert [check["name"] for check in failed] == ["media_root"]

    def test_readyz_returns_503_when_disk_is_over_the_limit(
        self, client: Client, settings: object
    ) -> None:
        settings.OVERSEE_MAX_DISK_PCT = 0  # type: ignore[attr-defined]

        response = client.get("/readyz")
        assert response.status_code == 503
        failed = [check for check in response.json()["checks"] if not check["ok"]]
        assert [check["name"] for check in failed] == ["disk"]

    def test_every_check_runs_even_after_one_fails(self, client: Client, settings: object) -> None:
        """One probe should report every problem, not just the first."""
        settings.OVERSEE_MAX_DISK_PCT = 0  # type: ignore[attr-defined]
        results = run_readiness_checks()
        assert len(results) == 3

    def test_probe_response_leaks_no_filesystem_paths(
        self, client: Client, settings: object
    ) -> None:
        """These endpoints are unauthenticated, so the body is public."""
        settings.OVERSEE_MAX_DISK_PCT = 0  # type: ignore[attr-defined]
        body = client.get("/readyz").content.decode()
        assert str(settings.MEDIA_ROOT) not in body  # type: ignore[attr-defined]
        assert "sqlite" not in body.lower()


@pytest.mark.django_db
class TestIndividualChecks:
    def test_media_check_cleans_up_its_probe_file(self, settings: object, tmp_path: object) -> None:
        settings.MEDIA_ROOT = str(tmp_path)  # type: ignore[attr-defined]
        assert check_media_root_writable().ok
        leftovers = list(tmp_path.glob(".readyz-*"))  # type: ignore[attr-defined]
        assert leftovers == []

    def test_a_probe_file_that_cannot_be_deleted_does_not_break_the_check(
        self, settings: object, tmp_path: object, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Windows holds a just-written file now and then, through a virus
        scanner or the search indexer. If cleanup raised, the readiness probe
        would answer 500 instead of reporting on the volume."""
        settings.MEDIA_ROOT = str(tmp_path)  # type: ignore[attr-defined]

        def refuse_unlink(self: object, **kwargs: object) -> None:
            raise PermissionError("file is in use by another process")

        monkeypatch.setattr("pathlib.Path.unlink", refuse_unlink)

        assert check_media_root_writable().ok

    def test_readyz_survives_a_cleanup_failure(
        self, client: Client, settings: object, tmp_path: object, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        settings.MEDIA_ROOT = str(tmp_path)  # type: ignore[attr-defined]

        def refuse_unlink(self: object, **kwargs: object) -> None:
            raise PermissionError("file is in use by another process")

        monkeypatch.setattr("pathlib.Path.unlink", refuse_unlink)

        assert client.get("/readyz").status_code == 200

    def test_disk_check_reports_the_limit_it_used(self, settings: object) -> None:
        settings.OVERSEE_MAX_DISK_PCT = 99  # type: ignore[attr-defined]
        assert "limit 99%" in check_disk_headroom().detail
