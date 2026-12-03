from __future__ import annotations

from dataclasses import dataclass
from textwrap import dedent
from uuid import uuid4

from ..console import ConsoleSession
from ..machine import Machine
from ..models import Scenario, SmokeLoginConfig


@dataclass(frozen=True)
class ProvisionerResult:
    # The guest was asked to power off, so the runner waits for QEMU to exit.
    shutdown_requested: bool = False


def run_shell_command(
    console: ConsoleSession,
    command: str,
    output_markers: tuple[str, ...],
    prompt_markers: tuple[str, ...],
    timeout: int,
) -> str:
    # Split each delimiter so terminal echo cannot imitate command output.
    token = uuid4().hex
    begin = f"__AIT_{token}_BEGIN__"
    success = f"__AIT_{token}_OK__"
    failure = f"__AIT_{token}_FAIL__"
    offset = len(console.read())
    console.sendline(
        f"printf '\\n%s%s\\n' __AIT_ {token}_BEGIN__; "
        f"( {command} ); status=$?; "
        f'if [ "$status" -eq 0 ]; then '
        f"printf '\\n%s%s\\n' __AIT_ {token}_OK__; "
        f"else printf '\\n%s%s\\n' __AIT_ {token}_FAIL__; fi"
    )
    start = console.expect_after((begin,), from_offset=offset, timeout=timeout)
    output_start = start.offset + len(start.pattern)
    end = console.expect_after((success, failure), from_offset=output_start, timeout=timeout)
    output = console.read()[output_start:end.offset]
    if end.pattern == failure:
        raise RuntimeError(f"shell command failed: {command}\n{output}")
    for marker in output_markers:
        if marker not in output:
            raise TimeoutError(f"missing shell output marker: {marker}\n{output}")
    if prompt_markers:
        console.expect_after(
            prompt_markers, from_offset=end.offset + len(end.pattern), timeout=timeout,
        )
    return output


def load_alpine_conf(
    machine: Machine, scenario: Scenario, login: SmokeLoginConfig, console: ConsoleSession,
) -> None:
    if machine.boot_media is None or machine.boot_media.alpine_conf_iso is None:
        return
    machine.record_event("console:alpine-conf-loading")
    command = dedent("""\
        mkdir -p /media/ALPINECONF &&
        mount -o ro LABEL=ALPINECONF /media/ALPINECONF &&
        for source in /media/ALPINECONF/*; do
            case "${source##*/}" in
                bin|sbin)
                    for tool in "$source"/*; do
                        target=$(command -v "${tool##*/}") || target="/${source##*/}/${tool##*/}"
                        mkdir -p "${target%/*}" && cp -a "$tool" "$target" || exit 1
                    done ;;
                *)
                    if [ -d "$source" ]; then
                        mkdir -p "/${source##*/}" &&
                        cp -a "$source"/. "/${source##*/}/" || exit 1
                    else
                        cp -a "$source" / || exit 1
                    fi ;;
            esac
        done && umount /media/ALPINECONF
        """).strip()
    run_shell_command(
        console, command, (), login.post_login_markers,
        scenario.resources.timeout_seconds,
    )
    machine.record_event("console:alpine-conf-loaded")


GRUB_MENU_MARKER = "Press enter to boot the selected OS"


def _boot_grub_with_options(console: ConsoleSession, options: str, timeout: int) -> None:
    """Add options to the selected GRUB entry's kernel command line and boot it."""
    offset = len(console.read())
    console.send("e")
    console.expect_after(("/boot/initramfs",), from_offset=offset, timeout=timeout)
    # The linux line follows setparams and a blank line. Ctrl-n moves down,
    # Ctrl-e goes to the end of the line and Ctrl-x boots.
    console.send(f"\x0e\x0e\x05 {options}\x18")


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
        if login.grub_kernel_options and match.pattern == GRUB_MENU_MARKER:
            _boot_grub_with_options(console, login.grub_kernel_options, scenario.resources.timeout_seconds)
            machine.record_event(f"console:grub-kernel-options:{login.grub_kernel_options}")
        else:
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

    for check in login.shell_checks:
        machine.record_event(f"console:sendline:check-{check.name}")
        run_shell_command(
            console, check.command, check.output_markers,
            login.post_login_markers or login.console_markers,
            scenario.resources.timeout_seconds,
        )
        for marker in check.output_markers:
            machine.record_event(f"console:check-matched:{check.name}:{marker}")
