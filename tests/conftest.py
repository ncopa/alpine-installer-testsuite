import libarchive
import os
import platform
import sys
from pathlib import Path

import pytest


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def pytest_addoption(parser):
    parser.addoption("--iso", action="store", help="path to Alpine ISO image")
    parser.addoption("--alpine-conf-iso", action="store", help="optional ALPINECONF ISO with development scripts")
    parser.addoption(
        "--run-mode",
        action="store",
        choices=("smoke", "install", "full"),
        default="install",
        help="coverage mode for mode-aware scenario generators",
    )


def pytest_configure(config):
    iso = config.getoption("--iso")
    if iso:
        from alpine_tests.release import parse_iso_release

        try:
            parse_iso_release(iso)
        except ValueError as exc:
            raise pytest.UsageError(str(exc)) from exc
    alpine_conf_iso = config.getoption("--alpine-conf-iso")
    if alpine_conf_iso and not Path(alpine_conf_iso).is_file():
        raise pytest.UsageError(f"alpine-conf ISO does not exist: {alpine_conf_iso}")
    numprocesses = getattr(config.option, "numprocesses", 0)
    if numprocesses and os.environ.get("ALPINE_TEST_CONSOLE_TEE"):
        raise pytest.UsageError(
            "ALPINE_TEST_CONSOLE_TEE is incompatible with pytest-xdist (-n). "
            "Run without -n to see console output on the terminal."
        )


def pytest_generate_tests(metafunc):
    generator = getattr(metafunc.module, "scenario_generator", None)
    if generator is None or "scenario" not in metafunc.fixturenames:
        return
    from alpine_tests.matrix import scenarios_for_release
    from alpine_tests.models import Release
    from alpine_tests.release import parse_iso_release

    iso = metafunc.config.getoption("--iso")
    release = parse_iso_release(iso) if iso else Release()
    scenarios = scenarios_for_release(generator(metafunc.config.getoption("--run-mode")), release)
    metafunc.parametrize("scenario", scenarios, ids=str)


def pytest_collection_modifyitems(config, items):
    from alpine_tests.release import unsupported_reason

    run_mode = config.getoption("--run-mode")
    kept = []
    deselected = []

    for item in items:
        scenario = getattr(getattr(item, "callspec", None), "params", {}).get("scenario")
        if scenario is None:
            kept.append(item)
            continue

        if not hasattr(scenario, "run_modes"):
            deselected.append(item)
            continue

        if not _scenario_in_run_mode(scenario, run_mode):
            deselected.append(item)
            continue

        if item.get_closest_marker("integration"):
            reason = unsupported_reason(scenario)
            if reason:
                item.add_marker(pytest.mark.skip(reason=reason))

        item.add_marker(getattr(pytest.mark, scenario.tier))
        item.add_marker(getattr(pytest.mark, f"cost{scenario.resources.concurrency_cost}"))
        item.user_properties.append(("concurrency_cost", scenario.resources.concurrency_cost))
        if _is_matrix_scenario(scenario):
            item.add_marker(pytest.mark.matrix)
        kept.append(item)

    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = kept


def _scenario_in_run_mode(scenario, run_mode: str) -> bool:
    return run_mode in scenario.run_modes


def _is_matrix_scenario(scenario) -> bool:
    return (
        scenario.storage.disk_count > 1
        or scenario.storage.boot_mode != "bios"
        or scenario.storage.disk_type != "virtio"
        or scenario.name.startswith(("sys-", "lvmsys-", "cryptsys-"))
    )


@pytest.fixture
def iso_path(request):
    option = request.config.getoption("--iso")
    if option:
        return Path(option).resolve()
    return None


@pytest.fixture
def run_scenario(tmp_path):
    from alpine_tests.boot_media import BootMediaProvider
    from alpine_tests.qemu import FakeQemuBackend
    from alpine_tests.runner import ScenarioRunner

    fake_iso = tmp_path / "alpine-test.iso"
    fake_iso.write_bytes(b"test iso\n")

    return ScenarioRunner(
        tmp_path,
        qemu_backend=FakeQemuBackend(),
        boot_media_provider=BootMediaProvider(iso_path=fake_iso),
    )


@pytest.fixture
def integration_runner(tmp_path, iso_path, request):
    from alpine_tests.boot_media import BootMediaProvider
    from alpine_tests.qemu import SubprocessQemuBackend
    from alpine_tests.runner import ScenarioRunner

    if iso_path is None:
        pytest.skip("integration tests require --iso")

    return ScenarioRunner(
        tmp_path,
        qemu_backend=SubprocessQemuBackend(),
        boot_media_provider=BootMediaProvider(
            iso_path=iso_path,
            alpine_conf_iso=request.config.getoption("--alpine-conf-iso"),
        ),
    )


# Fixtures for the tests that have not moved to the harness yet.

@pytest.fixture(scope='session')
def iso_file(request):
    return os.path.realpath(request.config.getoption("--iso"))

@pytest.fixture(scope='session')
def alpine_conf_iso(request):
    iso = request.config.getoption("--alpine-conf-iso")
    if not iso:
        return None
    return os.path.realpath(iso)

@pytest.fixture(scope='session')
def boot_files(tmpdir_factory, iso_file):
    with libarchive.file_reader(iso_file) as a:
        outdir = tmpdir_factory.mktemp('data')
        os.chdir(outdir)
        for entry in a:
            entry.perm=0o640
            if entry.pathname.startswith("boot/vmlinuz"):
                kernel = str(outdir.join(entry.pathname))
                libarchive.extract.extract_entries([entry])

            if entry.pathname.startswith("boot/initramfs"):
                initrd = str(outdir.join(entry.pathname))
                libarchive.extract.extract_entries([entry])

    return {'kernel': kernel, 'initrd': initrd, 'iso': iso_file}


def create_disk_image(path, size=1024*1024*1024):
    with open(path, 'wb') as f:
        f.seek(size-1024)
        f.write(b'\0'*1024)
    return path

class QemuVM:
    def __init__(self, iso, tmp_path, numdisks, boot_files):
        self.iso_arch = os.path.splitext(iso)[0].split('-')[-1]

        if self.iso_arch == 'x86':
            self.arch = 'i386'
        elif self.iso_arch == 'armv7' or self.iso_arch == 'armhf':
            self.arch = 'arm'
        else:
            self.arch = self.iso_arch

        if platform.system() == 'Linux':
            self.accel = 'kvm'
        elif platform.system() == 'Darwin':
            self.accel = 'hvf'

        highmemopt = ''
        if self.arch == 'i386' or self.arch == 'x86_64':
            self.machine = 'q35'
            self.console = 'ttyS0'
        elif self.arch == 'aarch64' or self.arch == 'arm':
            self.machine = 'virt'
            self.console = 'ttyAMA0'
            if platform.system() == 'Darwin':
                highmemopt = ',highmem=off'

        self.machine_args = ['-machine', self.machine+',accel='+self.accel+highmemopt, '-cpu', 'host']
        self.prog = "qemu-system-"+self.arch

        if platform.system() == 'Darwin':
            edk2_path = '/opt/homebrew/share/qemu'
        else:
            edk2_path = '/usr/share/qemu'

        self.uefi_code = edk2_path+'/edk2-'+self.arch+'-code.fd'

        self.images = []
        for i in range(numdisks):
            self.images.append(create_disk_image(tmp_path / f"disk{i}.img"))

        self.boot = boot_files

@pytest.fixture
def qemu(iso_file, tmp_path, numdisks, boot_files):
    return QemuVM(iso_file, tmp_path, numdisks, boot_files)

