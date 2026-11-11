from __future__ import annotations

from .boot import iso_boot
from .models import BootPhase, Resources, Scenario, SmokeLoginConfig
from .storage import boot_media_only


def _iso_login(hostname: str = "localhost") -> SmokeLoginConfig:
    """Root login on a live ISO, answering the boot menu if it shows up."""
    return SmokeLoginConfig(
        boot_prompt_markers=("boot:", "Press enter to boot the selected OS"),
        console_markers=("login:",),
        login_user="root",
        post_login_markers=(f"{hostname}:~#",),
    )


def boot_smoke_scenarios() -> list[Scenario]:
    return [
        Scenario(
            name=f"boot-smoke-{boot_mode}",
            tier="smoke",
            storage=boot_media_only(boot_mode=boot_mode),
            phases=(BootPhase(iso_boot(), _iso_login()),),
            resources=Resources(memory_mb=512, vcpus=1, timeout_seconds=30),
            run_modes=("smoke", "install", "full"),
        )
        for boot_mode in ("bios", "uefi")
    ]
