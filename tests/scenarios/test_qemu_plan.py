from pathlib import Path

import pytest

from alpine_tests.boot import iso_boot
from alpine_tests.boot_media import DiskImage, IsoImage, ResolvedBootMedia
from alpine_tests.models import BootPhase, Resources, Scenario, SmokeLoginConfig, StorageLayout
from alpine_tests.qemu import build_qemu_launch_plan


def _plan(disk_type: str):
    scenario = Scenario(
        name=f"disk-{disk_type}",
        tier="install",
        storage=StorageLayout(disk_count=1, disk_type=disk_type, boot_mode="bios"),
        phases=(BootPhase(iso_boot(), SmokeLoginConfig(console_markers=("login:",))),),
        resources=Resources(memory_mb=512, vcpus=1),
    )
    boot_media = ResolvedBootMedia(
        iso_image=IsoImage(Path("/tmp/alpine.iso")),
        disk_images=(DiskImage(Path("/tmp/disk0.img"), disk_type),),
    )
    return build_qemu_launch_plan(scenario, scenario.phases[0], boot_media)


@pytest.mark.parametrize(
    ("disk_type", "expected_args"),
    (
        ("virtio", ("-drive", "if=virtio,format=raw,file=/tmp/disk0.img")),
        ("ide", ("-drive", "if=ide,format=raw,file=/tmp/disk0.img")),
        (
            "nvme",
            (
                "-drive",
                "if=none,id=disk0,format=raw,file=/tmp/disk0.img",
                "-device",
                "nvme,serial=disk0,drive=disk0",
            ),
        ),
        (
            "usb",
            (
                "-device",
                "qemu-xhci,id=xhci",
                "-drive",
                "if=none,id=disk0,format=raw,file=/tmp/disk0.img",
                "-device",
                "usb-storage,drive=disk0",
            ),
        ),
    ),
)
def test_qemu_launch_plan_uses_disk_type_specific_args(monkeypatch, disk_type, expected_args):
    monkeypatch.setenv("ALPINE_TEST_ACCEL", "tcg")

    plan = _plan(disk_type)

    assert _contains_subsequence(plan.args, expected_args)
    assert plan.args[plan.args.index("-cdrom") + 1] == "/tmp/alpine.iso"


def test_qemu_launch_plan_rejects_unknown_disk_type(monkeypatch):
    monkeypatch.setenv("ALPINE_TEST_ACCEL", "tcg")

    with pytest.raises(ValueError, match="unsupported disk type: scsi"):
        _plan("scsi")


def _contains_subsequence(values: tuple[str, ...], expected: tuple[str, ...]) -> bool:
    width = len(expected)
    return any(values[index:index + width] == expected for index in range(len(values) - width + 1))
