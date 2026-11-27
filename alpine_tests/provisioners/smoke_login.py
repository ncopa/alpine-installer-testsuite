from __future__ import annotations

from ..console import ConsoleSession
from ..machine import Machine
from ..models import Scenario, SmokeLoginConfig
from .interactive import ProvisionerResult, login_to_shell


class SmokeLoginProvisioner:
    def run(
        self, machine: Machine, scenario: Scenario, config: SmokeLoginConfig, console: ConsoleSession,
    ) -> ProvisionerResult:
        login_to_shell(machine, scenario, config, console)
        if config.doas_poweroff:
            if config.password is None:
                raise ValueError("authenticated poweroff requires the login password")
            offset = len(console.read())
            console.sendline("doas poweroff")
            console.expect_after(("password:",), offset, timeout=scenario.resources.timeout_seconds)
            console.sendline(config.password)
            machine.record_event("console:doas-poweroff")
        return ProvisionerResult(shutdown_requested=config.doas_poweroff)
