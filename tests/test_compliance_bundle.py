import csv
import hashlib
import io
import json
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts import generate_compliance_bundle as compliance


class ComplianceBundleTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base = Path(self.temp_dir.name)
        self.project = self.base / "project"
        self.project.mkdir()
        self._write_project_file("LICENSE", "GPL-2.0 test license\n")
        self._write_project_file("README.md", "KiT test source\n")
        self._write_project_file("scripts/build.sh", "echo test\n")
        self._write_project_file(
            "kernel/source/linux/COPYING", "submodule fixture"
        )
        self._git("init", "--quiet")
        self._git("config", "user.name", "Compliance Test")
        self._git("config", "user.email", "compliance@example.invalid")
        self._git("add", ".")
        self._git("commit", "--quiet", "-m", "fixture")

        self.upstream_archive = self.base / "busybox-1.37.0.tar.bz2"
        self.upstream_archive.write_bytes(b"upstream archive fixture")
        self.upstream_sha256 = hashlib.sha256(
            self.upstream_archive.read_bytes()
        ).hexdigest()

        self.busybox_source_archive = self.base / "busybox-patched.tar.gz"
        with tarfile.open(self.busybox_source_archive, mode="w:gz") as source:
            self._add_tar_file(source, "LICENSE", "BusyBox GPLv2 license\n")
            self._add_tar_file(source, ".config", "CONFIG_STATIC=y\n")
            self._add_tar_file(source, "Makefile", "source fixture\n")

        self.output = self.base / "compliance"

    def tearDown(self):
        self.temp_dir.cleanup()

    def _write_project_file(self, relative_path, content):
        path = self.project / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def _git(self, *args):
        subprocess.run(
            ["git", "-C", str(self.project), *args],
            check=True,
            capture_output=True,
            text=True,
        )

    @staticmethod
    def _add_tar_file(archive, name, content):
        data = content.encode("utf-8")
        info = tarfile.TarInfo(name)
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))

    def test_inventory_and_source_bundle_mark_unknown_assets_blocked(self):
        components = compliance.generate(
            project_root=self.project,
            output_dir=self.output,
            profile="busybox",
            busybox_source_archive=self.busybox_source_archive,
            busybox_upstream_archive=self.upstream_archive,
            busybox_version="1.37.0",
            busybox_upstream_sha256=self.upstream_sha256,
        )

        kit_source = next(
            self.output.glob("corresponding-source/kit-source-*.tar")
        )
        with tarfile.open(kit_source) as archive:
            names = set(archive.getnames())
        self.assertIn("README.md", names)
        self.assertIn("scripts/build.sh", names)
        self.assertNotIn("rootfs/bin/mbedtls-test-musl", names)
        self.assertNotIn(
            "rootfs/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem", names
        )
        self.assertFalse(any(name.startswith("kernel/source/linux/") for name in names))

        by_name = {item["component"]: item for item in components}
        self.assertEqual(by_name["Mbed TLS static test binary"]["distribution_status"], "BLOCKED")
        self.assertEqual(by_name["CA trust bundle"]["distribution_status"], "BLOCKED")
        self.assertEqual(by_name["BusyBox"]["version"], "1.37.0")
        self.assertEqual(
            by_name["BusyBox"]["source_revision"],
            f"upstream archive SHA-256 {self.upstream_sha256}",
        )
        self.assertIn("MIT", by_name["musl libc linked into blocked HTTPS test"]["license"])
        self.assertTrue((self.output / "licenses/KiT-GPL-2.0.txt").is_file())
        self.assertTrue((self.output / "licenses/busybox/BusyBox-LICENSE").is_file())
        self.assertTrue((self.output / "EXCLUDED-FROM-SOURCE.txt").is_file())
        self.assertTrue((self.output / "SOURCE-DELIVERY.txt").is_file())

        with (self.output / "third-party-license-inventory.csv").open(
            newline="", encoding="utf-8"
        ) as inventory:
            csv_rows = list(csv.DictReader(inventory))
        json_rows = json.loads(
            (self.output / "third-party-license-inventory.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(csv_rows, json_rows)
        self.assertEqual(
            next(row for row in csv_rows if row["component"] == "Mbed TLS static test binary")[
                "distribution_status"
            ],
            "BLOCKED",
        )

    def test_upstream_busybox_hash_must_match_source_archive(self):
        with self.assertRaisesRegex(ValueError, "SHA-256 does not match"):
            compliance.generate(
                project_root=self.project,
                output_dir=self.output,
                profile="busybox",
                busybox_source_archive=self.busybox_source_archive,
                busybox_upstream_archive=self.upstream_archive,
                busybox_version="1.37.0",
                busybox_upstream_sha256="0" * 64,
            )

    def test_busybox_source_bundle_must_include_license_and_resolved_config(self):
        invalid_archive = self.base / "invalid.tar.gz"
        with tarfile.open(invalid_archive, mode="w:gz") as source:
            self._add_tar_file(source, "Makefile", "source fixture\n")
            self._add_tar_file(source, ".config", "CONFIG_STATIC=y\n")

        with self.assertRaisesRegex(ValueError, "no root LICENSE or COPYING"):
            compliance.generate(
                project_root=self.project,
                output_dir=self.base / "invalid-output",
                profile="busybox",
                busybox_source_archive=invalid_archive,
                busybox_upstream_archive=self.upstream_archive,
                busybox_version="1.37.0",
                busybox_upstream_sha256=self.upstream_sha256,
            )

    def test_static_runtime_candidates_record_package_notices(self):
        archive_paths = {}
        for name in ("libc.a", "libm.a", "libresolv.a", "libgcc.a"):
            archive = self.base / "static" / name
            archive.parent.mkdir(parents=True, exist_ok=True)
            archive.write_bytes(b"synthetic static archive")
            archive_paths[name] = archive
        copyright_path = self.base / "runtime-package-doc" / "copyright"
        copyright_path.parent.mkdir(parents=True, exist_ok=True)
        copyright_path.write_text("Package license notice\n", encoding="utf-8")

        def fake_run(command, **_kwargs):
            if command[0] == "gcc":
                name = command[1].partition("=")[2]
                return SimpleNamespace(
                    returncode=0, stdout=f"{archive_paths[name]}\n", stderr=""
                )
            if command[1] == "-S":
                return SimpleNamespace(
                    returncode=0,
                    stdout=f"runtime-dev:amd64: {command[2]}\n",
                    stderr="",
                )
            if command[1] == "-W":
                return SimpleNamespace(
                    returncode=0, stdout="1.2\tlibc-source\t1.2-3\n", stderr=""
                )
            if command[1] == "-L":
                return SimpleNamespace(
                    returncode=0, stdout=f"{copyright_path}\n", stderr=""
                )
            self.fail(f"unexpected package query: {command}")

        with patch.object(compliance.subprocess, "run", side_effect=fake_run):
            rows = compliance.static_runtime_components(
                self.output / "licenses"
            )

        self.assertEqual(len(rows), 4)
        self.assertTrue(
            all(
                row["distribution_status"]
                == "STATIC_LINK_CANDIDATE_REVIEW_REQUIRED"
                for row in rows
            )
        )
        self.assertTrue(
            all(row["source_revision"] == "libc-source 1.2-3" for row in rows)
        )
        self.assertTrue(
            all((self.output / row["license_texts"]).is_file() for row in rows)
        )

    def test_architecture_qualified_package_uses_shared_copyright_directory(self):
        package = "libgcc-13-dev:amd64"
        documentation_root = self.base / "usr" / "share" / "doc"
        shared_documentation = documentation_root / "gcc-13-base"
        shared_documentation.mkdir(parents=True)
        copyright_file = shared_documentation / "copyright"
        copyright_file.write_text("GCC package copyright\n", encoding="utf-8")
        package_documentation = documentation_root / "libgcc-13-dev"
        package_documentation.symlink_to(
            shared_documentation, target_is_directory=True
        )

        def fake_run(command, **_kwargs):
            self.assertEqual(command, ["dpkg-query", "-L", package])
            return SimpleNamespace(
                returncode=0,
                stdout=f"{package_documentation}\n",
                stderr="",
            )

        with patch.object(compliance.subprocess, "run", side_effect=fake_run):
            result = compliance.package_copyright_file(package)

        self.assertEqual(result, copyright_file.resolve())

    def test_compliance_generation_rejects_reintroduced_assets(self):
        blocked_paths = (
            "rootfs/bin/mbedtls-test-musl",
            "rootfs/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem",
        )
        for relative_path in blocked_paths:
            with self.subTest(path=relative_path):
                asset = self.project / relative_path
                asset.parent.mkdir(parents=True, exist_ok=True)
                asset.write_bytes(b"unverified fixture")
                with self.assertRaisesRegex(
                    ValueError, "unverified rootfs asset must be removed"
                ):
                    compliance.generate(
                        project_root=self.project,
                        output_dir=self.output,
                        profile="busybox",
                        busybox_source_archive=self.busybox_source_archive,
                        busybox_upstream_archive=self.upstream_archive,
                        busybox_version="1.37.0",
                        busybox_upstream_sha256=self.upstream_sha256,
                    )
                self.assertFalse(self.output.exists())
                asset.unlink()

    def test_source_bundle_rejects_assets_in_committed_tree(self):
        blocked_paths = (
            "rootfs/bin/mbedtls-test-musl",
            "rootfs/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem",
        )
        for relative_path in blocked_paths:
            asset = self.project / relative_path
            asset.parent.mkdir(parents=True, exist_ok=True)
            asset.write_bytes(b"committed unverified fixture")
        self._git("add", *blocked_paths)
        self._git("commit", "--quiet", "-m", "add blocked fixtures")
        for relative_path in blocked_paths:
            (self.project / relative_path).unlink()

        with self.assertRaisesRegex(
            ValueError, "unverified rootfs assets are present in the committed source"
        ):
            compliance.generate(
                project_root=self.project,
                output_dir=self.output,
                profile="busybox",
                busybox_source_archive=self.busybox_source_archive,
                busybox_upstream_archive=self.upstream_archive,
                busybox_version="1.37.0",
                busybox_upstream_sha256=self.upstream_sha256,
            )
        self.assertFalse(
            any(
                path.name in {"mbedtls-test-musl", "tls-ca-bundle.pem"}
                for path in self.output.rglob("*")
            )
        )


if __name__ == "__main__":
    unittest.main()
