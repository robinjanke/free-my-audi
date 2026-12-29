"""Interactive selection checks; no physical disk is opened."""

import contextlib
import io
import unittest
from unittest import mock

from audi_mmi.cli import _prepare_usb
from audi_mmi.devices import Disk


class UsbMenuTests(unittest.TestCase):
    def setUp(self):
        self.disk = Disk(
            "/dev/sdz", "/dev/sdz", 16 * 1024 ** 3, "Control USB",
            "USB-123", "USB", True, False, ("/media/control",),
        )

    def test_wrong_confirmation_never_calls_writer(self):
        with mock.patch("audi_mmi.cli.verify_image"):
            with mock.patch("audi_mmi.cli.list_usb_disks", return_value=[self.disk]):
                with mock.patch("audi_mmi.cli.prepare_disk") as write:
                    with mock.patch("builtins.input", side_effect=["1", "1", "yes"]):
                        with contextlib.redirect_stdout(io.StringIO()):
                            _prepare_usb(dry_run=False)
                    write.assert_not_called()

    def test_exact_confirmation_passes_selected_disk_and_profile(self):
        with mock.patch("audi_mmi.cli.verify_image"):
            with mock.patch("audi_mmi.cli.list_usb_disks", return_value=[self.disk]):
                with mock.patch("audi_mmi.cli.prepare_disk") as write:
                    with mock.patch("builtins.input",
                                    side_effect=["2", "1", "ERASE /dev/sdz"]):
                        with contextlib.redirect_stdout(io.StringIO()):
                            _prepare_usb(dry_run=True)
                    args, kwargs = write.call_args
                    self.assertIs(args[0], self.disk)
                    self.assertEqual(args[1].key, "ext4")
                    self.assertEqual(args[2], "ERASE /dev/sdz")
                    self.assertTrue(kwargs["dry_run"])


if __name__ == "__main__":
    unittest.main()
