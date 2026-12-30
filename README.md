# Audi MMI USB research tool

![Original illustration of a generic infotainment display, USB drive, and wireless connections](docs/repository-cover.png)

This repository provides an interactive tool for preparing ordinary USB control media and collecting read-only diagnostics. The bundled media contain a silent WAV file. The research leads below are not automated exploits, and this tool does not install firmware or provide SSH access.

## 1. Get the code

Install Python 3.10 or newer and Git, then clone the repository:

~~~sh
git clone https://github.com/robinjanke/free-my-audi.git
cd free-my-audi
~~~

The runtime uses only the Python standard library. `requirements.txt` lists no third-party packages, so the same setup command works on every platform.

## 2. Create a Python environment

### Windows PowerShell

~~~powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py --dry-run
~~~

### macOS or Linux

~~~sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python main.py --dry-run
~~~

The dry run lets you inspect profiles and available USB devices without writing to a disk. Press Enter to cancel a selection or choose Exit from the main menu.

## 3. Prepare a control USB stick

Use a disposable USB stick with at least 64 MiB of space. The menu offers a FAT32 baseline and a separate ext4 control profile. Both are bundled as whole-disk images and contain MMIControl/usb-cover-probe.wav. Windows and macOS do not need an ext4 formatter.

For a real write, start an elevated terminal:

| System | Command or privilege | Native tools used |
| --- | --- | --- |
| Windows | Run PowerShell as Administrator; then run `.\.venv\Scripts\python.exe main.py` | PowerShell inventory and Win32 disk access |
| macOS | Run `sudo .venv/bin/python main.py` | `diskutil` and raw disk access |
| Linux | Run `sudo .venv/bin/python main.py` | `lsblk`, `umount`, and raw disk access |

Choose Prepare a control USB stick, select a profile, and select the numbered physical USB disk. The tool shows its size, model, reported device ID, raw path, and volumes. It rejects disks it cannot confidently classify as removable USB media.

Before writing, it verifies the bundled image and asks you to type ERASE followed by the exact disk identifier. This replaces the partition table and makes the old files inaccessible. It is not a secure data sanitization pass. After writing, the tool reads back the image and checks its SHA-256. Unplug and reinsert the stick when it finishes.

If no stick appears, disconnect other removable disks and retry. A disk without a stable reported ID must stay connected throughout the operation. On macOS, APFS and CoreStorage physical stores are excluded because a boot volume can appear under a separate synthesized disk.

## 4. Collect ordinary media observations

With the vehicle parked, insert the FAT32 control stick and record the USB port, any MMI message, whether the folder and WAV appear, and whether the normal folder Play action starts the WAV. Repeat with the ext4 control stick. Prefer two separate sticks so both observations can be made in one session.

The WAV is eight seconds of silence and has no embedded cover artwork. Normal playback is inaudible, shows no file-provided thumbnail, and should not crash the MMI. These images check ordinary media handling; they are not exploit payloads.

These are ordinary media checks. A negative result can reflect the port, the 64 MiB image size, or partition handling. Record the exact behavior rather than treating it as proof of filesystem support or a vulnerability.

## 5. Use the read-only menu actions

The banner action asks for the address of an already connected MMI diagnostic link, then reads build and SKU fields. It sends no challenge response and does not display the device ECID. A banner alone cannot establish update compatibility.

The file comparison action asks for two separately extracted filesystem roots. It reports hashes, sizes, and ELF build IDs for selected native components and route configuration files. Confirm the provenance of each input yourself; file identity does not establish reachability or exploitability.

## Security research leads

These are research tracks, not validated vehicle exploits. A CVE or code match alone does not establish a reachable input, code execution, or SSH access.

| External input | Lead | Current evidence limit |
| --- | --- | --- |
| USB filesystem mount | ext4 CVE-2016-10208 and CVE-2018-10878 | Kernel-code and isolated VM checks exist; a complete product mount and code execution are unproven. |
| USB media folders | Unassigned folder-path SQL construction issue; SQLite FTS5 CVE-2026-11824 | Separate lab checks show unsafe SQL construction and an FTS5 heap overwrite. The complete USB-to-database chain is unproven. |
| USB media files | Unassigned JPEG/EXIF and MP2 decoder findings | Isolated decoder faults exist; a normal USB media route to those faults is unproven. |
| USB or phone images | libwebp CVE-2023-4863 | Older decoder code matches; checked image paths do not establish a reachable WebP input. |
| Phone projection over Wi-Fi | AirPlay CVE-2025-24132 | An isolated authenticated receiver test reached a stack-protection abort; no live trigger or code execution is established. |
| Phone projection over USB or Wi-Fi | Unassigned Android Auto certificate and short-frame parser findings | Isolated process tests show conditional certificate acceptance and a short-audio-frame crash; no established live authorization bypass or code execution. |
| USB Ethernet | Unassigned DHCP option 121 parser finding | Synthetic lab parsing shows a bounds issue; live DHCP-client activation remains unproven. |
| Phone metadata or USB content | Chromium/CEF CVE-2020-6468 and CVE-2020-16009 | Version leads only; no reachable attacker-controlled HTML or JavaScript entry point has been established. |
| Bluetooth contacts | Unassigned OPP contact-photo and path-handling findings | The relevant product path and a useful code-execution effect remain unproven. |

The shipped USB images are benign controls. They do not contain malformed filesystem structures, exploit files, or payloads for the leads above.

## Verify or rebuild

Run the tests:

~~~sh
python -m unittest discover -s tests -v
~~~

GitHub Actions runs the unit suite and read-only native disk inventory on Windows, macOS, and Linux. The writer tests use regular files; physical USB writing still needs disposable-media validation on each host operating system.

The image manifest records each uncompressed image size and SHA-256. The optional Linux-only builder at `tools/build_control_images.py` requires `mkfs.fat`, `mmd`, `mcopy`, and `mke2fs`. None of those build tools is needed to run `main.py` with the bundled images.

## License

See LICENSE.
