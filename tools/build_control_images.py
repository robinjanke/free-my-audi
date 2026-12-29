#!/usr/bin/env python3
"""Build the two harmless, whole-disk USB control images.

This build tool only creates regular files below ``assets``. It never opens a
physical disk. It requires mkfs.fat, mmd, mcopy, and mke2fs on the build host;
the shipped USB writer needs none of those tools.
"""

from __future__ import annotations

import hashlib
import json
import lzma
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"
WAV = ASSETS / "control.wav"
WAV_SHA256 = "d1478b62f6cde68fe22fab1558867e81a0c64d148ad6d8850dd0da7eae45ece1"
WAV_DEST = "MMIControl/usb-cover-probe.wav"
MIB = 1024 * 1024
DISK_SIZE = 64 * MIB
PARTITION_START_SECTORS = 2048
PARTITION_OFFSET = PARTITION_START_SECTORS * 512
PARTITION_SIZE = DISK_SIZE - PARTITION_OFFSET
FIXED_TIME = 1609459200  # 2021-01-01 00:00:00 UTC
EXT4_UUID = "56bd91a0-70aa-4ba3-b097-216017b288a1"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(MIB), b""):
            digest.update(chunk)
    return digest.hexdigest()


def executable(env_name: str, *names: str) -> str:
    override = os.environ.get(env_name)
    resolved = override or next((shutil.which(name) for name in names if shutil.which(name)), None)
    if not resolved or not Path(resolved).is_file():
        raise RuntimeError(f"Missing build tool: {env_name} ({', '.join(names)})")
    return resolved


def run(*argv: str, extra_env: dict[str, str] | None = None) -> None:
    env = os.environ.copy()
    env.update({"LC_ALL": "C", "TZ": "UTC"})
    if extra_env:
        env.update(extra_env)
    subprocess.run(argv, check=True, env=env, stdout=subprocess.DEVNULL)


def make_source_tree(work: Path) -> Path:
    source = work / "source"
    target = source / "MMIControl"
    target.mkdir(parents=True)
    shutil.copyfile(WAV, target / "usb-cover-probe.wav")
    source.chmod(0o755)
    target.chmod(0o755)
    (target / "usb-cover-probe.wav").chmod(0o644)
    for path in (source, target, target / "usb-cover-probe.wav"):
        os.utime(path, (FIXED_TIME, FIXED_TIME))
    return source


def normalize_fat_timestamps(path: Path) -> None:
    """Set all directory-entry timestamps to one valid fixed FAT date.

    mkfs.fat --invariant handles filesystem metadata. mtools otherwise puts
    wall-clock times in the root and MMIControl directory entries.
    """
    with path.open("r+b") as disk:
        boot = disk.read(512)
        bps = struct.unpack_from("<H", boot, 11)[0]
        spc = boot[13]
        reserved = struct.unpack_from("<H", boot, 14)[0]
        fats = boot[16]
        fat_sectors = struct.unpack_from("<I", boot, 36)[0]
        root = struct.unpack_from("<I", boot, 44)[0]
        if boot[82:90] != b"FAT32   " or bps != 512 or not spc or not fat_sectors:
            raise RuntimeError("Unexpected FAT32 layout")
        fat_start = reserved * bps
        data_start = (reserved + fats * fat_sectors) * bps
        cluster_size = bps * spc
        seen: set[int] = set()

        def walk_directory(first_cluster: int) -> None:
            cluster = first_cluster
            while 2 <= cluster < 0x0FFFFFF8:
                if cluster in seen:
                    raise RuntimeError("Loop in FAT directory chain")
                seen.add(cluster)
                offset = data_start + (cluster - 2) * cluster_size
                disk.seek(offset)
                block = bytearray(disk.read(cluster_size))
                children = []
                end = False
                for pos in range(0, cluster_size, 32):
                    marker, attr = block[pos], block[pos + 11]
                    if marker == 0:
                        end = True
                        break
                    if marker == 0xE5 or attr in (0x0F, 0x08):
                        continue
                    # FAT date for 2021-01-01; time is 00:00:00.
                    block[pos + 13] = 0
                    struct.pack_into("<HHH", block, pos + 14, 0, 0x5221, 0x5221)
                    struct.pack_into("<HH", block, pos + 22, 0, 0x5221)
                    if attr & 0x10 and block[pos:pos + 2] != b".." and block[pos] != ord("."):
                        high = struct.unpack_from("<H", block, pos + 20)[0]
                        low = struct.unpack_from("<H", block, pos + 26)[0]
                        children.append((high << 16) | low)
                disk.seek(offset)
                disk.write(block)
                for child in children:
                    walk_directory(child)
                if end:
                    break
                disk.seek(fat_start + cluster * 4)
                cluster = struct.unpack("<I", disk.read(4))[0] & 0x0FFFFFFF

        walk_directory(root)


def make_fat32_partition(work: Path, source: Path) -> Path:
    image = work / "fat32.partition"
    with image.open("wb") as target:
        target.truncate(PARTITION_SIZE)
    run(executable("AUDI_MKFS_FAT", "mkfs.fat", "mkfs.vfat"),
        "-F", "32", "-s", "1", "-n", "MMICONTROL", "--invariant", str(image))
    run(executable("AUDI_MMD", "mmd"), "-i", str(image), "::/MMIControl")
    run(executable("AUDI_MCOPY", "mcopy"), "-i", str(image),
        str(source / WAV_DEST), "::/MMIControl/usb-cover-probe.wav")
    normalize_fat_timestamps(image)
    return image


