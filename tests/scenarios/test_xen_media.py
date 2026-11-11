import os
import subprocess
from dataclasses import replace

import pytest

from alpine_tests.matrix import integration_setup_alpine_sys_scenarios, integration_xen_dom0_scenarios
from alpine_tests.models import Release
from alpine_tests.release import unsupported_reason
from alpine_tests.xen import pv_domain_check


def test_xen_virtio_install_is_skipped():
    scenario = replace(integration_setup_alpine_sys_scenarios()[0], release=Release("xen", "x86_64"))
    assert "virtio" in unsupported_reason(scenario)
    scenario = replace(scenario, storage=replace(scenario.storage, disk_type="ide"))
    assert unsupported_reason(scenario) is None


def test_xen_scenario_runs_only_with_xen_iso():
    scenario = integration_xen_dom0_scenarios()[0]
    assert unsupported_reason(replace(scenario, release=Release("xen", "x86_64"))) is None
    assert unsupported_reason(replace(scenario, release=Release("virt", "x86_64"))) == "requires a xen ISO"


@pytest.fixture
def xen_media(tmp_path):
    media = tmp_path / "media"
    media.mkdir()
    mounts = tmp_path / "mounts"
    mounts.touch()
    config = tmp_path / "pv.cfg"
    tools = tmp_path / "bin"
    tools.mkdir()
    for name, body in {
        "xl": 'case "$1" in create) cat "$2";; list) echo pv-test;; esac',
        "sleep": ":",
    }.items():
        tool = tools / name
        tool.write_text("#!/bin/sh\n" + body + "\n")
        tool.chmod(0o755)

    def add_pair(mount, flavor, *, paired=True):
        boot = media / mount / "boot"
        boot.mkdir(parents=True, exist_ok=True)
        (boot / f"vmlinuz-{flavor}").touch()
        if paired:
            (boot / f"initramfs-{flavor}").touch()
        return boot

    def run():
        command = pv_domain_check().command.replace("/proc/mounts", str(mounts))
        command = command.replace("/media/", str(media) + "/").replace("/tmp/pv.cfg", str(config))
        return subprocess.run(
            ["sh", "-c", command], capture_output=True, text=True, timeout=5,
            env={**os.environ, "PATH": str(tools) + os.pathsep + os.environ["PATH"]},
        )

    return add_pair, run, mounts, config


def test_prefers_source_iso_and_matches_kernel_flavor(xen_media):
    add_pair, run, mounts, config = xen_media
    source = add_pair("cdrom", "virt")
    add_pair("disk", "lts")
    add_pair("cdrom", "unpaired", paired=False)
    mounts.write_text(f"/dev/sr0 {source.parent} iso9660 ro 0 0\n")
    result = run()
    assert result.returncode == 0, result.stderr
    assert f'kernel="{source}/vmlinuz-virt"' in config.read_text()
    assert f'ramdisk="{source}/initramfs-virt"' in config.read_text()
    assert f"PV kernel: {source}/vmlinuz-virt" in result.stdout
    assert f"PV initramfs: {source}/initramfs-virt" in result.stdout


def test_can_find_media_without_iso9660_mount(xen_media):
    add_pair, run, mounts, config = xen_media
    source = add_pair("usb", "lts")
    result = run()
    assert result.returncode == 0, result.stderr
    assert f'kernel="{source}/vmlinuz-lts"' in config.read_text()


@pytest.mark.parametrize("case", ("missing", "mismatched", "ambiguous", "multiple-isos", "empty-iso"))
def test_invalid_media_fails_before_creating_domain(xen_media, case):
    add_pair, run, mounts, config = xen_media
    if case == "mismatched":
        boot = add_pair("cdrom", "lts", paired=False)
        (boot / "initramfs-virt").touch()
    elif case in ("ambiguous", "multiple-isos"):
        first = add_pair("cdrom", "lts")
        second = add_pair("other", "virt")
        if case == "multiple-isos":
            mounts.write_text(f"/dev/sr0 {first.parent} iso9660 ro 0 0\n/dev/sr1 {second.parent} iso9660 ro 0 0\n")
    elif case == "empty-iso":
        source = add_pair("cdrom", "lts", paired=False)
        add_pair("disk", "virt")
        mounts.write_text(f"/dev/sr0 {source.parent} iso9660 ro 0 0\n")
    result = run()
    assert result.returncode != 0
    assert not config.exists()
    assert any(message in result.stderr for message in ("no matching", "ambiguous", "multiple mounted ISOs"))
