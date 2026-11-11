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
        return ProvisionerResult()
