from __future__ import annotations

from .models import StorageLayout


def boot_media_only(boot_mode: str = "bios", disk_type: str = "virtio") -> StorageLayout:
    return StorageLayout(disk_count=0, disk_type=disk_type, boot_mode=boot_mode)
