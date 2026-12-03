from __future__ import annotations

import re
from pathlib import Path

from .boot_media import UBOOT_QEMU_TARGETS
from .matrix import uses_ide
from .models import BIOS_ARCHES, EMULATED_ARCHES, NATIVE_FIRMWARE_ARCHES, Release, Scenario, SetupBootableConfig


ISO_ARCHES = (*BIOS_ARCHES, "aarch64", *EMULATED_ARCHES)


_IMAGE_NAME_RE = re.compile(
    r"^alpine-([a-z0-9_]+)-[^-]+-([a-z0-9_]+)\.(iso|(?:tar|img)(?:\.gz)?)$", re.IGNORECASE,
)

def parse_iso_release(iso_path: str | Path) -> Release:
    name = Path(iso_path).resolve().name
    m = _IMAGE_NAME_RE.match(name)
    if m:
        flavor, arch, suffix = (group.lower() for group in m.groups())
        if (
            suffix == "iso"
            or flavor == "uboot" and suffix.startswith("tar")
            or flavor == "rpi" and suffix.startswith("img")
        ):
            return Release(flavor=flavor, arch=arch)
    raise ValueError(
        f"cannot read image flavor and architecture from {name!r}; "
        "expected alpine-<flavor>-<version>-<arch>.iso "
        "or alpine-uboot-<version>-<arch>.tar[.gz] "
        "or alpine-rpi-<version>-<arch>.img[.gz] "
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
    rpi_boot = any(source.kind == "rpi" for source in boot_sources)
    if scenario.release.flavor == "rpi":
        if not rpi_boot:
            return "alpine-rpi images only support Raspberry Pi boot scenarios"
        if scenario.release.arch != "aarch64":
            return "Raspberry Pi boot scenarios currently support only aarch64"
        return None
    if rpi_boot:
        return "Raspberry Pi boot scenarios require an alpine-rpi image"
    if uboot_boot:
        return "U-Boot boot scenarios require an alpine-uboot image"
    if scenario.release.arch not in ISO_ARCHES:
        return f"integration harness currently supports only {', '.join(ISO_ARCHES)} ISOs"
    if scenario.storage.boot_mode == "bios" and not scenario.release.has_bios:
        return f"BIOS boot is not available on {scenario.release.arch}"
    if uses_ide(scenario) and not scenario.release.has_ide:
        return f"IDE disks are not available on {scenario.release.arch}"
    if scenario.release.arch in NATIVE_FIRMWARE_ARCHES:
        disk_types = {source.disk_type for source in boot_sources if source.disk_type}
        if scenario.storage.disk_count:
            disk_types.add(scenario.storage.disk_type)
        if disk_types - {"virtio"}:
            return f"only virtio disks are tested on {scenario.release.arch}"
        if any(isinstance(phase.config, SetupBootableConfig) for phase in scenario.phases):
            return f"setup-bootable is not tested on {scenario.release.arch}"
    if scenario.required_flavor not in (None, scenario.release.flavor):
        return f"requires a {scenario.required_flavor} ISO"
    if scenario.release.flavor == "xen" and (
        (scenario.storage.disk_count and scenario.storage.disk_type == "virtio")
        or any(source.disk_type == "virtio" for source in boot_sources)
    ):
        return "virtio disks are not supported by the Xen ISO"
    return None
