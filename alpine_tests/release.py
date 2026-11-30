from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .boot_media import UBOOT_QEMU_TARGETS
from .models import BIOS_ARCHES, Release, Scenario


ISO_ARCHES = (*BIOS_ARCHES, "aarch64")


_IMAGE_NAME_RE = re.compile(
    r"^alpine-([a-z0-9_]+)-[^-]+-([a-z0-9_]+)\.(iso|tar(?:\.gz)?)$", re.IGNORECASE,
)

def parse_iso_release(iso_path: str | Path) -> Release:
    name = Path(iso_path).resolve().name
    m = _IMAGE_NAME_RE.match(name)
    if m:
        flavor, arch, suffix = (group.lower() for group in m.groups())
        if suffix == "iso" or flavor == "uboot":
            return Release(flavor=flavor, arch=arch)
    raise ValueError(
        f"cannot read image flavor and architecture from {name!r}; "
        "expected alpine-<flavor>-<version>-<arch>.iso "
        "or alpine-uboot-<version>-<arch>.tar[.gz] "
        "(a symlink to the original filename also works)"
    )


def unsupported_reason(scenario: Scenario) -> str | None:
    boot_sources = [phase.boot_source for phase in scenario.phases]
    uboot_boot = any(source.kind == "uboot" for source in boot_sources)
    if scenario.release.flavor == "uboot":
        if not uboot_boot:
            return "alpine-uboot images only support U-Boot boot scenarios"
        if scenario.release.arch not in UBOOT_QEMU_TARGETS:
            return f"U-Boot boot scenarios currently support only {', '.join(UBOOT_QEMU_TARGETS)}"
        return None
    if uboot_boot:
        return "U-Boot boot scenarios require an alpine-uboot image"
    if scenario.release.arch not in ISO_ARCHES:
        return "integration harness currently supports only x86, x86_64 and aarch64 ISOs"
    if scenario.storage.boot_mode == "bios" and not scenario.release.has_bios:
        return f"BIOS boot is not available on {scenario.release.arch}"
    if scenario.required_flavor not in (None, scenario.release.flavor):
        return f"requires a {scenario.required_flavor} ISO"
    if scenario.release.flavor == "xen" and (
        (scenario.storage.disk_count and scenario.storage.disk_type == "virtio")
        or any(source.disk_type == "virtio" for source in boot_sources)
    ):
        return "virtio disks are not supported by the Xen ISO"
    return None



@dataclass(frozen=True)
class KnownFailure:
    reason: str
    # Only failures whose message contains this count as the known failure.
    failure_marker: str


class KnownFailureError(Exception):
    """A scenario failed in the way its KnownFailure describes."""


def known_failure(scenario: Scenario) -> KnownFailure | None:
    """Return how a supported scenario is expected to fail, or None."""
    boot_sources = [phase.boot_source for phase in scenario.phases]
    usb_attached = any(source.disk_type == "usb" for source in boot_sources) or (
        scenario.storage.disk_count > 0 and scenario.storage.disk_type == "usb"
    )
    if scenario.release.flavor == "xen" and scenario.storage.boot_mode == "uefi" and usb_attached:
        return KnownFailure(
            reason="Xen EFI boot page-faults in edk2 firmware when a USB disk is attached",
            failure_marker="firmware exception:",
        )
    return None
