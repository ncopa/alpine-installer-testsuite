from __future__ import annotations

import os
import subprocess
import tarfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from .models import BootPhase, Scenario, SetupAlpineConfig, SetupBootableConfig, TinyCloudConfig
from .rpi import RPI_BOARDS, extract_boot_partition, read_boot_config, write_sd_card

if TYPE_CHECKING:
    from .machine import Machine


_ENOSPC_MARKER = "No space left on device"


def _check_enospc(output: str) -> None:
    if _ENOSPC_MARKER in output:
        raise RuntimeError(_ENOSPC_MARKER)


@dataclass(frozen=True)
class IsoImage:
    path: Path


@dataclass(frozen=True)
class DiskImage:
    path: Path
    disk_type: str


@dataclass(frozen=True)
class SeedIso:
    path: Path
    label: str = "cidata"


@dataclass(frozen=True)
class SshAccess:
    username: str
    private_key_path: Path


@dataclass(frozen=True)
class UbootMedia:
    """A disk image built from an alpine-uboot tarball and its U-Boot binary."""

    disk_path: Path
    firmware_path: Path


@dataclass(frozen=True)
class RpiMedia:
    """An SD card and the files that the Raspberry Pi firmware would load from it."""

    disk_path: Path
    kernel_path: Path
    initramfs_path: Path
    device_tree_path: Path
    cmdline: str


# U-Boot build in the alpine-uboot tarball that QEMU's virt machine runs.
UBOOT_QEMU_TARGETS = {"riscv64": "qemu-riscv64_smode", "aarch64": "qemu_arm64"}

# FAT32 partition start, in sectors, matching common SD card layouts.
_UBOOT_PARTITION_START = 2048


@dataclass(frozen=True)
class ResolvedBootMedia:
    iso_image: IsoImage | None = None
    disk_images: tuple[DiskImage, ...] = ()
    seed_iso: SeedIso | None = None
    ssh_access: SshAccess | None = None
    alpine_conf_iso: IsoImage | None = None
    uboot_media: UbootMedia | None = None
    rpi_media: RpiMedia | None = None

    def metadata(self) -> dict[str, object]:
        return {
            "iso_image": None if self.iso_image is None else {"path": str(self.iso_image.path)},
            "uboot_media": None
            if self.uboot_media is None
            else {
                "disk_path": str(self.uboot_media.disk_path),
                "firmware_path": str(self.uboot_media.firmware_path),
            },
            "rpi_media": None
            if self.rpi_media is None
            else {
                "disk_path": str(self.rpi_media.disk_path),
                "kernel_path": str(self.rpi_media.kernel_path),
                "initramfs_path": str(self.rpi_media.initramfs_path),
                "device_tree_path": str(self.rpi_media.device_tree_path),
                "cmdline": self.rpi_media.cmdline,
            },
            "alpine_conf_iso": None if self.alpine_conf_iso is None else {"path": str(self.alpine_conf_iso.path)},
            "disk_images": [
                {"path": str(disk.path), "disk_type": disk.disk_type}
                for disk in self.disk_images
            ],
            "seed_iso": None if self.seed_iso is None else {"path": str(self.seed_iso.path), "label": self.seed_iso.label},
            "ssh_access": None
            if self.ssh_access is None
            else {
                "username": self.ssh_access.username,
                "private_key_path": str(self.ssh_access.private_key_path),
            },
        }


def required_media_tools(scenario: Scenario) -> tuple[str, ...]:
    """Host programs needed to build this scenario's boot media and reach its guest."""
    tools: list[str] = []
    if scenario.storage.disk_count and scenario.storage.data_filesystem is not None:
        tools.append(f"mkfs.{scenario.storage.data_filesystem}")
    for phase in scenario.phases:
        uboot = phase.boot_source.kind == "uboot"
        if uboot:
            tools.extend(("sfdisk", "mkfs.vfat", "mcopy"))
        if phase.boot_source.kind == "rpi":
            tools.append("mcopy")
        if isinstance(phase.config, TinyCloudConfig):
            if not uboot:
                tools.append("xorriso")
            if phase.config.ssh_username is not None:
                tools.extend(("ssh-keygen", "ssh", "socat"))
    return tuple(dict.fromkeys(tools))


