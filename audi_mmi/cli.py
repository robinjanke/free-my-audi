"""Interactive, English-language command line interface."""

import argparse
import lzma
from pathlib import Path
import re

from . import __version__
from .devices import DeviceDiscoveryError, Disk, list_usb_disks
from .diagnostics import banner_summary, build_provenance_report, compare_firmware
from .images import ImageProfile, load_profiles, verify_image
from .writer import DiskWriteError, expected_confirmation, prepare_disk


def _choose(prompt: str, count: int) -> int | None:
    while True:
        answer = input(prompt).strip()
        if not answer:
            return None
        if re.fullmatch(r"[0-9]+", answer) and 1 <= int(answer) <= count:
            return int(answer) - 1
        print(f"Enter a number from 1 to {count}, or press Enter to cancel.")


def _show_disk(disk: Disk, number: int) -> None:
    gib = disk.size_bytes / (1024 ** 3)
    print(f"  {number}. {disk.identifier}  {gib:.2f} GiB  {disk.model or 'Unknown model'}")
    print(f"     Reported ID: {disk.serial or 'Unavailable'}")
    print(f"     Raw path: {disk.raw_path}")
    print(f"     Mounted paths: {', '.join(disk.mountpoints) if disk.mountpoints else 'None'}")


def _prepare_usb(dry_run: bool) -> None:
    profiles = load_profiles()
    options: list[ImageProfile] = [profiles[key] for key in ("fat32", "ext4", "sql_selection")]
    print("\nUSB profile")
    for number, profile in enumerate(options, 1):
        purpose = " — experimental selection diagnostic" if profile.key == "sql_selection" else " — control media"
        print(f"  {number}. {profile.filesystem} ({profile.label}){purpose}")
    profile_choice = _choose("Choose a profile [Enter cancels]: ", len(options))
    if profile_choice is None:
        return
    profile = options[profile_choice]
    if profile.key == "sql_selection":
        print("This profile tests a read-only media selection difference.")
        print("It does not test FTS5 memory corruption or provide SSH access.")
        print("Use it only while parked; unexpected media behavior is possible.")
    print("Checking the bundled image before any disk operation...")
    verify_image(profile)
    print(f"Verified {profile.filename}: {profile.image_size / (1024 ** 2):.0f} MiB.")

    disks = list_usb_disks()
    if not disks:
        print("No confidently identified removable USB disks were found.")
        print("Insert a USB stick, then retry. System and ambiguous disks are excluded.")
        return
    print("\nRemovable USB disks")
    for number, disk in enumerate(disks, 1):
        _show_disk(disk, number)
    choice = _choose("Choose the USB disk to erase [Enter cancels]: ", len(disks))
    if choice is None:
        return
    disk = disks[choice]
    print("\nWARNING: THIS ERASES THE SELECTED PHYSICAL USB DISK.")
    _show_disk(disk, choice + 1)
    print("Every current partition and file on this disk will become inaccessible.")
    print("The operation is not a secure data sanitization pass.")
    print("Disconnect other removable disks if you cannot distinguish them.")
    if not disk.serial:
        print("No device ID was reported. Keep this stick connected throughout the operation.")
    phrase = expected_confirmation(disk)
    answer = input(f"Type exactly '{phrase}' to continue: ")
    if answer != phrase:
        print("Cancelled. No disk was changed.")
        return
    prepare_disk(disk, profile, answer, dry_run=dry_run)
    if dry_run:
        print("Dry run complete. The selected USB disk was not changed.")
    else:
        print("USB image written and read-back verification passed.")
        print("Unplug and reinsert the stick before using it in the parked vehicle.")


def _read_banner() -> None:
    host = input("MMI USB-Ethernet address: ").strip()
    if not host:
        print("Cancelled.")
        return
    print("Reading the challenge banners; no response or update is sent.")
    for row in banner_summary(host):
        if row["status"] == "ok":
            print(f"{row['host']}:{row['port']}: {row['build']}")
            print(f"  SKU: {row['sku']}")
        else:
            print(f"{row['host']}:{row['port']}: {row['error']}")
    print("The banner does not determine the update HWIndex or authorize a flash.")


