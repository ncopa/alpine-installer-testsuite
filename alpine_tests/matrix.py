from __future__ import annotations

import re
from dataclasses import replace

from .boot import disk_boot, iso_boot, rpi_boot, uboot_boot
from .models import (
    EMULATED_ARCHES,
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
    TinyCloudConfig,
)
from .rpi import RPI_BOARDS
from .storage import boot_media_only
from .xen import pv_domain_check


_BOOT_MODE_NAME_RE = re.compile(r"(?<=-)(?:bios|uefi)(?=-|$)")

# Emulated guests are several times slower than the x86_64 guests the timeouts were set for.
_EMULATED_TIMEOUT_FACTOR = 4
_EMULATED_MIN_TIMEOUT_SECONDS = 300
_EMULATED_MIN_MEMORY_MB = 1024


def uses_ide(scenario: Scenario) -> bool:
    return (
        scenario.storage.disk_count > 0 and scenario.storage.disk_type == "ide"
        or any(phase.boot_source.disk_type == "ide" for phase in scenario.phases)
    )


def scenarios_for_release(scenarios: list[Scenario], release: Release) -> list[Scenario]:
    released = [replace(scenario, release=release) for scenario in scenarios]
    if release.has_bios or release.flavor in ("uboot", "rpi"):
        return released
    # Without a BIOS, run the BIOS scenarios with the architecture's own boot
    # mode instead. The first scenario with a given name wins, so curated BIOS
    # cases keep their run modes over the matching full-matrix UEFI case.
    boot_mode = release.default_boot_mode
    converted = []
    seen = set()
    for scenario in released:
        if not release.has_ide and uses_ide(scenario):
            continue
        if scenario.storage.boot_mode in ("bios", "uefi"):
            scenario = replace(
                scenario,
                name=_BOOT_MODE_NAME_RE.sub(boot_mode, scenario.name),
                storage=replace(scenario.storage, boot_mode=boot_mode),
            )
        if release.arch in EMULATED_ARCHES:
            resources = scenario.resources
            scenario = replace(scenario, resources=replace(
                resources,
                memory_mb=max(resources.memory_mb, _EMULATED_MIN_MEMORY_MB),
                timeout_seconds=max(
                    resources.timeout_seconds * _EMULATED_TIMEOUT_FACTOR, _EMULATED_MIN_TIMEOUT_SECONDS,
                ),
            ))
        if scenario.name in seen:
            continue
        seen.add(scenario.name)
        converted.append(scenario)
    return converted


# Worst-case guest copy rate for setup-bootable, in MiB per second.
_SETUP_BOOTABLE_COPY_MIB_PER_SECOND = 5


