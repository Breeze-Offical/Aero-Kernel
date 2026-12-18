#!/usr/bin/env python3
"""Run KiT's downloaded kernel artifact through an isolated QEMU runtime suite."""

from __future__ import annotations

import datetime as dt
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile


PROJECT_DIR = Path(__file__).resolve().parent.parent
ARTIFACT = Path.home() / "KiT-Testing/kernel/kit-kernel-x86_64.tar.gz"
TEST_ROOT = Path.home() / "KiT-Testing/kernel/qemu-runtime-suite"
QEMU_TIMEOUT_SECONDS = 120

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


class SuiteError(RuntimeError):
    pass


def run_checked(command: list[str], *, cwd: Path | None = None, log: Path | None = None) -> None:
    if log is None:
        completed = subprocess.run(command, cwd=cwd, check=False, text=True, capture_output=True)
        output = completed.stdout + completed.stderr
    else:
        with log.open("w", encoding="utf-8") as stream:
            completed = subprocess.run(command, cwd=cwd, check=False, text=True, stdout=stream, stderr=subprocess.STDOUT)
        output = log.read_text(encoding="utf-8", errors="replace")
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
    expected = manifest.get(name)
    if not expected:
        raise SuiteError(f"Artifact manifest has no SHA-256 entry for {name}")
    actual = hashlib.sha256(data).hexdigest()
    if actual != expected:
        raise SuiteError(f"SHA-256 mismatch for artifact member {name}")
    return data


def parse_manifest(data: bytes) -> dict[str, str]:
    result: dict[str, str] = {}
    for line in data.decode("utf-8").splitlines():
        digest, name = line.split(maxsplit=1)
        result[name.lstrip("* ")] = digest
    return result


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
    work_dir: Path,
) -> int:
    prefix = f"./modules/{release}/"
    module_paths = {
        member.name[len(prefix) :]
        for member in archive.getmembers()
        if member.isfile()
        and member.name.startswith(prefix)
        and member.name.endswith((".ko.zst", ".ko.xz", ".ko"))
    }

    dependencies: dict[str, list[str]] = {}
    names: dict[str, list[str]] = {}
    for line in modules_dep_data.decode("utf-8").splitlines():
        if ":" not in line:
            continue
        path, raw_dependencies = line.split(":", 1)
        path = path.strip()
        dependencies[path] = raw_dependencies.split()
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

    module_root = rootfs / "lib/modules" / release
    dep_lines: list[str] = []
    zstd = shutil.which("zstd")
    if not zstd:
        raise SuiteError("Host zstd is required to stage the artifact's compressed kernel modules")

    for path in sorted(selected):
        artifact_name = f"{prefix}{path}"
        payload = member_data(archive, artifact_name, manifest)
        relative = path
        if path.endswith(".ko.zst"):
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
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(payload)

    for path in sorted(selected):
        installed_path = path[: -len(".zst")] if path.endswith(".ko.zst") else path
        installed_dependencies = [
            dependency[: -len(".zst")] if dependency.endswith(".ko.zst") else dependency
            for dependency in dependencies.get(path, [])
        ]
        dep_lines.append(f"{installed_path}: {' '.join(installed_dependencies)}".rstrip())

    (module_root / "modules.dep").write_text("\n".join(dep_lines) + "\n", encoding="utf-8")
    for metadata_name in ("modules.alias", "modules.softdep"):
        metadata = member_data(archive, f"{prefix}{metadata_name}", manifest)
        (module_root / metadata_name).write_bytes(metadata)
    return len(selected)


