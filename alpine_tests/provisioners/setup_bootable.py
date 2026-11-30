from __future__ import annotations

from ..console import ConsoleSession
from ..machine import Machine
from ..models import Scenario, SetupBootableConfig
from .interactive import ProvisionerResult, load_alpine_conf, login_to_shell, run_shell_command


class SetupBootableProvisioner:
    def run(
        self, machine: Machine, scenario: Scenario, config: SetupBootableConfig, console: ConsoleSession,
    ) -> ProvisionerResult:
        bootable = config
        login_to_shell(machine, scenario, bootable.login, console)
        load_alpine_conf(machine, scenario, bootable.login, console)

        self._setup_network(machine, console, scenario, bootable)
        self._partition_disk(machine, console, scenario, bootable)
        self._run_setup_bootable(machine, console, scenario, bootable)
        self._configure_boot_console(machine, console, scenario, bootable)

        console.sendline("poweroff")
        machine.record_event("console:sendline:poweroff")

        return ProvisionerResult(shutdown_requested=True)

    def _setup_network(self, machine: Machine, console: ConsoleSession, scenario: Scenario, bootable: SetupBootableConfig) -> None:
        self._run_checked_command(
            machine,
            console,
            scenario,
            bootable,
            "setup-interfaces -a -r && setup-apkrepos -1 && apk add --quiet util-linux",
            "console:sendline:setup-interfaces-apkrepos",
        )
        machine.record_event("console:network-repos-ready")

    def _partition_disk(self, machine: Machine, console: ConsoleSession, scenario: Scenario, bootable: SetupBootableConfig) -> None:
        label = "gpt" if scenario.storage.boot_mode == "uefi" else "dos"
        type_code = "U" if scenario.storage.boot_mode == "uefi" else "L"
        label_flag = f"--label {label}" if scenario.storage.boot_mode == "uefi" else ""
        self._run_checked_command(
            machine,
            console,
            scenario,
            bootable,
            f"echo ',,{type_code},*' | sfdisk {label_flag} {bootable.disk_device}",
            f"console:sendline:sfdisk-{bootable.disk_device}",
        )
        machine.record_event("console:partition-ok")

        self._run_checked_command(
            machine,
            console,
            scenario,
            bootable,
            f"mkfs.{bootable.fs_type} {bootable.partition}",
            f"console:sendline:mkfs.{bootable.fs_type}",
        )
        machine.record_event("console:mkfs-ok")

        self._run_checked_command(
            machine,
            console,
            scenario,
            bootable,
            f"modprobe {bootable.fs_type}",
            f"console:sendline:modprobe-{bootable.fs_type}",
        )
        machine.record_event("console:modprobe-ok")

    def _run_setup_bootable(self, machine: Machine, console: ConsoleSession, scenario: Scenario, bootable: SetupBootableConfig) -> None:
        self._run_checked_command(
            machine,
            console,
            scenario,
            bootable,
            f"setup-bootable /media/cdrom {bootable.partition}",
            f"console:sendline:setup-bootable-{bootable.partition}",
        )
        machine.record_event("console:setup-bootable-ok")

    def _configure_boot_console(self, machine: Machine, console: ConsoleSession, scenario: Scenario, bootable: SetupBootableConfig) -> None:
        mount_cmd = f"mount -t {bootable.fs_type} {bootable.partition} /mnt && echo OK"
        self._run_checked_command(
            machine,
            console,
            scenario,
            bootable,
            mount_cmd,
            f"console:sendline:mount-{bootable.partition}",
        )
        machine.record_event("console:mount-ok")

        console_device = bootable.console_device or scenario.release.serial_console
        if scenario.storage.boot_mode == "uefi":
            sed_cmd = (
                f"sed -i -E -e '/^linux/s/console=[^ ]+//g' "
                f"-e '/^linux/s/$/ console={console_device}/' "
                f"/mnt/boot/grub/grub.cfg && echo OK"
            )
        else:
            sed_cmd = (
                f"sed -i -E -e '/^APPEND/s/ console=[^ ]+//g' "
                f"-e '/^APPEND/s/$/ console={console_device}/' "
                f"/mnt/boot/syslinux/syslinux.cfg && echo OK"
            )
        self._run_checked_command(
            machine,
            console,
            scenario,
            bootable,
            sed_cmd,
            "console:sendline:sed-boot-config",
        )
        machine.record_event("console:boot-config-ok")

        self._run_checked_command(
            machine,
            console,
            scenario,
            bootable,
            "umount /mnt",
            "console:sendline:umount",
        )
        machine.record_event("console:umount-ok")

    def _run_checked_command(
        self,
        machine: Machine,
        console: ConsoleSession,
        scenario: Scenario,
        bootable: SetupBootableConfig,
        command: str,
        event: str,
    ) -> None:
        machine.record_event(event)
        try:
            run_shell_command(
                console, command, (),
                bootable.login.post_login_markers,
                scenario.resources.timeout_seconds,
            )
        except RuntimeError:
            machine.record_event(f"{event}:failed")
            raise
