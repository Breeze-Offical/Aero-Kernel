import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


VALIDATOR = Path(__file__).resolve().parents[1] / "scripts" / "validate_module_dependencies.py"


class ModuleDependencyValidationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.module_dir = Path(self.temp_dir.name) / "lib" / "modules" / "test-release"
        self.module_dir.mkdir(parents=True)

    def tearDown(self):
        self.temp_dir.cleanup()

    def add_modules(self, *module_paths):
        for module_path in module_paths:
            path = self.module_dir / module_path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"synthetic module fixture")

    def run_validator(self, modules_dep):
        (self.module_dir / "modules.dep").write_text(modules_dep, encoding="utf-8")
        return subprocess.run(
            [sys.executable, str(VALIDATOR), str(self.module_dir)],
            capture_output=True,
            text=True,
            check=False,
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


if __name__ == "__main__":
    unittest.main()
