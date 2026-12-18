import tempfile
import unittest
from pathlib import Path

from scripts.stage_rootfs import stage_rootfs


class RootfsStagingTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base = Path(self.temp_dir.name)
        self.source = self.base / "rootfs"
        self.source.mkdir()
        (self.source / "etc").mkdir()
        (self.source / "etc" / "hostname").write_text("kit\n", encoding="utf-8")

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_refuses_unverified_mbedtls_binary(self):
        binary = self.source / "bin" / "mbedtls-test-musl"
        binary.parent.mkdir()
        binary.write_bytes(b"unverified binary fixture")

        destination = self.base / "staged"
        with self.assertRaisesRegex(ValueError, "bin/mbedtls-test-musl"):
            stage_rootfs(self.source, destination)

        self.assertFalse(destination.exists())

    def test_refuses_unverified_ca_bundle(self):
        certificate = (
            self.source
            / "etc"
            / "pki"
            / "ca-trust"
            / "extracted"
            / "pem"
            / "tls-ca-bundle.pem"
        )
        certificate.parent.mkdir(parents=True)
        certificate.write_text("unverified certificate fixture", encoding="utf-8")
        destination = self.base / "staged"

        with self.assertRaisesRegex(
            ValueError, "etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem"
        ):
            stage_rootfs(self.source, destination)

        self.assertFalse(destination.exists())

    def test_refuses_any_rootfs_module_content_without_provenance(self):
        module = self.source / "lib" / "modules" / "stale-release" / "stale.ko"
        module.parent.mkdir(parents=True)
        module.write_bytes(b"local module fixture")
        destination = self.base / "staged"

        with self.assertRaisesRegex(ValueError, "without verified build provenance"):
            stage_rootfs(self.source, destination)

        self.assertFalse(destination.exists())

    def test_refuses_rootfs_module_directory_symlink(self):
        module_directory = self.source / "lib" / "modules"
        module_directory.parent.mkdir(parents=True)
        module_directory.symlink_to(
            self.base / "external-modules", target_is_directory=True
        )

        with self.assertRaisesRegex(ValueError, "through a symlink"):
            stage_rootfs(self.source, self.base / "staged")

    def test_preserves_nonblocked_symlinks(self):
        (self.source / "bin").mkdir()
        (self.source / "bin" / "sh").symlink_to("busybox")
        destination = self.base / "staged"

        stage_rootfs(self.source, destination)

        self.assertTrue((destination / "bin" / "sh").is_symlink())
        self.assertEqual((destination / "bin" / "sh").readlink(), Path("busybox"))

    def test_stages_executable_modprobe_wrapper(self):
        wrapper = self.source / "sbin" / "modprobe"
        wrapper.parent.mkdir()
        wrapper.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        wrapper.chmod(0o755)
        destination = self.base / "staged"

        stage_rootfs(self.source, destination)

        staged_wrapper = destination / "sbin" / "modprobe"
        self.assertEqual(staged_wrapper.read_text(), "#!/bin/sh\nexit 0\n")
        self.assertTrue(staged_wrapper.stat().st_mode & 0o111)


if __name__ == "__main__":
    unittest.main()
