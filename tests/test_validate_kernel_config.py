import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
VALIDATOR = ROOT / "scripts/validate-kernel-config.sh"


class KernelConfigValidatorTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base = Path(self.temp_dir.name)
        self.kernel = self.base / "linux"
        self.kernel.mkdir()
        (self.kernel / "Makefile").write_text("fixture\n", encoding="utf-8")
        self.existing_config = b"# developer config; preserve exactly\nCONFIG_LOCAL=y\n"
        (self.kernel / ".config").write_bytes(self.existing_config)
        self.fake_bin = self.base / "bin"
        self.fake_bin.mkdir()
        self.fake_make = self.fake_bin / "make"
        self.fake_make.write_text(
            """#!/usr/bin/env python3
import os
from pathlib import Path
import sys
args = sys.argv[1:]
out = next((Path(arg[2:]) for arg in args if arg.startswith("O=")), None)
if out is None:
    raise SystemExit("validator failed to pass an out-of-tree directory")
out.mkdir(parents=True, exist_ok=True)
action = args[-1]
if os.environ.get("MAKE_FAIL") == action:
    raise SystemExit(8)
if action == "defconfig":
    (out / ".config").write_text("default config\\\\n", encoding="utf-8")
elif action == "savedefconfig":
    (out / "defconfig").write_text((out / ".config").read_text(encoding="utf-8"), encoding="utf-8")
""",
            encoding="utf-8",
        )
        self.fake_make.chmod(0o755)
        self.tmp_root = self.base / "temporary"
        self.tmp_root.mkdir()

    def tearDown(self):
        self.temp_dir.cleanup()

    def run_validator(self, *, fail_action=None):
        environment = dict(os.environ)
        environment["PATH"] = f"{self.fake_bin}:{environment.get('PATH', '')}"
        environment["TMPDIR"] = str(self.tmp_root)
        if fail_action:
            environment["MAKE_FAIL"] = fail_action
        return subprocess.run(
            ["bash", str(VALIDATOR), str(self.kernel)],
            capture_output=True,
            text=True,
            check=False,
            env=environment,
        )

    def test_existing_config_and_generated_files_are_preserved(self):
        result = self.run_validator()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.kernel / ".config").read_bytes(), self.existing_config)
        self.assertFalse((self.kernel / "defconfig").exists())
        self.assertEqual(list(self.tmp_root.iterdir()), [])

    def test_failure_cleans_only_temporary_output(self):
        result = self.run_validator(fail_action="olddefconfig")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.kernel / ".config").read_bytes(), self.existing_config)
        self.assertFalse((self.kernel / "defconfig").exists())
        self.assertEqual(list(self.tmp_root.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
