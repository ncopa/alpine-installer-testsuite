# Alpine Installer Testsuite

Test Alpine release images in QEMU. The suite boots an image, drives the
installer through the serial console, and boots the guest again to check
the installed system or saved configuration. For the harness design, see
[ARCHITECTURE.md](ARCHITECTURE.md).

## Setup

From the repository root, install the test tools with Python 3.11 or later.

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -r requirements.txt
```

Run the harness checks without a guest image.

```sh
pytest -q -m "not integration"
```

Install the host tools for the scenarios you want to run.

| Scenario | Host requirements |
| --- | --- |
| x86 or x86_64 ISO | `qemu-system-i386` or `qemu-system-x86_64`, matching the ISO |
| UEFI | `/usr/share/qemu/edk2-{architecture}-code.fd`, or the same filename under `/opt/homebrew/share/qemu/` on macOS |
| Installer | Network access to Alpine package repositories |
| Diskless persistence | `mkfs.vfat`, plus `mkfs.ext4` for full coverage |
| tiny-cloud | `xorriso` for ISO seed media. SSH checks also need `ssh-keygen`, `ssh`, `socat`, and QEMU with Unix socket host forwarding. |
| alpine-rpi | `qemu-system-aarch64` 9.0 or later and `mcopy` |
| alpine-uboot | `qemu-system-aarch64` or `qemu-system-riscv64` (with bundled OpenSBI), `sfdisk`, `mkfs.vfat`, and `mcopy` |

## Run an ISO test

Pass the original `alpine-<flavor>-<version>-<arch>.iso` filename or a
symlink to it. The suite reads the flavor and architecture from the resolved
name. This example uses a symlink named `alpine.iso`.

```sh
pytest -q --basetemp "$PWD/.pytest-tmp" \
  --iso alpine.iso --run-mode smoke tests/
```

| Run mode | ISO coverage |
| --- | --- |
| `smoke` | BIOS and UEFI boot, root login, and a BIOS shell command. |
| `install` (default) | Smoke checks, setup-alpine prompts, diskless persistence, setup-bootable, and 12 representative sys-installs. |
| `full` | All install checks. Expands coverage to 10 boot-media, 225 sys-install, 16 diskless, and 8 setup-bootable cases. Adds tiny-cloud and Xen checks for compatible images. |

Sys-install cases check the filesystem and user account after reboot, then
shut down with `doas`. The `-udev` cases run `setup-devd udev` before
`setup-alpine` and check that udev runs after reboot. The LVM case also
checks the root volume's block device paths under `/dev/mapper` and `/dev/vg0`.
Full mode also checks a LUKS-backed root, a two-member mdadm RAID1 root,
and a Btrfs root with udev.
Diskless and setup-bootable cases check that saved
settings survive a reboot. Xen checks create and list a PV domain on the
live ISO. Xen disk scenarios use IDE.

- Use `--fix-boot-console` to include encrypted installs. It enables the
  serial passphrase prompt on the installed system.
- Use `ALPINE_TEST_ACCEL=kvm` to require access to `/dev/kvm` on Linux.
  With automatic selection, an x86_64 ISO on Apple Silicon uses TCG.
- Use `-n 2` for two workers. Omit `-n` for a serial run.
- Give `--basetemp` a dedicated directory on disk. Pytest clears it at
  the start of each run. Copy logs you want to keep before the next run.

## Other images

**U-Boot.** Pass an aarch64 or riscv64 alpine-uboot archive (`.tar` or
`.tar.gz`) or a symlink. Apple Silicon uses HVF for aarch64.
Use automatic accelerator selection for emulation on another architecture.

```sh
pytest --basetemp "$PWD/.pytest-tmp" --run-mode smoke \
  --image alpine-uboot-3.25.0-riscv64.tar.gz tests/
```

Smoke mode boots a FAT32 disk and checks the kernel and mounts. Install
and full modes also check tiny-cloud seed data and SSH login.

**Raspberry Pi.** Pass an aarch64 alpine-rpi image (`.img` or `.img.gz`) or
a symlink. Every mode checks the boot files for all boards, and boots
emulated Pi 3B and Pi 4B boards from an SD card. Install and full modes also
check that saved settings survive a reboot. QEMU does not run the Pi firmware,
so the harness loads the kernel that `config.txt` names.

```sh
pytest --basetemp "$PWD/.pytest-tmp" --run-mode install \
  --image alpine-rpi-3.25.0-aarch64.img.gz tests/
```

**Development alpine-conf.** Build the overlay ISO after each change.
Installer phases load its files before they run setup-alpine or setup-bootable.

```sh
make -C ../alpine-conf iso
pytest --basetemp "$PWD/.pytest-tmp" --iso alpine.iso \
  --alpine-conf-iso ../alpine-conf/alpine-conf.iso tests/
```

## Diagnose a failure

Open the artifact directory printed by pytest. Read `scenario.json` to
identify the boot phase. In that phase's directory under `phases/`, read
`failure.txt` for the reason, `console.raw.log` for guest output, and
`waits.log` for the prompt the harness expected. `qemu-command.txt`
contains the launch command.

To watch one case, copy its pytest node ID and run it with `-s` and one
worker. Use a separate directory to preserve the original logs.

```sh
ALPINE_TEST_CONSOLE_TEE=1 pytest -q -s --basetemp "$PWD/.pytest-tmp-rerun" \
  --iso alpine.iso --run-mode full --fix-boot-console \
  'tests/scenarios/test_integration.py::test_scenario[virt-x86_64-sys-ext4-bios]'
```
