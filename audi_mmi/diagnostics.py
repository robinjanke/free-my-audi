"""Read only vehicle banner and extracted firmware comparison helpers.

Neither helper sends a challenge response or changes vehicle state. The file
comparison does not authenticate the provenance of either extracted root.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
import re
import socket
import struct
from typing import Iterable


DEFAULT_BANNER_PORTS = (22111, 22121)
HEX = re.compile(rb"[0-9a-fA-F]+\Z")

CORE_FILES = (
    "opt_ivi_fs/media/bin/media",
    "ivi_root_fs/usr/lib/libsqlite3.so.0.8.6",
    "opt_ivi_fs/smartphone_integration/lib/libairplay.so",
)
ROUTE_FILES = (
    "opt_ivi_fs/media/etc/media.json",
    "ivi_root_fs/sbin/automount.s",
    "ivi_root_fs/etc/automount.rc",
    "ivi_root_fs/sbin/mediaconnector",
    "opt_ivi_fs/smartphone_integration/bin/dio_manager",
    "opt_ivi_fs/smartphone_integration/etc/dio_manager.json",
    "opt_ivi_fs/smartphone_integration/bin/smartphone_integrator",
)
SQLITE_VERSIONED = "ivi_root_fs/usr/lib/libsqlite3.so.0.8.6"
SQLITE_SONAME = "ivi_root_fs/usr/lib/libsqlite3.so.0"
MEDIA_CHAIN_FILES = (CORE_FILES[0], SQLITE_VERSIONED)


def _parse_banner(wire: bytes) -> dict[str, str]:
    """Validate the known five-field format and discard the ECID immediately."""
    encoded = wire.strip()
    if not encoded or len(encoded) % 2 or not HEX.fullmatch(encoded):
        raise ValueError("challenge banner is not complete ASCII hex")
    try:
        fields = bytes.fromhex(encoded.decode("ascii")).decode("ascii").splitlines()
    except UnicodeError as exc:
        raise ValueError("challenge banner has non-ASCII data") from exc
    if (
        len(fields) != 5
        or not fields[0].isdigit()
        or not re.fullmatch(r"[0-9a-fA-F]{16}", fields[1])
        or any(not field or not all(32 <= ord(ch) < 127 for ch in field)
               for field in fields[2:])
    ):
        raise ValueError("challenge banner does not match the known format")
    return {"build": fields[2], "sku": fields[4]}


def _read_banner(host: str, port: int, timeout: float) -> bytes:
    chunks: list[bytes] = []
    size = 0
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        while size < 4096:
            try:
                part = sock.recv(min(1024, 4096 - size))
            except socket.timeout:
                break
            if not part:
                break
            chunks.append(part)
            size += len(part)
    if size == 4096:
        raise ValueError("challenge banner exceeds the read limit")
    return b"".join(chunks)


def banner_summary(
    host: str,
    ports: Iterable[int] = DEFAULT_BANNER_PORTS,
    timeout: float = 1.5,
) -> list[dict]:
    """Read build and SKU from challenge banners, never returning ECID bytes."""
    if not host or not 0 < timeout <= 10:
        raise ValueError("a host and a timeout from 0 to 10 seconds are required")
    rows = []
    for port in ports:
        if not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError("each port must be between 1 and 65535")
        row = {"host": host, "port": port}
        try:
            row.update(status="ok", **_parse_banner(_read_banner(host, port, timeout)))
        except (OSError, ValueError) as exc:
            row.update(status="error", error=str(exc))
        rows.append(row)
    return rows


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _elf_build_id(path: Path) -> str | None:
    """Find a GNU build ID in ELF program notes without a platform tool."""
    with path.open("rb") as source:
        header = source.read(64)
        if len(header) < 52 or header[:4] != b"\x7fELF":
            return None
        elf_class, encoding = header[4], header[5]
        if elf_class not in (1, 2) or encoding not in (1, 2):
            return None
        endian = "<" if encoding == 1 else ">"
        try:
            if elf_class == 2:
                if len(header) < 64:
                    return None
                phoff = struct.unpack_from(endian + "Q", header, 32)[0]
                entsize, count = struct.unpack_from(endian + "HH", header, 54)
                min_ent_size = 56
                note_offset, note_size = 8, 32
                word = "Q"
            else:
                phoff = struct.unpack_from(endian + "I", header, 28)[0]
                entsize, count = struct.unpack_from(endian + "HH", header, 42)
                min_ent_size = 32
                note_offset, note_size = 4, 16
                word = "I"
            file_size = path.stat().st_size
            if entsize < min_ent_size or phoff + entsize * count > file_size:
                return None
            for index in range(count):
                source.seek(phoff + index * entsize)
                program_header = source.read(entsize)
                if struct.unpack_from(endian + "I", program_header, 0)[0] != 4:
                    continue  # PT_NOTE
                start = struct.unpack_from(endian + word, program_header, note_offset)[0]
                size = struct.unpack_from(endian + word, program_header, note_size)[0]
                if not 0 < size <= 1024 * 1024 or start + size > file_size:
                    continue
                source.seek(start)
                notes = source.read(size)
                cursor = 0
                while cursor + 12 <= len(notes):
                    name_size, desc_size, note_type = struct.unpack_from(
                        endian + "III", notes, cursor
                    )
                    cursor += 12
                    name_end = cursor + name_size
                    desc_start = cursor + ((name_size + 3) & ~3)
                    desc_end = desc_start + desc_size
                    if desc_end > len(notes):
                        break
                    name = notes[cursor:name_end].rstrip(b"\0")
                    if name == b"GNU" and note_type == 3:
                        return notes[desc_start:desc_end].hex()
                    cursor = desc_start + ((desc_size + 3) & ~3)
        except (OSError, struct.error):
            return None
    return None


def _describe(root: Path, relative: str) -> dict:
    candidate = root / relative
    try:
        actual = candidate.resolve(strict=True)
    except FileNotFoundError:
        return {"present": False}
    if not actual.is_relative_to(root.resolve()):
        return {"present": False, "error": "symlink points outside the supplied root"}
    if not actual.is_file():
        return {"present": False}
    return {
        "present": True,
        "size": actual.stat().st_size,
        "sha256": _sha256_file(actual),
        "build_id": _elf_build_id(actual),
    }


def compare_firmware(baseline_root: str | Path, candidate_root: str | Path) -> list[dict]:
    """Compare selected files in two extracted roots, without writes."""
    baseline_root = Path(baseline_root).resolve()
    candidate_root = Path(candidate_root).resolve()
    if baseline_root == candidate_root:
        raise ValueError("Baseline and candidate roots must be different directories")
    rows = []
    for kind, names in (("core", CORE_FILES), ("route_context", ROUTE_FILES)):
        for name in names:
            baseline_name = name
            candidate_name = name
            if name == SQLITE_VERSIONED:
                if not (baseline_root / name).is_file():
                    baseline_name = SQLITE_SONAME
                if not (candidate_root / name).is_file():
                    candidate_name = SQLITE_SONAME
            baseline = _describe(baseline_root, baseline_name)
            candidate = _describe(candidate_root, candidate_name)
            if not baseline["present"] and not candidate["present"]:
                status = "missing_both"
            elif not baseline["present"]:
                status = "missing_baseline"
            elif not candidate["present"]:
                status = "missing_candidate"
            else:
                status = ("identical" if baseline["sha256"] == candidate["sha256"]
                          else "different")
            rows.append({
                "kind": kind,
                "path": name,
                "baseline_path": baseline_name,
                "candidate_path": candidate_name,
                "status": status,
                "baseline": baseline,
                "candidate": candidate,
            })
    return rows


def build_provenance_report(
    banner_rows: Iterable[dict],
    emulator_root: str | Path,
    emulator_build: str | None,
    vehicle_root: str | Path | None = None,
    vehicle_build: str | None = None,
) -> dict:
    """Summarize declared build labels and media file identity without writes.

    Build labels supplied for extracted roots are operator declarations, not
    authenticated metadata. An identical label or file hash does not establish
    a reachable input path or code execution on the vehicle.
    """
    observed_builds = {
        build.strip()
        for row in banner_rows
        if row.get("status") == "ok"
        if isinstance(build := row.get("build"), str) and build.strip()
    }
    observed_build = next(iter(observed_builds)) if len(observed_builds) == 1 else None
    emulator_build = emulator_build.strip() if emulator_build else None
    vehicle_build = vehicle_build.strip() if vehicle_build else None
    if not observed_build or not emulator_build or not vehicle_build:
        build_status = "unknown"
    elif observed_build == emulator_build == vehicle_build:
        build_status = "matched"
    else:
        build_status = "different"

    file_rows: list[dict] = []
    file_status = "unknown"
    emulator_path = Path(emulator_root).expanduser()
    vehicle_path = Path(vehicle_root).expanduser() if vehicle_root else None
    if emulator_path.is_dir() and vehicle_path is not None and vehicle_path.is_dir():
        file_rows = [
            row for row in compare_firmware(emulator_path, vehicle_path)
            if row["path"] in MEDIA_CHAIN_FILES
        ]
        if any(row["status"] == "different" for row in file_rows):
            file_status = "different"
        elif len(file_rows) == len(MEDIA_CHAIN_FILES) and all(
            row["status"] == "identical" for row in file_rows
        ):
            file_status = "matched"

    return {
        "observed_build": observed_build,
        "banner_status": ("conflicting" if len(observed_builds) > 1
                          else "observed" if observed_build else "unknown"),
        "emulator_build_declared": emulator_build,
        "vehicle_root_build_declared": vehicle_build,
        "build_status": build_status,
        "media_file_status": file_status,
        "media_files": file_rows,
    }
