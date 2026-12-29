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


if __name__ == "__main__":
    unittest.main()
