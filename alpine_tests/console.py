from __future__ import annotations

import os
import selectors
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ConsoleMatch:
    pattern: str
    offset: int


class ConsoleSession:
    def __init__(self) -> None:
        self.transcript = ""
        self.sent_lines: list[str] = []

    def expect(self, patterns: tuple[str, ...], timeout: int | None = None) -> ConsoleMatch:
        raise NotImplementedError

    def expect_after(self, patterns: tuple[str, ...], from_offset: int, timeout: int | None = None) -> ConsoleMatch:
        raise NotImplementedError

    def send(self, keys: str) -> None:
        """Send keys without a line end."""
        self.sent_lines.append(keys)

    def sendline(self, text: str = "") -> None:
        self.sent_lines.append(text)

    def read(self) -> str:
        return self.transcript

    def close(self) -> None:
        return None

    def _find_match(self, patterns: tuple[str, ...], from_offset: int = 0) -> ConsoleMatch | None:
        best_match: ConsoleMatch | None = None
        for pattern in patterns:
            offset = self.transcript.find(pattern, from_offset)
            if offset == -1:
                continue
            match = ConsoleMatch(pattern=pattern, offset=offset)
            if best_match is None or match.offset < best_match.offset:
                best_match = match
        return best_match

    def _timeout_error(self, patterns: tuple[str, ...], from_offset: int = 0, timeout: int | None = None) -> TimeoutError:
        tail = self.transcript[-4000:] or "<empty>"
        return TimeoutError(
            "\n".join(
                (
                    f"none of the console patterns matched: {patterns!r}",
                    f"timeout: {timeout!r}",
                    f"from_offset: {from_offset}",
                    "last console output:",
                    tail,
                )
            )
        )


class TranscriptConsoleSession(ConsoleSession):
    def __init__(self, transcript: str) -> None:
        super().__init__()
        self.transcript = transcript

    def expect(self, patterns: tuple[str, ...], timeout: int | None = None) -> ConsoleMatch:
        del timeout
        match = self._find_match(patterns)
        if match is None:
            raise self._timeout_error(patterns)
        return match

    def expect_after(self, patterns: tuple[str, ...], from_offset: int, timeout: int | None = None) -> ConsoleMatch:
        del timeout
        match = self._find_match(patterns, from_offset)
        if match is None:
            raise self._timeout_error(patterns, from_offset=from_offset)
        return match


class LiveConsoleSession(ConsoleSession):
    _ENOSPC_MARKER = "No space left on device"
    # edk2 prints this when the firmware or an EFI application crashes; the guest never recovers.
    _FIRMWARE_EXCEPTION_MARKER = "!!!! X64 Exception Type"
    _FIRMWARE_DUMP_SECONDS = 1.0

    def __init__(self, process: subprocess.Popen[bytes], log_path: Path | None = None) -> None:
        super().__init__()
        self.process = process
        self._log_handle = None if log_path is None else log_path.open("a", encoding="utf-8")
        self._wait_log_path = None if log_path is None else log_path.with_name("waits.log")
        self._selector = selectors.DefaultSelector()
        if process.stdout is not None:
            self._selector.register(process.stdout, selectors.EVENT_READ)

    def _expect(self, patterns: tuple[str, ...], from_offset: int = 0, timeout: int | None = None) -> ConsoleMatch:
        started_at = time.monotonic()
        deadline = None if timeout is None else time.monotonic() + timeout

        while True:
            match = self._find_match(patterns, from_offset)
            if match is not None:
                self._record_wait(patterns, match, time.monotonic() - started_at, from_offset, timeout)
                return match

            if deadline is not None and time.monotonic() >= deadline:
                self._record_wait(patterns, None, time.monotonic() - started_at, from_offset, timeout)
                raise self._timeout_error(patterns, from_offset=from_offset, timeout=timeout)

            wait_timeout = 0.1
            if deadline is not None:
                wait_timeout = max(0.0, min(wait_timeout, deadline - time.monotonic()))

            self._pump(wait_timeout)

            if self.process.poll() is not None and not self._selector.get_map():
                match = self._find_match(patterns, from_offset)
                if match is not None:
                    self._record_wait(patterns, match, time.monotonic() - started_at, from_offset, timeout)
                    return match
                self._record_wait(patterns, None, time.monotonic() - started_at, from_offset, timeout)
                raise self._timeout_error(patterns, from_offset=from_offset, timeout=timeout)

    def expect(self, patterns: tuple[str, ...], timeout: int | None = None) -> ConsoleMatch:
        return self._expect(patterns, from_offset=0, timeout=timeout)

    def expect_after(self, patterns: tuple[str, ...], from_offset: int, timeout: int | None = None) -> ConsoleMatch:
        return self._expect(patterns, from_offset=from_offset, timeout=timeout)

    def send(self, keys: str) -> None:
        super().send(keys)
        self._write(keys)

    def sendline(self, text: str = "") -> None:
        super().sendline(text)
        self._write(text + "\n")

    def _write(self, text: str) -> None:
        if self.process.stdin is None:
            return
        self.process.stdin.write(text.encode("utf-8"))
        self.process.stdin.flush()

    def wait_for_exit(self, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        # Drain output while waiting: a guest must not block on a full pipe.
        while self.process.poll() is None or self._selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("guest did not shut down before timeout")
            self._pump(min(0.1, remaining))

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=2)
        try:
            while self._selector.select(0.0):
                self._pump(0.0, check_errors=False)
        finally:
            self._selector.close()
            if self._log_handle is not None:
                self._log_handle.close()
            if self.process.stdin is not None:
                self.process.stdin.close()
            if self.process.stdout is not None:
                self.process.stdout.close()

    def _pump(self, timeout: float, check_errors: bool = True) -> None:
        events = self._selector.select(timeout)
        for key, _ in events:
            chunk = os.read(key.fileobj.fileno(), 4096)
            if not chunk:
                self._selector.unregister(key.fileobj)
                continue
            text = chunk.decode("utf-8", errors="replace")
            self.transcript += text
            if self._log_handle is not None:
                self._log_handle.write(text)
                self._log_handle.flush()
            if check_errors and self._ENOSPC_MARKER in self.transcript:
                raise RuntimeError(self._ENOSPC_MARKER)
            if check_errors and self._FIRMWARE_EXCEPTION_MARKER in self.transcript:
                raise RuntimeError(self._firmware_exception())
            if os.environ.get("ALPINE_TEST_CONSOLE_TEE"):
                sys.stdout.write(text)
                sys.stdout.flush()

    def _firmware_exception(self) -> str:
        # Collect the rest of the register dump before failing.
        deadline = time.monotonic() + self._FIRMWARE_DUMP_SECONDS
        while self._selector.get_map() and (remaining := deadline - time.monotonic()) > 0:
            self._pump(remaining, check_errors=False)
        dump = self.transcript[self.transcript.index(self._FIRMWARE_EXCEPTION_MARKER):]
        return f"firmware exception:\n{dump[:3000]}"

    def _record_wait(
        self,
        patterns: tuple[str, ...],
        match: ConsoleMatch | None,
        elapsed: float,
        from_offset: int,
        timeout: int | None,
    ) -> None:
        if self._wait_log_path is None:
            return
        status = "timeout" if match is None else "match"
        matched = "" if match is None else f" pattern={match.pattern!r} offset={match.offset}"
        with self._wait_log_path.open("a", encoding="utf-8") as handle:
            handle.write(
                f"{status} elapsed={elapsed:.3f}s timeout={timeout!r} "
                f"from_offset={from_offset} patterns={patterns!r}{matched}\n"
            )
