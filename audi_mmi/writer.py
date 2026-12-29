"""Guarded whole-disk writer for the bundled control images."""

from contextlib import contextmanager
import ctypes
import hashlib
import lzma
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import BinaryIO, Iterator

from .devices import Disk, revalidate_disk
from .images import CHUNK_SIZE, ImageProfile, verify_image


ZERO_BLOCK = bytes(CHUNK_SIZE)


class DiskWriteError(RuntimeError):
    """A disk was rejected or a guarded write could not be completed."""


def expected_confirmation(disk: Disk) -> str:
    return f"ERASE {disk.identifier}"


def _check_disk(disk: Disk, profile: ImageProfile) -> Disk:
    if disk.system_disk or not disk.removable or disk.bus.lower() != "usb":
        raise DiskWriteError("The selected disk is not a confirmed removable USB disk.")
    if disk.size_bytes < profile.image_size or disk.size_bytes % 512:
        raise DiskWriteError("The selected disk has an invalid or insufficient capacity.")
    try:
        fresh = revalidate_disk(disk)
    except Exception as exc:
        raise DiskWriteError(f"Disk identity could not be revalidated: {exc}") from exc
    identity = ("identifier", "raw_path", "size_bytes", "model", "serial", "bus",
                "removable", "system_disk")
    if any(getattr(fresh, field) != getattr(disk, field) for field in identity):
        raise DiskWriteError("Disk details changed; select the drive again.")
    return fresh


def _require_elevation() -> None:
    if sys.platform == "win32":
        if not ctypes.windll.shell32.IsUserAnAdmin():
            raise DiskWriteError("Run Python from an Administrator terminal.")
    elif os.geteuid() != 0:
        raise DiskWriteError("Run Python as root to write a physical USB drive.")


def _unmount_unix(disk: Disk) -> None:
    if sys.platform == "darwin":
        result = subprocess.run(
            ["diskutil", "unmountDisk", disk.identifier],
            capture_output=True, text=True, check=False,
        )
        if result.returncode:
            raise DiskWriteError(f"diskutil could not unmount {disk.identifier}: {result.stderr.strip()}")
    else:
        for mountpoint in sorted(set(disk.mountpoints), key=len, reverse=True):
            result = subprocess.run(
                ["umount", mountpoint], capture_output=True, text=True, check=False,
            )
            if result.returncode:
                raise DiskWriteError(f"Could not unmount {mountpoint}: {result.stderr.strip()}")
    try:
        fresh = revalidate_disk(disk)
    except Exception as exc:
        raise DiskWriteError(f"Could not verify the disk after unmounting: {exc}") from exc
    if fresh.mountpoints:
        raise DiskWriteError("The disk still has mounted partitions.")


def _windows_volume_path(access_path: str) -> str:
    if re.fullmatch(r"[A-Za-z]:[\\/]?", access_path):
        return "\\\\.\\" + access_path[0].upper() + ":"
    if re.fullmatch(r"\\\\\?\\Volume\{[0-9A-Fa-f-]+\}\\?", access_path):
        return access_path.rstrip("\\")
    raise DiskWriteError(f"Unsupported Windows volume path: {access_path!r}")


@contextmanager
def _windows_locked_disk(disk: Disk) -> Iterator[BinaryIO]:
    """Lock all known volumes and hold a Win32 physical-disk handle open."""
    import msvcrt
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.DeviceIoControl.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
        wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    ]
    kernel32.DeviceIoControl.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    generic_rw = 0xC0000000
    share_rw = 0x00000003
    open_existing = 3
    write_through = 0x80000000
    lock_volume = 0x00090018
    dismount_volume = 0x00090020
    invalid_handle = ctypes.c_void_p(-1).value
    locked_handles = []

    def open_handle(path: str, share: int):
        handle = kernel32.CreateFileW(
            path, generic_rw, share, None, open_existing, write_through, None,
        )
        if handle == invalid_handle:
            raise DiskWriteError(f"Windows could not open {path}: error {ctypes.get_last_error()}")
        return handle

    def control(handle, code: int, path: str) -> None:
        returned = wintypes.DWORD()
        if not kernel32.DeviceIoControl(
            handle, code, None, 0, None, 0, ctypes.byref(returned), None,
        ):
            raise DiskWriteError(f"Windows could not lock or dismount {path}: error {ctypes.get_last_error()}")

    try:
        for access_path in sorted(set(disk.mountpoints)):
            path = _windows_volume_path(access_path)
            handle = open_handle(path, share_rw)
            locked_handles.append(handle)
            control(handle, lock_volume, path)
            control(handle, dismount_volume, path)
        handle = open_handle(disk.raw_path, share_rw)
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
        except Exception:
            kernel32.CloseHandle(handle)
            raise
        # fdopen owns the Win32 handle from here.
        with os.fdopen(fd, "r+b", buffering=0) as stream:
            yield stream
    finally:
        for handle in reversed(locked_handles):
            kernel32.CloseHandle(handle)


