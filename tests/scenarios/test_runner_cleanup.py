import json
import subprocess
import sys

import pytest

from alpine_tests.boot_media import BootMediaProvider
from alpine_tests.machine import Machine
from alpine_tests.matrix import boot_smoke_scenarios
from alpine_tests.models import SmokeLoginConfig
from alpine_tests.qemu import QemuExecutionResult, SubprocessQemuExecution
from alpine_tests.runner import ScenarioFailure, ScenarioRunner


@pytest.mark.parametrize("error", (BrokenPipeError, ValueError, OSError))
def test_unexpected_provisioner_error_stops_guest_and_saves_failure(tmp_path, error):
    class Backend:
        def start(self, machine, phase, plan):
            process = subprocess.Popen(
                [sys.executable, "-c", "import time; print('ready', flush=True); time.sleep(60)"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            )
            self.execution = SubprocessQemuExecution(process, machine.artifact_path / "console.raw.log")
            return self.execution

    class Provisioner:
        def run(self, machine, scenario, config, console):
            console.expect(("ready",), timeout=5)
            raise error("provisioning failed")

    iso = tmp_path / "test.iso"
    iso.touch()
    backend = Backend()
    runner = ScenarioRunner(tmp_path, backend, BootMediaProvider(iso))
    runner.provisioners[SmokeLoginConfig] = Provisioner()
    scenario = boot_smoke_scenarios()[0]
    with pytest.raises(error, match="provisioning failed"):
        runner.run(scenario)
    assert backend.execution.process.poll() is not None
    metadata = json.loads((scenario.artifact_path(tmp_path) / "scenario.json").read_text())
    assert metadata["status"] == "failed"
    phase = scenario.artifact_path(tmp_path) / metadata["phases"][0]["path"]
    assert "ready" in (phase / "qemu.stdout").read_text()
    assert error.__name__ in (scenario.artifact_path(tmp_path) / "failure.txt").read_text()


def test_failure_artifact_error_still_finishes_execution(tmp_path, monkeypatch):
    finished = []

    class Execution:
        console = None

        def finish(self, shutdown_timeout=None):
            finished.append(True)
            return QemuExecutionResult("test", 0, "", "")

    class Backend:
        def start(self, machine, phase, plan):
            return Execution()

    class Provisioner:
        def run(self, machine, scenario, config, console):
            raise TimeoutError("missing prompt")

    original_write = Machine.write_artifact

    def write(machine, name, content):
        if name == "failure.txt":
            raise OSError("artifact write failed")
        original_write(machine, name, content)

    monkeypatch.setattr(Machine, "write_artifact", write)
    iso = tmp_path / "test.iso"
    iso.touch()
    runner = ScenarioRunner(tmp_path, Backend(), BootMediaProvider(iso))
    runner.provisioners[SmokeLoginConfig] = Provisioner()
    with pytest.raises(ScenarioFailure, match="missing prompt") as failure:
        runner.run(boot_smoke_scenarios()[0])
    assert "artifact write failed" in failure.value.__notes__[0]
    assert finished == [True]
