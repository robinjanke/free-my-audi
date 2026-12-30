"""Integrity checks for the shipped USB images."""

import hashlib
import json
import lzma
from pathlib import Path
import struct
import unittest


ASSETS = Path(__file__).resolve().parents[1] / "assets"


class ImageIntegrityTests(unittest.TestCase):
    def test_control_images(self) -> None:
        profiles = json.loads((ASSETS / "manifest.json").read_text(encoding="utf-8"))
        wav = (ASSETS / "control.wav").read_bytes()
        self.assertEqual(set(profiles), {"fat32", "ext4", "sql_selection"})

        for name, profile in profiles.items():
            with self.subTest(profile=name):
                path = (ASSETS / profile["filename"]).resolve()
                self.assertEqual(path.parent, ASSETS.resolve())
                image = lzma.open(path, "rb").read()
                self.assertEqual(len(image), profile["image_size"])
                self.assertEqual(hashlib.sha256(image).hexdigest(), profile["sha256"])
                self.assertEqual(hashlib.sha256(wav).hexdigest(), profile["control_wav_sha256"])

                self.assertEqual(image[510:512], b"\x55\xaa")
                start = struct.unpack_from("<I", image, 454)[0] * 512
                length = struct.unpack_from("<I", image, 458)[0] * 512
                self.assertEqual(start, profile["partition_offset_bytes"])
                self.assertEqual(start + length, len(image))
                self.assertIn(wav, image[start:start + length])

                if name == "fat32":
                    self.assertEqual(image[450], 0x0C)
                    self.assertEqual(image[start + 82:start + 90], b"FAT32   ")
                else:
                    self.assertEqual(image[450], 0x83)
                    self.assertEqual(image[start + 1024 + 56:start + 1024 + 58], b"\x53\xef")
                    if name == "sql_selection":
                        for item in (profile["reference_folder"].split("/")[-1],
                                     profile["candidate_folder"].split("/")[-1],
                                     "reference-track.wav", "candidate-track.wav"):
                            self.assertIn(item.encode("utf-8"), image[start:start + length])


if __name__ == "__main__":
    unittest.main()
