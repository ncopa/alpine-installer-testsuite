from dataclasses import replace

import pytest

from pathlib import Path

from alpine_tests.boot_media import IsoImage, ResolvedBootMedia
from alpine_tests.matrix import integration_boot_smoke_scenarios, integration_scenarios, scenarios_for_release, uses_ide
from alpine_tests.models import Release
from alpine_tests.qemu import build_qemu_launch_plan
from alpine_tests.release import parse_iso_release, unsupported_reason


def test_iso_symlink_resolves_architecture_before_scenario_generation(tmp_path, monkeypatch):
    iso = tmp_path / "alpine-virt-20261012-x86.iso"
    iso.touch()
    alias = tmp_path / "alpine.iso"
    alias.symlink_to(iso)
    release = parse_iso_release(alias)
    scenarios = scenarios_for_release(integration_boot_smoke_scenarios("smoke"), release)
    assert {s.release for s in scenarios} == {Release("virt", "x86")}
    assert all("virt-x86-" in s.id for s in scenarios)
    monkeypatch.setenv("ALPINE_TEST_ACCEL", "tcg")
    plan = build_qemu_launch_plan(scenarios[0], scenarios[0].phases[0], ResolvedBootMedia())
    assert plan.program == "qemu-system-i386"
    assert plan.args[plan.args.index("-machine") + 1] == "q35"


@pytest.mark.parametrize("arch", ("armv7", "mips64"))
def test_unsupported_architectures_have_explicit_skip_reason(arch):
    scenario = replace(integration_boot_smoke_scenarios()[0], release=Release("virt", arch))
    assert "currently supports only" in unsupported_reason(scenario)


def test_bios_scenarios_boot_with_uefi_on_aarch64():
    release = Release("virt", "aarch64")
    scenarios = scenarios_for_release(integration_scenarios("install"), release)
    names = [s.name for s in scenarios]
    assert len(names) == len(set(names))
    assert {s.storage.boot_mode for s in scenarios if s.phases[0].boot_source.kind == "iso"} == {"uefi"}
    assert "boot-smoke-uefi-integration" in names
    assert "shell-command-uefi-integration" in names
    assert not any("bios" in name for name in names)
    by_name = {s.name: s for s in scenarios}
    assert "install" in by_name["diskless-vfat-virtio-uefi"].run_modes
    assert all(
        unsupported_reason(s) is None
        for s in scenarios
        if s.phases[0].boot_source.kind == "iso" and s.required_flavor is None
    )


def test_aarch64_full_matrix_has_no_ide_disks():
    release = Release("virt", "aarch64")
    x86 = scenarios_for_release(integration_scenarios("full"), Release("virt", "x86_64"))
    scenarios = scenarios_for_release(integration_scenarios("full"), release)
    assert any(uses_ide(s) for s in x86)
    assert not any(uses_ide(s) for s in scenarios)
    assert {s.storage.disk_type for s in scenarios if s.storage.disk_count} == {"virtio", "nvme", "usb"}
    ide = next(s for s in x86 if uses_ide(s))
    assert unsupported_reason(replace(ide, release=release)) in (
        "BIOS boot is not available on aarch64", "IDE disks are not available on aarch64",
    )


def test_bios_boot_is_rejected_without_bios():
    scenario = replace(integration_boot_smoke_scenarios()[0], release=Release("virt", "aarch64"))
    assert scenario.storage.boot_mode == "bios"
    assert "BIOS boot is not available on aarch64" == unsupported_reason(scenario)


@pytest.mark.parametrize(("arch", "program", "machine", "boot_mode"), (
    ("riscv64", "qemu-system-riscv64", "virt", "uefi"),
    ("loongarch64", "qemu-system-loongarch64", "virt", "uefi"),
    ("ppc64le", "qemu-system-ppc64", "pseries", "native"),
    ("s390x", "qemu-system-s390x", "s390-ccw-virtio", "native"),
))
def test_emulated_iso_architectures(monkeypatch, arch, program, machine, boot_mode):
    monkeypatch.setattr("alpine_tests.qemu._find_uefi_firmware", lambda arch: "/tmp/firmware.fd")
    scenarios = {s.name: s for s in scenarios_for_release(
        integration_scenarios("install"), Release("standard", arch),
    )}
    for name in (f"boot-smoke-{boot_mode}-integration", f"sys-ext4-{boot_mode}", f"diskless-vfat-virtio-{boot_mode}"):
        scenario = scenarios[name]
        assert unsupported_reason(scenario) is None
        assert scenario.resources.timeout_seconds >= 300
        plan = build_qemu_launch_plan(scenario, scenario.phases[0], ResolvedBootMedia())
        assert plan.program == program
        assert plan.args[plan.args.index("-machine") + 1] == machine
        assert (plan.uefi_firmware is not None) == (boot_mode == "uefi")


