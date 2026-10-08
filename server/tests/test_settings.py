"""Checks on the settings modules themselves.

`manage.py check` runs in a subprocess so each case gets a clean environment.
That is the only honest way to test that a missing required variable stops
startup: once this process has imported a settings module, the import is
cached and cannot be retried with different values.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

SERVER_DIR = Path(__file__).resolve().parents[1]
MANAGE_PY = SERVER_DIR / "manage.py"

# Long enough and varied enough to satisfy Django's deploy check for a weak key.
FAKE_SECRET_KEY = "test-only-secret-key-abcdefghijklmnopqrstuvwxyz-0123456789"

PROD_MINIMUM_ENV = {
    "OVERSEE_SECRET_KEY": FAKE_SECRET_KEY,
    "OVERSEE_ALLOWED_HOSTS": "oversee.test",
}


def _run_check(
    settings_module: str,
    extra_env: dict[str, str],
    *check_args: str,
) -> subprocess.CompletedProcess[str]:
    """Run `manage.py check` with only the variables a case explicitly sets."""
    env = {
        # Enough of the host environment for Python to start on Windows.
        "PATH": os.environ.get("PATH", ""),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "TEMP": os.environ.get("TEMP", ""),
        # Point at a file that does not exist, so a developer's local .env
        # cannot change the result of these tests.
        "OVERSEE_ENV_FILE": str(SERVER_DIR / "no-such-file.env"),
        "DJANGO_SETTINGS_MODULE": settings_module,
        **extra_env,
    }
    return subprocess.run(  # noqa: S603
        [sys.executable, str(MANAGE_PY), "check", *check_args],
        cwd=SERVER_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )


@pytest.mark.integration
def test_dev_settings_pass_system_checks() -> None:
    result = _run_check("oversee.settings.dev", {})
    assert result.returncode == 0, result.stderr


@pytest.mark.integration
def test_prod_settings_pass_deploy_checks() -> None:
    """--fail-level WARNING turns every deployment warning into a failure."""
    result = _run_check(
        "oversee.settings.prod",
        PROD_MINIMUM_ENV,
        "--deploy",
        "--fail-level",
        "WARNING",
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.integration
def test_prod_refuses_to_start_without_secret_key() -> None:
    env = {k: v for k, v in PROD_MINIMUM_ENV.items() if k != "OVERSEE_SECRET_KEY"}
    result = _run_check("oversee.settings.prod", env)
    assert result.returncode != 0
    assert "OVERSEE_SECRET_KEY" in result.stderr


@pytest.mark.integration
def test_prod_refuses_to_start_without_allowed_hosts() -> None:
    env = {k: v for k, v in PROD_MINIMUM_ENV.items() if k != "OVERSEE_ALLOWED_HOSTS"}
    result = _run_check("oversee.settings.prod", env)
    assert result.returncode != 0
    assert "OVERSEE_ALLOWED_HOSTS" in result.stderr


def test_timestamps_are_stored_in_utc() -> None:
    """specs/spec.md NFR-11: UTC everywhere, with local time recorded alongside."""
    from django.conf import settings

    assert settings.TIME_ZONE == "UTC"
    assert settings.USE_TZ is True


def test_media_is_not_publicly_routable() -> None:
    """Screenshot bytes go through an audited view, never a static URL.

    Django normalises MEDIA_URL to "/" whatever we set, so the meaningful
    checks are that no URL pattern serves files straight off disk and that
    MEDIA_ROOT cannot be reached through the static files machinery.
    """
    from django.conf import settings
    from django.urls import get_resolver

    file_serving_patterns = [
        pattern
        for pattern in get_resolver().url_patterns
        if getattr(getattr(pattern, "callback", None), "__module__", "") == "django.views.static"
    ]
    assert not file_serving_patterns, (
        f"URL conf serves files directly: {file_serving_patterns}. "
        "Screenshots must be served by an audited view; see specs/constitution.md P2"
    )

    media_root = Path(settings.MEDIA_ROOT).resolve()
    static_root = Path(settings.STATIC_ROOT).resolve()
    assert media_root != static_root
    assert static_root not in media_root.parents, "MEDIA_ROOT sits inside STATIC_ROOT"

    for static_dir in getattr(settings, "STATICFILES_DIRS", []):
        resolved = Path(static_dir).resolve()
        assert resolved not in (media_root, *media_root.parents), (
            f"STATICFILES_DIRS entry {resolved} exposes MEDIA_ROOT"
        )


def test_api_denies_access_by_default() -> None:
    from django.conf import settings

    assert settings.REST_FRAMEWORK["DEFAULT_PERMISSION_CLASSES"] == [
        "rest_framework.permissions.IsAuthenticated"
    ]
