import pytest

from alpine_tests.boot_media import BootMediaProvider
from alpine_tests.console import TranscriptConsoleSession
from alpine_tests.machine import Machine
from alpine_tests.matrix import integration_setup_alpine_diskless_scenarios
from alpine_tests.provisioners.interactive import login_to_shell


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


def test_only_usb_reboot_waits_for_the_disk():
    for scenario in integration_setup_alpine_diskless_scenarios("full"):
        install, reboot = scenario.phases
        usb = scenario.storage.disk_type == "usb"
        assert install.config.login.grub_kernel_options == ""
        assert reboot.config.grub_kernel_options == ("usbdelay=2" if usb else "")


class _BootMenuConsole(TranscriptConsoleSession):
    """Shows the GRUB editor after e, and the login prompt once the entry boots."""

    def send(self, keys):
        super().send(keys)
        self.transcript += "initrd /boot/initramfs-virt" if keys == "e" else "alpine login: alpine:~#"

    def sendline(self, text=""):
        super().sendline(text)
        if text == "":
            self.transcript += "alpine login: alpine:~#"


@pytest.mark.parametrize(("menu", "keys"), [
    ("Press enter to boot the selected OS", ["e", "\x0e\x0e\x05 usbdelay=2\x18"]),
    ("boot:", [""]),
])
def test_kernel_options_are_typed_at_the_grub_menu_only(tmp_path, menu, keys):
    scenario = next(
        s for s in integration_setup_alpine_diskless_scenarios("full") if s.name == "diskless-vfat-usb-uefi"
    )
    login = scenario.phases[1].config
    machine = Machine(scenario, tmp_path)
    machine.prepare()
    console = _BootMenuConsole(menu)
    with pytest.raises(TimeoutError):  # the transcript has no shell to answer the checks
        login_to_shell(machine, scenario, login, console)
    assert console.sent_lines[:len(keys) + 1] == [*keys, "root"]
