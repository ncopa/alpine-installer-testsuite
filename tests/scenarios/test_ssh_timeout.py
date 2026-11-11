import subprocess
import sys

import pytest

from alpine_tests.provisioners.tiny_cloud import _run_ssh_with_retry


def test_hung_ssh_attempt_is_killed_at_deadline():
    with pytest.raises(TimeoutError, match="did not complete") as failure:
        _run_ssh_with_retry([sys.executable, "-c", "import time; time.sleep(60)"], 0.1)
    assert isinstance(failure.value.__cause__, subprocess.TimeoutExpired)


def test_ssh_retries_transient_failure_with_remaining_timeout(monkeypatch):
    attempts = []

    def run(command, **kwargs):
        attempts.append(kwargs["timeout"])
        if len(attempts) == 1:
            return subprocess.CompletedProcess(command, 255, "", "connection refused")
        return subprocess.CompletedProcess(command, 0, "ready\n", "")

    monkeypatch.setattr("alpine_tests.provisioners.tiny_cloud.subprocess.run", run)
    monkeypatch.setattr("alpine_tests.provisioners.tiny_cloud.time.sleep", lambda seconds: None)
    assert _run_ssh_with_retry(["ssh", "test"], 5) == "ready\n"
    assert 0 < attempts[1] <= attempts[0] <= 5


def test_ssh_failure_reports_last_error_when_deadline_expires(monkeypatch):
    ticks = iter((0, 0, 2, 2))
    monkeypatch.setattr("alpine_tests.provisioners.tiny_cloud.time.monotonic", lambda: next(ticks))
    monkeypatch.setattr(
        "alpine_tests.provisioners.tiny_cloud.subprocess.run",
        lambda command, **kwargs: subprocess.CompletedProcess(command, 255, "", "connection refused"),
    )
    with pytest.raises(TimeoutError, match="connection refused"):
        _run_ssh_with_retry(["ssh", "test"], 1)