def unpack_initramfs(image: Path, rootfs: Path) -> None:
    rootfs.mkdir(parents=True, exist_ok=True)
    decompressed = subprocess.run(
        ["gzip", "-dc", str(image)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if decompressed.returncode:
        raise SuiteError(f"Could not decompress initramfs: {decompressed.stderr.decode(errors='replace')}")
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
        ["find", ".", "-print0"],
        cwd=rootfs,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if listing.returncode:
        raise SuiteError(f"Could not enumerate test initramfs: {listing.stderr.decode(errors='replace')}")
    cpio = subprocess.run(
        ["cpio", "--null", "--create", "--format=newc"],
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
        (logs_dir / f"{test_id}.serial.log").write_text("\n".join(segment) + "\n", encoding="utf-8")

    for line in lines:
        if line.startswith("TEST_BEGIN|"):
            if current_test:
                save_segment(current_test, test_lines)
            current_test = line.split("|", 1)[1]
            test_lines = [line]
            continue
        if current_test:
            test_lines.append(line)
        if line.startswith("TEST_RESULT|"):
            parts = line.split("|", 3)
            if len(parts) == 4:
                results[parts[1]] = (parts[2], parts[3])
                save_segment(parts[1], test_lines)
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
    artifact_sha256: str,
    release: str,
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
        f"Artifact: {ARTIFACT}",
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
    summary_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return overall_pass


def main() -> int:
    if len(sys.argv) > 2:
        print(f"Usage: {Path(sys.argv[0]).name} [kernel-artifact.tar.gz]", file=sys.stderr)
        return 2
    artifact = Path(sys.argv[1]).expanduser().resolve() if len(sys.argv) == 2 else ARTIFACT
    if not artifact.is_file():
        print(f"ERROR: artifact not found: {artifact}", file=sys.stderr)
        return 1

    run_id = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir = TEST_ROOT / run_id
    work_dir = run_dir / "work"
    logs_dir = run_dir / "logs"
    disks_dir = run_dir / "disks"
    tmp_dir = run_dir / "tmp"
    for directory in (work_dir, logs_dir, disks_dir, tmp_dir):
        directory.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    env["TMPDIR"] = str(tmp_dir)
    serial_path = logs_dir / "serial.log"
    host_log = logs_dir / "qemu-host.log"
    summary_path = run_dir / "summary.md"
    results: dict[str, tuple[str, str]] = {}
    qemu_returncode: int | None = None
    qemu_complete = False
    suite_error: str | None = None
    artifact_sha256 = hashlib.sha256(artifact.read_bytes()).hexdigest()
    release = ""

    try:
        for tool in ("qemu-system-x86_64", "qemu-img", "cpio", "gzip", "find"):
            if shutil.which(tool) is None:
                raise SuiteError(f"Required host tool is unavailable: {tool}")

        with tarfile.open(artifact, mode="r:gz") as archive:
            manifest_member = archive.extractfile("./SHA256SUMS")
            if manifest_member is None:
                raise SuiteError("Artifact SHA256SUMS is missing")
            manifest = parse_manifest(manifest_member.read())

            info = member_data(archive, "./build-info.txt", manifest).decode("utf-8")
            release_data = member_data(archive, "./boot/kernel-release.txt", manifest).decode("ascii").strip()
            release_match = re.search(r"^kernel_release=(.+)$", info, re.MULTILINE)
            if not release_match or release_match.group(1) != release_data:
                raise SuiteError("Artifact kernel release metadata is inconsistent")
            if not re.fullmatch(r"[A-Za-z0-9._+-]+", release_data):
                raise SuiteError(f"Unexpected kernel release string: {release_data!r}")
            release = release_data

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
            module_count = stage_modules(archive, release, modules_dep, manifest, rootfs, work_dir)

        btrfs_disk: Path | None = None
        btrfs_mkfs = shutil.which("mkfs.btrfs")
        if btrfs_mkfs:
            btrfs_disk = disks_dir / "btrfs.raw"
            run_checked(["qemu-img", "create", "-f", "raw", str(btrfs_disk), "256M"], log=logs_dir / "disk-create-btrfs.log")
            run_checked([btrfs_mkfs, "-f", str(btrfs_disk)], log=logs_dir / "mkfs-btrfs.log")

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
        if btrfs_disk:
            command.extend(
                [
                    "-drive", f"if=none,id=disk1,format=raw,file={btrfs_disk}",
                    "-device", "virtio-blk-pci,drive=disk1",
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
        artifact_sha256,
        release,
    )
    print(summary_path.read_text(encoding="utf-8"))
    print(f"Logs: {logs_dir}")
    print(f"Summary: {summary_path}")
    return 0 if overall_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
