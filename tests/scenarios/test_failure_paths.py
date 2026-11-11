import json
from dataclasses import dataclass

import pytest

from alpine_tests.boot import disk_boot, iso_boot
from alpine_tests.boot_media import BootMediaProvider
from alpine_tests.console import TranscriptConsoleSession
from alpine_tests.models import BootPhase, Resources, Scenario, SmokeLoginConfig
from alpine_tests.qemu import FakeQemuBackend, QemuExecutionResult
from alpine_tests.runner import ScenarioFailure, ScenarioRunner
from alpine_tests.storage import boot_media_only


def _login() -> SmokeLoginConfig:
    return SmokeLoginConfig(
        boot_prompt_markers=("boot:", "Press enter to boot the selected OS"),
        console_markers=("login:",),
        login_user="root",
        post_login_markers=("localhost:~#",),
    )


def _scenario(name: str, *boot_sources) -> Scenario:
    return Scenario(
        name=name,
        tier="smoke",
        storage=boot_media_only(),
        phases=tuple(BootPhase(source, _login()) for source in boot_sources),
        resources=Resources(memory_mb=512, vcpus=1, timeout_seconds=30),
    )


def _run(tmp_path, scenario, backend=None):
    iso_path = tmp_path / "alpine-test.iso"
    iso_path.write_bytes(b"test iso\n")
    return ScenarioRunner(
        tmp_path,
        qemu_backend=backend or FakeQemuBackend(),
        boot_media_provider=BootMediaProvider(iso_path=iso_path),
    ).run(scenario)


def _failed_run(tmp_path, scenario, backend=None):
    with pytest.raises(ScenarioFailure) as failure:
        _run(tmp_path, scenario, backend)
    artifact_dir = failure.value.artifact_path
    metadata = json.loads((artifact_dir / "scenario.json").read_text(encoding="utf-8"))
    assert metadata["status"] == "failed"
    return failure.value, artifact_dir, metadata


class _SilentDiskBackend:
    """The ISO shows its login prompts; the disk never prints anything."""

    def start(self, machine, phase, plan):
        if phase.boot_source.kind == "disk":
            return _Execution("no bootable device\n")
        return _Execution("login:\nlocalhost:~#\n")


class _Execution:
    def __init__(self, transcript: str) -> None:
        self.console = TranscriptConsoleSession(transcript)

    def finish(self, shutdown_timeout=None) -> QemuExecutionResult:
        return QemuExecutionResult(backend="test", exit_code=0, stdout=self.console.read(), stderr="")


def test_passing_smoke_login_still_passes(tmp_path):
    artifact_dir = _run(tmp_path, _scenario("passing-smoke", iso_boot()))
    metadata = json.loads((artifact_dir / "scenario.json").read_text(encoding="utf-8"))
    assert metadata["status"] == "passed"
    assert not (artifact_dir / "failure.txt").exists()


def test_failure_qemu_exit_code(tmp_path):
    scenario = _scenario("failing-qemu", iso_boot())
    failure, artifact_dir, _ = _failed_run(tmp_path, scenario, FakeQemuBackend(exit_code=1))
    assert "QEMU exited with status 1" in str(failure)
    assert "qemu:exit-code:1" in (artifact_dir / "serial.log").read_text(encoding="utf-8")


def test_failure_names_the_phase_and_shows_the_console(tmp_path):
    scenario = _scenario("multi-phase-failure", iso_boot(), disk_boot())
    failure, artifact_dir, metadata = _failed_run(tmp_path, scenario, _SilentDiskBackend())

    message = str(failure)
    assert f"{scenario.id} failed in phase 1 (disk-installed)" in message
    assert "none of the console patterns matched: ('login:'," in message
    assert "no bootable device" in message
    assert str(artifact_dir) in message
    assert isinstance(failure.__cause__, TimeoutError)

    assert [phase["status"] for phase in metadata["phases"]] == ["passed", "failed"]
    assert "no bootable device" in (artifact_dir / "failure.txt").read_text(encoding="utf-8")
    assert "no bootable device" in (artifact_dir / "phases/1-disk-installed/failure.txt").read_text(encoding="utf-8")
    assert not (artifact_dir / "phases/0-iso-default/failure.txt").exists()
    events = (artifact_dir / "events.log").read_text(encoding="utf-8")
    assert "timer:phase:0:iso-default:" in events
    assert "timer:phase:1:disk-installed:" in events


def test_multi_phase_stops_on_early_failure(tmp_path):
    """When the first phase fails, later phases must not run."""
    scenario = _scenario("multi-phase-abort", iso_boot(), disk_boot())
    failure, artifact_dir, metadata = _failed_run(tmp_path, scenario, FakeQemuBackend(exit_code=1))

    assert "failed in phase 0 (iso-default)" in str(failure)
    assert len(metadata["phases"]) == 1
    events = (artifact_dir / "events.log").read_text(encoding="utf-8")
    assert "timer:phase:0:iso-default:" in events
    assert "reboot:starting" not in events
    assert "timer:phase:1:disk-installed:" not in events


def test_config_without_a_provisioner_is_rejected(tmp_path):
    @dataclass(frozen=True)
    class UnknownConfig:
        pass

    scenario = Scenario(
        name="unknown-config",
        tier="smoke",
        storage=boot_media_only(),
        phases=(BootPhase(iso_boot(), UnknownConfig()),),
    )
    with pytest.raises(ValueError, match="no provisioner for UnknownConfig"):
        _run(tmp_path, scenario)
