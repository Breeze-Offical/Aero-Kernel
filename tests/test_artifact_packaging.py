import io
import tarfile
import tempfile
import unittest
from pathlib import Path

from scripts.artifact_packaging import (
    normalize_archive_path,
    validate_tar_members,
    verify_checksum_manifest,
    write_checksum_manifest,
    write_deterministic_archive,
)


class ArtifactPackagingTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name) / "artifact"
        (self.root / "boot").mkdir(parents=True)
        (self.root / "boot/kernel").write_bytes(b"kernel fixture")

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_deterministic_archive_and_complete_manifest(self):
        write_checksum_manifest(self.root)
        manifest = verify_checksum_manifest(self.root)
        self.assertEqual(set(manifest), {"boot/kernel"})

        first = Path(self.temp_dir.name) / "first.tar.gz"
        second = Path(self.temp_dir.name) / "second.tar.gz"
        write_deterministic_archive(self.root, first)
        write_deterministic_archive(self.root, second)
        self.assertEqual(first.read_bytes(), second.read_bytes())

    def test_manifest_detects_missing_or_changed_file(self):
        write_checksum_manifest(self.root)
        (self.root / "boot/kernel").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            verify_checksum_manifest(self.root)

    def test_packaging_rejects_symlink(self):
        (self.root / "modules").mkdir()
        (self.root / "modules/build").symlink_to("/runner/kernel")
        with self.assertRaisesRegex(ValueError, "symlink"):
            write_checksum_manifest(self.root)

    def test_path_normalization_rejects_absolute_and_traversal(self):
        for value in ("/etc/passwd", "../outside", "modules/../../outside", "a\\b"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                normalize_archive_path(value)

    def test_tar_validator_rejects_unsafe_member_and_symlink(self):
        for name, kind in (
            ("../outside", "file"),
            ("/tmp/outside", "file"),
            ("modules/link", "symlink"),
        ):
            archive_path = Path(self.temp_dir.name) / f"{kind}-{abs(hash(name))}.tar"
            with tarfile.open(archive_path, "w") as archive:
                info = tarfile.TarInfo(name)
                if kind == "symlink":
                    info.type = tarfile.SYMTYPE
                    info.linkname = "/tmp/outside"
                    archive.addfile(info)
                else:
                    info.size = 1
                    archive.addfile(info, io.BytesIO(b"x"))
            with tarfile.open(archive_path) as archive:
                with self.subTest(name=name), self.assertRaises(ValueError):
                    validate_tar_members(archive)

    def test_tar_validator_allows_only_explicit_legacy_build_symlink(self):
        archive_path = Path(self.temp_dir.name) / "legacy.tar"
        with tarfile.open(archive_path, "w") as archive:
            info = tarfile.TarInfo("modules/6.18.65-KiT+/build")
            info.type = tarfile.SYMTYPE
            info.linkname = "/home/runner/work/KiT-KERNEL/kernel/source/linux"
            archive.addfile(info)
        with tarfile.open(archive_path) as archive:
            with self.assertRaises(ValueError):
                validate_tar_members(archive)
        with tarfile.open(archive_path) as archive:
            _, legacy_links = validate_tar_members(
                archive, allow_legacy_build_symlink=True
            )
        self.assertEqual(legacy_links, ["modules/6.18.65-KiT+/build"])


if __name__ == "__main__":
    unittest.main()
