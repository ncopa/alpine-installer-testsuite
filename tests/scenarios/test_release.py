from dataclasses import replace

import pytest

from alpine_tests.boot_media import ResolvedBootMedia
from alpine_tests.matrix import integration_boot_smoke_scenarios, scenarios_for_release
from alpine_tests.models import Release
from alpine_tests.qemu import build_qemu_launch_plan
from alpine_tests.release import parse_iso_release, unsupported_reason


def test_iso_symlink_resolves_architecture_before_scenario_generation(tmp_path, monkeypatch):
    iso = tmp_path / "alpine-virt-20261012-x86.iso"
    iso.touch()
    alias = tmp_path / "alpine.iso"
    alias.symlink_to(iso)
    release = parse_iso_release(alias)
    scenarios = scenarios_for_release(integration_boot_smoke_scenarios("smoke"), release)
    assert {s.release for s in scenarios} == {Release("virt", "x86")}
    assert all("virt-x86-" in s.id for s in scenarios)
    monkeypatch.setenv("ALPINE_TEST_ACCEL", "tcg")
    plan = build_qemu_launch_plan(scenarios[0], scenarios[0].phases[0], ResolvedBootMedia())
    assert plan.program == "qemu-system-i386"
    assert plan.args[plan.args.index("-machine") + 1] == "q35"


@pytest.mark.parametrize("arch", ("aarch64", "armv7", "riscv64"))
def test_unsupported_architectures_have_explicit_skip_reason(arch):
    scenario = replace(integration_boot_smoke_scenarios()[0], release=Release("virt", arch))
    assert "only x86 and x86_64" in unsupported_reason(scenario)


@pytest.mark.parametrize("name", ("alpine.iso", "renamed-xen.iso", "alpine-virt-x86_64.iso"))
def test_unknown_iso_names_fail_instead_of_guessing(tmp_path, name):
    with pytest.raises(ValueError, match="cannot read image flavor and architecture"):
        parse_iso_release(tmp_path / name)


def test_iso_metadata_is_normalized(tmp_path):
    assert parse_iso_release(tmp_path / "ALPINE-XEN-20261012-X86_64.ISO") == Release("xen", "x86_64")


def test_unknown_iso_name_is_a_cli_usage_error(tmp_path):
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "--iso", str(tmp_path / "renamed.iso"), "tests/"],
        cwd=root, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 4
    assert "expected alpine-<flavor>-<version>-<arch>.iso" in result.stderr
    assert "INTERNALERROR" not in result.stdout + result.stderr
