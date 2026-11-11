from dataclasses import replace

import pytest

from alpine_tests.boot import iso_boot
from alpine_tests.console import TranscriptConsoleSession
from alpine_tests.machine import Machine
from alpine_tests.models import BootPhase, Scenario, SetupAlpineConfig, SmokeLoginConfig
from alpine_tests.provisioners.setup_alpine import SetupAlpineProvisioner
from alpine_tests.storage import boot_media_only


@pytest.fixture
def encrypted(tmp_path, monkeypatch):
    config = SetupAlpineConfig(
        login=SmokeLoginConfig(console_markers=("login:",)),
        password="test1234",
        disk_mode="cryptsys",
        encryption_password="test1234",
    )
    scenario = Scenario(
        name="cryptsys", tier="install", storage=boot_media_only(),
        phases=(BootPhase(iso_boot(), config),),
    )
    machine = Machine(scenario, tmp_path)
    machine.prepare()
    monkeypatch.setattr(SetupAlpineProvisioner, "cryptsetup_passphrase_delay_seconds", 0)
    return scenario, config, machine


@pytest.mark.parametrize("tail, unlock", (
    ("Enter password again to unlock disk for installation.\nEnter passphrase for disk:", True),
    ("Enter passphrase for disk:", True),
    ("alpine:~#", False),
))
def test_encryption_reopen_message_is_optional(encrypted, tail, unlock):
    scenario, config, machine = encrypted
    # The earlier shell prompt must not satisfy installation completion.
    console = TranscriptConsoleSession("localhost:~#\nEnter passphrase for disk:\nVerify passphrase:\n" + tail)
    SetupAlpineProvisioner()._run_cryptsetup(machine, console, scenario, config)
    assert console.sent_lines == ["test1234"] * (3 if unlock else 2)
    assert ("console:cryptsetup-unlock-prompt" in machine.event_log) == unlock


def test_reopen_message_requires_an_unlock_prompt(encrypted):
    scenario, config, machine = encrypted
    console = TranscriptConsoleSession(
        "Enter passphrase for disk:\nVerify passphrase:\n"
        "Enter password again to unlock disk for installation.\n"
    )
    with pytest.raises(TimeoutError):
        SetupAlpineProvisioner()._run_cryptsetup(machine, console, scenario, config)


def test_encryption_confirmation_retry_uses_fresh_prompts(encrypted):
    scenario, config, machine = encrypted
    config = replace(config, retry_encryption_confirmation=True)
    console = TranscriptConsoleSession(
        "Enter passphrase for disk:\nVerify passphrase:\nPassphrases do not match.\n"
        "Enter passphrase for disk:\nVerify passphrase:\n"
        "Enter password again to unlock disk for installation.\nEnter passphrase for disk:\n"
    )
    SetupAlpineProvisioner()._run_cryptsetup(machine, console, scenario, config)
    assert console.sent_lines == ["test1234", "WRONGPASSWORD", "test1234", "test1234", "test1234"]
    assert "console:cryptsetup-confirmation-retried" in machine.event_log
