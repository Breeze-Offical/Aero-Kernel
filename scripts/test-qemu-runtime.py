#!/usr/bin/env python3
"""Run KiT's downloaded kernel artifact through an isolated QEMU runtime suite."""

from __future__ import annotations

import datetime as dt
import hashlib
import os
from pathlib import Path
from pathlib import PurePosixPath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

from artifact_packaging import (
    normalize_archive_path,
    parse_checksum_manifest,
    validate_tar_members,
)
from validate_module_dependencies import is_module_path

PROJECT_DIR = Path(__file__).resolve().parent.parent
ARTIFACT = Path.home() / "KiT-Testing/kernel/kit-kernel-x86_64.tar.gz"
TEST_ROOT = Path(
    os.environ.get(
        "KIT_QEMU_RUNTIME_ROOT",
        str(Path.home() / "KiT-Testing/kernel/qemu-runtime-suite"),
    )
).expanduser().resolve()
QEMU_TIMEOUT_SECONDS = 120
HOST_COMMAND_TIMEOUT_SECONDS = 60

TESTS = [
    ("cpu_smp", "CPU detection and SMP"),
    ("memory", "RAM detection and memory management"),
    ("virtio_blk", "VirtIO block detection and module load/unload"),
    ("storage_ext2", "Disposable storage format/mount/write/read"),
    ("network", "VirtIO network initialization and connectivity"),
    ("graphics", "Virtual display and DRM/framebuffer"),
    ("module_dependencies", "Kernel module dependency/load/unload"),
    ("filesystem_registration", "Supported filesystem registration"),
    ("filesystem_vfat", "VFAT format/mount/write/read"),
    ("filesystem_btrfs", "Btrfs mount/write/read"),
    ("filesystem_xfs_mount", "XFS mount operation"),
    ("filesystem_f2fs_mount", "F2FS mount operation"),
    ("stability", "Kernel log stability and driver diagnostics"),
]
TEST_IDS = frozenset(test_id for test_id, _ in TESTS)
TEST_STATUSES = frozenset({"PASS", "FAIL", "SKIPPED"})


class SuiteError(RuntimeError):
    pass


