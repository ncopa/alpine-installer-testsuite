import json

import pytest

from alpine_tests.matrix import boot_smoke_scenarios


def test_repeat_run_preserves_previous_artifacts(run_scenario):
    scenario = boot_smoke_scenarios()[0]
    artifacts = run_scenario.run(scenario)
    events = (artifacts / "events.log").read_bytes()
    with pytest.raises(FileExistsError):
        run_scenario.run(scenario)
    assert (artifacts / "events.log").read_bytes() == events


@pytest.mark.parametrize("scenario", boot_smoke_scenarios(), ids=str)
def test_boot_smoke(run_scenario, scenario):
    artifact_dir = run_scenario.run(scenario)

    metadata = json.loads((artifact_dir / "scenario.json").read_text(encoding="utf-8"))
    qemu_command = (artifact_dir / "qemu-command.txt").read_text(encoding="utf-8")
    qemu_stdout = (artifact_dir / "qemu.stdout").read_text(encoding="utf-8")
    qemu_stderr = (artifact_dir / "qemu.stderr").read_text(encoding="utf-8")
    serial_log = (artifact_dir / "serial.log").read_text(encoding="utf-8")
    events_log = (artifact_dir / "events.log").read_text(encoding="utf-8")

    assert metadata["status"] == "passed"
    assert metadata["scenario"]["tier"] == "smoke"
    assert metadata["phases"][0]["boot_source"]["kind"] == "iso"
    assert metadata["boot_media"]["iso_image"]["path"].endswith(".iso")
    assert metadata["qemu"]["program"].startswith("qemu-system-")
    assert metadata["qemu"]["accelerator"] in {"kvm", "hvf", "tcg"}
    assert f"machine:prepared:{scenario.id}" in serial_log
    assert "boot-media:resolved" in serial_log
    assert f"qemu:planned:{metadata['qemu']['program']}" in serial_log
    assert "qemu:backend:fake" in serial_log
    assert "qemu:exit-code:0" in serial_log
    assert "console:post-login-matched:localhost:~#" in serial_log
    assert f"boot-source:{scenario.phases[0].boot_source.name}" in serial_log
    assert metadata["qemu"]["program"] in qemu_command
    assert metadata["boot_media"]["iso_image"]["path"] in qemu_command
    assert qemu_stdout.startswith("simulated qemu stdout\n")
    assert qemu_stderr == ""
    assert f"machine:prepared:{scenario.id}" in events_log
    assert "qemu:exit-code:0" in events_log
    assert "timer:phase:0:iso-default:" in serial_log
    assert "timer:boot-cycle:iso-default:" in serial_log
    assert not (artifact_dir / "failure.txt").exists()
