#!/usr/bin/env python3
"""Generate distribution notices, component inventory, and source references."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path, PurePosixPath
from urllib.parse import quote

FIELDS = (
    "component",
    "version",
    "source_revision",
    "license",
    "license_texts",
    "copyright_notices",
    "source_reference",
    "source_delivery",
    "distribution_status",
    "notes",
)
BLOCKED_SOURCE_PATHS = {
    PurePosixPath("rootfs/bin/mbedtls-test-musl"),
    PurePosixPath("rootfs/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem"),
}
BLOCKED_MODULE_PREFIX = PurePosixPath("rootfs/lib/modules")
BUSYBOX_LICENSE_NAMES = {"LICENSE", "COPYING"}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def git_output(repository: Path, *arguments: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repository), *arguments],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"git {' '.join(arguments)} failed")
    return result.stdout.strip()


def ensure_blocked_assets_absent(project_root: Path) -> None:
    for relative_path in sorted(BLOCKED_SOURCE_PATHS):
        source_path = project_root.joinpath(*relative_path.parts)
        if source_path.exists() or source_path.is_symlink():
            raise ValueError(
                "unverified rootfs asset must be removed before distribution: "
                f"{relative_path.as_posix()}"
            )


def project_source_bundle(project_root: Path, destination: Path) -> tuple[str, int]:
    commit = git_output(project_root, "rev-parse", "HEAD")
    archive = subprocess.run(
        ["git", "-C", str(project_root), "archive", "--format=tar", "HEAD"],
        capture_output=True,
        check=False,
    )
    if archive.returncode:
        raise RuntimeError(archive.stderr.decode(errors="replace").strip())

    with tarfile.open(fileobj=io.BytesIO(archive.stdout), mode="r:") as source_tar:
        members = source_tar.getmembers()
        committed_assets = sorted(
            BLOCKED_SOURCE_PATHS.intersection(
                {PurePosixPath(member.name) for member in members}
            )
        )
        if committed_assets:
            paths = ", ".join(path.as_posix() for path in committed_assets)
            raise ValueError(
                f"unverified rootfs assets are present in the committed source: {paths}"
            )

        destination.parent.mkdir(parents=True, exist_ok=True)
        excluded = 0
        with tarfile.open(destination, mode="w") as output_tar:
            for member in members:
                relative_path = PurePosixPath(member.name)
                if (
                    relative_path.is_absolute()
                    or ".." in relative_path.parts
                    or relative_path == BLOCKED_MODULE_PREFIX
                    or BLOCKED_MODULE_PREFIX in relative_path.parents
                    or PurePosixPath("kernel/source/linux") == relative_path
                    or PurePosixPath("kernel/source/linux") in relative_path.parents
                ):
                    excluded += 1
                    continue
                fileobj = source_tar.extractfile(member) if member.isfile() else None
                output_tar.addfile(member, fileobj)

    return commit, excluded


def copy_required(source: Path, destination: Path) -> str:
    if not source.is_file():
        raise FileNotFoundError(f"required license/notice file is missing: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    return destination.as_posix()


def copy_busybox_license(source_archive: Path, license_dir: Path) -> str:
    with tarfile.open(source_archive, mode="r:*") as source_tar:
        files = {
            PurePosixPath(member.name.removeprefix("./")).name: member
            for member in source_tar.getmembers()
            if member.isfile()
            and "/" not in member.name.removeprefix("./")
            and PurePosixPath(member.name.removeprefix("./")).name
            in BUSYBOX_LICENSE_NAMES
        }
        license_name = next(
            (name for name in sorted(BUSYBOX_LICENSE_NAMES) if name in files),
            None,
        )
        if license_name is None:
            raise ValueError("BusyBox source bundle has no root LICENSE or COPYING file")

        license_dir.mkdir(parents=True, exist_ok=True)
        destination = license_dir / f"BusyBox-{license_name}"
        member_file = source_tar.extractfile(files[license_name])
        if member_file is None:
            raise ValueError(f"cannot read BusyBox license file: {license_name}")
        destination.write_bytes(member_file.read())
        if not any(
            PurePosixPath(member.name.removeprefix("./")).name == ".config"
            and member.isfile()
            for member in source_tar.getmembers()
        ):
            raise ValueError("BusyBox source bundle does not contain its resolved .config")
    return f"licenses/busybox/{destination.name}"


def dpkg_package_metadata(package: str) -> tuple[str, str, str]:
    package_format = "${Version}\t${source:Package}\t${source:Version}"
    result = subprocess.run(
        ["dpkg-query", "-W", f"--showformat={package_format}", package],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(
            result.stderr.strip() or f"cannot query installed package {package}"
        )
    fields = result.stdout.strip().split("\t")
    if len(fields) != 3 or not fields[0]:
        raise ValueError(f"dpkg-query returned incomplete metadata for {package}")
    binary_version, source_package, source_version = fields
    if source_package in {"", "<none>"}:
        source_package = package
    if source_version in {"", "<none>"}:
        source_version = binary_version
    return binary_version, source_package, source_version


def package_copyright_file(package: str) -> Path:
    result = subprocess.run(
        ["dpkg-query", "-L", package],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(
            result.stderr.strip() or f"cannot list installed package {package}"
        )
    package_files = [Path(line) for line in result.stdout.splitlines() if line]
    candidates = {
        path
        for path in package_files
        if path.name == "copyright" and path.is_file()
    }
    package_name = package.split(":", maxsplit=1)[0]
    # Debian packages may expose shared notices through a symlinked doc directory.
    candidates.update(
        documentation_dir / "copyright"
        for documentation_dir in package_files
        if documentation_dir.parent.name == "doc"
        and documentation_dir.name == package_name
        and documentation_dir.is_dir()
        and (documentation_dir / "copyright").is_file()
    )
    if not candidates:
        raise FileNotFoundError(f"package copyright file not found for {package}")
    return sorted(candidates)[0].resolve(strict=True)


def static_runtime_components(licenses_dir: Path) -> list[dict[str, str]]:
    components = []
    for archive_name in ("libc.a", "libm.a", "libresolv.a", "libgcc.a"):
        result = subprocess.run(
            ["gcc", f"-print-file-name={archive_name}"],
            capture_output=True,
            text=True,
            check=False,
        )
        archive_path = Path(result.stdout.strip())
        if result.returncode or not archive_path.is_file():
            raise RuntimeError(
                f"static-link candidate {archive_name} is unavailable: "
                f"{result.stderr.strip() or result.stdout.strip()}"
            )
        archive_path = archive_path.resolve(strict=True)

        owner_result = subprocess.run(
            ["dpkg-query", "-S", str(archive_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if owner_result.returncode:
            raise RuntimeError(
                f"cannot identify package owning {archive_path}: "
                f"{owner_result.stderr.strip()}"
            )
        owner = owner_result.stdout.splitlines()[0].rsplit(": ", maxsplit=1)[0]
        version, source_package, source_version = dpkg_package_metadata(owner)
        copyright_path = package_copyright_file(owner)
        safe_owner = re.sub(r"[^A-Za-z0-9_.-]", "_", owner)
        notice_path = (
            licenses_dir / "static-runtime" / f"{safe_owner}-copyright"
        )
        copy_required(copyright_path, notice_path)
        components.append(
            {
                "component": f"Static-link candidate {archive_name}",
                "version": version,
                "source_revision": f"{source_package} {source_version}",
                "license": "See included installed-package copyright file; actual linked members are unverified",
                "license_texts": notice_path.relative_to(licenses_dir.parent).as_posix(),
                "copyright_notices": notice_path.relative_to(licenses_dir.parent).as_posix(),
                "source_reference": (
                    f"https://launchpad.net/ubuntu/+source/"
                    f"{quote(source_package)}/{quote(source_version)}"
                ),
                "source_delivery": "Exact source package/version reference recorded; source package not bundled. Confirm corresponding-source access for any linked objects.",
                "distribution_status": "STATIC_LINK_CANDIDATE_REVIEW_REQUIRED",
                "notes": f"gcc -print-file-name identified {archive_path}; BusyBox is configured static, but no linker map proves this archive's members were linked.",
            }
        )
    return components


def kernel_source_metadata(kernel_source: Path) -> tuple[str, str]:
    commit = git_output(kernel_source, "rev-parse", "HEAD")
    release_file = kernel_source / "include/config/kernel.release"
    if release_file.is_file():
        release = release_file.read_text(encoding="utf-8").strip()
    else:
        result = subprocess.run(
            ["make", "-s", "-C", str(kernel_source), "kernelrelease"],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or "cannot determine kernel release")
        release = result.stdout.strip()
    if not release:
        raise ValueError(f"kernel release is empty: {kernel_source}")
    return commit, release


def generate(
    project_root: Path,
    output_dir: Path,
    profile: str,
    busybox_source_archive: Path,
    busybox_upstream_archive: Path,
    busybox_version: str,
    busybox_upstream_sha256: str,
    kernel_source: Path | None = None,
    grub_packages: tuple[str, ...] = (),
    include_static_runtime: bool = False,
) -> list[dict[str, str]]:
    ensure_blocked_assets_absent(project_root)
    if not re.fullmatch(r"[0-9a-fA-F]{64}", busybox_upstream_sha256):
        raise ValueError("BusyBox upstream source SHA-256 must be 64 hexadecimal characters")
    if profile == "kernel" and (kernel_source is None or not grub_packages):
        raise ValueError("kernel profile requires --kernel-source and --grub-package")
    if not busybox_source_archive.is_file():
        raise FileNotFoundError(f"BusyBox corresponding-source archive is missing: {busybox_source_archive}")
    if not busybox_upstream_archive.is_file():
        raise FileNotFoundError(f"BusyBox upstream source archive is missing: {busybox_upstream_archive}")
    actual_upstream_sha256 = sha256_file(busybox_upstream_archive)
    if actual_upstream_sha256.lower() != busybox_upstream_sha256.lower():
        raise ValueError(
            "BusyBox upstream source archive SHA-256 does not match the recorded hash"
        )

    output_dir.mkdir(parents=True, exist_ok=True)
    licenses_dir = output_dir / "licenses"
    source_dir = output_dir / "corresponding-source"
    copy_required(
        project_root / "LICENSE", licenses_dir / "KiT-GPL-2.0.txt"
    )
    root_license = "licenses/KiT-GPL-2.0.txt"
    project_commit = git_output(project_root, "rev-parse", "HEAD")
    kit_source_path = source_dir / f"kit-source-{project_commit}.tar"
    project_commit, excluded_count = project_source_bundle(
        project_root, kit_source_path
    )
    kit_source_hash = sha256_file(kit_source_path)

    busybox_archive_name = f"busybox-{busybox_version}-patched-source.tar.gz"
    busybox_archive_path = source_dir / busybox_archive_name
    busybox_archive_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(busybox_source_archive, busybox_archive_path)
    busybox_license = copy_busybox_license(busybox_archive_path, licenses_dir / "busybox")
    busybox_hash = sha256_file(busybox_archive_path)
    if profile not in {"kernel", "busybox"}:
        raise ValueError(f"unsupported compliance profile: {profile}")

    components: list[dict[str, str]] = [
        {
            "component": "KiT-KERNEL original repository files",
            "version": project_commit,
            "source_revision": project_commit,
            "license": "GPL-2.0",
            "license_texts": root_license,
            "copyright_notices": "Notices retained in corresponding-source/kit-source archive",
            "source_reference": f"KiT repository commit {project_commit}",
            "source_delivery": f"corresponding-source/kit-source-{project_commit}.tar; SHA-256 {kit_source_hash}; excludes Linux gitlink contents and rootfs modules",
            "distribution_status": "SOURCE_BUNDLE_INCLUDED",
            "notes": f"The source bundle omitted {excluded_count} Linux gitlink/module archive entries; unresolved assets are rejected if present.",
        },
        {
            "component": "BusyBox",
            "version": busybox_version,
            "source_revision": f"upstream archive SHA-256 {busybox_upstream_sha256.lower()}",
            "license": "GPL-2.0-only",
            "license_texts": busybox_license,
            "copyright_notices": "BusyBox license and notices included in the patched source bundle",
            "source_reference": f"https://busybox.net/downloads/busybox-{busybox_version}.tar.bz2",
            "source_delivery": f"{busybox_archive_path.relative_to(output_dir).as_posix()} contains the patched source and resolved .config; SHA-256 {busybox_hash}",
            "distribution_status": "SOURCE_BUNDLE_INCLUDED",
            "notes": "The original source archive hash is recorded separately from the patched corresponding-source bundle hash.",
        },
        {
            "component": "Mbed TLS static test binary",
            "version": "unknown",
            "source_revision": "unknown",
            "license": "unknown",
            "license_texts": "",
            "copyright_notices": "not established",
            "source_reference": "No source tree or release identifier found in repository history",
            "source_delivery": "not included; binary removed from distribution tree and reintroduction rejected",
            "distribution_status": "BLOCKED",
            "notes": "The original binary was removed from the distribution tree. Its exact Mbed TLS version, source revision, license, and build recipe remain unestablished.",
        },
        {
            "component": "musl libc linked into blocked HTTPS test",
            "version": "1.2.6 (DWARF build path); Fedora package path indicates 2.fc45",
            "source_revision": "Exact source package archive/hash not preserved; Fedora release path is evidence, not a verified binary build record",
            "license": "MIT (Fedora f45 musl.spec declares MIT)",
            "license_texts": "",
            "copyright_notices": "not included because the containing binary is blocked",
            "source_reference": "https://src.fedoraproject.org/rpms/musl/raw/f45/f/musl.spec ; https://musl.libc.org/releases/musl-1.2.6.tar.gz",
            "source_delivery": "not included; containing binary excluded pending source and link provenance",
            "distribution_status": "BLOCKED_WITH_CONTAINING_BINARY",
            "notes": "DWARF identifies musl 1.2.6 paths and GCC 16.1/16.2; it does not prove the exact RPM/source archive used to link the complete executable.",
        },
        {
            "component": "CA trust bundle",
            "version": "unknown",
            "source_revision": "unknown",
            "license": "unknown",
            "license_texts": "",
            "copyright_notices": "not established",
            "source_reference": "No upstream source, package version, or generation process found in repository history",
            "source_delivery": "not included; bundle removed from distribution tree and reintroduction rejected",
            "distribution_status": "BLOCKED",
            "notes": "The original bundle was removed from the distribution tree. Its source, version, generation process, license, and attribution remain unestablished; do not infer them from its former path or certificate labels.",
        },
        {
            "component": "Firmware",
            "version": "Not bundled",
            "source_revision": "No firmware blob source revision in this artifact",
            "license": "Not classified; no per-file legal firmware manifest is included",
            "license_texts": "",
            "copyright_notices": "No firmware blobs are included",
            "source_reference": "Technical firmware requirement inventory; no blobs staged",
            "source_delivery": "not applicable to this artifact",
            "distribution_status": "NOT_BUNDLED",
            "notes": "Firmware requirements are inventoried separately, but this compliance bundle makes no per-file legal or distribution classification.",
        },
    ]
    if include_static_runtime:
        components.extend(static_runtime_components(licenses_dir))

    if profile == "kernel":
        if kernel_source is None:
            raise ValueError("kernel source path is required for kernel profile")
        kernel_source = kernel_source.resolve(strict=True)
        kernel_commit, kernel_release = kernel_source_metadata(kernel_source)
        parent_pin = git_output(
            project_root, "ls-tree", "HEAD", "kernel/source/linux"
        ).split()
        if len(parent_pin) < 3 or parent_pin[2] != kernel_commit:
            raise ValueError(
                f"kernel checkout {kernel_commit} does not match repository gitlink"
            )

        copy_required(kernel_source / "COPYING", licenses_dir / "linux/COPYING")
        linux_licenses = kernel_source / "LICENSES"
        if not linux_licenses.is_dir():
            raise FileNotFoundError(f"Linux license directory missing: {linux_licenses}")
        shutil.copytree(
            linux_licenses,
            licenses_dir / "linux/LICENSES",
            dirs_exist_ok=True,
        )
        components.append(
            {
                "component": "Linux kernel",
                "version": kernel_release,
                "source_revision": kernel_commit,
                "license": "GPL-2.0 WITH Linux-syscall-note; individual file licenses may differ",
                "license_texts": "licenses/linux/COPYING; licenses/linux/LICENSES/",
                "copyright_notices": "Per-file SPDX/copyright notices retained by exact upstream source revision",
                "source_reference": f"https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/commit/?id={kernel_commit}",
                "source_delivery": f"Exact source commit {kernel_commit} is identified by the submodule and retrieval reference; KiT source/config/scripts are in the included KiT source archive. Linux source is not bundled. Confirm that this route is sufficient for the intended distribution and artifact retention period.",
                "distribution_status": "SOURCE_REFERENCE_RECORDED_REVIEW_REQUIRED",
                "notes": "The license inventory is mixed; COPYING and the complete LICENSES tree are included, but file-specific source headers remain controlling.",
            }
        )
        grub_rows = []
        for package in sorted(set(grub_packages)):
            version, source_package, source_version = dpkg_package_metadata(package)
            copyright_source = Path("/usr/share/doc") / package / "copyright"
            copyright_destination = (
                licenses_dir / "grub" / f"{package}-copyright"
            )
            copy_required(copyright_source, copyright_destination)
            grub_rows.append(
                {
                    "component": f"GNU GRUB package {package}",
                    "version": version,
                    "source_revision": f"{source_package} {source_version}",
                    "license": "GPL-3.0-or-later for GRUB core; package copyright file records package-specific terms",
                    "license_texts": copyright_destination.relative_to(output_dir).as_posix(),
                    "copyright_notices": copyright_destination.relative_to(output_dir).as_posix(),
                    "source_reference": (
                        f"https://launchpad.net/ubuntu/+source/"
                        f"{quote(source_package)}/{quote(source_version)}"
                    ),
                    "source_delivery": "Exact Ubuntu source package/version reference recorded; source package not bundled. Verify the source retrieval route remains available alongside the binary.",
                    "distribution_status": "SOURCE_REFERENCE_RECORDED_REVIEW_REQUIRED",
                    "notes": "GRUB is a separate GPLv3-or-later component; package-specific file licenses and notices are not replaced by KiT's GPL-2.0 license.",
                }
            )
        components.extend(grub_rows)

    notes = [
        "Generated compliance output; not legal clearance.",
        f"Profile: {profile}. KiT commit: {project_commit}.",
        f"KiT corresponding-source archive: corresponding-source/kit-source-{project_commit}.tar (SHA-256 {kit_source_hash}).",
        f"BusyBox patched corresponding-source archive: corresponding-source/{busybox_archive_name}.",
        "The KiT source archive and initramfs staging reject either unresolved rootfs asset if reintroduced.",
        "Linux source is referenced by its exact submodule commit but not bundled; legal sufficiency and durable access must be verified for each distribution.",
        "GRUB source package revisions and copyright files are recorded; GRUB source is referenced, not bundled.",
        "The unverified Mbed TLS binary and CA bundle are absent; staging and compliance generation reject reintroduction.",
        "No firmware blobs are included. The generated firmware inventory records technical requests only and makes no legal or distribution classification.",
    ]
    (output_dir / "EXCLUDED-FROM-SOURCE.txt").write_text(
        "rootfs/bin/mbedtls-test-musl — removed; Mbed TLS source/version/license/build recipe unknown; reintroduction is rejected.\n"
        "rootfs/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem — removed; source/version/license/generation process unknown; reintroduction is rejected.\n"
        "rootfs/lib/modules/** — unverified module content is never included in the KiT source bundle.\n"
        "kernel/source/linux/** — submodule source is identified by its exact commit and separately referenced.\n",
        encoding="utf-8",
    )
    (output_dir / "SOURCE-DELIVERY.txt").write_text(
        "\n".join(notes) + "\n", encoding="utf-8"
    )
    write_inventory(output_dir, components)
    return components


def write_inventory(output_dir: Path, components: list[dict[str, str]]) -> None:
    csv_path = output_dir / "third-party-license-inventory.csv"
    json_path = output_dir / "third-party-license-inventory.json"
    ordered = sorted(components, key=lambda item: item["component"].casefold())
    with csv_path.open("w", newline="", encoding="utf-8") as inventory:
        writer = csv.DictWriter(inventory, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(ordered)
    json_path.write_text(
        json.dumps(ordered, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--profile", choices=("kernel", "busybox"), required=True)
    parser.add_argument("--busybox-source-archive", type=Path, required=True)
    parser.add_argument("--busybox-upstream-archive", type=Path, required=True)
    parser.add_argument("--busybox-version", required=True)
    parser.add_argument("--busybox-upstream-sha256", required=True)
    parser.add_argument("--kernel-source", type=Path)
    parser.add_argument("--grub-package", action="append", default=[])
    args = parser.parse_args()

    try:
        components = generate(
            project_root=args.project_root.resolve(strict=True),
            output_dir=args.output_dir.resolve(),
            profile=args.profile,
            busybox_source_archive=args.busybox_source_archive.resolve(strict=True),
            busybox_upstream_archive=args.busybox_upstream_archive.resolve(strict=True),
            busybox_version=args.busybox_version,
            busybox_upstream_sha256=args.busybox_upstream_sha256,
            kernel_source=args.kernel_source,
            grub_packages=tuple(args.grub_package),
            include_static_runtime=True,
        )
    except (OSError, RuntimeError, ValueError, tarfile.TarError) as error:
        print(f"ERROR: compliance output generation failed: {error}", file=sys.stderr)
        return 1

    print(
        f"Generated compliance inventory for {len(components)} components "
        f"at {args.output_dir}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
