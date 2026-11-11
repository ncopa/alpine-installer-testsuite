import json
import subprocess
import sys
from dataclasses import replace

import pytest

from alpine_tests.boot import disk_boot, iso_boot
from alpine_tests.boot_media import BootMediaProvider
from alpine_tests.console import TranscriptConsoleSession
from alpine_tests.matrix import boot_smoke_scenarios
from alpine_tests.models import BootPhase, SmokeLoginConfig
from alpine_tests.provisioners.interactive import ProvisionerResult
from alpine_tests.qemu import QemuExecutionResult, SubprocessQemuExecution
from alpine_tests.runner import ScenarioFailure, ScenarioRunner


def _execution(tmp_path, code):
    process = subprocess.Popen(
        [sys.executable, "-c", code],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    return SubprocessQemuExecution(process, tmp_path / "console.raw.log")


def test_finish_waits_for_shutdown_and_drains_output(tmp_path):
    execution = _execution(
        tmp_path,
        "import time; time.sleep(0.1); print('x' * 131072); print('shutdown complete')",
    )
    result = execution.finish(shutdown_timeout=5)
    assert result.exit_code == 0
    assert not result.timed_out
    assert result.stdout == "x" * 131072 + "\nshutdown complete\n"


def test_shutdown_timeout_terminates_guest_and_reports_failure(tmp_path):
    execution = _execution(tmp_path, "import time; print('running', flush=True); time.sleep(60)")
    execution.console.expect(("running",), timeout=5)
    result = execution.finish(shutdown_timeout=0.05)
    assert result.exit_code == 124
    assert result.timed_out
    assert execution.process.poll() is not None


def test_smoke_teardown_does_not_wait_for_guest_shutdown(tmp_path):
    execution = _execution(tmp_path, "import time; print('ready', flush=True); time.sleep(60)")
    execution.console.expect(("ready",), timeout=5)
    result = execution.finish()
    assert not result.timed_out
    assert execution.process.poll() is not None


def test_guest_exit_failure_is_preserved(tmp_path):
    execution = _execution(tmp_path, "raise SystemExit(2)")
    result = execution.finish(shutdown_timeout=5)
    assert result.exit_code == 2
    assert not result.timed_out


def test_runner_aborts_reboot_on_shutdown_timeout(tmp_path):
    timeouts = []

    class Execution:
        console = TranscriptConsoleSession("")

        def finish(self, shutdown_timeout=None):
            timeouts.append(shutdown_timeout)
            # Timeout must fail even if a backend returns a zero exit code.
            return QemuExecutionResult("test", 0, "", "", timed_out=True)

    class Backend:
        def start(self, machine, phase, plan):
            return Execution()

    class Installer:
        def run(self, machine, scenario, config, console):
            return ProvisionerResult(shutdown_requested=True)

    iso = tmp_path / "test.iso"
    iso.write_bytes(b"test")
    runner = ScenarioRunner(tmp_path, Backend(), BootMediaProvider(iso))
    runner.provisioners[SmokeLoginConfig] = Installer()
    scenario = boot_smoke_scenarios()[0]
    login = scenario.phases[0].config
    scenario = replace(scenario, phases=(BootPhase(iso_boot(), login), BootPhase(disk_boot(), login)))
    with pytest.raises(ScenarioFailure, match="did not shut down") as failure:
        runner.run(scenario)
    metadata = json.loads((failure.value.artifact_path / "scenario.json").read_text())
    assert metadata["status"] == "failed"
    assert timeouts == [scenario.resources.timeout_seconds]
    assert "reboot:starting" not in metadata["events"]
    assert "qemu:shutdown-complete" not in metadata["events"]
