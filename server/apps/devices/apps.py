"""App config for enrolled devices and their credentials."""

from __future__ import annotations

from django.apps import AppConfig


class DevicesConfig(AppConfig):
    name = "apps.devices"
    label = "devices"
    verbose_name = "Devices"

    def ready(self) -> None:
        # Importing registers the OpenAPI authentication extension. Without it
        # the generated C# client would not know how to authenticate.
        from apps.devices import schema  # noqa: F401
