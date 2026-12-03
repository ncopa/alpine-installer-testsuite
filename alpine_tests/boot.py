from __future__ import annotations

from .models import BootSource


def iso_boot(identifier: str = "default", *, disk_type: str | None = None) -> BootSource:
    return BootSource(kind="iso", identifier=identifier, disk_type=disk_type)


def disk_boot(identifier: str = "installed") -> BootSource:
    return BootSource(kind="disk", identifier=identifier)


def rpi_boot(machine: str) -> BootSource:
    return BootSource(kind="rpi", identifier=machine)


def uboot_boot(identifier: str = "default") -> BootSource:
    return BootSource(kind="uboot", identifier=identifier)
