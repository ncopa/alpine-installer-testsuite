import re
from dataclasses import replace

import pytest

from alpine_tests.boot import iso_boot
from alpine_tests.console import TranscriptConsoleSession
from alpine_tests.machine import Machine
from alpine_tests.models import (
    BootPhase,
    Release,
    Resources,
    Scenario,
    SetupAlpineConfig,
    SmokeLoginConfig,
)
from alpine_tests.provisioners.setup_alpine import SetupAlpineProvisioner
from alpine_tests.storage import boot_media_only


class ExportConsole(TranscriptConsoleSession):
    def sendline(self, text=""):
        super().sendline(text)
        if text.startswith("export "):
            self.transcript += "\nlocalhost:~#"


def _setup_alpine_transcript() -> str:
    return "\n".join(
        (
            "login:",
            "localhost:~#",
            "Enter system hostname",
            "Ip address for eth0?",
            "Do you want to do any manual network configuration?",
            "New password:",
            "Retype password:",
            "Which timezone",
            "HTTP/FTP proxy URL?",
            "Enter mirror number",
            "Setup a user",
            "Which ssh server?",
            "Available disks are",
            "Which disk",
            "How would you like to use",
            "WARNING: Erase the above disk",
            "alpine:~#",
        )
    )


def _setup_alpine_ipv6_transcript() -> str:
    return "\n".join(
        (
            "login:",
            "localhost:~#",
            "Enter system hostname",
            "IPv4 address for eth0?",
            "IPv6 address for eth0?",
            "Do you want to do any manual network configuration?",
            "New password:",
            "Retype password:",
            "Which timezone",
            "HTTP/FTP proxy URL?",
            "Enter mirror number",
            "Setup a user",
            "Which ssh server?",
            "Available disks are",
            "Which disk",
            "How would you like to use",
            "WARNING: Erase the above disk",
            "alpine:~#",
        )
    )


def _setup_alpine_scenario(name: str, tmp_path, release=None, **config_overrides):
    login = SmokeLoginConfig(
        console_markers=("login:",),
        login_user="root",
        post_login_markers=("localhost:~#",),
    )
    config = SetupAlpineConfig(login=login, password="test1234", **config_overrides)
    scenario = Scenario(
        name=name,
        tier="install",
        storage=boot_media_only(),
        phases=(BootPhase(iso_boot(), config),),
        resources=Resources(timeout_seconds=1),
    )
    if release is not None:
        scenario = replace(scenario, release=release)
    machine = Machine(scenario, tmp_path)
    machine.prepare()
    return scenario, config, machine


def test_network_config_accepts_optional_ipv6_prompt(tmp_path):
    scenario, config, machine = _setup_alpine_scenario("setup-alpine-ipv6", tmp_path)
    console = TranscriptConsoleSession(_setup_alpine_ipv6_transcript())

    result = SetupAlpineProvisioner().run(machine, scenario, config, console)

    assert result.shutdown_requested
    assert "console:installer-prompt-matched:IPv4 address for eth0?" in machine.event_log
    assert "console:installer-prompt-matched:IPv6 address for eth0?" in machine.event_log
    assert console.sent_lines[:7] == ["root", "setup-alpine", "alpine", "", "dhcp", "", ""]


def test_fix_boot_console_exports_kernelopts_before_setup_alpine(tmp_path):
    scenario, config, machine = _setup_alpine_scenario("setup-alpine-fix-console", tmp_path, fix_boot_console=True)
    console = ExportConsole(_setup_alpine_transcript())

    result = SetupAlpineProvisioner().run(machine, scenario, config, console)

    assert result.shutdown_requested
    assert "export KERNELOPTS='quiet console=ttyS0'" in console.sent_lines
    assert console.sent_lines.index("export KERNELOPTS='quiet console=ttyS0'") < console.sent_lines.index(
        "setup-alpine"
    )
    assert "console:sendline:export-KERNELOPTS-console-ttyS0" in machine.event_log
    assert "console:kernelopts-exported" in machine.event_log
    assert "console:sendline:fix-boot-console" not in machine.event_log


def test_fix_boot_console_uses_aarch64_serial_console(tmp_path):
    scenario, config, machine = _setup_alpine_scenario(
        "setup-alpine-fix-console", tmp_path, release=Release("virt", "aarch64"), fix_boot_console=True,
    )
    console = ExportConsole(_setup_alpine_transcript())

    SetupAlpineProvisioner().run(machine, scenario, config, console)

    assert "export KERNELOPTS='quiet console=ttyAMA0'" in console.sent_lines
    assert "console:sendline:export-KERNELOPTS-console-ttyAMA0" in machine.event_log


def test_disk_label_exports_disklabel_before_setup_alpine(tmp_path):
    scenario, config, machine = _setup_alpine_scenario("setup-alpine-gpt", tmp_path, disk_label="gpt")
    console = ExportConsole(_setup_alpine_transcript())

    result = SetupAlpineProvisioner().run(machine, scenario, config, console)

    assert result.shutdown_requested
    assert "export DISKLABEL=gpt" in console.sent_lines
    assert console.sent_lines.index("export DISKLABEL=gpt") < console.sent_lines.index("setup-alpine")
    assert "console:sendline:export-DISKLABEL-gpt" in machine.event_log
    assert "console:disklabel-exported" in machine.event_log


