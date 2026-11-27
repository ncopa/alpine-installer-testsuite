from pathlib import Path

from alpine_tests.boot_media import IsoImage, ResolvedBootMedia
from alpine_tests.matrix import (
    integration_boot_smoke_scenarios,
    integration_setup_alpine_sys_parity_scenarios,
    integration_setup_alpine_sys_scenarios,
    scenarios_for_release,
)
from alpine_tests.models import Release
from alpine_tests.qemu import build_qemu_launch_plan


def _installer(scenario):
    return scenario.phases[0].config


def test_sys_install_parity_scenarios_match_old_cross_product():
    scenarios = integration_setup_alpine_sys_parity_scenarios()
    names = {scenario.name for scenario in scenarios}

    assert len(scenarios) == 216
    assert len(names) == len(scenarios)
    assert {_installer(scenario).rootfs for scenario in scenarios} == {"ext4", "xfs", "btrfs"}
    assert {scenario.storage.boot_mode for scenario in scenarios} == {"bios", "uefi"}
    assert {_installer(scenario).disk_mode for scenario in scenarios} == {"sys", "lvmsys", "cryptsys"}
    assert {scenario.storage.disk_count for scenario in scenarios} == {1, 2}
    assert {scenario.storage.disk_type for scenario in scenarios} == {"virtio", "ide", "nvme"}
    assert {_installer(scenario).disk_label for scenario in scenarios} == {None, "gpt"}
    assert {scenario.tier for scenario in scenarios} == {"matrix"}
    assert "cryptsys-xfs-uefi-virtio-disks1" in names
    assert "cryptsys-xfs-uefi-ide-disks2-gpt" in names


def test_sys_install_scenarios_support_run_modes():
    smoke = integration_setup_alpine_sys_scenarios("smoke")
    install = integration_setup_alpine_sys_scenarios("install")
    full = integration_setup_alpine_sys_scenarios("full")
    parity = integration_setup_alpine_sys_parity_scenarios()

    assert smoke == []
    assert len(install) == 12
    assert len(parity) == 216
    assert len(full) == 225
    assert len(_sys_install_keys(full)) == len(full)
    assert {scenario.storage.disk_type for scenario in full} == {"virtio", "ide", "nvme", "usb"}
    assert {"sys-ext4-usb-gpt-bios", "sys-ext4-usb-uefi", "sys-ext4-usb-raid1"} <= {
        scenario.name for scenario in full
    }


def test_full_matrix_configures_udev_storage_variants():
    scenarios = {scenario.name: scenario for scenario in integration_setup_alpine_sys_scenarios("full")}
    encrypted = scenarios["cryptsys-ext4-bios-udev"]
    raid = scenarios["sys-ext4-raid1-udev"]
    btrfs = scenarios["sys-btrfs-bios-udev"]

    for scenario in (encrypted, raid, btrfs):
        assert scenario.run_modes == ("full",)
        assert _installer(scenario).setup_udev
        assert any(check.name == "udev" for check in scenario.phases[1].config.shell_checks)

    assert _installer(encrypted).disk_mode == "cryptsys"
    assert _installer(encrypted).encryption_password == encrypted.phases[1].config.boot_passphrase == "test1234"
    assert any(check.name == "encrypted-root" for check in encrypted.phases[1].config.shell_checks)
    assert raid.storage.disk_count == 2
    assert _installer(raid).disk_device == "vda vdb"
    assert any(check.name == "raid1-root" for check in raid.phases[1].config.shell_checks)
    assert _installer(btrfs).rootfs == "btrfs"
    assert any(
        check.name == "rootfs" and check.output_markers == ("btrfs",)
        for check in btrfs.phases[1].config.shell_checks
    )


def test_sys_install_parity_scenarios_configure_special_cases():
    scenarios = {scenario.name: scenario for scenario in integration_setup_alpine_sys_parity_scenarios()}

    assert _installer(scenarios["sys-ext4-bios-ide-disks2"]).disk_device == "sda sdb"
    assert _installer(scenarios["sys-ext4-uefi-nvme-disks1-gpt"]).disk_label == "gpt"
    assert _installer(scenarios["sys-ext4-uefi-nvme-disks1-gpt"]).disk_device == "nvme0n1"
    assert _installer(scenarios["cryptsys-btrfs-bios-virtio-disks1"]).encryption_password == "test1234"
    assert scenarios["cryptsys-btrfs-bios-virtio-disks1"].phases[1].config.boot_passphrase == "test1234"


def test_full_matrix_uses_iso_release():
    release = Release("standard", "x86")
    scenarios = scenarios_for_release(integration_setup_alpine_sys_scenarios("full"), release)
    assert len(scenarios) == 225
    assert all(s.release == release for s in scenarios)


def test_full_boot_matrix_restores_media_buses(monkeypatch):
    monkeypatch.setenv("ALPINE_TEST_ACCEL", "tcg")
    monkeypatch.setattr("alpine_tests.qemu._find_uefi_firmware", lambda arch: "/tmp/firmware.fd")
    scenarios = integration_boot_smoke_scenarios("full")
    assert len(scenarios) == 10
    media_cases = [s for s in scenarios if s.phases[0].boot_source.disk_type is not None]
    assert {(s.storage.boot_mode, s.phases[0].boot_source.disk_type) for s in media_cases} == {
        (mode, bus) for mode in ("bios", "uefi") for bus in ("virtio", "ide", "nvme", "usb")
    }
    for scenario in media_cases:
        phase = scenario.phases[0]
        bus = phase.boot_source.disk_type
        plan = build_qemu_launch_plan(scenario, phase, ResolvedBootMedia(iso_image=IsoImage(Path("/tmp/alpine.iso"))))
        assert "-cdrom" not in plan.args
        assert any("file=/tmp/alpine.iso,snapshot=on" in arg for arg in plan.args)
        if bus in ("virtio", "ide"):
            assert any(f"if={bus}," in arg for arg in plan.args)
        else:
            assert any(arg.startswith("usb-storage" if bus == "usb" else "nvme,") for arg in plan.args)


def _sys_install_keys(scenarios):
    return {
        (
            _installer(scenario).disk_mode,
            _installer(scenario).rootfs,
            scenario.storage.boot_mode,
            scenario.storage.disk_count,
            scenario.storage.disk_type,
            _installer(scenario).disk_label,
            _installer(scenario).setup_udev,
        )
        for scenario in scenarios
    }
