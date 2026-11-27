import io
import shutil
import subprocess
import tarfile
import pytest

from alpine_tests.boot_media import BootMediaProvider, ResolvedBootMedia, SshAccess, UbootMedia
from alpine_tests.machine import Machine
from alpine_tests.matrix import (
    integration_boot_smoke_scenarios,
    integration_uboot_smoke_scenarios,
    integration_uboot_tiny_cloud_scenarios,
    scenarios_for_release,
)
from alpine_tests.models import Release
from alpine_tests.qemu import build_qemu_launch_plan
from alpine_tests.release import parse_iso_release, unsupported_reason


UBOOT_RISCV64 = Release("uboot", "riscv64")


def _uboot_scenario(release=UBOOT_RISCV64):
    return scenarios_for_release(integration_uboot_smoke_scenarios(), release)[0]


def _uboot_tiny_cloud_scenario():
    return scenarios_for_release(integration_uboot_tiny_cloud_scenarios(), UBOOT_RISCV64)[0]


@pytest.mark.parametrize("suffix", ("tar", "tar.gz"))
def test_uboot_tarball_name_sets_release(tmp_path, suffix):
    image = tmp_path / f"alpine-uboot-3.25.0_pre20261111-riscv64.{suffix}"
    image.touch()
    alias = tmp_path / "alpine.tar.gz"
    alias.symlink_to(image)
    assert parse_iso_release(alias) == UBOOT_RISCV64


@pytest.mark.parametrize("name", (
    "alpine-netboot-3.25.0-riscv64.tar.gz",
    "alpine-minirootfs-3.25.0-riscv64.tar.gz",
    "alpine-netboot-3.25.0-riscv64.tar",
))
def test_only_uboot_tarballs_are_accepted(tmp_path, name):
    with pytest.raises(ValueError, match="alpine-uboot-<version>-<arch>"):
        parse_iso_release(tmp_path / name)


def test_uboot_scenario_runs_only_with_uboot_image():
    assert unsupported_reason(_uboot_scenario()) is None
    assert "require an alpine-uboot image" in unsupported_reason(_uboot_scenario(Release("virt", "x86_64")))
    assert unsupported_reason(_uboot_scenario(Release("uboot", "aarch64"))) is None
    assert unsupported_reason(_uboot_scenario(Release("uboot", "armv7")))


def test_iso_scenarios_are_skipped_for_uboot_image():
    scenario = scenarios_for_release(integration_boot_smoke_scenarios("smoke"), UBOOT_RISCV64)[0]
    assert "only support U-Boot boot scenarios" in unsupported_reason(scenario)


def test_uboot_launch_plan_runs_image_u_boot_with_tcg(tmp_path, monkeypatch):
    monkeypatch.delenv("ALPINE_TEST_ACCEL", raising=False)
    monkeypatch.setattr("alpine_tests.qemu.platform.machine", lambda: "x86_64")
    media = UbootMedia(disk_path=tmp_path / "uboot-disk.img", firmware_path=tmp_path / "u-boot.bin")
    scenario = _uboot_scenario()
    plan = build_qemu_launch_plan(scenario, scenario.phases[0], ResolvedBootMedia(uboot_media=media))
    args = list(plan.args)
    assert plan.program == "qemu-system-riscv64"
    assert plan.accelerator == "tcg"
    assert args[args.index("-machine") + 1] == "virt"
    assert args[args.index("-bios") + 1] == "default"
    assert args[args.index("-kernel") + 1] == str(media.firmware_path)
    assert f"file={media.disk_path}" in args[args.index("-drive") + 1]
    assert "virtio-blk-device,drive=boot-media" in args
    assert "-cdrom" not in args and "-boot" not in args
    assert "-nic" not in args


@pytest.mark.parametrize("accel", ["hvf", "tcg", "kvm"])
def test_arm_uboot_launch(tmp_path, monkeypatch, accel):
    monkeypatch.setenv("ALPINE_TEST_ACCEL", accel)
    media = UbootMedia(tmp_path / "disk.img", tmp_path / "u-boot.bin")
    scenario = _uboot_scenario(Release("uboot", "aarch64"))
    plan = build_qemu_launch_plan(scenario, scenario.phases[0], ResolvedBootMedia(uboot_media=media))
    assert plan.program == "qemu-system-aarch64"
    assert plan.args[plan.args.index("-cpu") + 1] == ("cortex-a57" if accel == "tcg" else "host")
    if accel == "hvf":
        assert f"loader,file={media.firmware_path},addr=0x40200000,cpu-num=0,force-raw=on" in plan.args
        assert "-bios" not in plan.args
    else:
        assert plan.args[plan.args.index("-bios") + 1] == str(media.firmware_path)


