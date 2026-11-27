from __future__ import annotations

import json
import shlex
import time
from dataclasses import asdict
from pathlib import Path

from .boot_media import ResolvedBootMedia
from .models import BootPhase, Scenario
from .qemu import QemuLaunchPlan, qemu_plan_metadata


class Machine:
    def __init__(self, scenario: Scenario, artifacts_root: Path):
        self.scenario = scenario
        self.artifacts_root = Path(artifacts_root)
        self.artifact_path = scenario.artifact_path(self.artifacts_root)
        self.runtime_path = self.artifact_path / "runtime"
        self.phase_path = self.artifact_path
        self.phases: list[dict[str, object]] = []
        self._phase_event_start = 0
        self.event_log: list[str] = []
        self.started_at = time.monotonic()
        self.boot_media: ResolvedBootMedia | None = None
        self.ssh_socket: Path | None = None
        self.launch_plan: QemuLaunchPlan | None = None

    def prepare(self) -> None:
        self.artifact_path.mkdir(parents=True, exist_ok=False)
        self.runtime_path.mkdir()
        self.record_event(f"machine:prepared:{self.scenario.id}")

    def begin_phase(self, index: int, phase: BootPhase) -> None:
        self.phase_path = self.artifact_path / "phases" / f"{index}-{phase.boot_source.name}"
        self.phase_path.mkdir(parents=True, exist_ok=True)
        self.boot_media = None
        self.launch_plan = None
        self._phase_event_start = len(self.event_log)
        self.phases.append({
            "index": index,
            "path": str(self.phase_path.relative_to(self.artifact_path)),
            "boot_source": asdict(phase.boot_source),
            "config_type": type(phase.config).__name__,
            "config": asdict(phase.config),
            "status": "running",
        })

    def end_phase(self, status: str) -> None:
        phase = self.phases[-1]
        phase["status"] = status
        phase["events"] = self.event_log[self._phase_event_start:]
        self.write_phase_artifact("phase.json", json.dumps(phase, indent=2, sort_keys=True) + "\n")

    def write_phase_artifact(self, name: str, content: str) -> None:
        (self.phase_path / name).write_text(content, encoding="utf-8")

    def set_launch_plan(self, launch_plan: QemuLaunchPlan) -> None:
        self.launch_plan = launch_plan
        command = shlex.join(launch_plan.command()) + "\n"
        self.write_phase_artifact("qemu-command.txt", command)
        if self.phase_path != self.artifact_path:
            self.append_artifact("qemu-command.txt", command)
        if self.phases:
            self.phases[-1]["qemu"] = qemu_plan_metadata(launch_plan)
        self.record_event(f"qemu:planned:{launch_plan.program}")

    def set_boot_media(self, boot_media: ResolvedBootMedia) -> None:
        self.boot_media = boot_media
        if self.phases:
            self.phases[-1]["boot_media"] = boot_media.metadata()
        self.record_event("boot-media:resolved")

    def record_event(self, event: str) -> None:
        self.event_log.append(event)
        elapsed = time.monotonic() - self.started_at
        line = f"{elapsed:.3f} {event}\n"
        self.append_artifact("events.log", line)
        if self.phase_path != self.artifact_path:
            with (self.phase_path / "events.log").open("a", encoding="utf-8") as handle:
                handle.write(line)

    def append_artifact(self, name: str, content: str) -> None:
        with (self.artifact_path / name).open("a", encoding="utf-8") as handle:
            handle.write(content)

    def write_artifact(self, name: str, content: str) -> None:
        (self.artifact_path / name).write_text(content, encoding="utf-8")

    def finalize(self, status: str) -> Path:
        if self.phases and self.phases[-1]["status"] == "running":
            self.end_phase(status)
        metadata = {
            "scenario": asdict(self.scenario),
            "status": status,
            "events": self.event_log,
            "phases": self.phases,
        }
        if self.boot_media is not None:
            metadata["boot_media"] = self.boot_media.metadata()
        if self.launch_plan is not None:
            metadata["qemu"] = qemu_plan_metadata(self.launch_plan)

        self.write_artifact(
            "scenario.json",
            json.dumps(metadata, indent=2, sort_keys=True) + "\n",
        )
        self.write_artifact(
            "serial.log",
            "\n".join(self.event_log) + "\n",
        )
        return self.artifact_path
