"""Guards on the development environment itself.

These run before any application code exists, so that a half-installed or
mis-resolved environment fails here with a clear message rather than later,
inside an unrelated test.
"""

from __future__ import annotations

import importlib.util
import sys

import pytest

# Import names, not distribution names: django-environ imports as `environ`,
# Pillow as `PIL`, django-axes as `axes`.
REQUIRED_MODULES = [
    "django",
    "rest_framework",
    "drf_spectacular",
    "rest_framework_simplejwt",
    "axes",
    "environ",
    "PIL",
    "structlog",
]


def test_python_version_is_supported() -> None:
    assert (3, 12) <= sys.version_info[:2] < (3, 14), (
        f"pyproject.toml requires >=3.12,<3.14; running {sys.version.split()[0]}"
    )


@pytest.mark.parametrize("module_name", REQUIRED_MODULES)
def test_runtime_dependency_is_importable(module_name: str) -> None:
    assert importlib.util.find_spec(module_name) is not None, (
        f"{module_name} is not installed; run `uv sync`"
    )


def test_django_is_on_a_supported_release() -> None:
    """Django 5.1 lost security support in December 2025; 5.2 is the current LTS."""
    import django

    assert django.VERSION[:2] >= (5, 2), (
        f"Django {django.get_version()} is past end of security support"
    )
