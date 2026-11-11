from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from .models import BootPhase, Scenario, SetupAlpineConfig, SetupBootableConfig

if TYPE_CHECKING:
    from .machine import Machine


@dataclass(frozen=True)
class IsoImage:
    path: Path


@dataclass(frozen=True)
class DiskImage:
    path: Path
    disk_type: str


@dataclass(frozen=True)
class ResolvedBootMedia:
    iso_image: IsoImage | None = None
    disk_images: tuple[DiskImage, ...] = ()
    alpine_conf_iso: IsoImage | None = None

    def metadata(self) -> dict[str, object]:
        return {
            "iso_image": None if self.iso_image is None else {"path": str(self.iso_image.path)},
            "alpine_conf_iso": None if self.alpine_conf_iso is None else {"path": str(self.alpine_conf_iso.path)},
            "disk_images": [
                {"path": str(disk.path), "disk_type": disk.disk_type}
                for disk in self.disk_images
            ],
        }


def required_media_tools(scenario: Scenario) -> tuple[str, ...]:
    """Host programs needed to build this scenario's boot media."""
    tools: list[str] = []
    if scenario.storage.disk_count and scenario.storage.data_filesystem is not None:
        tools.append(f"mkfs.{scenario.storage.data_filesystem}")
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

        disk_images = tuple(
            self._materialize_disk_image(machine, name, scenario.storage.disk_type, scenario.storage.disk_size_mb, scenario.storage.data_filesystem)
            for name in scenario.storage.disk_names
        )
        return ResolvedBootMedia(
            iso_image=iso_image,
            disk_images=disk_images,
            alpine_conf_iso=(
                IsoImage(self.alpine_conf_iso.resolve())
                if self.alpine_conf_iso is not None
                and isinstance(config, (SetupAlpineConfig, SetupBootableConfig))
                else None
            ),
        )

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
