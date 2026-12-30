"""Read and validate the bundled whole-disk USB image manifest."""

from dataclasses import dataclass
from pathlib import Path
import hashlib
import json
import lzma
import re


ASSET_DIR = Path(__file__).resolve().parent.parent / "assets"
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
CHUNK_SIZE = 1024 * 1024


@dataclass(frozen=True)
class ImageProfile:
    key: str
    filename: str
    filesystem: str
    label: str
    image_size: int
    sha256: str

    @property
    def path(self) -> Path:
        return ASSET_DIR / self.filename


def load_profiles() -> dict[str, ImageProfile]:
    manifest_path = ASSET_DIR / "manifest.json"
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Invalid image manifest")
    profiles: dict[str, ImageProfile] = {}
    for key in ("fat32", "ext4", "sql_selection"):
        entry = payload.get(key)
        if not isinstance(entry, dict):
            raise ValueError(f"Missing {key} image profile")
        filename = entry.get("filename")
        image_size = entry.get("image_size")
        sha256 = entry.get("sha256")
        label = entry.get("label")
        filesystem = entry.get("filesystem")
        if (not isinstance(filename, str)
                or Path(filename).name != filename
                or not filename.endswith(".img.xz")
                or not isinstance(image_size, int)
                or image_size <= 0
                or image_size % 512
                or not isinstance(sha256, str)
                or not SHA256.fullmatch(sha256)
                or not isinstance(label, str)
                or not isinstance(filesystem, str)):
            raise ValueError(f"Invalid {key} image profile")
        profiles[key] = ImageProfile(
            key=key, filename=filename, filesystem=filesystem,
            label=label, image_size=image_size, sha256=sha256,
        )
    return profiles


def verify_image(profile: ImageProfile) -> None:
    """Verify every decompressed byte before any physical disk is opened."""
    digest = hashlib.sha256()
    total = 0
    with lzma.open(profile.path, "rb") as source:
        while chunk := source.read(CHUNK_SIZE):
            total += len(chunk)
            if total > profile.image_size:
                raise ValueError(f"{profile.key} image exceeds declared size")
            digest.update(chunk)
    if total != profile.image_size or digest.hexdigest() != profile.sha256:
        raise ValueError(f"{profile.key} image failed size or SHA-256 verification")