def scenarios_for_image_size(scenarios: list[Scenario], image_bytes: int) -> list[Scenario]:
    """Grow setup-bootable disks and timeouts so the whole image fits and copies."""
    image_mb = -(-image_bytes // (1024 * 1024))
    disk_size_mb = -(-(image_mb * 5 // 4 + 64) // 64) * 64
    copy_seconds = image_mb // _SETUP_BOOTABLE_COPY_MIB_PER_SECOND
    resized = []
    for scenario in scenarios:
        if any(isinstance(phase.config, SetupBootableConfig) for phase in scenario.phases):
            scenario = replace(
                scenario,
                storage=replace(scenario.storage, disk_size_mb=max(scenario.storage.disk_size_mb, disk_size_mb)),
                resources=replace(
                    scenario.resources,
                    timeout_seconds=max(scenario.resources.timeout_seconds, 120 + copy_seconds),
                ),
            )
        resized.append(scenario)
    return resized


def integration_scenarios(mode: str = "install") -> list[Scenario]:
    """Every scenario that runs against a real image, for the given run mode."""
    return [
        *integration_boot_smoke_scenarios(mode),
        *integration_shell_command_scenarios(),
        *integration_setup_alpine_scenarios(),
        *integration_setup_alpine_diskless_scenarios(mode),
        *integration_setup_bootable_scenarios(mode),
        *integration_setup_alpine_sys_scenarios(mode),
        *integration_tiny_cloud_scenarios(),
        *integration_tiny_cloud_ssh_scenarios(),
        *integration_xen_dom0_scenarios(),
        *integration_uboot_smoke_scenarios(),
        *integration_uboot_tiny_cloud_scenarios(),
        *integration_rpi_scenarios(),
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


def integration_boot_smoke_scenarios(mode: str = "install") -> list[Scenario]:
    scenarios = [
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
    if mode == "full":
        for scenario in tuple(scenarios):
            for disk_type in ("virtio", "ide", "nvme", "usb"):
                scenarios.append(replace(
                    scenario,
                    name=f"boot-{disk_type}-{scenario.storage.boot_mode}",
                    tier="matrix",
                    phases=(BootPhase(iso_boot(disk_type, disk_type=disk_type), _iso_login()),),
                    run_modes=("full",),
                ))
    return scenarios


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


# Boot media is the first partition of the first virtio disk, and the kernel
# modules come from the modloop on it.
UBOOT_BOOT_CHECK = (
    "grep -q ' /media/vda1 ' /proc/mounts"
    " && test -e /media/vda1/apks/.boot_repository"
    " && grep -q ' /.modloop ' /proc/mounts"
    ' && case "$(uname -r)" in *-lts) echo UBOOT_BOOT_OK;; esac'
)


def integration_uboot_smoke_scenarios() -> list[Scenario]:
    login = SmokeLoginConfig(
        console_markers=("login:",),
        login_user="root",
        post_login_markers=("localhost:~#",),
    )
    return [
        Scenario(
            name="uboot-smoke",
            tier="smoke",
            storage=boot_media_only(boot_mode="uboot"),
            phases=(BootPhase(uboot_boot(), ShellCommandConfig(
                login=login,
                shell_command=UBOOT_BOOT_CHECK,
                shell_output_markers=("UBOOT_BOOT_OK",),
            )),),
            # Emulated with TCG on most hosts.
            resources=Resources(memory_mb=1024, vcpus=2, timeout_seconds=300),
            run_modes=("smoke", "install", "full"),
        )
    ]


def integration_uboot_tiny_cloud_scenarios() -> list[Scenario]:
    """Provision from tiny-cloud seed files on the CIDATA-labelled boot media."""
    hostname = "uboot-tiny-cloud"
    login = SmokeLoginConfig(
        console_markers=("login:",),
        login_user="root",
        post_login_markers=(f"{hostname}:~#",),
    )
    return [
        Scenario(
            name="uboot-tiny-cloud-ssh",
            tier="smoke",
            storage=boot_media_only(boot_mode="uboot"),
            phases=(BootPhase(uboot_boot(), TinyCloudConfig(
                login=login,
                hostname=hostname,
                marker="UBOOT_TINY_CLOUD_OK",
                ssh_username="alpine",
                ssh_command="hostname; grep -o ' /media/vda1 vfat ' /proc/mounts",
                ssh_output_markers=(hostname, " /media/vda1 vfat "),
            )),),
            resources=Resources(memory_mb=1024, vcpus=2, timeout_seconds=300),
            run_modes=("install", "full"),
        )
    ]


def integration_rpi_scenarios() -> list[Scenario]:
    login = SmokeLoginConfig(
        console_markers=("login:",),
        login_user="root",
        post_login_markers=("localhost:~#",),
    )
    save_settings = replace(login, shell_checks=(ShellCheck(
        "persist-config",
        "media=$(awk '$2 ~ \"^/media/mmcblk\" { print $2 }' /proc/mounts) && "
        "echo alpine > /etc/hostname && echo RPI_PERSISTED > /etc/ait-persisted && "
        'setup-lbu "${media##*/}" && lbu commit && sync && echo CONFIG_SAVED',
        ("CONFIG_SAVED",),
    ),))
    persisted_login = replace(login, post_login_markers=("alpine:~#",), shell_checks=(
        ShellCheck("persisted-config", "cat /etc/ait-persisted", ("RPI_PERSISTED",)),
        ShellCheck("hostname", "hostname", ("alpine",)),
    ))
    scenarios = []
    for board in RPI_BOARDS:
        boot = rpi_boot(board.machine)
        smoke = replace(login, shell_checks=(
            ShellCheck("board-model", "tr -d '\\0' < /proc/device-tree/model", (board.model,)),
            ShellCheck("kernel", "uname -r", ("-rpi",)),
            ShellCheck("sd-card", "grep -E ' /media/mmcblk[0-9]p1 vfat ' /proc/mounts", (" vfat ",)),
            ShellCheck("modules", 'test -s "/lib/modules/$(uname -r)/modules.dep"', ()),
        ))
        for name, run_modes, phases in (
            ("rpi-smoke", ("smoke", "install", "full"), (BootPhase(boot, smoke),)),
            ("rpi-diskless", ("install", "full"), (BootPhase(boot, save_settings), BootPhase(boot, persisted_login))),
        ):
            scenarios.append(Scenario(
                name=f"{name}-{board.machine}",
                tier="smoke" if name == "rpi-smoke" else "install",
                storage=boot_media_only(boot_mode="rpi"),
                phases=phases,
                # Always emulated with TCG.
                resources=Resources(timeout_seconds=300, concurrency_cost=2),
                run_modes=run_modes,
            ))
    return scenarios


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
            # The initramfs stops looking for an apkovl 250 ms after it finds the
            # boot media. On aarch64 a separate USB disk shows up later than that.
            # BIOS boots, which are x86 only, find the disk without a delay.
            disk_login = replace(reboot_login, grub_kernel_options="usbdelay=2") if disk_type == "usb" else reboot_login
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
                        BootPhase(iso_boot(), disk_login),
                    ),
                ))
    return scenarios


def integration_tiny_cloud_scenarios() -> list[Scenario]:
    return [
        Scenario(
            name="tiny-cloud-bios-integration",
            tier="smoke",
            storage=boot_media_only(boot_mode="bios"),
            phases=(BootPhase(iso_boot(), TinyCloudConfig(
                login=_iso_login("tiny-cloud-smoke"),
                hostname="tiny-cloud-smoke",
                marker="TINY_CLOUD_OK",
            )),),
            resources=Resources(memory_mb=512, vcpus=1, timeout_seconds=45),
            run_modes=("full",),
        )
    ]


def integration_tiny_cloud_ssh_scenarios() -> list[Scenario]:
    return [
        Scenario(
            name=f"tiny-cloud-ssh-{boot_mode}-integration",
            tier="smoke",
            storage=boot_media_only(boot_mode=boot_mode),
            phases=(BootPhase(iso_boot(), TinyCloudConfig(
                login=_iso_login("tiny-cloud-ssh"),
                hostname="tiny-cloud-ssh",
                marker="TINY_CLOUD_SSH_OK",
                ssh_username="alpine",
                ssh_command="hostname",
                ssh_output_markers=("tiny-cloud-ssh",),
            )),),
            resources=Resources(memory_mb=512, vcpus=1, timeout_seconds=60),
            run_modes=("full",),
        )
        for boot_mode in ("bios", "uefi")
    ]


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


# setup-disk installs firmware for the drivers in use, including built-in ones.
_FIRMWARE_CHECK = (
    'case "$(uname -m)" in loongarch64) fw=bnx2;; ppc64le) fw=e100;; *) fw=none;; esac;'
    ' apk info -e "linux-firmware-$fw"'
)


def _sys_install_scenario(
    name: str,
    disk_mode: str,
    rootfs: str = "ext4",
    boot_mode: str = "bios",
    disk_count: int = 1,
    disk_type: str = "virtio",
    timeout: int = 300,
    encryption_password: str | None = None,
    boot_passphrase: str | None = None,
    disk_device: str | None = None,
    disk_label: str | None = None,
    tier: str = "install",
    run_modes: tuple[str, ...] = ("install", "full"),
    setup_udev: bool = False,
) -> Scenario:
    shell_checks = [ShellCheck(name="rootfs", command="awk '$2 == \"/\" { print $3 }' /proc/mounts", output_markers=(rootfs,))]
    shell_checks.extend((
        ShellCheck("user", "id -un", ("juser",)),
        ShellCheck("home", "pwd", ("/home/juser",)),
        ShellCheck("firmware", _FIRMWARE_CHECK, ("linux-firmware-",)),
        ShellCheck(
            "boot-size",
            "df -Pk /boot | awk 'NR == 2 { if ($2 < 90000) exit 1; print \"BOOT_SIZE_OK\" }'",
            ("BOOT_SIZE_OK",),
        ),
    ))
    if disk_mode == "lvmsys":
        shell_checks.append(ShellCheck(name="lvm-root", command="awk '$2 == \"/\" { print $1 }' /proc/mounts", output_markers=("lv_root",)))
    if setup_udev:
        root_device = """root=$(awk '$5 == "/" { print "/sys/dev/block/" $3 }' /proc/self/mountinfo)"""
        shell_checks.append(ShellCheck("udev", "rc-service udev status", ("started",)))
        if disk_mode == "lvmsys":
            shell_checks.append(ShellCheck(
                "lvm-device-nodes",
                "test -b /dev/mapper/vg0-lv_root && test -b /dev/vg0/lv_root",
                (),
            ))
        if disk_mode == "cryptsys":
            shell_checks.append(ShellCheck(
                "encrypted-root",
                root_device + " && test -b /dev/mapper/root"
                " && grep -qs '^CRYPT-LUKS' \"$root\"/dm/uuid \"$root\"/slaves/*/dm/uuid",
                (),
            ))
        if disk_count == 2 and disk_mode == "sys":
            shell_checks.append(ShellCheck(
                "raid1-root",
                root_device + ' && test "$(cat "$root/md/level")" = raid1'
                ' && test "$(cat "$root/md/raid_disks")" = 2'
                # The second member may still be recovering when login becomes available.
                """ && timeout 30 sh -c 'while [ "$(cat "$1/degraded")" != 0 ]; do sleep 1; done' sh "$root/md" """
                "|| { cat /proc/mdstat; exit 1; }",
                (),
            ))
    if disk_count > 1:
        shell_checks.append(ShellCheck(name="raid1", command="cat /proc/mdstat", output_markers=("raid1",)))
    disk_login_pw = SmokeLoginConfig(
        console_markers=("login:",),
        login_user="juser",
        password="test1234",
        boot_passphrase=boot_passphrase,
        post_login_markers=("alpine:~$",),
        shell_checks=tuple(shell_checks),
        doas_poweroff=True,
    )
    installer_config = SetupAlpineConfig(
        login=_iso_login(),
        installer_hostname="alpine",
        password="test1234",
        create_user=True,
        disk_mode=disk_mode,
        disk_device=disk_device or _disk_device_names(disk_type, disk_count),
        rootfs=rootfs,
        disk_label=disk_label,
        encryption_password=encryption_password,
        retry_encryption_confirmation=encryption_password is not None,
        setup_udev=setup_udev,
    )
    return Scenario(
        name=name,
        tier=tier,
        storage=StorageLayout(disk_count=disk_count, disk_type=disk_type, disk_size_mb=2048, boot_mode=boot_mode),
        resources=Resources(memory_mb=1024, vcpus=2, timeout_seconds=timeout, concurrency_cost=2),
        run_modes=run_modes,
        phases=(
            BootPhase(iso_boot(), installer_config),
            BootPhase(disk_boot(), disk_login_pw),
        ),
    )


def _disk_device_names(disk_type: str, disk_count: int) -> str:
    if disk_type == "virtio":
        return " ".join(f"vd{chr(ord('a') + index)}" for index in range(disk_count))
    if disk_type in ("ide", "usb"):
        return " ".join(f"sd{chr(ord('a') + index)}" for index in range(disk_count))
    if disk_type == "nvme":
        return " ".join(f"nvme{index}n1" for index in range(disk_count))
    raise ValueError(f"unsupported disk type: {disk_type}")


def integration_setup_alpine_sys_scenarios(mode: str = "install") -> list[Scenario]:
    curated = _curated_sys_install_scenarios()
    if mode == "smoke":
        return []
    if mode == "install":
        return curated
    if mode == "full":
        return _dedupe_sys_install_scenarios(
            curated + _extended_sys_install_scenarios() + integration_setup_alpine_sys_parity_scenarios()
        )
    raise ValueError(f"unknown sys install mode: {mode}")


def _curated_sys_install_scenarios() -> list[Scenario]:
    return [
        _sys_install_scenario("sys-ext4-bios", disk_mode="sys", rootfs="ext4"),
        _sys_install_scenario("sys-ext4-uefi", disk_mode="sys", rootfs="ext4", boot_mode="uefi"),
        _sys_install_scenario("sys-xfs-bios", disk_mode="sys", rootfs="xfs"),
        _sys_install_scenario("sys-btrfs-bios", disk_mode="sys", rootfs="btrfs"),
        _sys_install_scenario("lvmsys-ext4-bios", disk_mode="lvmsys", rootfs="ext4"),
        _sys_install_scenario("cryptsys-ext4-bios", disk_mode="cryptsys", rootfs="ext4", encryption_password="test1234", boot_passphrase="test1234"),
        _sys_install_scenario("sys-ext4-raid1", disk_mode="sys", rootfs="ext4", disk_count=2),
        _sys_install_scenario("sys-ext4-gpt-bios", disk_mode="sys", rootfs="ext4", disk_label="gpt"),
        _sys_install_scenario("sys-ext4-nvme-bios", disk_mode="sys", rootfs="ext4", disk_type="nvme"),
        _sys_install_scenario("sys-ext4-usb-bios", disk_mode="sys", rootfs="ext4", disk_type="usb"),
        _sys_install_scenario("sys-ext4-bios-udev", disk_mode="sys", setup_udev=True),
        _sys_install_scenario("lvmsys-ext4-bios-udev", disk_mode="lvmsys", setup_udev=True),
    ]


def _extended_sys_install_scenarios() -> list[Scenario]:
    return [
        _sys_install_scenario(
            "cryptsys-ext4-bios-udev",
            disk_mode="cryptsys",
            encryption_password="test1234",
            boot_passphrase="test1234",
            setup_udev=True,
            tier="matrix",
            run_modes=("full",),
        ),
        _sys_install_scenario(
            "sys-ext4-raid1-udev",
            disk_mode="sys",
            disk_count=2,
            setup_udev=True,
            tier="matrix",
            run_modes=("full",),
        ),
        _sys_install_scenario(
            "sys-btrfs-bios-udev",
            disk_mode="sys",
            rootfs="btrfs",
            setup_udev=True,
            tier="matrix",
            run_modes=("full",),
        ),
        _sys_install_scenario(
            "sys-ext4-usb-gpt-bios",
            disk_mode="sys",
            rootfs="ext4",
            disk_type="usb",
            disk_label="gpt",
            tier="matrix",
            run_modes=("full",),
        ),
        _sys_install_scenario(
            "sys-ext4-usb-uefi",
            disk_mode="sys",
            rootfs="ext4",
            boot_mode="uefi",
            disk_type="usb",
            tier="matrix",
            run_modes=("full",),
        ),
        _sys_install_scenario(
            "sys-ext4-usb-raid1",
            disk_mode="sys",
            rootfs="ext4",
            disk_type="usb",
            disk_count=2,
            tier="matrix",
            run_modes=("full",),
        ),
    ]


def integration_setup_alpine_sys_parity_scenarios() -> list[Scenario]:
    scenarios = []
    for rootfs in ("ext4", "xfs", "btrfs"):
        for boot_mode in ("bios", "uefi"):
            for disk_mode in ("sys", "lvmsys", "cryptsys"):
                for disk_count in (1, 2):
                    for disk_type in ("virtio", "ide", "nvme"):
                        for disk_label in (None, "gpt"):
                            name = _sys_install_parity_name(
                                disk_mode=disk_mode,
                                rootfs=rootfs,
                                boot_mode=boot_mode,
                                disk_type=disk_type,
                                disk_count=disk_count,
                                disk_label=disk_label,
                            )
                            scenarios.append(
                                _sys_install_scenario(
                                    name,
                                    disk_mode=disk_mode,
                                    rootfs=rootfs,
                                    boot_mode=boot_mode,
                                    disk_count=disk_count,
                                    disk_type=disk_type,
                                    timeout=300,
                                    encryption_password="test1234" if disk_mode == "cryptsys" else None,
                                    boot_passphrase="test1234" if disk_mode == "cryptsys" else None,
                                    disk_label=disk_label,
                                    tier="matrix",
                                    run_modes=("full",),
                                )
                            )
    return scenarios


def _dedupe_sys_install_scenarios(scenarios: list[Scenario]) -> list[Scenario]:
    deduped = []
    seen = set()
    for scenario in scenarios:
        key = _sys_install_key(scenario)
        if key in seen:
            continue
        deduped.append(scenario)
        seen.add(key)
    return deduped


def _sys_install_key(scenario: Scenario) -> tuple[str, str, str, int, str, str | None, bool]:
    installer = scenario.phases[0].config
    return (
        installer.disk_mode,
        installer.rootfs,
        scenario.storage.boot_mode,
        scenario.storage.disk_count,
        scenario.storage.disk_type,
        installer.disk_label,
        installer.setup_udev,
    )


def _sys_install_parity_name(
    disk_mode: str,
    rootfs: str,
    boot_mode: str,
    disk_type: str,
    disk_count: int,
    disk_label: str | None,
) -> str:
    label = "-gpt" if disk_label == "gpt" else ""
    return f"{disk_mode}-{rootfs}-{boot_mode}-{disk_type}-disks{disk_count}{label}"


def integration_xen_dom0_scenarios() -> list[Scenario]:
    dom0_checks = (
        ShellCheck(name="xen-hypervisor", command="cat /proc/xen/capabilities", output_markers=("control_d",)),
        ShellCheck(name="xen-bridge", command="xl list", output_markers=("Domain-0",)),
        pv_domain_check(),
    )
    disk_login = SmokeLoginConfig(
        console_markers=("login:",),
        login_user="root",
        password="test1234",
        post_login_markers=("alpine:~#",),
    )
    installer = SetupAlpineConfig(
        login=_iso_login(),
        installer_hostname="alpine",
        password="test1234",
        disk_mode="sys",
        disk_device="sda",
        post_install_shell_checks=dom0_checks,
    )
    return [
        Scenario(
            name="xen-dom0-pv",
            tier="install",
            storage=StorageLayout(disk_count=1, disk_type="ide", disk_size_mb=2048, boot_mode="bios"),
            resources=Resources(memory_mb=1024, vcpus=2, timeout_seconds=300, concurrency_cost=2),
            run_modes=("full",),
            required_flavor="xen",
            phases=(
                BootPhase(iso_boot(), installer),
                BootPhase(disk_boot(), disk_login),
            ),
        )
    ]
