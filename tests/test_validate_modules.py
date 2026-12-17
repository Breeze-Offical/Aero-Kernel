import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


VALIDATOR = Path(__file__).resolve().parents[1] / "scripts" / "validate_module_dependencies.py"
STAGING_VALIDATOR = Path(__file__).resolve().parents[1] / "scripts" / "validate-modules.sh"


class ModuleDependencyValidationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.temp_path = Path(self.temp_dir.name)
        self.module_dir = self.temp_path / "lib" / "modules" / "test-release"
        self.module_dir.mkdir(parents=True)
        self.fake_bin = self.temp_path / "bin"
        self.fake_bin.mkdir()
        modinfo = self.fake_bin / "modinfo"
        modinfo.write_text(
            "#!/usr/bin/env python3\n"
            "from pathlib import Path\n"
            "import sys\n"
            "text = Path(sys.argv[-1]).read_text(encoding='utf-8')\n"
            "for line in text.splitlines():\n"
            "    if line.startswith('vermagic='):\n"
            "        print(line.partition('=')[2])\n"
            "        raise SystemExit(0)\n"
            "raise SystemExit(0)\n",
            encoding="utf-8",
        )
        modinfo.chmod(0o755)

    def tearDown(self):
        self.temp_dir.cleanup()

    def add_modules(self, *module_paths, vermagic=None):
        for module_path in module_paths:
            path = self.module_dir / module_path
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = f"vermagic={vermagic}\n" if vermagic is not None else "fixture\n"
            path.write_text(payload, encoding="utf-8")

    def run_validator(self, modules_dep, expected_release=None):
        (self.module_dir / "modules.dep").write_text(modules_dep, encoding="utf-8")
        command = [sys.executable, str(VALIDATOR), str(self.module_dir)]
        if expected_release is not None:
            command.append(expected_release)
        environment = dict(os.environ)
        environment["PATH"] = f"{self.fake_bin}:{environment.get('PATH', '')}"
        return subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
            env=environment,
        )

    def test_valid_dependency_graph(self):
        self.add_modules("kernel/core.ko.zst", "kernel/net.ko.zst")

        result = self.run_validator(
            "kernel/core.ko.zst:\n"
            "kernel/net.ko.zst: kernel/core.ko.zst\n"
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("files=2 entries=2 dependencies=1", result.stdout)
        self.assertIn("failures=0", result.stdout)

    def test_missing_module_path_and_unindexed_file(self):
        self.add_modules("kernel/core.ko")

        result = self.run_validator("kernel/missing.ko:\n")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("module file is missing: kernel/missing.ko", result.stderr)
        self.assertIn("no modules.dep entry: kernel/core.ko", result.stderr)
        self.assertIn("missing_modules=1", result.stdout)
        self.assertIn("unindexed=1", result.stdout)

    def test_missing_dependency_file(self):
        self.add_modules("kernel/net.ko")

        result = self.run_validator("kernel/net.ko: kernel/missing.ko\n")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("dependency file is missing", result.stderr)
        self.assertIn("missing_dependencies=1", result.stdout)

    def test_dependency_must_have_its_own_entry(self):
        self.add_modules("kernel/core.ko", "kernel/net.ko")

        result = self.run_validator("kernel/net.ko: kernel/core.ko\n")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("dependency has no modules.dep entry", result.stderr)
        self.assertIn("unindexed=1", result.stdout)
        self.assertIn("unresolved=1", result.stdout)

    def test_malformed_entries_and_paths(self):
        result = self.run_validator(
            "missing-separator\n"
            "../outside.ko:\n"
            "kernel/net.ko: ../outside.ko\n"
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("expected one ':' separator", result.stderr)
        self.assertIn("malformed module path", result.stderr)
        self.assertIn("malformed dependency path", result.stderr)
        self.assertIn("malformed=3", result.stdout)

    def test_duplicate_module_entries(self):
        self.add_modules("kernel/net.ko")

        result = self.run_validator(
            "kernel/net.ko:\n"
            "kernel/net.ko:\n"
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("duplicate module entry", result.stderr)
        self.assertIn("duplicates=1", result.stdout)

    def test_duplicate_dependency_reference(self):
        self.add_modules("kernel/core.ko", "kernel/net.ko")

        result = self.run_validator(
            "kernel/core.ko:\n"
            "kernel/net.ko: kernel/core.ko kernel/core.ko\n"
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("duplicate dependency reference", result.stderr)
        self.assertIn("duplicates=1", result.stdout)

    def test_module_vermagic_must_match_kernel_release(self):
        self.add_modules("kernel/core.ko", vermagic="old-release SMP mod_unload")

        result = self.run_validator("kernel/core.ko:\n", "expected-release")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("module release mismatch", result.stderr)
        self.assertIn("version_mismatches=1", result.stdout)

    def test_missing_vermagic_fails_validation(self):
        self.add_modules("kernel/core.ko")

        result = self.run_validator("kernel/core.ko:\n", "expected-release")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("module has no vermagic", result.stderr)
        self.assertIn("missing_vermagic=1", result.stdout)

    def test_matching_vermagic_passes_validation(self):
        self.add_modules("kernel/core.ko", vermagic="expected-release SMP mod_unload")

        result = self.run_validator("kernel/core.ko:\n", "expected-release")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("version_mismatches=0", result.stdout)
        self.assertIn("failures=0", result.stdout)

    def test_staging_script_rejects_other_release_trees(self):
        kernel_dir = self.temp_path / "kernel"
        kernel_dir.mkdir()
        (kernel_dir / ".config").write_text("CONFIG_MODULES=y\n", encoding="utf-8")
        module_root = self.temp_path / "staging" / "lib" / "modules"
        (module_root / "expected-release").mkdir(parents=True)
        (module_root / "stale-release").mkdir()

        make = self.fake_bin / "make"
        make.write_text(
            "#!/bin/sh\nprintf '%s\\n' expected-release\n", encoding="utf-8"
        )
        make.chmod(0o755)
        environment = dict(os.environ)
        environment["PATH"] = f"{self.fake_bin}:{environment.get('PATH', '')}"
        result = subprocess.run(
            [
                "bash",
                str(STAGING_VALIDATOR),
                str(kernel_dir),
                str(self.temp_path / "staging"),
                str(self.temp_path / "validation"),
            ],
            capture_output=True,
            text=True,
            check=False,
            env=environment,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unexpected staged module release", result.stderr)
        self.assertFalse((self.temp_path / "validation").exists())


if __name__ == "__main__":
    unittest.main()
