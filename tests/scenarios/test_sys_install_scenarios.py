from alpine_tests.matrix import integration_setup_alpine_sys_scenarios


def test_sys_install_disk_type_scenarios_use_expected_installer_devices():
    scenarios = {scenario.name: scenario for scenario in integration_setup_alpine_sys_scenarios()}
    installers = {name: scenario.phases[0].config for name, scenario in scenarios.items()}

    assert set(scenarios) == {
        "sys-ext4-bios",
        "sys-ext4-uefi",
        "sys-xfs-bios",
        "sys-btrfs-bios",
        "lvmsys-ext4-bios",
        "cryptsys-ext4-bios",
        "sys-ext4-raid1",
        "sys-ext4-gpt-bios",
        "sys-ext4-nvme-bios",
        "sys-ext4-usb-bios",
        "sys-ext4-bios-udev",
        "lvmsys-ext4-bios-udev",
    }
    assert scenarios["sys-ext4-bios"].storage.disk_type == "virtio"
    assert installers["sys-ext4-bios"].disk_device == "vda"
    assert scenarios["sys-ext4-uefi"].storage.boot_mode == "uefi"
    assert installers["sys-ext4-uefi"].disk_device == "vda"
    assert installers["sys-xfs-bios"].rootfs == "xfs"
    assert installers["sys-btrfs-bios"].rootfs == "btrfs"
    assert installers["lvmsys-ext4-bios"].disk_mode == "lvmsys"
    assert installers["cryptsys-ext4-bios"].disk_mode == "cryptsys"
    assert installers["cryptsys-ext4-bios"].encryption_password == "test1234"
    assert scenarios["cryptsys-ext4-bios"].phases[1].config.boot_passphrase == "test1234"
    assert scenarios["sys-ext4-raid1"].storage.disk_count == 2
    assert installers["sys-ext4-raid1"].disk_device == "vda vdb"
    assert installers["sys-ext4-gpt-bios"].disk_label == "gpt"
    assert scenarios["sys-ext4-nvme-bios"].storage.disk_type == "nvme"
    assert installers["sys-ext4-nvme-bios"].disk_device == "nvme0n1"
    assert scenarios["sys-ext4-usb-bios"].storage.disk_type == "usb"
    assert installers["sys-ext4-usb-bios"].disk_device == "sda"


def test_installed_system_is_checked_after_reboot():
    for scenario in integration_setup_alpine_sys_scenarios():
        install, reboot = scenario.phases
        assert (install.boot_source.kind, reboot.boot_source.kind) == ("iso", "disk")
        assert reboot.config.login_user == install.config.user_name
        assert reboot.config.doas_poweroff
        checks = {check.name for check in reboot.config.shell_checks}
        assert {"rootfs", "user", "home", "firmware", "boot-size"} <= checks
        assert ("raid1" in checks) == (scenario.storage.disk_count > 1)
        assert ("lvm-root" in checks) == (install.config.disk_mode == "lvmsys")
        assert install.config.setup_udev == scenario.name.endswith("-udev")
        assert ("udev" in checks) == install.config.setup_udev
        assert ("lvm-device-nodes" in checks) == (install.config.setup_udev and install.config.disk_mode == "lvmsys")