def _compare_firmware() -> None:
    baseline_text = input("Baseline extracted root (ivi_root_fs and opt_ivi_fs below it): ").strip()
    candidate_text = input("Candidate extracted root (ivi_root_fs and opt_ivi_fs below it): ").strip()
    if not baseline_text or not candidate_text:
        print("Cancelled.")
        return
    baseline_root = Path(baseline_text).expanduser()
    candidate_root = Path(candidate_text).expanduser()
    if not baseline_root.is_dir() or not candidate_root.is_dir():
        print("Both extracted firmware roots must be existing directories.")
        return
    print("Verify the provenance and exact build of both supplied roots separately.")
    for row in compare_firmware(baseline_root, candidate_root):
        print(f"{row['status']:14} {row['kind']:13} {row['path']}")
        if row["baseline"]["present"] and row["candidate"]["present"]:
            print(f"  Baseline SHA-256: {row['baseline']['sha256']}")
            print(f"  Candidate SHA-256: {row['candidate']['sha256']}")
            print(f"  Build IDs: {row['baseline']['build_id']} / {row['candidate']['build_id']}")
    print("Byte identity alone does not prove a vehicle trigger or SSH access.")


def _report_build_provenance() -> None:
    host = input("MMI diagnostic address [Enter for a recorded build]: ").strip()
    if host:
        banner_rows = banner_summary(host)
    else:
        recorded_build = input("Previously observed MMI build [Enter if unknown]: ").strip()
        banner_rows = ([{"status": "ok", "build": recorded_build}]
                       if recorded_build else [])
    emulator_build = input("Emulator firmware build label [Enter if unknown]: ").strip()
    emulator_text = input("Emulator extracted filesystem root: ").strip()
    vehicle_build = input("Vehicle firmware root build label [Enter if unknown]: ").strip()
    vehicle_text = input("Vehicle extracted filesystem root [Enter if unavailable]: ").strip()
    if not emulator_text or not Path(emulator_text).expanduser().is_dir():
        print("An existing emulator filesystem root is required.")
        return
    report = build_provenance_report(
        banner_rows,
        Path(emulator_text).expanduser(),
        emulator_build,
        Path(vehicle_text).expanduser() if vehicle_text else None,
        vehicle_build,
    )
    print(f"Observed MMI build: {report['observed_build'] or 'Unknown'}")
    print(f"Banner evidence: {report['banner_status']}")
    print(f"Declared emulator build: {report['emulator_build_declared'] or 'Unknown'}")
    print(f"Declared vehicle root build: {report['vehicle_root_build_declared'] or 'Unknown'}")
    print(f"Build labels: {report['build_status']}")
    print(f"Media file identity: {report['media_file_status']}")
    for row in report["media_files"]:
        print(f"  {row['status']:14} {row['path']}")
    print("Root build labels are declarations. Matching labels or files do not")
    print("establish a vehicle trigger, native code execution, or compatibility.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true",
                        help="run USB selection and checks without writing a disk")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args()
    print(f"Audi MMI control tool {__version__}")
    print("Use this tool only while the vehicle is parked.")
    try:
        while True:
            print("\n1. Prepare a USB stick")
            print("2. Read MMI build and SKU banners")
            print("3. Compare two extracted firmware roots")
            print("4. Report build and firmware provenance")
            print("5. Exit")
            choice = _choose("Choose an action: ", 5)
            if choice is None or choice == 4:
                return
            try:
                if choice == 0:
                    _prepare_usb(args.dry_run)
                elif choice == 1:
                    _read_banner()
                elif choice == 2:
                    _compare_firmware()
                else:
                    _report_build_provenance()
            except (DeviceDiscoveryError, DiskWriteError, OSError, ValueError,
                    EOFError, lzma.LZMAError) as exc:
                print(f"Operation stopped: {exc}")
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled.")
