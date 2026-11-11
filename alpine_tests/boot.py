from __future__ import annotations

from .models import BootSource


def iso_boot(identifier: str = "default") -> BootSource:
    return BootSource(kind="iso", identifier=identifier)


def disk_boot(identifier: str = "installed") -> BootSource:
    return BootSource(kind="disk", identifier=identifier)
