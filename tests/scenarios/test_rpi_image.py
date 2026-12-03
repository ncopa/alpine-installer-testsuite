import gzip
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

from alpine_tests.boot_media import ResolvedBootMedia, RpiMedia
from alpine_tests.matrix import integration_boot_smoke_scenarios, integration_rpi_scenarios, scenarios_for_release
from alpine_tests.models import Release
from alpine_tests.qemu import build_qemu_launch_plan
from alpine_tests.release import parse_iso_release, unsupported_reason
from alpine_tests.rpi import extract_boot_partition, missing_boot_files, read_boot_config, write_sd_card


RPI = Release("rpi", "aarch64")
CONFIG = "# comment\nkernel=boot/vmlinuz-rpi\ninitramfs boot/initramfs-rpi\narm_64bit=1\ninclude usercfg.txt\n"


@pytest.mark.integration
def test_rpi_boot_files(iso_path, tmp_path):
    """The image has the files that the firmware of every supported board loads."""
    if iso_path is None or parse_iso_release(iso_path).flavor != "rpi":
        pytest.skip("requires an alpine-rpi image")
    if parse_iso_release(iso_path) != RPI:
        pytest.skip("boot file checks currently support only aarch64")
    if shutil.which("mcopy") is None:
        pytest.skip("mcopy not available")
    sd_card = tmp_path / "sd-card.img"
    boot_dir = tmp_path / "boot"
    try:
        write_sd_card(iso_path, sd_card)
        extract_boot_partition(sd_card, boot_dir)
        assert missing_boot_files(boot_dir) == []
    finally:
        sd_card.unlink(missing_ok=True)
        shutil.rmtree(boot_dir, ignore_errors=True)


@pytest.mark.parametrize("suffix", ("img", "img.gz"))
def test_rpi_image_name_sets_release(tmp_path, suffix):
    assert parse_iso_release(tmp_path / f"alpine-rpi-3.25.0_rc2-aarch64.{suffix}") == RPI


@pytest.mark.parametrize("name", ("alpine-rpi-3.25.0-aarch64.tar.gz", "alpine-uboot-3.25.0-aarch64.img"))
def test_other_rpi_and_uboot_archives_are_rejected(tmp_path, name):
    with pytest.raises(ValueError, match="alpine-rpi-<version>-<arch>"):
        parse_iso_release(tmp_path / name)


def test_rpi_scenarios_run_only_with_an_rpi_image():
    rpi = scenarios_for_release(integration_rpi_scenarios(), RPI)
    assert all(unsupported_reason(s) is None for s in rpi)
    other = scenarios_for_release(integration_rpi_scenarios(), Release("virt", "aarch64"))
    assert all("require an alpine-rpi image" in unsupported_reason(s) for s in other)
    armv7 = scenarios_for_release(integration_rpi_scenarios(), Release("rpi", "armv7"))
    assert all("only aarch64" in unsupported_reason(s) for s in armv7)
    iso = scenarios_for_release(integration_boot_smoke_scenarios("smoke"), RPI)
    assert all("only support Raspberry Pi" in unsupported_reason(s) for s in iso)


def test_rpi_plan_uses_the_board_and_is_never_accelerated(monkeypatch):
    monkeypatch.setenv("ALPINE_TEST_ACCEL", "hvf")
    scenario = scenarios_for_release(integration_rpi_scenarios(), RPI)[0]
    media = RpiMedia(*(Path(f"/tmp/{name}") for name in ("sd.img", "kernel", "initramfs", "dtb")), "console=ttyS0")
    plan = build_qemu_launch_plan(scenario, scenario.phases[0], ResolvedBootMedia(rpi_media=media))
    assert plan.args[plan.args.index("-machine") + 1] == "raspi3b"
    assert plan.args[plan.args.index("-accel") + 1] == "tcg"
    assert plan.args[plan.args.index("-append") + 1] == "console=ttyS0"
    assert "-m" not in plan.args and "-smp" not in plan.args


def test_missing_and_empty_boot_files_are_reported(tmp_path):
    (tmp_path / "config.txt").write_text(CONFIG)
    (tmp_path / "start.elf").touch()
    (tmp_path / "start4.elf").write_text("firmware")
    missing = missing_boot_files(tmp_path)
    assert {"boot/vmlinuz-rpi", "boot/initramfs-rpi", "start.elf", "bcm2712-rpi-5-b.dtb"} <= set(missing)
    assert "start4.elf" not in missing


def test_config_without_a_kernel_is_an_error(tmp_path):
    (tmp_path / "config.txt").write_text("initramfs boot/initramfs-rpi\n")
    with pytest.raises(RuntimeError, match="does not set kernel"):
        read_boot_config(tmp_path)


def test_sd_card_is_padded_and_its_first_partition_extracted(tmp_path, monkeypatch):
    commands = []
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: commands.append(args))
    content = bytearray(3 * 1024 * 1024)
    content[446 + 8:446 + 12] = struct.pack("<I", 2048)
    image = tmp_path / "image.img.gz"
    image.write_bytes(gzip.compress(bytes(content)))
    sd_card = tmp_path / "sd.img"
    write_sd_card(image, sd_card)
    assert sd_card.stat().st_size == 4 * 1024 * 1024
    extract_boot_partition(sd_card, tmp_path / "boot")
    assert f"{sd_card}@@{2048 * 512}" in commands[0]
