from __future__ import annotations

import time

from ..console import ConsoleSession
from ..machine import Machine
from ..models import Scenario, SetupAlpineConfig
from .interactive import ProvisionerResult, load_alpine_conf, login_to_shell, run_shell_command


UDEV_DIAGNOSTICS_ARTIFACT = "udev-diagnostics.txt"

# Shows whether udev is stuck on specific events or the guest is just slow.
UDEV_DIAGNOSTICS_COMMAND = (
    "for c in 'cat /proc/uptime /proc/loadavg' 'cat /proc/pressure/cpu /proc/pressure/io'"
    " 'udevadm settle --timeout=10; echo exit=$?' 'ls -la /run/udev'"
    " 'ps -o pid,stat,time,args' 'rc-status -a' 'dmesg | tail -n 200';"
    " do echo \"### $c\"; eval \"$c\" 2>&1; done; true"
)


def collect_udev_diagnostics(machine: Machine, installer: SetupAlpineConfig, console: ConsoleSession) -> str:
    """Save guest udev state after a failed setup-devd and return a note for the failure."""
    machine.record_event("console:udev-diagnostics")
    try:
        output = run_shell_command(
            console, UDEV_DIAGNOSTICS_COMMAND, (), installer.login.post_login_markers, 60,
        )
    except (RuntimeError, TimeoutError) as exc:
        output = f"could not collect udev diagnostics: {exc}\n"
    machine.write_phase_artifact(UDEV_DIAGNOSTICS_ARTIFACT, output)
    return f"udev diagnostics: {machine.phase_path / UDEV_DIAGNOSTICS_ARTIFACT}"


