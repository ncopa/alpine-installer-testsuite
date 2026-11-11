from __future__ import annotations

import re
from pathlib import Path

from .models import Release, Scenario


_ISO_NAME_RE = re.compile(r"^alpine-([a-z0-9_]+)-[^-]+-([a-z0-9_]+)\.iso$", re.IGNORECASE)


def parse_iso_release(iso_path: str | Path) -> Release:
    name = Path(iso_path).resolve().name
    m = _ISO_NAME_RE.match(name)
    if m:
        return Release(flavor=m.group(1).lower(), arch=m.group(2).lower())
    raise ValueError(
        f"cannot read ISO flavor and architecture from {name!r}; "
        "expected alpine-<flavor>-<version>-<arch>.iso "
        "(a symlink to the original filename also works)"
    )


def unsupported_reason(scenario: Scenario) -> str | None:
    if scenario.release.arch not in ("x86", "i386", "x86_64"):
        return "integration harness currently supports only x86 and x86_64 ISOs"
    return None
