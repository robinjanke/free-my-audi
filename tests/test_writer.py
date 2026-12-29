"""Guard checks for the destructive USB image writer."""

import hashlib
import lzma
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from audi_mmi.devices import Disk
from audi_mmi.images import ImageProfile
from audi_mmi.writer import (
    DiskWriteError, _windows_volume_path, expected_confirmation,
    prepare_disk, write_and_verify,
)


class WriterTests(unittest.TestCase):
    def setUp(self):
        self.disk = Disk(
            identifier="/dev/sdz", raw_path="/dev/sdz",
            size_bytes=4 * 1024 * 1024, model="Test USB", serial="USB-123",
            bus="USB", removable=True, system_disk=False, mountpoints=(),
        )

    def _fixture(self, root: Path) -> tuple[ImageProfile, bytes]:
        data = b"CONTROL" + bytes(1024 * 1024 - len(b"CONTROL"))
        (root / "test.img.xz").write_bytes(lzma.compress(data))
        profile = ImageProfile(
            key="test", filename="test.img.xz", filesystem="ext4",
            label="TEST", image_size=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
        )
        return profile, data

    def test_exact_confirmation_is_required_before_any_disk_operation(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            profile, _ = self._fixture(Path(temp_dir))
            with mock.patch("audi_mmi.images.ASSET_DIR", Path(temp_dir)):
                with mock.patch("audi_mmi.writer.revalidate_disk") as revalidate:
                    with self.assertRaisesRegex(DiskWriteError, "Confirmation"):
                        prepare_disk(self.disk, profile, "yes", dry_run=True)
                    revalidate.assert_not_called()

    def test_dry_run_revalidates_but_never_opens_disk(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            profile, _ = self._fixture(Path(temp_dir))
            with mock.patch("audi_mmi.images.ASSET_DIR", Path(temp_dir)):
                with mock.patch("audi_mmi.writer.revalidate_disk", return_value=self.disk):
                    with mock.patch("audi_mmi.writer._open_raw_disk") as opener:
                        prepare_disk(self.disk, profile, expected_confirmation(self.disk),
                                     dry_run=True)
                        opener.assert_not_called()

    def test_changed_disk_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            profile, _ = self._fixture(Path(temp_dir))
            changed = Disk(
                self.disk.identifier, self.disk.raw_path, self.disk.size_bytes,
                self.disk.model, "different serial", self.disk.bus, True, False, (),
            )
            with mock.patch("audi_mmi.images.ASSET_DIR", Path(temp_dir)):
                with mock.patch("audi_mmi.writer.revalidate_disk", return_value=changed):
                    with self.assertRaisesRegex(DiskWriteError, "changed"):
                        prepare_disk(self.disk, profile, expected_confirmation(self.disk),
                                     dry_run=True)

    def test_unmount_uses_fresh_mountpaths(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            profile, _ = self._fixture(Path(temp_dir))
            selected = Disk(
                self.disk.identifier, self.disk.raw_path, self.disk.size_bytes,
                self.disk.model, self.disk.serial, self.disk.bus, True, False,
                ("/media/old",),
            )
            current = Disk(
                self.disk.identifier, self.disk.raw_path, self.disk.size_bytes,
                self.disk.model, self.disk.serial, self.disk.bus, True, False,
                ("/media/current",),
            )
            with mock.patch("audi_mmi.images.ASSET_DIR", Path(temp_dir)):
                with mock.patch("audi_mmi.writer.sys.platform", "linux"):
                    with mock.patch("audi_mmi.writer.revalidate_disk", return_value=current):
                        with mock.patch("audi_mmi.writer._require_elevation"):
                            with mock.patch("audi_mmi.writer._unmount_unix",
                                            side_effect=DiskWriteError("stop before write")) as unmount:
                                with self.assertRaisesRegex(DiskWriteError, "stop before write"):
                                    prepare_disk(selected, profile, expected_confirmation(selected))
                                self.assertEqual(unmount.call_args.args[0].mountpoints,
                                                 ("/media/current",))

    def test_new_mount_before_write_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            profile, _ = self._fixture(Path(temp_dir))
            mounted = Disk(
                self.disk.identifier, self.disk.raw_path, self.disk.size_bytes,
                self.disk.model, self.disk.serial, self.disk.bus, True, False,
                ("/media/new",),
            )
            with mock.patch("audi_mmi.images.ASSET_DIR", Path(temp_dir)):
                with mock.patch("audi_mmi.writer.sys.platform", "linux"):
                    with mock.patch("audi_mmi.writer.revalidate_disk",
                                    side_effect=[self.disk, self.disk, mounted]):
                        with mock.patch("audi_mmi.writer._require_elevation"):
                            with mock.patch("audi_mmi.writer._unmount_unix"):
                                with mock.patch("audi_mmi.writer._open_raw_disk",
                                                return_value=mock.MagicMock()):
                                    with mock.patch("audi_mmi.writer.write_and_verify") as write:
                                        with self.assertRaisesRegex(DiskWriteError, "mounted again"):
                                            prepare_disk(
                                                self.disk, profile, expected_confirmation(self.disk),
                                            )
                                        write.assert_not_called()

    def test_windows_new_volume_after_lock_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            profile, _ = self._fixture(Path(temp_dir))
            selected = Disk(
                self.disk.identifier, self.disk.raw_path, self.disk.size_bytes,
                self.disk.model, self.disk.serial, self.disk.bus, True, False,
                ("E:\\",),
            )
            changed_paths = Disk(
                self.disk.identifier, self.disk.raw_path, self.disk.size_bytes,
                self.disk.model, self.disk.serial, self.disk.bus, True, False,
                ("F:\\",),
            )
            with mock.patch("audi_mmi.images.ASSET_DIR", Path(temp_dir)):
                with mock.patch("audi_mmi.writer.sys.platform", "win32"):
                    with mock.patch("audi_mmi.writer.revalidate_disk",
                                    side_effect=[selected, selected, changed_paths]):
                        with mock.patch("audi_mmi.writer._require_elevation"):
                            with mock.patch("audi_mmi.writer._open_raw_disk",
                                            return_value=mock.MagicMock()):
                                with mock.patch("audi_mmi.writer.write_and_verify") as write:
                                    with self.assertRaisesRegex(DiskWriteError, "new volume"):
                                        prepare_disk(
                                            selected, profile, expected_confirmation(selected),
                                        )
                                    write.assert_not_called()

    def test_file_backed_write_clears_old_metadata_and_verifies(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            profile, data = self._fixture(root)
            fake_disk = root / "fake-disk.img"
            fake_disk.write_bytes(b"X" * self.disk.size_bytes)
            with mock.patch("audi_mmi.images.ASSET_DIR", root):
                with fake_disk.open("r+b", buffering=0) as stream:
                    write_and_verify(stream, profile, self.disk.size_bytes)
            with fake_disk.open("rb") as stream:
                self.assertEqual(stream.read(len(data)), data)
                stream.seek(-1024 * 1024, 2)
                self.assertEqual(stream.read(), bytes(1024 * 1024))

    def test_windows_volume_paths_are_restricted(self):
        self.assertEqual(_windows_volume_path("E:\\"), r"\\.\E:")
        self.assertEqual(_windows_volume_path("e:"), r"\\.\E:")
        with self.assertRaises(DiskWriteError):
            _windows_volume_path("C:\\Windows")


if __name__ == "__main__":
    unittest.main()
