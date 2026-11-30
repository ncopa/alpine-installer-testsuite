import subprocess
import sys
import time
from dataclasses import replace

import pytest

from alpine_tests.console import LiveConsoleSession
from alpine_tests.matrix import integration_scenarios
from alpine_tests.models import Release
from alpine_tests.release import known_failure


def _scenario(name):
    return next(s for s in integration_scenarios("full") if s.name == name)


@pytest.mark.parametrize("name", ["boot-usb-uefi", "diskless-vfat-usb-uefi", "sys-ext4-usb-uefi"])
def test_xen_uefi_with_usb_disk_is_a_known_failure(name):
    scenario = _scenario(name)
    expected = known_failure(replace(scenario, release=Release("xen", "x86_64")))
    assert "Xen EFI" in expected.reason
    assert expected.failure_marker == "firmware exception:"
    assert known_failure(replace(scenario, release=Release("standard", "x86_64"))) is None


def test_xen_uefi_without_usb_is_not_a_known_failure():
    scenario = replace(_scenario("boot-ide-uefi"), release=Release("xen", "x86_64"))
    assert known_failure(scenario) is None


def test_firmware_exception_fails_without_waiting_for_timeout():
    process = subprocess.Popen(
        [sys.executable, "-u", "-c", (
            "import time; print('Booting Xen'); "
            "print('!!!! X64 Exception Type - 0E(#PF - Page-Fault)  CPU Apic ID - 00000000 !!!!'); "
            "print('RIP - 000000001F3A08B9'); time.sleep(60)"
        )],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
    )
    console = LiveConsoleSession(process)
    started = time.monotonic()
    try:
        with pytest.raises(RuntimeError, match=r"firmware exception:\n!!!! X64 Exception Type.*\n.*RIP"):
            console.expect(("login:",), timeout=30)
    finally:
        process.kill()
        console.close()
    assert time.monotonic() - started < 5


class _FailingRunner:
    def __init__(self, message):
        self.message = message

    def run(self, scenario):
        from alpine_tests.runner import ScenarioFailure
        raise ScenarioFailure(self.message, None)


def _run_integration_test(monkeypatch, message):
    from tests.scenarios import test_integration

    monkeypatch.setattr(test_integration.shutil, "which", lambda tool: "/usr/bin/" + tool)
    scenario = replace(_scenario("boot-usb-uefi"), release=Release("xen", "x86_64"))
    test_integration.test_scenario(_FailingRunner(message), scenario)


def test_expected_failure_is_raised_as_known_failure(monkeypatch):
    from alpine_tests.release import KnownFailureError

    with pytest.raises(KnownFailureError):
        _run_integration_test(monkeypatch, "failed in phase 0: firmware exception:\n!!!! X64 Exception Type")


def test_other_failure_of_known_failure_scenario_is_still_reported(monkeypatch):
    with pytest.raises(pytest.fail.Exception):
        _run_integration_test(monkeypatch, "failed in phase 0: none of the console patterns matched")
