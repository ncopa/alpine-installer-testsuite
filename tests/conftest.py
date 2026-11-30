import os
import sys
from dataclasses import replace
from pathlib import Path

import pytest


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def pytest_addoption(parser):
    parser.addoption(
        "--iso", "--image", action="store",
        help="path to an Alpine ISO image or alpine-uboot tarball",
    )
    parser.addoption("--alpine-conf-iso", action="store", help="optional ALPINECONF ISO with development scripts")
    parser.addoption(
        "--run-mode",
        action="store",
        choices=("smoke", "install", "full"),
        default="install",
        help="coverage mode for mode-aware scenario generators",
    )
    parser.addoption(
        "--keep-disks",
        action="store_true",
        default=False,
        help="keep disk images and other runtime files of passed scenarios",
    )
    parser.addoption(
        "--fix-boot-console",
        action="store_true",
        default=False,
        help="add console=ttyS0 to installed system's kernel cmdline (workaround for cryptsys serial boot prompt)",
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
    from alpine_tests.matrix import scenarios_for_image_size, scenarios_for_release
    from alpine_tests.models import Release
    from alpine_tests.release import parse_iso_release

    iso = metafunc.config.getoption("--iso")
    release = parse_iso_release(iso) if iso else Release()
    scenarios = scenarios_for_release(generator(metafunc.config.getoption("--run-mode")), release)
    if iso and Path(iso).is_file():
        scenarios = scenarios_for_image_size(scenarios, Path(iso).stat().st_size)
    metafunc.parametrize("scenario", scenarios, ids=str)


def pytest_collection_modifyitems(config, items):
    from alpine_tests.models import SetupAlpineConfig
    from alpine_tests.release import KnownFailureError, known_failure, unsupported_reason

    fix_boot_console = config.getoption("--fix-boot-console")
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
            expected = known_failure(scenario)
            if expected:
                # strict: a fixed Xen or firmware turns the XPASS into a failure to notice.
                # raises: test_scenario raises KnownFailureError only for the expected failure,
                # so any other failure is still reported.
                item.add_marker(pytest.mark.xfail(reason=expected.reason, raises=KnownFailureError, strict=True))

        if any(
            isinstance(phase.config, SetupAlpineConfig) and phase.config.encryption_password is not None
            for phase in scenario.phases
        ):
            if fix_boot_console:
                item.callspec.params["scenario"] = replace(scenario, phases=tuple(
                    replace(phase, config=replace(phase.config, fix_boot_console=True))
                    if isinstance(phase.config, SetupAlpineConfig)
                    else phase
                    for phase in scenario.phases
                ))
            else:
                item.add_marker(pytest.mark.skip(reason="encrypted boot requires --fix-boot-console for the serial passphrase prompt"))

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
        or scenario.storage.boot_mode not in ("bios", "uboot") and scenario.release.has_bios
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
def run_scenario(tmp_path, monkeypatch):
    from alpine_tests.boot_media import BootMediaProvider
    from alpine_tests.qemu import FakeQemuBackend
    from alpine_tests.runner import ScenarioRunner

    firmware = tmp_path / "edk2-x86_64-code.fd"
    firmware.touch()
    monkeypatch.setattr("alpine_tests.qemu._find_uefi_firmware", lambda arch: str(firmware))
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
        pytest.skip("integration tests require --iso or --image")

    return ScenarioRunner(
        tmp_path,
        qemu_backend=SubprocessQemuBackend(),
        boot_media_provider=BootMediaProvider(
            iso_path=iso_path,
            alpine_conf_iso=request.config.getoption("--alpine-conf-iso"),
        ),
        remove_runtime_on_pass=not request.config.getoption("--keep-disks"),
    )
