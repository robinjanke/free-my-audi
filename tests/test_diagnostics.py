"""Focused checks for read only diagnostic data boundaries."""

from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from audi_mmi import diagnostics


class BannerChecks(unittest.TestCase):
    def setUp(self):
        plain = b"1\n0123456789ABCDEF\nIVI-test-build\nprivate-ecid\n?8ABC\n"
        self.wire = plain.hex().encode("ascii")

    def test_banner_output_omits_ecid(self):
        result = diagnostics._parse_banner(self.wire)
        self.assertEqual(result, {"build": "IVI-test-build", "sku": "?8ABC"})
        self.assertNotIn("private-ecid", repr(result))

    def test_banner_summary_only_exposes_build_and_sku(self):
        with patch.object(diagnostics, "_read_banner", return_value=self.wire):
            result = diagnostics.banner_summary("127.0.0.1", ports=(22111,))
        self.assertEqual(result[0]["status"], "ok")
        self.assertEqual(result[0]["port"], 22111)
        self.assertNotIn("private-ecid", repr(result))

    def test_bad_banner_fails_closed(self):
        with self.assertRaises(ValueError):
            diagnostics._parse_banner(b"not hex")
        with self.assertRaises(ValueError):
            diagnostics.banner_summary("localhost", ports=(0,))


class FirmwareChecks(unittest.TestCase):
    def test_elf_build_id_without_readelf(self):
        elf = bytearray(64)
        elf[:6] = b"\x7fELF\x02\x01"
        struct.pack_into("<Q", elf, 32, 64)  # Program header table offset.
        struct.pack_into("<HH", elf, 54, 56, 1)
        program = bytearray(56)
        struct.pack_into("<I", program, 0, 4)  # PT_NOTE.
        struct.pack_into("<Q", program, 8, 120)
        note = struct.pack("<III", 4, 4, 3) + b"GNU\0" + b"\x01\x02\x03\x04"
        struct.pack_into("<Q", program, 32, len(note))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.elf"
            path.write_bytes(elf + program + note)
            self.assertEqual(diagnostics._elf_build_id(path), "01020304")

    def test_sqlite_soname_fallback_and_missing_files(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            baseline, candidate = base / "baseline", base / "candidate"
            baseline_sqlite = baseline / diagnostics.SQLITE_SONAME
            candidate_sqlite = candidate / diagnostics.SQLITE_VERSIONED
            baseline_sqlite.parent.mkdir(parents=True)
            candidate_sqlite.parent.mkdir(parents=True)
            baseline_sqlite.write_bytes(b"old SQLite")
            candidate_sqlite.write_bytes(b"new SQLite")
            rows = diagnostics.compare_firmware(baseline, candidate)
            self.assertEqual(len(rows), len(diagnostics.CORE_FILES) + len(diagnostics.ROUTE_FILES))
            sqlite = next(row for row in rows if row["path"] == diagnostics.SQLITE_VERSIONED)
            self.assertEqual(sqlite["baseline_path"], diagnostics.SQLITE_SONAME)
            self.assertEqual(sqlite["candidate_path"], diagnostics.SQLITE_VERSIONED)
            self.assertEqual(sqlite["status"], "different")
            self.assertTrue(sqlite["baseline"]["sha256"])
            self.assertEqual(rows[0]["status"], "missing_both")

    def test_same_root_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                diagnostics.compare_firmware(directory, directory)


class ProvenanceReportChecks(unittest.TestCase):
    @staticmethod
    def _root(directory: Path, name: str, media: bytes, sqlite: bytes) -> Path:
        root = directory / name
        for relative, content in (
            (diagnostics.MEDIA_CHAIN_FILES[0], media),
            (diagnostics.SQLITE_VERSIONED, sqlite),
        ):
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        return root

    def test_matched_build_and_media_files_strip_banner_connection_details(self):
        banner = b"1\n0123456789ABCDEF\nBUILD-A\nprivate-ecid\n?8ABC\n".hex().encode()
        with patch.object(diagnostics, "_read_banner", return_value=banner):
            rows = diagnostics.banner_summary("private-diagnostic-host", ports=(22111,))
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            emulator = self._root(base, "emulator", b"media-a", b"sqlite-a")
            vehicle = self._root(base, "vehicle", b"media-a", b"sqlite-a")
            report = diagnostics.build_provenance_report(
                rows, emulator, "BUILD-A", vehicle, "BUILD-A"
            )
        self.assertEqual(report["banner_status"], "observed")
        self.assertEqual(report["build_status"], "matched")
        self.assertEqual(report["media_file_status"], "matched")
        self.assertNotIn("private-diagnostic-host", repr(report))
        self.assertNotIn("private-ecid", repr(report))

    def test_different_build_and_media_file_are_reported_separately(self):
        rows = [{"status": "ok", "build": "BUILD-B"}]
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            emulator = self._root(base, "emulator", b"media-a", b"sqlite-a")
            vehicle = self._root(base, "vehicle", b"media-b", b"sqlite-a")
            report = diagnostics.build_provenance_report(
                rows, emulator, "BUILD-A", vehicle, "BUILD-B"
            )
        self.assertEqual(report["build_status"], "different")
        self.assertEqual(report["media_file_status"], "different")
        self.assertEqual(
            next(row for row in report["media_files"]
                 if row["path"] == diagnostics.MEDIA_CHAIN_FILES[0])["status"],
            "different",
        )

    def test_missing_vehicle_root_keeps_file_identity_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            emulator = self._root(Path(directory), "emulator", b"media-a", b"sqlite-a")
            report = diagnostics.build_provenance_report(
                [{"status": "ok", "build": "BUILD-A"}],
                emulator, "BUILD-A", None, "BUILD-A",
            )
        self.assertEqual(report["build_status"], "matched")
        self.assertEqual(report["media_file_status"], "unknown")
        self.assertEqual(report["media_files"], [])

    def test_conflicting_or_missing_banner_keeps_build_identity_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            emulator = self._root(Path(directory), "emulator", b"media-a", b"sqlite-a")
            conflicting = diagnostics.build_provenance_report(
                [{"status": "ok", "build": "BUILD-A"},
                 {"status": "ok", "build": "BUILD-B"}],
                emulator, "BUILD-A", None, "BUILD-A",
            )
            missing = diagnostics.build_provenance_report(
                [], emulator, "BUILD-A", None, "BUILD-A"
            )
        self.assertEqual(conflicting["banner_status"], "conflicting")
        self.assertEqual(conflicting["build_status"], "unknown")
        self.assertIsNone(conflicting["observed_build"])
        self.assertEqual(missing["banner_status"], "unknown")
        self.assertEqual(missing["build_status"], "unknown")


if __name__ == "__main__":
    unittest.main()