def test_x86_scenarios_keep_bios():
    scenarios = scenarios_for_release(integration_scenarios("install"), Release("virt", "x86_64"))
    assert "shell-command-bios-integration" in {s.name for s in scenarios}


@pytest.mark.parametrize(("accel", "cpu"), (("hvf", "host"), ("kvm", "host"), ("tcg", "cortex-a57")))
def test_aarch64_iso_plan_sets_64bit_cpu(monkeypatch, accel, cpu):
    monkeypatch.setenv("ALPINE_TEST_ACCEL", accel)
    monkeypatch.setattr("alpine_tests.qemu._find_uefi_firmware", lambda arch: "/tmp/firmware.fd")
    scenario = scenarios_for_release(integration_boot_smoke_scenarios("smoke"), Release("virt", "aarch64"))[0]
    plan = build_qemu_launch_plan(scenario, scenario.phases[0], ResolvedBootMedia())
    assert plan.program == "qemu-system-aarch64"
    assert plan.args[plan.args.index("-machine") + 1] == "virt"
    assert plan.args[plan.args.index("-cpu") + 1] == cpu
    assert plan.uefi_firmware == "/tmp/firmware.fd"


def test_aarch64_iso_is_a_scsi_cdrom(monkeypatch):
    monkeypatch.setenv("ALPINE_TEST_ACCEL", "tcg")
    monkeypatch.setattr("alpine_tests.qemu._find_uefi_firmware", lambda arch: "/tmp/firmware.fd")
    media = ResolvedBootMedia(
        iso_image=IsoImage(Path("/tmp/alpine.iso")),
        alpine_conf_iso=IsoImage(Path("/tmp/alpine-conf.iso")),
    )
    aarch64 = scenarios_for_release(integration_boot_smoke_scenarios("smoke"), Release("virt", "aarch64"))[0]
    args = build_qemu_launch_plan(aarch64, aarch64.phases[0], media).args
    assert "-cdrom" not in args
    assert args.count("virtio-scsi-pci,id=scsi0") == 1
    assert "if=none,id=cdrom,media=cdrom,readonly=on,file=/tmp/alpine.iso" in args
    assert "scsi-cd,bus=scsi0.0,drive=cdrom" in args
    assert "scsi-cd,bus=scsi0.0,drive=alpine-conf" in args

    x86 = scenarios_for_release(integration_boot_smoke_scenarios("smoke"), Release("virt", "x86_64"))[0]
    args = build_qemu_launch_plan(x86, x86.phases[0], media).args
    assert args[args.index("-cdrom") + 1] == "/tmp/alpine.iso"
    assert "media=cdrom,readonly=on,file=/tmp/alpine-conf.iso" in args
    assert not any("scsi" in arg for arg in args)


@pytest.mark.parametrize("name", ("alpine.iso", "renamed-xen.iso", "alpine-virt-x86_64.iso"))
def test_unknown_iso_names_fail_instead_of_guessing(tmp_path, name):
    with pytest.raises(ValueError, match="cannot read image flavor and architecture"):
        parse_iso_release(tmp_path / name)


def test_iso_metadata_is_normalized(tmp_path):
    assert parse_iso_release(tmp_path / "ALPINE-XEN-20261012-X86_64.ISO") == Release("xen", "x86_64")


def test_unknown_iso_name_is_a_cli_usage_error(tmp_path):
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "--iso", str(tmp_path / "renamed.iso"), "tests/"],
        cwd=root, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 4
    assert "expected alpine-<flavor>-<version>-<arch>.iso" in result.stderr
    assert "INTERNALERROR" not in result.stdout + result.stderr
