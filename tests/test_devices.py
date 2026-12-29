"""Inventory tests use synthetic OS responses and never access real disks."""

import unittest
from unittest.mock import patch

from audi_mmi import devices


class LinuxInventoryTests(unittest.TestCase):
    def test_selects_usb_removable_disk_and_collects_partition_mounts(self):
        response = {"blockdevices": [
            {"type": "disk", "path": "/dev/sda", "size": 1000000000,
             "model": "Internal SSD", "tran": "sata", "rm": False,
             "children": [{"mountpoints": ["/"]}]},
            {"type": "disk", "path": "/dev/sdb", "size": 64000000,
             "model": "Flash Drive", "vendor": "Example", "serial": "USB-123",
             "tran": "usb", "rm": True, "ro": False,
             "children": [{"mountpoints": ["/media/usb"]}]},
            {"type": "disk", "path": "/dev/sdc", "size": 64000000,
             "model": "Boot USB", "tran": "usb", "rm": True, "ro": False,
             "children": [{"mountpoints": ["/"]}]},
        ]}
        with patch.object(devices, "_json_command", return_value=response):
            found = devices._linux_disks()
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].identifier, "/dev/sdb")
        self.assertEqual(found[0].mountpoints, ("/media/usb",))


class MacInventoryTests(unittest.TestCase):
    def test_requires_usb_external_whole_disk(self):
        listing = {"AllDisksAndPartitions": [
            {"DeviceIdentifier": "disk0", "Partitions": [{"MountPoint": "/"}]},
            {"DeviceIdentifier": "disk3", "Partitions": [{"MountPoint": "/Volumes/Control"}]},
        ]}
        system = {"WholeDisk": True, "DeviceIdentifier": "disk0", "DeviceNode": "/dev/disk0",
                  "TotalSize": 500000000, "BusProtocol": "PCI", "Internal": True,
                  "RemovableMedia": False, "MediaName": "Internal"}
        usb = {"WholeDisk": True, "DeviceIdentifier": "disk3", "DeviceNode": "/dev/disk3",
               "TotalSize": 64000000, "BusProtocol": "USB", "Internal": False,
               "Ejectable": True, "MediaName": "Example USB"}
        with patch.object(devices, "_plist_command", side_effect=[listing, system, usb]):
            found = devices._mac_disks()
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].identifier, "/dev/disk3")
        self.assertEqual(found[0].raw_path, "/dev/rdisk3")
        self.assertEqual(found[0].mountpoints, ("/Volumes/Control",))

    def test_excludes_apfs_physical_store_with_root_on_synthesized_disk(self):
        listing = {"AllDisksAndPartitions": [
            {"DeviceIdentifier": "disk3", "Partitions": [
                {"DeviceIdentifier": "disk3s2", "Content": "Apple_APFS",
                 "APFSContainerReference": "disk4"}]},
            {"DeviceIdentifier": "disk4", "Partitions": [
                {"DeviceIdentifier": "disk4s1", "MountPoint": "/"}]},
        ]}
        physical = {"WholeDisk": True, "DeviceIdentifier": "disk3", "DeviceNode": "/dev/disk3",
                    "TotalSize": 64000000, "BusProtocol": "USB", "Internal": False,
                    "Ejectable": True, "MediaName": "USB APFS"}
        synthesized = {"WholeDisk": True, "DeviceIdentifier": "disk4", "DeviceNode": "/dev/disk4",
                       "TotalSize": 64000000, "BusProtocol": "Virtual", "Internal": False,
                       "Ejectable": False, "MediaName": "APFS Container"}
        with patch.object(devices, "_plist_command", side_effect=[listing, physical, synthesized]):
            self.assertEqual(devices._mac_disks(), [])

    def test_excludes_corestorage_partition(self):
        self.assertTrue(devices._mac_has_container({"Partitions": [
            {"Content": "Apple_CoreStorage"}]}))