def run_checked(
    command: list[str],
    *,
    cwd: Path | None = None,
    log: Path | None = None,
) -> None:
    try:
        if log is None:
            completed = subprocess.run(
                command,
                cwd=cwd,
                check=False,
                text=True,
                capture_output=True,
                timeout=HOST_COMMAND_TIMEOUT_SECONDS,
            )
            output = completed.stdout + completed.stderr
        else:
            with log.open("w", encoding="utf-8") as stream:
                completed = subprocess.run(
                    command,
                    cwd=cwd,
                    check=False,
                    text=True,
                    stdout=stream,
                    stderr=subprocess.STDOUT,
                    timeout=HOST_COMMAND_TIMEOUT_SECONDS,
                )
            output = log.read_text(encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired as error:
        raise SuiteError(
            f"{' '.join(command)} exceeded {HOST_COMMAND_TIMEOUT_SECONDS}s"
        ) from error
    if completed.returncode:
        raise SuiteError(f"{' '.join(command)} failed ({completed.returncode}):\n{output[-4000:]}")


def member_data(archive: tarfile.TarFile, name: str, manifest: dict[str, str]) -> bytes:
    try:
        member = archive.getmember(name)
    except KeyError as error:
        raise SuiteError(f"Artifact is missing {name}") from error
    if not member.isfile():
        raise SuiteError(f"Artifact member is not a regular file: {name}")
    stream = archive.extractfile(member)
    if stream is None:
        raise SuiteError(f"Could not read artifact member {name}")
    data = stream.read()
    expected = manifest.get(normalize_archive_path(name))
    if not expected:
        raise SuiteError(f"Artifact manifest has no SHA-256 entry for {name}")
    actual = hashlib.sha256(data).hexdigest()
    if actual != expected:
        raise SuiteError(f"SHA-256 mismatch for artifact member {name}")
    return data


def parse_manifest(data: bytes) -> dict[str, str]:
    try:
        return parse_checksum_manifest(data)
    except (UnicodeDecodeError, ValueError) as error:
        raise SuiteError(f"Artifact SHA256SUMS is invalid: {error}") from error


def validate_artifact_archive(
    archive: tarfile.TarFile,
) -> tuple[dict[str, str], list[str]]:
    try:
        members, legacy_links = validate_tar_members(
            archive, allow_legacy_build_symlink=True
        )
    except ValueError as error:
        raise SuiteError(f"Unsafe artifact archive: {error}") from error
    manifest_member = members.get("SHA256SUMS")
    if manifest_member is None or not manifest_member.isfile():
        raise SuiteError("Artifact SHA256SUMS is missing or not a regular file")
    manifest_stream = archive.extractfile(manifest_member)
    if manifest_stream is None:
        raise SuiteError("Could not read artifact SHA256SUMS")
    manifest = parse_manifest(manifest_stream.read())
    regular_paths = {
        path
        for path, member in members.items()
        if member.isfile() and path != "SHA256SUMS"
    }
    if set(manifest) != regular_paths:
        missing = sorted(regular_paths - set(manifest))
        extra = sorted(set(manifest) - regular_paths)
        raise SuiteError(
            f"SHA256SUMS coverage mismatch (missing={missing}, extra={extra})"
        )
    for path in sorted(regular_paths):
        stream = archive.extractfile(members[path])
        if stream is None:
            raise SuiteError(f"Could not read artifact member {path}")
        digest = hashlib.sha256()
        with stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest() != manifest[path]:
            raise SuiteError(f"SHA-256 mismatch for artifact member {path}")
    return manifest, legacy_links


def _safe_cpio_path(value: str, *, allow_root: bool = False) -> str:
    if not value or "\0" in value or "\\" in value or value.startswith("/"):
        raise SuiteError(f"unsafe initramfs path: {value!r}")
    if value.endswith("/"):
        value = value[:-1]
    if value in ("", "."):
        if allow_root:
            return ""
        raise SuiteError(f"empty initramfs path: {value!r}")
    parts = value.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise SuiteError(f"unsafe initramfs path: {value!r}")
    return PurePosixPath(*parts).as_posix()


def validate_newc_archive(data: bytes) -> None:
    position = 0
    seen: dict[str, int] = {}
    symlinks: set[str] = set()
    trailer_seen = False
    while position + 110 <= len(data):
        header = data[position : position + 110]
        if header[:6] not in (b"070701", b"070702"):
            raise SuiteError(f"invalid newc header at byte {position}")
        try:
            fields = [
                int(header[6 + field * 8 : 14 + field * 8], 16)
                for field in range(13)
            ]
        except ValueError as error:
            raise SuiteError(f"invalid newc header at byte {position}") from error
        mode, link_count, file_size, name_size = fields[1], fields[4], fields[6], fields[11]
        name_start = position + 110
        name_end = name_start + name_size
        if name_size < 1 or name_end > len(data):
            raise SuiteError("truncated newc pathname")
        raw_name = data[name_start : name_end - 1]
        if data[name_end - 1 : name_end] != b"\0":
            raise SuiteError("newc pathname is not NUL terminated")
        try:
            name = raw_name.decode("utf-8")
        except UnicodeDecodeError as error:
            raise SuiteError("newc pathname is not UTF-8") from error
        path = _safe_cpio_path(name, allow_root=True)
        data_start = (name_end + 3) & ~3
        data_end = data_start + file_size
        if data_end > len(data):
            raise SuiteError(f"truncated newc payload for {name!r}")
        file_type = mode & 0o170000
        if name == "TRAILER!!!":
            trailer_seen = True
            position = (data_end + 3) & ~3
            break
        if not path:
            if file_type != 0o040000:
                raise SuiteError("initramfs root entry is not a directory")
        else:
            if path in seen:
                raise SuiteError(f"duplicate initramfs path: {path}")
            parts = path.split("/")
            for index in range(1, len(parts)):
                parent = "/".join(parts[:index])
                if parent in symlinks or (
                    parent in seen and seen[parent] != 0o040000
                ):
                    raise SuiteError(
                        f"initramfs member is nested beneath a non-directory: {path}"
                    )
            if file_type not in (0o040000, 0o100000, 0o120000):
                raise SuiteError(f"unsupported special initramfs entry: {path}")
            if file_type == 0o100000 and link_count > 1:
                raise SuiteError(f"hard-linked initramfs file is not allowed: {path}")
            if file_type == 0o120000:
                target_bytes = data[data_start:data_end]
                try:
                    target = target_bytes.decode("utf-8")
                except UnicodeDecodeError as error:
                    raise SuiteError(f"invalid symlink target for {path}") from error
                if not target or target.startswith("/") or "\\" in target or "\0" in target:
                    raise SuiteError(f"unsafe initramfs symlink target for {path}")
                resolved = list(PurePosixPath(path).parent.parts)
                for component in target.split("/"):
                    if component in ("", "."):
                        continue
                    if component == "..":
                        if not resolved:
                            raise SuiteError(f"escaping initramfs symlink: {path}")
                        resolved.pop()
                    else:
                        resolved.append(component)
                symlinks.add(path)
            seen[path] = file_type
        position = (data_end + 3) & ~3
    if not trailer_seen:
        raise SuiteError("newc archive has no TRAILER!!! entry")
    if any(data[position:]):
        raise SuiteError("newc archive contains non-padding data after its trailer")


def verify_to_file(archive: tarfile.TarFile, member_name: str, target: Path, manifest: dict[str, str]) -> None:
    data = member_data(archive, member_name, manifest)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)


