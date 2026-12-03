import subprocess
import sys
import time

import pytest

from alpine_tests.console import LiveConsoleSession


def test_firmware_exception_fails_without_waiting_for_timeout():
    process = subprocess.Popen(
        [sys.executable, "-u", "-c", (
            "import time; print('Booting Xen'); "
            "print('!!!! X64 Exception Type - 0E(#PF - Page-Fault)  CPU Apic ID - 00000000 !!!!'); "
            "print('RIP - 000000001F3A08B9'); time.sleep(60)"
        )],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
    )
    console = LiveConsoleSession(process)
    started = time.monotonic()
    try:
        with pytest.raises(RuntimeError, match=r"firmware exception:\n!!!! X64 Exception Type.*\n.*RIP"):
            console.expect(("login:",), timeout=30)
    finally:
        process.kill()
        console.close()
    assert time.monotonic() - started < 5
