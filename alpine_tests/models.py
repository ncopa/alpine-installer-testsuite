from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


# Architectures whose QEMU machine has a legacy BIOS.
BIOS_ARCHES = ("x86", "i386", "x86_64")
# Architectures that boot with the machine's own firmware: SLOF on ppc64le, s390-ccw on s390x.
NATIVE_FIRMWARE_ARCHES = ("ppc64le", "s390x")
# Architectures that are emulated on common hosts and need longer timeouts.
EMULATED_ARCHES = ("riscv64", "loongarch64", *NATIVE_FIRMWARE_ARCHES)


@dataclass(frozen=True)
class Release:
    flavor: str = ""
    arch: str = "x86_64"

    @property
    def name(self) -> str:
        if self.flavor:
            return f"{self.flavor}-{self.arch}"
        return self.arch

    @property
    def has_bios(self) -> bool:
        return self.arch in BIOS_ARCHES

    @property
    def has_ide(self) -> bool:
        # q35 has an IDE bus; the virt machine has none.
        return self.arch in BIOS_ARCHES

    @property
    def serial_console(self) -> str:
        return {"aarch64": "ttyAMA0", "ppc64le": "hvc0", "s390x": "ttysclp0"}.get(self.arch, "ttyS0")

    @property
    def default_boot_mode(self) -> str:
        if self.has_bios:
            return "bios"
        return "native" if self.arch in NATIVE_FIRMWARE_ARCHES else "uefi"


@dataclass(frozen=True)
class Resources:
    memory_mb: int = 512
    vcpus: int = 1
    timeout_seconds: int = 60
    concurrency_cost: int = 1


@dataclass(frozen=True)
class StorageLayout:
    disk_count: int = 0
    disk_type: str = "virtio"
    disk_size_mb: int = 64
    boot_mode: str = "bios"
    data_filesystem: str | None = None

    @property
    def disk_names(self) -> tuple[str, ...]:
        return tuple(f"disk{index}.img" for index in range(self.disk_count))


@dataclass(frozen=True)
class BootSource:
    kind: str
    identifier: str
    disk_type: str | None = None

    @property
    def name(self) -> str:
        return f"{self.kind}-{self.identifier}"


@dataclass(frozen=True)
class ShellCheck:
    name: str
    command: str
    output_markers: tuple[str, ...]


@dataclass(frozen=True)
class SmokeLoginConfig:
    boot_prompt_markers: tuple[str, ...] = ()
    console_markers: tuple[str, ...] = ()
    login_user: str | None = None
    password: str | None = None
    boot_passphrase: str | None = None
    grub_kernel_options: str = ""  # added to the kernel command line when GRUB shows its menu
    post_login_markers: tuple[str, ...] = ()
    shell_checks: tuple[ShellCheck, ...] = ()
    doas_poweroff: bool = False


@dataclass(frozen=True)
class ShellCommandConfig:
    login: SmokeLoginConfig
    shell_command: str
    shell_output_markers: tuple[str, ...] = ()


@dataclass(frozen=True)
class SetupAlpineConfig:
    login: SmokeLoginConfig
    installer_hostname: str = "alpine"
    installer_next_markers: tuple[str, ...] = ()
    password: str | None = None
    timezone: str = "UTC"
    proxy_url: str = ""
    create_user: bool = False
    user_name: str = "juser"
    ssh_server: str = "none"
    disk_mode: str = "sys"
    disk_device: str = "vda"
    rootfs: str = "ext4"
    disk_label: str | None = None
    encryption_password: str | None = None
    retry_encryption_confirmation: bool = False
    config_storage_default: bool = True
    cache_dir_default: bool = True
    fix_boot_console: bool = False
    post_install_shell_checks: tuple[ShellCheck, ...] = ()
    setup_udev: bool = False


@dataclass(frozen=True)
class SetupBootableConfig:
    login: SmokeLoginConfig
    disk_device: str = "/dev/vda"
    partition: str = "/dev/vda1"
    fs_type: str = "vfat"
    console_device: str | None = None  # None: the release's serial console


@dataclass(frozen=True)
class TinyCloudConfig:
    login: SmokeLoginConfig
    hostname: str
    marker: str
    ssh_username: str | None = None
    ssh_command: str | None = None
    ssh_output_markers: tuple[str, ...] = ()


ProvisionerConfig = SmokeLoginConfig | ShellCommandConfig | SetupAlpineConfig | SetupBootableConfig | TinyCloudConfig


@dataclass(frozen=True)
class BootPhase:
    """One boot of the machine: what it boots from and what drives the guest."""

    boot_source: BootSource
    config: ProvisionerConfig


@dataclass(frozen=True)
class Scenario:
    name: str
    tier: str
    storage: StorageLayout
    phases: tuple[BootPhase, ...]
    release: Release = field(default_factory=Release)
    resources: Resources = field(default_factory=Resources)
    run_modes: tuple[str, ...] = ("install", "full")
    required_flavor: str | None = None

    @property
    def id(self) -> str:
        return f"{self.release.name}-{self.name}"

    def artifact_path(self, root: Path) -> Path:
        return root / self.id

    def __str__(self) -> str:
        return self.id