@contextmanager
def _open_raw_disk(disk: Disk) -> Iterator[BinaryIO]:
    if sys.platform == "win32":
        with _windows_locked_disk(disk) as stream:
            yield stream
    else:
        try:
            with open(disk.raw_path, "r+b", buffering=0) as stream:
                # Reject a path that was replaced after disk revalidation.
                if os.stat(disk.raw_path).st_rdev != os.fstat(stream.fileno()).st_rdev:
                    raise DiskWriteError("The raw device changed while it was opened.")
                yield stream
        except PermissionError as exc:
            raise DiskWriteError("Insufficient permission to open the raw USB disk.") from exc


def _write_all(stream: BinaryIO, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = stream.write(view)
        if not written:
            raise DiskWriteError("The disk returned a short write.")
        view = view[written:]


def _clear_partition_metadata(stream: BinaryIO, disk_size: int) -> None:
    """Remove old primary and backup partition tables before writing the image."""
    stream.seek(0)
    _write_all(stream, ZERO_BLOCK)
    if disk_size > CHUNK_SIZE:
        stream.seek(disk_size - CHUNK_SIZE)
        _write_all(stream, ZERO_BLOCK)
    stream.flush()


def write_and_verify(stream: BinaryIO, profile: ImageProfile, disk_size: int) -> None:
    """Write a verified image, then hash the same byte range from the device."""
    if disk_size < profile.image_size:
        raise DiskWriteError("The disk is too small for this image.")
    _clear_partition_metadata(stream, disk_size)
    stream.seek(0)
    digest = hashlib.sha256()
    total = 0
    with lzma.open(profile.path, "rb") as source:
        while chunk := source.read(CHUNK_SIZE):
            total += len(chunk)
            if total > profile.image_size:
                raise DiskWriteError("The image is longer than its manifest entry.")
            _write_all(stream, chunk)
            digest.update(chunk)
    if total != profile.image_size or digest.hexdigest() != profile.sha256:
        raise DiskWriteError("Image integrity changed during writing.")
    stream.flush()
    os.fsync(stream.fileno())
    stream.seek(0)
    read_digest = hashlib.sha256()
    remaining = profile.image_size
    while remaining:
        chunk = stream.read(min(CHUNK_SIZE, remaining))
        if not chunk:
            raise DiskWriteError("Could not read back the complete image.")
        read_digest.update(chunk)
        remaining -= len(chunk)
    if read_digest.hexdigest() != profile.sha256:
        raise DiskWriteError("Read-back verification failed.")


def prepare_disk(disk: Disk, profile: ImageProfile, confirmation: str, *,
                 dry_run: bool = False) -> None:
    if confirmation != expected_confirmation(disk):
        raise DiskWriteError("Confirmation did not match the selected disk.")
    if not profile.path.is_file():
        raise DiskWriteError(f"Missing control image: {profile.path}")
    try:
        verify_image(profile)
    except (OSError, EOFError, lzma.LZMAError, ValueError) as exc:
        raise DiskWriteError(f"Control image verification failed: {exc}") from exc
    disk = _check_disk(disk, profile)
    if dry_run:
        return
    _require_elevation()
    if sys.platform != "win32":
        _unmount_unix(disk)
    disk = _check_disk(disk, profile)
    if sys.platform != "win32" and disk.mountpoints:
        raise DiskWriteError("The disk has mounted partitions after unmounting.")
    locked_paths = set(disk.mountpoints)
    with _open_raw_disk(disk) as stream:
        latest = _check_disk(disk, profile)
        if sys.platform == "win32":
            if not set(latest.mountpoints).issubset(locked_paths):
                raise DiskWriteError("A new volume appeared after the selected volumes were locked.")
        elif latest.mountpoints:
            raise DiskWriteError("A volume mounted again before writing.")
        write_and_verify(stream, profile, disk.size_bytes)
