from __future__ import annotations

from dataclasses import dataclass

from ..console import ConsoleSession
from ..machine import Machine
from ..models import Scenario, SmokeLoginConfig


@dataclass(frozen=True)
class ProvisionerResult:
    # The guest was asked to power off, so the runner waits for QEMU to exit.
    shutdown_requested: bool = False


def login_to_shell(
    machine: Machine, scenario: Scenario, login: SmokeLoginConfig, console: ConsoleSession,
) -> None:
    if not login.console_markers:
        raise ValueError("login requires console markers")

    if login.boot_passphrase is not None:
        passphrase_markers = ("Enter passphrase for",)
        try:
            match = console.expect(passphrase_markers, timeout=scenario.resources.timeout_seconds)
        except TimeoutError:
            machine.record_event("console:boot-passphrase-prompt-missed")
            raise
        machine.record_event("console:boot-passphrase-prompt-matched")
        console.sendline(login.boot_passphrase)
        machine.record_event("console:sendline:<boot-passphrase>")

    first_markers = login.console_markers + login.boot_prompt_markers
    try:
        match = console.expect(first_markers, timeout=scenario.resources.timeout_seconds)
    except TimeoutError:
        machine.record_event("console:marker-missed")
        raise
    machine.record_event(f"console:marker-matched:{match.pattern}")

    if match.pattern in login.boot_prompt_markers:
        console.sendline()
        machine.record_event("console:sendline:<enter>")
        match = console.expect(
            login.console_markers,
            timeout=scenario.resources.timeout_seconds,
        )
        machine.record_event(f"console:marker-matched:{match.pattern}")

    if login.login_user is not None:
        console.sendline(login.login_user)
        machine.record_event(f"console:sendline:{login.login_user}")

    if login.post_login_markers:
        markers = login.post_login_markers
        if login.password is not None:
            markers = ("Password:",) + markers
        try:
            login_match = console.expect(
                markers,
                timeout=scenario.resources.timeout_seconds,
            )
        except TimeoutError:
            machine.record_event("console:post-login-missed")
            raise

        if login.password is not None and login_match.pattern == "Password:":
            machine.record_event("console:password-prompt-matched")
            console.sendline(login.password)
            machine.record_event("console:sendline:<password>")
            login_match = console.expect(
                login.post_login_markers,
                timeout=scenario.resources.timeout_seconds,
            )

        machine.record_event(f"console:post-login-matched:{login_match.pattern}")
