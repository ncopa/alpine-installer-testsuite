from __future__ import annotations

from ..console import ConsoleSession
from ..machine import Machine
from ..models import Scenario, ShellCommandConfig
from .interactive import ProvisionerResult, login_to_shell, run_shell_command


class ShellCommandProvisioner:
    def run(
        self, machine: Machine, scenario: Scenario, config: ShellCommandConfig, console: ConsoleSession,
    ) -> ProvisionerResult:
        login_to_shell(machine, scenario, config.login, console)

        machine.record_event(f"console:sendline:{config.shell_command}")
        try:
            run_shell_command(
                console, config.shell_command, config.shell_output_markers,
                config.login.post_login_markers, scenario.resources.timeout_seconds,
            )
        except TimeoutError:
            machine.record_event("console:shell-output-missed")
            raise
        for marker in config.shell_output_markers:
            machine.record_event(f"console:shell-output-matched:{marker}")
        if config.login.post_login_markers:
            machine.record_event(f"console:post-command-prompt-matched:{config.login.post_login_markers[0]}")

        return ProvisionerResult()
