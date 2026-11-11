from __future__ import annotations

from dataclasses import replace

from .boot import disk_boot, iso_boot
from .models import (
    BootPhase,
    Resources,
    Release,
    Scenario,
    SetupAlpineConfig,
    SetupBootableConfig,
    ShellCheck,
    ShellCommandConfig,
    SmokeLoginConfig,
    StorageLayout,
)
from .storage import boot_media_only


def scenarios_for_release(scenarios: list[Scenario], release: Release) -> list[Scenario]:
    return [replace(scenario, release=release) for scenario in scenarios]


def integration_scenarios(mode: str = "install") -> list[Scenario]:
    """Every scenario that runs against a real ISO, for the given run mode."""
    return [
        *integration_boot_smoke_scenarios(),
        *integration_shell_command_scenarios(),
        *integration_setup_alpine_scenarios(),
        *integration_setup_alpine_diskless_scenarios(mode),
        *integration_setup_bootable_scenarios(mode),
    ]


def _iso_login(hostname: str = "localhost") -> SmokeLoginConfig:
    """Root login on a live ISO, answering the boot menu if it shows up."""
    return SmokeLoginConfig(
        boot_prompt_markers=("boot:", "Press enter to boot the selected OS"),
        console_markers=("login:",),
        login_user="root",
        post_login_markers=(f"{hostname}:~#",),
    )


def boot_smoke_scenarios() -> list[Scenario]:
    return [
        Scenario(
            name=f"boot-smoke-{boot_mode}",
            tier="smoke",
            storage=boot_media_only(boot_mode=boot_mode),
            phases=(BootPhase(iso_boot(), _iso_login()),),
            resources=Resources(memory_mb=512, vcpus=1, timeout_seconds=30),
            run_modes=("smoke", "install", "full"),
        )
        for boot_mode in ("bios", "uefi")
    ]


def integration_boot_smoke_scenarios() -> list[Scenario]:
    return [
        Scenario(
            name=f"boot-smoke-{boot_mode}-integration",
            tier="smoke",
            storage=boot_media_only(boot_mode=boot_mode),
            phases=(BootPhase(iso_boot(), _iso_login()),),
            resources=Resources(memory_mb=512, vcpus=1, timeout_seconds=45),
            run_modes=("smoke", "install", "full"),
        )
        for boot_mode in ("bios", "uefi")
    ]


def integration_shell_command_scenarios() -> list[Scenario]:
    return [
        Scenario(
            name="shell-command-bios-integration",
            tier="smoke",
            storage=boot_media_only(boot_mode="bios"),
            phases=(BootPhase(iso_boot(), ShellCommandConfig(
                login=_iso_login(),
                shell_command='case "$(cat /etc/alpine-release)" in 3.*) echo ALPINE_3_OK;; esac',
                shell_output_markers=("ALPINE_3_OK",),
            )),),
            resources=Resources(memory_mb=512, vcpus=1, timeout_seconds=45),
            run_modes=("smoke", "install", "full"),
        )
    ]


def integration_setup_alpine_scenarios() -> list[Scenario]:
    return [
        Scenario(
            name="setup-alpine-bios-integration",
            tier="install",
            storage=boot_media_only(boot_mode="bios"),
            phases=(BootPhase(iso_boot(), SetupAlpineConfig(
                login=_iso_login(),
                installer_hostname="alpine",
                installer_next_markers=("Which one do you want to initialize",),
            )),),
            resources=Resources(memory_mb=512, vcpus=1, timeout_seconds=45),
            run_modes=("install", "full"),
        )
    ]


