from __future__ import annotations

import os
import socket
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from .models import BootPhase, Scenario, SetupAlpineConfig, SetupBootableConfig, TinyCloudConfig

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
    host: str
    port: int
    private_key_path: Path


@dataclass(frozen=True)
class ResolvedBootMedia:
    iso_image: IsoImage | None = None
    disk_images: tuple[DiskImage, ...] = ()
    seed_iso: SeedIso | None = None
    ssh_access: SshAccess | None = None
    alpine_conf_iso: IsoImage | None = None

    def metadata(self) -> dict[str, object]:
        return {
            "iso_image": None if self.iso_image is None else {"path": str(self.iso_image.path)},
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
                "host": self.ssh_access.host,
                "port": self.ssh_access.port,
                "private_key_path": str(self.ssh_access.private_key_path),
            },
        }


def required_media_tools(scenario: Scenario) -> tuple[str, ...]:
    """Host programs needed to build this scenario's boot media and reach its guest."""
    tools: list[str] = []
    if scenario.storage.disk_count and scenario.storage.data_filesystem is not None:
        tools.append(f"mkfs.{scenario.storage.data_filesystem}")
    for phase in scenario.phases:
        if isinstance(phase.config, TinyCloudConfig):
            tools.append("xorriso")
            if phase.config.ssh_username is not None:
                tools.extend(("ssh-keygen", "ssh"))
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
        seed_iso = None
        ssh_access = None
        if isinstance(config, TinyCloudConfig):
            seed_iso, ssh_access = self._materialize_tiny_cloud_seed_iso(machine, config)
        return ResolvedBootMedia(
            iso_image=iso_image,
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
            host="127.0.0.1",
            port=_allocate_tcp_port(),
            private_key_path=key_path,
        )


def _allocate_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
