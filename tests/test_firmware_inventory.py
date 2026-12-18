import json
from pathlib import Path
import tempfile
import unittest

from scripts.generate_firmware_inventory import (
    build_inventory,
    parse_builtin_modinfo,
    validate_firmware_path,
    write_inventory,
)


class FirmwareInventoryTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base = Path(self.temp_dir.name)
        self.module_dir = self.base / "modules"
        self.module_dir.mkdir()
        self.fake_bin = self.base / "bin"
        self.fake_bin.mkdir()
        self.modinfo = self.fake_bin / "modinfo"
        self.modinfo.write_text(
            """#!/usr/bin/env python3
from pathlib import Path
import sys
for line in Path(sys.argv[-1]).read_text(encoding="utf-8").splitlines():
    if line.startswith("firmware="):
        print(line.partition("=")[2])
""",
            encoding="utf-8",
        )
        self.modinfo.chmod(0o755)
        self.firmware_root = self.base / "firmware"
        self.firmware_root.mkdir()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_builtin_and_modular_references_are_deduplicated_and_attributed(self):
        (self.module_dir / "modules.builtin.modinfo").write_bytes(
            b"demo_builtin.firmware=shared.bin\0"
            b"demo_builtin.firmware=missing.bin\0"
            b"demo_builtin.firmware=shared.bin\0"
        )
        module = self.module_dir / "kernel/drivers/net/demo.ko"
        module.parent.mkdir(parents=True)
        module.write_text(
            "firmware=shared.bin\nfirmware=module-only.bin\n", encoding="utf-8"
        )
        (self.firmware_root / "shared.bin").write_bytes(b"fixture")

        inventory = build_inventory(
            self.module_dir,
            self.firmware_root,
            modinfo_command=str(self.modinfo),
        )
        entries = {entry["path"]: entry for entry in inventory["firmware"]}
        self.assertEqual(set(entries), {"shared.bin", "missing.bin", "module-only.bin"})
        self.assertEqual(entries["shared.bin"]["status"], "present")
        self.assertEqual(entries["missing.bin"]["status"], "missing")
        self.assertEqual(entries["module-only.bin"]["status"], "missing")
        self.assertEqual(
            entries["shared.bin"]["drivers"],
            [
                {"type": "built-in", "name": "demo_builtin"},
                {"type": "module", "name": "kernel/drivers/net/demo.ko"},
            ],
        )
        self.assertIn("no legal or distribution classification", inventory["scope"])

    def test_inventory_json_is_written_and_missing_count_is_reported(self):
        (self.module_dir / "modules.builtin.modinfo").write_bytes(
            b"builtin.firmware=missing.bin\0"
        )
        output = self.base / "validation/firmware-required.json"
        total, missing = write_inventory(
            self.module_dir,
            output,
            self.firmware_root,
            modinfo_command=str(self.modinfo),
        )
        self.assertEqual((total, missing), (1, 1))
        self.assertEqual(json.loads(output.read_text())["firmware"][0]["status"], "missing")

    def test_unsafe_firmware_paths_are_rejected(self):
        for path in ("../outside.bin", "/etc/passwd", "a\\b", "a//b"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                validate_firmware_path(path)

    def test_modinfo_failure_is_not_silently_ignored(self):
        (self.module_dir / "modules.builtin.modinfo").write_bytes(b"")
        module = self.module_dir / "broken.ko"
        module.write_bytes(b"broken")
        failing_modinfo = self.fake_bin / "failing-modinfo"
        failing_modinfo.write_text("#!/bin/sh\nexit 3\n", encoding="utf-8")
        failing_modinfo.chmod(0o755)
        with self.assertRaisesRegex(RuntimeError, "modinfo failed"):
            build_inventory(
                self.module_dir,
                self.firmware_root,
                modinfo_command=str(failing_modinfo),
            )


if __name__ == "__main__":
    unittest.main()