def make_ext4_partition(work: Path, source: Path) -> Path:
    image = work / "ext4.partition"
    with image.open("wb") as target:
        target.truncate(PARTITION_SIZE)
    run(executable("AUDI_MKE2FS", "mke2fs", "mkfs.ext4"),
        "-q", "-F", "-t", "ext4", "-b", "4096", "-L", "MMICONTROL",
        "-U", EXT4_UUID, "-d", str(source),
        "-O", "^metadata_csum,^64bit,^orphan_file",
        "-E", "lazy_itable_init=0,lazy_journal_init=0,root_owner=0:0",
        str(image), extra_env={"E2FSPROGS_FAKE_TIME": str(FIXED_TIME)})
    normalize_ext4_metadata(image)
    return image


def normalize_ext4_metadata(path: Path) -> None:
    """Normalize mke2fs's random hash seed and imported inode times.

    The fixture has a single small inode group and no indexed directories.
    Its ext4 metadata checksum feature is explicitly disabled above.
    """
    with path.open("r+b") as disk:
        disk.seek(1024)
        superblock = disk.read(1024)
        if superblock[56:58] != b"\x53\xef":
            raise RuntimeError("Unexpected ext4 superblock")
        if struct.unpack_from("<I", superblock, 100)[0] & 0x400:
            raise RuntimeError("Cannot normalize checksummed ext4 metadata")
        block_size = 1024 << struct.unpack_from("<I", superblock, 24)[0]
        inode_size = struct.unpack_from("<H", superblock, 88)[0]
        inode_count = struct.unpack_from("<I", superblock, 0)[0]
        descriptor = block_size if block_size > 1024 else 2 * block_size
        disk.seek(descriptor + 8)
        table_block = struct.unpack("<I", disk.read(4))[0]
        if not (128 <= inode_size <= 1024 and 0 < table_block * block_size < PARTITION_SIZE):
            raise RuntimeError("Unexpected ext4 inode table")
        disk.seek(1024 + 236)
        disk.write(bytes.fromhex(EXT4_UUID.replace("-", "")))
        for inode in range(1, min(inode_count, 256) + 1):
            offset = table_block * block_size + (inode - 1) * inode_size
            disk.seek(offset)
            mode = struct.unpack("<H", disk.read(2))[0]
            if mode:
                disk.seek(offset + 8)
                disk.write(struct.pack("<III", FIXED_TIME, FIXED_TIME, FIXED_TIME))


def make_mbr_disk(work: Path, partition: Path, partition_type: int, name: str) -> Path:
    image = work / f"{name}.img"
    mbr = bytearray(512)
    struct.pack_into("<I", mbr, 440, 0xA6D10001 if name == "fat32" else 0xA6D10002)
    mbr[446:462] = struct.pack("<B3sB3sII", 0, b"\xfe\xff\xff", partition_type,
                               b"\xfe\xff\xff", PARTITION_START_SECTORS,
                               PARTITION_SIZE // 512)
    mbr[510:512] = b"\x55\xaa"
    with image.open("wb") as target:
        target.truncate(DISK_SIZE)
        target.seek(0)
        target.write(mbr)
        target.seek(PARTITION_OFFSET)
        with partition.open("rb") as source:
            shutil.copyfileobj(source, target, MIB)
    return image


def compress_image(image: Path, destination: Path) -> None:
    with image.open("rb") as source, lzma.open(destination, "wb", preset=9) as target:
        shutil.copyfileobj(source, target, MIB)


def build() -> None:
    if sha256_file(WAV) != WAV_SHA256:
        raise RuntimeError("assets/control.wav does not match the reviewed silent WAV")
    ASSETS.mkdir(exist_ok=True)
    manifest = {}
    with tempfile.TemporaryDirectory(prefix="audi-control-images-") as temp:
        work = Path(temp)
        for name, fs, ptype, builder in (
            ("fat32", "FAT32", 0x0C, make_fat32_partition),
            ("ext4", "ext4", 0x83, make_ext4_partition),
        ):
            source = make_source_tree(work / name)
            partition = builder(work / name, source)
            image = make_mbr_disk(work / name, partition, ptype, name)
            compressed = ASSETS / f"control_{name}.img.xz"
            compress_image(image, compressed)
            compressed.chmod(0o644)
            manifest[name] = {
                "filename": compressed.name,
                "image_size": DISK_SIZE,
                "sha256": sha256_file(image),
                "label": "MMICONTROL",
                "filesystem": fs,
                "partition_offset_bytes": PARTITION_OFFSET,
                "control_path": WAV_DEST,
                "control_wav_sha256": WAV_SHA256,
            }
    manifest_path = ASSETS / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    manifest_path.chmod(0o644)
    for name, info in manifest.items():
        print(f"{name}: {info['image_size']} bytes, SHA-256 {info['sha256']}")


if __name__ == "__main__":
    build()