def test_uboot_tiny_cloud_launch_plan_forwards_ssh(tmp_path):
    media = UbootMedia(disk_path=tmp_path / "uboot-disk.img", firmware_path=tmp_path / "u-boot.bin")
    ssh = SshAccess(username="alpine", private_key_path=tmp_path / "key")
    scenario = _uboot_tiny_cloud_scenario()
    plan = build_qemu_launch_plan(
        scenario, scenario.phases[0], ResolvedBootMedia(uboot_media=media, ssh_access=ssh),
        ssh_socket=tmp_path / "ssh.sock",
    )
    args = list(plan.args)
    assert args[args.index("-netdev") + 1] == f"user,id=net0,hostfwd=unix:{tmp_path}/ssh.sock-:22"
    assert "virtio-net-device,netdev=net0" in args
    assert "-nic" not in args
    assert not any("media=cdrom" in arg for arg in args)


def _add_file(tar, name, data):
    info = tarfile.TarInfo(name)
    info.size = len(data)
    tar.addfile(info, io.BytesIO(data))


def _uboot_tarball(tmp_path):
    image = tmp_path / "alpine-uboot-3.25.0-riscv64.tar.gz"
    with tarfile.open(image, "w:gz") as tar:
        _add_file(tar, "./.alpine-release", b"3.25.0\n")
        _add_file(tar, "./extlinux/extlinux.conf", b"DEFAULT lts\n")
        _add_file(tar, "./u-boot/qemu-riscv64_smode/u-boot.bin", b"u-boot\n")
    return image


def _volume_label(disk_path):
    return subprocess.run(
        ["mlabel", "-s", "-i", f"{disk_path}@@1048576", "::"],
        check=True, capture_output=True, text=True,
    ).stdout


def _fat_file(disk_path, name):
    return subprocess.run(
        ["mtype", "-i", f"{disk_path}@@1048576", f"::/{name}"],
        check=True, capture_output=True, text=True,
    ).stdout


needs_fat_tools = pytest.mark.skipif(
    any(shutil.which(tool) is None for tool in ("sfdisk", "mkfs.vfat", "mcopy", "mdir", "mlabel", "mtype")),
    reason="needs sfdisk, mkfs.vfat and mtools",
)


@needs_fat_tools
def test_uboot_media_copies_tarball_to_fat_partition(tmp_path):
    image = _uboot_tarball(tmp_path)
    scenario = _uboot_scenario()
    machine = Machine(scenario, tmp_path / "artifacts")
    machine.prepare()

    resolved = BootMediaProvider(iso_path=image).resolve(machine, scenario, scenario.phases[0])
    media = resolved.uboot_media

    assert resolved.ssh_access is None
    assert "ALPINE" in _volume_label(media.disk_path)
    assert media.firmware_path.read_bytes() == b"u-boot\n"
    table = subprocess.run(["sfdisk", "--dump", str(media.disk_path)], check=True, capture_output=True, text=True).stdout
    assert "start=        2048" in table and "type=c" in table and "bootable" in table
    listing = subprocess.run(
        ["mdir", "-b", "-i", f"{media.disk_path}@@1048576", "::/", "::/extlinux"],
        check=True, capture_output=True, text=True,
    ).stdout
    assert "::/.alpine-release" in listing
    assert "::/extlinux/extlinux.conf" in listing
    again = BootMediaProvider(iso_path=image).resolve(machine, scenario, scenario.phases[0])
    assert again.uboot_media == media


@needs_fat_tools
@pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="needs ssh-keygen")
def test_uboot_tiny_cloud_seed_is_on_cidata_boot_media(tmp_path):
    image = _uboot_tarball(tmp_path)
    scenario = _uboot_tiny_cloud_scenario()
    machine = Machine(scenario, tmp_path / "artifacts")
    machine.prepare()

    resolved = BootMediaProvider(iso_path=image).resolve(machine, scenario, scenario.phases[0])
    disk = resolved.uboot_media.disk_path

    assert resolved.seed_iso is None
    assert "CIDATA" in _volume_label(disk)
    assert _fat_file(disk, "meta-data") == "hostname: uboot-tiny-cloud\n"
    public_key = resolved.ssh_access.private_key_path.with_suffix(".pub").read_text(encoding="ascii").strip()
    user_data = _fat_file(disk, "user-data")
    assert user_data.startswith("#alpine-config\n")
    assert f"  - {public_key}\n" in user_data
    assert "/root/UBOOT_TINY_CLOUD_OK" in user_data
    again = BootMediaProvider(iso_path=image).resolve(machine, scenario, scenario.phases[0])
    assert again.ssh_access.private_key_path == resolved.ssh_access.private_key_path
    assert again.ssh_access.private_key_path.with_suffix(".pub").read_text(encoding="ascii").strip() == public_key


def test_host_tools_follow_the_scenario():
    from alpine_tests.runner import required_host_tools

    assert required_host_tools(_uboot_scenario()) == ("qemu-system-riscv64", "sfdisk", "mkfs.vfat", "mcopy")
    assert required_host_tools(_uboot_tiny_cloud_scenario()) == (
        "qemu-system-riscv64", "sfdisk", "mkfs.vfat", "mcopy", "ssh-keygen", "ssh", "socat",
    )
