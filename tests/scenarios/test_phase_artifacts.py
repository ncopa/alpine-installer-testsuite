import json
from dataclasses import replace

from alpine_tests.boot import disk_boot, iso_boot
from alpine_tests.boot_media import BootMediaProvider
from alpine_tests.console import TranscriptConsoleSession
from alpine_tests.matrix import boot_smoke_scenarios
from alpine_tests.models import BootPhase
from alpine_tests.qemu import QemuExecutionResult
from alpine_tests.runner import ScenarioRunner


def test_reboot_retains_each_phases_commands_output_and_metadata(tmp_path):
    class Execution:
        def __init__(self, name):
            self.console = TranscriptConsoleSession("login:\nlocalhost:~#")
            self.name = name

        def finish(self, shutdown_timeout=None):
            return QemuExecutionResult("test", 0, self.name + " stdout\n", self.name + " stderr\n")

    class Backend:
        def start(self, machine, phase, plan):
            return Execution(phase.boot_source.kind)

    scenario = boot_smoke_scenarios()[0]
    login = scenario.phases[0].config
    scenario = replace(scenario, phases=(BootPhase(iso_boot(), login), BootPhase(disk_boot(), login)))
    iso = tmp_path / "test.iso"
    iso.touch()
    artifacts = ScenarioRunner(tmp_path, Backend(), BootMediaProvider(iso)).run(scenario)
    metadata = json.loads((artifacts / "scenario.json").read_text())
    assert metadata["status"] == "passed"
    assert len(metadata["phases"]) == 2
    for phase in metadata["phases"]:
        kind = phase["boot_source"]["kind"]
        directory = artifacts / phase["path"]
        assert (directory / "qemu.stdout").read_text() == kind + " stdout\n"
        assert (directory / "qemu.stderr").read_text() == kind + " stderr\n"
        assert json.loads((directory / "phase.json").read_text()) == phase
        command = (directory / "qemu-command.txt").read_text()
        assert ("-cdrom" in command) == (kind == "iso")
        assert (phase["boot_media"]["iso_image"] is not None) == (kind == "iso")
        assert phase["status"] == "passed"
    assert (artifacts / "qemu.stdout").read_text() == "iso stdout\ndisk stdout\n"
    assert len((artifacts / "qemu-command.txt").read_text().splitlines()) == 2


def test_passed_scenario_removes_runtime_files_but_keeps_artifacts(tmp_path):
    class Execution:
        console = TranscriptConsoleSession("login:\nlocalhost:~#")

        def finish(self, shutdown_timeout=None):
            return QemuExecutionResult("test", 0, "", "")

    class Backend:
        def start(self, machine, phase, plan):
            (machine.runtime_path / "disk.img").write_bytes(b"\0")
            return Execution()

    scenario = boot_smoke_scenarios()[0]
    iso = tmp_path / "test.iso"
    iso.touch()
    runner = ScenarioRunner(tmp_path, Backend(), BootMediaProvider(iso), remove_runtime_on_pass=True)
    artifacts = runner.run(scenario)
    assert not (artifacts / "runtime").exists()
    assert json.loads((artifacts / "scenario.json").read_text())["status"] == "passed"
