from __future__ import annotations

import shutil
import time
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory

from .boot_media import BootMediaProvider, required_media_tools
from .machine import Machine
from .models import BootPhase, ProvisionerConfig, Scenario
from .provisioners import PROVISIONERS, Provisioner
from .qemu import QemuBackend, build_qemu_launch_plan, qemu_program


_ENOSPC_MARKER = "No space left on device"
_CONSOLE_TAIL_CHARS = 4000


class ScenarioFailure(Exception):
    """A scenario did not pass. The message says which boot phase failed and why."""

    def __init__(self, message: str, artifact_path: Path) -> None:
        super().__init__(message)
        self.artifact_path = artifact_path


def required_host_tools(scenario: Scenario) -> tuple[str, ...]:
    """Host programs the runner starts for this scenario."""
    return (qemu_program(scenario.release.arch), *required_media_tools(scenario))


class ScenarioRunner:
    def __init__(
        self,
        artifacts_root: Path,
        qemu_backend: QemuBackend,
        boot_media_provider: BootMediaProvider | None = None,
        remove_runtime_on_pass: bool = False,
    ):
        self.artifacts_root = Path(artifacts_root)
        self.remove_runtime_on_pass = remove_runtime_on_pass
        self.qemu_backend = qemu_backend
        self.boot_media_provider = boot_media_provider or BootMediaProvider()
        self.provisioners = dict(PROVISIONERS)

    def provisioner_for(self, config: ProvisionerConfig) -> Provisioner:
        try:
            return self.provisioners[type(config)]
        except KeyError as exc:
            raise ValueError(f"no provisioner for {type(config).__name__}") from exc

    def run(self, scenario: Scenario) -> Path:
        """Boot every phase in order and return the artifact directory.

        Raises ScenarioFailure when a phase fails; later phases do not run.
        Artifacts are written in both cases.
        """
        machine = Machine(scenario, self.artifacts_root)
        machine.prepare()
        try:
            for index, phase in enumerate(scenario.phases):
                self._run_phase(machine, scenario, index, phase)
        except Exception as exc:
            try:
                failure = f"{type(exc).__name__}: {exc}\n"
                machine.write_artifact("failure.txt", failure)
                machine.write_phase_artifact("failure.txt", failure)
                machine.finalize(status="failed")
            except OSError as artifact_error:
                exc.add_note(f"could not save failure artifacts: {artifact_error}")
            raise
        artifact_path = machine.finalize(status="passed")
        if self.remove_runtime_on_pass:
            # Disk images of passed scenarios are large and not needed for debugging.
            shutil.rmtree(machine.runtime_path, ignore_errors=True)
        return artifact_path

    def _run_phase(self, machine: Machine, scenario: Scenario, index: int, phase: BootPhase) -> None:
        started_at = time.monotonic()
        if index > 0:
            machine.record_event("reboot:starting")
        machine.begin_phase(index, phase)
        machine.record_event(f"boot-source:{phase.boot_source.name}")
        try:
            machine.set_boot_media(self.boot_media_provider.resolve(machine, scenario, phase))
            # UNIX socket paths are length-limited. Pytest artifact paths can be much longer.
            socket_dir = (
                TemporaryDirectory(prefix="ait-", dir="/tmp")
                if machine.boot_media.ssh_access else nullcontext(None)
            )
            with socket_dir as directory:
                machine.ssh_socket = Path(directory) / "ssh.sock" if directory else None
                self._boot_cycle(machine, scenario, phase)
        except (RuntimeError, TimeoutError) as exc:
            raise ScenarioFailure(
                f"{scenario.id} failed in phase {index} ({phase.boot_source.name}): {exc}\n"
                f"artifacts: {machine.artifact_path}",
                machine.artifact_path,
            ) from exc
        finally:
            elapsed = time.monotonic() - started_at
            machine.record_event(f"timer:phase:{index}:{phase.boot_source.name}:{elapsed:.3f}s")
        machine.end_phase("passed")

    def _boot_cycle(self, machine: Machine, scenario: Scenario, phase: BootPhase) -> None:
        started_at = time.monotonic()
        launch_plan = build_qemu_launch_plan(scenario, phase, machine.boot_media, ssh_socket=machine.ssh_socket)
        machine.set_launch_plan(launch_plan)

        provisioner = self.provisioner_for(phase.config)
        execution = self.qemu_backend.start(machine, phase, launch_plan)
        shutdown_requested = False
        try:
            shutdown_requested = provisioner.run(
                machine, scenario, phase.config, execution.console,
            ).shutdown_requested
        finally:
            # Teardown also runs if provisioning raises.
            result = execution.finish(
                shutdown_timeout=scenario.resources.timeout_seconds if shutdown_requested else None,
            )
            machine.write_phase_artifact("qemu.stdout", result.stdout)
            machine.write_phase_artifact("qemu.stderr", result.stderr)
            machine.append_artifact("qemu.stdout", result.stdout)
            machine.append_artifact("qemu.stderr", result.stderr)
            machine.record_event(f"qemu:exit-code:{result.exit_code}")
            elapsed = time.monotonic() - started_at
            machine.record_event(f"timer:boot-cycle:{phase.boot_source.name}:{elapsed:.3f}s")

        console_tail = "last console output:\n" + (result.stdout[-_CONSOLE_TAIL_CHARS:] or "<empty>")
        if result.timed_out:
            machine.record_event("qemu:timed-out")
            raise TimeoutError(
                f"guest did not shut down within {scenario.resources.timeout_seconds}s\n{console_tail}"
            )
        if _ENOSPC_MARKER in result.stdout or _ENOSPC_MARKER in result.stderr:
            machine.record_event("qemu:no-space-left")
            raise RuntimeError(f"{_ENOSPC_MARKER}\n{console_tail}")
        if result.exit_code != 0:
            raise RuntimeError(f"QEMU exited with status {result.exit_code}\n{console_tail}")
        machine.record_event("qemu:shutdown-complete" if shutdown_requested else "qemu:stopped")
