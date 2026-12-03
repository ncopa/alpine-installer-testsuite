from __future__ import annotations

import os
import platform
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from pathlib import Path

from .boot_media import DiskImage, ResolvedBootMedia, RpiMedia
from .console import LiveConsoleSession, TranscriptConsoleSession
from .models import BootPhase, Scenario

if TYPE_CHECKING:
    from .machine import Machine


@dataclass(frozen=True)
class QemuLaunchPlan:
    program: str
    accelerator: str
    args: tuple[str, ...]
    uefi_firmware: str | None = None

    def command(self) -> tuple[str, ...]:
        return (self.program, *self.args)


@dataclass(frozen=True)
class QemuExecutionResult:
    backend: str
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool = False


class QemuExecution(Protocol):
    console: TranscriptConsoleSession | LiveConsoleSession

    def finish(self, shutdown_timeout: float | None = None) -> QemuExecutionResult:
        ...


class QemuBackend(Protocol):
    def start(self, machine: Machine, phase: BootPhase, plan: QemuLaunchPlan) -> QemuExecution:
        ...


class FakeQemuExecution:
    def __init__(self, transcript: str, exit_code: int = 0) -> None:
        self.console = TranscriptConsoleSession(transcript)
        self.exit_code = exit_code

    def finish(self, shutdown_timeout: float | None = None) -> QemuExecutionResult:
        return QemuExecutionResult(
            backend="fake",
            exit_code=self.exit_code,
            stdout=self.console.read(),
            stderr="",
        )


class FakeQemuBackend:
    """Stands in for QEMU with a console that shows the phase's login prompts."""

    name = "fake"

    def __init__(self, exit_code: int = 0) -> None:
        self.exit_code = exit_code

    def start(self, machine: Machine, phase: BootPhase, plan: QemuLaunchPlan) -> QemuExecution:
        del plan
        machine.record_event(f"qemu:backend:{self.name}")
        login = getattr(phase.config, "login", phase.config)
        transcript = "simulated qemu stdout\n"
        transcript += "".join(login.console_markers[:1] + login.post_login_markers[:1])
        return FakeQemuExecution(transcript, self.exit_code)


class SubprocessQemuExecution:
    def __init__(self, process: subprocess.Popen[bytes], console_log_path: Path) -> None:
        self.process = process
        self.console = LiveConsoleSession(process, log_path=console_log_path)

    def finish(self, shutdown_timeout: float | None = None) -> QemuExecutionResult:
        timed_out = False
        try:
            if shutdown_timeout is not None:
                self.console.wait_for_exit(shutdown_timeout)
        except TimeoutError:
            timed_out = True
        finally:
            self.console.close()
        return QemuExecutionResult(
            backend="subprocess",
            exit_code=124 if timed_out else self.process.returncode,
            stdout=self.console.read(),
            stderr="",
            timed_out=timed_out,
        )


