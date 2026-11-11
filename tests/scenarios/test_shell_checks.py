import subprocess
from dataclasses import replace

import pytest

from alpine_tests.boot_media import BootMediaProvider
from alpine_tests.console import TranscriptConsoleSession
from alpine_tests.machine import Machine
from alpine_tests.matrix import (
    integration_boot_smoke_scenarios,
    integration_shell_command_scenarios,
    integration_tiny_cloud_scenarios,
    integration_xen_dom0_scenarios,
)
from alpine_tests.provisioners.interactive import login_to_shell, run_shell_command
from alpine_tests.provisioners.shell_command import ShellCommandProvisioner
from alpine_tests.provisioners.tiny_cloud import TinyCloudProvisioner
from alpine_tests.qemu import FakeQemuBackend
from alpine_tests.runner import ScenarioFailure, ScenarioRunner


class ShellConsole(TranscriptConsoleSession):
    def __init__(self, execute=True, prompt=True):
        super().__init__("login:\nlocalhost:~#\n")
        self.execute = execute
        self.prompt = prompt

    def sendline(self, text=""):
        super().sendline(text)
        self.transcript += text + "\n"
        if self.execute:
            completed = subprocess.run(
                ["sh", "-c", text], capture_output=True, text=True, timeout=2,
            )
            self.transcript += completed.stdout + completed.stderr
        if self.prompt:
            self.transcript += "localhost:~#\n"


def test_command_echo_cannot_satisfy_check():
    console = ShellConsole(execute=False)
    with pytest.raises(TimeoutError):
        run_shell_command(console, "echo SUCCESS", ("SUCCESS",), ("localhost:~#",), 1)


def test_output_is_separate_from_echo_and_previous_commands():
    console = ShellConsole()
    console.transcript += "OLD_SUCCESS\n"
    with pytest.raises(TimeoutError, match="missing shell output marker"):
        run_shell_command(
            console, ": OLD_SUCCESS ECHO_SUCCESS", ("ECHO_SUCCESS",), ("localhost:~#",), 1,
        )
    with pytest.raises(TimeoutError, match="missing shell output marker"):
        run_shell_command(console, "true", ("OLD_SUCCESS",), ("localhost:~#",), 1)


def test_command_checks_exit_status_even_with_expected_output():
    with pytest.raises(RuntimeError, match="shell command failed"):
        run_shell_command(ShellConsole(), "echo SUCCESS; false", ("SUCCESS",), (), 1)


def test_command_requires_all_output_markers():
    with pytest.raises(TimeoutError, match="missing shell output marker: SECOND"):
        run_shell_command(ShellConsole(), "echo FIRST", ("FIRST", "SECOND"), (), 1)


def test_command_waits_for_a_fresh_prompt():
    with pytest.raises(TimeoutError):
        run_shell_command(
            ShellConsole(prompt=False), "echo SUCCESS", ("SUCCESS",), ("localhost:~#",), 1,
        )


def test_command_accepts_real_output_and_completion():
    output = run_shell_command(
        ShellConsole(), "printf 'FIRST\\nSECOND\\n'", ("FIRST", "SECOND"), ("localhost:~#",), 1,
    )
    assert output.strip() == "FIRST\nSECOND"


@pytest.mark.parametrize("kind", ("release", "domu", "tiny-cloud"))
def test_provisioner_rejects_echo_only_console(tmp_path, kind):
    if kind == "release":
        scenario = integration_shell_command_scenarios()[0]
        config = scenario.phases[0].config
        provision = ShellCommandProvisioner().run
    elif kind == "domu":
        scenario = integration_xen_dom0_scenarios()[0]
        installer = scenario.phases[0].config
        check = installer.post_install_shell_checks[-1]
        config = replace(installer.login, shell_checks=(check,))
        provision = login_to_shell
    else:
        scenario = integration_tiny_cloud_scenarios()[0]
        config = scenario.phases[0].config
        # Let login succeed so the test reaches the provisioning checks.
        config = replace(config, login=replace(config.login, post_login_markers=("localhost:~#",)))
        provision = TinyCloudProvisioner().run
    machine = Machine(scenario, tmp_path)
    machine.prepare()
    with pytest.raises(TimeoutError):
        provision(machine, scenario, config, ShellConsole(execute=False))


def test_smoke_scenarios_match_recommended_coverage():
    boot_smoke = integration_boot_smoke_scenarios()
    shell_smoke = integration_shell_command_scenarios()

    assert {scenario.name for scenario in boot_smoke} == {
        "boot-smoke-bios-integration",
        "boot-smoke-uefi-integration",
    }
    assert {scenario.storage.boot_mode for scenario in boot_smoke} == {"bios", "uefi"}
    assert all("smoke" in scenario.run_modes for scenario in boot_smoke)
    assert [scenario.name for scenario in shell_smoke] == ["shell-command-bios-integration"]
    assert all("smoke" in scenario.run_modes for scenario in shell_smoke)


def test_missing_shell_output_fails_the_scenario(tmp_path):
    scenario = integration_shell_command_scenarios()[0]
    iso = tmp_path / "alpine-test.iso"
    iso.touch()
    runner = ScenarioRunner(tmp_path, FakeQemuBackend(), BootMediaProvider(iso))
    with pytest.raises(ScenarioFailure) as failure:
        runner.run(scenario)
    artifact_dir = failure.value.artifact_path
    assert (artifact_dir / "failure.txt").exists()
    assert "console:shell-output-missed" in (artifact_dir / "serial.log").read_text(encoding="utf-8")
