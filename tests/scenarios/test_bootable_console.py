import subprocess
from dataclasses import replace

import pytest

from alpine_tests.matrix import integration_setup_bootable_scenarios
from alpine_tests.models import Release
from alpine_tests.provisioners.setup_bootable import SetupBootableProvisioner


@pytest.mark.parametrize('arguments', [
    'modules=loop,squashfs,sd-mod,usb-storage quiet',
    'root=/dev/ram0 init=/init modules=loop,squashfs quiet',
    'modules=loop console=tty0 quiet console=ttyS1',
])
def test_bios_console_edit_preserves_boot_arguments(tmp_path, monkeypatch, arguments):
    config = tmp_path / 'syslinux.cfg'
    config.write_text(f'LABEL alpine\nAPPEND {arguments}\n')
    scenario = integration_setup_bootable_scenarios()[0]
    provisioner = SetupBootableProvisioner()

    def run_command(machine, console, scenario, bootable, command, event):
        if command.startswith('sed '):
            # Run the guest's edit with a backup suffix understood by both
            # BSD sed and BusyBox sed. The backup stays in tmp_path.
            command = command.replace('sed -i ', 'sed -i.bak ', 1)
            command = command.replace('/mnt/boot/syslinux/syslinux.cfg', str(config))
            subprocess.run(['sh', '-c', command], check=True, capture_output=True)

    class Machine:
        def record_event(self, event):
            pass

    monkeypatch.setattr(provisioner, '_run_checked_command', run_command)
    provisioner._configure_boot_console(Machine(), None, scenario, scenario.phases[0].config)
    expected = ' '.join(arg for arg in arguments.split() if not arg.startswith('console='))
    assert config.read_text() == f'LABEL alpine\nAPPEND {expected} console=ttyS0\n'


@pytest.mark.parametrize(('arch', 'serial'), [('x86_64', 'ttyS0'), ('aarch64', 'ttyAMA0')])
def test_uefi_console_edit_uses_release_serial_console(tmp_path, monkeypatch, arch, serial):
    config = tmp_path / 'grub.cfg'
    config.write_text('linux /boot/vmlinuz-virt modules=loop console=tty0 quiet\n')
    scenario = next(s for s in integration_setup_bootable_scenarios('full') if s.storage.boot_mode == 'uefi')
    scenario = replace(scenario, release=Release('virt', arch))
    provisioner = SetupBootableProvisioner()

    def run_command(machine, console, scenario, bootable, command, event):
        if command.startswith('sed '):
            command = command.replace('sed -i ', 'sed -i.bak ', 1)
            command = command.replace('/mnt/boot/grub/grub.cfg', str(config))
            subprocess.run(['sh', '-c', command], check=True, capture_output=True)

    class Machine:
        def record_event(self, event):
            pass

    monkeypatch.setattr(provisioner, '_run_checked_command', run_command)
    provisioner._configure_boot_console(Machine(), None, scenario, scenario.phases[0].config)
    assert config.read_text() == f'linux /boot/vmlinuz-virt modules=loop  quiet console={serial}\n'


def test_setup_bootable_restores_buses_and_persistence():
    install = integration_setup_bootable_scenarios("install")
    full = integration_setup_bootable_scenarios("full")
    assert len(install) == 1
    assert {(s.storage.boot_mode, s.storage.disk_type) for s in full} == {
        (mode, bus) for mode in ("bios", "uefi") for bus in ("virtio", "ide", "nvme", "usb")
    }
    devices = {"virtio": ("/dev/vda", "/dev/vda1"), "ide": ("/dev/sda", "/dev/sda1"),
               "nvme": ("/dev/nvme0n1", "/dev/nvme0n1p1"), "usb": ("/dev/sda", "/dev/sda1")}
    for scenario in full:
        bootable, installer, persisted = (phase.config for phase in scenario.phases)
        assert (bootable.disk_device, bootable.partition) == devices[scenario.storage.disk_type]
        assert [phase.boot_source.kind for phase in scenario.phases] == ["iso", "disk", "disk"]
        assert installer.disk_mode == "none"
        assert any("lbu commit" in check.command for check in installer.post_install_shell_checks)
        assert persisted.password == installer.password
        assert persisted.shell_checks[0].command == "cat /etc/ait-persisted"
