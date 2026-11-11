from alpine_tests.boot_media import BootMediaProvider
from alpine_tests.machine import Machine
from alpine_tests.matrix import integration_setup_alpine_diskless_scenarios


def test_diskless_media_is_formatted_once_and_reused_after_reboot(tmp_path, monkeypatch):
    formatted = []
    monkeypatch.setattr("alpine_tests.boot_media.subprocess.run", lambda args, **kwargs: formatted.append(args))
    scenario = integration_setup_alpine_diskless_scenarios()[0]
    machine = Machine(scenario, tmp_path)
    machine.prepare()
    provider = BootMediaProvider(tmp_path / "test.iso")
    install, reboot = scenario.phases
    first = provider.resolve(machine, scenario, install)
    disk = first.disk_images[0].path
    with disk.open("r+b") as stream:
        stream.write(b"persisted disk data")
    second = provider.resolve(machine, scenario, reboot)
    assert second.disk_images == first.disk_images
    with disk.open("rb") as stream:
        assert stream.read(19) == b"persisted disk data"
    assert len(formatted) == 1
    assert formatted[0][:3] == ["mkfs.vfat", "-n", "APKOVL"]
