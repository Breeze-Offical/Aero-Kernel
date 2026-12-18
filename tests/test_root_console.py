import tempfile
import unittest
from pathlib import Path

from scripts.configure_root_console import configure_console


class RootConsolePolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.rootfs = Path(self.temp_dir.name)
        (self.rootfs / "etc").mkdir()
        (self.rootfs / "etc/inittab").write_text(
            "::sysinit:/bin/mount -t proc proc /proc\n", encoding="utf-8"
        )
        (self.rootfs / "etc/shadow").write_text(
            "root:!:0:0:99999:7:::\n", encoding="utf-8"
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_development_mode_keeps_direct_console_and_locked_password(self):
        configure_console(self.rootfs, "development")
        self.assertIn(
            "tty0::respawn:/bin/cttyhack /bin/sh",
            (self.rootfs / "etc/inittab").read_text(),
        )
        self.assertIn("# KiT console mode: development", (self.rootfs / "etc/inittab").read_text())
        self.assertEqual((self.rootfs / "etc/shadow").read_text(), "root:!:0:0:99999:7:::\n")

    def test_release_mode_requires_hash_without_mutating_rootfs(self):
        original_inittab = (self.rootfs / "etc/inittab").read_bytes()
        original_shadow = (self.rootfs / "etc/shadow").read_bytes()
        with self.assertRaisesRegex(ValueError, "requires a valid password hash"):
            configure_console(self.rootfs, "release")
        self.assertEqual((self.rootfs / "etc/inittab").read_bytes(), original_inittab)
        self.assertEqual((self.rootfs / "etc/shadow").read_bytes(), original_shadow)

    def test_release_mode_uses_login_and_sets_supplied_hash(self):
        password_hash = "$6$rounds=10000$salt$somehashedvalue"
        configure_console(self.rootfs, "release", password_hash)
        inittab = (self.rootfs / "etc/inittab").read_text()
        self.assertIn("tty0::respawn:/bin/cttyhack /bin/login", inittab)
        self.assertNotIn("/bin/sh", inittab)
        self.assertIn(f"root:{password_hash}:0:0:99999:7:::", (self.rootfs / "etc/shadow").read_text())

    def test_release_mode_rejects_malformed_hash(self):
        with self.assertRaisesRegex(ValueError, "requires a valid password hash"):
            configure_console(self.rootfs, "release", "!")
        self.assertNotIn("tty0::respawn:", (self.rootfs / "etc/inittab").read_text())


if __name__ == "__main__":
    unittest.main()
