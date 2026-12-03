"""Read alpine-rpi images. QEMU skips the Pi firmware, so the harness loads its files itself."""
from __future__ import annotations

import gzip
import shutil
import struct
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class RpiBoard:
    machine: str  # QEMU machine type
    model: str
    device_tree: str


RPI_BOARDS = (
    RpiBoard("raspi3b", "Raspberry Pi 3 Model B", "bcm2710-rpi-3-b.dtb"),
    RpiBoard("raspi4b", "Raspberry Pi 4 Model B", "bcm2711-rpi-4-b.dtb"),
)

# Loaded by the boot ROM and firmware. The Pi 5 has its firmware in EEPROM.
_FIRMWARE_FILES = ("bootcode.bin", "start.elf", "fixup.dat", "start4.elf", "fixup4.dat")
_DEVICE_TREES = (
    "bcm2710-rpi-zero-2-w.dtb",
    "bcm2710-rpi-3-b.dtb",
    "bcm2710-rpi-3-b-plus.dtb",
    "bcm2710-rpi-cm3.dtb",
    "bcm2711-rpi-4-b.dtb",
    "bcm2711-rpi-400.dtb",
    "bcm2711-rpi-cm4.dtb",
    "bcm2712-rpi-5-b.dtb",
    "bcm2712-rpi-500.dtb",
    "bcm2712-rpi-cm5-cm5io.dtb",
)


@dataclass(frozen=True)
class BootConfig:
    kernel: str
    initramfs: str


def write_sd_card(image: Path, sd_card: Path) -> None:
    """Unpack the image onto a card. QEMU only accepts cards with a power-of-two size."""
    opener = gzip.open if image.suffix == ".gz" else open
    with opener(image, "rb") as source, sd_card.open("wb") as target:
        shutil.copyfileobj(source, target, 1024 * 1024)
        target.truncate(1 << (target.tell() - 1).bit_length())


def extract_boot_partition(sd_card: Path, target: Path) -> None:
    """Copy the files of the first partition to target."""
    with sd_card.open("rb") as handle:
        handle.seek(446 + 8)
        start_sector, = struct.unpack("<I", handle.read(4))
    target.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["mcopy", "-s", "-n", "-i", f"{sd_card}@@{start_sector * 512}", "::", str(target)],
        check=True, capture_output=True, text=True,
    )


def read_boot_config(boot_dir: Path) -> BootConfig:
    values = {}
    for line in (boot_dir / "config.txt").read_text(encoding="utf-8").splitlines():
        # Options are written as key=value, except for initramfs.
        key, _, value = line.strip().replace("=", " ", 1).partition(" ")
        if key in ("kernel", "initramfs") and value.strip():
            values[key] = value.split()[0]
    for key in ("kernel", "initramfs"):
        if key not in values:
            raise RuntimeError(f"config.txt does not set {key}")
    return BootConfig(**values)


def missing_boot_files(boot_dir: Path) -> list[str]:
    """Files that a Raspberry Pi needs to boot but that are missing or empty."""
    config = read_boot_config(boot_dir)
    names = (config.kernel, config.initramfs, "cmdline.txt", *_FIRMWARE_FILES, *_DEVICE_TREES)
    return [
        name for name in names
        if not (boot_dir / name).is_file() or not (boot_dir / name).stat().st_size
    ]
