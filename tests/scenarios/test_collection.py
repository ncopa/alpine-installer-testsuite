import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("fix_console", (False, True))
def test_encrypted_scenario_skip_does_not_hide_failures(tmp_path, fix_console):
    root = Path(__file__).resolve().parents[2]
    conftest = (root / "tests/conftest.py").read_text()
    (tmp_path / "conftest.py").write_text(
        f"import sys\nsys.path.insert(0, {str(root)!r})\n" + conftest,
    )
    (tmp_path / "pytest.ini").write_text((root / "pytest.ini").read_text())
    (tmp_path / "test_install.py").write_text('''
import pytest
from alpine_tests.matrix import integration_setup_alpine_sys_scenarios

scenario = next(s for s in integration_setup_alpine_sys_scenarios() if s.phases[0].config.encryption_password)

@pytest.mark.integration
@pytest.mark.parametrize("scenario", [scenario])
def test_install(scenario):
    assert scenario.phases[0].config.fix_boot_console
    assert False, "unrelated installation failure"
''')
    command = [sys.executable, "-m", "pytest", "-q", "-rs", "test_install.py"]
    if fix_console:
        command.append("--fix-boot-console")
    result = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, timeout=30)
    if fix_console:
        assert result.returncode == 1, result.stdout + result.stderr
        assert "unrelated installation failure" in result.stdout
        assert "1 failed" in result.stdout
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert "1 skipped" in result.stdout
        assert "requires --fix-boot-console" in result.stdout
    assert "xfailed" not in result.stdout
