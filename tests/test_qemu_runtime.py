import gzip
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import stat
import subprocess
import sys
import tarfile
import tempfile
from concurrent.futures import ThreadPoolExecutor
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
SPEC = importlib.util.spec_from_file_location(
    "kit_qemu_runtime", SCRIPTS / "test-qemu-runtime.py"
)
assert SPEC is not None and SPEC.loader is not None
runtime = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runtime)


def _newc_entry(name, mode, payload=b"", *, nlink=1, inode=1):
    encoded_name = name.encode("utf-8") + b"\0"
    fields = (
        inode,
        mode,
        0,
        0,
        nlink,
        0,
        len(payload),
        0,
        0,
        0,
        0,
        len(encoded_name),
        0,
    )
    header = b"070701" + b"".join(f"{field:08x}".encode() for field in fields)
    result = header + encoded_name
    result += b"\0" * ((-len(result)) % 4)
    result += payload
    result += b"\0" * ((-len(payload)) % 4)
    return result


def _newc_archive(entries):
    data = b"".join(
        _newc_entry(name, mode, payload, inode=index)
        for index, (name, mode, payload) in enumerate(entries, start=1)
    )
    return data + _newc_entry("TRAILER!!!", 0)


class QemuRuntimeSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base = Path(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    def _checksum_archive(self, members, manifest_data=None):
        archive_path = self.base / "artifact.tar"
        if manifest_data is None:
            checksums = {}
            for path, data in members:
                normalized = path.removeprefix("./")
                checksums.setdefault(normalized, hashlib.sha256(data).hexdigest())
            manifest_data = "".join(
                f"{digest}  ./{path}\n" for path, digest in sorted(checksums.items())
            ).encode()
        with tarfile.open(archive_path, "w") as archive:
            for path, data in members:
                info = tarfile.TarInfo(path)
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
            info = tarfile.TarInfo("./SHA256SUMS")
            info.size = len(manifest_data)
            archive.addfile(info, io.BytesIO(manifest_data))
        return archive_path

    def _module_archive(self, unsafe_dependency=None, *, extra_members=()):
        archive_path = self.base / "modules.tar"
        manifest = {}
        modules = (
            "virtio_blk",
            "btrfs",
            "xfs",
            "f2fs",
            "vfat",
            "msdos",
            "blake2b_generic",
            "xxhash_generic",
            "crc32c_cryptoapi",
        )
        with tarfile.open(archive_path, "w") as archive:
            files = {
                f"modules/release/kernel/test/{module}.ko": f"{module}\n".encode()
                for module in modules
            }
            files["modules/release/modules.alias"] = b""
            files["modules/release/modules.softdep"] = b""
            for path, data in (*files.items(), *extra_members):
                info = tarfile.TarInfo(f"./{path}")
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
                manifest[path] = hashlib.sha256(data).hexdigest()
        dep_lines = []
        for module in modules:
            path = f"kernel/test/{module}.ko"
            dependency = (
                unsafe_dependency
                if module == "btrfs" and unsafe_dependency is not None
                else ""
            )
            dep_lines.append(f"{path}: {dependency}".rstrip())
        return archive_path, manifest, ("\n".join(dep_lines) + "\n").encode()

    def test_module_dependency_traversal_and_absolute_paths_are_rejected(self):
        outside = self.base / "outside.ko"
        outside.write_bytes(b"preserve me")
        for unsafe in ("../../../../outside.ko", "/tmp/outside.ko"):
            archive_path, manifest, dep_data = self._module_archive(unsafe)
            rootfs = self.base / f"rootfs-{len(unsafe)}"
            rootfs.mkdir()
            with tarfile.open(archive_path) as archive:
                with self.subTest(path=unsafe), self.assertRaises(runtime.SuiteError):
                    runtime.stage_modules(
                        archive,
                        "release",
                        dep_data,
                        manifest,
                        rootfs,
                    )
            self.assertEqual(outside.read_bytes(), b"preserve me")
            self.assertFalse((rootfs / "lib/modules").exists())

    def test_malicious_archive_member_path_is_rejected(self):
        outside = self.base / "outside.ko"
        outside.write_bytes(b"preserve me")
        archive_path, manifest, dep_data = self._module_archive(
            extra_members=(("modules/release/../../../../outside.ko", b"attack"),),
        )
        rootfs = self.base / "rootfs"
        rootfs.mkdir()
        with tarfile.open(archive_path) as archive:
            with self.assertRaises(runtime.SuiteError):
                runtime.stage_modules(
                    archive,
                    "release",
                    dep_data,
                    manifest,
                    rootfs,
                )
        self.assertEqual(outside.read_bytes(), b"preserve me")

    def test_symlinked_module_staging_parent_is_rejected(self):
        archive_path, manifest, dep_data = self._module_archive()
        rootfs = self.base / "rootfs"
        rootfs.mkdir()
        outside = self.base / "outside"
        outside.mkdir()
        (rootfs / "lib").symlink_to(outside, target_is_directory=True)
        with tarfile.open(archive_path) as archive:
            with self.assertRaisesRegex(runtime.SuiteError, "symlink"):
                runtime.stage_modules(
                    archive,
                    "release",
                    dep_data,
                    manifest,
                    rootfs,
                )
        self.assertEqual(list(outside.iterdir()), [])

    def test_symlinked_module_metadata_target_is_rejected(self):
        archive_path, manifest, dep_data = self._module_archive()
        rootfs = self.base / "rootfs"
        module_root = rootfs / "lib/modules/release"
        module_root.mkdir(parents=True)
        outside = rootfs / "etc/passwd"
        outside.parent.mkdir()
        outside.write_bytes(b"preserve me")
        (module_root / "modules.alias").symlink_to("../../../etc/passwd")

        with tarfile.open(archive_path) as archive:
            with self.assertRaisesRegex(runtime.SuiteError, "metadata"):
                runtime.stage_modules(
                    archive,
                    "release",
                    dep_data,
                    manifest,
                    rootfs,
                )

        self.assertEqual(outside.read_bytes(), b"preserve me")

    def test_valid_modules_stage_inside_rootfs(self):
        archive_path, manifest, dep_data = self._module_archive()
        rootfs = self.base / "rootfs-valid"
        rootfs.mkdir()
        with tarfile.open(archive_path) as archive:
            count = runtime.stage_modules(
                archive, "release", dep_data, manifest, rootfs
            )
        self.assertEqual(count, 9)
        self.assertTrue(
            (rootfs / "lib/modules/release/kernel/test/virtio_blk.ko").is_file()
        )

    def test_newc_validator_accepts_safe_rootfs_links(self):
        archive = _newc_archive(
            [
                (".", stat.S_IFDIR | 0o755, b""),
                ("bin", stat.S_IFDIR | 0o755, b""),
                ("bin/busybox", stat.S_IFREG | 0o755, b"binary"),
                ("bin/sh", stat.S_IFLNK | 0o777, b"busybox"),
            ]
        )
        runtime.validate_newc_archive(archive)

    def test_newc_validator_rejects_traversal_absolute_and_escaping_symlinks(self):
        cases = (
            _newc_archive([("../outside", stat.S_IFREG | 0o644, b"attack")]),
            _newc_archive([("/tmp/outside", stat.S_IFREG | 0o644, b"attack")]),
            _newc_archive([("link", stat.S_IFLNK | 0o777, b"../../outside")]),
            _newc_archive(
                [
                    ("link", stat.S_IFLNK | 0o777, b"target"),
                    ("link/child", stat.S_IFREG | 0o644, b"attack"),
                ]
            ),
        )
        for data in cases:
            with self.subTest(data=data[:30]), self.assertRaises(runtime.SuiteError):
                runtime.validate_newc_archive(data)

    def test_unpack_rejects_traversal_before_writing_outside_workspace(self):
        outside = self.base / "escape"
        outside.write_bytes(b"preserve me")
        image = self.base / "malicious.img"
        image.write_bytes(
            gzip.compress(
                _newc_archive([("../escape", stat.S_IFREG | 0o644, b"attack")])
            )
        )
        rootfs = self.base / "rootfs"
        with self.assertRaises(runtime.SuiteError):
            runtime.unpack_initramfs(image, rootfs)
        self.assertEqual(outside.read_bytes(), b"preserve me")
        self.assertFalse((rootfs / "escape").exists())

    def test_summary_records_the_resolved_custom_artifact_path(self):
        custom_artifact = (self.base / "custom-kernel.tar.gz").resolve()
        summary = self.base / "summary.md"
        runtime.write_summary(
            summary,
            {},
            False,
            None,
            "test setup",
            custom_artifact,
            "0" * 64,
            "test-release",
            [],
        )
        self.assertIn(f"Artifact: {custom_artifact}", summary.read_text())

    def test_serial_parser_rejects_path_like_ids_before_writing_files(self):
        logs = self.base / "logs"
        logs.mkdir()
        outside = self.base / "victim.serial.log"
        serial = self.base / "serial.log"

        for test_id in ("../victim", str(self.base / "victim")):
            serial.write_text(f"TEST_BEGIN|{test_id}\n", encoding="utf-8")
            with self.subTest(test_id=test_id), self.assertRaises(runtime.SuiteError):
                runtime.parse_serial(serial, logs)
            self.assertFalse(outside.exists())

    def test_serial_parser_rejects_unknown_malformed_and_mismatched_markers(self):
        logs = self.base / "logs"
        logs.mkdir()
        serial = self.base / "serial.log"
        bad_transcripts = (
            "TEST_BEGIN|unknown_test\n",
            "TEST_BEGIN|cpu_smp\nTEST_RESULT|../../escape|PASS|done\n",
            "TEST_BEGIN|cpu_smp\nTEST_RESULT|cpu_smp|UNKNOWN|done\n",
            "TEST_BEGIN|cpu_smp\nTEST_RESULT|cpu_smp\n",
        )
        for transcript in bad_transcripts:
            serial.write_text(transcript, encoding="utf-8")
            with self.subTest(transcript=transcript), self.assertRaises(runtime.SuiteError):
                runtime.parse_serial(serial, logs)
        self.assertFalse((self.base / "escape.serial.log").exists())

    def test_serial_parser_accepts_only_known_complete_test_ids(self):
        logs = self.base / "logs"
        logs.mkdir()
        serial = self.base / "serial.log"
        serial.write_text(
            "TEST_BEGIN|cpu_smp\nCPU info\nTEST_RESULT|cpu_smp|PASS|completed\n"
            "QEMU_RUNTIME_SUITE_COMPLETE|0\n",
            encoding="utf-8",
        )
        results, complete = runtime.parse_serial(serial, logs)
        self.assertEqual(results["cpu_smp"], ("PASS", "completed"))
        self.assertTrue(complete)
        self.assertIn("CPU info", (logs / "cpu_smp.serial.log").read_text())

    def test_filesystem_cleanup_failure_marks_test_failed(self):
        mounts = self.base / "mounts"
        mounts.write_text(
            "/dev/vda /mnt/kit-test-ext2 ext2 rw,relatime 0 0\n",
            encoding="utf-8",
        )
        fake_umount = self.base / "fake-umount"
        fake_umount.write_text(
            """#!/bin/sh
case "$UMOUNT_MODE" in
    fail) exit 1 ;;
    no-op) exit 0 ;;
    success) : > "$KIT_QEMU_PROC_MOUNTS" ;;
esac
""",
            encoding="utf-8",
        )
        fake_umount.chmod(0o755)
        logs = self.base / "logs"
        command = (
            '. "$1"; fake_test() { return 0; }; '
            "run_test storage_ext2 fake_test"
        )

        for mode, expected_status in (
            ("fail", "FAIL"),
            ("no-op", "FAIL"),
            ("success", "PASS"),
        ):
            with self.subTest(mode=mode):
                mounts.write_text(
                    "/dev/vda /mnt/kit-test-ext2 ext2 rw,relatime 0 0\n",
                    encoding="utf-8",
                )
                environment = dict(os.environ)
                environment.update(
                    {
                        "KIT_QEMU_RUNTIME_LIBRARY_ONLY": "1",
                        "KIT_QEMU_PROC_MOUNTS": str(mounts),
                        "KIT_QEMU_UMOUNT_BIN": str(fake_umount),
                        "KIT_QEMU_RUNTIME_LOG_DIR": str(logs),
                        "UMOUNT_MODE": mode,
                    }
                )
                result = subprocess.run(
                    ["sh", "-c", command, "sh", str(SCRIPTS / "qemu-runtime-tests.sh")],
                    capture_output=True,
                    text=True,
                    env=environment,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(
                    f"TEST_RESULT|storage_ext2|{expected_status}|",
                    result.stdout,
                )
                if mode != "success":
                    expected_error = (
                        "Could not unmount test mountpoint"
                        if mode == "fail"
                        else "remains mounted after umount"
                    )
                    self.assertIn(
                        expected_error,
                        (logs / "storage_ext2.log").read_text(),
                    )

    def test_artifact_validation_checks_checksum_of_unread_members(self):
        archive_path = self._checksum_archive(
            [("./validation/unused-file.txt", b"corrupted contents")],
            (
                f"{hashlib.sha256(b'original contents').hexdigest()}  "
                "./validation/unused-file.txt\n"
            ).encode(),
        )
        with tarfile.open(archive_path) as archive:
            with self.assertRaisesRegex(runtime.SuiteError, "SHA-256 mismatch"):
                runtime.validate_artifact_archive(archive)

    def test_artifact_validation_rejects_checksum_manifest_and_path_errors(self):
        cases = (
            (
                [("./validation/file.txt", b"file")],
                b"",
                "coverage mismatch",
            ),
            (
                [("./validation/file.txt", b"file")],
                (
                    f"{hashlib.sha256(b'file').hexdigest()}  "
                    "./validation/file.txt\n"
                    f"{'0' * 64}  ./unlisted.txt\n"
                ).encode(),
                "coverage mismatch",
            ),
            (
                [("./validation/file.txt", b"file")],
                (
                    f"{hashlib.sha256(b'file').hexdigest()}  "
                    "./validation/file.txt\n"
                    f"{hashlib.sha256(b'file').hexdigest()}  "
                    "./validation/file.txt\n"
                ).encode(),
                "duplicate SHA256SUMS path",
            ),
            (
                [
                    ("./validation/duplicate.txt", b"one"),
                    ("./validation/duplicate.txt", b"two"),
                ],
                b"",
                "duplicate artifact archive path",
            ),
            (
                [("../escape.txt", b"unsafe")],
                b"",
                "unsafe archive path",
            ),
        )
        for index, (members, manifest_data, expected_error) in enumerate(cases):
            archive_path = self.base / f"invalid-artifact-{index}.tar"
            if manifest_data is None:
                manifest_data = b""
            with tarfile.open(archive_path, "w") as archive:
                for path, data in members:
                    info = tarfile.TarInfo(path)
                    info.size = len(data)
                    archive.addfile(info, io.BytesIO(data))
                info = tarfile.TarInfo("./SHA256SUMS")
                info.size = len(manifest_data)
                archive.addfile(info, io.BytesIO(manifest_data))
            with tarfile.open(archive_path) as archive:
                with self.subTest(expected_error=expected_error), self.assertRaisesRegex(
                    runtime.SuiteError, expected_error
                ):
                    runtime.validate_artifact_archive(archive)

    def test_concurrent_runs_get_unique_non_reused_directories(self):
        root = self.base / "runs"
        with ThreadPoolExecutor(max_workers=12) as executor:
            directories = list(executor.map(lambda _: runtime.create_run_directory(root), range(12)))
        self.assertEqual(len(set(directories)), 12)
        for directory in directories:
            self.assertEqual(list(directory.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