def module_basename(path: str) -> str:
    name = Path(path).name
    for suffix in (".ko.zst", ".ko.xz", ".ko"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
            break
    return name.replace("-", "_")


def stage_modules(
    archive: tarfile.TarFile,
    release: str,
    modules_dep_data: bytes,
    manifest: dict[str, str],
    rootfs: Path,
) -> int:
    prefix = f"modules/{release}/"
    module_paths: dict[str, tarfile.TarInfo] = {}
    for member in archive.getmembers():
        try:
            archive_path = normalize_archive_path(
                member.name, allow_root=member.isdir()
            )
        except ValueError as error:
            raise SuiteError(f"Unsafe module archive path: {error}") from error
        if not member.isfile() or not archive_path.startswith(prefix):
            continue
        relative = archive_path[len(prefix) :]
        if not relative.endswith((".ko.zst", ".ko.xz", ".ko")):
            continue
        if not is_module_path(relative):
            raise SuiteError(f"Invalid module path in artifact: {relative!r}")
        if relative in module_paths:
            raise SuiteError(f"Duplicate module path in artifact: {relative}")
        module_paths[relative] = member

    dependencies: dict[str, list[str]] = {}
    names: dict[str, list[str]] = {}
    try:
        dep_lines = modules_dep_data.decode("utf-8").splitlines()
    except UnicodeDecodeError as error:
        raise SuiteError("Artifact modules.dep is not UTF-8") from error
    for line_number, line in enumerate(dep_lines, start=1):
        if not line:
            continue
        if line.count(":") != 1:
            raise SuiteError(f"Malformed modules.dep line {line_number}")
        raw_path, raw_dependencies = line.split(":", 1)
        path = raw_path.strip()
        if not is_module_path(path):
            raise SuiteError(
                f"Unsafe module path in modules.dep line {line_number}: {path!r}"
            )
        if path in dependencies:
            raise SuiteError(f"Duplicate modules.dep entry for {path}")
        dependency_paths = raw_dependencies.split()
        for dependency in dependency_paths:
            if not is_module_path(dependency):
                raise SuiteError(
                    "Unsafe dependency path in modules.dep "
                    f"line {line_number}: {dependency!r}"
                )
        dependencies[path] = dependency_paths
        names.setdefault(module_basename(path), []).append(path)

    targets = (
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
    selected: set[str] = set()
    pending: list[str] = []
    for target in targets:
        matches = names.get(target, [])
        if not matches:
            raise SuiteError(f"Artifact modules do not include {target}")
        pending.extend(matches)

    while pending:
        path = pending.pop()
        if path in selected:
            continue
        if path not in module_paths:
            raise SuiteError(f"Module dependency is absent from the artifact: {path}")
        selected.add(path)
        pending.extend(dependencies.get(path, []))

    rootfs_real = rootfs.resolve(strict=True)
    module_root = rootfs / "lib/modules" / release
    cursor = rootfs
    for component in ("lib", "modules", release):
        cursor = cursor / component
        if cursor.is_symlink():
            raise SuiteError(f"Refusing to stage modules through symlink: {cursor}")
    module_root.mkdir(parents=True, exist_ok=True)
    module_root_real = module_root.resolve(strict=True)
    try:
        module_root_real.relative_to(rootfs_real)
    except ValueError as error:
        raise SuiteError("Module staging directory escapes the test rootfs") from error

    dep_lines: list[str] = []
    zstd = shutil.which("zstd")

    for path in sorted(selected):
        member = module_paths[path]
        artifact_name = f"./{prefix}{path}"
        payload = member_data(archive, artifact_name, manifest)
        relative = path
        if path.endswith(".ko.zst"):
            if not zstd:
                raise SuiteError("Host zstd is required to stage compressed kernel modules")
            result = subprocess.run(
                [zstd, "-q", "-d", "-c"],
                input=payload,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )
            if result.returncode:
                raise SuiteError(f"Could not decompress {artifact_name}: {result.stderr.decode(errors='replace')}")
            payload = result.stdout
            relative = path[: -len(".zst")]
        elif path.endswith(".ko.xz"):
            raise SuiteError(f"Unsupported compressed module format in dependency set: {artifact_name}")

        destination = module_root / relative
        parent = module_root
        for component in Path(relative).parts[:-1]:
            parent = parent / component
            if parent.is_symlink():
                raise SuiteError(f"Refusing to stage modules through symlink: {parent}")
            parent.mkdir(exist_ok=True)
            try:
                parent.resolve(strict=True).relative_to(module_root_real)
            except ValueError as error:
                raise SuiteError(
                    f"Module destination escapes staging root: {relative}"
                ) from error
        if destination.is_symlink() or destination.exists():
            raise SuiteError(f"Refusing to overwrite staged module path: {relative}")
        with destination.open("xb") as stream:
            stream.write(payload)

    for path in sorted(selected):
        installed_path = path[: -len(".zst")] if path.endswith(".ko.zst") else path
        installed_dependencies = [
            dependency[: -len(".zst")] if dependency.endswith(".ko.zst") else dependency
            for dependency in dependencies.get(path, [])
        ]
        dep_lines.append(f"{installed_path}: {' '.join(installed_dependencies)}".rstrip())

    metadata_files = {
        "modules.dep": ("\n".join(dep_lines) + "\n").encode("utf-8"),
        "modules.builtin": member_data(
            archive, f"./{prefix}modules.builtin", manifest
        ),
        **{
            name: member_data(archive, f"./{prefix}{name}", manifest)
            for name in ("modules.alias", "modules.softdep")
        },
    }
    for name, metadata in metadata_files.items():
        destination = module_root / name
        if destination.is_symlink() or destination.exists():
            raise SuiteError(f"Refusing to overwrite staged module metadata: {name}")
        with destination.open("xb") as stream:
            stream.write(metadata)
    return len(selected)


def unpack_initramfs(image: Path, rootfs: Path) -> None:
    rootfs.mkdir(parents=True, exist_ok=False)
    decompressed = subprocess.run(
        ["gzip", "-dc", str(image)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if decompressed.returncode:
        raise SuiteError(f"Could not decompress initramfs: {decompressed.stderr.decode(errors='replace')}")
    validate_newc_archive(decompressed.stdout)
    extracted = subprocess.run(
        ["cpio", "--extract", "--make-directories", "--unconditional", "--no-absolute-filenames"],
        cwd=rootfs,
        input=decompressed.stdout,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if extracted.returncode:
        raise SuiteError(f"Could not unpack initramfs: {extracted.stderr.decode(errors='replace')}")


def pack_initramfs(rootfs: Path, output: Path) -> None:
    listing = subprocess.run(
        ["sh", "-c", "find . -print0 | LC_ALL=C sort -z"],
        cwd=rootfs,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if listing.returncode:
        raise SuiteError(f"Could not enumerate test initramfs: {listing.stderr.decode(errors='replace')}")
    cpio = subprocess.run(
        ["cpio", "--null", "--create", "--format=newc", "--reproducible"],
        cwd=rootfs,
        input=listing.stdout,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if cpio.returncode:
        raise SuiteError(f"Could not repack test initramfs: {cpio.stderr.decode(errors='replace')}")
    compressed = subprocess.run(
        ["gzip", "-1", "-n"],
        input=cpio.stdout,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if compressed.returncode:
        raise SuiteError(f"Could not compress test initramfs: {compressed.stderr.decode(errors='replace')}")
    output.write_bytes(compressed.stdout)


def parse_serial(serial_path: Path, logs_dir: Path) -> tuple[dict[str, tuple[str, str]], bool]:
    lines = serial_path.read_text(encoding="utf-8", errors="replace").splitlines()
    results: dict[str, tuple[str, str]] = {}
    current_test: str | None = None
    test_lines: list[str] = []
    complete = False

    def save_segment(test_id: str, segment: list[str]) -> None:
        if test_id not in TEST_IDS:
            raise SuiteError(f"Unknown guest test ID: {test_id!r}")
        (logs_dir / f"{test_id}.serial.log").write_text("\n".join(segment) + "\n", encoding="utf-8")

    for line in lines:
        if line.startswith("TEST_BEGIN|"):
            if current_test is not None:
                raise SuiteError(f"Guest began {line!r} before finishing {current_test!r}")
            test_id = line[len("TEST_BEGIN|") :]
            if test_id not in TEST_IDS or test_id in results:
                raise SuiteError(f"Unknown or duplicate guest test ID: {test_id!r}")
            current_test = test_id
            test_lines = [line]
            continue
        if current_test:
            test_lines.append(line)
        if line.startswith("TEST_RESULT|"):
            parts = line.split("|", 3)
            if len(parts) != 4:
                raise SuiteError(f"Malformed guest test result: {line!r}")
            test_id, status, reason = parts[1:]
            if test_id not in TEST_IDS or status not in TEST_STATUSES:
                raise SuiteError(f"Unknown guest test ID or status: {line!r}")
            if current_test != test_id:
                raise SuiteError(f"Guest result does not match the active test: {line!r}")
            results[test_id] = (status, reason)
            save_segment(test_id, test_lines)
            current_test = None
            test_lines = []
        if line.startswith("QEMU_RUNTIME_SUITE_COMPLETE|"):
            complete = line.endswith("|0")
    if current_test:
        save_segment(current_test, test_lines)
    for test_id, _ in TESTS:
        if test_id not in results and not (logs_dir / f"{test_id}.serial.log").exists():
            (logs_dir / f"{test_id}.serial.log").write_text(
                "No guest serial output was reported for this test.\n", encoding="utf-8"
            )
    return results, complete


def write_summary(
    summary_path: Path,
    results: dict[str, tuple[str, str]],
    qemu_complete: bool,
    qemu_returncode: int | None,
    suite_error: str | None,
    artifact_path: Path,
    artifact_sha256: str,
    release: str,
    legacy_links: list[str],
) -> bool:
    final_results: list[tuple[str, str, str]] = []
    for test_id, description in TESTS:
        status, reason = results.get(test_id, ("FAIL", "Guest did not report a result"))
        final_results.append((description, status, reason))

    if qemu_complete and qemu_returncode == 0:
        final_results.append(("QEMU guest suite completion", "PASS", "Guest reported completion and powered off"))
    else:
        reason = suite_error or f"Guest completion marker/clean QEMU exit missing (QEMU status: {qemu_returncode})"
        final_results.append(("QEMU guest suite completion", "FAIL", reason))

    overall_pass = all(status in ("PASS", "SKIPPED") for _, status, _ in final_results)
    lines = [
        f"Overall: {'PASS' if overall_pass else 'FAIL'}",
        f"Kernel release: {release or 'unknown'}",
        f"Artifact: {artifact_path}",
        f"Artifact SHA-256: {artifact_sha256}",
        "",
        "| Test | Result | Details |",
        "|---|---|---|",
    ]
    for description, status, reason in final_results:
        safe_reason = reason.replace("|", "/").replace("\n", " ")
        lines.append(f"| {description} | {status} | {safe_reason} |")
    if suite_error:
        lines.extend(["", f"Suite setup/runtime error: {suite_error}"])
    if legacy_links:
        lines.extend(
            [
                "",
                "Artifact portability warning: ignored unused legacy build symlink(s): "
                + ", ".join(legacy_links),
            ]
        )
    summary_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return overall_pass


def create_run_directory(test_root: Path) -> Path:
    test_root.mkdir(parents=True, exist_ok=True)
    prefix = dt.datetime.now().strftime("%Y%m%d-%H%M%S") + "-"
    return Path(tempfile.mkdtemp(prefix=prefix, dir=test_root))


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    if len(sys.argv) > 2:
        print(f"Usage: {Path(sys.argv[0]).name} [kernel-artifact.tar.gz]", file=sys.stderr)
        return 2
    artifact = Path(sys.argv[1]).expanduser().resolve() if len(sys.argv) == 2 else ARTIFACT.resolve()
    if not artifact.is_file():
        print(f"ERROR: artifact not found: {artifact}", file=sys.stderr)
        return 1

    try:
        run_dir = create_run_directory(TEST_ROOT)
    except OSError as error:
        print(f"ERROR: could not create a unique QEMU run directory: {error}", file=sys.stderr)
        return 1
    work_dir = run_dir / "work"
    logs_dir = run_dir / "logs"
    disks_dir = run_dir / "disks"
    tmp_dir = run_dir / "tmp"
    for directory in (work_dir, logs_dir, disks_dir, tmp_dir):
        directory.mkdir()
    for test_id, _ in TESTS:
        (logs_dir / f"{test_id}.serial.log").write_text(
            "Test did not start because QEMU setup has not completed.\n",
            encoding="utf-8",
        )

    env = os.environ.copy()
    env["TMPDIR"] = str(tmp_dir)
    serial_path = logs_dir / "serial.log"
    host_log = logs_dir / "qemu-host.log"
    summary_path = run_dir / "summary.md"
    results: dict[str, tuple[str, str]] = {}
    qemu_returncode: int | None = None
    qemu_complete = False
    suite_error: str | None = None
    artifact_sha256 = sha256_file(artifact)
    release = ""
    legacy_links: list[str] = []

    try:
        for tool in ("qemu-system-x86_64", "qemu-img", "cpio", "gzip", "find"):
            if shutil.which(tool) is None:
                raise SuiteError(f"Required host tool is unavailable: {tool}")

        with tarfile.open(artifact, mode="r:gz") as archive:
            manifest, legacy_links = validate_artifact_archive(archive)

            info = member_data(archive, "./build-info.txt", manifest).decode("utf-8")
            release_data = member_data(archive, "./boot/kernel-release.txt", manifest).decode("ascii").strip()
            release_match = re.search(r"^kernel_release=(.+)$", info, re.MULTILINE)
            if not release_match or release_match.group(1) != release_data:
                raise SuiteError("Artifact kernel release metadata is inconsistent")
            if not re.fullmatch(r"[A-Za-z0-9._+-]+", release_data):
                raise SuiteError(f"Unexpected kernel release string: {release_data!r}")
            release = release_data
            unexpected_legacy_links = [
                link for link in legacy_links if link != f"modules/{release}/build"
            ]
            if unexpected_legacy_links:
                raise SuiteError(
                    "Unexpected legacy build symlink(s): "
                    + ", ".join(unexpected_legacy_links)
                )

            input_dir = work_dir / "artifact"
            input_dir.mkdir(parents=True, exist_ok=True)
            kernel_path = input_dir / f"vmlinuz-{release}"
            initramfs_path = input_dir / "initramfs-KiT.img"
            verify_to_file(archive, f"./boot/vmlinuz-{release}", kernel_path, manifest)
            verify_to_file(archive, "./boot/initramfs-KiT.img", initramfs_path, manifest)
            config = member_data(archive, "./boot/.config", manifest).decode("utf-8", errors="replace")
            if "CONFIG_VIRTIO_BLK=m" not in config:
                raise SuiteError("Artifact does not configure VirtIO block as a loadable module")

            modules_dep = member_data(archive, f"./modules/{release}/modules.dep", manifest)
            rootfs = work_dir / "initramfs-root"
            unpack_initramfs(initramfs_path, rootfs)
            module_count = stage_modules(
                archive, release, modules_dep, manifest, rootfs
            )

        filesystem_disks = [
            ("btrfs", "btrfs.raw", "256M", "mkfs.btrfs", ["-f"]),
            ("xfs", "xfs.raw", "512M", "mkfs.xfs", ["-f"]),
            ("f2fs", "f2fs.raw", "512M", "mkfs.f2fs", ["-f"]),
            ("vfat", "vfat.raw", "128M", None, []),
        ]
        prepared_filesystems: set[str] = set()
        for filesystem, filename, size, formatter_name, formatter_args in filesystem_disks:
            disk = disks_dir / filename
            run_checked(
                ["qemu-img", "create", "-f", "raw", str(disk), size],
                log=logs_dir / f"disk-create-{filesystem}.log",
            )
            formatter = shutil.which(formatter_name) if formatter_name else None
            if formatter:
                run_checked(
                    [formatter, *formatter_args, str(disk)],
                    log=logs_dir / f"mkfs-{filesystem}.log",
                )
                prepared_filesystems.add(filesystem)

        formats_dir = rootfs / "qemu-runtime-formats"
        formats_dir.mkdir()
        for filesystem in sorted(prepared_filesystems):
            (formats_dir / filesystem).touch()

        (rootfs / "qemu-runtime-tests.sh").write_bytes(
            (PROJECT_DIR / "scripts/qemu-runtime-tests.sh").read_bytes()
        )
        os.chmod(rootfs / "qemu-runtime-tests.sh", 0o755)
        init_script = """#!/bin/sh
PATH=/sbin:/bin:/usr/sbin:/usr/bin
export PATH
mount -t devtmpfs devtmpfs /dev
exec >/dev/console 2>&1
echo "KiT QEMU runtime suite booting"
mount -t proc proc /proc || echo "ERROR: could not mount proc"
mount -t sysfs sysfs /sys || echo "ERROR: could not mount sysfs"
mount -t tmpfs -o mode=1777,nosuid,nodev tmpfs /tmp || echo "ERROR: could not mount tmpfs"
/bin/sh /qemu-runtime-tests.sh
suite_status=$?
sync
echo "QEMU_RUNTIME_SUITE_COMPLETE|$suite_status"
/bin/busybox poweroff -f
sleep 5
exit "$suite_status"
"""
        init_path = rootfs / "qemu-runtime-init"
        init_path.write_text(init_script, encoding="utf-8")
        os.chmod(init_path, 0o755)
        initrd_path = work_dir / "initramfs-qemu-runtime.img"
        pack_initramfs(rootfs, initrd_path)

        disk0 = disks_dir / "storage.raw"
        run_checked(["qemu-img", "create", "-f", "raw", str(disk0), "128M"], log=logs_dir / "disk-create-storage.log")

        qemu = shutil.which("qemu-system-x86_64")
        assert qemu
        kvm_available = os.access("/dev/kvm", os.R_OK | os.W_OK)
        accelerator = "kvm" if kvm_available else "tcg,thread=multi"
        cpu = "host" if kvm_available else "max"
        command = [
            qemu,
            "-machine", "q35",
            "-accel", accelerator,
            "-cpu", cpu,
            "-smp", "4",
            "-m", "1024",
            "-display", "none",
            "-monitor", "none",
            "-serial", f"file:{serial_path}",
            "-no-reboot",
            "-kernel", str(kernel_path),
            "-initrd", str(initrd_path),
            "-append", "console=ttyS0,115200 earlyprintk=serial rdinit=/qemu-runtime-init loglevel=4",
            "-device", "virtio-vga",
            "-netdev", "user,id=net0",
            "-device", "virtio-net-pci,netdev=net0",
            "-drive", f"if=none,id=disk0,format=raw,file={disk0}",
            "-device", "virtio-blk-pci,drive=disk0",
        ]
        for index, (_, filename, _, _, _) in enumerate(filesystem_disks, start=1):
            disk = disks_dir / filename
            command.extend(
                [
                    "-drive", f"if=none,id=disk{index},format=raw,file={disk}",
                    "-device", f"virtio-blk-pci,drive=disk{index}",
                ]
            )

        (logs_dir / "qemu-command.txt").write_text(" ".join(command) + "\n", encoding="utf-8")
        print(f"Artifact: {artifact}")
        print(f"Kernel: {release}")
        print(f"Staged test modules: {module_count}")
        print(f"Acceleration: {accelerator}")
        print(f"Run directory: {run_dir}")
        with host_log.open("w", encoding="utf-8") as stream:
            try:
                completed = subprocess.run(
                    command,
                    env=env,
                    stdout=stream,
                    stderr=subprocess.STDOUT,
                    timeout=QEMU_TIMEOUT_SECONDS,
                    check=False,
                )
                qemu_returncode = completed.returncode
            except subprocess.TimeoutExpired:
                stream.write(f"\nQEMU exceeded {QEMU_TIMEOUT_SECONDS}s timeout and was terminated.\n")
                qemu_returncode = 124

        if serial_path.exists():
            results, qemu_complete = parse_serial(serial_path, logs_dir)
        if qemu_returncode != 0:
            suite_error = f"QEMU exited with status {qemu_returncode}; see {host_log}"

    except (OSError, tarfile.TarError, SuiteError, subprocess.SubprocessError) as error:
        suite_error = str(error)
        print(f"ERROR: {suite_error}", file=sys.stderr)

    overall_pass = write_summary(
        summary_path,
        results,
        qemu_complete,
        qemu_returncode,
        suite_error,
        artifact,
        artifact_sha256,
        release,
        legacy_links,
    )
    print(summary_path.read_text(encoding="utf-8"))
    print(f"Logs: {logs_dir}")
    print(f"Summary: {summary_path}")
    return 0 if overall_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