class BootMediaProvider:
    def __init__(
        self, iso_path: str | os.PathLike[str] | None = None,
        alpine_conf_iso: str | os.PathLike[str] | None = None,
    ):
        self.iso_path = None if iso_path is None else Path(iso_path)
        self.alpine_conf_iso = None if alpine_conf_iso is None else Path(alpine_conf_iso)

    def resolve(self, machine: Machine, scenario: Scenario, phase: BootPhase) -> ResolvedBootMedia:
        config = phase.config
        iso_image = None
        if phase.boot_source.kind == "iso":
            if self.iso_path is None:
                raise ValueError("iso boot source requires an ISO path")
            iso_image = IsoImage(path=self.iso_path.resolve())

        tiny = config if isinstance(config, TinyCloudConfig) else None
        uboot_media = None
        ssh_access = None
        if phase.boot_source.kind == "uboot":
            if self.iso_path is None:
                raise ValueError("uboot boot source requires an alpine-uboot image path")
            uboot_media, ssh_access = self._materialize_uboot_media(machine, scenario, tiny)

        rpi_media = None
        if phase.boot_source.kind == "rpi":
            if self.iso_path is None:
                raise ValueError("rpi boot source requires an alpine-rpi image path")
            rpi_media = self._materialize_rpi_media(machine, phase.boot_source.identifier)

        disk_images = tuple(
            self._materialize_disk_image(machine, name, scenario.storage.disk_type, scenario.storage.disk_size_mb, scenario.storage.data_filesystem)
            for name in scenario.storage.disk_names
        )
        seed_iso = None
        if tiny is not None and uboot_media is None:
            seed_iso, ssh_access = self._materialize_tiny_cloud_seed_iso(machine, tiny)
        return ResolvedBootMedia(
            iso_image=iso_image,
            uboot_media=uboot_media,
            rpi_media=rpi_media,
            disk_images=disk_images,
            seed_iso=seed_iso,
            ssh_access=ssh_access,
            alpine_conf_iso=(
                IsoImage(self.alpine_conf_iso.resolve())
                if self.alpine_conf_iso is not None
                and isinstance(config, (SetupAlpineConfig, SetupBootableConfig))
                else None
            ),
        )

    def _materialize_rpi_media(self, machine: Machine, machine_type: str) -> RpiMedia:
        board = next(board for board in RPI_BOARDS if board.machine == machine_type)
        sd_card = machine.runtime_path / "sd-card.img"
        boot_dir = machine.runtime_path / "rpi-boot"
        if not sd_card.exists():
            try:
                write_sd_card(self.iso_path.resolve(), sd_card)
                extract_boot_partition(sd_card, boot_dir)
            except subprocess.CalledProcessError as exc:
                _check_enospc(exc.stderr)
                raise
            except OSError as exc:
                if exc.errno == 28:
                    raise RuntimeError(_ENOSPC_MARKER) from exc
                raise
        config = read_boot_config(boot_dir)
        cmdline = (boot_dir / "cmdline.txt").read_text(encoding="utf-8").strip()
        return RpiMedia(
            disk_path=sd_card,
            kernel_path=boot_dir / config.kernel,
            initramfs_path=boot_dir / config.initramfs,
            device_tree_path=boot_dir / board.device_tree,
            # The image only uses the screen. The firmware adds these for enable_uart=1.
            cmdline=f"{cmdline} 8250.nr_uarts=1 console=ttyS0,115200",
        )

    def _materialize_uboot_media(
        self, machine: Machine, scenario: Scenario, tiny: TinyCloudConfig | None,
    ) -> tuple[UbootMedia, SshAccess | None]:
        """Copy the tarball onto an MBR disk with one FAT32 partition, like an SD card.

        For tiny-cloud scenarios, the partition also holds the seed and is
        labelled CIDATA, so the boot media provides the tiny-cloud data.
        """
        target = UBOOT_QEMU_TARGETS.get(scenario.release.arch)
        if target is None:
            raise ValueError(f"no QEMU U-Boot target for {scenario.release.arch}")
        media_dir = machine.runtime_path / "uboot-media"
        disk_path = machine.runtime_path / "uboot-disk.img"
        firmware_path = media_dir / "u-boot" / target / "u-boot.bin"
        media = UbootMedia(disk_path=disk_path, firmware_path=firmware_path)
        if disk_path.exists():
            ssh_access = None
            if tiny is not None and tiny.ssh_username is not None:
                ssh_access = self._materialize_ssh_access(machine, tiny.ssh_username)
            return media, ssh_access

        media_dir.mkdir(parents=True, exist_ok=True)
        with tarfile.open(self.iso_path.resolve(), "r:*") as tar:
            tar.extractall(media_dir, filter="data")
        if not firmware_path.is_file():
            raise FileNotFoundError(f"alpine-uboot image has no {firmware_path.relative_to(media_dir)}")
        ssh_access = None
        if tiny is not None:
            ssh_access = self._write_tiny_cloud_seed(machine, tiny, media_dir)
        label = "CIDATA" if tiny is not None else "ALPINE"

        content_bytes = sum(f.stat().st_size for f in media_dir.rglob("*") if f.is_file())
        disk_size_mb = max(256, content_bytes // (1024 * 1024) * 2 + 64)
        offset = _UBOOT_PARTITION_START * 512
        try:
            with disk_path.open("wb") as handle:
                handle.truncate(disk_size_mb * 1024 * 1024)
            subprocess.run(
                ["sfdisk", "--quiet", str(disk_path)],
                input=f"label: dos\nstart={_UBOOT_PARTITION_START}, type=c, bootable\n",
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                ["mkfs.vfat", "-F", "32", "-n", label, "--offset", str(_UBOOT_PARTITION_START), str(disk_path)],
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                ["mcopy", "-s", "-i", f"{disk_path}@@{offset}",
                 *sorted(str(entry) for entry in media_dir.iterdir()), "::"],
                check=True, capture_output=True, text=True,
            )
        except subprocess.CalledProcessError as exc:
            _check_enospc(exc.stderr)
            raise
        except OSError as exc:
            if exc.errno == 28:
                raise RuntimeError(_ENOSPC_MARKER) from exc
            raise
        return media, ssh_access

    def _materialize_disk_image(self, machine: Machine, name: str, disk_type: str, disk_size_mb: int = 64, data_filesystem: str | None = None) -> DiskImage:
        path = machine.runtime_path / name
        if not path.exists():
            try:
                with path.open("wb") as handle:
                    handle.seek((disk_size_mb * 1024 * 1024) - 1)
                    handle.write(b"\0")
            except OSError as exc:
                if exc.errno == 28:
                    raise RuntimeError("No space left on device") from exc
                raise
            if data_filesystem is not None:
                if data_filesystem not in ("vfat", "ext4"):
                    raise ValueError(f"unsupported data filesystem: {data_filesystem}")
                label_option = "-n" if data_filesystem == "vfat" else "-L"
                subprocess.run(
                    [f"mkfs.{data_filesystem}", label_option, "APKOVL", str(path)],
                    check=True, capture_output=True, text=True,
                )
        return DiskImage(path=path, disk_type=disk_type)

    def _materialize_tiny_cloud_seed_iso(self, machine: Machine, tiny: TinyCloudConfig) -> tuple[SeedIso, SshAccess | None]:
        seed_dir = machine.runtime_path / "tiny-cloud"
        seed_dir.mkdir(parents=True, exist_ok=True)
        ssh_access = self._write_tiny_cloud_seed(machine, tiny, seed_dir)
        meta_data = seed_dir / "meta-data"
        user_data = seed_dir / "user-data"

        seed_iso = machine.runtime_path / "cidata.iso"
        try:
            subprocess.run(
                [
                    "xorriso",
                    "-as",
                    "mkisofs",
                    "-volid",
                    "cidata",
                    "-joliet",
                    "-rock",
                    "-output",
                    str(seed_iso),
                    str(meta_data),
                    str(user_data),
                ],
                check=True,
                cwd=seed_dir,
                capture_output=True,
                text=True,
            )
        except subprocess.CalledProcessError as exc:
            _check_enospc(exc.stderr)
            raise
        return SeedIso(path=seed_iso), ssh_access

    def _write_tiny_cloud_seed(self, machine: Machine, tiny: TinyCloudConfig, seed_dir: Path) -> SshAccess | None:
        """Write tiny-cloud meta-data and user-data into seed_dir."""
        marker = tiny.marker
        ssh_access = None
        ssh_key = ""

        if tiny.ssh_username is not None:
            ssh_access = self._materialize_ssh_access(machine, tiny.ssh_username)
            ssh_key = (ssh_access.private_key_path.with_suffix(".pub")).read_text(encoding="ascii").strip()

        (seed_dir / "meta-data").write_text(
            f"hostname: {tiny.hostname}\n",
            encoding="ascii",
        )
        lines = ["#alpine-config"]
        if ssh_key:
            lines.extend(
                [
                    "ssh_authorized_keys:",
                    f"  - {ssh_key}",
                ]
            )
        lines.extend(
            [
                "runcmd:",
                f"  - printf '{marker}\\n' > /root/{marker}",
                "",
            ]
        )
        (seed_dir / "user-data").write_text("\n".join(lines), encoding="ascii")
        return ssh_access

    def _materialize_ssh_access(self, machine: Machine, username: str) -> SshAccess:
        key_path = machine.runtime_path / "tiny-cloud-ssh-key"
        try:
            if not key_path.exists():
                subprocess.run(
                    [
                        "ssh-keygen",
                        "-q",
                        "-t",
                        "ed25519",
                        "-N",
                        "",
                        "-f",
                        str(key_path),
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                )
        except subprocess.CalledProcessError as exc:
            _check_enospc(exc.stderr)
            raise
        return SshAccess(
            username=username,
            private_key_path=key_path,
        )
