from __future__ import annotations

import subprocess
import time

from ..console import ConsoleSession
from ..machine import Machine
from ..models import Scenario, TinyCloudConfig
from .interactive import ProvisionerResult, login_to_shell, run_shell_command


class TinyCloudProvisioner:
    def run(
        self, machine: Machine, scenario: Scenario, config: TinyCloudConfig, console: ConsoleSession,
    ) -> ProvisionerResult:
        tiny = config
        login_to_shell(machine, scenario, tiny.login, console)

        if tiny.hostname:
            machine.record_event("console:sendline:hostname")
            run_shell_command(
                console, "hostname", (tiny.hostname,), tiny.login.post_login_markers,
                scenario.resources.timeout_seconds,
            )
            machine.record_event(f"console:tiny-cloud-hostname-matched:{tiny.hostname}")

        if tiny.marker:
            command = f"test -f /root/{tiny.marker} && echo {tiny.marker}"
            machine.record_event(f"console:sendline:{command}")
            run_shell_command(
                console, command, (tiny.marker,), tiny.login.post_login_markers,
                scenario.resources.timeout_seconds,
            )
            machine.record_event(f"console:tiny-cloud-marker-matched:{tiny.marker}")

        if tiny.ssh_username is not None and tiny.ssh_command is not None and machine.boot_media is not None:
            ssh_access = machine.boot_media.ssh_access
            if ssh_access is None or machine.ssh_socket is None:
                raise RuntimeError("tiny-cloud SSH verification requires ssh access metadata")

            known_hosts = machine.runtime_path / "ssh-known-hosts"
            command = [
                "ssh",
                "-i",
                str(ssh_access.private_key_path),
                "-o",
                "StrictHostKeyChecking=no",
                "-o",
                f"UserKnownHostsFile={known_hosts}",
                "-o",
                "BatchMode=yes",
                "-o",
                f"ProxyCommand=socat STDIO UNIX-CONNECT:{machine.ssh_socket}",
                f"{ssh_access.username}@localhost",
                tiny.ssh_command,
            ]
            machine.record_event(f"ssh:command:{tiny.ssh_command}")
            stdout = _run_ssh_with_retry(command, scenario.resources.timeout_seconds)
            machine.write_artifact("ssh.stdout", stdout)
            if tiny.ssh_output_markers:
                for marker in tiny.ssh_output_markers:
                    if marker not in stdout:
                        machine.record_event("ssh:output-missed")
                        raise TimeoutError(f"missing ssh output marker: {marker}")
                    machine.record_event(f"ssh:output-matched:{marker}")

        return ProvisionerResult()


def _run_ssh_with_retry(command: list[str], timeout_seconds: float) -> str:
    deadline = time.monotonic() + timeout_seconds
    last_error = ""
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"ssh command did not succeed before timeout: {last_error}")
        try:
            completed = subprocess.run(
                command, capture_output=True, text=True, check=False, timeout=remaining,
            )
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError("ssh command did not complete before timeout") from exc
        if completed.returncode == 0:
            return completed.stdout
        last_error = completed.stderr or completed.stdout
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(1, remaining))