def test_filesystem_prompt_can_arrive_after_one_second(tmp_path):
    import subprocess
    import sys
    from dataclasses import replace

    from alpine_tests.console import LiveConsoleSession

    scenario, config, machine = _setup_alpine_scenario("slow-filesystem-prompt", tmp_path)
    scenario = replace(scenario, resources=Resources(timeout_seconds=5))
    process = subprocess.Popen(
        [sys.executable, "-u", "-c", (
            "import sys, time; time.sleep(1.2); print('Which filesystem'); "
            "answer = sys.stdin.readline().strip(); "
            "assert answer == 'ext4', answer; print('WARNING: Erase the above disk'); "
            "sys.stdin.readline()"
        )],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
    )
    console = LiveConsoleSession(process)
    try:
        SetupAlpineProvisioner()._run_rootfs_selection(machine, console, scenario, config)
        assert console.sent_lines == ["ext4", "y"]
    finally:
        console.close()


def test_install_can_go_straight_to_erase_confirmation(tmp_path):
    scenario, config, machine = _setup_alpine_scenario("no-filesystem-prompt", tmp_path)
    console = TranscriptConsoleSession("WARNING: Erase the above disk")
    SetupAlpineProvisioner()._run_rootfs_selection(machine, console, scenario, config)
    assert console.sent_lines == ["y"]


def test_missing_erase_confirmation_fails(tmp_path):
    import pytest

    scenario, config, machine = _setup_alpine_scenario("no-erase-prompt", tmp_path)
    console = TranscriptConsoleSession("Which filesystem")
    with pytest.raises(TimeoutError):
        SetupAlpineProvisioner()._run_rootfs_selection(machine, console, scenario, config)
    assert console.sent_lines == ["ext4"]


@pytest.mark.parametrize("config,event", [
    ({"fix_boot_console": True}, "kernelopts"),
    ({"rootfs": "xfs"}, "rootfs"),
    ({"disk_label": "gpt"}, "disklabel"),
])
def test_export_does_not_accept_login_prompt(tmp_path, config, event):
    scenario, config, machine = _setup_alpine_scenario("stale-export", tmp_path, **config)
    console = TranscriptConsoleSession(_setup_alpine_transcript())
    with pytest.raises(TimeoutError):
        SetupAlpineProvisioner().run(machine, scenario, config, console)
    assert "setup-alpine" not in console.sent_lines
    assert f"console:{event}-exported" not in machine.event_log


def test_diskless_storage_timeout_does_not_accept_login_prompt(tmp_path):
    import pytest

    scenario, config, machine = _setup_alpine_scenario("stale-diskless", tmp_path, disk_mode="none")
    transcript = _setup_alpine_transcript().split("How would you like to use")[0]
    console = TranscriptConsoleSession(transcript)
    with pytest.raises(TimeoutError):
        SetupAlpineProvisioner().run(machine, scenario, config, console)
    assert "poweroff" not in console.sent_lines


def test_stale_login_prompt_not_matched_after_storage_skip(tmp_path):
    """A shell prompt from before the install must not count as its completion."""
    scenario, config, machine = _setup_alpine_scenario("stale-prompt-test", tmp_path)
    transcript = _setup_alpine_transcript().removesuffix("alpine:~#")
    console = TranscriptConsoleSession(transcript)

    with pytest.raises(TimeoutError):
        SetupAlpineProvisioner().run(machine, scenario, config, console)

    assert "console:config-storage-skipped" in machine.event_log
    assert not any(event.startswith("console:post-install-prompt-matched") for event in machine.event_log)


def test_normal_user_setup_does_not_reuse_root_password_prompts(tmp_path):
    scenario, config, machine = _setup_alpine_scenario("create-user", tmp_path, create_user=True)
    console = TranscriptConsoleSession(
        "New password:\nRetype password:\nSetup a user\nFull name for user juser\n"
        "New password:\nRetype password:\nEnter ssh key or URL for juser\nWhich ssh server?\n"
    )
    SetupAlpineProvisioner()._run_user_ssh(machine, console, scenario, config)
    assert console.sent_lines == ["juser", "", "test1234", "test1234", "none", "none"]


class ShellConsole(TranscriptConsoleSession):
    """Answers wrapped shell commands, failing setup-devd."""

    def sendline(self, text=""):
        super().sendline(text)
        match = re.search(r"__AIT_ (\w+)_BEGIN__", text)
        if match is None:
            return
        token = match.group(1)
        self.transcript += f"\n__AIT_{token}_BEGIN__\n"
        if "setup-devd" in text:
            self.transcript += " * ERROR: udev-settle failed to start\n"
            self.transcript += f"__AIT_{token}_FAIL__\nlocalhost:~#"
        else:
            self.transcript += "### udevadm settle\nexit=1\n"
            self.transcript += f"__AIT_{token}_OK__\nlocalhost:~#"


def test_failed_setup_devd_saves_udev_diagnostics(tmp_path):
    scenario, config, machine = _setup_alpine_scenario("setup-alpine-udev", tmp_path, setup_udev=True)
    console = ShellConsole("login:\nlocalhost:~#")

    with pytest.raises(RuntimeError, match="udev diagnostics: .*udev-diagnostics.txt"):
        SetupAlpineProvisioner().run(machine, scenario, config, console)

    diagnostics = (machine.phase_path / "udev-diagnostics.txt").read_text()
    assert "### udevadm settle\nexit=1" in diagnostics
    assert "console:udev-diagnostics" in machine.event_log