def integration_setup_alpine_diskless_scenarios(mode: str = "install") -> list[Scenario]:
    if mode == "smoke":
        return []
    if mode not in ("install", "full"):
        raise ValueError(f"unknown diskless mode: {mode}")
    login = _iso_login()
    installer = SetupAlpineConfig(
        login=login, password="testpassword", disk_mode="none", disk_device="none",
        installer_next_markers=("Which one do you want to initialize",),
        post_install_shell_checks=(
            ShellCheck("apkovl-fstab", "grep '^LABEL=APKOVL.*ro' /etc/fstab", ("LABEL=APKOVL",)),
            ShellCheck(
                "persist-config",
                "echo DISKLESS_PERSISTED > /etc/ait-persisted && lbu commit && echo CONFIG_SAVED",
                ("CONFIG_SAVED",),
            ),
        ),
    )
    reboot_login = SmokeLoginConfig(
        boot_prompt_markers=login.boot_prompt_markers,
        console_markers=("login:",), login_user="root", password="testpassword",
        post_login_markers=("alpine:~#",),
        shell_checks=(
            ShellCheck("persisted-config", "cat /etc/ait-persisted", ("DISKLESS_PERSISTED",)),
            ShellCheck("hostname", "hostname", ("alpine",)),
        ),
    )
    scenarios = []
    for boot_mode in ("bios", "uefi"):
        for disk_type in ("virtio", "ide", "nvme", "usb"):
            for filesystem in ("vfat", "ext4"):
                curated = (boot_mode, disk_type, filesystem) == ("bios", "virtio", "vfat")
                if mode == "install" and not curated:
                    continue
                scenarios.append(Scenario(
                    name=f"diskless-{filesystem}-{disk_type}-{boot_mode}",
                    tier="install" if curated else "matrix",
                    storage=StorageLayout(
                        disk_count=1, disk_type=disk_type, disk_size_mb=128,
                        boot_mode=boot_mode, data_filesystem=filesystem,
                    ),
                    resources=Resources(timeout_seconds=120, concurrency_cost=2),
                    run_modes=("install", "full") if curated else ("full",),
                    phases=(
                        BootPhase(iso_boot(), installer),
                        BootPhase(iso_boot(), reboot_login),
                    ),
                ))
    return scenarios


def integration_setup_bootable_scenarios(mode: str = "install") -> list[Scenario]:
    if mode == "smoke":
        return []
    iso_login = _iso_login()
    copied_login = replace(iso_login, boot_prompt_markers=())
    installer = SetupAlpineConfig(
        login=copied_login, password="testpassword", disk_mode="none", disk_device="none",
        installer_next_markers=("Which one do you want to initialize",),
        post_install_shell_checks=(ShellCheck(
            "persist-config",
            "echo BOOTABLE_PERSISTED > /etc/ait-persisted && lbu commit && echo CONFIG_SAVED",
            ("CONFIG_SAVED",),
        ),),
    )
    persisted_login = SmokeLoginConfig(
        console_markers=("login:",), login_user="root", password="testpassword",
        post_login_markers=("alpine:~#",),
        shell_checks=(
            ShellCheck("persisted-config", "cat /etc/ait-persisted", ("BOOTABLE_PERSISTED",)),
            ShellCheck("hostname", "hostname", ("alpine",)),
        ),
    )
    scenarios = []
    for boot_mode in ("bios", "uefi"):
        for disk_type in ("virtio", "ide", "nvme", "usb"):
            curated = (boot_mode, disk_type) == ("bios", "virtio")
            if mode == "install" and not curated:
                continue
            device = "/dev/" + _disk_device_names(disk_type, 1)
            partition = device + ("p1" if disk_type == "nvme" else "1")
            bootable = SetupBootableConfig(login=iso_login, disk_device=device, partition=partition)
            scenarios.append(Scenario(
                name=f"setup-bootable-{disk_type}-{boot_mode}",
                tier="install" if curated else "matrix",
                storage=StorageLayout(disk_count=1, disk_type=disk_type, disk_size_mb=512, boot_mode=boot_mode),
                resources=Resources(memory_mb=512, timeout_seconds=120, concurrency_cost=2),
                run_modes=("install", "full") if curated else ("full",),
                phases=(
                    BootPhase(iso_boot(), bootable),
                    BootPhase(disk_boot(), installer),
                    BootPhase(disk_boot(), persisted_login),
                ),
            ))
    return scenarios


def _disk_device_names(disk_type: str, disk_count: int) -> str:
    if disk_type == "virtio":
        return " ".join(f"vd{chr(ord('a') + index)}" for index in range(disk_count))
    if disk_type in ("ide", "usb"):
        return " ".join(f"sd{chr(ord('a') + index)}" for index in range(disk_count))
    if disk_type == "nvme":
        return " ".join(f"nvme{index}n1" for index in range(disk_count))
    raise ValueError(f"unsupported disk type: {disk_type}")
