"""Read-only discovery and identity checks for physical USB disks.

Every backend fails closed: an unknown bus, size, whole-disk path, or system
status keeps a disk out of the selection list. This module never writes to a
device and never unmounts a volume.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import platform
import plistlib
import re
import subprocess
from typing import Any


class DeviceDiscoveryError(RuntimeError):
    """The operating system did not provide a trustworthy disk inventory."""


class DiskChangedError(DeviceDiscoveryError):
    """The selected disk no longer matches the current inventory."""


@dataclass(frozen=True)
class Disk:
    identifier: str
    raw_path: str
    size_bytes: int
    model: str
    serial: str
    bus: str
    removable: bool
    system_disk: bool
    mountpoints: tuple[str, ...]


def _run_bytes(command: list[str]) -> bytes:
    try:
        result = subprocess.run(
            command, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise DeviceDiscoveryError(f"Disk inventory command failed: {command[0]}") from exc
    return result.stdout


def _json_command(command: list[str]) -> Any:
    try:
        return json.loads(_run_bytes(command).decode("utf-8-sig"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise DeviceDiscoveryError("Disk inventory returned invalid JSON") from exc


def _plist_command(command: list[str]) -> dict[str, Any]:
    try:
        value = plistlib.loads(_run_bytes(command))
    except (ValueError, TypeError, plistlib.InvalidFileException) as exc:
        raise DeviceDiscoveryError("diskutil returned invalid plist data") from exc
    if not isinstance(value, dict):
        raise DeviceDiscoveryError("diskutil returned an unexpected plist")
    return value


def _truth(value: Any) -> bool:
    return value is True or (isinstance(value, (str, int)) and str(value).lower() in ("1", "true", "yes"))


def _size(value: Any) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return number if number > 0 else 0


def _mountpoints(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    values = value if isinstance(value, list) else [value]
    return tuple(dict.fromkeys(item.strip() for item in values if isinstance(item, str) and item.strip()))


def _critical_mount(mount: str) -> bool:
    normalized = mount.rstrip("/").lower() or "/"
    return (
        normalized == "/"
        or normalized in ("/boot", "/efi", "/usr", "/var", "/etc", "[swap]", "c:", "c:\\")
        or normalized.startswith(("/boot/", "/system/volumes/"))
    )


def _linux_mounts(node: dict[str, Any]) -> tuple[str, ...]:
    mounts = list(_mountpoints(node.get("mountpoints", node.get("mountpoint"))))
    for child in node.get("children") or []:
        if isinstance(child, dict):
            mounts.extend(_linux_mounts(child))
    return tuple(dict.fromkeys(mounts))


def _linux_disks() -> list[Disk]:
    data = _json_command([
        "lsblk", "-J", "-b", "-o",
        "NAME,KNAME,PATH,SIZE,MODEL,VENDOR,SERIAL,WWN,TRAN,RM,RO,TYPE,MOUNTPOINTS",
    ])
    if not isinstance(data, dict) or not isinstance(data.get("blockdevices"), list):
        raise DeviceDiscoveryError("lsblk did not return a block-device list")
    disks = []
    for node in data["blockdevices"]:
        if not isinstance(node, dict) or node.get("type") != "disk":
            continue
        path = node.get("path")
        size = _size(node.get("size"))
        bus = str(node.get("tran") or "").lower()
        model = " ".join(str(node.get(key) or "").strip() for key in ("vendor", "model")).strip()
        serial = str(node.get("serial") or node.get("wwn") or "").strip()
        mounts = _linux_mounts(node)
        removable = _truth(node.get("rm"))
        system = any(_critical_mount(mount) for mount in mounts)
        if (bus != "usb" or not removable or _truth(node.get("ro")) or system
                or not isinstance(path, str) or not re.fullmatch(r"/dev/[A-Za-z0-9._/-]+", path)
                or not size or not (model or serial)):
            continue
        disks.append(Disk(path, path, size, model or "USB disk", serial, "USB", True, False, mounts))
    return disks


def _mac_mounts(node: dict[str, Any]) -> tuple[str, ...]:
    mounts = list(_mountpoints(node.get("MountPoint")))
    for key in ("Partitions", "APFSVolumes"):
        for child in node.get(key) or []:
            if isinstance(child, dict):
                mounts.extend(_mac_mounts(child))
    return tuple(dict.fromkeys(mounts))


def _mac_has_container(node: dict[str, Any]) -> bool:
    """Reject stores whose mounted root may live on a synthesized disk."""
    content = str(node.get("Content") or node.get("FilesystemType") or "").lower()
    if "apfs" in content or "corestorage" in content:
        return True
    if any(key.startswith(("APFS", "CoreStorage")) for key in node):
        return True
    for key in ("Partitions", "APFSVolumes"):
        for child in node.get(key) or []:
            if isinstance(child, dict) and _mac_has_container(child):
                return True
    return False


def _mac_disks() -> list[Disk]:
    listing = _plist_command(["diskutil", "list", "-plist"])
    entries = listing.get("AllDisksAndPartitions")
    if not isinstance(entries, list):
        raise DeviceDiscoveryError("diskutil did not return whole disks")
    disks = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name = entry.get("DeviceIdentifier")
        if not isinstance(name, str) or not re.fullmatch(r"disk\d+", name):
            continue
        info = _plist_command(["diskutil", "info", "-plist", name])
        size = _size(info.get("TotalSize"))
        bus = str(info.get("BusProtocol") or "").upper()
        removable = _truth(info.get("RemovableMedia")) or _truth(info.get("Ejectable"))
        internal = info.get("Internal")
        model = str(info.get("MediaName") or info.get("IORegistryEntryName") or "").strip()
        serial = str(info.get("MediaUUID") or info.get("DiskUUID") or "").strip()
        mounts = tuple(dict.fromkeys((*_mac_mounts(entry), *_mountpoints(info.get("MountPoint")))))
        system = any(_critical_mount(mount) for mount in mounts)
        if (info.get("WholeDisk") is not True or info.get("DeviceIdentifier") != name
                or info.get("DeviceNode") != f"/dev/{name}" or internal is not False
                or bus != "USB" or not removable or system
                or _mac_has_container(entry) or _mac_has_container(info)
                or _truth(info.get("ReadOnlyMedia")) or _truth(info.get("ReadOnlyVolume"))
                or not size or not (model or serial)):
            continue
        disks.append(Disk(f"/dev/{name}", f"/dev/r{name}", size,
                          model or "USB disk", serial, "USB", True, False, mounts))
    return disks


_WINDOWS_INVENTORY = r"""
$ErrorActionPreference = 'Stop'
$items = @(Get-Disk | ForEach-Object {
    $disk = $_
    $media = Get-CimInstance Win32_DiskDrive -Filter ("Index = {0}" -f $disk.Number)
    $partitions = @()
    $partitionQueryFailed = $false
    try {
        $partitions = @(Get-Partition -DiskNumber $disk.Number | ForEach-Object {
            [pscustomobject]@{ AccessPaths = @($_.AccessPaths | Where-Object { $_ }) }
        })
    } catch { $partitionQueryFailed = $true }
    [pscustomobject]@{
        Number = [int]$disk.Number
        BusType = [string]$disk.BusType
        Size = [int64]$disk.Size
        Model = [string]$disk.FriendlyName
        Serial = [string]$disk.SerialNumber
        UniqueId = [string]$disk.UniqueId
        MediaType = [string]$media.MediaType
        IsRemovable = [bool]$disk.IsRemovable
        IsBoot = [bool]$disk.IsBoot
        IsSystem = [bool]$disk.IsSystem
        IsReadOnly = [bool]$disk.IsReadOnly
        IsOffline = [bool]$disk.IsOffline
        PartitionQueryFailed = $partitionQueryFailed
        Partitions = @($partitions)
    }
})
ConvertTo-Json -InputObject $items -Compress -Depth 8
"""


_WINDOWS_VOLUME_GUID = re.compile(
    r"\\\\\?\\Volume\{[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\}\\?"
)
_WINDOWS_DRIVE_LETTER = re.compile(r"[A-Za-z]:\\?")


def _windows_partition_paths(value: Any) -> tuple[str, ...] | None:
    """Choose one lockable volume path per partition, or reject ambiguity."""
    if not isinstance(value, list):
        return None
    chosen = []
    for partition in value:
        if not isinstance(partition, dict) or "AccessPaths" not in partition:
            return None
        paths = _mountpoints(partition.get("AccessPaths"))
        if any(_critical_mount(path) for path in paths):
            return None
        if not paths:
            continue  # An unmounted/unformatted partition has no volume path.
        guid = next((path for path in paths if _WINDOWS_VOLUME_GUID.fullmatch(path)), None)
        drive = next((path for path in paths if _WINDOWS_DRIVE_LETTER.fullmatch(path)), None)
        selected = guid or drive
        if selected is None or selected in chosen:
            return None
        chosen.append(selected)
    return tuple(chosen)


def _windows_disks() -> list[Disk]:
    data = _json_command([
        "powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _WINDOWS_INVENTORY,
    ])
    if not isinstance(data, list):
        raise DeviceDiscoveryError("PowerShell did not return a disk list")
    disks = []
    for item in data:
        if not isinstance(item, dict):
            continue
        number = item.get("Number")
        if not isinstance(number, int) or isinstance(number, bool) or number < 0:
            continue
        bus = str(item.get("BusType") or "").upper()
        size = _size(item.get("Size"))
        model = str(item.get("Model") or "").strip()
        serial = str(item.get("Serial") or item.get("UniqueId") or "").strip()
        mounts = _windows_partition_paths(item.get("Partitions"))
        removable = _truth(item.get("IsRemovable")) or "removable" in str(item.get("MediaType") or "").lower()
        system = _truth(item.get("IsBoot")) or _truth(item.get("IsSystem")) or any(
            _critical_mount(m) for m in mounts or ()
        )
        if (bus != "USB" or not removable or system or _truth(item.get("IsReadOnly"))
                or _truth(item.get("IsOffline")) or _truth(item.get("PartitionQueryFailed"))
                or mounts is None or not size or not (model or serial)):
            continue
        path = rf"\\.\PhysicalDrive{number}"
        disks.append(Disk(path, path, size, model or "USB disk", serial,
                          "USB", True, False, mounts))
    return disks


def list_usb_disks() -> list[Disk]:
    """Return confidently identified, writable, external USB whole disks.

    A removable drive with no reliable inventory data is omitted. This is
    deliberate: the caller must never guess a raw disk path for a wipe.
    """
    system = platform.system()
    if system == "Linux":
        disks = _linux_disks()
    elif system == "Darwin":
        disks = _mac_disks()
    elif system == "Windows":
        disks = _windows_disks()
    else:
        raise DeviceDiscoveryError(f"Unsupported operating system: {system}")
    identifiers = [disk.identifier for disk in disks]
    if len(identifiers) != len(set(identifiers)):
        raise DeviceDiscoveryError("Disk inventory contains duplicate identifiers")
    signatures = [(disk.model, disk.size_bytes, disk.serial) for disk in disks]
    if len(signatures) != len(set(signatures)):
        raise DeviceDiscoveryError(
            "Two USB disks have the same model, size, and serial; unplug one before continuing"
        )
    return sorted(disks, key=lambda disk: disk.identifier)


def revalidate_disk(selected: Disk) -> Disk:
    """Re-read the inventory and reject a replaced or changed selected disk.

    Mountpoints may change when the writer unmounts the selected volumes; the
    physical disk identity and capacity must not change.
    """
    matches = [disk for disk in list_usb_disks() if disk.identifier == selected.identifier]
    if len(matches) != 1:
        raise DiskChangedError("The selected USB disk is no longer available")
    current = matches[0]
    identity = lambda disk: (
        disk.identifier, disk.raw_path, disk.size_bytes, disk.model, disk.serial,
        disk.bus, disk.removable, disk.system_disk,
    )
    if identity(current) != identity(selected):
        raise DiskChangedError("The selected USB disk changed since it was chosen")
    return current
