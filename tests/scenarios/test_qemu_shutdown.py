import subprocess
import sys

from alpine_tests.qemu import SubprocessQemuExecution


def _execution(tmp_path, code):
    process = subprocess.Popen(
        [sys.executable, "-c", code],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    return SubprocessQemuExecution(process, tmp_path / "console.raw.log")


def test_finish_waits_for_shutdown_and_drains_output(tmp_path):
    execution = _execution(
        tmp_path,
        "import time; time.sleep(0.1); print('x' * 131072); print('shutdown complete')",
    )
    result = execution.finish(shutdown_timeout=5)
    assert result.exit_code == 0
    assert not result.timed_out
    assert result.stdout == "x" * 131072 + "\nshutdown complete\n"


def test_shutdown_timeout_terminates_guest_and_reports_failure(tmp_path):
    execution = _execution(tmp_path, "import time; print('running', flush=True); time.sleep(60)")
    execution.console.expect(("running",), timeout=5)
    result = execution.finish(shutdown_timeout=0.05)
    assert result.exit_code == 124
    assert result.timed_out
    assert execution.process.poll() is not None


def test_smoke_teardown_does_not_wait_for_guest_shutdown(tmp_path):
    execution = _execution(tmp_path, "import time; print('ready', flush=True); time.sleep(60)")
    execution.console.expect(("ready",), timeout=5)
    result = execution.finish()
    assert not result.timed_out
    assert execution.process.poll() is not None


def test_guest_exit_failure_is_preserved(tmp_path):
    execution = _execution(tmp_path, "raise SystemExit(2)")
    result = execution.finish(shutdown_timeout=5)
    assert result.exit_code == 2
    assert not result.timed_out