class SubprocessQemuBackend:
    name = "subprocess"

    def start(self, machine: Machine, phase: BootPhase, plan: QemuLaunchPlan) -> QemuExecution:
        machine.record_event(f"qemu:backend:{self.name}")
        process = subprocess.Popen(
            plan.command(),
            cwd=machine.runtime_path,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        try:
            return SubprocessQemuExecution(process, machine.phase_path / "console.raw.log")
        except Exception:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            for stream in (process.stdin, process.stdout):
                if stream is not None:
                    stream.close()
            raise


def build_qemu_launch_plan(
    scenario: Scenario, phase: BootPhase, boot_media: ResolvedBootMedia,
    *, ssh_socket: Path | None = None,
) -> QemuLaunchPlan:
    if boot_media.rpi_media is not None:
        return _rpi_launch_plan(phase, boot_media.rpi_media)

    release = scenario.release
    boot_source = phase.boot_source
    resources = scenario.resources
    accelerator = detect_accelerator(release.arch)

    args: list[str] = [
        "-nographic",
        "-m",
        f"{resources.memory_mb}M",
        "-smp",
        str(resources.vcpus),
        "-accel",
        accelerator,
        "-machine",
        _machine_type(release.arch),
    ]
    if release.arch == "aarch64":
        # The virt machine defaults to a 32-bit CPU.
        args.extend(["-cpu", "host" if accelerator in ("hvf", "kvm") else "cortex-a57"])

    # Without IDE, -cdrom and media=cdrom become virtio disks that take vda
    # from the target disk. Attach CDs to virtio-scsi so they are sr0, sr1...
    # pseries attaches -cdrom to its own SCSI bus.
    scsi_cdroms = not release.has_ide and boot_media.uboot_media is None and release.arch != "ppc64le"
    if scsi_cdroms and (
        (boot_media.iso_image is not None and boot_source.disk_type is None)
        or boot_media.seed_iso is not None
        or boot_media.alpine_conf_iso is not None
    ):
        controller = "virtio-scsi-ccw" if release.arch == "s390x" else "virtio-scsi-pci"
        args.extend(["-device", f"{controller},id=scsi0"])

    def add_cdrom(drive_id: str, path: Path) -> None:
        if scsi_cdroms:
            args.extend([
                "-drive", f"if=none,id={drive_id},media=cdrom,readonly=on,file={path}",
                # s390-ccw boots the first disk unless the CD has a boot index.
                "-device", f"scsi-cd,bus=scsi0.0,drive={drive_id}"
                + (",bootindex=1" if release.arch == "s390x" and drive_id == "cdrom" else ""),
            ])
        elif drive_id == "cdrom":
            args.extend(["-cdrom", str(path)])
        else:
            args.extend(["-drive", f"media=cdrom,readonly=on,file={path}"])

    if boot_media.iso_image is not None and boot_source.disk_type is None:
        add_cdrom("cdrom", boot_media.iso_image.path)

    if boot_media.uboot_media is not None:
        uboot = boot_media.uboot_media
        if release.arch == "aarch64":
            if accelerator == "hvf":
                # Start U-Boot in RAM to avoid an HVF fault on flash access.
                # Leave the base of RAM (0x40000000) for QEMU's device tree.
                args.extend(["-device", f"loader,file={uboot.firmware_path},addr=0x40200000,cpu-num=0,force-raw=on"])
            else:
                args.extend(["-bios", str(uboot.firmware_path)])
        else:
            # OpenSBI starts the RISC-V image's S-mode U-Boot.
            args.extend(["-bios", "default", "-kernel", str(uboot.firmware_path)])
        args.extend([
            "-drive", f"if=none,id=boot-media,format=raw,file={uboot.disk_path}",
            "-device", "virtio-blk-device,drive=boot-media",
        ])

    if boot_media.seed_iso is not None:
        add_cdrom("seed", boot_media.seed_iso.path)

    if boot_media.alpine_conf_iso is not None:
        add_cdrom("alpine-conf", boot_media.alpine_conf_iso.path)

    if boot_media.ssh_access is not None:
        if ssh_socket is None:
            raise ValueError("SSH forwarding requires a socket path")
        hostfwd = f"hostfwd=unix:{ssh_socket}-:22"
        if boot_media.uboot_media is not None:
            # -nic creates no PCI NIC on the virt machine; use virtio-mmio.
            args.extend([
                "-netdev", f"user,id=net0,{hostfwd}",
                "-device", "virtio-net-device,netdev=net0",
            ])
        elif release.arch == "riscv64":
            args.extend(["-netdev", f"user,id=net0,{hostfwd}", "-device", "virtio-net-pci,netdev=net0"])
        else:
            args.extend(["-nic", f"user,model=virtio-net-pci,{hostfwd}"])
    elif release.arch == "riscv64" and boot_media.uboot_media is None:
        # The RISC-V virt machine has no default NIC and ignores -nic.
        args.extend(["-netdev", "user,id=net0", "-device", "virtio-net-pci,netdev=net0"])

    uefi_firmware = None
    if scenario.storage.boot_mode == "uefi":
        uefi_firmware = _find_uefi_firmware(release.arch)
        args.extend(["-drive", f"if=pflash,format=raw,readonly=on,file={uefi_firmware}"])
        if boot_source.kind == "iso":
            args.extend(["-boot", "menu=on,splash-time=0"])
    elif boot_source.kind == "iso":
        args.extend(["-boot", "c" if boot_source.disk_type else "d"])

    usb_controller_added = False
    disks = [(disk, False) for disk in boot_media.disk_images]
    if boot_media.iso_image is not None and boot_source.disk_type is not None:
        disks.insert(0, (DiskImage(boot_media.iso_image.path, boot_source.disk_type), True))
    for disk, snapshot in disks:
        drive_id = "boot-media" if snapshot else disk.path.stem
        drive_options = f"format=raw,file={disk.path}" + (",snapshot=on" if snapshot else "")
        if disk.disk_type in ("virtio", "ide"):
            args.extend(["-drive", f"if={disk.disk_type},{drive_options}"])
        elif disk.disk_type == "nvme":
            args.extend(
                [
                    "-drive",
                    f"if=none,id={drive_id},{drive_options}",
                    "-device",
                    f"nvme,serial={drive_id},drive={drive_id}",
                ]
            )
        elif disk.disk_type == "usb":
            if not usb_controller_added:
                args.extend(["-device", "qemu-xhci,id=xhci"])
                usb_controller_added = True
            args.extend(
                [
                    "-drive",
                    f"if=none,id={drive_id},{drive_options}",
                    "-device",
                    f"usb-storage,drive={drive_id}",
                ]
            )
        else:
            raise ValueError(f"unsupported disk type: {disk.disk_type}")

    return QemuLaunchPlan(
        program=qemu_program(release.arch),
        accelerator=accelerator,
        args=tuple(args),
        uefi_firmware=uefi_firmware,
    )


def _rpi_launch_plan(phase: BootPhase, media: RpiMedia) -> QemuLaunchPlan:
    # The boards have a fixed CPU and memory size, and no hardware acceleration.
    return QemuLaunchPlan(
        program=qemu_program("aarch64"),
        accelerator="tcg",
        args=(
            "-accel", "tcg",
            "-machine", phase.boot_source.identifier,
            "-display", "none",
            "-monitor", "none",
            # ttyS0 is the mini UART, which is the second serial port.
            "-serial", "null",
            "-serial", "stdio",
            "-kernel", str(media.kernel_path),
            "-initrd", str(media.initramfs_path),
            "-dtb", str(media.device_tree_path),
            "-append", media.cmdline,
            "-drive", f"if=sd,format=raw,file={media.disk_path}",
        ),
    )


def qemu_plan_metadata(plan: QemuLaunchPlan) -> dict[str, object]:
    metadata: dict[str, object] = {
        "program": plan.program,
        "accelerator": plan.accelerator,
        "args": list(plan.args),
        "command": list(plan.command()),
    }
    if plan.uefi_firmware is not None:
        metadata["firmware"] = plan.uefi_firmware
    return metadata


def qemu_program(arch: str) -> str:
    return f"qemu-system-{_qemu_arch(arch)}"


_HOST_GUEST_ARCHES = {
    "x86_64": ("x86_64", "x86", "i386"),
    "amd64": ("x86_64", "x86", "i386"),
    "aarch64": ("aarch64",),
    "arm64": ("aarch64",),
    "riscv64": ("riscv64",),
}


def detect_accelerator(arch: str | None = None) -> str:
    override = os.environ.get("ALPINE_TEST_ACCEL")
    if override:
        return override

    if arch is not None:
        host = platform.machine().lower()
        if arch not in _HOST_GUEST_ARCHES.get(host, (host,)):
            return "tcg"

    system = platform.system()
    if system == "Linux" and os.access("/dev/kvm", os.R_OK | os.W_OK):
        return "kvm"
    if system == "Darwin":
        return "hvf"
    return "tcg"


def _find_uefi_firmware(arch: str) -> str:
    # edk2 names its RISC-V build without the word size.
    qemu_arch = "riscv" if arch == "riscv64" else _qemu_arch(arch)
    candidates = [Path(f"/usr/share/qemu/edk2-{qemu_arch}-code.fd")]
    if platform.system() == "Darwin":
        candidates.insert(0, Path(f"/opt/homebrew/share/qemu/edk2-{qemu_arch}-code.fd"))
    for path in candidates:
        if path.exists():
            return str(path)
    raise FileNotFoundError(
        f"UEFI firmware not found for {arch}, "
        f"searched: {[str(p) for p in candidates]}"
    )


def _machine_type(arch: str) -> str:
    if arch in ("x86_64", "x86", "i386"):
        return "q35"
    if arch == "ppc64le":
        return "pseries"
    if arch == "s390x":
        return "s390-ccw-virtio"
    return "virt"


def _qemu_arch(arch: str) -> str:
    if arch == "x86":
        return "i386"
    if arch == "ppc64le":
        return "ppc64"
    if arch in ("armv7", "armhf"):
        return "arm"
    return arch
