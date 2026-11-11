from __future__ import annotations

from typing import Protocol

from ..console import ConsoleSession
from ..machine import Machine
from ..models import (
    ProvisionerConfig,
    Scenario,
    SetupAlpineConfig,
    SetupBootableConfig,
    ShellCommandConfig,
    SmokeLoginConfig,
    TinyCloudConfig,
)
from .interactive import ProvisionerResult
from .setup_alpine import SetupAlpineProvisioner
from .setup_bootable import SetupBootableProvisioner
from .shell_command import ShellCommandProvisioner
from .smoke_login import SmokeLoginProvisioner
from .tiny_cloud import TinyCloudProvisioner


class Provisioner(Protocol):
    """Drives one booted guest. Raises when the guest does not behave as expected."""

    def run(
        self, machine: Machine, scenario: Scenario, config: ProvisionerConfig, console: ConsoleSession,
    ) -> ProvisionerResult:
        ...


# The configuration type of a boot phase selects its provisioner.
PROVISIONERS: dict[type, Provisioner] = {
    SmokeLoginConfig: SmokeLoginProvisioner(),
    ShellCommandConfig: ShellCommandProvisioner(),
    SetupAlpineConfig: SetupAlpineProvisioner(),
    SetupBootableConfig: SetupBootableProvisioner(),
    TinyCloudConfig: TinyCloudProvisioner(),
}