class SetupAlpineProvisioner:
    cryptsetup_passphrase_delay_seconds = 0.2

    def run(
        self, machine: Machine, scenario: Scenario, config: SetupAlpineConfig, console: ConsoleSession,
    ) -> ProvisionerResult:
        installer = config
        login_to_shell(machine, scenario, installer.login, console)
        load_alpine_conf(machine, scenario, installer.login, console)

        if installer.fix_boot_console:
            export_offset = len(console.read())
            serial = scenario.release.serial_console
            console.sendline(f"export KERNELOPTS='quiet console={serial}'")
            machine.record_event(f"console:sendline:export-KERNELOPTS-console-{serial}")
            console.expect_after(
                ("localhost:~#", f"{installer.installer_hostname}:~#"),
                from_offset=export_offset,
                timeout=scenario.resources.timeout_seconds,
            )
            machine.record_event("console:kernelopts-exported")

        if installer.rootfs != "ext4":
            export_offset = len(console.read())
            console.sendline(f"export ROOTFS={installer.rootfs}")
            machine.record_event(f"console:sendline:export-ROOTFS-{installer.rootfs}")
            console.expect_after(
                ("localhost:~#", f"{installer.installer_hostname}:~#"),
                from_offset=export_offset,
                timeout=scenario.resources.timeout_seconds,
            )
            machine.record_event("console:rootfs-exported")

        if installer.disk_label is not None:
            export_offset = len(console.read())
            console.sendline(f"export DISKLABEL={installer.disk_label}")
            machine.record_event(f"console:sendline:export-DISKLABEL-{installer.disk_label}")
            console.expect_after(
                ("localhost:~#", f"{installer.installer_hostname}:~#"),
                from_offset=export_offset,
                timeout=scenario.resources.timeout_seconds,
            )
            machine.record_event("console:disklabel-exported")

        if installer.setup_udev:
            machine.record_event("console:sendline:setup-devd-udev")
            try:
                run_shell_command(
                    console,
                    # Use a temporary DHCP lease so setup-alpine configures the interface itself.
                    "ip link set eth0 up && udhcpc -n -q -i eth0 && setup-apkrepos -1 && setup-devd udev"
                    " && ip link set eth0 down && ip addr flush dev eth0",
                    (), installer.login.post_login_markers, scenario.resources.timeout_seconds,
                )
            except RuntimeError as exc:
                note = collect_udev_diagnostics(machine, installer, console)
                raise RuntimeError(f"{exc}\n{note}") from exc

        # The shell installer bootstraps with mdev, then switches to DEVDOPTS.
        console.sendline("DEVDOPTS=udev setup-alpine" if installer.setup_udev else "setup-alpine")
        machine.record_event("console:sendline:setup-alpine")

        first_prompt = console.expect(
            ("Select keyboard layout: [none] ", "Enter system hostname"),
            timeout=scenario.resources.timeout_seconds,
        )
        machine.record_event(f"console:installer-prompt-matched:{first_prompt.pattern}")

        if first_prompt.pattern == "Select keyboard layout: [none] ":
            console.sendline("none")
            machine.record_event("console:sendline:none")
            hostname_prompt = console.expect(
                ("Enter system hostname",),
                timeout=scenario.resources.timeout_seconds,
            )
            machine.record_event(f"console:installer-prompt-matched:{hostname_prompt.pattern}")

        console.sendline(installer.installer_hostname)
        machine.record_event(f"console:sendline:{installer.installer_hostname}")

        if installer.installer_next_markers:
            next_prompt = console.expect(
                installer.installer_next_markers,
                timeout=scenario.resources.timeout_seconds,
            )
            machine.record_event(f"console:installer-next-matched:{next_prompt.pattern}")

        if installer.password is not None:
            self._run_network_config(machine, console, scenario)
            self._run_password(machine, console, scenario, installer.password)
            self._run_timezone_proxy(machine, console, scenario, installer)
            self._run_mirror_selection(machine, console, scenario)
            self._run_user_ssh(machine, console, scenario, installer)
            disk_offset = self._run_disk_selection(machine, console, scenario, installer)
            post_install_offset = self._run_config_storage(machine, console, scenario, installer, disk_offset)
            if post_install_offset is not None:
                self._wait_for_prompt(machine, console, scenario, installer, from_offset=post_install_offset)
            for check in installer.post_install_shell_checks:
                machine.record_event(f"console:post-check-send:{check.name}")
                run_shell_command(
                    console, check.command, check.output_markers,
                    (f"{installer.installer_hostname}:~#", "localhost:~#"),
                    scenario.resources.timeout_seconds,
                )
                for marker in check.output_markers:
                    machine.record_event(f"console:post-check-matched:{check.name}:{marker}")
            console.sendline("poweroff")
            machine.record_event("console:sendline:poweroff")

        return ProvisionerResult(shutdown_requested=installer.password is not None)

    def _run_network_config(self, machine: Machine, console: ConsoleSession, scenario: Scenario) -> None:
        console.sendline()
        machine.record_event("console:sendline:<enter>")
        bridge_or_ip = console.expect(
            ("Do you want to bridge", "IPv4 address for eth0?", "IPv4 address for", "Ip address for eth0?", "Ip address for"),
            timeout=scenario.resources.timeout_seconds,
        )
        if bridge_or_ip.pattern.startswith("Do you want to bridge"):
            machine.record_event(f"console:installer-prompt-matched:{bridge_or_ip.pattern}")
            console.sendline("n")
            machine.record_event("console:sendline:n")
            ip_prompt = console.expect(
                ("IPv4 address for eth0?", "IPv4 address for", "Ip address for eth0?", "Ip address for"),
                timeout=scenario.resources.timeout_seconds,
            )
        else:
            ip_prompt = bridge_or_ip
        machine.record_event(f"console:installer-prompt-matched:{ip_prompt.pattern}")

        console.sendline("dhcp")
        machine.record_event("console:sendline:dhcp")

        next_prompt = console.expect_after(
            ("IPv6 address for eth0?", "IPv6 address for", "Do you want to do any manual network configuration?"),
            from_offset=ip_prompt.offset + len(ip_prompt.pattern),
            timeout=scenario.resources.timeout_seconds,
        )
        machine.record_event(f"console:installer-prompt-matched:{next_prompt.pattern}")
        if next_prompt.pattern.startswith("IPv6 address for"):
            console.sendline()
            machine.record_event("console:sendline:<enter>")
            manual_prompt = console.expect_after(
                ("Do you want to do any manual network configuration?",),
                from_offset=next_prompt.offset + len(next_prompt.pattern),
                timeout=scenario.resources.timeout_seconds,
            )
            machine.record_event(f"console:installer-prompt-matched:{manual_prompt.pattern}")
        console.sendline()
        machine.record_event("console:sendline:<enter>")

    def _run_password(self, machine: Machine, console: ConsoleSession, scenario: Scenario, password: str) -> None:
        password_prompt = console.expect(
            ("New password:",),
            timeout=scenario.resources.timeout_seconds,
        )
        machine.record_event(f"console:installer-prompt-matched:{password_prompt.pattern}")
        console.sendline(password)
        machine.record_event("console:sendline:<password>")

        retype_prompt = console.expect(
            ("Retype password:",),
            timeout=scenario.resources.timeout_seconds,
        )
        machine.record_event(f"console:installer-prompt-matched:{retype_prompt.pattern}")
        console.sendline(password)
        machine.record_event("console:sendline:<password>")

    def _run_timezone_proxy(self, machine: Machine, console: ConsoleSession, scenario: Scenario, installer: SetupAlpineConfig) -> None:
        tz_prompt = console.expect(
            ("Which timezone",),
            timeout=scenario.resources.timeout_seconds,
        )
        machine.record_event(f"console:installer-prompt-matched:{tz_prompt.pattern}")
        console.sendline(installer.timezone)
        machine.record_event(f"console:sendline:{installer.timezone}")

        proxy_prompt = console.expect(
            ("HTTP/FTP proxy URL?",),
            timeout=scenario.resources.timeout_seconds,
        )
        machine.record_event(f"console:installer-prompt-matched:{proxy_prompt.pattern}")
        if installer.proxy_url:
            console.sendline(installer.proxy_url)
            machine.record_event(f"console:sendline:{installer.proxy_url}")
        else:
            console.sendline()
            machine.record_event("console:sendline:<enter>")

    def _run_mirror_selection(self, machine: Machine, console: ConsoleSession, scenario: Scenario) -> None:
        offset = 0
        while True:
            match = console.expect_after(
                (
                    "Which NTP client to run?",
                    "--More--",
                    "Enter mirror number",
                ),
                from_offset=offset,
                timeout=scenario.resources.timeout_seconds,
            )
            machine.record_event(f"console:installer-prompt-matched:{match.pattern[:40]}")
            offset = match.offset + len(match.pattern)
            if match.pattern == "--More--":
                console.sendline("q")
                machine.record_event("console:sendline:q")
            elif match.pattern == "Enter mirror number":
                console.sendline("1")
                machine.record_event("console:sendline:1")
                break
            else:
                console.sendline("none")
                machine.record_event("console:sendline:none")

    def _run_user_ssh(self, machine: Machine, console: ConsoleSession, scenario: Scenario, installer: SetupAlpineConfig) -> None:
        user_prompt = console.expect(
            ("Setup a user",),
            timeout=scenario.resources.timeout_seconds,
        )
        machine.record_event(f"console:installer-prompt-matched:{user_prompt.pattern}")
        if installer.create_user:
            console.sendline(installer.user_name)
            machine.record_event(f"console:sendline:{installer.user_name}")
            offset = user_prompt.offset + len(user_prompt.pattern)
            prompts = (
                ("Full name for user", ""),
                ("New password:", installer.password or ""),
                ("Retype password:", installer.password or ""),
                ("Enter ssh key or URL for", "none"),
            )
            for pattern, answer in prompts:
                match = console.expect_after((pattern,), from_offset=offset, timeout=scenario.resources.timeout_seconds)
                offset = match.offset + len(match.pattern)
                console.sendline(answer)
                machine.record_event(f"console:user-prompt-matched:{pattern}")
        else:
            console.sendline("no")
            machine.record_event("console:sendline:no")

        ssh_prompt = console.expect(
            ("Which ssh server?",),
            timeout=scenario.resources.timeout_seconds,
        )
        machine.record_event(f"console:installer-prompt-matched:{ssh_prompt.pattern}")
        console.sendline(installer.ssh_server)
        machine.record_event(f"console:sendline:{installer.ssh_server}")

    def _run_disk_selection(self, machine: Machine, console: ConsoleSession, scenario: Scenario, installer: SetupAlpineConfig) -> int:
        disk_prompt = console.expect(
            ("Available disks are", "Which disk", "No disks available"),
            timeout=scenario.resources.timeout_seconds,
        )
        machine.record_event(f"console:installer-prompt-matched:{disk_prompt.pattern}")

        if disk_prompt.pattern == "No disks available":
            console.sendline("n")
            machine.record_event("console:sendline:n")
        elif disk_prompt.pattern == "Available disks are":
            disk_choice = console.expect(
                ("Which disk",),
                timeout=scenario.resources.timeout_seconds,
            )
            machine.record_event(f"console:installer-prompt-matched:{disk_choice.pattern}")
            disk_prompt = disk_choice
            console.sendline(installer.disk_device)
            machine.record_event(f"console:sendline:{installer.disk_device}")
        else:
            console.sendline(installer.disk_device)
            machine.record_event(f"console:sendline:{installer.disk_device}")

        return disk_prompt.offset + len(disk_prompt.pattern)

    def _run_config_storage(self, machine: Machine, console: ConsoleSession, scenario: Scenario, installer: SetupAlpineConfig, from_offset: int) -> int | None:
        post_disk_offset = from_offset
        if installer.disk_mode != "none":
            mode_prompt = console.expect(
                ("How would you like to use",),
                timeout=scenario.resources.timeout_seconds,
            )
            machine.record_event(f"console:installer-prompt-matched:{mode_prompt.pattern}")
            console.sendline(installer.disk_mode)
            machine.record_event(f"console:sendline:{installer.disk_mode}")
            post_disk_offset = self._run_rootfs_selection(machine, console, scenario, installer)

        # Go rewrite of setup-alpine (edge) skips the config storage/cache
        # prompts after sys install. Match shell prompts only after the disk
        # erase prompt so stale login prompts in the transcript are ignored.
        storage_patterns = ("Enter where to store configs",)
        if installer.disk_mode != "none":
            storage_patterns = storage_patterns + (f"{installer.installer_hostname}:~#", "localhost:~#")
        try:
            storage_prompt = console.expect_after(
                storage_patterns,
                from_offset=post_disk_offset,
                timeout=scenario.resources.timeout_seconds,
            )
        except TimeoutError:
            machine.record_event("console:config-storage-skipped")
            if installer.disk_mode != "none":
                raise
            return post_disk_offset

        if storage_prompt.pattern in (f"{installer.installer_hostname}:~#", "localhost:~#"):
            machine.record_event("console:config-storage-skipped")
            machine.record_event(f"console:post-install-prompt-matched:{storage_prompt.pattern}")
            return None

        machine.record_event(f"console:installer-prompt-matched:{storage_prompt.pattern}")
        if installer.config_storage_default:
            console.sendline()
            machine.record_event("console:sendline:<enter>")
        else:
            console.sendline(installer.installer_hostname)
            machine.record_event("console:sendline:config-storage")

        cache_patterns = ("Enter apk cache directory",)
        if installer.disk_mode != "none":
            cache_patterns = cache_patterns + (f"{installer.installer_hostname}:~#", "localhost:~#")
        try:
            cache_prompt = console.expect_after(
                cache_patterns,
                from_offset=storage_prompt.offset,
                timeout=scenario.resources.timeout_seconds,
            )
        except TimeoutError:
            machine.record_event("console:cache-prompt-skipped")
            if installer.disk_mode != "none":
                raise
            return post_disk_offset

        if cache_prompt.pattern in (f"{installer.installer_hostname}:~#", "localhost:~#"):
            machine.record_event("console:cache-prompt-skipped")
            machine.record_event(f"console:post-install-prompt-matched:{cache_prompt.pattern}")
            return None

        machine.record_event(f"console:installer-prompt-matched:{cache_prompt.pattern}")
        if installer.cache_dir_default:
            console.sendline()
            machine.record_event("console:sendline:<enter>")
        else:
            console.sendline()
            machine.record_event("console:sendline:<enter>")

        return cache_prompt.offset + len(cache_prompt.pattern)

    def _run_rootfs_selection(self, machine: Machine, console: ConsoleSession, scenario: Scenario, installer: SetupAlpineConfig) -> int:
        filesystem_prompts = ("Which filesystem", "Available filesystems")
        erase_prompts = ("WARNING: Erase the above disk", "Erase the above disk")
        prompt = console.expect(
            filesystem_prompts + erase_prompts,
            timeout=scenario.resources.timeout_seconds,
        )
        if prompt.pattern in filesystem_prompts:
            machine.record_event(f"console:installer-prompt-matched:{prompt.pattern}")
            console.sendline(installer.rootfs)
            machine.record_event(f"console:sendline:{installer.rootfs}")
            prompt = console.expect_after(
                erase_prompts,
                from_offset=prompt.offset + len(prompt.pattern),
                timeout=scenario.resources.timeout_seconds,
            )
        else:
            machine.record_event("console:no-rootfs-prompt")

        machine.record_event(f"console:installer-prompt-matched:{prompt.pattern[:40]}")
        post_disk_offset = prompt.offset
        console.sendline("y")
        machine.record_event("console:sendline:y")

        if installer.disk_mode in ("cryptsys", "crypt") or installer.encryption_password is not None:
            self._run_cryptsetup(machine, console, scenario, installer)

        return post_disk_offset

    def _run_cryptsetup(self, machine: Machine, console: ConsoleSession, scenario: Scenario, installer: SetupAlpineConfig) -> None:
        passphrase = installer.encryption_password or "testpassword"

        try:
            passphrase_prompt = console.expect(
                ("Enter passphrase for",),
                timeout=scenario.resources.timeout_seconds,
            )
        except TimeoutError:
            machine.record_event("console:cryptsetup-format-prompt-missed")
            raise
        machine.record_event("console:cryptsetup-format-prompt")
        time.sleep(self.cryptsetup_passphrase_delay_seconds)
        console.sendline(passphrase)
        machine.record_event("console:sendline:<crypt-password>")

        try:
            verify_prompt = console.expect_after(
                ("Verify passphrase:",),
                from_offset=passphrase_prompt.offset + len(passphrase_prompt.pattern),
                timeout=60,
            )
        except TimeoutError:
            machine.record_event("console:cryptsetup-verify-prompt-missed")
            raise
        machine.record_event("console:cryptsetup-verify-prompt")
        time.sleep(self.cryptsetup_passphrase_delay_seconds)
        console.sendline("WRONGPASSWORD" if installer.retry_encryption_confirmation else passphrase)
        machine.record_event("console:sendline:<crypt-password-verify>")
        if installer.retry_encryption_confirmation:
            retry = console.expect_after(
                ("Enter passphrase for",),
                from_offset=verify_prompt.offset + len(verify_prompt.pattern),
                timeout=scenario.resources.timeout_seconds,
            )
            time.sleep(self.cryptsetup_passphrase_delay_seconds)
            console.sendline(passphrase)
            verify = console.expect_after(
                ("Verify passphrase:",), from_offset=retry.offset + len(retry.pattern),
                timeout=scenario.resources.timeout_seconds,
            )
            time.sleep(self.cryptsetup_passphrase_delay_seconds)
            console.sendline(passphrase)
            verify_prompt = verify
            machine.record_event("console:cryptsetup-confirmation-retried")

        reopen_message = "Enter password again to unlock disk for installation."
        unlock_prompt = "Enter passphrase for"
        next_prompt = console.expect_after(
            (reopen_message, unlock_prompt, f"{installer.installer_hostname}:~#", "localhost:~#"),
            from_offset=verify_prompt.offset + len(verify_prompt.pattern),
            timeout=scenario.resources.timeout_seconds,
        )
        if next_prompt.pattern == reopen_message:
            machine.record_event("console:cryptsetup-reopen-msg-matched")
            console.expect_after(
                (unlock_prompt,), from_offset=next_prompt.offset + len(next_prompt.pattern),
                timeout=scenario.resources.timeout_seconds,
            )
        else:
            machine.record_event("console:cryptsetup-reopen-msg-skipped")
            if next_prompt.pattern != unlock_prompt:
                return
        machine.record_event("console:cryptsetup-unlock-prompt")
        time.sleep(self.cryptsetup_passphrase_delay_seconds)
        console.sendline(passphrase)
        machine.record_event("console:sendline:<crypt-password>")

    def _wait_for_prompt(self, machine: Machine, console: ConsoleSession, scenario: Scenario, installer: SetupAlpineConfig, from_offset: int = 0) -> None:
        prompt = console.expect_after(
            (f"{installer.installer_hostname}:~#", "localhost:~#"),
            from_offset=from_offset,
            timeout=scenario.resources.timeout_seconds,
        )
        machine.record_event(f"console:post-install-prompt-matched:{prompt.pattern}")