class WindowsInventoryTests(unittest.TestCase):
    def test_filters_system_disk_and_chooses_one_path_per_partition(self):
        self.assertIn("-Depth 8", devices._WINDOWS_INVENTORY)
        guid = "\\\\?\\Volume{12345678-1234-1234-1234-123456789abc}\\"
        response = [
            {"Number": 0, "BusType": "USB", "Size": 64000000, "Model": "Boot USB",
             "Serial": "BOOT", "MediaType": "Removable Media", "IsBoot": True,
             "Partitions": []},
            {"Number": 4, "BusType": "USB", "Size": 64000000, "Model": "Flash Drive",
             "Serial": "USB-456", "MediaType": "Removable Media", "IsBoot": False,
             "IsSystem": False, "IsReadOnly": False, "IsOffline": False,
             "Partitions": [{"AccessPaths": ["E:\\", guid]},
                            {"AccessPaths": ["F:\\"]}]},
        ]
        with patch.object(devices, "_json_command", return_value=response):
            found = devices._windows_disks()
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].identifier, r"\\.\PhysicalDrive4")
        self.assertEqual(found[0].mountpoints, (guid, "F:\\"))

    def test_partition_query_failure_excludes_disk(self):
        response = [{"Number": 4, "BusType": "USB", "Size": 64000000,
                     "Model": "Flash Drive", "Serial": "USB-456",
                     "MediaType": "Removable Media", "PartitionQueryFailed": True,
                     "Partitions": []}]
        with patch.object(devices, "_json_command", return_value=response):
            self.assertEqual(devices._windows_disks(), [])

    def test_unrepresentable_partition_path_excludes_disk(self):
        response = [{"Number": 4, "BusType": "USB", "Size": 64000000,
                     "Model": "Flash Drive", "Serial": "USB-456",
                     "MediaType": "Removable Media", "PartitionQueryFailed": False,
                     "Partitions": [{"AccessPaths": ["C:\\Mount\\usb\\"]}]}]
        with patch.object(devices, "_json_command", return_value=response):
            self.assertEqual(devices._windows_disks(), [])

    def test_system_drive_alias_excludes_disk_even_if_guid_preferred(self):
        response = [{"Number": 4, "BusType": "USB", "Size": 64000000,
                     "Model": "Flash Drive", "Serial": "USB-456",
                     "MediaType": "Removable Media", "IsBoot": False, "IsSystem": False,
                     "Partitions": [{"AccessPaths": ["C:\\",
                         "\\\\?\\Volume{12345678-1234-1234-1234-123456789abc}\\"]}]}]
        with patch.object(devices, "_json_command", return_value=response):
            self.assertEqual(devices._windows_disks(), [])


class RevalidationTests(unittest.TestCase):
    def test_duplicate_physical_signatures_fail_closed(self):
        disks = [
            devices.Disk("/dev/sdb", "/dev/sdb", 64000000, "USB", "", "USB", True, False, ()),
            devices.Disk("/dev/sdc", "/dev/sdc", 64000000, "USB", "", "USB", True, False, ()),
        ]
        with patch.object(devices.platform, "system", return_value="Linux"):
            with patch.object(devices, "_linux_disks", return_value=disks):
                with self.assertRaises(devices.DeviceDiscoveryError):
                    devices.list_usb_disks()

    def test_rejects_replaced_disk(self):
        selected = devices.Disk("/dev/sdb", "/dev/sdb", 64000000, "USB", "A", "USB", True, False, ())
        changed = devices.Disk("/dev/sdb", "/dev/sdb", 128000000, "USB", "A", "USB", True, False, ())
        with patch.object(devices, "list_usb_disks", return_value=[changed]):
            with self.assertRaises(devices.DiskChangedError):
                devices.revalidate_disk(selected)

    def test_mount_change_does_not_change_physical_identity(self):
        selected = devices.Disk("/dev/sdb", "/dev/sdb", 64000000, "USB", "A", "USB", True, False, ("/media/a",))
        unmounted = devices.Disk("/dev/sdb", "/dev/sdb", 64000000, "USB", "A", "USB", True, False, ())
        with patch.object(devices, "list_usb_disks", return_value=[unmounted]):
            self.assertEqual(devices.revalidate_disk(selected), unmounted)


if __name__ == "__main__":
    unittest.main()
